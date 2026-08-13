"""Snapshot/restore helper for iteration 12 UI-created quotation and charge learning."""
import json
import sys
from pathlib import Path

from dotenv import dotenv_values
from pymongo import MongoClient

STATE = Path("/app/test_reports/iteration_12_ui_state.json")
env = dotenv_values("/app/backend/.env")
client = MongoClient(env["MONGO_URL"])
db = client[env["DB_NAME"]]

if len(sys.argv) != 2 or sys.argv[1] not in {"snapshot", "cleanup"}:
    raise SystemExit("Usage: iteration_12_ui_state.py snapshot|cleanup")

if sys.argv[1] == "snapshot":
    quote_counter = db.counters.find_one({"_id": "quotation"})
    usage = list(db.charge_usage.find({}))
    STATE.write_text(json.dumps({
        "quotation_count": db.quotations.count_documents({}),
        "quote_counter": quote_counter,
        "usage": usage,
    }), encoding="utf-8")
    print("Iteration 12 UI state captured")
else:
    state = json.loads(STATE.read_text(encoding="utf-8"))
    docs = list(db.quotations.find({"customer_name": {"$regex": "^TEST_T1_UI_CHARGE"}}, {"_id": 0, "number": 1}))
    numbers = [x["number"] for x in docs]
    db.quotations.delete_many({"customer_name": {"$regex": "^TEST_T1_UI_CHARGE"}})
    db.charge_usage.delete_many({})
    if state["usage"]:
        db.charge_usage.insert_many(state["usage"])
    if state["quote_counter"] is None:
        db.counters.delete_one({"_id": "quotation"})
    else:
        db.counters.replace_one({"_id": "quotation"}, state["quote_counter"], upsert=True)
    db.activity_logs.delete_many({"ref": {"$in": numbers}})
    assert db.quotations.count_documents({}) == state["quotation_count"]
    print(f"Removed {len(docs)} UI quotation(s); baseline restored")

client.close()
