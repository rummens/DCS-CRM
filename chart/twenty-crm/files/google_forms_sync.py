#!/usr/bin/env python3
"""Google Forms sign-ups -> Twenty `signup` records. Stdlib + the `openssl` CLI only (RS256 JWT signing).

Source = the form's linked Google Sheet, read with the Sheets API v4 and a service account (sheet shared read-only
with the service account's e-mail). Egress: oauth2.googleapis.com, sheets.googleapis.com (HTTPS_PROXY is honoured).
  fetch_google_forms() -> {"schema": "signup.v1", "signups": [...]}   (source side)
  load(doc, dry)       -> upsert into Twenty                            (source-agnostic)
Run:  --dry-run | --fetch-only --out x.json | --from-file x.json | --tick
Env:  GOOGLE_SA_FILE (service-account JSON, default /secrets/google/sa.json), GOOGLE_SHEET_ID, GOOGLE_SHEET_RANGE
      (tab name, default "Form Responses 1"), GOOGLE_FORMS_COLUMNS (JSON: normalized field -> sheet header, e.g.
      {"timestamp":"Timestamp","email":"Email Address","firstName":"First name","lastName":"Last name",
       "department":"Department","needs":"What do you need?"}) + common crmlib env.
A sign-up never creates a Company: a human triages (status, Company, syncToGitlab).
"""
import base64, hashlib, json, os, subprocess, sys, tempfile, time, urllib.parse
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # python -I drops the script dir
from crmlib import call, changed, cli_ingest, env, log, tw, tw_all, tw_create, tw_people_by_email

SCHEMA = "signup.v1"
SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def access_token():
    with open(env("GOOGLE_SA_FILE", "/secrets/google/sa.json")) as f:
        sa = json.load(f)
    uri = sa.get("token_uri", "https://oauth2.googleapis.com/token")
    t = int(time.time())
    head = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = b64(json.dumps({"iss": sa["client_email"], "scope": SCOPE, "aud": uri, "iat": t, "exp": t + 3600}).encode())
    signing_input = f"{head}.{claims}".encode()
    with tempfile.NamedTemporaryFile("w", suffix=".pem") as k:   # 0600, removed on close
        k.write(sa["private_key"])
        k.flush()
        sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", k.name], input=signing_input,
                             capture_output=True, check=True).stdout
    form = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                   "assertion": f"{head}.{claims}.{b64(sig)}"}).encode()
    d, _ = call("POST", uri, {"Content-Type": "application/x-www-form-urlencoded"}, raw_body=form)
    return d["access_token"]


def serial_to_iso(v, tz):
    """Sheets date serial (days since 1899-12-30, spreadsheet time zone) -> UTC ISO string."""
    local = datetime(1899, 12, 30) + timedelta(days=float(v))
    local = local.replace(microsecond=0)
    try:
        from zoneinfo import ZoneInfo
        local = local.replace(tzinfo=ZoneInfo(tz))
    except Exception:  # noqa: BLE001 - no tzdata: treat as UTC
        log(f"WARN no tz data for {tz!r}, timestamps taken as UTC")
        local = local.replace(tzinfo=timezone.utc)
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rows_to_signups(rows, cols, tz):
    if not rows:
        return []
    head = [h.strip().lower() for h in rows[0]]
    idx = {}
    for field, header in cols.items():
        if header.strip().lower() not in head:
            raise RuntimeError(f"column {header!r} (for {field}) not found in sheet header {rows[0]}")
        idx[field] = head.index(header.strip().lower())
    out = []
    for r in rows[1:]:
        r = r + [""] * (len(rows[0]) - len(r))
        get = lambda f: str(r[idx[f]]).strip() if f in idx else ""
        email, ts = get("email").lower(), r[idx["timestamp"]]
        if not email or ts == "":
            continue
        try:
            submitted = serial_to_iso(ts, tz)
        except (TypeError, ValueError):
            submitted = None   # hand-edited cell; sourceId still uses the raw value
        out.append({"sourceId": hashlib.sha256((str(ts) + email).encode()).hexdigest(), "submittedAt": submitted,
                    "email": email, "firstName": get("firstName"), "lastName": get("lastName"),
                    "department": get("department"), "needs": get("needs"),
                    "raw": {h: str(v) for h, v in zip(rows[0], r)}})
    return out


def fetch_google_forms():
    sheet = env("GOOGLE_SHEET_ID", req=True)
    cols = json.loads(env("GOOGLE_FORMS_COLUMNS", req=True))
    tok = {"Authorization": "Bearer " + access_token()}
    base = "https://sheets.googleapis.com/v4/spreadsheets/" + urllib.parse.quote(sheet, safe="")
    tz = call("GET", base + "?fields=properties.timeZone", tok)[0]["properties"].get("timeZone", "UTC")
    rng = urllib.parse.quote(env("GOOGLE_SHEET_RANGE", "Form Responses 1"), safe="")
    d, _ = call("GET", f"{base}/values/{rng}?" + urllib.parse.urlencode(
        {"valueRenderOption": "UNFORMATTED_VALUE", "dateTimeRenderOption": "SERIAL_NUMBER"}), tok)
    return {"schema": SCHEMA, "signups": rows_to_signups(d.get("values", []), cols, tz)}


def load(doc, dry):
    if doc.get("schema") != SCHEMA:
        raise RuntimeError(f"expected schema {SCHEMA}, got {doc.get('schema')!r}")
    tag = "[dry-run] " if dry else ""
    known = {s["sourceId"] for s in tw_all("/rest/signups", "signups") if s.get("sourceId")}
    people = tw_people_by_email()
    new = 0
    for s in doc["signups"]:
        if s["sourceId"] in known:
            continue
        known.add(s["sourceId"])
        p = people.get(s["email"])
        log(f"{tag}signup {s['email']} ({s['submittedAt']}) -> {'existing person' if p else 'new person'}")
        new += 1
        changed()
        if dry:
            continue
        if p is None:
            p = people[s["email"]] = tw_create("people", "person", {
                "name": {"firstName": s["firstName"], "lastName": s["lastName"]}, "emails": {"primaryEmail": s["email"]}})
        tw_create("signups", "signup", {
            "name": f"{s['firstName']} {s['lastName']}".strip() or s["email"], "sourceId": s["sourceId"],
            "submittedAt": s["submittedAt"], "department": s["department"], "needs": {"markdown": s["needs"]},
            "rawAnswers": json.dumps(s["raw"], ensure_ascii=False), "status": "NEW", "personId": p["id"]})
    log(f"{tag}summary: rows={len(doc['signups'])} new={new}")
    return len(doc["signups"])


if __name__ == "__main__":
    cli_ingest("GOOGLE_FORMS", fetch_google_forms, load)
