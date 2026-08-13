import os
from motor.motor_asyncio import AsyncIOMotorClient

MONGO_URL = os.environ.get("MONGO_URL", "mongodb://localhost:27017")
DB_NAME = os.environ.get("DB_NAME", "test_database")

_client = AsyncIOMotorClient(MONGO_URL)
db = _client[DB_NAME]


async def next_number(kind: str) -> str:
    """Atomic document numbering using configurable prefixes from settings."""
    settings = await db.settings.find_one({"_id": "app"}) or {}
    numbering = (settings.get("numbering") or {}).get(kind) or {}
    prefix = numbering.get("prefix") or kind.upper()[:4]
    pad = int(numbering.get("padding") or 4)
    doc = await db.counters.find_one_and_update(
        {"_id": kind}, {"$inc": {"seq": 1}}, upsert=True, return_document=True
    )
    seq = doc.get("seq", 1) if doc else 1
    return f"{prefix}-{str(seq).zfill(pad)}"


async def ensure_indexes():
    await db.users.create_index("email", unique=True)
    for c in ["leads", "quotations", "proformas", "invoices", "purchase_orders", "customers"]:
        await db[c].create_index("created_by")
        await db[c].create_index("assigned_to")
    await db.products.create_index("sku")
    await db.activity_logs.create_index("created_at")
    await db.demos.create_index("feedback_token")
    await db.demo_expenses.create_index("demo_id")
    await db.demo_bills.create_index("expires_at", expireAfterSeconds=0)
    await db.repair_jobs.create_index("number")
    await db.repair_jobs.create_index("approval_token")
    await db.processing_jobs.create_index("number")
    await db.processing_jobs.create_index("engineer_id")
