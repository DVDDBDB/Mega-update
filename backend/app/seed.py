"""Seeds default settings, roles, the first Admin account and a realistic
demo dataset for Megatronix Vision."""
import datetime as dt
import random

from .db import db, next_number
from .security import ALL_ACTIONS, MODULES, hash_password, new_id, now_iso

ADMIN_EMAIL = "ai.jaineel@gmail.com"
ADMIN_PASSWORD = "Admin@123"

DEFAULT_SETTINGS = {
    "_id": "app",
    "company": {
        "name": "Megatronix Vision",
        "tagline": "Precision Cases . Drones . Vision Systems",
        "email": "sales@megatronixvision.com",
        "phone": "+91 98250 41200",
        "website": "www.megatronixvision.com",
        "address": "Unit 14, Silver Business Point, Utran, Surat, Gujarat 394105",
        "gstin": "24AAGCM9021K1ZP",
        "pan": "AAGCM9021K",
        "logo": "",
    },
    "bank": {
        "bank_name": "HDFC Bank",
        "account_name": "Megatronix Vision Pvt Ltd",
        "account_number": "50200078451236",
        "ifsc": "HDFC0001204",
        "branch": "Adajan, Surat",
        "upi": "megatronix@hdfcbank",
    },
    "pricing": {"markup_percent": 40, "auto_price": True},
    "tax_rates": [0, 5, 12, 18, 28],
    "terms": {
        "quotation": "1. Prices are quoted in INR and are valid for 15 days from the quotation date.\n2. Delivery within 7-10 working days from confirmed order.\n3. 50% advance along with purchase order, balance before dispatch.\n4. Goods once sold will not be taken back.\n5. Warranty as per manufacturer terms.",
        "proforma": "1. This is a proforma invoice and not a demand for payment.\n2. Payment to be made by NEFT/RTGS to the bank account mentioned above.\n3. Goods will be dispatched after realisation of full payment.\n4. Prices are inclusive of packing, exclusive of freight.",
        "invoice": "1. Payment due within the credit period mentioned on this invoice.\n2. Interest @18% p.a. will be charged on delayed payments.\n3. All disputes subject to Surat jurisdiction only.\n4. Please quote the invoice number on all correspondence.",
        "purchase_order": "1. Please acknowledge receipt of this purchase order within 24 hours.\n2. Delivery must be made on or before the expected delivery date.\n3. Material must match the specification and quantity stated.\n4. Invoice must carry this PO number.",
    },
    "email": {
        "from_name": "Megatronix Vision",
        "from_email": "sales@megatronixvision.com",
        "reply_to": "sales@megatronixvision.com",
        "accountant_email": "accounts@megatronixvision.com",
        "director_email": "director@megatronixvision.com",
        "manager_email": "manager@megatronixvision.com",
        "smtp_host": "",
        "smtp_port": 587,
        "smtp_user": "",
        "smtp_password": "",
        "cc_rules": {
            "purchase_order": ["accounts@megatronixvision.com", "manager@megatronixvision.com"],
            "quotation": ["manager@megatronixvision.com"],
            "proforma": ["accounts@megatronixvision.com", "director@megatronixvision.com"],
            "invoice": ["accounts@megatronixvision.com", "director@megatronixvision.com"],
        },
    },
    "templates": {
        "quotation": {
            "subject": "Quotation {quotation_number} from {company_name}",
            "body": "Dear {customer_name},\n\nThank you for your enquiry. Please find attached our quotation {quotation_number} dated {document_date} for a total value of {total_amount}.\n\nThis quotation is valid until {due_date}. Do let us know if you need any clarification.\n\nWarm regards,\n{staff_name}\n{company_name}",
        },
        "proforma": {
            "subject": "Proforma Invoice {pi_number} - {company_name}",
            "body": "Dear {customer_name},\n\nPlease find attached proforma invoice {pi_number} dated {document_date} for {total_amount}.\n\nKindly arrange the payment to the bank details mentioned in the document so we can schedule your dispatch.\n\nWarm regards,\n{staff_name}\n{company_name}",
        },
        "invoice": {
            "subject": "Invoice {invoice_number} - {company_name}",
            "body": "Dear {customer_name},\n\nPlease find attached tax invoice {invoice_number} dated {document_date} for {invoice_total}. The payment is due on {due_date}.\n\nCurrent status: {payment_status}.\n\nThank you for your business.\n\n{staff_name}\n{company_name}",
        },
        "purchase_order": {
            "subject": "Purchase Order {po_number} - {company_name}",
            "body": "Dear {customer_name},\n\nPlease find our purchase order {po_number} dated {document_date} for a total of {total_amount}.\n\nKindly confirm acceptance and expected dispatch date.\n\nRegards,\n{staff_name}\n{company_name}",
        },
        "payment_reminder": {
            "subject": "Payment reminder - Invoice {invoice_number}",
            "body": "Dear {customer_name},\n\nThis is a gentle reminder that invoice {invoice_number} for {invoice_total} was due on {due_date} and is currently {payment_status}.\n\nRequest you to kindly process the payment.\n\nRegards,\n{staff_name}\n{company_name}",
        },
        "followup_reminder": {
            "subject": "Following up on your enquiry - {company_name}",
            "body": "Dear {customer_name},\n\nJust following up on your enquiry regarding {product_name}. Please let me know a convenient time to connect.\n\nRegards,\n{staff_name}\n{company_name}",
        },
    },
    "numbering": {
        "lead": {"prefix": "LEAD", "padding": 4},
        "customer": {"prefix": "CUST", "padding": 4},
        "quotation": {"prefix": "QT", "padding": 4},
        "proforma": {"prefix": "PI", "padding": 4},
        "invoice": {"prefix": "INV", "padding": 4},
        "purchase_order": {"prefix": "PO", "padding": 4},
        "payment": {"prefix": "PAY", "padding": 4},
        "stock": {"prefix": "STK", "padding": 4},
        "audit": {"prefix": "AUD", "padding": 4},
        "demo": {"prefix": "DEMO", "padding": 4},
        "expense": {"prefix": "EXP", "padding": 4},
        "repair": {"prefix": "EST", "padding": 4},
        "processing_job": {"prefix": "DPJ", "padding": 4},
        "direct_expense": {"prefix": "DCST", "padding": 4},
    },
    "notifications": {
        "followup_due": True, "overdue_followup": True, "lead_assigned": True,
        "payment_received": True, "low_stock": True, "invoice_overdue": True,
        "director_emails": [],
    },
    "branding": {"accent": "amber", "default_theme": "light"},
}


def _perm(mods, actions=None):
    return {m: list(actions or ALL_ACTIONS) for m in mods}


DEFAULT_ROLES = [
    {"key": "admin", "name": "Admin", "system": True, "description": "Full access to every module and all company data.",
     "permissions": {m: list(ALL_ACTIONS) for m in MODULES}},
    {"key": "sales", "name": "Sales Staff", "system": True, "description": "Owns leads, follow-ups and the full document flow for their own records.",
     "permissions": {
         "dashboard": ["view"],
         "crm": ["view", "add", "edit", "export", "email"],
         "customers": ["view", "edit", "export"],
         "quotations": ["view", "add", "edit", "export", "email"],
         "proformas": ["view", "add", "edit", "export", "email"],
         "invoices": ["view", "add", "edit", "export", "email"],
         "purchase_orders": ["view", "add", "edit", "export", "email"],
         "inventory": ["view"],
         "demos": ["view", "add", "edit", "export", "email"],
         "repairs": ["view", "add", "edit", "export", "email"],
         "profitability": ["view"],
     }},
    {"key": "telecaller", "name": "Telecaller", "system": True, "description": "Can only create leads in CRM and assign them to a salesperson.",
     "permissions": {"dashboard": ["view"], "crm": ["view", "add", "edit", "assign"], "demos": ["view"]}},
    {"key": "accountant", "name": "Accountant", "system": True, "description": "Books, receivables and physical stock audits.",
     "permissions": {
         "dashboard": ["view"],
         "customers": ["view", "export"],
         "quotations": ["view", "export"],
         "proformas": ["view", "export", "email"],
         "invoices": ["view", "add", "edit", "export", "email"],
         "purchase_orders": ["view", "export", "email"],
         "inventory": ["view", "add", "edit", "export"],
         "stock_audit": ["view", "add", "edit", "export"],
         "demos": ["view", "export"],
         "profitability": ["view", "add", "edit", "export"],
     }},
    {"key": "engineer", "name": "Service Engineer", "system": True,
     "description": "Repair estimates, service jobs and drone data processing work.",
     "permissions": {
         "dashboard": ["view"],
         "customers": ["view"],
         "crm": ["view"],
         "inventory": ["view"],
         "repairs": ["view", "add", "edit", "export", "email"],
         "processing": ["view", "add", "edit", "export"],
         "demos": ["view"],
     }},
    {"key": "staff", "name": "Other Staff", "system": False, "description": "General staff with read access to operational modules.",
     "permissions": {"dashboard": ["view"], "crm": ["view"], "customers": ["view"], "inventory": ["view", "add", "edit"]}},
]

ACCOUNTANT = ("Meghna Shah", "accounts@megatronixvision.com", "accountant", "Accountant", "Accounts", "+91 98795 11224")
ENGINEER = ("Aakash Verma", "service@megatronixvision.com", "engineer", "Service Engineer", "Service", "+91 98795 11225")

STAFF = [
    ("Rohan Mehta", "rohan.sales@megatronixvision.com", "sales", "Senior Sales Executive", "Sales", "+91 98795 11220"),
    ("Ayesha Khan", "ayesha.sales@megatronixvision.com", "sales", "Sales Executive", "Sales", "+91 98795 11221"),
    ("Nikhil Rao", "nikhil.tele@megatronixvision.com", "telecaller", "Telecaller", "Inside Sales", "+91 98795 11222"),
    ("Priya Nair", "priya.store@megatronixvision.com", "staff", "Store Incharge", "Warehouse", "+91 98795 11223"),
]

PRODUCTS = [
    ("Robusto Cases", "Robusto RC-4500 Hard Case", "RBC-4500", 4200, 18, "Nos", 6, "Waterproof IP67 injection moulded hard case with cubed foam, 455x330x152mm."),
    ("Robusto Cases", "Robusto RC-6800 Trolley Case", "RBC-6800", 7850, 18, "Nos", 4, "Heavy duty trolley hard case with retractable handle and pressure valve."),
    ("Robusto Cases", "Robusto RC-2200 Compact Case", "RBC-2200", 2450, 18, "Nos", 10, "Compact protective case for sensors and handheld instruments."),
    ("Drones", "Falcon X7 Survey Drone", "DRN-FX7", 168000, 18, "Nos", 2, "RTK survey drone with 45 min endurance and 20MP mechanical shutter camera."),
    ("Drones", "Falcon Mini M3 Inspection Drone", "DRN-M3", 92000, 18, "Nos", 3, "Compact inspection drone with thermal + visual dual payload."),
    ("Accessories", "Smart Charging Hub 6-Bay", "ACC-CH6", 11500, 18, "Nos", 5, "Six bay intelligent battery charging hub with balance charging."),
    ("Accessories", "Custom Foam Insert Set", "ACC-FM1", 850, 12, "Set", 20, "CNC cut PE foam insert customised to equipment layout."),
    ("Accessories", "Spare Propeller Kit", "ACC-PR4", 1900, 18, "Set", 15, "Low noise carbon propeller kit, set of 4 pairs."),
    ("Other Products", "Field Tripod Mount", "OTH-TP1", 5600, 18, "Nos", 6, "Aluminium field tripod with levelling head for ground stations."),
]

SUPPLIERS = [
    ("Shreeji Polymers", "Shreeji Polymers Pvt Ltd", "Mahesh Patel", "mahesh@shreejipoly.in", "+91 99250 33441", "24AACFS5521P1Z9", "Plot 44, GIDC Sachin, Surat 394230", ["Hard Cases"], "30 Days Credit"),
    ("Aerotech Imports", "Aerotech Imports LLP", "Kunal Shah", "kunal@aerotechimports.com", "+91 98200 77812", "27AAKFA9911L1ZR", "501 Tech Park, Andheri East, Mumbai 400069", ["Drones", "Accessories"], "50% Advance"),
    ("Vertex Components", "Vertex Components India", "Sneha Iyer", "sneha@vertexcomp.in", "+91 90040 22119", "29AAECV7712M1ZB", "18 Peenya Industrial Area, Bengaluru 560058", ["Accessories", "Other Products"], "15 Days Credit"),
]

CITIES = [("Surat", "Gujarat"), ("Ahmedabad", "Gujarat"), ("Mumbai", "Maharashtra"), ("Pune", "Maharashtra"),
          ("Bengaluru", "Karnataka"), ("Hyderabad", "Telangana"), ("Jaipur", "Rajasthan"), ("Indore", "Madhya Pradesh")]
SOURCES = ["Website", "IndiaMART", "Referral", "Exhibition", "Cold Call", "Amazon", "Walk-in"]
STATUSES = ["New Inquiry", "Contacted", "Follow-up Required", "Interested", "Quotation Created",
            "Negotiation", "Proforma Invoice Created", "Invoice Created", "Converted", "Lost", "On Hold"]
NAMES = ["Anil Deshmukh", "Kavita Sharma", "Rajesh Gupta", "Meera Joshi", "Sandeep Yadav", "Farhan Qureshi",
         "Divya Menon", "Vikram Singh", "Neha Bhatt", "Arjun Reddy", "Pooja Kulkarni", "Imran Sheikh",
         "Suresh Pillai", "Ritu Agarwal", "Manish Thakur", "Sonal Desai", "Harpreet Kaur", "Nitin Chawla"]
COMPANIES = ["Skyline Surveys", "GeoTerra Mapping", "Adani Infra Services", "Nimbus Aerials", "Sahyadri Power",
             "BluePeak Engineering", "Vayu Robotics", "Kalpataru Utilities", "Terra Scan Labs", "Orbit Media House",
             "Suryodaya Solar", "Vertex Mining Co", "Rapid Rescue Services", "Delta Marine Works",
             "Prism Broadcast", "IronGate Security", "Aarav Agritech", "Nexus Rail Projects"]


async def seed():
    existing = await db.settings.find_one({"_id": "app"})
    if not existing:
        await db.settings.insert_one(dict(DEFAULT_SETTINGS))
    else:
        num = existing.get("numbering") or {}
        add = {f"numbering.{k}": v for k, v in DEFAULT_SETTINGS["numbering"].items() if k not in num}
        if add:
            await db.settings.update_one({"_id": "app"}, {"$set": add})

    for r in DEFAULT_ROLES:
        await db.roles.update_one({"key": r["key"]}, {"$setOnInsert": r}, upsert=True)
        existing = await db.roles.find_one({"key": r["key"]}, {"_id": 0, "permissions": 1})
        missing = {f"permissions.{m}": a for m, a in r["permissions"].items()
                   if m not in (existing.get("permissions") or {})}
        if missing:
            await db.roles.update_one({"key": r["key"]}, {"$set": missing})

    admin = await db.users.find_one({"email": ADMIN_EMAIL})
    if not admin:
        admin = {
            "id": new_id(), "name": "Jaineel Patel", "email": ADMIN_EMAIL,
            "password": hash_password(ADMIN_PASSWORD), "role": "admin",
            "designation": "Director", "department": "Management", "phone": "+91 98250 41200",
            "active": True, "verified": True, "avatar": "", "theme": "light",
            "created_at": now_iso(), "last_login": None, "permission_overrides": {},
        }
        await db.users.insert_one(dict(admin))

    if await db.users.count_documents({}) <= 1:
        for name, email, role, desig, dept, phone in STAFF:
            await db.users.insert_one({
                "id": new_id(), "name": name, "email": email,
                "password": hash_password("Staff@123"), "role": role,
                "designation": desig, "department": dept, "phone": phone,
                "active": True, "verified": True, "avatar": "", "theme": "light",
                "created_at": now_iso(), "last_login": None, "permission_overrides": {},
            })

    if not await db.users.find_one({"email": ACCOUNTANT[1]}):
        name, email, role, desig, dept, phone = ACCOUNTANT
        await db.users.insert_one({
            "id": new_id(), "name": name, "email": email,
            "password": hash_password("Staff@123"), "role": role,
            "designation": desig, "department": dept, "phone": phone,
            "active": True, "verified": True, "avatar": "", "theme": "light",
            "created_at": now_iso(), "last_login": None, "permission_overrides": {},
        })

    if not await db.users.find_one({"email": ENGINEER[1]}):
        name, email, role, desig, dept, phone = ENGINEER
        await db.users.insert_one({
            "id": new_id(), "name": name, "email": email,
            "password": hash_password("Staff@123"), "role": role,
            "designation": desig, "department": dept, "phone": phone,
            "active": True, "verified": True, "avatar": "", "theme": "light",
            "created_at": now_iso(), "last_login": None, "permission_overrides": {},
        })

    for name, email in (("Jaineel Patel", "jaineel014@gmail.com"),
                        ("Raybotix Web", "web.raybotix@gmail.com")):
        if not await db.users.find_one({"email": email}):
            await db.users.insert_one({
                "id": new_id(), "name": name, "email": email,
                "password": hash_password("Admin@123"), "role": "admin",
                "designation": "Administrator", "department": "Management", "phone": "",
                "active": True, "verified": True, "avatar": "", "theme": "light",
                "created_at": now_iso(), "last_login": None, "permission_overrides": {},
            })

    if await db.products.count_documents({}) == 0:
        for cat in ["Hard Cases", "Drones", "Accessories", "Other Products"]:
            await db.categories.insert_one({"id": new_id(), "name": cat, "active": True, "created_at": now_iso()})
        # "Robusto Cases" is the brand line for hard cases
        await db.categories.insert_one({"id": new_id(), "name": "Robusto Cases", "active": True, "created_at": now_iso()})
        for cat, name, sku, cost, tax, uom, minlvl, desc in PRODUCTS:
            await db.products.insert_one({
                "id": new_id(), "name": name, "sku": sku, "category": cat, "description": desc,
                "purchase_cost": cost, "selling_price": round(cost * 1.4), "tax_rate": tax,
                "uom": uom, "min_stock": minlvl, "barcode": f"890{random.randint(1000000000, 9999999999)}",
                "image": "", "active": True, "created_at": now_iso(),
            })

    if await db.suppliers.count_documents({}) == 0:
        for nm, comp, cp, em, ph, gst, addr, cats, terms in SUPPLIERS:
            await db.suppliers.insert_one({
                "id": new_id(), "name": nm, "company": comp, "contact_person": cp, "email": em,
                "phone": ph, "gstin": gst, "address": addr, "categories": cats,
                "payment_terms": terms, "bank_details": "", "notes": "", "active": True,
                "created_at": now_iso(),
            })

    if await db.inventory.count_documents({}) == 0:
        async for p in db.products.find({}, {"_id": 0}):
            qty = random.choice([0, 2, 3, 5, 8, 12, 18, 25])
            await db.inventory.insert_one({
                "id": new_id(), "product_id": p["id"], "product_name": p["name"], "sku": p["sku"],
                "category": p["category"], "barcode": p["barcode"], "qty": qty, "reserved": random.choice([0, 0, 1, 2]),
                "min_stock": p["min_stock"], "purchase_cost": p["purchase_cost"], "selling_price": p["selling_price"],
                "supplier": random.choice([s[0] for s in SUPPLIERS]), "updated_at": now_iso(), "created_at": now_iso(),
            })

    if await db.leads.count_documents({}) == 0:
        await _seed_leads()

    if await db.quotations.count_documents({}) == 0:
        await _seed_documents()


async def _seed_documents():
    """Create a realistic document trail: quotations -> proformas -> invoices -> POs."""
    settings = await db.settings.find_one({"_id": "app"}) or {}
    terms = settings.get("terms") or {}
    products = await db.products.find({}, {"_id": 0}).to_list(50)
    suppliers = await db.suppliers.find({}, {"_id": 0}).to_list(10)
    users = {u["id"]: u async for u in db.users.find({}, {"_id": 0})}
    leads = await db.leads.find({"status": {"$in": [
        "Quotation Created", "Negotiation", "Proforma Invoice Created",
        "Invoice Created", "Converted"]}}, {"_id": 0}).to_list(50)
    today = dt.date.today()

    async def build(kind, num_kind, lead, owner, status, days_ago, coll, extra=None):
        items = []
        for p in random.sample(products, random.randint(1, 3)):
            qty = random.randint(1, 6)
            items.append({"product_id": p["id"], "name": p["name"], "description": p["description"],
                          "qty": qty, "price": p["selling_price"], "tax_rate": p["tax_rate"]})
        sub = sum(i["qty"] * i["price"] for i in items)
        tax = sum(i["qty"] * i["price"] * i["tax_rate"] / 100 for i in items)
        disc = random.choice([0, 0, 0, round(sub * 0.03)])
        d = today - dt.timedelta(days=days_ago)
        doc = {
            "id": new_id(), "number": await next_number(num_kind), "kind": kind,
            "lead_id": lead["id"], "customer_name": lead["customer_name"], "company": lead["company"],
            "email": lead["email"], "phone": lead["phone"], "address": lead["address"], "gstin": "",
            "date": d.isoformat(), "valid_until": (d + dt.timedelta(days=15)).isoformat(),
            "due_date": (d + dt.timedelta(days=15)).isoformat(), "expected_delivery": "",
            "items": items, "discount": disc, "subtotal": round(sub, 2), "tax_total": round(tax, 2),
            "total": round(sub + tax - disc, 2), "status": status,
            "terms": terms.get(num_kind, ""), "notes": "", "paid_amount": 0, "attachments": [],
            "payment_terms": "50% advance, balance before dispatch",
            "created_by": owner["id"], "created_by_name": owner["name"], "assigned_to": owner["id"],
            "created_at": (d.isoformat() + "T11:00:00+00:00"), "updated_at": now_iso(),
        }
        doc.update(extra or {})
        await db[coll].insert_one(dict(doc))
        return doc

    for lead in leads:
        owner = users.get(lead.get("assigned_to")) or list(users.values())[0]
        q = await build("quotations", "quotation", lead, owner,
                        random.choice(["Sent", "Accepted", "Draft"]), random.randint(20, 60), "quotations")
        if lead["status"] in ("Proforma Invoice Created", "Invoice Created", "Converted"):
            await build("proformas", "proforma", lead, owner, "Sent", random.randint(10, 20), "proformas",
                        {"source_doc": q["number"]})
        if lead["status"] in ("Invoice Created", "Converted"):
            inv = await build("invoices", "invoice", lead, owner, "Unpaid", random.randint(5, 110), "invoices")
            if random.random() > 0.4:
                paid = inv["total"] if random.random() > 0.5 else round(inv["total"] * 0.5)
                await db.invoices.update_one({"id": inv["id"]}, {"$set": {
                    "paid_amount": paid, "status": "Paid" if paid >= inv["total"] else "Partially Paid"}})
                await db.payments.insert_one({
                    "id": new_id(), "number": await next_number("payment"), "doc_id": inv["id"],
                    "doc_number": inv["number"], "amount": paid, "date": inv["date"],
                    "mode": random.choice(["NEFT", "RTGS", "UPI", "Cheque"]),
                    "reference": f"TXN{random.randint(100000, 999999)}", "bank": "HDFC Bank",
                    "remarks": "", "received_by": owner["name"], "received_by_id": owner["id"],
                    "created_at": now_iso(),
                })
            if not lead.get("customer_no"):
                await db.leads.update_one({"id": lead["id"]}, {"$set": {
                    "is_customer": True, "customer_no": await next_number("customer"),
                    "customer_since": inv["created_at"]}})

    # A few purchase orders
    sales_users = [u for u in users.values() if u.get("role") in ("sales", "admin")]
    for i in range(5):
        sup = random.choice(suppliers)
        owner = random.choice(sales_users)
        items = []
        for p in random.sample(products, random.randint(1, 3)):
            items.append({"product_id": p["id"], "name": p["name"], "description": p["description"],
                          "qty": random.randint(2, 12), "price": p["purchase_cost"], "tax_rate": p["tax_rate"]})
        sub = sum(x["qty"] * x["price"] for x in items)
        tax = sum(x["qty"] * x["price"] * x["tax_rate"] / 100 for x in items)
        d = today - dt.timedelta(days=random.randint(2, 40))
        await db.purchase_orders.insert_one({
            "id": new_id(), "number": await next_number("purchase_order"), "kind": "purchase-orders",
            "lead_id": "", "supplier_id": sup["id"], "supplier_name": sup["name"],
            "customer_name": "", "company": sup["company"], "email": sup["email"], "phone": sup["phone"],
            "address": sup["address"], "gstin": sup["gstin"],
            "purpose": random.choice(["Stock Replenishment", "Customer Order", "Amazon Order"]),
            "date": d.isoformat(), "expected_delivery": (d + dt.timedelta(days=10)).isoformat(),
            "payment_terms": sup.get("payment_terms", ""), "items": items, "discount": 0,
            "subtotal": round(sub, 2), "tax_total": round(tax, 2), "total": round(sub + tax, 2),
            "status": random.choice(["Draft", "Sent", "Approved", "Fully Received"]),
            "terms": terms.get("purchase_order", ""), "notes": "", "paid_amount": 0, "attachments": [],
            "created_by": owner["id"], "created_by_name": owner["name"], "assigned_to": owner["id"],
            "created_at": d.isoformat() + "T10:00:00+00:00", "updated_at": now_iso(),
        })


async def _seed_leads():
    users = await db.users.find({"role": {"$in": ["sales"]}}, {"_id": 0}).to_list(10)
    tele = await db.users.find_one({"role": "telecaller"}, {"_id": 0})
    admin = await db.users.find_one({"role": "admin"}, {"_id": 0})
    products = await db.products.find({}, {"_id": 0}).to_list(50)
    if not users:
        return
    today = dt.date.today()
    for i in range(22):
        city, state = random.choice(CITIES)
        owner = random.choice(users)
        creator = random.choice([tele, owner, admin])
        status = random.choices(STATUSES, weights=[6, 5, 5, 4, 3, 2, 2, 2, 2, 2, 1])[0]
        created = today - dt.timedelta(days=random.randint(0, 75))
        prod = random.choice(products)
        lead_no = await next_number("lead")
        lid = new_id()
        lead = {
            "id": lid, "lead_no": lead_no, "customer_name": NAMES[i % len(NAMES)],
            "company": COMPANIES[i % len(COMPANIES)],
            "phone": f"+91 9{random.randint(100000000, 899999999)}",
            "alt_phone": "", "email": f"contact{i+1}@{COMPANIES[i % len(COMPANIES)].split()[0].lower()}.com",
            "city": city, "state": state, "address": f"{random.randint(1,99)}, {city} Industrial Estate, {state}",
            "inquiry": random.choice([
                "Requires protective transit cases for survey equipment, quantity 12.",
                "Looking for an RTK survey drone for a highway alignment project.",
                "Needs replacement foam inserts and a charging hub for existing fleet.",
                "Bulk enquiry for hard cases with custom branding for a government tender.",
                "Interested in a thermal inspection drone for solar plant audits.",
            ]),
            "product": prod["name"], "source": random.choice(SOURCES), "status": status,
            "assigned_to": owner["id"], "assigned_to_name": owner["name"],
            "created_by": creator["id"], "created_by_name": creator["name"],
            "created_at": created.isoformat() + "T09:30:00+00:00",
            "updated_at": created.isoformat() + "T09:30:00+00:00",
            "notes": "", "attachments": [], "value": prod["selling_price"] * random.randint(1, 8),
            "assignment_history": [{"at": created.isoformat(), "to": owner["name"], "by": (creator or {}).get("name", "System")}],
            "is_customer": status in ("Invoice Created", "Converted"),
        }
        await db.leads.insert_one(dict(lead))
        for f in range(random.randint(0, 3)):
            fdate = created + dt.timedelta(days=(f + 1) * random.randint(2, 8))
            done = fdate <= today
            nxt = fdate + dt.timedelta(days=random.randint(1, 12))
            await db.followups.insert_one({
                "id": new_id(), "lead_id": lid, "lead_no": lead_no, "customer_name": lead["customer_name"],
                "company": lead["company"],
                "date": fdate.isoformat(), "time": random.choice(["10:00", "11:30", "14:00", "16:30"]),
                "remarks": random.choice([
                    "Spoke to the purchase head, sharing detailed specification sheet.",
                    "Client asked for a revised price with bulk discount.",
                    "Requested a product demo at their facility next week.",
                    "Budget approval pending from management.",
                    "Sent catalogue on WhatsApp, awaiting confirmation.",
                ]),
                "next_date": nxt.isoformat(),
                "next_action": random.choice(["Call back", "Send quotation", "Schedule demo", "Site visit", "Share catalogue"]),
                "status": "Completed" if done else "Scheduled",
                "assigned_to": owner["id"], "assigned_to_name": owner["name"],
                "created_by": owner["id"], "created_by_name": owner["name"],
                "created_at": now_iso(),
            })
        # a few due-today / overdue follow-ups for realism
        if i % 4 == 0:
            d = today if i % 8 == 0 else today - dt.timedelta(days=random.randint(1, 6))
            await db.followups.insert_one({
                "id": new_id(), "lead_id": lid, "lead_no": lead_no, "customer_name": lead["customer_name"],
                "company": lead["company"], "date": d.isoformat(), "time": "11:00",
                "remarks": "Confirm final quantity and freight terms.", "next_date": "",
                "next_action": "Call back", "status": "Scheduled",
                "assigned_to": owner["id"], "assigned_to_name": owner["name"],
                "created_by": owner["id"], "created_by_name": owner["name"], "created_at": now_iso(),
            })
