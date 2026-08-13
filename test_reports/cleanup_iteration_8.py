import re
from dotenv import dotenv_values
from pymongo import MongoClient

env = dotenv_values('/app/backend/.env')
db = MongoClient(env['MONGO_URL'])[env['DB_NAME']]
repairs = list(db.repair_jobs.find({'$or': [
    {'customer_name': {'$regex': '^TEST_T1_UI'}}, {'complaint': {'$regex': 'TEST_T1_UI'}},
]}))
processing = list(db.processing_jobs.find({'project_name': {'$regex': '^TEST_T1_UI'}}))
repair_ids = [r['id'] for r in repairs]
repair_numbers = [r['number'] for r in repairs]
processing_ids = [r['id'] for r in processing]
processing_numbers = [r['number'] for r in processing]
invoices = list(db.invoices.find({'repair_id': {'$in': repair_ids}}))
invoice_ids = [i['id'] for i in invoices]
invoice_numbers = [i['number'] for i in invoices]
for move in db.stock_moves.find({'invoice_id': {'$in': invoice_ids}}).sort('created_at', 1):
    db.inventory.update_one({'product_id': move['product_id']}, {'$set': {'qty': move.get('prev_qty', 0)}})
db.stock_moves.delete_many({'invoice_id': {'$in': invoice_ids}})
db.invoices.delete_many({'id': {'$in': invoice_ids}})
db.email_outbox.delete_many({'meta.repair_id': {'$in': repair_ids}})
refs = repair_numbers + processing_numbers + invoice_numbers
if refs:
    pattern = '|'.join(re.escape(x) for x in refs)
    db.notifications.delete_many({'$or': [{'body': {'$regex': pattern}}, {'title': {'$regex': pattern}}]})
    db.activity_logs.delete_many({'$or': [{'ref': {'$in': refs}}, {'record': {'$regex': 'TEST_T1_UI'}}]})
db.repair_jobs.delete_many({'id': {'$in': repair_ids}})
db.processing_jobs.delete_many({'id': {'$in': processing_ids}})
db.ai_insights.delete_one({'_id': 'processing'})

def max_seq(collection, field='number'):
    best = 0
    for row in collection.find({}, {field: 1}):
        m = re.search(r'-(\d+)$', row.get(field, ''))
        if m:
            best = max(best, int(m.group(1)))
    return best

for key, collection in [('repair', db.repair_jobs), ('processing_job', db.processing_jobs), ('invoice', db.invoices), ('stock', db.stock_moves)]:
    seq = max_seq(collection)
    if seq:
        db.counters.update_one({'_id': key}, {'$set': {'seq': seq}}, upsert=True)
    else:
        db.counters.delete_one({'_id': key})
print({'repairs_deleted': repair_numbers, 'processing_deleted': processing_numbers,
       'invoices_deleted': invoice_numbers, 'remaining_repairs': db.repair_jobs.count_documents({}),
       'remaining_processing': db.processing_jobs.count_documents({})})
