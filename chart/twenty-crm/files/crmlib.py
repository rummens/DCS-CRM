"""Shared helpers for the CRM jobs (GitLab sync, Google Forms ingest, Ops portal ingest). Python 3 stdlib only.

Env: TWENTY_URL, TWENTY_API_KEY, TWENTY_CA_BUNDLE (optional), SYNC_INTERVAL_MINUTES (10), RUN_HISTORY (200 per job).
A job = a script that calls cli()/cli_ingest(). Every job records its runs as `syncRun` records in Twenty
(jobType select GITLAB / GOOGLE_FORMS / OPS_PORTAL); a record with status REQUESTED is a "sync now" request.
"""
import argparse, calendar, json, os, ssl, sys, time, traceback
import urllib.error, urllib.parse, urllib.request

CFG = {}
STATS = {"changes": 0, "errors": 0}
LOG = []
RAW = []   # raw detail: every HTTP call, retries, tracebacks (never tokens)
RUNS = "/rest/syncRuns"


def env(k, d=None, req=False):
    v = (os.environ.get(k) or d or "").strip() or None  # strip stray newlines from secrets
    if req and not v:
        raise RuntimeError(f"missing env {k}")   # not sys.exit: tick() must still record the failed run
    return v


def ssl_ctx(var):
    return ssl.create_default_context(cafile=env(var)) if env(var) else ssl.create_default_context()


def log(msg):
    LOG.append(msg)
    print(msg, flush=True)


def err(msg):
    STATS["errors"] += 1
    LOG.append("ERROR " + msg)
    print("ERROR " + msg, file=sys.stderr, flush=True)


def changed(n=1):
    STATS["changes"] += n


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def call(method, url, headers, body=None, tries=5, ctx=None, raw_body=None):
    """HTTP with 429/5xx backoff. body = JSON-encoded; raw_body = bytes (e.g. form posts, send own Content-Type)."""
    data = raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else None)
    h = dict(headers, **({"Content-Type": "application/json"} if body is not None else {}))
    for attempt in range(tries):
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=60) as r:   # honours HTTPS_PROXY / NO_PROXY
                raw = r.read()
                RAW.append(f"{method} {url.split('?')[0]} -> {r.status} {int((time.time() - t0) * 1000)}ms {len(raw)}B")
                return (json.loads(raw) if raw else None), r.headers
        except urllib.error.HTTPError as e:
            RAW.append(f"{method} {url.split('?')[0]} -> {e.code} {int((time.time() - t0) * 1000)}ms attempt {attempt + 1}/{tries}")
            if e.code == 429 or e.code >= 502:
                wait = int(e.headers.get("Retry-After", 2 ** attempt * 2))
                log(f"WARN {e.code} on {method} {url.split('?')[0]}, retry in {wait}s")
                time.sleep(wait)
                continue
            raise RuntimeError(f"{method} {url.split('?')[0]} -> {e.code} {e.read()[:300]!r}")
        except urllib.error.URLError as e:
            RAW.append(f"{method} {url.split('?')[0]} -> {e.reason} attempt {attempt + 1}/{tries}")
            if attempt == tries - 1:
                raise RuntimeError(f"{method} {url.split('?')[0]} -> {e}")
            time.sleep(2 ** attempt)
    raise RuntimeError(f"{method} {url}: retries exhausted")


# ---------- Twenty ----------
def configure_twenty():
    CFG.update(tw_ctx=ssl_ctx("TWENTY_CA_BUNDLE"), tw_api=env("TWENTY_URL", req=True).rstrip("/"),
               tw_key=env("TWENTY_API_KEY", req=True))


def tw(method, path, body=None, params=None):
    url = CFG["tw_api"] + path + ("?" + urllib.parse.urlencode(params) if params else "")
    return call(method, url, {"Authorization": "Bearer " + CFG["tw_key"]}, body, ctx=CFG["tw_ctx"])[0]


def tw_all(path, key, params=None):
    """All records of /rest/<plural> (cursor paging)."""
    out, cursor = [], None
    while True:
        p = dict(params or {}, limit=60)
        if cursor:
            p["starting_after"] = cursor
        d = tw("GET", path, params=p)
        out += d["data"][key]
        pi = d.get("pageInfo", {})
        if not pi.get("hasNextPage"):
            return out
        cursor = pi["endCursor"]


def tw_create(plural, singular, body):
    """POST /rest/<plural>; returns the new record."""
    d = tw("POST", f"/rest/{plural}", body)["data"]
    return d["create" + singular[0].upper() + singular[1:]]


def tw_companies():
    return tw_all("/rest/companies", "companies")


def tw_people_by_email():
    """{lower-case email: person} over primary + additional emails."""
    out = {}
    for p in tw_all("/rest/people", "people"):
        e = p.get("emails") or {}
        for a in [e.get("primaryEmail")] + (e.get("additionalEmails") or []):
            if a:
                out[a.strip().lower()] = p
    return out


# ---------- run records (UI: status, logs, "sync now") ----------
def tick(job, run):
    """Cron entry (every minute). Runs `run()` when a syncRun of this job has status REQUESTED, or when the last
    run of this job is older than SYNC_INTERVAL_MINUTES. `run()` returns the number of items seen."""
    interval = int(env("SYNC_INTERVAL_MINUTES", "10"))
    flt = lambda extra="": {"filter": f"and(jobType[eq]:{job}{extra})"}
    runs = lambda p: tw("GET", RUNS, params=p)["data"]["syncRuns"]
    reqs = runs(dict(flt(",status[eq]:REQUESTED"), order_by="createdAt[AscNullsLast]", limit=20))
    if reqs:
        recs, trigger = reqs, "MANUAL"
    else:
        last = runs(dict(flt(), order_by="createdAt[DescNullsLast]", limit=1))
        if last:
            age = time.time() - calendar.timegm(time.strptime(last[0]["createdAt"][:19], "%Y-%m-%dT%H:%M:%S"))
            if age < interval * 60 - 30:
                return 0
        r = tw_create("syncRuns", "syncRun", {"name": f"{job} {now()} (schedule)", "jobType": job,
                                              "status": "RUNNING", "trigger": "SCHEDULE"})
        recs, trigger = [r], "SCHEDULE"
    t0 = time.time()
    for r in recs:
        tw("PATCH", f"{RUNS}/{r['id']}", {"status": "RUNNING", "result": "PENDING", "trigger": trigger, "startedAt": now()})
    try:
        seen = run()
        status = "FAILED" if STATS["errors"] else "SUCCESS"
    except Exception as e:  # noqa: BLE001 - record any failure in the UI
        err(f"{type(e).__name__}: {e}")
        RAW.append(traceback.format_exc())
        seen, status = 0, "FAILED"
    text = "\n".join(LOG)
    if len(text) > 15000:
        text = text[:15000] + "\n... truncated"
    raw = f"pod: {os.environ.get('HOSTNAME', '?')} (oc logs -n <ns> <pod> / job logs while it exists)\n" + "\n".join(RAW)
    if len(raw) > 60000:
        raw = raw[:60000] + "\n... truncated"
    for r in recs:
        tw("PATCH", f"{RUNS}/{r['id']}", {"rawLog": raw, "status": status, "result": "FAILED" if status == "FAILED" else "PASSED", "finishedAt": now(),
                                          "durationSeconds": round(time.time() - t0, 1), "itemsSeen": seen,
                                          "changes": STATS["changes"], "errors": STATS["errors"], "log": text})
    prune(job)
    return 1 if status == "FAILED" else 0


def prune(job):
    keep = int(env("RUN_HISTORY", "200"))
    ids = [x["id"] for x in tw_all(RUNS, "syncRuns", {"filter": f"and(jobType[eq]:{job})", "order_by": "createdAt[DescNullsLast]"})]
    for rid in ids[keep:]:
        tw("DELETE", f"{RUNS}/{rid}")


# ---------- CLI ----------
def cli(job, run, extra=None, no_twenty=lambda a: False):
    """Standard entrypoint. run(args) -> items seen. Flags: --dry-run, --tick (+ whatever `extra` adds)."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")
    ap.add_argument("--tick", action="store_true", help="cron mode: honour 'sync now' requests, record runs in Twenty")
    if extra:
        extra(ap)
    a = ap.parse_args()
    try:
        if not no_twenty(a):
            configure_twenty()
        if a.tick:
            sys.exit(tick(job, lambda: run(a)))
        run(a)
        sys.exit(1 if STATS["errors"] else 0)
    except RuntimeError as e:
        err(str(e))
        sys.exit(1)


def cli_ingest(job, fetch, load):
    """Ingest job = fetch() -> normalized dict/list (source side) + load(doc, dry) -> items seen (Twenty side).
    Flags: --fetch-only --out FILE (no Twenty needed), --from-file FILE (skip fetch), --dry-run, --tick."""
    def extra(ap):
        ap.add_argument("--fetch-only", action="store_true", help="only fetch + write normalized JSON (needs --out)")
        ap.add_argument("--out", help="file for --fetch-only")
        ap.add_argument("--from-file", help="import this normalized JSON instead of fetching")

    def run(a):
        if a.from_file:
            with open(a.from_file) as f:
                doc = json.load(f)
        else:
            doc = fetch()
        if a.fetch_only:
            if not a.out:
                sys.exit("--fetch-only needs --out FILE")
            with open(a.out, "w") as f:
                json.dump(doc, f, indent=2, ensure_ascii=False)
            log(f"fetched -> {a.out}")
            return 0
        return load(doc, a.dry_run)

    cli(job, run, extra, no_twenty=lambda a: a.fetch_only)
