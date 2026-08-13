"""Restore the profitability baseline after Iteration 10 API and browser testing."""
import re

from dotenv import dotenv_values
from pymongo import MongoClient

ENV = dotenv_values("/app/backend/.env")
client = MongoClient(ENV["MONGO_URL"])
db = client[ENV["DB_NAME"]]
MARKER = "TEST_T1_PROFIT"

invoices = list(db.invoices.find({"$or": [
    {"customer_name": {"$regex": MARKER}}, {"notes": {"$regex": MARKER}},
]}))
pos = list(db.purchase_orders.find({"notes": {"$regex": MARKER}}))
demos = list(db.demos.find({"$or": [
    {"customer_name": {"$regex": MARKER}}, {"agenda": {"$regex": MARKER}},
]}))
products = list(db.products.find({"name": {"$regex": f"^{MARKER}"}}))
invoice_ids = [x["id"] for x in invoices]
invoice_numbers = [x.get("number", "") for x in invoices]
po_ids = [x["id"] for x in pos]
po_numbers = [x.get("number", "") for x in pos]
demo_ids = [x["id"] for x in demos]
demo_numbers = [x.get("number", "") for x in demos]
product_ids = [x["id"] for x in products]
refs = [x for x in invoice_numbers + po_numbers + demo_numbers if x]

# Marker records plus the explicitly documented empty profitability baseline.
db.stock_moves.delete_many({"$or": [
    {"invoice_id": {"$in": invoice_ids}}, {"po_number": {"$in": po_numbers}},
    {"reference": {"$in": invoice_numbers + [f"{MARKER}-BILL"]}},
]})
db.goods_receipts.delete_many({"po_id": {"$in": po_ids}})
db.demo_expenses.delete_many({"demo_id": {"$in": demo_ids}})
db.demo_bills.delete_many({"demo_id": {"$in": demo_ids}})
db.followups.delete_many({"source_demo": {"$in": demo_numbers}})
db.email_outbox.delete_many({"$or": [
    {"meta.demo_id": {"$in": demo_ids}}, {"meta.number": {"$in": refs}},
]})
db.demos.delete_many({"id": {"$in": demo_ids}})
db.invoices.delete_many({"id": {"$in": invoice_ids}})
db.purchase_orders.delete_many({"id": {"$in": po_ids}})
db.inventory.delete_many({"product_id": {"$in": product_ids}})
db.products.delete_many({"id": {"$in": product_ids}})
db.processing_jobs.delete_many({"$or": [
    {"id": {"$regex": MARKER}}, {"number": {"$regex": MARKER}}, {"project_name": {"$regex": MARKER}},
]})
db.repair_jobs.delete_many({"$or": [
    {"id": {"$regex": MARKER}}, {"number": {"$regex": MARKER}}, {"equipment": {"$regex": MARKER}},
]})
db.direct_expenses.delete_many({})
db.profit_overrides.delete_many({})
db.ai_insights.delete_many({"_id": {"$regex": "^profit-"}})
db.users.update_many({}, {"$set": {"monthly_salary": 0}})
db.settings.update_one({"_id": "app"}, {"$set": {"profit": {
    "working_days": 26, "hours_per_day": 8, "freight_basis": "value",
    "revenue_basis": "net", "thin_margin_pct": 15,
}}})
pattern = "|".join(re.escape(x) for x in refs) if refs else "a^"
db.notifications.delete_many({"$or": [
    {"body": {"$regex": MARKER}}, {"title": {"$regex": MARKER}}, {"body": {"$regex": pattern}},
]})
db.activity_logs.delete_many({"$or": [
    {"record": {"$regex": MARKER}}, {"ref": {"$in": refs}},
]})


def max_seq(collection):
    highest = 0
    for row in collection.find({}, {"number": 1}):
        match = re.search(r"-(\d+)$", row.get("number", ""))
        if match:
            highest = max(highest, int(match.group(1)))
    return highest


for key, collection in [
    ("purchase_order", db.purchase_orders), ("invoice", db.invoices),
    ("stock", db.stock_moves), ("grn", db.goods_receipts),
    ("direct_expense", db.direct_expenses), ("demo", db.demos),
]:
    seq = max_seq(collection)
    if seq:
        db.counters.update_one({"_id": key}, {"$set": {"seq": seq}}, upsert=True)
    else:
        db.counters.delete_one({"_id": key})

result = {
    "invoices": db.invoices.count_documents({}),
    "direct_expenses": db.direct_expenses.count_documents({}),
    "profit_overrides": db.profit_overrides.count_documents({}),
    "profit_ai_cache": db.ai_insights.count_documents({"_id": {"$regex": "^profit-"}}),
    "nonzero_salaries": db.users.count_documents({"monthly_salary": {"$ne": 0}}),
    "marker_invoices": db.invoices.count_documents({"customer_name": {"$regex": MARKER}}),
    "marker_products": db.products.count_documents({"name": {"$regex": f"^{MARKER}"}}),
    "marker_processing_jobs": db.processing_jobs.count_documents({"id": {"$regex": MARKER}}),
    "marker_repair_jobs": db.repair_jobs.count_documents({"id": {"$regex": MARKER}}),
}
assert result == {
    "invoices": 7, "direct_expenses": 0, "profit_overrides": 0,
    "profit_ai_cache": 0, "nonzero_salaries": 0, "marker_invoices": 0, "marker_products": 0,
    "marker_processing_jobs": 0, "marker_repair_jobs": 0,
}, result
print(result)
client.close()
