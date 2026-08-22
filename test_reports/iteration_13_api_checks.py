import os
import requests
from dotenv import dotenv_values

BASE = dotenv_values("/app/frontend/.env")["REACT_APP_BACKEND_URL"].rstrip("/") + "/api"


def login(email, pwd):
    r = requests.post(f"{BASE}/auth/login", json={"email": email, "password": pwd})
    r.raise_for_status()
    d = r.json()
    tok = d.get("token") or d.get("access_token")
    return {"Authorization": f"Bearer {tok}"}


admin = login("ai.jaineel@gmail.com", "Admin@123")
sales = login("rohan.sales@megatronixvision.com", "Staff@123")
tele = login("nikhil.tele@megatronixvision.com", "Staff@123")

print("root:", requests.get(f"{BASE}/").status_code)

leads = requests.get(f"{BASE}/leads", headers=admin, params={"limit": 200}).json()
items = leads.get("items", leads if isinstance(leads, list) else [])
print("admin lead count:", len(items))
unassigned = [l for l in items if not l.get("assigned_to")]
assigned = [l for l in items if l.get("assigned_to")]
print("unassigned:", [(l["lead_no"], l.get("created_by_name")) for l in unassigned])

# non-admin visibility of pre-existing unassigned leads
for name, h in (("sales", sales), ("tele", tele)):
    for l in unassigned:
        rc = requests.get(f"{BASE}/leads/{l['id']}", headers=h).status_code
        print(f"{name} GET {l['lead_no']} (unassigned, by {l.get('created_by_name')}) -> {rc}")

# reassignment must be admin-only
target = next(l for l in assigned if l["customer_name"].startswith("TEST_T1 Sales"))
staff = requests.get(f"{BASE}/staff/assignable", headers=tele).json()
print("assignable to tele:", len(staff), requests.get(f"{BASE}/staff/assignable", headers=sales).status_code)
other = next(s for s in staff if s["name"] == "Rohan Mehta")
for name, h in (("sales", sales), ("tele", tele)):
    r = requests.post(f"{BASE}/leads/{target['id']}/assign", headers=h,
                      json={"assigned_to": other["id"]})
    print(f"{name} reassign already-assigned {target['lead_no']} -> {r.status_code} {r.text[:120]}")

r = requests.post(f"{BASE}/leads/{target['id']}/assign", headers=admin, json={"assigned_to": other["id"]})
print("admin reassign ->", r.status_code)

# cleanup: delete TEST_T1 leads
import sys
if "--cleanup" not in sys.argv:
    sys.exit(0)
for l in items:
    if l["customer_name"].startswith("TEST_T1"):
        d = requests.delete(f"{BASE}/leads/{l['id']}", headers=admin)
        print("delete", l["lead_no"], l["customer_name"], d.status_code)

after = requests.get(f"{BASE}/leads", headers=admin, params={"limit": 200}).json()
ai = after.get("items", after if isinstance(after, list) else [])
print("final lead count:", len(ai), "| remaining TEST_T1:",
      [l["lead_no"] for l in ai if l["customer_name"].startswith("TEST_T1")])
