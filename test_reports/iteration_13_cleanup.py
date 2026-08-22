import asyncio, os
from motor.motor_asyncio import AsyncIOMotorClient
from dotenv import dotenv_values

env = dotenv_values("/app/backend/.env")
cli = AsyncIOMotorClient(env["MONGO_URL"])
db = cli[env["DB_NAME"]]


async def main():
    leads = await db.leads.find({"customer_name": {"$regex": "^TEST_T1"}}, {"_id": 0, "id": 1, "lead_no": 1, "customer_no": 1}).to_list(50)
    print("test leads:", leads)
    ids = [l["id"] for l in leads]
    print("deleted leads:", (await db.leads.delete_many({"id": {"$in": ids}})).deleted_count)
    print("deleted followups:", (await db.followups.delete_many({"lead_id": {"$in": ids}})).deleted_count)
    print("deleted logs:", (await db.logs.delete_many({"record": {"$regex": "^TEST_T1"}})).deleted_count)
    for c in await db.counters.find({}).to_list(50):
        print("counter", c)
    await db.counters.update_one({"_id": "lead"}, {"$set": {"seq": 35}})
    cust = await db.counters.find_one({"_id": "customer"})
    if cust:
        await db.counters.update_one({"_id": "customer"}, {"$inc": {"seq": -1}})
    print("after:", await db.counters.find({}).to_list(50))
    print("remaining TEST leads:", await db.leads.count_documents({"customer_name": {"$regex": "^TEST_T1"}}))
    print("total leads:", await db.leads.count_documents({}),
          "| unassigned:", await db.leads.count_documents({"assigned_to": {"$in": [None, ""]}}))

asyncio.run(main())
