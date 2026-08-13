"""Seed temporary records for Iteration 11 profitability UI verification."""
import datetime as dt

from dotenv import dotenv_values
from pymongo import MongoClient

ENV = dotenv_values("/app/backend/.env")
client = MongoClient(ENV["MONGO_URL"])
db = client[ENV["DB_NAME"]]
MARKER = "TEST_T1_PROFIT"
today = dt.date.today().isoformat()
month = today[:7]
admin = db.users.find_one({"email": "ai.jaineel@gmail.com"}, {"_id": 0, "id": 1, "name": 1})
assert admin, "Admin user was not found"

# Remove stale records from an interrupted Iteration 11 UI run.
db.stock_moves.delete_many({"reference": {"$in": ["TEST_T1_PROFIT-UI-BILL", "INV-T1UI"]}})
db.goods_receipts.delete_many({"id": "TEST_T1_PROFIT-UI-GRN"})
db.purchase_orders.delete_many({"id": "TEST_T1_PROFIT-UI-PO"})
db.invoices.delete_many({"id": "TEST_T1_PROFIT-UI-INVOICE"})
db.products.delete_many({"id": {"$in": ["TEST_T1_PROFIT-UI-P1", "TEST_T1_PROFIT-UI-P2"]}})
db.processing_jobs.delete_many({"id": "TEST_T1_PROFIT-UI-PROCESS"})
db.repair_jobs.delete_many({"id": "TEST_T1_PROFIT-UI-REPAIR"})
db.direct_expenses.delete_many({"id": "TEST_T1_PROFIT-UI-EXPENSE"})

products = [
    {"id": "TEST_T1_PROFIT-UI-P1", "name": "TEST_T1_PROFIT UI Freight Product A", "sku": "T1UI-A", "purchase_cost": 100, "selling_price": 500, "active": True},
    {"id": "TEST_T1_PROFIT-UI-P2", "name": "TEST_T1_PROFIT UI Freight Product B", "sku": "T1UI-B", "purchase_cost": 300, "selling_price": 1000, "active": True},
]
db.products.insert_many(products)
db.purchase_orders.insert_one({
    "id": "TEST_T1_PROFIT-UI-PO", "number": "PO-T1UI", "date": today, "notes": MARKER,
    "items": [
        {"product_id": products[0]["id"], "name": products[0]["name"], "qty": 10, "price": 100},
        {"product_id": products[1]["id"], "name": products[1]["name"], "qty": 10, "price": 300},
    ],
})
db.goods_receipts.insert_one({
    "id": "TEST_T1_PROFIT-UI-GRN", "po_id": "TEST_T1_PROFIT-UI-PO", "po_number": "PO-T1UI",
    "supplier_invoice_no": "TEST_T1_PROFIT-UI-BILL", "supplier_invoice_date": today,
    "freight": 400, "other_charges": 100, "created_at": f"{today}T09:00:00+00:00",
})
for product, price in zip(products, (100, 300)):
    db.stock_moves.insert_one({
        "id": f"MOVE-{product['id']}", "direction": "in", "reference": "TEST_T1_PROFIT-UI-BILL",
        "po_number": "PO-T1UI", "product_id": product["id"], "product_name": product["name"],
        "qty": 10, "price": price, "created_at": f"{today}T09:00:00+00:00",
    })
db.invoices.insert_one({
    "id": "TEST_T1_PROFIT-UI-INVOICE", "number": "INV-T1UI", "date": today,
    "customer_name": "TEST_T1_PROFIT UI Customer", "company": "TEST_T1_PROFIT UI Company",
    "created_by": admin["id"], "created_by_name": admin["name"], "assigned_to": admin["id"],
    "status": "Draft", "subtotal": 2000, "discount": 0, "tax_total": 360, "total": 2360,
    "items": [
        {"product_id": products[0]["id"], "name": products[0]["name"], "qty": 2, "price": 500, "tax_rate": 18},
        {"product_id": products[1]["id"], "name": products[1]["name"], "qty": 1, "price": 1000, "tax_rate": 18},
    ],
    "notes": MARKER, "created_at": f"{today}T10:00:00+00:00",
})
db.processing_jobs.insert_one({
    "id": "TEST_T1_PROFIT-UI-PROCESS", "number": "PROC-T1UI", "project_name": "UI Drone Mapping",
    "customer_name": "TEST_T1_PROFIT UI Customer", "engineer_id": admin["id"],
    "active_seconds": 7200, "created_at": f"{today}T11:00:00+00:00",
    "service_type": "Drone mapping", "rework_count": 1,
})
db.repair_jobs.insert_one({
    "id": "TEST_T1_PROFIT-UI-REPAIR", "number": "REP-T1UI", "status": "Completed",
    "customer_name": "TEST_T1_PROFIT UI Customer", "equipment": "UI Survey Drone",
    "engineer_id": admin["id"], "labour": [{"hours": 3}],
    "repair_completed_at": f"{today}T12:00:00+00:00", "created_at": f"{today}T08:00:00+00:00",
})
db.direct_expenses.insert_one({
    "id": "TEST_T1_PROFIT-UI-EXPENSE", "number": "DEX-T1UI", "date": today,
    "category": "Other direct cost", "amount": 100, "tax": 0,
    "customer_name": "TEST_T1_PROFIT UI Customer", "invoice_id": "TEST_T1_PROFIT-UI-INVOICE",
    "vendor": "QA Vendor", "description": MARKER, "reference": "QA-REF",
    "created_by": admin["id"], "created_by_name": admin["name"],
    "created_at": f"{today}T12:30:00+00:00", "updated_at": f"{today}T12:30:00+00:00",
})
print({"month": month, "invoice": "INV-T1UI", "customer": "TEST_T1_PROFIT UI Customer"})
client.close()
