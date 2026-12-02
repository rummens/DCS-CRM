#!/usr/bin/env python3
"""One-way sync: Twenty companies -> GitLab group labels + managed "Customers" block on issues.

Twenty is the source of customers, GitLab the source of issues. No issue data is copied to Twenty.
Python 3 stdlib only. Idempotent. Use --dry-run to print the plan without writing.

Env: GITLAB_URL (default https://gitlab.com), GITLAB_GROUP, GITLAB_TOKEN, TWENTY_URL, TWENTY_PUBLIC_URL,
     TWENTY_API_KEY, LABEL_PREFIX (default customer/), LABEL_COLOR (default #1f75cb),
     GITLAB_CA_BUNDLE / TWENTY_CA_BUNDLE (optional custom CA files), SYNC_INTERVAL_MINUTES (10), RUN_HISTORY (200).
Modes: default = one sync; --dry-run = plan only; --tick = cron mode with run records and "sync now" in Twenty.
"""
import argparse, calendar, json, traceback, os, re, ssl, sys, time, unicodedata
import urllib.error, urllib.parse, urllib.request

START, END = "<!-- crm:start -->", "<!-- crm:end -->"
BLOCK_RE = re.compile(re.escape(START) + r".*?" + re.escape(END) + r"\n*", re.S)

def env(k, d=None, req=False):
    v = (os.environ.get(k) or d or "").strip() or None  # strip stray newlines from secrets
    if req and not v:
        sys.exit(f"missing env {k}")
    return v

CFG = {}
STATS = {"changes": 0, "errors": 0}
LOG = []
RAW = []   # raw detail: every HTTP call, retries, tracebacks (never tokens)

def log(msg):
    LOG.append(msg)
    print(msg, flush=True)

def err(msg):
    STATS["errors"] += 1
    LOG.append("ERROR " + msg)
    print("ERROR " + msg, file=sys.stderr, flush=True)

def call(method, url, headers, body=None, tries=5, ctx=None):
    data = json.dumps(body).encode() if body is not None else None
    h = dict(headers, **({"Content-Type": "application/json"} if data else {}))
    for attempt in range(tries):
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=60) as r:
                raw = r.read()
                RAW.append(f"{method} {url} -> {r.status} {int((time.time() - t0) * 1000)}ms {len(raw)}B")
                return (json.loads(raw) if raw else None), r.headers
        except urllib.error.HTTPError as e:
            RAW.append(f"{method} {url} -> {e.code} {int((time.time() - t0) * 1000)}ms attempt {attempt + 1}/{tries}")
            if e.code == 429 or e.code >= 502:
                wait = int(e.headers.get("Retry-After", 2 ** attempt * 2))
                log(f"WARN {e.code} on {method} {url}, retry in {wait}s")
                time.sleep(wait)
                continue
            raise RuntimeError(f"{method} {url} -> {e.code} {e.read()[:300]!r}")
        except urllib.error.URLError as e:
            RAW.append(f"{method} {url} -> {e.reason} attempt {attempt + 1}/{tries}")
            if attempt == tries - 1:
                raise RuntimeError(f"{method} {url} -> {e}")
            time.sleep(2 ** attempt)
    raise RuntimeError(f"{method} {url}: retries exhausted")

# ---------- GitLab ----------
def gl(method, path, body=None, params=None):
    url = CFG["gl_api"] + path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
    return call(method, url, {"PRIVATE-TOKEN": CFG["gl_token"]}, body, ctx=CFG["gl_ctx"])

def gl_paged(path, params=None):
    page, out = 1, []
    while page:
        data, h = gl("GET", path, params=dict(params or {}, per_page=100, page=page))
        out += data
        page = int(h["X-Next-Page"]) if h.get("X-Next-Page") else 0
    return out

# ---------- Twenty ----------
def tw(method, path, body=None, params=None):
    url = CFG["tw_api"] + path + ("?" + urllib.parse.urlencode(params) if params else "")
    return call(method, url, {"Authorization": "Bearer " + CFG["tw_key"]}, body, ctx=CFG["tw_ctx"])[0]

def tw_companies():
    out, cursor = [], None
    while True:
        p = {"limit": 60}
        if cursor:
            p["starting_after"] = cursor
        d = tw("GET", "/rest/companies", params=p)
        out += d["data"]["companies"]
        pi = d.get("pageInfo", {})
        if not pi.get("hasNextPage"):
            return out
        cursor = pi["endCursor"]

def slugify(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")

# ---------- block ----------
def render_block(custs):
    n = len(custs)
    rows = "\n".join(
        f'> | 🏢 **{c["name"]}** | [🔗 Open in Twenty]({c["url"]}) | ~"{c["label"]}" |' for c in custs)
    return (f"{START}\n> ### 🤝 Customers\n"
            f"> {n} customer{'s' if n != 1 else ''} need{'' if n != 1 else 's'} this. "
            f"_Managed by the CRM sync; edits inside this block are overwritten._\n>\n"
            f"> | Customer | CRM | Label |\n> |:--|:--|:--|\n{rows}\n{END}\n\n")

def strip_blocks(text):
    """Remove all managed blocks, also damaged ones (missing end marker, duplicates, stray markers)."""
    text = BLOCK_RE.sub("", text)                    # intact blocks (all of them)
    # start marker without end: drop it and the quoted (">") lines that follow
    text = re.sub(re.escape(START) + r"\n(?:>.*\n?)*\n*", "", text)
    # block whose start marker was deleted: heading + quoted lines
    text = re.sub(r"^> ### \U0001F91D Customers\n(?:>.*\n?)*\n*", "", text, flags=re.M)
    return text.replace(END, "").lstrip("\n")        # stray end marker

def new_description(old, custs):
    base = strip_blocks(old or "")
    return (render_block(custs) + base) if custs else base

# ---------- run records in Twenty (UI: status, logs, "sync now") ----------
RUNS = "/rest/gitlabSyncRuns"

def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

def run_list(params):
    return tw("GET", RUNS, params=params)["data"]["gitlabSyncRuns"]

def run_update(rid, body):
    tw("PATCH", f"{RUNS}/{rid}", body)

def tick():
    """Cron entry (every minute). Runs when a record has status REQUESTED, or when the last run is older than
    SYNC_INTERVAL_MINUTES. Every run is recorded as a GitLab sync run in Twenty."""
    interval = int(env("SYNC_INTERVAL_MINUTES", "10"))
    reqs = run_list({"filter": "status[eq]:REQUESTED", "order_by": "createdAt[AscNullsLast]", "limit": 20})
    if reqs:
        recs, trigger = reqs, "MANUAL"
    else:
        last = run_list({"order_by": "createdAt[DescNullsLast]", "limit": 1})
        if last:
            age = time.time() - calendar.timegm(time.strptime(last[0]["createdAt"][:19], "%Y-%m-%dT%H:%M:%S"))
            if age < interval * 60 - 30:
                return 0
        r = tw("POST", RUNS, {"name": "Run " + now() + " (schedule)", "status": "RUNNING", "trigger": "SCHEDULE"})
        recs, trigger = [{"id": r["data"]["createGitlabSyncRun"]["id"]}], "SCHEDULE"
    t0 = time.time()
    for r in recs:
        run_update(r["id"], {"status": "RUNNING", "trigger": trigger, "startedAt": now()})
    try:
        stats = sync(False)
        status = "FAILED" if stats["errors"] else "SUCCESS"
    except Exception as e:  # noqa: BLE001 - record any failure in the UI
        err(f"{type(e).__name__}: {e}")
        RAW.append(traceback.format_exc())
        stats, status = {"customers": 0, "issues": 0, "changes": STATS["changes"], "errors": STATS["errors"]}, "FAILED"
    text = "\n".join(LOG)
    if len(text) > 15000:
        text = text[:15000] + "\n... truncated"
    raw = f"pod: {os.environ.get('HOSTNAME', '?')} (oc logs -n <ns> <pod> / job logs while it exists)\n" + "\n".join(RAW)
    if len(raw) > 60000:
        raw = raw[:60000] + "\n... truncated"
    for r in recs:
        run_update(r["id"], {"rawLog": raw, "status": status, "finishedAt": now(), "durationSeconds": round(time.time() - t0, 1),
                             "customers": stats["customers"], "issuesSeen": stats["issues"],
                             "changes": stats["changes"], "errors": stats["errors"], "log": text})
    keep = int(env("RUN_HISTORY", "200"))
    page = tw("GET", RUNS, params={"order_by": "createdAt[DescNullsLast]", "limit": 60})
    ids = [x["id"] for x in page["data"]["gitlabSyncRuns"]]
    cursor = page.get("pageInfo", {})
    while cursor.get("hasNextPage") and len(ids) < keep + 60:
        page = tw("GET", RUNS, params={"order_by": "createdAt[DescNullsLast]", "limit": 60,
                                       "starting_after": cursor["endCursor"]})
        ids += [x["id"] for x in page["data"]["gitlabSyncRuns"]]
        cursor = page.get("pageInfo", {})
    for rid in ids[keep:]:
        tw("DELETE", f"{RUNS}/{rid}")
    return 1 if status == "FAILED" else 0

# ---------- main ----------
def configure():
    ctx = lambda k: ssl.create_default_context(cafile=env(k)) if env(k) else ssl.create_default_context()
    CFG.update(
        gl_ctx=ctx("GITLAB_CA_BUNDLE"), tw_ctx=ctx("TWENTY_CA_BUNDLE"),
        gl_api=env("GITLAB_URL", "https://gitlab.com").rstrip("/") + "/api/v4",
        gl_web=env("GITLAB_URL", "https://gitlab.com").rstrip("/"),
        group=env("GITLAB_GROUP", req=True), gl_token=env("GITLAB_TOKEN", req=True),
        tw_api=env("TWENTY_URL", req=True).rstrip("/"), tw_pub=env("TWENTY_PUBLIC_URL", req=True).rstrip("/"),
        tw_key=env("TWENTY_API_KEY", req=True), prefix=env("LABEL_PREFIX", "customer/"),
        color=env("LABEL_COLOR", "#1f75cb"))

def sync(dry):
    tag = "[dry-run] " if dry else ""
    gid = urllib.parse.quote(CFG["group"], safe="")

    # 1. customers from Twenty
    custs, seen = [], {}
    for c in tw_companies():
        if not c.get("syncToGitlab"):
            continue
        label = (c.get("gitlabLabel") or "").strip()
        if not label:
            label = CFG["prefix"] + slugify(c["name"])
            log(f"{tag}twenty: set gitlabLabel of '{c['name']}' = {label}")
            STATS["changes"] += 1
            if not dry:
                tw("PATCH", f"/rest/companies/{c['id']}", {"gitlabLabel": label})
        if label in seen:
            err(f"label {label} used by '{seen[label]}' and '{c['name']}', skipping the latter")
            continue
        seen[label] = c["name"]
        url = f"{CFG['tw_pub']}/object/company/{c['id']}"
        custs.append({"id": c["id"], "name": c["name"], "label": label, "url": url,
                      "links": c.get("gitlabIssues") or {}})
    log(f"{len(custs)} customer(s) with syncToGitlab=true")

    # 2. group labels
    existing = {l["name"]: l for l in gl_paged(f"/groups/{gid}/labels", {"only_group_labels": "true"})}
    for c in custs:
        desc = f"{c['name']} – {c['url']}"
        l = existing.get(c["label"])
        if not l:
            log(f"{tag}label created: {c['label']}")
            STATS["changes"] += 1
            if not dry:
                gl("POST", f"/groups/{gid}/labels", {"name": c["label"], "color": CFG["color"], "description": desc})
        elif (l.get("description") or "") != desc:
            log(f"{tag}label description updated: {c['label']}")
            STATS["changes"] += 1
            if not dry:
                gl("PUT", f"/groups/{gid}/labels/{l['id']}", {"description": desc})
        # back-link in Twenty: filtered group issue list (URL only)
        link = f"{CFG['gl_web']}/groups/{CFG['group']}/-/issues?" + urllib.parse.urlencode(
            {"label_name[]": c["label"], "state": "all"}, safe="[]")
        if (c["links"].get("primaryLinkUrl") or "") != link:
            log(f"{tag}twenty: gitlabIssues link set for '{c['name']}'")
            STATS["changes"] += 1
            if not dry:
                tw("PATCH", f"/rest/companies/{c['id']}",
                   {"gitlabIssues": {"primaryLinkUrl": link, "primaryLinkLabel": "GitLab issues", "secondaryLinks": []}})

    # 3. issues: those carrying a customer label, plus those already holding a managed block
    issues = {}
    for c in custs:
        for i in gl_paged(f"/groups/{gid}/issues", {"labels": c["label"], "scope": "all", "state": "all"}):
            issues[(i["project_id"], i["iid"])] = i
    for i in gl_paged(f"/groups/{gid}/issues", {"search": "crm:start", "in": "description", "scope": "all", "state": "all"}):
        if START in (i.get("description") or ""):
            issues[(i["project_id"], i["iid"])] = i
    by_label = {c["label"]: c for c in custs}
    updated = 0
    for (pid, iid), i in sorted(issues.items()):
        mine = sorted((by_label[l] for l in i.get("labels", []) if l in by_label), key=lambda c: c["name"].lower())
        old = i.get("description") or ""
        new = new_description(old, mine)
        if new == old:
            continue
        updated += 1
        STATS["changes"] += 1
        log(f"{tag}issue {i['references']['full']} block {'set: ' + ', '.join(c['name'] for c in mine) if mine else 'removed'}")
        if not dry:
            try:
                gl("PUT", f"/projects/{pid}/issues/{iid}", {"description": new})
            except RuntimeError as e:
                err(str(e))
    log(f"{tag}summary: customers={len(custs)} issues_seen={len(issues)} issues_changed={updated} "
        f"changes={STATS['changes']} errors={STATS['errors']}")
    return {"customers": len(custs), "issues": len(issues), "changes": STATS["changes"], "errors": STATS["errors"]}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--tick", action="store_true", help="cron mode: honour 'sync now' requests, record runs in Twenty")
    a = ap.parse_args()
    configure()
    if a.tick:
        sys.exit(tick())
    sys.exit(1 if sync(a.dry_run)["errors"] else 0)

if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        err(str(e))
        sys.exit(1)
