"""Offline check of the RS256 JWT (openssl) and sheet-row parsing. Run: python3 tests/test_google_forms.py"""
import base64, json, os, subprocess, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "chart", "twenty-crm", "files"))
import crmlib, google_forms_sync as g

d = tempfile.mkdtemp()
subprocess.run(["openssl", "genrsa", "-out", f"{d}/k.pem", "2048"], check=True, capture_output=True)
pub = subprocess.run(["openssl", "rsa", "-in", f"{d}/k.pem", "-pubout", "-out", f"{d}/p.pem"], check=True, capture_output=True)
json.dump({"client_email": "sa@x.iam", "private_key": open(f"{d}/k.pem").read()}, open(f"{d}/sa.json", "w"))
os.environ["GOOGLE_SA_FILE"] = f"{d}/sa.json"
seen = {}
crmlib_call = g.call
g.call = lambda m, u, h, body=None, raw_body=None, **k: (seen.update(u=u, body=raw_body) or ({"access_token": "t"}, {}))
assert g.access_token() == "t"
f = dict(x.split("=") for x in seen["body"].decode().split("&"))
head, claims, sig = f["assertion"].split(".")
pad = lambda s: s + "=" * (-len(s) % 4)
open(f"{d}/sig", "wb").write(base64.urlsafe_b64decode(pad(sig)))
v = subprocess.run(["openssl", "dgst", "-sha256", "-verify", f"{d}/p.pem", "-signature", f"{d}/sig"],
                   input=f"{head}.{claims}".encode(), capture_output=True)
assert b"Verified OK" in v.stdout, v
assert json.loads(base64.urlsafe_b64decode(pad(claims)))["iss"] == "sa@x.iam"

cols = {"timestamp": "Timestamp", "email": "Email", "firstName": "First", "lastName": "Last", "department": "Dept", "needs": "Needs"}
rows = [["Timestamp", "Email", "First", "Last", "Dept", "Needs"],
        [46000.5, " A@X.de ", "A", "B", "Ops", "k8s"], [46001, "", "no", "mail", "", ""], [46002.25, "c@x.de", "C"]]
s = g.rows_to_signups(rows, cols, "Europe/Berlin")
assert len(s) == 2 and s[0]["email"] == "a@x.de" and s[0]["submittedAt"].endswith("Z") and s[1]["lastName"] == ""
assert s == g.rows_to_signups(rows, cols, "Europe/Berlin")   # stable sourceIds
print("ok", s[0]["submittedAt"])
