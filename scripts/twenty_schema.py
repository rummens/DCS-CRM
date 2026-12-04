#!/usr/bin/env python3
"""Idempotent: create the custom objects/fields the CRM jobs need in Twenty (metadata API). Stdlib only.
Run once per Twenty workspace (laptop or `oc exec` into any job pod), safe to re-run; existing items are skipped.

  TWENTY_URL=https://twenty.example TWENTY_API_KEY=... [TWENTY_CA_BUNDLE=ca.crt] python3 scripts/twenty_schema.py [--dry-run]

Company fields gitlabLabel/syncToGitlab/gitlabIssues (stage 2) are not covered here yet.
"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "chart", "twenty-crm", "files"))
from crmlib import configure_twenty, tw, log, changed, err

DRY = "--dry-run" in sys.argv
COL = ["blue", "orange", "green", "red", "gray", "purple", "turquoise", "yellow"]


def sel(name, label, values, default=None, icon="IconList"):
    """values: "VALUE" or ("VALUE", "Label", "color")."""
    vs = [v if isinstance(v, tuple) else (v, v.replace("_", " ").title(), COL[i % len(COL)]) for i, v in enumerate(values)]
    return dict(type="SELECT", name=name, label=label, icon=icon,
                options=[dict(label=l, value=v, color=c, position=i) for i, (v, l, c) in enumerate(vs)],
                **({"defaultValue": f"'{default}'"} if default else {}))


def f(type_, name, label, icon="IconHash", **kw):
    return dict(type=type_, name=name, label=label, icon=icon, **kw)


OBJECTS = {
    "syncRun": dict(labels=("Sync run", "Sync runs"), icon="IconRefresh", fields=[
        sel("jobType", "Source", [("GITLAB", "🦊 GitLab", "orange"), ("GOOGLE_FORMS", "📋 Google Forms", "green"),
                                  ("OPS_PORTAL", "🛠 Ops portal", "blue")], "GITLAB", "IconBriefcase"),
        sel("result", "Result", [("PENDING", "⏳ Pending", "gray"), ("PASSED", "✅ Passed", "green"), ("FAILED", "❌ Failed", "red")],
            "PENDING", "IconCircleCheck"),
        sel("status", "Status", ["REQUESTED", "RUNNING", "SUCCESS", "FAILED"], "REQUESTED", "IconActivity"),
        sel("trigger", "Trigger", ["MANUAL", "SCHEDULE"], "MANUAL", "IconBolt"),
        f("DATE_TIME", "startedAt", "Started", "IconClock"), f("DATE_TIME", "finishedAt", "Finished", "IconClock"),
        f("NUMBER", "durationSeconds", "Duration (s)"), f("NUMBER", "itemsSeen", "Items seen"),
        f("NUMBER", "changes", "Changes"), f("NUMBER", "errors", "Errors"),
        f("TEXT", "log", "Log", "IconFileText"), f("TEXT", "rawLog", "Raw log", "IconTerminal")],
        description="One record per job run. Create one with status REQUESTED and a job to trigger a sync now."),
    "signup": dict(labels=("Sign-up", "Sign-ups"), icon="IconUserPlus", fields=[
        f("DATE_TIME", "submittedAt", "Submitted", "IconClock"), f("TEXT", "department", "Department", "IconBuilding"),
        f("RICH_TEXT", "needs", "Needs", "IconFileText"), f("TEXT", "rawAnswers", "Raw answers", "IconCode"),
        f("TEXT", "sourceId", "Source ID", "IconKey", isUnique=True),
        sel("status", "Status", ["NEW", "ACCEPTED", "REJECTED", "DUPLICATE"], "NEW", "IconActivity")],
        description="Google Forms sign-up. Triage by hand: set status, link a Company, set syncToGitlab on it."),
    "tenant": dict(labels=("Tenant", "Tenants"), icon="IconHierarchy2", fields=[
        f("TEXT", "cluster", "Cluster", "IconServer"), f("TEXT", "siglum", "Siglum", "IconTag"),
        f("TEXT", "costCenter", "Cost center", "IconCoin"), f("TEXT", "requester", "Requester", "IconUser"),
        f("TEXT", "requestTicket", "Request ticket", "IconTicket"), f("BOOLEAN", "active", "Active", "IconCheck", defaultValue=True),
        sel("environment", "Environment", [("PROD", "🔴 PROD", "red"), ("DEV", "🟢 DEV", "green"), ("UNKNOWN", "⚪ Unknown", "gray")], "UNKNOWN", "IconFlask"),
        f("NUMBER", "namespaceCount", "Namespaces"), f("NUMBER", "capsuleCount", "Capsules"),
        f("NUMBER", "cpuRequestCores", "CPU requests (cores)"), f("NUMBER", "memoryRequestGi", "Memory requests (Gi)"),
        f("NUMBER", "storageGi", "Storage (Gi)"), f("NUMBER", "cpuLimitCores", "CPU limits (cores)"),
        f("NUMBER", "memoryLimitGi", "Memory limits (Gi)"), f("NUMBER", "gpuCount", "GPUs"),
        f("DATE_TIME", "usageUpdatedAt", "Usage updated", "IconClock")],
        description="Ops portal tenant. Written by the importer; link it to a Company by hand (or via Company siglum/cost centers)."),
    "namespace": dict(labels=("Namespace", "Namespaces"), icon="IconBox", fields=[
        f("TEXT", "cluster", "Cluster", "IconServer"), f("TEXT", "lifecycle", "Lifecycle", "IconRecycle"),
        f("TEXT", "siglum", "Siglum", "IconTag"), sel("environment", "Environment", [("PROD", "🔴 PROD", "red"), ("DEV", "🟢 DEV", "green"), ("UNKNOWN", "⚪ Unknown", "gray")], "UNKNOWN", "IconFlask"),
        f("BOOLEAN", "isDevspace", "Devspace", "IconCode"),
        f("BOOLEAN", "isCso", "CSO", "IconShield"), f("BOOLEAN", "active", "Active", "IconCheck", defaultValue=True),
        f("NUMBER", "cpuRequestCores", "CPU requests (cores)"), f("NUMBER", "memoryRequestGi", "Memory requests (Gi)"),
        f("NUMBER", "storageGi", "Storage (Gi)"), f("NUMBER", "cpuLimitCores", "CPU limits (cores)"),
        f("NUMBER", "memoryLimitGi", "Memory limits (Gi)"), f("NUMBER", "gpuCount", "GPUs"),
        f("TEXT", "gpuAllocationType", "GPU allocation type", "IconCpu"),
        f("TEXT", "unattributedReason", "Unattributed spend reason", "IconAlertTriangle"),
        f("DATE_TIME", "usageUpdatedAt", "Usage updated", "IconClock")],
        description="Ops portal namespace (latest snapshot). Written by the importer."),
    "tenantAccess": dict(labels=("Tenant access", "Tenant accesses"), plural="tenantAccesses", icon="IconKey", fields=[
        sel("accessRole", "Role", ["OWNER", "USER"], "USER", "IconUserShield"),
        f("NUMBER", "namespaceCount", "Namespaces"), f("BOOLEAN", "active", "Active", "IconCheck", defaultValue=True)],
        description="A Person's access to a Tenant (OWNER wins over USER). Written by the importer."),
}
COMPANY_FIELDS = [
    sel("customerStatus", "Customer status", [("NEW", "🆕 New", "blue"), ("POTENTIAL", "🎯 Potential", "yellow"),
                                              ("ONBOARDED", "✅ Onboarded", "green"), ("OFFBOARDED", "👋 Offboarded", "gray")],
        "NEW", "IconTargetArrow"),
    sel("origin", "Origin", [("MANUAL", "👤 Manual (see Created by)", "gray"), ("GOOGLE_FORMS", "📋 Google Forms", "green"),
                             ("OPS_PORTAL", "🛠 Ops portal", "blue"), ("GITLAB", "🦊 GitLab", "orange")], "MANUAL", "IconRoute"),
    f("TEXT", "sigla", "Sigla", "IconTag"), f("TEXT", "costCenters", "Cost centers", "IconCoin"),
    f("NUMBER", "namespaceCount", "Namespaces"), f("NUMBER", "cpuRequestCores", "CPU requests (cores)"),
    f("NUMBER", "memoryRequestGi", "Memory requests (Gi)"), f("NUMBER", "storageGi", "Storage (Gi)"),
    f("DATE_TIME", "usageUpdatedAt", "Usage updated", "IconClock")]
PERSON_FIELDS = [f("BOOLEAN", "opsPortalUser", "Ops portal user", "IconServer", defaultValue=False)]
# (object, field, label, icon) -> many-to-one to target, reverse one-to-many on target
RELATIONS = [("signup", "person", "Person", "IconUser", "person", "Sign-ups", "IconUserPlus"),
             ("signup", "company", "Company", "IconBuilding", "company", "Sign-ups", "IconUserPlus"),
             ("tenant", "company", "Company", "IconBuilding", "company", "Tenants", "IconHierarchy2"),
             ("namespace", "tenant", "Tenant", "IconHierarchy2", "tenant", "Namespaces", "IconBox"),
             ("namespace", "devspaceOwner", "Devspace owner", "IconUser", "person", "Devspaces", "IconCode"),
             ("tenantAccess", "person", "Person", "IconUser", "person", "Tenant access", "IconKey"),
             ("tenantAccess", "tenant", "Tenant", "IconHierarchy2", "tenant", "Access", "IconKey")]


def objects():
    return {o["nameSingular"]: o for o in tw("GET", "/rest/metadata/objects")["data"]}


def ensure_field(obj, spec):
    cur = next((x for x in obj["fields"] if x["name"] == spec["name"]), None)
    if cur:
        if spec["type"] == "SELECT":   # keep option ids, update labels/colors, add new values
            old = {o["value"]: o for o in cur.get("options") or []}
            new = [dict(o, **({"id": old[o["value"]]["id"]} if o["value"] in old else {})) for o in spec["options"]]
            if [(o["value"], o["label"], o["color"]) for o in new] != [(o["value"], o["label"], o["color"]) for o in sorted(old.values(), key=lambda o: o["position"])]:
                log(f"{'[dry-run] ' if DRY else ''}options {obj['nameSingular']}.{spec['name']}")
                changed()
                if not DRY:
                    tw("PATCH", f"/rest/metadata/fields/{cur['id']}", {"options": new})
        return
    log(f"{'[dry-run] ' if DRY else ''}field {obj['nameSingular']}.{spec['name']}")
    changed()
    if not DRY:
        try:
            tw("POST", "/rest/metadata/fields", dict(spec, objectMetadataId=obj["id"]))
        except RuntimeError as e:
            if "isUnique" in spec:   # older Twenty without unique custom fields: retry without
                tw("POST", "/rest/metadata/fields", dict({k: v for k, v in spec.items() if k != "isUnique"},
                                                         objectMetadataId=obj["id"]))
                log(f"  WARN isUnique not accepted ({e}); created without unique constraint")
            else:
                raise


def main():
    configure_twenty()
    have = objects()
    for name, o in OBJECTS.items():
        if name not in have:
            log(f"{'[dry-run] ' if DRY else ''}object {name}")
            changed()
            if DRY:
                continue
            tw("POST", "/rest/metadata/objects", dict(
                nameSingular=name, namePlural=o.get("plural", name + "s"),
                labelSingular=o["labels"][0], labelPlural=o["labels"][1], icon=o["icon"], description=o["description"]))
    have = objects()
    for name, o in OBJECTS.items():
        if name in have:
            for spec in o["fields"]:
                ensure_field(have[name], spec)
    for spec in COMPANY_FIELDS:
        ensure_field(have["company"], spec)
    for spec in PERSON_FIELDS:
        ensure_field(have["person"], spec)
    for obj, fname, label, icon, target, rlabel, ricon in RELATIONS:
        if obj not in have or any(x["name"] == fname for x in have[obj]["fields"]):
            continue
        log(f"{'[dry-run] ' if DRY else ''}relation {obj}.{fname} -> {target}")
        changed()
        if not DRY:
            tw("POST", "/rest/metadata/fields", dict(
                objectMetadataId=have[obj]["id"], type="RELATION", name=fname, label=label, icon=icon,
                relationCreationPayload=dict(targetObjectMetadataId=have[target]["id"], targetFieldLabel=rlabel,
                                             targetFieldIcon=ricon, type="MANY_TO_ONE")))
    log("schema up to date" if not DRY else "dry-run done")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        err(str(e))
        sys.exit(1)
