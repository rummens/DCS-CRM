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
    return dict(type="SELECT", name=name, label=label, icon=icon,
                options=[dict(label=v.replace("_", " ").title(), value=v, color=COL[i % len(COL)], position=i)
                         for i, v in enumerate(values)],
                **({"defaultValue": f"'{default}'"} if default else {}))


def f(type_, name, label, icon="IconHash", **kw):
    return dict(type=type_, name=name, label=label, icon=icon, **kw)


OBJECTS = {
    "syncRun": dict(labels=("Sync run", "Sync runs"), icon="IconRefresh", fields=[
        sel("jobType", "Job", ["GITLAB", "GOOGLE_FORMS", "OPS_PORTAL"], "GITLAB", "IconBriefcase"),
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
    "namespace": dict(labels=("Namespace", "Namespaces"), icon="IconBox", fields=[
        f("TEXT", "cluster", "Cluster", "IconServer"), f("NUMBER", "cpuRequestCores", "CPU requests (cores)"),
        f("NUMBER", "memoryRequestGi", "Memory requests (Gi)"), f("NUMBER", "storageGi", "Storage (Gi)"),
        f("NUMBER", "pods", "Pods"), f("BOOLEAN", "active", "Active", "IconCheck", defaultValue=True),
        f("DATE_TIME", "lastSeen", "Last seen", "IconClock")],
        description="Ops portal namespace snapshot (latest only). Written by the importer."),
}
COMPANY_FIELDS = [
    f("TEXT", "opsPortalId", "Ops portal ID", "IconKey", isUnique=True),
    f("NUMBER", "namespaceCount", "Namespaces"), f("NUMBER", "cpuRequestCores", "CPU requests (cores)"),
    f("NUMBER", "memoryRequestGi", "Memory requests (Gi)"), f("NUMBER", "storageGi", "Storage (Gi)"),
    f("DATE_TIME", "usageUpdatedAt", "Usage updated", "IconClock")]
# (object, field, label, icon) -> many-to-one to target, reverse one-to-many on target
RELATIONS = [("signup", "person", "Person", "IconUser", "person", "Sign-ups", "IconUserPlus"),
             ("signup", "company", "Company", "IconBuilding", "company", "Sign-ups", "IconUserPlus"),
             ("namespace", "company", "Company", "IconBuilding", "company", "Namespaces", "IconBox")]


def objects():
    return {o["nameSingular"]: o for o in tw("GET", "/rest/metadata/objects")["data"]}


def ensure_field(obj, spec):
    if any(x["name"] == spec["name"] for x in obj["fields"]):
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
                nameSingular=name, namePlural=name + ("es" if name.endswith("s") else "s"),
                labelSingular=o["labels"][0], labelPlural=o["labels"][1], icon=o["icon"], description=o["description"]))
    have = objects()
    for name, o in OBJECTS.items():
        if name in have:
            for spec in o["fields"]:
                ensure_field(have[name], spec)
    for spec in COMPANY_FIELDS:
        ensure_field(have["company"], spec)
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
