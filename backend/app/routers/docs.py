import datetime as dt
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..ai import ask_json
from ..db import db, next_number
from ..emailer import default_cc, render, send_email
from ..security import get_current_user, new_id, now_iso, require, scope_filter
from ..stock import stock_out_for_invoice
from ..utils import admin_ids, clean, diff, log, notify

router = APIRouter(tags=["documents"])

COLL = {"quotations": "quotations", "proformas": "proformas",
        "invoices": "invoices", "purchase-orders": "purchase_orders"}
NUM = {"quotations": "quotation", "proformas": "proforma",
       "invoices": "invoice", "purchase-orders": "purchase_order"}
MODULE = {"quotations": "quotations", "proformas": "proformas",
          "invoices": "invoices", "purchase-orders": "purchase_orders"}
TERMS_KEY = {"quotations": "quotation", "proformas": "proforma",
             "invoices": "invoice", "purchase-orders": "purchase_order"}

CHARGE_NAMES = [
    "Freight / Shipping Charges", "Drawing / Design Charges", "Packing Charges",
    "Installation Charges", "Training / Demo Charges", "Travel / Conveyance Charges",
    "Handling Charges", "Insurance Charges", "Other Charges",
]

STATUSES = {
    "quotations": ["Draft", "Sent", "Accepted", "Rejected", "Expired", "Converted to Proforma Invoice"],
    "proformas": ["Draft", "Sent", "Payment Pending", "Partially Paid", "Paid", "Converted to Invoice", "Cancelled"],
    "invoices": ["Draft", "Sent", "Unpaid", "Partially Paid", "Paid", "Overdue", "Cancelled"],
    "purchase-orders": ["Draft", "Sent", "Approved", "Partially Received", "Fully Received", "Cancelled"],
}


class Item(BaseModel):
    product_id: Optional[str] = ""
    name: str
    description: Optional[str] = ""
    qty: float = 1
    price: float = 0
    tax_rate: float = 18


class Charge(BaseModel):
    name: str
    kind: Literal["fixed", "percent"] = "fixed"   # percent is of the item subtotal
    value: float = Field(default=0, ge=0)
    taxable: bool = True
    tax_rate: float = Field(default=18, ge=0, le=100)
    remarks: Optional[str] = ""
    show_on_print: bool = True
    cost_amount: float = Field(default=0, ge=0)   # what it costs us, used by Profitability


class DocIn(BaseModel):
    lead_id: Optional[str] = ""
    customer_name: Optional[str] = ""
    company: Optional[str] = ""
    email: Optional[str] = ""
    phone: Optional[str] = ""
    address: Optional[str] = ""
    gstin: Optional[str] = ""
    date: Optional[str] = ""
    valid_until: Optional[str] = ""
    due_date: Optional[str] = ""
    items: List[Item] = []
    charges: List[Charge] = []
    discount: float = 0
    terms: Optional[str] = ""
    notes: Optional[str] = ""
    status: Optional[str] = "Draft"
    # purchase order specific
    supplier_id: Optional[str] = ""
    supplier_name: Optional[str] = ""
    purpose: Optional[str] = "Stock Replenishment"
    payment_terms: Optional[str] = ""
    expected_delivery: Optional[str] = ""


def charge_amount(c: dict, item_sub: float) -> float:
    v = float(c.get("value") or 0)
    return round(item_sub * v / 100, 2) if c.get("kind") == "percent" else round(v, 2)


def compute(items, discount=0, charges=None):
    """Subtotal -> additional charges -> discount -> tax -> grand total."""
    sub = sum(i["qty"] * i["price"] for i in items)
    tax = sum(i["qty"] * i["price"] * (i.get("tax_rate", 0) / 100) for i in items)
    ch_total = 0.0
    for c in (charges or []):
        amount = charge_amount(c, sub)
        ch_total += amount
        if c.get("taxable", True):
            tax += amount * float(c.get("tax_rate") or 0) / 100
    total = max(0, sub + ch_total + tax - (discount or 0))
    return round(sub, 2), round(tax, 2), round(total, 2), round(ch_total, 2)


async def remember_charges(charges):
    """Keep a usage count so the charges you actually use come first next time."""
    for c in charges or []:
        name = (c.get("name") or "").strip()
        if name:
            await db.charge_usage.update_one({"_id": name}, {
                "$inc": {"count": 1}, "$set": {"last_used": now_iso(),
                                               "last_kind": c.get("kind"),
                                               "last_value": c.get("value"),
                                               "last_tax_rate": c.get("tax_rate"),
                                               "last_taxable": c.get("taxable", True)}}, upsert=True)


def check_kind(kind: str):
    if kind not in COLL:
        raise HTTPException(404, "Unknown document type.")


@router.get("/documents/{kind}")
async def list_docs(kind: str, user: dict = Depends(get_current_user),
                    q: Optional[str] = None, status: Optional[str] = None,
                    created_by: Optional[str] = None, date_from: Optional[str] = None,
                    date_to: Optional[str] = None, page: int = 1, limit: int = 50):
    check_kind(kind)
    await require(MODULE[kind], "view")(user)
    f = {}
    if status and status != "all":
        f["status"] = status
    if created_by and created_by != "all":
        f["created_by"] = created_by
    if date_from or date_to:
        rng = {}
        if date_from:
            rng["$gte"] = date_from
        if date_to:
            rng["$lte"] = date_to
        f["date"] = rng
    if q:
        f["$or"] = [{k: {"$regex": q, "$options": "i"}} for k in
                    ("number", "customer_name", "company", "supplier_name", "email")]
    query = scope_filter(user, f)
    total = await db[COLL[kind]].count_documents(query)
    items = await db[COLL[kind]].find(query, {"_id": 0}).sort("created_at", -1) \
        .skip((page - 1) * limit).limit(limit).to_list(limit)
    return {"items": items, "total": total, "statuses": STATUSES[kind]}


@router.get("/documents/{kind}/{did}")
async def get_doc(kind: str, did: str, user: dict = Depends(get_current_user)):
    check_kind(kind)
    await require(MODULE[kind], "view")(user)
    doc = await db[COLL[kind]].find_one(scope_filter(user, {"id": did}), {"_id": 0})
    if not doc:
        raise HTTPException(404, "Document not found or you do not have access to it.")
    payments = await db.payments.find({"doc_id": did}, {"_id": 0}).sort("created_at", -1).to_list(100)
    settings = await db.settings.find_one({"_id": "app"}, {"_id": 0}) or {}
    return {"doc": doc, "payments": payments,
            "company": settings.get("company"), "bank": settings.get("bank")}


@router.post("/documents/{kind}")
async def create_doc(kind: str, body: DocIn, user: dict = Depends(get_current_user)):
    check_kind(kind)
    await require(MODULE[kind], "add")(user)
    settings = await db.settings.find_one({"_id": "app"}) or {}
    items = [i.model_dump() for i in body.items]
    charges = [c.model_dump() for c in body.charges]
    sub, tax, total, ch_total = compute(items, body.discount, charges)
    number = await next_number(NUM[kind])
    doc = body.model_dump()
    doc["items"] = items
    doc["charges"] = charges
    doc.update({
        "id": new_id(), "number": number, "kind": kind,
        "date": body.date or dt.date.today().isoformat(),
        "subtotal": sub, "tax_total": tax, "total": total, "charges_total": ch_total,
        "terms": body.terms or (settings.get("terms") or {}).get(TERMS_KEY[kind], ""),
        "created_by": user["id"], "created_by_name": user["name"],
        "assigned_to": user["id"], "created_at": now_iso(), "updated_at": now_iso(),
        "paid_amount": 0, "attachments": [],
    })
    await db[COLL[kind]].insert_one(dict(doc))
    await remember_charges(charges)
    await log(user, "create", MODULE[kind], f"Created {kind[:-1]} {number}", number)
    if body.lead_id:
        lead_status = {"quotations": "Quotation Created", "proformas": "Proforma Invoice Created",
                       "invoices": "Invoice Created"}.get(kind)
        upd = {"updated_at": now_iso()}
        if lead_status:
            upd["status"] = lead_status
        if kind == "invoices":
            lead = await db.leads.find_one({"id": body.lead_id}, {"_id": 0})
            if lead and not lead.get("is_customer"):
                upd["is_customer"] = True
                upd["customer_no"] = await next_number("customer")
                upd["customer_since"] = now_iso()
                await log(user, "convert", "customers",
                          f"{lead.get('customer_name')} moved to Customers", lead.get("lead_no"))
        await db.leads.update_one({"id": body.lead_id}, {"$set": upd})
    if kind == "invoices":
        doc["stock_out"] = await stock_out_for_invoice(user, doc)
    return clean(doc)


@router.patch("/documents/{kind}/{did}")
async def update_doc(kind: str, did: str, body: DocIn, user: dict = Depends(get_current_user)):
    check_kind(kind)
    await require(MODULE[kind], "edit")(user)
    old = await db[COLL[kind]].find_one(scope_filter(user, {"id": did}), {"_id": 0})
    if not old:
        raise HTTPException(404, "Document not found or you do not have access to it.")
    items = [i.model_dump() for i in body.items]
    charges = [c.model_dump() for c in body.charges]
    sub, tax, total, ch_total = compute(items, body.discount, charges)
    upd = body.model_dump()
    upd["items"] = items
    upd["charges"] = charges
    upd.update({"subtotal": sub, "tax_total": tax, "total": total, "charges_total": ch_total,
                "updated_at": now_iso()})
    await remember_charges(charges)
    await db[COLL[kind]].update_one({"id": did}, {"$set": upd})
    await log(user, "update", MODULE[kind], f"Updated {old.get('number')}", old.get("number"), diff(old, upd))
    return await db[COLL[kind]].find_one({"id": did}, {"_id": 0})


class StatusIn(BaseModel):
    status: str


@router.post("/documents/{kind}/{did}/status")
async def set_status(kind: str, did: str, body: StatusIn, user: dict = Depends(get_current_user)):
    check_kind(kind)
    action = "approve" if body.status in ("Approved", "Accepted") else "edit"
    await require(MODULE[kind], action)(user)
    old = await db[COLL[kind]].find_one(scope_filter(user, {"id": did}), {"_id": 0})
    if not old:
        raise HTTPException(404, "Document not found or you do not have access to it.")
    await db[COLL[kind]].update_one({"id": did}, {"$set": {"status": body.status, "updated_at": now_iso()}})
    await log(user, "update", MODULE[kind], f"Status changed to {body.status}", old.get("number"),
              [{"field": "status", "from": old.get("status"), "to": body.status}])
    if body.status == "Accepted":
        await notify(await admin_ids(), "Quotation accepted",
                     f"{old.get('number')} for {old.get('customer_name')} was marked accepted.", "success")
    if kind == "purchase-orders" and body.status == "Approved":
        await notify([old.get("created_by")] + await admin_ids(), "Purchase order approved",
                     f"{old.get('number')} has been approved.", "success")
    return await db[COLL[kind]].find_one({"id": did}, {"_id": 0})


@router.delete("/documents/{kind}/{did}")
async def delete_doc(kind: str, did: str, user: dict = Depends(get_current_user)):
    check_kind(kind)
    await require(MODULE[kind], "delete")(user)
    old = await db[COLL[kind]].find_one(scope_filter(user, {"id": did}), {"_id": 0})
    if not old:
        raise HTTPException(404, "Document not found or you do not have access to it.")
    await db[COLL[kind]].delete_one({"id": did})
    await log(user, "delete", MODULE[kind], f"Deleted {old.get('number')}", old.get("number"))
    return {"ok": True}


# ---------------- Conversion ----------------
@router.post("/documents/{kind}/{did}/convert")
async def convert(kind: str, did: str, user: dict = Depends(get_current_user)):
    check_kind(kind)
    target = {"quotations": "proformas", "proformas": "invoices"}.get(kind)
    if not target:
        raise HTTPException(400, "This document cannot be converted further.")
    await require(MODULE[target], "add")(user)
    src = await db[COLL[kind]].find_one(scope_filter(user, {"id": did}), {"_id": 0})
    if not src:
        raise HTTPException(404, "Document not found or you do not have access to it.")
    settings = await db.settings.find_one({"_id": "app"}) or {}
    number = await next_number(NUM[target])
    new_doc = {k: v for k, v in src.items() if k not in ("id", "number", "status", "created_at", "kind")}
    new_doc.update({
        "id": new_id(), "number": number, "kind": target, "status": "Draft",
        "date": dt.date.today().isoformat(),
        "due_date": (dt.date.today() + dt.timedelta(days=7 if target == "invoices" else 15)).isoformat(),
        "terms": (settings.get("terms") or {}).get(TERMS_KEY[target], ""),
        "source_doc": src.get("number"), "paid_amount": 0,
        "created_by": user["id"], "created_by_name": user["name"],
        "created_at": now_iso(), "updated_at": now_iso(),
    })
    await db[COLL[target]].insert_one(dict(new_doc))
    await db[COLL[kind]].update_one({"id": did}, {"$set": {
        "status": "Converted to Proforma Invoice" if kind == "quotations" else "Converted to Invoice"}})
    await log(user, "convert", MODULE[target], f"Converted {src.get('number')} to {number}", number)
    if new_doc.get("lead_id"):
        upd = {"status": "Proforma Invoice Created" if target == "proformas" else "Invoice Created",
               "updated_at": now_iso()}
        if target == "invoices":
            lead = await db.leads.find_one({"id": new_doc["lead_id"]}, {"_id": 0})
            if lead and not lead.get("is_customer"):
                upd.update({"is_customer": True, "customer_no": await next_number("customer"),
                            "customer_since": now_iso()})
        await db.leads.update_one({"id": new_doc["lead_id"]}, {"$set": upd})
    if target == "invoices":
        new_doc["stock_out"] = await stock_out_for_invoice(user, new_doc)
    return clean(new_doc)


# ---------------- Email ----------------
class EmailIn(BaseModel):
    to: List[str]
    cc: Optional[List[str]] = []
    subject: str
    body: str


@router.get("/documents/{kind}/{did}/email-preview")
async def email_preview(kind: str, did: str, user: dict = Depends(get_current_user)):
    check_kind(kind)
    await require(MODULE[kind], "email")(user)
    doc = await db[COLL[kind]].find_one(scope_filter(user, {"id": did}), {"_id": 0})
    if not doc:
        raise HTTPException(404, "Document not found or you do not have access to it.")
    settings = await db.settings.find_one({"_id": "app"}) or {}
    tkey = TERMS_KEY[kind]
    tpl = (settings.get("templates") or {}).get(tkey, {})
    company = (settings.get("company") or {}).get("name", "")
    ctx = {
        "customer_name": doc.get("customer_name") or doc.get("supplier_name") or "",
        "company_name": company, "staff_name": user.get("name"),
        "quotation_number": doc.get("number"), "pi_number": doc.get("number"),
        "invoice_number": doc.get("number"), "po_number": doc.get("number"),
        "document_number": doc.get("number"), "document_date": doc.get("date"),
        "due_date": doc.get("due_date") or doc.get("valid_until") or "-",
        "total_amount": f"Rs. {doc.get('total', 0):,.2f}",
        "invoice_total": f"Rs. {doc.get('total', 0):,.2f}",
        "payment_status": doc.get("status", ""),
        "product_name": (doc.get("items") or [{}])[0].get("name", ""),
    }
    to = [doc.get("email")] if doc.get("email") else []
    if kind == "purchase-orders" and doc.get("supplier_id"):
        sup = await db.suppliers.find_one({"id": doc["supplier_id"]}, {"_id": 0})
        if sup:
            to = [sup.get("email")]
    return {"to": [t for t in to if t], "cc": await default_cc(tkey),
            "subject": render(tpl.get("subject", ""), ctx), "body": render(tpl.get("body", ""), ctx)}


@router.post("/documents/{kind}/{did}/email")
async def email_doc(kind: str, did: str, body: EmailIn, user: dict = Depends(get_current_user)):
    check_kind(kind)
    await require(MODULE[kind], "email")(user)
    doc = await db[COLL[kind]].find_one(scope_filter(user, {"id": did}), {"_id": 0})
    if not doc:
        raise HTTPException(404, "Document not found or you do not have access to it.")
    if not body.to:
        raise HTTPException(400, "Please add at least one recipient.")
    res = await send_email(body.to, body.subject, body.body, body.cc,
                           kind=TERMS_KEY[kind], meta={"doc_id": did, "number": doc.get("number")})
    if doc.get("status") == "Draft":
        await db[COLL[kind]].update_one({"id": did}, {"$set": {"status": "Sent"}})
    await log(user, "email", MODULE[kind], f"Emailed {doc.get('number')} to {', '.join(body.to)}", doc.get("number"))
    return res


# ---------------- Payments ----------------
class PaymentIn(BaseModel):
    doc_id: str
    amount: float
    date: str
    mode: str = "NEFT"
    reference: Optional[str] = ""
    bank: Optional[str] = ""
    remarks: Optional[str] = ""


@router.post("/payments")
async def add_payment(body: PaymentIn, user: dict = Depends(require("invoices", "edit"))):
    inv = await db.invoices.find_one(scope_filter(user, {"id": body.doc_id}), {"_id": 0})
    coll = "invoices"
    if not inv:
        inv = await db.proformas.find_one(scope_filter(user, {"id": body.doc_id}), {"_id": 0})
        coll = "proformas"
    if not inv:
        raise HTTPException(404, "Document not found or you do not have access to it.")
    pay_no = await next_number("payment")
    doc = body.model_dump()
    doc.update({"id": new_id(), "number": pay_no, "doc_number": inv.get("number"),
                "received_by": user["name"], "received_by_id": user["id"], "created_at": now_iso()})
    await db.payments.insert_one(dict(doc))
    paid = (inv.get("paid_amount") or 0) + body.amount
    status = "Paid" if paid >= inv.get("total", 0) - 0.5 else "Partially Paid"
    await db[coll].update_one({"id": body.doc_id}, {"$set": {"paid_amount": round(paid, 2), "status": status}})
    await log(user, "create", "invoices", f"Recorded payment of Rs. {body.amount:,.2f}", inv.get("number"))
    await notify(await admin_ids(), "Payment received",
                 f"Rs. {body.amount:,.2f} received against {inv.get('number')}.", "success")
    return clean(doc)


@router.get("/payments")
async def list_payments(user: dict = Depends(require("invoices", "view")), doc_id: Optional[str] = None):
    f = {"doc_id": doc_id} if doc_id else {}
    if user.get("role") != "admin":
        f["received_by_id"] = user["id"]
    return await db.payments.find(f, {"_id": 0}).sort("created_at", -1).to_list(300)


# ---------------- Receivables & ageing ----------------
@router.get("/receivables")
async def receivables(user: dict = Depends(require("invoices", "view"))):
    """Outstanding money, bucketed by how overdue it is."""
    today = dt.date.today()
    rows = []
    async for inv in db.invoices.find(scope_filter(user, {"status": {"$nin": ["Paid", "Cancelled", "Draft"]}}), {"_id": 0}):
        due = inv.get("total", 0) - (inv.get("paid_amount") or 0)
        if due <= 0.5:
            continue
        try:
            dd = dt.date.fromisoformat((inv.get("due_date") or inv.get("date"))[:10])
        except Exception:
            dd = today
        overdue_days = (today - dd).days
        bucket = ("Not due" if overdue_days <= 0 else "1-30 days" if overdue_days <= 30
                  else "31-60 days" if overdue_days <= 60 else "61-90 days" if overdue_days <= 90
                  else "90+ days")
        rows.append({
            "id": inv["id"], "number": inv["number"], "customer_name": inv.get("customer_name"),
            "company": inv.get("company"), "email": inv.get("email"), "date": inv.get("date"),
            "due_date": inv.get("due_date"), "total": inv.get("total"),
            "paid_amount": inv.get("paid_amount") or 0, "outstanding": round(due, 2),
            "status": inv.get("status"), "created_by_name": inv.get("created_by_name"),
            "overdue_days": max(0, overdue_days), "bucket": bucket,
        })
    rows.sort(key=lambda r: -r["overdue_days"])
    buckets = {}
    for r in rows:
        b = buckets.setdefault(r["bucket"], {"bucket": r["bucket"], "count": 0, "amount": 0})
        b["count"] += 1
        b["amount"] = round(b["amount"] + r["outstanding"], 2)
    order = ["Not due", "1-30 days", "31-60 days", "61-90 days", "90+ days"]
    return {
        "rows": rows,
        "buckets": [buckets[k] for k in order if k in buckets],
        "total_outstanding": round(sum(r["outstanding"] for r in rows), 2),
        "overdue_outstanding": round(sum(r["outstanding"] for r in rows if r["overdue_days"] > 0), 2),
        "overdue_count": len([r for r in rows if r["overdue_days"] > 0]),
    }


@router.get("/invoices/{did}/reminder-preview")
async def reminder_preview(did: str, user: dict = Depends(require("invoices", "email"))):
    doc = await db.invoices.find_one(scope_filter(user, {"id": did}), {"_id": 0})
    if not doc:
        raise HTTPException(404, "Invoice not found or you do not have access to it.")
    settings = await db.settings.find_one({"_id": "app"}) or {}
    tpl = (settings.get("templates") or {}).get("payment_reminder", {})
    company = (settings.get("company") or {}).get("name", "")
    due = (doc.get("total", 0) or 0) - (doc.get("paid_amount") or 0)
    ctx = {
        "customer_name": doc.get("customer_name", ""), "company_name": company,
        "staff_name": user.get("name"), "invoice_number": doc.get("number"),
        "document_number": doc.get("number"), "document_date": doc.get("date"),
        "due_date": doc.get("due_date") or "-",
        "invoice_total": f"Rs. {doc.get('total', 0):,.2f}",
        "total_amount": f"Rs. {due:,.2f}",
        "payment_status": doc.get("status", ""),
        "product_name": (doc.get("items") or [{}])[0].get("name", ""),
    }
    return {"to": [doc["email"]] if doc.get("email") else [], "cc": await default_cc("invoice"),
            "subject": render(tpl.get("subject", ""), ctx), "body": render(tpl.get("body", ""), ctx)}


@router.post("/invoices/{did}/reminder")
async def send_reminder(did: str, body: EmailIn, user: dict = Depends(require("invoices", "email"))):
    doc = await db.invoices.find_one(scope_filter(user, {"id": did}), {"_id": 0})
    if not doc:
        raise HTTPException(404, "Invoice not found or you do not have access to it.")
    if not body.to:
        raise HTTPException(400, "Please add at least one recipient.")
    res = await send_email(body.to, body.subject, body.body, body.cc,
                           kind="payment_reminder", meta={"doc_id": did, "number": doc.get("number")})
    await db.invoices.update_one({"id": did}, {"$set": {"last_reminder_at": now_iso()}})
    await log(user, "email", "invoices", f"Sent payment reminder for {doc.get('number')}", doc.get("number"))
    return res


@router.get("/charge-catalogue")
async def charge_catalogue(user: dict = Depends(get_current_user)):
    """Standard charge names, most used first, with the last settings you used."""
    used = {u["_id"]: u async for u in db.charge_usage.find({})}
    names = sorted(set(CHARGE_NAMES) | set(used),
                   key=lambda n: (-(used.get(n, {}).get("count", 0)), CHARGE_NAMES.index(n)
                                  if n in CHARGE_NAMES else 99, n))
    return [{"name": n, "count": used.get(n, {}).get("count", 0),
             "kind": used.get(n, {}).get("last_kind") or "fixed",
             "value": used.get(n, {}).get("last_value") or 0,
             "tax_rate": used.get(n, {}).get("last_tax_rate", 18),
             "taxable": used.get(n, {}).get("last_taxable", True),
             "standard": n in CHARGE_NAMES} for n in names]


class SuggestChargesIn(BaseModel):
    kind: str = "invoices"
    lead_id: Optional[str] = ""
    customer_name: Optional[str] = ""
    items: List[Item] = []
    subtotal: float = 0


@router.post("/charge-suggest")
async def suggest_charges(body: SuggestChargesIn, user: dict = Depends(get_current_user)):
    """AI suggestion only - nothing is added until the user accepts it."""
    if not body.items:
        raise HTTPException(400, "Add the products or services first.")
    hist = []
    for coll in ("invoices", "quotations", "proformas"):
        q = {"charges": {"$exists": True, "$ne": []}}
        if body.customer_name:
            q["customer_name"] = body.customer_name
        async for d in db[coll].find(q, {"_id": 0, "number": 1, "customer_name": 1,
                                          "charges": 1, "subtotal": 1}).sort("date", -1).limit(6):
            hist.append({"document": d.get("number"), "customer": d.get("customer_name"),
                         "subtotal": d.get("subtotal"),
                         "charges": [{"name": c.get("name"), "kind": c.get("kind"),
                                      "value": c.get("value")} for c in d.get("charges") or []]})
    used = [{"name": u["_id"], "times": u.get("count", 0)}
            async for u in db.charge_usage.find({}).sort("count", -1).limit(10)]
    out = await ask_json(
        "You are a billing assistant for an Indian company selling drones, hard cases and related "
        "equipment with installation, training and drone data services. Reply with ONLY a JSON object, "
        "no prose and no markdown fences. Amounts are INR.",
        f"""Suggest which additional charges belong on this {body.kind[:-1]}.

Customer: {body.customer_name or 'not stated'}
Item subtotal: {body.subtotal}
Line items: {[{'name': i.name, 'qty': i.qty, 'price': i.price} for i in body.items]}

Charges we have used before, most used first: {used or 'none yet'}
What this customer (or recent documents) were charged before: {hist or 'no history'}

Only choose from these names: {CHARGE_NAMES}

Reply exactly in this shape:
{{
  "suggestions": [
    {{"name": "Freight / Shipping Charges", "kind": "fixed", "value": 0, "taxable": true,
      "tax_rate": 18, "reason": "one short sentence", "confidence": "high"}}
  ],
  "note": "one short line for the user, or an empty string"
}}
Rules: at most 4 suggestions; use "percent" with a value like 2 only when a percentage of the
subtotal is the normal practice; base the amount on this customer's history when it exists,
otherwise give a sensible round figure; never suggest a charge that makes no sense for these
items (no installation or training for a plain accessory sale).""",
        session=f"charges-{user['id']}")
    if not out:
        raise HTTPException(503, "The AI assistant is not available right now. Add the charges manually.")
    out["history_used"] = len(hist)
    return out
