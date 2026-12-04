#!/usr/bin/env python3
"""Ops Control Plane -> Twenty: Tenant, Namespace, Tenant access (Person), Company rollups. Stdlib only.

  fetch_ops_portal() -> {"schema": "tenant.v2", ...}   (source side: the only part that needs the portal)
  load(doc, dry)     -> upsert into Twenty               (source-agnostic)
Run:  --dry-run | --fetch-only --out x.json | --from-file x.json | --tick (cron, run records in Twenty)
Env:  OPS_PORTAL_MODE (fixture|http, default fixture), OPS_PORTAL_FIXTURE (default /script/ops-portal-fixture.json),
      OPS_PORTAL_URL, OPS_PORTAL_TOKEN (header "Authorization: Token ..."), OPS_PORTAL_SESSION (optional sessionid
      cookie), OPS_PORTAL_CA_BUNDLE + common crmlib env.

Portal endpoints used (OpenAPI "Ops Control Plane API" v2.0.0): /tenants/ and /namespaces/ (paged), /finops/quotas/ and
/devex/project-rosters/ (flat arrays). Field ownership: the importer writes ONLY Tenant, Namespace, Tenant access,
Person.opsPortalUser (+ name/e-mail on create), Tenant.company when empty (auto-link), and the Company rollups
namespaceCount/cpuRequestCores/memoryRequestGi/storageGi/usageUpdatedAt. It never creates a Company, never deletes,
never overwrites a human-set Tenant.company or an existing Person name.
"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # python -I drops the script dir
from crmlib import call, changed, cli_ingest, env, log, now, ssl_ctx, tw, tw_all, tw_create, tw_people_by_email

SCHEMA = "tenant.v3"
METRICS = ("cpuRequestCores", "memoryRequestGi", "storageGi")
SUMS = METRICS + ("cpuLimitCores", "memoryLimitGi", "gpuCount")   # tenant = sum over its active namespaces


def environment(lifecycle):
    """PROD / DEV / UNKNOWN from the portal's free-text lifecycle. OPS_PORTAL_PROD_LIFECYCLES lists the PROD values
    (default prod,production,prd); any other non-empty lifecycle counts as DEV."""
    lc = (lifecycle or "").strip().lower()
    if not lc:
        return "UNKNOWN"
    return "PROD" if lc in {x.strip().lower() for x in env("OPS_PORTAL_PROD_LIFECYCLES", "prod,production,prd").split(",")} else "DEV"


# ---------------- source side ----------------
def portal_get(path, params=""):
    base = env("OPS_PORTAL_URL", req=True).rstrip("/") + "/api/v2"
    h = {"Authorization": "Token " + env("OPS_PORTAL_TOKEN", req=True)}
    if env("OPS_PORTAL_SESSION"):                      # fallback: tenants/namespaces are cookieAuth in the spec
        h["Cookie"] = "sessionid=" + env("OPS_PORTAL_SESSION")
    return call("GET", f"{base}{path}{params}", h, ctx=ssl_ctx("OPS_PORTAL_CA_BUNDLE"))[0]


def portal_paged(path):
    out, page = [], 1
    while True:
        d = portal_get(path, f"?page_size=500&page={page}")
        out += d["results"]
        if not d.get("next"):
            return out
        page += 1


def fetch_raw():
    mode = env("OPS_PORTAL_MODE", "fixture")
    if mode == "fixture":
        with open(env("OPS_PORTAL_FIXTURE", "/script/ops-portal-fixture.json")) as f:
            return json.load(f)
    if mode == "http":
        return {"tenants": portal_paged("/tenants/"), "namespaces": portal_paged("/namespaces/"),
                "quotas": portal_get("/finops/quotas/"), "rosters": portal_get("/devex/project-rosters/"),
                "devspaces": portal_get("/devex/devspaces/"), "gpus": portal_get("/platform/gpu-allocations/"),
                "unattributed": portal_get("/finops/unattributed-spend/"),
                "capsules": portal_get("/capsules/")}      # cookieAuth in the spec, see README
    raise RuntimeError(f"unknown OPS_PORTAL_MODE {mode!r}")


def normalize(raw):
    """API shapes -> tenant.v3. Quotas/rosters/... are keyed by namespace name (unique in the portal)."""
    by = lambda key, rows: {r["namespace"]: r for r in rows}
    quotas, rosters = by("namespace", raw["quotas"]), by("namespace", raw["rosters"])
    devspaces, unattr = by("namespace", raw.get("devspaces", [])), by("namespace", raw.get("unattributed", []))
    gpus = {}
    for g in raw.get("gpus", []):
        e = gpus.setdefault(g["namespace"], {"count": 0, "types": []})
        e["count"] += g.get("gpu_count") or 0
        if g.get("allocation_type") and g["allocation_type"] not in e["types"]:
            e["types"].append(g["allocation_type"])
    spaces, caps = {}, {}
    for n in raw["namespaces"]:
        q, r, gp = quotas.get(n["name"], {}), rosters.get(n["name"], {}), gpus.get(n["name"], {"count": 0, "types": []})
        spaces.setdefault(n["tenant"], []).append({
            "name": n["name"], "cluster": n["cluster"], "lifecycle": n.get("lifecycle"), "environment": environment(n.get("lifecycle")),
            "siglum": q.get("siglum"), "isDevspace": bool(n.get("is_devspace")), "isCso": bool(n.get("is_cso")),
            "active": not n.get("is_decommissioned"),
            "cpuRequestCores": q.get("cpu_requests", 0), "memoryRequestGi": q.get("mem_requests_gb", 0),
            "storageGi": q.get("storage_requests_gb", 0), "cpuLimitCores": q.get("cpu_limits", 0), "memoryLimitGi": q.get("mem_limits_gb", 0),
            "gpuCount": gp["count"], "gpuAllocationType": ", ".join(gp["types"]),
            "unattributedReason": unattr.get(n["name"], {}).get("reason"),
            "devspaceOwner": (devspaces.get(n["name"], {}).get("devspace_user") or "").strip().lower() or None,
            "owners": [e.strip().lower() for e in r.get("owners", [])], "users": [e.strip().lower() for e in r.get("users", [])]})
    for c in raw.get("capsules", []):
        if not c.get("is_decommissioned"):
            caps.setdefault(c["tenant"], []).append(c)
    tenants = []
    for t in raw["tenants"]:
        ns = spaces.pop(t["name"], [])
        envs = {n["environment"] for n in ns if n["active"]} | {environment(c.get("lifecycle")) for c in caps.get(t["name"], [])}
        tenants.append({"name": t["name"], "cluster": t.get("cluster"), "siglum": t.get("siglum"), "costCenter": t.get("cost_center"),
                        "requester": t.get("requester"), "requestTicket": t.get("request_ticket"), "active": not t.get("is_decommissioned"),
                        "environment": "PROD" if "PROD" in envs else "DEV" if "DEV" in envs else "UNKNOWN",
                        "capsuleCount": len(caps.get(t["name"], [])), "namespaces": ns})
    for orphan in spaces:
        log(f"WARN namespaces of unknown tenant {orphan!r} skipped")
    return {"schema": SCHEMA, "collectedAt": now(), "tenants": tenants}


def fetch_ops_portal():
    return normalize(fetch_raw())


# ---------------- Twenty side ----------------
def same(a, b):
    if isinstance(b, bool) or isinstance(a, bool):
        return bool(a) == bool(b)
    if isinstance(b, (int, float)):
        return round(float(a or 0), 3) == round(float(b), 3)
    return (a or "") == (b or "")


def upsert(plural, singular, cur, want, dry, what, stamp=None):
    """Create, or PATCH only differing fields (+ `stamp` fields only when something changed). Returns the record."""
    tag = "[dry-run] " if dry else ""
    if cur is None:
        log(f"{tag}{what}: created")
        changed()
        return {"id": "dry-" + what, **want} if dry else tw_create(plural, singular, {**want, **(stamp or {})})
    diff = {k: v for k, v in want.items() if not same(cur.get(k), v)}
    if diff:
        log(f"{tag}{what}: {', '.join(f'{k}={v}' for k, v in diff.items() if not k.endswith('Id'))}"
            + (" (relation)" if any(k.endswith("Id") for k in diff) else ""))
        changed()
        if not dry:
            tw("PATCH", f"/rest/{plural}/{cur['id']}", {**diff, **(stamp or {})})
        cur = {**cur, **diff}
    return cur


def split(s):
    return {x.strip().lower() for x in (s or "").split(",") if x.strip()}


def guess_name(email):
    local = email.split("@")[0]
    parts = [p.capitalize() for p in local.replace("_", ".").replace("-", ".").split(".") if p]
    return (parts[0] if parts else local), " ".join(parts[1:])


def load(doc, dry):
    if doc.get("schema") != SCHEMA:
        raise RuntimeError(f"expected schema {SCHEMA}, got {doc.get('schema')!r}")
    tenants = doc["tenants"]
    if not tenants:
        raise RuntimeError("portal returned 0 tenants; refusing to deactivate everything")
    tag = "[dry-run] " if dry else ""
    stamp = {"usageUpdatedAt": doc["collectedAt"]}
    companies = tw_all("/rest/companies", "companies")
    by_key = {}                                   # siglum / cost centre -> company ids (human-maintained on Company)
    for c in companies:
        for k in split(c.get("sigla")) | split(c.get("costCenters")):
            by_key.setdefault(k, set()).add(c["id"])
    t_idx = {t["name"]: t for t in tw_all("/rest/tenants", "tenants")}
    n_idx = {n["name"]: n for n in tw_all("/rest/namespaces", "namespaces")}
    people = tw_people_by_email()
    a_idx = {(a.get("personId"), a.get("tenantId")): a for a in tw_all("/rest/tenantAccesses", "tenantAccesses")}
    seen_n, seen_a, final = set(), set(), {}

    def person(email):
        """Person by e-mail: create when unknown, flag as portal user. Existing names are never touched."""
        p = people.get(email)
        if p is None:
            first, last = guess_name(email)
            log(f"{tag}person created: {email} (ops portal user)")
            changed()
            p = people[email] = {"id": "dry-" + email, "opsPortalUser": True} if dry else tw_create(
                "people", "person", {"name": {"firstName": first, "lastName": last}, "emails": {"primaryEmail": email},
                                     "opsPortalUser": True})
        elif not p.get("opsPortalUser"):
            people[email] = p = upsert("people", "person", p, {"opsPortalUser": True}, dry, f"person {email} flagged")
        return p

    for t in tenants:
        act = [n for n in t["namespaces"] if n["active"]]
        want = {"name": t["name"], "cluster": t["cluster"], "siglum": t["siglum"], "costCenter": t["costCenter"],
                "requester": t["requester"], "requestTicket": t["requestTicket"], "active": t["active"],
                "environment": t["environment"], "capsuleCount": t["capsuleCount"],
                "namespaceCount": len(act), **{m: sum(n[m] for n in act) for m in SUMS}}
        tr = upsert("tenants", "tenant", t_idx.get(t["name"]), want, dry, f"tenant {t['name']}", stamp)
        if not tr.get("companyId"):               # auto-link only when empty, only when unambiguous
            hits = set()
            for k in (t["siglum"], t["costCenter"]):
                hits |= by_key.get((k or "").strip().lower(), set())
            if len(hits) == 1:
                tr = upsert("tenants", "tenant", tr, {"companyId": next(iter(hits))}, dry, f"tenant {t['name']} auto-linked")
            elif len(hits) > 1:
                log(f"WARN tenant {t['name']}: siglum/cost centre match {len(hits)} companies, link by hand")
        final[t["name"]] = (tr, want)
        roles = {}                                # email -> [role, namespace count]
        for n in t["namespaces"]:
            seen_n.add(n["name"])
            nw = {"name": n["name"], "cluster": n["cluster"], "lifecycle": n["lifecycle"], "siglum": n["siglum"],
                  "environment": n["environment"], "isDevspace": n["isDevspace"], "isCso": n["isCso"], "active": n["active"],
                  "tenantId": tr["id"], "gpuAllocationType": n["gpuAllocationType"], "unattributedReason": n["unattributedReason"],
                  "devspaceOwnerId": person(n["devspaceOwner"])["id"] if n["devspaceOwner"] else None,
                  **{m: n[m] for m in SUMS}}
            upsert("namespaces", "namespace", n_idx.get(n["name"]), nw, dry, f"namespace {n['name']}", stamp)
            if n["active"]:
                for email, role in [(e, "USER") for e in n["users"]] + [(e, "OWNER") for e in n["owners"]]:
                    r = roles.setdefault(email, ["USER", 0])
                    r[1] += 1
                    if role == "OWNER":
                        r[0] = "OWNER"
        for email, (role, count) in sorted(roles.items()):
            p = person(email)
            key = (p["id"], tr["id"])
            seen_a.add(key)
            upsert("tenantAccesses", "tenantAccess", a_idx.get(key),
                   {"name": f"{email} @ {t['name']}", "accessRole": role, "namespaceCount": count, "active": True,
                    "personId": p["id"], "tenantId": tr["id"]}, dry, f"access {email} @ {t['name']} ({role})")

    for key, a in a_idx.items():                  # access gone from the portal: deactivate, keep the record
        if key not in seen_a and a.get("active"):
            upsert("tenantAccesses", "tenantAccess", a, {"active": False}, dry, f"access {a['name']} gone")
    for name, n in n_idx.items():
        if name not in seen_n and n.get("active"):
            upsert("namespaces", "namespace", n, {"active": False}, dry, f"namespace {name} gone from portal")

    # Company rollups = sum over the tenants linked to it (human or auto link), active tenants only
    roll = {}
    for tr, want in final.values():
        if tr.get("companyId") and want["active"]:
            r = roll.setdefault(tr["companyId"], {"namespaceCount": 0, **{m: 0 for m in METRICS}})
            for k in r:
                r[k] += want[k]
    for c in companies:
        if c["id"] in roll:
            upsert("companies", "company", c, roll[c["id"]], dry, f"company {c['name']} rollup", stamp)
    log(f"{tag}summary: tenants={len(tenants)} namespaces={len(seen_n)} access={len(seen_a)} companies_with_tenants={len(roll)}")
    return len(tenants)


if __name__ == "__main__":
    cli_ingest("OPS_PORTAL", fetch_ops_portal, load)
