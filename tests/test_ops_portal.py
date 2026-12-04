"""Offline check: fixture -> tenant.v2 normalization, and the http client (paging + auth headers) against a local fake.
Run: python3 tests/test_ops_portal.py"""
import json, os, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse
F = os.path.join(os.path.dirname(__file__), "..", "chart", "twenty-crm", "files")
sys.path.insert(0, F)
import ops_portal_sync as o

raw = json.load(open(os.path.join(F, "ops-portal-fixture.json")))
doc = o.normalize(raw)
t = {x["name"]: x for x in doc["tenants"]}
assert doc["schema"] == "tenant.v3" and len(t) == 6 and t["linemx"]["namespaces"] == [] and not t["oldproj"]["active"]
fo = {n["name"]: n for n in t["flightops"]["namespaces"]}["flightops-prod"]
assert fo["cpuRequestCores"] == 12.5 and fo["owners"] == ["clara.wendt@example.test"] and "tom.berger@example.test" in fo["users"]

seen = []
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query); seen.append((u.path, self.headers["Authorization"], self.headers["Cookie"]))
        if u.path.endswith("/tenants/"):
            p = int(q["page"][0]); body = {"count": 2, "next": "x" if p == 1 else None, "results": [raw["tenants"][p - 1]]}
        elif u.path.endswith("/namespaces/"):
            body = {"count": 1, "next": None, "results": raw["namespaces"]}
        else:
            key = [k for k, p in (("quotas", "quotas"), ("rosters", "project-rosters"), ("devspaces", "devspaces"), ("gpus", "gpu-allocations"),
                                  ("unattributed", "unattributed-spend"), ("capsules", "capsules")) if p in u.path][0]
            body = raw[key]
        b = json.dumps(body).encode(); self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ.update(OPS_PORTAL_MODE="http", OPS_PORTAL_URL=f"http://127.0.0.1:{srv.server_port}", OPS_PORTAL_TOKEN="tok", OPS_PORTAL_SESSION="sess")
got = o.fetch_raw()
assert [x["name"] for x in got["tenants"]] == ["flightops", "flightops-labs"] and len(got["quotas"]) == 5 and len(got["capsules"]) == 4
assert all(a == "Token tok" and c == "sessionid=sess" for _, a, c in seen), seen
ns = {n["name"]: n for x in t.values() for n in x["namespaces"]}
assert ns["flightops-prod"]["environment"] == "PROD" and ns["flightops-stage"]["environment"] == "DEV"
assert ns["ground-prod"]["gpuCount"] == 3 and ns["ground-prod"]["gpuAllocationType"] == "dedicated, shared"
assert ns["flightlabs-ds-clara"]["devspaceOwner"] == "clara.wendt@example.test"
assert ns["flightops-stage"]["unattributedReason"] and ns["flightops-prod"]["cpuLimitCores"] == 25
assert t["flightops"]["environment"] == "PROD" and t["flightops"]["capsuleCount"] == 2 and t["cabin"]["capsuleCount"] == 0
assert t["linemx"]["environment"] == "DEV" and t["oldproj"]["environment"] == "UNKNOWN" and t["ground"]["environment"] == "PROD"
print("ok")
