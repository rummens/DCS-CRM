#!/usr/bin/env python3
"""Ops portal -> Twenty: tenants (Company) + namespaces (Namespace) with latest-snapshot usage. Stdlib only.

  fetch_ops_portal() -> {"schema": "tenant.v1", "tenants": [...]}   (source side; the only part that needs the portal)
  load(doc, dry)     -> upsert into Twenty                            (source-agnostic)
Run:  --dry-run | --fetch-only --out x.json | --from-file x.json | --tick (cron, run records in Twenty)
Env:  OPS_PORTAL_MODE (fixture|http, default fixture), OPS_PORTAL_FIXTURE (default /fixture/tenants.json) + common crmlib env.

Field ownership: this importer writes ONLY Company.opsPortalId/namespaceCount/cpuRequestCores/memoryRequestGi/storageGi/
usageUpdatedAt (+ name/syncToGitlab=false on create), the Namespace object, and Person on first sight. Nothing is deleted.
"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # python -I drops the script dir
from crmlib import changed, cli_ingest, env, log, now, tw, tw_all, tw_create, tw_people_by_email

SCHEMA = "tenant.v1"
METRICS = ("cpuRequestCores", "memoryRequestGi", "storageGi")


def fetch_ops_portal():
    mode = env("OPS_PORTAL_MODE", "fixture")
    if mode == "fixture":
        with open(env("OPS_PORTAL_FIXTURE", "/fixture/tenants.json")) as f:
            tenants = json.load(f)
        for t in tenants:
            t.setdefault("collectedAt", now())
        return {"schema": SCHEMA, "tenants": tenants}
    if mode == "http":
        # TODO real Ops portal API. Needed from the portal team: base URL (+ CA), auth method (token/OIDC client
        # credentials/mTLS), paging scheme, the field mapping to tenant.v1 (opsPortalId, name, department,
        # focalPoints[], namespaces[{name,cluster,cpuRequestCores,memoryRequestGi,storageGi,pods}]), whether usage
        # is request-based or live, and an authoritative collectedAt timestamp (keeps re-runs idempotent).
        raise NotImplementedError("OPS_PORTAL_MODE=http: Ops portal API not available yet, see TODO in ops_portal_sync.py")
    raise RuntimeError(f"unknown OPS_PORTAL_MODE {mode!r}")


def num(v):
    return round(float(v or 0), 3)


def patch(path, rid, cur, want, dry, what):
    """PATCH only the fields that differ; returns True when something changed."""
    diff = {k: v for k, v in want.items() if (num(cur.get(k)) != num(v) if isinstance(v, (int, float)) and not isinstance(v, bool)
                                              else cur.get(k) != v)}
    if not diff:
        return False
    log(f"{'[dry-run] ' if dry else ''}{what}: {', '.join(f'{k}={v}' for k, v in diff.items())}")
    changed()
    if not dry:
        tw("PATCH", f"{path}/{rid}", diff)
    return True


def load(doc, dry):
    if doc.get("schema") != SCHEMA:
        raise RuntimeError(f"expected schema {SCHEMA}, got {doc.get('schema')!r}")
    tenants = doc["tenants"]
    if not tenants:
        raise RuntimeError("portal returned 0 tenants; refusing to deactivate all namespaces")
    tag = "[dry-run] " if dry else ""
    companies = tw_all("/rest/companies", "companies")
    by_portal = {c["opsPortalId"]: c for c in companies if c.get("opsPortalId")}
    by_name = {c["name"].strip().lower(): c for c in companies}
    people = tw_people_by_email()
    ns_idx = {(n["companyId"], n.get("cluster"), n["name"]): n for n in tw_all("/rest/namespaces", "namespaces") if n.get("companyId")}
    seen = set()

    for t in tenants:
        spaces = t.get("namespaces") or []
        roll = {"namespaceCount": len(spaces), "usageUpdatedAt": t["collectedAt"],
                **{m: sum(num(n.get(m)) for n in spaces) for m in METRICS}}
        c = by_portal.get(t["opsPortalId"]) or by_name.get(t["name"].strip().lower())
        if c is None:
            log(f"{tag}company created: {t['name']} ({t['opsPortalId']}), syncToGitlab=false")
            changed()
            if dry:
                c = {"id": "dry-" + t["opsPortalId"]}
            else:
                c = tw_create("companies", "company", {"name": t["name"], "syncToGitlab": False,
                                                       "opsPortalId": t["opsPortalId"], **roll})
                by_portal[t["opsPortalId"]] = c
        elif not dry or not c["id"].startswith("dry-"):
            want = dict(roll, opsPortalId=t["opsPortalId"])
            cur = dict(c, usageUpdatedAt=(c.get("usageUpdatedAt") or "")[:19] + "Z" if c.get("usageUpdatedAt") else None)
            want["usageUpdatedAt"] = want["usageUpdatedAt"][:19] + "Z"
            patch("/rest/companies", c["id"], cur, want, dry, f"company {c['name']}")
        cname = c.get("name") or t["name"]
        for fp in t.get("focalPoints") or []:
            email = fp["email"].strip().lower()
            p = people.get(email)
            if p is None:
                log(f"{tag}person created: {email} -> {cname}")
                changed()
                if not dry:
                    p = tw_create("people", "person", {"name": {"firstName": fp.get("firstName", ""), "lastName": fp.get("lastName", "")},
                                                       "emails": {"primaryEmail": email}, "companyId": c["id"]})
                    people[email] = p
            elif not p.get("companyId") and not c["id"].startswith("dry-"):
                patch("/rest/people", p["id"], p, {"companyId": c["id"]}, dry, f"person {email} linked to {cname}")
            elif p.get("companyId") != c["id"]:
                log(f"person {email} belongs to another company, left alone")
        for n in spaces:
            key = (c["id"], n["cluster"], n["name"])
            seen.add(key)
            want = {"name": n["name"], "cluster": n["cluster"], "active": True, "lastSeen": t["collectedAt"][:19] + "Z",
                    **{m: n.get(m, 0) for m in METRICS}, "pods": n.get("pods", 0)}
            cur = ns_idx.get(key)
            if cur is None:
                log(f"{tag}namespace created: {cname}/{n['cluster']}/{n['name']}")
                changed()
                if not dry:
                    ns_idx[key] = tw_create("namespaces", "namespace", dict(want, companyId=c["id"]))
            else:
                cur = dict(cur, lastSeen=(cur.get("lastSeen") or "")[:19] + "Z")
                patch("/rest/namespaces", cur["id"], cur, want, dry, f"namespace {n['name']}")

    for key, n in ns_idx.items():
        if key not in seen and n.get("active"):
            patch("/rest/namespaces", n["id"], n, {"active": False}, dry, f"namespace {n['name']} gone from portal")
    log(f"{tag}summary: tenants={len(tenants)} namespaces={len(seen)}")
    return len(tenants)


if __name__ == "__main__":
    cli_ingest("OPS_PORTAL", fetch_ops_portal, load)
