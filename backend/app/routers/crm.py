import datetime as dt
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ..db import db, next_number
from ..security import get_current_user, new_id, now_iso, require, scope_filter
from ..utils import admin_ids, clean, diff, log, notify

router = APIRouter(tags=["crm"])

LEAD_STATUSES = ["New Inquiry", "Contacted", "Follow-up Required", "Interested", "Quotation Created",
                 "Negotiation", "Proforma Invoice Created", "Invoice Created", "Converted", "Lost", "On Hold"]


def phone_regex(phone: str, tail: int = 8):
    """Match a phone number regardless of spaces, dashes or country code."""
    digits = "".join(c for c in (phone or "") if c.isdigit())[-tail:]
    if len(digits) < 6:
        return None
    return "[^0-9]*".join(digits)


async def close_on_convert(user: dict, lead_id: str):
    """A converted lead leaves the CRM: open follow-ups are closed and the record
    lives on in Customers only."""
    lead = await db.leads.find_one({"id": lead_id}, {"_id": 0})
    if not lead:
        return
    res = await db.followups.update_many(
        {"lead_id": lead_id, "status": {"$ne": "Completed"}},
        {"$set": {"status": "Completed", "closed_reason": "Closed automatically - lead converted",
                  "closed_at": now_iso()}})
    upd = {"converted_at": lead.get("converted_at") or now_iso(), "updated_at": now_iso()}
    if not lead.get("is_customer"):
        upd.update({"is_customer": True, "customer_no": await next_number("customer"),
                    "customer_since": now_iso()})
    await db.leads.update_one({"id": lead_id}, {"$set": upd})
    await log(user, "convert", "customers",
              f"{lead.get('customer_name')} converted - moved to Customers"
              + (f", {res.modified_count} open follow-up(s) closed" if res.modified_count else ""),
              lead.get("lead_no"))


def lead_scope(user: dict, extra=None) -> dict:
    f = dict(extra or {})
    if user.get("role") == "admin":
        return f
    if user.get("role") == "telecaller":
        own = {"created_by": user["id"],
               "$or": [{"assigned_to": {"$in": [None, ""]}}, {"assigned_to": user["id"]}]}
    else:
        own = {"$or": [{"assigned_to": user["id"]}, {"created_by": user["id"]}]}
    return {"$and": [f, own]} if f else own


class LeadIn(BaseModel):
    customer_name: str
    company: Optional[str] = ""
    phone: str
    alt_phone: Optional[str] = ""
    email: Optional[str] = ""
    city: Optional[str] = ""
    state: Optional[str] = ""
    address: Optional[str] = ""
    inquiry: Optional[str] = ""
    product: Optional[str] = ""
    source: Optional[str] = "Website"
    status: Optional[str] = "New Inquiry"
    assigned_to: Optional[str] = ""
    notes: Optional[str] = ""
    value: Optional[float] = 0
    attachments: Optional[List[dict]] = None


class LeadUpdate(LeadIn):
    customer_name: Optional[str] = None
    phone: Optional[str] = None


@router.get("/leads")
async def list_leads(
    user: dict = Depends(require("crm", "view")),
    q: Optional[str] = None, status: Optional[str] = None,
    assigned_to: Optional[str] = None, created_by: Optional[str] = None,
    source: Optional[str] = None, product: Optional[str] = None,
    date_from: Optional[str] = None, date_to: Optional[str] = None,
    is_customer: Optional[bool] = None,
    include_converted: bool = False,
    page: int = 1, limit: int = 50,
):
    f = {}
    if status and status != "all":
        f["status"] = status
    elif not include_converted:
        f["status"] = {"$ne": "Converted"}
    if assigned_to and assigned_to != "all":
        f["assigned_to"] = assigned_to
    if created_by and created_by != "all":
        f["created_by"] = created_by
    if source and source != "all":
        f["source"] = source
    if product and product != "all":
        f["product"] = product
    if is_customer is not None:
        f["is_customer"] = is_customer
    if date_from or date_to:
        rng = {}
        if date_from:
            rng["$gte"] = date_from
        if date_to:
            rng["$lte"] = date_to + "T23:59:59"
        f["created_at"] = rng
    if q:
        f["$or"] = [{k: {"$regex": q, "$options": "i"}} for k in
                    ("customer_name", "company", "phone", "email", "lead_no", "city", "product")]
    query = lead_scope(user, f)
    total = await db.leads.count_documents(query)
    items = await db.leads.find(query, {"_id": 0}).sort("created_at", -1) \
        .skip(max(0, (page - 1) * limit)).limit(limit).to_list(limit)
    return {"items": items, "total": total, "page": page, "limit": limit}


@router.get("/leads/statuses")
async def statuses(user: dict = Depends(get_current_user)):
    return LEAD_STATUSES


@router.get("/leads/stale")
async def stale_leads(days: int = 7, user: dict = Depends(require("crm", "view"))):
    """Leads with no follow-up and no update for N days - the ones that quietly die."""
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).isoformat()
    query = lead_scope(user, {
        "status": {"$nin": ["Converted", "Lost", "Invoice Created"]},
        "updated_at": {"$lt": cutoff},
    })
    leads = await db.leads.find(query, {"_id": 0}).sort("updated_at", 1).to_list(50)
    out = []
    for l in leads:
        pending = await db.followups.count_documents(
            {"lead_id": l["id"], "status": {"$ne": "Completed"}})
        if pending == 0:
            days_idle = (dt.datetime.now(dt.timezone.utc)
                         - dt.datetime.fromisoformat(l["updated_at"])).days
            l["days_idle"] = days_idle
            out.append(l)
    return out[:20]


@router.get("/leads/duplicates")
async def find_duplicates(phone: str = "", email: str = "", user: dict = Depends(require("crm", "view"))):
    """Warn before a second person enters the same enquiry."""
    ors = []
    rx = phone_regex(phone)
    if rx:
        ors.append({"phone": {"$regex": rx}})
        ors.append({"alt_phone": {"$regex": rx}})
    if email:
        ors.append({"email": {"$regex": f"^{email}$", "$options": "i"}})
    if not ors:
        return {"matches": []}
    # duplicate check ignores ownership on purpose, but only exposes minimal fields
    rows = await db.leads.find({"$or": ors}, {
        "_id": 0, "id": 1, "lead_no": 1, "customer_name": 1, "company": 1,
        "phone": 1, "status": 1, "assigned_to_name": 1, "created_at": 1,
    }).limit(5).to_list(5)
    return {"matches": rows}


class BulkIn(BaseModel):
    ids: List[str]
    status: Optional[str] = None
    assigned_to: Optional[str] = None


@router.post("/leads/bulk")
async def bulk_update(body: BulkIn, user: dict = Depends(require("crm", "edit"))):
    if not body.ids:
        raise HTTPException(400, "Select at least one lead.")
    allowed = await db.leads.find(lead_scope(user, {"id": {"$in": body.ids}}), {"_id": 0}).to_list(500)
    if not allowed:
        raise HTTPException(404, "None of the selected leads are available to you.")
    ids = [l["id"] for l in allowed]
    upd = {"updated_at": now_iso()}
    if body.status:
        upd["status"] = body.status
    assignee = None
    if body.assigned_to:
        if user.get("role") != "admin" and any(l.get("assigned_to") for l in allowed):
            raise HTTPException(403, "Only an administrator can reassign leads in bulk.")
        assignee = await db.users.find_one({"id": body.assigned_to}, {"_id": 0})
        if not assignee:
            raise HTTPException(404, "Selected salesperson not found.")
        upd["assigned_to"] = assignee["id"]
        upd["assigned_to_name"] = assignee["name"]
    await db.leads.update_many({"id": {"$in": ids}}, {"$set": upd})
    if assignee:
        for l in allowed:
            hist = (l.get("assignment_history") or []) + [{
                "at": now_iso(), "from": l.get("assigned_to_name", ""),
                "to": assignee["name"], "by": user["name"], "reason": "Bulk reassignment"}]
            await db.leads.update_one({"id": l["id"]}, {"$set": {"assignment_history": hist}})
        await notify(assignee["id"], f"{len(ids)} leads assigned to you",
                     f"{user['name']} assigned {len(ids)} leads to you in a bulk action.", "info", "/app/crm")
    await log(user, "update", "crm", f"Bulk updated {len(ids)} leads",
              ", ".join(l.get("lead_no", "") for l in allowed[:6]),
              [{"field": k, "from": "(multiple)", "to": v} for k, v in upd.items() if k != "updated_at"])
    if body.status == "Converted":
        for i in ids:
            await close_on_convert(user, i)
    return {"ok": True, "updated": len(ids)}


class ImportRow(BaseModel):
    customer_name: str
    company: Optional[str] = ""
    phone: Optional[str] = ""
    email: Optional[str] = ""
    city: Optional[str] = ""
    state: Optional[str] = ""
    product: Optional[str] = ""
    source: Optional[str] = "Import"
    inquiry: Optional[str] = ""
    notes: Optional[str] = ""


class ImportIn(BaseModel):
    rows: List[ImportRow]
    assigned_to: Optional[str] = ""
    skip_duplicates: bool = True


@router.post("/leads/import")
async def import_leads(body: ImportIn, user: dict = Depends(require("crm", "add"))):
    assignee = None
    if body.assigned_to:
        assignee = await db.users.find_one({"id": body.assigned_to}, {"_id": 0})
    created, skipped = 0, 0
    for row in body.rows:
        if not row.customer_name.strip():
            skipped += 1
            continue
        if body.skip_duplicates and row.phone:
            rx = phone_regex(row.phone)
            if rx and await db.leads.count_documents(
                    {"$or": [{"phone": {"$regex": rx}}, {"alt_phone": {"$regex": rx}}]}):
                skipped += 1
                continue
        lead_no = await next_number("lead")
        await db.leads.insert_one({
            **row.model_dump(),
            "id": new_id(), "lead_no": lead_no, "alt_phone": "", "address": "",
            "status": "New Inquiry", "value": 0, "attachments": [], "is_customer": False,
            "assigned_to": assignee["id"] if assignee else "",
            "assigned_to_name": assignee["name"] if assignee else "",
            "created_by": user["id"], "created_by_name": user["name"],
            "created_at": now_iso(), "updated_at": now_iso(),
            "assignment_history": ([{"at": now_iso(), "to": assignee["name"], "by": user["name"]}] if assignee else []),
        })
        created += 1
    await log(user, "create", "crm", f"Imported {created} leads from a file", "bulk import")
    if assignee and created:
        await notify(assignee["id"], f"{created} imported leads assigned to you",
                     f"{user['name']} imported {created} leads and assigned them to you.", "info", "/app/crm")
    return {"created": created, "skipped": skipped}


@router.get("/leads/{lid}")
async def get_lead(lid: str, user: dict = Depends(require("crm", "view"))):
    lead = await db.leads.find_one(lead_scope(user, {"id": lid}), {"_id": 0})
    if not lead:
        raise HTTPException(404, "Lead not found or you do not have access to it.")
    followups = await db.followups.find({"lead_id": lid}, {"_id": 0}).sort("date", -1).to_list(200)
    quotations = await db.quotations.find({"lead_id": lid}, {"_id": 0}).to_list(100)
    proformas = await db.proformas.find({"lead_id": lid}, {"_id": 0}).to_list(100)
    invoices = await db.invoices.find({"lead_id": lid}, {"_id": 0}).to_list(100)
    pos = await db.purchase_orders.find({"lead_id": lid}, {"_id": 0}).to_list(100)
    logs = await db.activity_logs.find({"ref": lead.get("lead_no")}, {"_id": 0}).sort("created_at", -1).to_list(100)
    return {"lead": lead, "followups": followups, "quotations": quotations,
            "proformas": proformas, "invoices": invoices, "purchase_orders": pos, "logs": logs}


@router.post("/leads")
async def create_lead(body: LeadIn, user: dict = Depends(require("crm", "add"))):
    assignee = None
    if body.assigned_to:
        assignee = await db.users.find_one({"id": body.assigned_to}, {"_id": 0})
    lead_no = await next_number("lead")
    doc = body.model_dump()
    doc.update({
        "id": new_id(), "lead_no": lead_no,
        "assigned_to": assignee["id"] if assignee else "",
        "assigned_to_name": assignee["name"] if assignee else "",
        "created_by": user["id"], "created_by_name": user["name"],
        "created_at": now_iso(), "updated_at": now_iso(),
        "attachments": body.attachments or [], "is_customer": False,
        "assignment_history": ([{"at": now_iso(), "to": assignee["name"], "by": user["name"]}] if assignee else []),
    })
    await db.leads.insert_one(dict(doc))
    await log(user, "create", "crm", f"Created lead for {body.customer_name}", lead_no)
    if assignee:
        await notify(assignee["id"], "New lead assigned",
                     f"{lead_no} - {body.customer_name} ({body.company}) was assigned to you by {user['name']}.",
                     "info", f"/app/crm/{doc['id']}")
    return clean(doc)


@router.patch("/leads/{lid}")
async def update_lead(lid: str, body: LeadUpdate, user: dict = Depends(require("crm", "edit"))):
    old = await db.leads.find_one(lead_scope(user, {"id": lid}), {"_id": 0})
    if not old:
        raise HTTPException(404, "Lead not found or you do not have access to it.")
    upd = {k: v for k, v in body.model_dump().items() if v is not None}
    upd.pop("assigned_to", None)
    upd["updated_at"] = now_iso()
    await db.leads.update_one({"id": lid}, {"$set": upd})
    await log(user, "update", "crm", f"Updated lead {old.get('customer_name')}",
              old.get("lead_no"), diff(old, upd))
    if upd.get("status") == "Converted":
        await close_on_convert(user, lid)
    return await db.leads.find_one({"id": lid}, {"_id": 0})


class AssignIn(BaseModel):
    assigned_to: str
    reason: Optional[str] = ""


@router.post("/leads/{lid}/assign")
async def assign_lead(lid: str, body: AssignIn, user: dict = Depends(get_current_user)):
    lead = await db.leads.find_one(lead_scope(user, {"id": lid}), {"_id": 0})
    if not lead:
        raise HTTPException(404, "Lead not found or you do not have access to it.")
    is_reassign = bool(lead.get("assigned_to"))
    if is_reassign and user.get("role") != "admin":
        raise HTTPException(403, "Only an administrator can reassign a lead.")
    assignee = await db.users.find_one({"id": body.assigned_to}, {"_id": 0})
    if not assignee:
        raise HTTPException(404, "Selected salesperson not found.")
    hist = lead.get("assignment_history") or []
    hist.append({"at": now_iso(), "from": lead.get("assigned_to_name", ""),
                 "to": assignee["name"], "by": user["name"], "reason": body.reason})
    await db.leads.update_one({"id": lid}, {"$set": {
        "assigned_to": assignee["id"], "assigned_to_name": assignee["name"],
        "assignment_history": hist, "updated_at": now_iso()}})
    await log(user, "reassign" if is_reassign else "assign", "crm",
              f"{'Reassigned' if is_reassign else 'Assigned'} lead to {assignee['name']}",
              lead.get("lead_no"),
              [{"field": "assigned_to", "from": lead.get("assigned_to_name", "Unassigned"), "to": assignee["name"]}])
    await notify(assignee["id"], "Lead assigned to you",
                 f"{lead.get('lead_no')} - {lead.get('customer_name')} was assigned to you by {user['name']}.",
                 "info", f"/app/crm/{lid}")
    return await db.leads.find_one({"id": lid}, {"_id": 0})


@router.delete("/leads/{lid}")
async def delete_lead(lid: str, user: dict = Depends(require("crm", "delete"))):
    lead = await db.leads.find_one(lead_scope(user, {"id": lid}), {"_id": 0})
    if not lead:
        raise HTTPException(404, "Lead not found or you do not have access to it.")
    await db.leads.delete_one({"id": lid})
    await db.followups.delete_many({"lead_id": lid})
    await log(user, "delete", "crm", f"Deleted lead {lead.get('customer_name')}", lead.get("lead_no"))
    return {"ok": True}


# ---------------- Follow-ups ----------------
class FollowupIn(BaseModel):
    lead_id: str
    date: str
    time: Optional[str] = "10:00"
    remarks: str
    next_date: Optional[str] = ""
    next_action: Optional[str] = ""
    status: Optional[str] = "Scheduled"
    lead_status: Optional[str] = None


@router.get("/followups")
async def list_followups(user: dict = Depends(require("crm", "view")),
                         bucket: Optional[str] = None, q: Optional[str] = None,
                         status: Optional[str] = None, assigned_to: Optional[str] = None):
    today = dt.date.today().isoformat()
    f = {}
    if user.get("role") != "admin":
        f["$or"] = [{"assigned_to": user["id"]}, {"created_by": user["id"]}]
    if assigned_to and assigned_to != "all":
        f["assigned_to"] = assigned_to
    if status and status != "all":
        f["status"] = status
    if bucket == "today":
        f.update({"date": today, "status": {"$ne": "Completed"}})
    elif bucket == "overdue":
        f.update({"date": {"$lt": today}, "status": {"$ne": "Completed"}})
    elif bucket == "upcoming":
        f.update({"date": {"$gt": today}, "status": {"$ne": "Completed"}})
    elif bucket == "completed":
        f["status"] = "Completed"
    if q:
        f["$and"] = [{"$or": [{k: {"$regex": q, "$options": "i"}} for k in
                              ("customer_name", "company", "lead_no", "remarks")]}]
    items = await db.followups.find(f, {"_id": 0}).sort("date", 1).to_list(500)
    return items


@router.get("/followups/summary")
async def followup_summary(user: dict = Depends(require("crm", "view"))):
    today = dt.date.today().isoformat()
    base = {} if user.get("role") == "admin" else {"assigned_to": user["id"]}
    return {
        "today": await db.followups.count_documents({**base, "date": today, "status": {"$ne": "Completed"}}),
        "overdue": await db.followups.count_documents({**base, "date": {"$lt": today}, "status": {"$ne": "Completed"}}),
        "upcoming": await db.followups.count_documents({**base, "date": {"$gt": today}, "status": {"$ne": "Completed"}}),
        "completed": await db.followups.count_documents({**base, "status": "Completed"}),
    }


@router.post("/followups")
async def create_followup(body: FollowupIn, user: dict = Depends(require("crm", "edit"))):
    lead = await db.leads.find_one(lead_scope(user, {"id": body.lead_id}), {"_id": 0})
    if not lead:
        raise HTTPException(404, "Lead not found or you do not have access to it.")
    doc = body.model_dump()
    doc.pop("lead_status", None)
    doc.update({
        "id": new_id(), "lead_no": lead.get("lead_no"), "customer_name": lead.get("customer_name"),
        "company": lead.get("company"),
        "assigned_to": lead.get("assigned_to") or user["id"],
        "assigned_to_name": lead.get("assigned_to_name") or user["name"],
        "created_by": user["id"], "created_by_name": user["name"], "created_at": now_iso(),
    })
    await db.followups.insert_one(dict(doc))
    upd = {"updated_at": now_iso()}
    if body.lead_status and body.lead_status != lead.get("status"):
        upd["status"] = body.lead_status
    await db.leads.update_one({"id": body.lead_id}, {"$set": upd})
    await log(user, "create", "crm", f"Logged follow-up for {lead.get('customer_name')}", lead.get("lead_no"))
    if upd.get("status") == "Converted":
        await close_on_convert(user, body.lead_id)
        return clean(doc)
    # the next activity is booked straight away so nothing is forgotten
    if body.next_date and body.status != "Scheduled":
        nxt = {
            **doc, "id": new_id(), "date": body.next_date, "time": body.time or "10:00",
            "remarks": f"Planned: {body.next_action or 'Follow-up'}", "next_date": "",
            "next_action": "", "status": "Scheduled", "created_at": now_iso(),
        }
        await db.followups.insert_one(dict(nxt))
        doc["next_followup_id"] = nxt["id"]
    return clean(doc)


@router.patch("/followups/{fid}")
async def update_followup(fid: str, body: dict, user: dict = Depends(require("crm", "edit"))):
    old = await db.followups.find_one({"id": fid}, {"_id": 0})
    if not old:
        raise HTTPException(404, "Follow-up not found.")
    if user.get("role") != "admin" and user["id"] not in (old.get("assigned_to"), old.get("created_by")):
        raise HTTPException(403, "You do not have access to this follow-up.")
    allowed = {k: v for k, v in body.items() if k in
               ("date", "time", "remarks", "next_date", "next_action", "status")}
    await db.followups.update_one({"id": fid}, {"$set": allowed})
    await log(user, "update", "crm", "Updated follow-up", old.get("lead_no"), diff(old, allowed))
    return await db.followups.find_one({"id": fid}, {"_id": 0})


@router.delete("/followups/{fid}")
async def delete_followup(fid: str, user: dict = Depends(require("crm", "edit"))):
    old = await db.followups.find_one({"id": fid}, {"_id": 0})
    if not old:
        raise HTTPException(404, "Follow-up not found.")
    if user.get("role") != "admin" and user["id"] not in (old.get("assigned_to"), old.get("created_by")):
        raise HTTPException(403, "You do not have access to this follow-up.")
    await db.followups.delete_one({"id": fid})
    return {"ok": True}


# ---------------- Customers ----------------
class CustomerIn(BaseModel):
    customer_name: str
    company: Optional[str] = ""
    phone: str
    alt_phone: Optional[str] = ""
    email: Optional[str] = ""
    gstin: Optional[str] = ""
    city: Optional[str] = ""
    state: Optional[str] = ""
    address: Optional[str] = ""
    product: Optional[str] = ""
    notes: Optional[str] = ""
    assigned_to: Optional[str] = ""


@router.post("/customers")
async def create_customer(body: CustomerIn, user: dict = Depends(require("customers", "add"))):
    """Adds a customer straight into the customer list, without a lead first."""
    assignee = None
    if body.assigned_to:
        assignee = await db.users.find_one({"id": body.assigned_to}, {"_id": 0})
    doc = body.model_dump()
    doc.update({
        "id": new_id(), "lead_no": await next_number("lead"),
        "customer_no": await next_number("customer"),
        "is_customer": True, "status": "Converted", "source": "Direct",
        "inquiry": body.notes or "", "value": 0,
        "assigned_to": assignee["id"] if assignee else user["id"],
        "assigned_to_name": assignee["name"] if assignee else user["name"],
        "created_by": user["id"], "created_by_name": user["name"],
        "created_at": now_iso(), "updated_at": now_iso(),
        "customer_since": now_iso(), "converted_at": now_iso(),
        "attachments": [], "assignment_history": [],
    })
    await db.leads.insert_one(dict(doc))
    await log(user, "create", "customers",
              f"Added customer {body.customer_name}"
              + (f" ({body.company})" if body.company else ""), doc["customer_no"])
    return clean(doc)


@router.get("/customers")
async def list_customers(user: dict = Depends(require("customers", "view")),
                         q: Optional[str] = None, page: int = 1, limit: int = 50):
    f = {"is_customer": True}
    if q:
        f["$or"] = [{k: {"$regex": q, "$options": "i"}} for k in
                    ("customer_name", "company", "phone", "email", "lead_no", "customer_no")]
    query = lead_scope(user, f)
    total = await db.leads.count_documents(query)
    items = await db.leads.find(query, {"_id": 0}).sort("updated_at", -1) \
        .skip((page - 1) * limit).limit(limit).to_list(limit)
    for it in items:
        it["invoice_total"] = sum(
            [i.get("total", 0) async for i in db.invoices.find({"lead_id": it["id"]}, {"total": 1})])
    return {"items": items, "total": total}
