#!/usr/bin/env python3
"""Idempotent: UI configuration in Twenty, on top of scripts/twenty_schema.py. Stdlib only.
  - Sync runs: one menu item, one view per source (GitLab / Google Forms / Ops portal) + a Failed view, Result column
  - Companies: Customer pipeline (kanban by status), Customers table with status/origin/created-by
  - Dashboard "Customer status"
Existing views/widgets are matched by name and left alone (delete one in the UI to have it rebuilt).
  TWENTY_URL=... TWENTY_API_KEY=... [TWENTY_CA_BUNDLE=ca.crt] python3 scripts/twenty_views.py
"""
import json, os, sys, uuid
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "chart", "twenty-crm", "files"))
from crmlib import CFG, call, configure_twenty, log, tw, tw_all, err

RUN_COLS = ["name", "result", "jobType", "status", "trigger", "startedAt", "durationSeconds", "itemsSeen", "changes", "errors"]
CO_COLS = ["name", "customerStatus", "origin", "createdBy", "syncToGitlab", "namespaceCount", "cpuRequestCores", "memoryRequestGi", "storageGi"]


def gql(query, variables=None):
    d = call("POST", CFG["tw_api"] + "/metadata", {"Authorization": "Bearer " + CFG["tw_key"]},
             {"query": query, "variables": variables or {}}, ctx=CFG["tw_ctx"])[0]
    if d.get("errors"):
        raise RuntimeError(json.dumps(d["errors"])[:500])
    return d["data"]


def main():
    configure_twenty()
    objs = {o["nameSingular"]: o for o in tw("GET", "/rest/metadata/objects")["data"]}
    views = tw("GET", "/rest/metadata/views", params={"limit": 500})["data"]
    F = {n: {f["name"]: f for f in o["fields"]} for n, o in objs.items()}

    def make(objname, name, icon, cols, filters=(), kanban=None, position=10):
        o = objs[objname]
        ex = next((v for v in views if v["objectMetadataId"] == o["id"] and v["name"] == name), None)
        if ex:                                    # existing view: only add columns that are missing
            vis = {x["fieldMetadataId"] for x in ex["viewFields"]}
            for i, c in enumerate(cols):
                if F[objname][c]["id"] not in vis:
                    log(f"column {c} added to {name}")
                    tw("POST", "/rest/metadata/viewFields", dict(viewId=ex["id"], fieldMetadataId=F[objname][c]["id"],
                                                                 position=i, isVisible=True, size=150))
            return
        log(f"view {objname}: {name}")
        body = dict(objectMetadataId=o["id"], name=name, type="KANBAN" if kanban else "TABLE", icon=icon, position=position)
        if kanban:
            body["mainGroupByFieldMetadataId"] = F[objname][kanban]["id"]
            body["kanbanAggregateOperation"] = "COUNT"
        v = tw("POST", "/rest/metadata/views", body)
        for i, c in enumerate(cols):
            tw("POST", "/rest/metadata/viewFields", dict(viewId=v["id"], fieldMetadataId=F[objname][c]["id"], position=i, isVisible=True, size=150))
        for fname, vals in filters:
            tw("POST", "/rest/metadata/viewFilters", dict(viewId=v["id"], fieldMetadataId=F[objname][fname]["id"], operand="IS", value=json.dumps(vals)))
        tw("POST", "/rest/metadata/viewSorts", dict(viewId=v["id"], fieldMetadataId=F[objname]["createdAt"]["id"], direction="DESC"))
        if kanban:
            for i, opt in enumerate(F[objname][kanban]["options"]):
                tw("POST", "/rest/metadata/viewGroups", dict(viewId=v["id"], fieldMetadataId=F[objname][kanban]["id"],
                                                             fieldValue=opt["value"], isVisible=True, position=i))

    # -- Sync runs: one menu item, one view per source
    make("syncRun", "🦊 GitLab", "IconBrandGitlab", RUN_COLS, [("jobType", ["GITLAB"])], position=2)
    make("syncRun", "📋 Google Forms", "IconForms", RUN_COLS, [("jobType", ["GOOGLE_FORMS"])], position=3)
    make("syncRun", "🛠 Ops portal", "IconServer", RUN_COLS, [("jobType", ["OPS_PORTAL"])], position=4)
    make("syncRun", "❌ Failed", "IconAlertTriangle", RUN_COLS, [("result", ["FAILED"])], position=5)
    # existing "All Sync runs" views: add Source + Result columns
    for v in views:
        if v["objectMetadataId"] == objs["syncRun"]["id"] and v["name"] == "All Sync runs":
            vis = {x["fieldMetadataId"] for x in v["viewFields"]}
            for c in ("result", "jobType"):
                if F["syncRun"][c]["id"] not in vis:
                    log(f"column {c} added to {v['name']}")
                    tw("POST", "/rest/metadata/viewFields", dict(viewId=v["id"], fieldMetadataId=F["syncRun"][c]["id"],
                                                                 position=0 if c == "result" else 1, isVisible=True, size=150))
    # -- Companies
    make("company", "Customer pipeline", "IconLayoutKanban",
         ["name", "origin", "createdBy", "sigla", "costCenters", "namespaceCount", "cpuRequestCores"], kanban="customerStatus", position=-1)
    make("company", "Customers by status", "IconTargetArrow", CO_COLS, position=3)
    for v in views:
        if v["objectMetadataId"] == objs["company"]["id"] and v["name"] == "All Companies":
            vis = {x["fieldMetadataId"] for x in v["viewFields"]}
            for c in ("customerStatus", "origin"):
                if F["company"][c]["id"] not in vis:
                    log(f"column {c} added to All Companies")
                    tw("POST", "/rest/metadata/viewFields", dict(viewId=v["id"], fieldMetadataId=F["company"][c]["id"],
                                                                 position=1, isVisible=True, size=150))
    dashboard(objs, F)


def tile(title, objname, F, objs, value, row, col):
    gid = str(uuid.uuid4())
    return dict(title=title, objectMetadataId=objs[objname]["id"], gridPosition=dict(row=row, column=col, rowSpan=2, columnSpan=3),
                configuration=dict(configurationType="AGGREGATE_CHART", aggregateFieldMetadataId=F[objname]["id"]["id"],
                                   aggregateOperation="COUNT", displayDataLabel=False,
                                   filter=dict(recordFilters=[dict(id=str(uuid.uuid4()), value=json.dumps([value]), operand="IS",
                                                                   fieldMetadataId=F[objname]["customerStatus"]["id"], recordFilterGroupId=gid)],
                                               recordFilterGroups=[dict(id=gid, logicalOperator="AND")])))


def dashboard(objs, F):
    title = "Customer status"
    ds = [d for d in tw_all("/rest/dashboards", "dashboards") if d["title"] == title]
    d = ds[0] if ds else tw("POST", "/rest/dashboards", {"title": title})["data"]["createDashboard"]
    pl = d["pageLayoutId"]
    lay = gql('{ getPageLayout(id:"%s"){ tabs{ id widgets{ title } } } }' % pl)["getPageLayout"]
    tab = lay["tabs"][0]["id"] if lay["tabs"] else gql(
        'mutation{ createPageLayoutTab(input:{pageLayoutId:"%s", title:"Overview"}){ id } }' % pl)["createPageLayoutTab"]["id"]
    have = {w["title"] for t in lay["tabs"] for w in t["widgets"]}
    co, run = "company", "syncRun"
    W = [tile("🆕 New", co, F, objs, "NEW", 0, 0), tile("🎯 Potential", co, F, objs, "POTENTIAL", 0, 3),
         tile("✅ Onboarded", co, F, objs, "ONBOARDED", 0, 6), tile("👋 Offboarded", co, F, objs, "OFFBOARDED", 0, 9),
         dict(title="Customers by status", objectMetadataId=objs[co]["id"], gridPosition=dict(row=2, column=0, rowSpan=6, columnSpan=6),
              configuration=dict(configurationType="PIE_CHART", aggregateFieldMetadataId=F[co]["id"]["id"], aggregateOperation="COUNT",
                                 groupByFieldMetadataId=F[co]["customerStatus"]["id"], orderBy="FIELD_POSITION_ASC",
                                 displayDataLabel=True, showCenterMetric=True, displayLegend=True, color="blue")),
         dict(title="Customers by origin", objectMetadataId=objs[co]["id"], gridPosition=dict(row=2, column=6, rowSpan=6, columnSpan=6),
              configuration=dict(configurationType="BAR_CHART", aggregateFieldMetadataId=F[co]["id"]["id"], aggregateOperation="COUNT",
                                 primaryAxisGroupByFieldMetadataId=F[co]["origin"]["id"], primaryAxisOrderBy="FIELD_POSITION_ASC",
                                 layout="VERTICAL", displayDataLabel=True, color="green", axisNameDisplay="NONE")),
         dict(title="Namespaces per customer", objectMetadataId=objs[co]["id"], gridPosition=dict(row=8, column=0, rowSpan=6, columnSpan=6),
              configuration=dict(configurationType="BAR_CHART", aggregateFieldMetadataId=F[co]["namespaceCount"]["id"], aggregateOperation="SUM",
                                 primaryAxisGroupByFieldMetadataId=F[co]["name"]["id"], primaryAxisOrderBy="VALUE_DESC",
                                 layout="HORIZONTAL", displayDataLabel=True, color="purple", axisNameDisplay="NONE")),
         dict(title="Sync runs by result", objectMetadataId=objs[run]["id"], gridPosition=dict(row=8, column=6, rowSpan=6, columnSpan=6),
              configuration=dict(configurationType="PIE_CHART", aggregateFieldMetadataId=F[run]["id"]["id"], aggregateOperation="COUNT",
                                 groupByFieldMetadataId=F[run]["result"]["id"], orderBy="FIELD_POSITION_ASC",
                                 displayDataLabel=True, showCenterMetric=True, displayLegend=True, color="green"))]
    for w in W:
        if w["title"] in have:
            continue
        log(f"dashboard widget: {w['title']}")
        gql("mutation($i: CreatePageLayoutWidgetInput!){ createPageLayoutWidget(input:$i){ id } }",
            {"i": dict(w, position=dict(w.pop("gridPosition"), layoutMode="GRID"), pageLayoutTabId=tab, type="GRAPH")})


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        err(str(e))
        sys.exit(1)
