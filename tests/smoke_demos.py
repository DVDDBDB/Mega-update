import datetime as dt
import json
import requests

API = "https://erp-crm-megatronix.preview.emergentagent.com/api"
s = requests.Session()
def login(e, p):
    return s.post(f"{API}/auth/login", json={"email": e, "password": p}).json()["token"]
A = {"Authorization": f"Bearer {login('ai.jaineel@gmail.com', 'Admin@123')}"}
S = {"Authorization": f"Bearer {login('rohan.sales@megatronixvision.com', 'Staff@123')}"}
T = {"Authorization": f"Bearer {login('nikhil.tele@megatronixvision.com', 'Staff@123')}"}
ok = lambda t, c: print(("PASS " if c else "FAIL ") + t)
u = dt.datetime.now().strftime("%H%M%S")
today = dt.date.today()
d = lambda n: (today + dt.timedelta(days=n)).isoformat()

# ---- direct customer ----
c = s.post(f"{API}/customers", headers=A, json={
    "customer_name": f"Direct Buyer {u}", "company": "Direct Pvt Ltd", "phone": f"90000{u}",
    "email": "buyer@example.com", "gstin": "24AAACD1234E1ZZ", "city": "Surat"}).json()
ok("customer created directly", c.get("is_customer") and c.get("customer_no"))
lst = s.get(f"{API}/customers", headers=A, params={"q": f"Direct Buyer {u}"}).json()
ok("appears in customer list", lst["total"] == 1)
leads = s.get(f"{API}/leads", headers=A, params={"q": f"Direct Buyer {u}"}).json()
ok("does not pollute the CRM leads list", leads["total"] == 0)

# ---- follow-up chaining, no status field ----
lead = s.post(f"{API}/leads", headers=A, json={
    "customer_name": f"Activity Lead {u}", "phone": f"91111{u}", "product": "Robusto Case"}).json()
fu = s.post(f"{API}/followups", headers=A, json={
    "lead_id": lead["id"], "date": today.isoformat(), "remarks": "Called, asked for a demo",
    "next_date": d(3), "next_action": "Site visit", "status": "Completed"}).json()
ok("activity logged as completed", fu["status"] == "Completed")
ok("next activity auto-scheduled", bool(fu.get("next_followup_id")))
allfu = s.get(f"{API}/followups", headers=A, params={"status": "all"}).json()
mine = [f for f in allfu if f.get("lead_id") == lead["id"]]
ok("two follow-ups on the lead", len(mine) == 2)

# ---- demos ----
staff = s.get(f"{API}/staff", headers=A).json()
sales = [x for x in (staff if isinstance(staff, list) else staff.get("items", [])) if x["role"] == "sales"]
prods = s.get(f"{API}/products", headers=A).json()[:2]
demo = s.post(f"{API}/demos", headers=A, json={
    "kind": "Training", "customer_id": c["id"], "customer_name": c["customer_name"],
    "company_name": "Direct Pvt Ltd", "contact_person": "Mr Shah", "contact_email": "buyer@example.com",
    "contact_phone": "9000011111", "mode": "On-site", "location": "Surat plant",
    "products": [{"product_id": p["id"], "name": p["name"]} for p in prods],
    "proposed_start": d(7), "proposed_end": d(8), "days": 2,
    "travel_start": d(6), "travel_end": d(9),
    "assigned_to_ids": [sales[0]["id"]] if sales else [],
    "agenda": "Line setup and operator training"}).json()
print("demo:", demo.get("number"), demo.get("status"), "mail:", (demo.get("email") or {}).get("status"))
ok("demo created as Proposed", demo["status"] == "Proposed")
ok("scheduling email generated", (demo.get("email") or {}).get("status") in ("sent", "outbox"))
ok("feedback token issued", bool(demo.get("feedback_token")))

conf = s.post(f"{API}/demos/{demo['id']}/confirm", headers=A, json={
    "start_date": d(7), "end_date": d(8), "days": 2, "note": "Confirmed on call"}).json()
ok("demo confirmed", conf["status"] == "Confirmed" and conf["start_date"] == d(7))
ok("confirmation email generated", (conf.get("email") or {}).get("status") in ("sent", "outbox"))

r = s.post(f"{API}/demos/{demo['id']}/reschedule", headers=A, json={
    "start_date": d(14), "end_date": d(15), "days": 2, "reason": "Customer plant shutdown"})
res = r.json()
ok("demo rescheduled", res.get("status") == "Rescheduled" and res.get("reschedule_count") == 1)
ok("reschedule email generated", (res.get("email") or {}).get("status") in ("sent", "outbox"))
bad = s.post(f"{API}/demos/{demo['id']}/reschedule", headers=A, json={"start_date": d(20), "reason": ""})
ok("reschedule needs a reason", bad.status_code == 400)

comp = s.post(f"{API}/demos/{demo['id']}/complete", headers=A, json={
    "attendees": [{"name": "Mr Shah", "designation": "Plant head", "email": "buyer@example.com"},
                  {"name": "Ms Rao", "designation": "QA"}],
    "actual_days": 2, "summary": "Trained 6 operators on the new line.",
    "performance": "Excellent", "outcome": "Converted"}).json()
ok("demo completed", comp["status"] == "Completed" and len(comp["attendees"]) == 2)
mail = comp.get("email") or {}
ok("feedback email generated with link", "feedback/" in json.dumps(mail.get("meta", {})))

# public feedback (no auth)
tok = demo["feedback_token"]
pub = requests.get(f"{API}/public/demo-feedback/{tok}").json()
ok("public feedback form readable without login", pub.get("number") == demo["number"])
fbr = requests.post(f"{API}/public/demo-feedback/{tok}",
                    json={"rating": 5, "comments": "Very professional team", "would_recommend": True})
ok("feedback accepted", fbr.status_code == 200)
again = requests.post(f"{API}/public/demo-feedback/{tok}", json={"rating": 3})
ok("feedback cannot be submitted twice", again.status_code == 400)
after = s.get(f"{API}/demos/{demo['id']}", headers=A).json()
ok("feedback stored on the demo", after["feedback"]["rating"] == 5 and after["status"] == "Feedback Received")

# ---- expenses ----
tiny = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
e1 = s.post(f"{API}/demos/{demo['id']}/expenses", headers=A, json={
    "category": "Train tickets", "vendor": "IRCTC", "date": d(6), "amount": 2450, "tax": 122,
    "description": "Ahmedabad to Surat, 2 pax", "reference": "PNR 8842991234",
    "bill_data": tiny, "bill_name": "train.png"}).json()
ok("expense added", e1.get("status") == "Pending Approval" and e1.get("bill_id"))
e2 = s.post(f"{API}/demos/{demo['id']}/expenses", headers=A, json={
    "category": "Accommodation", "vendor": "Hotel Grand", "date": d(6), "amount": 5600}).json()
bill = s.get(f"{API}/demos/bills/{e1['bill_id']}", headers=A).json()
ok("bill image retrievable", bill.get("data", "").startswith("data:image"))
dec = s.post(f"{API}/demos/expenses/{e1['id']}/decide", headers=A, params={"approve": "true"},
             json={"remarks": "Verified against PNR"}).json()
ok("expense approved by admin", dec["status"] == "Approved")
rej = s.post(f"{API}/demos/expenses/{e2['id']}/decide", headers=A, params={"approve": "false"},
             json={"remarks": ""})
ok("rejection needs remarks", rej.status_code == 400)
rej2 = s.post(f"{API}/demos/expenses/{e2['id']}/decide", headers=A, params={"approve": "false"},
              json={"remarks": "Bill missing"}).json()
ok("expense rejected", rej2["status"] == "Rejected")
tot = s.get(f"{API}/demos/{demo['id']}", headers=A).json()
ok("expense totals computed", tot["expense_total"] == 8050 and tot["expense_approved"] == 2450)

# ---- access control ----
ok("telecaller cannot create a demo",
   s.post(f"{API}/demos", headers=T, json={"customer_name": "x", "proposed_start": d(1)}).status_code == 403)
ok("telecaller can view demos", s.get(f"{API}/demos", headers=T).status_code == 200)
ok("sales can view demos", s.get(f"{API}/demos", headers=S).status_code == 200)
ok("sales cannot approve an expense",
   s.post(f"{API}/demos/expenses/{e1['id']}/decide", headers=S, json={"remarks": "x"}).status_code == 403)

# ---- analytics ----
an = s.get(f"{API}/demos/analytics/team", headers=A).json()
print("analytics totals:", an["totals"])
ok("team productivity computed", any(t["completed"] >= 1 for t in an["team"]))
ok("avg rating computed", an["totals"]["avg_rating"] >= 1)
ok("staff blocked from demo analytics",
   s.get(f"{API}/demos/analytics/team", headers=S).status_code == 403)

# ---- TTL index present ----
print("demo_bills indexes checked separately")
