#!/usr/bin/env python3
"""One-way sync: Twenty companies -> GitLab group labels + managed "Customers" block on issues.

Twenty is the source of customers, GitLab the source of issues. No issue data is copied to Twenty.
Python 3 stdlib only. Idempotent. Use --dry-run to print the plan without writing.

Env: GITLAB_URL (default https://gitlab.com), GITLAB_GROUP, GITLAB_TOKEN, TWENTY_URL, TWENTY_PUBLIC_URL,
     TWENTY_API_KEY, LABEL_PREFIX (default customer/), LABEL_COLOR (default #1f75cb),
     GITLAB_CA_BUNDLE / TWENTY_CA_BUNDLE (optional custom CA files), SYNC_INTERVAL_MINUTES (10), RUN_HISTORY (200).
Modes: default = one sync; --dry-run = plan only; --tick = cron mode with run records and "sync now" in Twenty.
"""
import os, re, ssl, sys, unicodedata, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # python -I drops the script dir
from crmlib import CFG, STATS, cli, env, err, log, call, ssl_ctx, tw, tw_companies, changed

START, END = "<!-- crm:start -->", "<!-- crm:end -->"
BLOCK_RE = re.compile(re.escape(START) + r".*?" + re.escape(END) + r"\n*", re.S)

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

def configure():
    CFG.update(gl_ctx=ssl_ctx("GITLAB_CA_BUNDLE"),
               gl_api=env("GITLAB_URL", "https://gitlab.com").rstrip("/") + "/api/v4",
               gl_web=env("GITLAB_URL", "https://gitlab.com").rstrip("/"),
               group=env("GITLAB_GROUP", req=True), gl_token=env("GITLAB_TOKEN", req=True),
               tw_pub=env("TWENTY_PUBLIC_URL", req=True).rstrip("/"), prefix=env("LABEL_PREFIX", "customer/"),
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
            changed()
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
            changed()
            if not dry:
                gl("POST", f"/groups/{gid}/labels", {"name": c["label"], "color": CFG["color"], "description": desc})
        elif (l.get("description") or "") != desc:
            log(f"{tag}label description updated: {c['label']}")
            changed()
            if not dry:
                gl("PUT", f"/groups/{gid}/labels/{l['id']}", {"description": desc})
        # back-link in Twenty: filtered group issue list (URL only)
        link = f"{CFG['gl_web']}/groups/{CFG['group']}/-/issues?" + urllib.parse.urlencode(
            {"label_name[]": c["label"], "state": "all"}, safe="[]")
        if (c["links"].get("primaryLinkUrl") or "") != link:
            log(f"{tag}twenty: gitlabIssues link set for '{c['name']}'")
            changed()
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
        changed()
        log(f"{tag}issue {i['references']['full']} block {'set: ' + ', '.join(c['name'] for c in mine) if mine else 'removed'}")
        if not dry:
            try:
                gl("PUT", f"/projects/{pid}/issues/{iid}", {"description": new})
            except RuntimeError as e:
                err(str(e))
    log(f"{tag}summary: customers={len(custs)} issues_seen={len(issues)} issues_changed={updated} "
        f"changes={STATS['changes']} errors={STATS['errors']}")
    return len(issues)

def run(a):
    configure()
    return sync(a.dry_run)

if __name__ == "__main__":
    cli("GITLAB", run)
