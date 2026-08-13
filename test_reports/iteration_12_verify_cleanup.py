"""Final baseline verification after iteration 12 testing."""
from dotenv import dotenv_values
from pymongo import MongoClient

env = dotenv_values("/app/backend/.env")
client = MongoClient(env["MONGO_URL"])
db = client[env["DB_NAME"]]
state = {
    "invoices": db.invoices.count_documents({}),
    "quotations": db.quotations.count_documents({}),
    "proformas": db.proformas.count_documents({}),
    "direct_costs": db.direct_expenses.count_documents({}),
    "overrides": db.profit_overrides.count_documents({}),
    "charge_usage": db.charge_usage.count_documents({}),
    "test_docs": sum(db[name].count_documents({"customer_name": {"$regex": "^TEST_T1_"}})
                     for name in ("quotations", "invoices", "proformas")),
    "test_moves": db.stock_moves.count_documents({"invoice_id": {"$in": [
        row["id"] for row in db.invoices.find({"customer_name": {"$regex": "^TEST_T1_"}}, {"id": 1})
    ]}}),
    "invoice_counter": (db.counters.find_one({"_id": "invoice"}) or {}).get("seq"),
    "quotation_counter": (db.counters.find_one({"_id": "quotation"}) or {}).get("seq"),
    "proforma_counter": (db.counters.find_one({"_id": "proforma"}) or {}).get("seq"),
    "nonzero_salaries": db.users.count_documents({"monthly_salary": {"$gt": 0}}),
}
assert state["invoices"] == 7
assert state["quotations"] == 13
assert state["proformas"] == 10
assert state["direct_costs"] == 0
assert state["overrides"] == 0
assert state["charge_usage"] == 0
assert state["test_docs"] == 0
assert state["test_moves"] == 0
assert state["invoice_counter"] == 7
assert state["quotation_counter"] == 13
assert state["nonzero_salaries"] == 0
print(state)
client.close()
