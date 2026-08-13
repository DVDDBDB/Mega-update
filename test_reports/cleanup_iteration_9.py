"""Remove all Iteration 9 browser-created records and reset affected counters."""
import re

from dotenv import dotenv_values
from pymongo import MongoClient

ENV = dotenv_values("/app/backend/.env")
client = MongoClient(ENV["MONGO_URL"])
db = client[ENV["DB_NAME"]]
MARKER = "TEST_T1_ITER9"

repairs = list(db.repair_jobs.find({"$or": [
    {"customer_name": {"$regex": f"^{MARKER}"}},
    {"complaint": {"$regex": MARKER}},
]}))
processing = list(db.processing_jobs.find({"$or": [
    {"customer_name": {"$regex": f"^{MARKER}"}},
    {"project_name": {"$regex": f"^{MARKER}"}},
]}))
demos = list(db.demos.find({"$or": [
    {"customer_name": {"$regex": f"^{MARKER}"}},
    {"agenda": {"$regex": MARKER}},
]}))
repair_ids = [x["id"] for x in repairs]
processing_ids = [x["id"] for x in processing]
demo_ids = [x["id"] for x in demos]
repair_numbers = [x.get("number", "") for x in repairs]
processing_numbers = [x.get("number", "") for x in processing]
demo_numbers = [x.get("number", "") for x in demos]
invoices = list(db.invoices.find({"repair_id": {"$in": repair_ids}}))
invoice_ids = [x["id"] for x in invoices]
invoice_numbers = [x.get("number", "") for x in invoices]
refs = [x for x in repair_numbers + processing_numbers + demo_numbers + invoice_numbers if x]

# Repair invoices in this run used only no-stock lines, but remove any linked side effects defensively.
db.stock_moves.delete_many({"invoice_id": {"$in": invoice_ids}})
db.invoices.delete_many({"id": {"$in": invoice_ids}})
db.email_outbox.delete_many({"$or": [
    {"meta.repair_id": {"$in": repair_ids}},
    {"meta.demo_id": {"$in": demo_ids}},
    {"meta.number": {"$in": refs}},
]})
db.demo_bills.delete_many({"demo_id": {"$in": demo_ids}})
db.demo_expenses.delete_many({"demo_id": {"$in": demo_ids}})
db.followups.delete_many({"source_demo": {"$in": demo_numbers}})
pattern = "|".join(re.escape(x) for x in refs) if refs else "a^"
db.notifications.delete_many({"$or": [
    {"body": {"$regex": MARKER}}, {"title": {"$regex": MARKER}},
    {"body": {"$regex": pattern}},
]})
db.activity_logs.delete_many({"$or": [
    {"record": {"$regex": MARKER}}, {"ref": {"$in": refs}},
]})
db.repair_jobs.delete_many({"id": {"$in": repair_ids}})
db.processing_jobs.delete_many({"id": {"$in": processing_ids}})
db.demos.delete_many({"id": {"$in": demo_ids}})


def max_seq(collection):
    best = 0
    for row in collection.find({}, {"number": 1}):
        match = re.search(r"-(\d+)$", row.get("number", ""))
        if match:
            best = max(best, int(match.group(1)))
    return best


for key, collection in [
    ("repair", db.repair_jobs), ("processing_job", db.processing_jobs),
    ("invoice", db.invoices), ("demo", db.demos), ("stock", db.stock_moves),
]:
    seq = max_seq(collection)
    if seq:
        db.counters.update_one({"_id": key}, {"$set": {"seq": seq}}, upsert=True)
    else:
        db.counters.delete_one({"_id": key})

result = {
    "repairs_deleted": repair_numbers, "processing_deleted": processing_numbers,
    "demos_deleted": demo_numbers, "invoices_deleted": invoice_numbers,
    "remaining_repairs": db.repair_jobs.count_documents({}),
    "remaining_processing": db.processing_jobs.count_documents({}),
    "remaining_invoices": db.invoices.count_documents({}),
    "negative_stock": db.inventory.count_documents({"qty": {"$lt": 0}}),
    "remaining_marker_records": (
        db.repair_jobs.count_documents({"customer_name": {"$regex": MARKER}})
        + db.processing_jobs.count_documents({"project_name": {"$regex": MARKER}})
        + db.demos.count_documents({"agenda": {"$regex": MARKER}})
    ),
}
assert result["remaining_marker_records"] == 0
assert result["remaining_repairs"] == 0
assert result["remaining_processing"] == 0
assert result["remaining_invoices"] == 7
assert result["negative_stock"] == 0
print(result)
client.close()
