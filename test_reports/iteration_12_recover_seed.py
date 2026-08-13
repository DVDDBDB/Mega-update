"""One-off recovery for a seed interrupted before its state file was written."""
from dotenv import dotenv_values
from pymongo import MongoClient

env = dotenv_values("/app/backend/.env")
client = MongoClient(env["MONGO_URL"])
db = client[env["DB_NAME"]]
rows = list(db.invoices.find({"customer_name": "TEST_T1_UI_PROFIT Customer"}))
for invoice in rows:
    moves = list(db.stock_moves.find({"invoice_id": invoice["id"]}))
    for move in moves:
        db.inventory.update_one({"product_id": move["product_id"]}, {"$set": {"qty": move["prev_qty"]}})
    if moves:
        db.counters.update_one({"_id": "stock"}, {"$inc": {"seq": -len(moves)}})
    db.stock_moves.delete_many({"invoice_id": invoice["id"]})
    db.invoices.delete_one({"id": invoice["id"]})
    db.counters.update_one({"_id": "invoice"}, {"$inc": {"seq": -1}})
    db.activity_logs.delete_many({"ref": invoice["number"]})
    db.notifications.delete_many({"body": {"$regex": invoice["number"]}})
db.charge_usage.delete_many({"_id": {"$in": ["Freight / Shipping Charges", "Packing Charges"]}})
print(f"Recovered {len(rows)} interrupted invoice seed(s)")
client.close()
