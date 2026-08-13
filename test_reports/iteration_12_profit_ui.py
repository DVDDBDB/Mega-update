"""Seed/cleanup one invoice for iteration 12 profitability UI verification."""
import datetime as dt
import json
import re
import sys
from pathlib import Path

import requests
from dotenv import dotenv_values
from pymongo import MongoClient

STATE = Path("/app/test_reports/iteration_12_profit_ui_state.json")
front = dotenv_values("/app/frontend/.env")
back = dotenv_values("/app/backend/.env")
base = front["REACT_APP_BACKEND_URL"].rstrip("/")
client = MongoClient(back["MONGO_URL"])
db = client[back["DB_NAME"]]

if len(sys.argv) != 2 or sys.argv[1] not in {"seed", "cleanup"}:
    raise SystemExit("Usage: iteration_12_profit_ui.py seed|cleanup")

if sys.argv[1] == "seed":
    creds = Path("/app/memory/test_credentials.md").read_text(encoding="utf-8")
    match = re.search(r"\|\s*Admin\s*\|\s*([^|\s]+)\s*\|\s*([^|\s]+)\s*\|", creds)
    email, password = match.groups()
    session = requests.Session()
    session.headers.update({"Content-Type": "application/json", "X-App-Origin": base})
    login = session.post(f"{base}/api/auth/login", json={"email": email, "password": password}, timeout=30)
    login.raise_for_status()
    session.headers["Authorization"] = f"Bearer {login.json()['token']}"
    product = db.products.find_one({}, {"_id": 0})
    state = {
        "invoice_count": db.invoices.count_documents({}),
        "move_count": db.stock_moves.count_documents({}),
        "invoice_counter": db.counters.find_one({"_id": "invoice"}),
        "stock_counter": db.counters.find_one({"_id": "stock"}),
        "usage": list(db.charge_usage.find({})),
        "inventory": db.inventory.find_one({"product_id": product["id"]}, {"_id": 0}),
        "product_id": product["id"],
    }
    response = session.post(f"{base}/api/documents/invoices", json={
        "customer_name": "TEST_T1_UI_PROFIT Customer", "company": "TEST_T1_UI_PROFIT Co",
        "date": dt.date.today().isoformat(), "status": "Draft", "notes": "TEST_T1_UI_PROFIT",
        "items": [{"product_id": product["id"], "name": product["name"], "qty": 1, "price": 10000, "tax_rate": 18}],
        "charges": [
            {"name": "Freight / Shipping Charges", "kind": "fixed", "value": 1500, "taxable": True,
             "tax_rate": 18, "remarks": "Carrier invoice TEST_T1_UI_PROFIT", "show_on_print": True, "cost_amount": 1200},
            {"name": "Packing Charges", "kind": "fixed", "value": 800, "taxable": False,
             "tax_rate": 0, "remarks": "Packing actual TEST_T1_UI_PROFIT", "show_on_print": True, "cost_amount": 500},
        ],
    }, timeout=30)
    response.raise_for_status()
    invoice = response.json()
    state.update({"invoice_id": invoice["id"], "invoice_number": invoice["number"]})
    STATE.write_text(json.dumps(state), encoding="utf-8")
    print(json.dumps({"number": invoice["number"], "id": invoice["id"], "date": invoice["date"]}))
else:
    state = json.loads(STATE.read_text(encoding="utf-8"))
    db.stock_moves.delete_many({"invoice_id": state["invoice_id"]})
    db.invoices.delete_one({"id": state["invoice_id"]})
    if state["inventory"] is None:
        db.inventory.delete_one({"product_id": state["product_id"]})
    else:
        db.inventory.replace_one({"product_id": state["product_id"]}, state["inventory"], upsert=True)
    db.charge_usage.delete_many({})
    if state["usage"]:
        db.charge_usage.insert_many(state["usage"])
    for key, old in (("invoice", state["invoice_counter"]), ("stock", state["stock_counter"])):
        if old is None:
            db.counters.delete_one({"_id": key})
        else:
            db.counters.replace_one({"_id": key}, old, upsert=True)
    db.activity_logs.delete_many({"ref": state["invoice_number"]})
    db.notifications.delete_many({"body": {"$regex": state["invoice_number"]}})
    assert db.invoices.count_documents({}) == state["invoice_count"]
    assert db.stock_moves.count_documents({}) == state["move_count"]
    print("Profitability UI seed removed and baseline restored")

client.close()
