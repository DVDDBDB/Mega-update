"""Demos and trainings: schedule, confirm, reschedule, complete, collect the
customer's rating and track what the trip actually cost."""
import datetime as dt
import secrets
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel

from ..db import db, next_number
from ..emailer import send_email
from ..ocr import read_expense_bill
from ..security import admin_only, new_id, now_iso, require
from ..utils import admin_ids, clean, diff, log, notify

router = APIRouter(tags=["demos"])

STATUSES = ["Proposed", "Confirmed", "Rescheduled", "Completed", "Feedback Received", "Cancelled"]
OPEN = ("Proposed", "Confirmed", "Rescheduled")
CATEGORIES = ["Train tickets", "Flight tickets", "Bus / taxi", "Accommodation",
              "Food", "Local travel", "Material", "Other"]
BILL_DAYS = 60


# ---------------------------------------------------------------- helpers
def scope(user: dict, extra=None) -> dict:
    f = dict(extra or {})
    if user.get("role") in ("admin", "accountant", "telecaller"):
        return f
    own = {"$or": [{"assigned_to_ids": user["id"]}, {"created_by": user["id"]}]}
    return {"$and": [f, own]} if f else own


async def company() -> dict:
    s = await db.settings.find_one({"_id": "app"}) or {}
    return s.get("company") or {}


async def director_emails() -> List[str]:
    s = await db.settings.find_one({"_id": "app"}) or {}
    return [e for e in ((s.get("notifications") or {}).get("director_emails") or []) if e]


def mail_html(heading: str, intro: str, rows: List[tuple], footer: str = "",
              cta: tuple = None, brand: str = "Megatronix Vision") -> str:
    cells = "".join(
        f'<tr><td style="padding:6px 14px 6px 0;color:#8a7f74;font-size:13px;white-space:nowrap">{k}</td>'
        f'<td style="padding:6px 0;font-size:13px;color:#241f1c;font-weight:600">{v}</td></tr>'
        for k, v in rows if v)
    button = ""
    if cta:
        button = (f'<a href="{cta[1]}" style="display:inline-block;margin-top:18px;background:#c2500d;'
                  f'color:#ffffff;text-decoration:none;padding:12px 22px;border-radius:999px;'
                  f'font-size:14px;font-weight:700">{cta[0]}</a>')
    return f"""<div style="font-family:Segoe UI,Helvetica,Arial,sans-serif;background:#f9f6f1;padding:24px">
  <div style="max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #e7ded3;border-radius:14px;padding:26px">
    <p style="margin:0 0 4px;font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:#a4520d;font-weight:700">{brand}</p>
    <h2 style="margin:0 0 12px;font-size:19px;color:#241f1c">{heading}</h2>
    <p style="margin:0 0 16px;font-size:14px;line-height:1.6;color:#4b4139">{intro}</p>
    <table style="border-collapse:collapse">{cells}</table>
    {button}
    <p style="margin:20px 0 0;font-size:12px;line-height:1.6;color:#8a7f74">{footer}</p>
  </div>
</div>"""


def date_range(start: str, end: str) -> str:
    if start and end and end != start:
        return f"{start} to {end}"
    return start or end or "to be confirmed"


async def touch(demo_id: str, user: dict, action: str, note: str = "", extra: dict = None):
    entry = {"at": now_iso(), "by": user.get("name", "System"), "action": action, "note": note}
    upd = {"updated_at": now_iso(), **(extra or {})}
    await db.demos.update_one({"id": demo_id}, {"$set": upd, "$push": {"history": entry}})


async def expense_totals(demo_id: str) -> dict:
    rows = await db.demo_expenses.find({"demo_id": demo_id}, {"_id": 0, "amount": 1, "status": 1}).to_list(500)
    return {
        "expense_total": round(sum(float(r.get("amount") or 0) for r in rows), 2),
        "expense_approved": round(sum(float(r.get("amount") or 0) for r in rows
                                      if r.get("status") == "Approved"), 2),
        "expense_count": len(rows),
    }


# ---------------------------------------------------------------- models
class Attendee(BaseModel):
    name: str
    designation: Optional[str] = ""
    email: Optional[str] = ""


class DemoIn(BaseModel):
    kind: str = "Demo"
    customer_id: str = ""
    lead_id: Optional[str] = ""
    contact_source: Optional[str] = "customer"   # customer | lead
    contact_ref: Optional[str] = ""
    customer_name: str
    company_name: Optional[str] = ""
    contact_person: Optional[str] = ""
    contact_email: Optional[str] = ""
    contact_phone: Optional[str] = ""
    mode: Optional[str] = "On-site"
    location: Optional[str] = ""
    products: Optional[List[dict]] = None
    proposed_start: str = ""
    proposed_end: Optional[str] = ""
    days: Optional[float] = 1
    travel_start: Optional[str] = ""
    travel_end: Optional[str] = ""
    assigned_to_ids: Optional[List[str]] = None
    agenda: Optional[str] = ""
    notify_customer: bool = True


class ConfirmIn(BaseModel):
    start_date: str
    end_date: Optional[str] = ""
    days: Optional[float] = 1
    travel_start: Optional[str] = ""
    travel_end: Optional[str] = ""
    note: Optional[str] = ""
    notify_customer: bool = True


class RescheduleIn(ConfirmIn):
    reason: str = ""


class CompleteIn(BaseModel):
    attendees: List[Attendee] = []
    actual_days: float = 1
    travel_start: Optional[str] = ""
    travel_end: Optional[str] = ""
    summary: str = ""
    performance: str = "Good"
    outcome: str = "Follow-up required"
    products_demonstrated: Optional[List[dict]] = None
    request_feedback: bool = True


class AdminEditIn(BaseModel):
    kind: Optional[str] = None
    status: Optional[str] = None
    customer_name: Optional[str] = None
    company_name: Optional[str] = None
    contact_person: Optional[str] = None
    contact_email: Optional[str] = None
    contact_phone: Optional[str] = None
    mode: Optional[str] = None
    location: Optional[str] = None
    agenda: Optional[str] = None
    proposed_start: Optional[str] = None
    proposed_end: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    days: Optional[float] = None
    travel_start: Optional[str] = None
    travel_end: Optional[str] = None
    actual_days: Optional[float] = None
    summary: Optional[str] = None
    performance: Optional[str] = None
    outcome: Optional[str] = None
    attendees: Optional[List[Attendee]] = None
    products: Optional[List[dict]] = None
    products_demonstrated: Optional[List[dict]] = None
    assigned_to_ids: Optional[List[str]] = None
    reason: Optional[str] = ""


class ExpenseIn(BaseModel):
    category: str = "Other"
    description: Optional[str] = ""
    vendor: Optional[str] = ""
    date: str = ""
    amount: float = 0
    tax: float = 0
    reference: Optional[str] = ""
    bill_data: Optional[str] = ""   # data URL of the bill photo / PDF
    bill_name: Optional[str] = ""


class DecisionIn(BaseModel):
    remarks: Optional[str] = ""


class FeedbackIn(BaseModel):
    rating: int = 5
    trainer_rating: Optional[int] = 0
    content_rating: Optional[int] = 0
    would_recommend: Optional[bool] = True
    comments: Optional[str] = ""


# ---------------------------------------------------------------- list / create
@router.get("/demos")
async def list_demos(user: dict = Depends(require("demos", "view")),
                     q: Optional[str] = None, status: Optional[str] = None,
                     kind: Optional[str] = None, assigned_to: Optional[str] = None,
                     customer_id: Optional[str] = None):
    f = {}
    if status and status == "open":
        f["status"] = {"$in": list(OPEN)}
    elif status and status != "all":
        f["status"] = status
    if kind and kind != "all":
        f["kind"] = kind
    if assigned_to and assigned_to != "all":
        f["assigned_to_ids"] = assigned_to
    if customer_id:
        f["customer_id"] = customer_id
    if q:
        f["$or"] = [{k: {"$regex": q, "$options": "i"}} for k in
                    ("number", "customer_name", "company_name", "location", "contact_person")]
    rows = await db.demos.find(scope(user, f), {"_id": 0}).sort("created_at", -1).to_list(300)
    for r in rows:
        r.update(await expense_totals(r["id"]))
    return rows


@router.get("/demos/meta")
async def demo_meta(user: dict = Depends(require("demos", "view"))):
    return {"statuses": STATUSES, "categories": CATEGORIES, "modes": ["On-site", "Online", "At our office"],
            "kinds": ["Demo", "Training"], "performance": ["Excellent", "Good", "Average", "Poor"],
            "outcomes": ["Converted", "Needs another demo", "Follow-up required", "Not interested"]}


@router.get("/demos/contacts")
async def demo_contacts(user: dict = Depends(require("demos", "view")), q: Optional[str] = None):
    """Customers and CRM leads together, so a demo can be booked for either."""
    f = {}
    if q:
        f["$or"] = [{k: {"$regex": q, "$options": "i"}} for k in
                    ("customer_name", "company", "phone", "email", "lead_no", "customer_no")]
    rows = await db.leads.find(f, {
        "_id": 0, "id": 1, "customer_name": 1, "company": 1, "phone": 1, "email": 1, "city": 1,
        "state": 1, "is_customer": 1, "customer_no": 1, "lead_no": 1, "status": 1, "product": 1,
    }).sort("customer_name", 1).to_list(1000)
    return [{**r, "kind": "customer" if r.get("is_customer") else "lead",
             "ref": r.get("customer_no") if r.get("is_customer") else r.get("lead_no")}
            for r in rows if r.get("status") != "Lost" or r.get("is_customer")]


@router.get("/demos/calendar")
async def demo_calendar(user: dict = Depends(require("demos", "view")),
                        date_from: str = "", date_to: str = ""):
    """Every session that touches the window, with its travel days and booking clashes."""
    if not date_from or not date_to:
        today = dt.date.today()
        date_from = today.replace(day=1).isoformat()
        date_to = (today.replace(day=28) + dt.timedelta(days=10)).replace(day=1).isoformat()
    win = {"$gte": date_from, "$lte": date_to}
    f = {"status": {"$ne": "Cancelled"},
         "$or": [{k: win} for k in ("start_date", "end_date", "proposed_start",
                                    "proposed_end", "travel_start", "travel_end")]
         + [{"start_date": {"$lte": date_from}}, {"proposed_start": {"$lte": date_from}}]}
    rows = await db.demos.find(scope(user, f), {"_id": 0}).to_list(500)
    out = []
    for r in rows:
        start = r.get("start_date") or r.get("proposed_start") or ""
        end = r.get("end_date") or r.get("proposed_end") or start
        t_start = r.get("travel_start") or start
        t_end = r.get("travel_end") or end
        span_from = min(x for x in (start, t_start) if x) if (start or t_start) else ""
        span_to = max(end or start, t_end or "")
        if not span_from or span_from > date_to or (span_to or span_from) < date_from:
            continue
        out.append({
            "id": r["id"], "number": r["number"], "kind": r.get("kind", "Demo"),
            "status": r.get("status"), "customer_name": r.get("customer_name"),
            "company_name": r.get("company_name"), "location": r.get("location"),
            "mode": r.get("mode"), "start": start, "end": end or start,
            "travel_start": min(t_start, start) if t_start and start else t_start,
            "travel_end": max(t_end, end) if t_end and end else t_end,
            "assigned_to_ids": r.get("assigned_to_ids") or [],
            "assigned_to_names": r.get("assigned_to_names") or [],
            "clash_with": [], "clash_people": [],
        })
    for i, a in enumerate(out):
        for b in out[i + 1:]:
            shared = [n for sid, n in zip(a["assigned_to_ids"], a["assigned_to_names"])
                      if sid in b["assigned_to_ids"]]
            if not shared or not a["start"] or not b["start"]:
                continue
            if a["travel_start"] <= b["travel_end"] and b["travel_start"] <= a["travel_end"]:
                a["clash_with"].append(b["number"]); b["clash_with"].append(a["number"])
                a["clash_people"] = sorted(set(a["clash_people"]) | set(shared))
                b["clash_people"] = sorted(set(b["clash_people"]) | set(shared))
    return sorted(out, key=lambda x: (x["start"] or "", x["number"]))


@router.get("/demos/clashes")
async def demo_clashes(user: dict = Depends(require("demos", "view")),
                       start: str = "", end: str = "", staff: str = "", exclude: str = ""):
    """Is any of these team members already booked between these dates?"""
    ids = [s for s in (staff or "").split(",") if s]
    if not start or not ids:
        return []
    end = end or start
    rows = await db.demos.find(scope(user, {"status": {"$ne": "Cancelled"},
                                            "assigned_to_ids": {"$in": ids}}),
                               {"_id": 0}).to_list(500)
    hits = []
    for r in rows:
        if r["id"] == exclude:
            continue
        s = r.get("travel_start") or r.get("start_date") or r.get("proposed_start") or ""
        e = r.get("travel_end") or r.get("end_date") or r.get("proposed_end") or s
        if not s or s > end or e < start:
            continue
        people = [n for sid, n in zip(r.get("assigned_to_ids") or [], r.get("assigned_to_names") or [])
                  if sid in ids]
        hits.append({"id": r["id"], "number": r["number"], "customer_name": r.get("customer_name"),
                     "status": r.get("status"), "start": s, "end": e, "people": people})
    return sorted(hits, key=lambda x: x["start"])


@router.get("/demos/expenses/summary")
async def expense_summary(user: dict = Depends(require("demos", "view")),
                          period: str = "month", date_from: Optional[str] = None,
                          date_to: Optional[str] = None):
    """Visit spend for a month, a year or any custom window, with demos and
    trainings kept as separate entities."""
    today = dt.date.today()
    if period == "month":
        start, end = today.replace(day=1).isoformat(), today.isoformat()
    elif period == "year":
        start, end = today.replace(month=1, day=1).isoformat(), today.isoformat()
    elif period == "all":
        start, end = "1900-01-01", "2999-12-31"
    else:
        start, end = date_from or "1900-01-01", date_to or "2999-12-31"

    f = {"date": {"$gte": start, "$lte": end}}
    if user.get("role") not in ("admin", "accountant"):
        f["created_by"] = user["id"]
    rows = await db.demo_expenses.find(f, {"_id": 0}).to_list(3000)
    demo_kind = {d["id"]: d.get("kind", "Demo") for d in
                 await db.demos.find({}, {"_id": 0, "id": 1, "kind": 1}).to_list(3000)}

    def bucket():
        return {"Demo": 0.0, "Training": 0.0, "total": 0.0, "approved": 0.0,
                "pending": 0.0, "rejected": 0.0, "count": 0}

    totals, by_cat, by_person, by_customer, by_demo = bucket(), {}, {}, {}, {}
    for r in rows:
        kind = demo_kind.get(r["demo_id"], "Demo")
        amt = float(r.get("amount") or 0)
        for tgt in (totals, by_cat.setdefault(r.get("category") or "Other", bucket()),
                    by_person.setdefault(r.get("created_by_name") or "Unknown", bucket()),
                    by_customer.setdefault(r.get("customer_name") or "Unknown", bucket()),
                    by_demo.setdefault(r.get("demo_number") or "-", bucket())):
            tgt[kind] = tgt.get(kind, 0) + amt
            tgt["total"] += amt
            tgt["count"] += 1
            tgt[{"Approved": "approved", "Rejected": "rejected"}.get(r.get("status"), "pending")] += amt

    named = lambda d: sorted([{"name": k, **v} for k, v in d.items()], key=lambda x: -x["total"])
    return {
        "period": period, "date_from": start, "date_to": end,
        "totals": {k: round(v, 2) if isinstance(v, float) else v for k, v in totals.items()},
        "by_category": named(by_cat), "by_person": named(by_person),
        "by_customer": named(by_customer), "by_demo": named(by_demo),
        "rows": sorted(rows, key=lambda r: r.get("date", ""), reverse=True),
    }


@router.post("/demos")
async def create_demo(body: DemoIn, request: Request, user: dict = Depends(require("demos", "add"))):
    if not body.proposed_start:
        raise HTTPException(400, "Please pick the date you are proposing to the customer.")
    team = []
    for uid in (body.assigned_to_ids or []):
        u = await db.users.find_one({"id": uid}, {"_id": 0, "id": 1, "name": 1, "email": 1})
        if u:
            team.append(u)
    if not team:
        team = [{"id": user["id"], "name": user["name"], "email": user.get("email")}]

    doc = body.model_dump()
    doc.pop("notify_customer", None)
    doc.update({
        "id": new_id(), "number": await next_number("demo"), "status": "Proposed",
        "proposed_end": body.proposed_end or body.proposed_start,
        "start_date": "", "end_date": "",
        "products": body.products or [],
        "assigned_to_ids": [t["id"] for t in team],
        "assigned_to_names": [t["name"] for t in team],
        "attendees": [], "actual_days": 0, "summary": "", "performance": "", "outcome": "",
        "products_demonstrated": [],
        "confirmed_at": "", "completed_at": "", "cancelled_reason": "",
        "reschedule_count": 0, "feedback": None,
        "feedback_token": secrets.token_urlsafe(16),
        "created_by": user["id"], "created_by_name": user["name"],
        "created_at": now_iso(), "updated_at": now_iso(),
        "history": [{"at": now_iso(), "by": user["name"], "action": "Proposed",
                     "note": f"Dates proposed: {date_range(body.proposed_start, body.proposed_end)}"}],
    })
    await db.demos.insert_one(dict(doc))
    await log(user, "create", "demos",
              f"{body.kind} scheduled for {body.customer_name} on "
              f"{date_range(body.proposed_start, body.proposed_end)}", doc["number"])

    for t in team:
        if t["id"] != user["id"]:
            await notify(t["id"], f"{body.kind} assigned to you",
                         f"{doc['number']} for {body.customer_name} on "
                         f"{date_range(body.proposed_start, doc['proposed_end'])}.", "info", "/app/demos")

    mail = None
    if body.notify_customer and body.contact_email:
        co = await company()
        mail = await send_email(
            [body.contact_email],
            f"{body.kind} scheduled - {date_range(body.proposed_start, doc['proposed_end'])}",
            mail_html(
                f"Your {body.kind.lower()} is being scheduled",
                f"Dear {body.contact_person or body.customer_name}, thank you for your interest. "
                f"We would like to schedule the {body.kind.lower()} on the dates below and would be "
                f"grateful if you could confirm they suit your team.",
                [("Reference", doc["number"]), ("Proposed dates", date_range(body.proposed_start, doc["proposed_end"])),
                 ("Duration", f"{body.days or 1} day(s)"), ("Mode", body.mode),
                 ("Venue", body.location), ("Our team", ", ".join(t["name"] for t in team)),
                 ("Agenda", body.agenda)],
                footer=f"Reply to this email if you would prefer different dates.<br/>"
                       f"{co.get('name', 'Megatronix Vision')} &middot; {co.get('phone', '')}",
                brand=co.get("name", "Megatronix Vision")),
            kind="demo_scheduled", meta={"demo_id": doc["id"], "number": doc["number"]})
    return {**clean(doc), "email": mail}


@router.get("/demos/{did}")
async def get_demo(did: str, user: dict = Depends(require("demos", "view"))):
    doc = await db.demos.find_one(scope(user, {"id": did}), {"_id": 0})
    if not doc:
        raise HTTPException(404, "This demo was not found or you do not have access to it.")
    doc["expenses"] = await db.demo_expenses.find({"demo_id": did}, {"_id": 0}) \
        .sort("created_at", -1).to_list(300)
    doc.update(await expense_totals(did))
    return doc


@router.patch("/demos/{did}")
async def update_demo(did: str, body: DemoIn, user: dict = Depends(require("demos", "edit"))):
    old = await db.demos.find_one(scope(user, {"id": did}), {"_id": 0})
    if not old:
        raise HTTPException(404, "This demo was not found or you do not have access to it.")
    upd = body.model_dump(exclude_none=True)
    upd.pop("notify_customer", None)
    if upd.get("assigned_to_ids"):
        names = []
        for uid in upd["assigned_to_ids"]:
            u = await db.users.find_one({"id": uid}, {"_id": 0, "name": 1})
            if u:
                names.append(u["name"])
        upd["assigned_to_names"] = names
    upd["updated_at"] = now_iso()
    await db.demos.update_one({"id": did}, {"$set": upd})
    await log(user, "update", "demos", f"Updated {old.get('kind')} {old.get('number')}",
              old.get("number"), diff(old, upd))
    return await db.demos.find_one({"id": did}, {"_id": 0})


# ---------------------------------------------------------------- confirm / reschedule
async def _load_open(did: str, user: dict) -> dict:
    doc = await db.demos.find_one(scope(user, {"id": did}), {"_id": 0})
    if not doc:
        raise HTTPException(404, "This demo was not found or you do not have access to it.")
    if doc["status"] not in OPEN:
        raise HTTPException(400, f"This {doc['kind'].lower()} is already {doc['status'].lower()}.")
    return doc


@router.post("/demos/{did}/confirm")
async def confirm_demo(did: str, body: ConfirmIn, user: dict = Depends(require("demos", "edit"))):
    doc = await _load_open(did, user)
    end = body.end_date or body.start_date
    await touch(did, user, "Confirmed", body.note or "", {
        "status": "Confirmed", "start_date": body.start_date, "end_date": end,
        "days": body.days or 1, "travel_start": body.travel_start or doc.get("travel_start", ""),
        "travel_end": body.travel_end or doc.get("travel_end", ""),
        "confirmed_at": now_iso(), "confirmed_by_name": user["name"]})
    await log(user, "approve", "demos",
              f"{doc['kind']} {doc['number']} confirmed for {date_range(body.start_date, end)}",
              doc["number"], [{"field": "status", "from": doc["status"], "to": "Confirmed"}])
    await notify(list({*doc.get("assigned_to_ids", []), doc.get("created_by"), *(await admin_ids())}),
                 f"{doc['kind']} confirmed",
                 f"{doc['number']} for {doc['customer_name']} is confirmed for "
                 f"{date_range(body.start_date, end)}.", "success", "/app/demos")
    mail = None
    if body.notify_customer and doc.get("contact_email"):
        co = await company()
        mail = await send_email(
            [doc["contact_email"]],
            f"Confirmed: your {doc['kind'].lower()} on {date_range(body.start_date, end)}",
            mail_html(
                f"Your {doc['kind'].lower()} is confirmed",
                f"Dear {doc.get('contact_person') or doc['customer_name']}, we are happy to confirm "
                f"the {doc['kind'].lower()} as below. Our team is looking forward to meeting you.",
                [("Reference", doc["number"]), ("Confirmed dates", date_range(body.start_date, end)),
                 ("Duration", f"{body.days or 1} day(s)"), ("Mode", doc.get("mode")),
                 ("Venue", doc.get("location")),
                 ("Our team", ", ".join(doc.get("assigned_to_names", []))),
                 ("Agenda", doc.get("agenda")), ("Note", body.note)],
                footer=f"Please let us know if anything changes at your end.<br/>"
                       f"{co.get('name', 'Megatronix Vision')} &middot; {co.get('phone', '')}",
                brand=co.get("name", "Megatronix Vision")),
            kind="demo_confirmed", meta={"demo_id": did, "number": doc["number"]})
    return {**(await db.demos.find_one({"id": did}, {"_id": 0})), "email": mail}


@router.post("/demos/{did}/reschedule")
async def reschedule_demo(did: str, body: RescheduleIn, user: dict = Depends(require("demos", "edit"))):
    doc = await _load_open(did, user)
    if not (body.reason or "").strip():
        raise HTTPException(400, "Please say why the dates are changing - the customer is told the reason.")
    old_range = date_range(doc.get("start_date") or doc.get("proposed_start"),
                           doc.get("end_date") or doc.get("proposed_end"))
    end = body.end_date or body.start_date
    await touch(did, user, "Rescheduled", f"{old_range} \u2192 {date_range(body.start_date, end)}. {body.reason}", {
        "status": "Rescheduled", "start_date": body.start_date, "end_date": end,
        "days": body.days or doc.get("days") or 1,
        "travel_start": body.travel_start or doc.get("travel_start", ""),
        "travel_end": body.travel_end or doc.get("travel_end", ""),
        "reschedule_count": int(doc.get("reschedule_count") or 0) + 1,
        "last_reschedule_reason": body.reason})
    await log(user, "update", "demos",
              f"{doc['kind']} {doc['number']} rescheduled from {old_range} to "
              f"{date_range(body.start_date, end)}", doc["number"])
    await notify(list({*doc.get("assigned_to_ids", []), doc.get("created_by"), *(await admin_ids())}),
                 f"{doc['kind']} rescheduled",
                 f"{doc['number']} for {doc['customer_name']} moved from {old_range} to "
                 f"{date_range(body.start_date, end)}. Reason: {body.reason}", "warning", "/app/demos")

    co = await company()
    body_html = mail_html(
        f"Your {doc['kind'].lower()} has been rescheduled",
        f"Dear {doc.get('contact_person') or doc['customer_name']}, the dates of the "
        f"{doc['kind'].lower()} have changed. We are sorry for the inconvenience and have "
        f"confirmed the new schedule below.",
        [("Reference", doc["number"]), ("Earlier dates", old_range),
         ("New dates", date_range(body.start_date, end)),
         ("Reason", body.reason), ("Duration", f"{body.days or doc.get('days') or 1} day(s)"),
         ("Venue", doc.get("location")),
         ("Our team", ", ".join(doc.get("assigned_to_names", [])))],
        footer=f"{co.get('name', 'Megatronix Vision')} &middot; {co.get('phone', '')}",
        brand=co.get("name", "Megatronix Vision"))
    mail = None
    directors = await director_emails()
    if body.notify_customer and doc.get("contact_email"):
        mail = await send_email([doc["contact_email"]],
                                f"Rescheduled: your {doc['kind'].lower()} is now on {date_range(body.start_date, end)}",
                                body_html, cc=directors, kind="demo_rescheduled",
                                meta={"demo_id": did, "number": doc["number"]})
    elif directors:
        mail = await send_email(directors, f"{doc['kind']} {doc['number']} rescheduled",
                                body_html, kind="demo_rescheduled",
                                meta={"demo_id": did, "number": doc["number"]})
    return {**(await db.demos.find_one({"id": did}, {"_id": 0})), "email": mail}


@router.post("/demos/{did}/cancel")
async def cancel_demo(did: str, body: DecisionIn, user: dict = Depends(require("demos", "edit"))):
    doc = await _load_open(did, user)
    await touch(did, user, "Cancelled", body.remarks or "",
                {"status": "Cancelled", "cancelled_reason": body.remarks or ""})
    await log(user, "update", "demos", f"{doc['kind']} {doc['number']} cancelled", doc["number"])
    await notify(list({*doc.get("assigned_to_ids", []), *(await admin_ids())}),
                 f"{doc['kind']} cancelled",
                 f"{doc['number']} for {doc['customer_name']} was cancelled. {body.remarks or ''}",
                 "danger", "/app/demos")
    return await db.demos.find_one({"id": did}, {"_id": 0})


async def stamp_crm(user: dict, demo: dict, performance: str, outcome: str, days: float):
    """Writes the completed visit back onto the CRM record so anyone opening the
    lead or customer immediately sees that the demo has been done."""
    rid = demo.get("lead_id") or demo.get("customer_id")
    if not rid:
        return
    lead = await db.leads.find_one({"id": rid}, {"_id": 0})
    if not lead:
        return
    stamp = dt.date.today().isoformat()
    note = (f"{demo['kind']} completed on {stamp} ({demo['number']}) \u00b7 {days} day(s) \u00b7 "
            f"performance {performance} \u00b7 outcome {outcome}")
    await db.followups.insert_one({
        "id": new_id(), "lead_id": rid, "lead_no": lead.get("lead_no"),
        "customer_name": lead.get("customer_name"), "date": stamp, "time": "",
        "mode": demo.get("mode") or "On-site", "remarks": note, "status": "Completed",
        "next_date": "", "next_action": "", "outcome": outcome,
        "staff": user.get("name"), "staff_id": user.get("id"),
        "source_demo": demo["number"], "created_at": now_iso(),
    })
    await db.leads.update_one({"id": rid}, {"$set": {
        "last_demo_at": stamp, "last_demo_note": note, "last_demo_number": demo["number"],
        "last_contact": stamp, "updated_at": now_iso()}})
    await log(user, "update", "crm", note, lead.get("lead_no") or lead.get("customer_no"))
    if outcome == "Converted":
        from .crm import close_on_convert
        await db.leads.update_one({"id": rid}, {"$set": {"status": "Converted"}})
        await close_on_convert(user, rid)



# ---------------------------------------------------------------- complete + feedback
@router.post("/demos/{did}/complete")
async def complete_demo(did: str, body: CompleteIn, request: Request,
                        user: dict = Depends(require("demos", "edit"))):
    doc = await db.demos.find_one(scope(user, {"id": did}), {"_id": 0})
    if not doc:
        raise HTTPException(404, "This demo was not found or you do not have access to it.")
    if doc["status"] in ("Completed", "Feedback Received", "Cancelled"):
        raise HTTPException(400, f"This {doc['kind'].lower()} is already {doc['status'].lower()}.")
    if not body.attendees:
        raise HTTPException(400, "Please record who attended the session.")
    if not (body.summary or "").strip():
        raise HTTPException(400, "Please write a short summary of the session.")

    await touch(did, user, "Completed",
                f"{len(body.attendees)} attendee(s), {body.actual_days} day(s), "
                f"performance {body.performance}, outcome {body.outcome}",
                {"status": "Completed",
                 "attendees": [a.model_dump() for a in body.attendees],
                 "actual_days": body.actual_days, "summary": body.summary,
                 "travel_start": body.travel_start or doc.get("travel_start", ""),
                 "travel_end": body.travel_end or doc.get("travel_end", ""),
                 "performance": body.performance, "outcome": body.outcome,
                 "products_demonstrated": body.products_demonstrated or doc.get("products") or [],
                 "completed_at": now_iso(), "completed_by_name": user["name"]})
    await log(user, "update", "demos",
              f"{doc['kind']} {doc['number']} completed - {body.performance}, {body.outcome}",
              doc["number"], [{"field": "status", "from": doc["status"], "to": "Completed"}])
    await notify(await admin_ids(), f"{doc['kind']} completed",
                 f"{doc['number']} for {doc['customer_name']} finished in {body.actual_days} day(s). "
                 f"Performance: {body.performance}. Outcome: {body.outcome}.", "success", "/app/demos")
    await stamp_crm(user, doc, body.performance, body.outcome, body.actual_days)

    mail = None
    if body.request_feedback and doc.get("contact_email"):
        co = await company()
        base = str(request.base_url).rstrip("/")
        link = f"{base}/feedback/{doc['feedback_token']}"
        mail = await send_email(
            [doc["contact_email"]],
            f"How did we do? Your {doc['kind'].lower()} feedback ({doc['number']})",
            mail_html(
                f"Thank you for your time",
                f"Dear {doc.get('contact_person') or doc['customer_name']}, thank you for hosting our "
                f"{doc['kind'].lower()}. It would help us a great deal if you could rate the session - "
                f"it takes less than a minute.",
                [("Reference", doc["number"]),
                 ("Dates", date_range(doc.get("start_date"), doc.get("end_date"))),
                 ("Duration", f"{body.actual_days} day(s)"),
                 ("Attendees", ", ".join(a.name for a in body.attendees)),
                 ("Conducted by", ", ".join(doc.get("assigned_to_names", [])))],
                footer=f"{co.get('name', 'Megatronix Vision')} &middot; {co.get('phone', '')}",
                cta=("Rate this session", link),
                brand=co.get("name", "Megatronix Vision")),
            kind="demo_feedback_request", meta={"demo_id": did, "number": doc["number"], "link": link})
    return {**(await db.demos.find_one({"id": did}, {"_id": 0})), "email": mail}


@router.patch("/demos/{did}/admin")
async def admin_edit(did: str, body: AdminEditIn, user: dict = Depends(admin_only)):
    """Administrators can correct anything on a record, even after it is closed."""
    old = await db.demos.find_one({"id": did}, {"_id": 0})
    if not old:
        raise HTTPException(404, "This demo was not found.")
    upd = {k: v for k, v in body.model_dump(exclude_none=True).items() if k != "reason"}
    if body.status and body.status not in STATUSES:
        raise HTTPException(400, f"Status must be one of: {', '.join(STATUSES)}.")
    if "attendees" in upd:
        upd["attendees"] = [a if isinstance(a, dict) else a.model_dump() for a in upd["attendees"]]
    if "assigned_to_ids" in upd:
        names = []
        for uid in upd["assigned_to_ids"]:
            u = await db.users.find_one({"id": uid}, {"_id": 0, "name": 1})
            if u:
                names.append(u["name"])
        upd["assigned_to_names"] = names
    changes = diff(old, upd)
    note = ", ".join(f"{c['field']}: {c['from']} \u2192 {c['to']}" for c in changes[:8]) or "no change"
    await touch(did, user, "Edited by administrator",
                (body.reason + " \u00b7 " if body.reason else "") + note, upd)
    await log(user, "update", "demos",
              f"Administrator edited {old['kind']} {old['number']}", old["number"], changes)
    if changes:
        await notify(list({*old.get("assigned_to_ids", []), old.get("created_by")}),
                     f"{old['kind']} {old['number']} was edited",
                     f"{user['name']} corrected the record. {note}", "info", "/app/demos")
    return await db.demos.find_one({"id": did}, {"_id": 0})


@router.get("/public/demo-feedback/{token}")
async def feedback_form(token: str):
    doc = await db.demos.find_one({"feedback_token": token}, {"_id": 0})
    if not doc:
        raise HTTPException(404, "This feedback link is not valid any more.")
    co = await company()
    return {
        "number": doc["number"], "kind": doc["kind"], "customer_name": doc["customer_name"],
        "contact_person": doc.get("contact_person", ""),
        "dates": date_range(doc.get("start_date"), doc.get("end_date")),
        "days": doc.get("actual_days") or doc.get("days") or 1,
        "team": doc.get("assigned_to_names", []), "company_name": co.get("name", "Megatronix Vision"),
        "submitted": bool(doc.get("feedback")),
    }


@router.post("/public/demo-feedback/{token}")
async def submit_feedback(token: str, body: FeedbackIn):
    doc = await db.demos.find_one({"feedback_token": token}, {"_id": 0})
    if not doc:
        raise HTTPException(404, "This feedback link is not valid any more.")
    if doc.get("feedback"):
        raise HTTPException(400, "We have already received your feedback for this session. Thank you!")
    rating = max(1, min(5, int(body.rating or 0)))
    fb = {
        "rating": rating, "trainer_rating": body.trainer_rating or rating,
        "content_rating": body.content_rating or rating,
        "would_recommend": bool(body.would_recommend), "comments": body.comments or "",
        "submitted_at": now_iso(),
    }
    await db.demos.update_one({"id": doc["id"]}, {
        "$set": {"feedback": fb, "status": "Feedback Received", "updated_at": now_iso()},
        "$push": {"history": {"at": now_iso(), "by": doc.get("contact_person") or doc["customer_name"],
                              "action": "Feedback received", "note": f"{rating}/5 - {body.comments or ''}"}}})
    await notify(list({*(await admin_ids()), *doc.get("assigned_to_ids", [])}),
                 f"Feedback received: {rating}/5",
                 f"{doc['customer_name']} rated {doc['kind'].lower()} {doc['number']} {rating} out of 5."
                 + (f" \u201c{body.comments}\u201d" if body.comments else ""),
                 "success" if rating >= 4 else "warning", "/app/demos")
    return {"ok": True, "rating": rating}


# ---------------------------------------------------------------- expenses
async def _store_bill(demo_id: str, expense_id: str, data: str, name: str) -> Optional[str]:
    if not data:
        return None
    mime = "image/jpeg"
    if data.startswith("data:"):
        mime = data.split(";")[0].replace("data:", "") or mime
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(400, "Please upload a bill smaller than 6 MB.")
    bid = new_id()
    await db.demo_bills.insert_one({
        "id": bid, "demo_id": demo_id, "expense_id": expense_id, "data": data,
        "mime": mime, "name": name or "bill", "uploaded_at": now_iso(),
        "expires_at": dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=BILL_DAYS),
    })
    return bid


@router.post("/demos/{did}/expenses")
async def add_expense(did: str, body: ExpenseIn, user: dict = Depends(require("demos", "edit"))):
    demo = await db.demos.find_one(scope(user, {"id": did}), {"_id": 0})
    if not demo:
        raise HTTPException(404, "This demo was not found or you do not have access to it.")
    if float(body.amount or 0) <= 0:
        raise HTTPException(400, "Enter the amount on the bill.")
    eid = new_id()
    bill_id = await _store_bill(did, eid, body.bill_data or "", body.bill_name or "")
    doc = {
        "id": eid, "number": await next_number("expense"), "demo_id": did,
        "demo_number": demo["number"], "customer_name": demo["customer_name"],
        "category": body.category, "description": body.description or "",
        "vendor": body.vendor or "", "date": body.date or now_iso()[:10],
        "amount": float(body.amount), "tax": float(body.tax or 0),
        "reference": body.reference or "", "bill_id": bill_id or "",
        "bill_name": body.bill_name or "", "bill_expires_at": (
            (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=BILL_DAYS)).isoformat()
            if bill_id else ""),
        "status": "Pending Approval", "decision_by_name": "", "decision_remarks": "", "decided_at": "",
        "created_by": user["id"], "created_by_name": user["name"],
        "created_at": now_iso(), "updated_at": now_iso(),
    }
    await db.demo_expenses.insert_one(dict(doc))
    await log(user, "create", "demos",
              f"Expense {doc['number']} of {doc['amount']} ({doc['category']}) added to {demo['number']}",
              doc["number"])
    await notify(await admin_ids(), "Demo expense awaiting approval",
                 f"{user['name']} added {doc['category']} of Rs. {doc['amount']:,.2f} to "
                 f"{demo['number']} ({demo['customer_name']}).", "warning", "/app/demos")
    return clean(doc)


@router.get("/demos/expenses/all")
async def all_expenses(user: dict = Depends(require("demos", "view")),
                       status: Optional[str] = None, demo_id: Optional[str] = None):
    f = {}
    if status and status != "all":
        f["status"] = status
    if demo_id:
        f["demo_id"] = demo_id
    if user.get("role") not in ("admin", "accountant"):
        f["created_by"] = user["id"]
    return await db.demo_expenses.find(f, {"_id": 0}).sort("created_at", -1).to_list(500)


@router.patch("/demos/expenses/{eid}")
async def update_expense(eid: str, body: ExpenseIn, user: dict = Depends(require("demos", "edit"))):
    old = await db.demo_expenses.find_one({"id": eid}, {"_id": 0})
    if not old:
        raise HTTPException(404, "Expense not found.")
    if old.get("status") == "Approved" and user.get("role") != "admin":
        raise HTTPException(400, "An approved expense can only be changed by an administrator.")
    upd = {k: v for k, v in body.model_dump().items() if k not in ("bill_data", "bill_name") and v is not None}
    if body.bill_data:
        bid = await _store_bill(old["demo_id"], eid, body.bill_data, body.bill_name or "")
        upd["bill_id"] = bid
        upd["bill_name"] = body.bill_name or old.get("bill_name", "")
    upd["updated_at"] = now_iso()
    await db.demo_expenses.update_one({"id": eid}, {"$set": upd})
    await log(user, "update", "demos", f"Updated expense {old['number']}", old["number"], diff(old, upd))
    return await db.demo_expenses.find_one({"id": eid}, {"_id": 0})


@router.delete("/demos/expenses/{eid}")
async def delete_expense(eid: str, user: dict = Depends(require("demos", "delete"))):
    old = await db.demo_expenses.find_one({"id": eid}, {"_id": 0})
    if not old:
        raise HTTPException(404, "Expense not found.")
    await db.demo_expenses.delete_one({"id": eid})
    await db.demo_bills.delete_many({"expense_id": eid})
    await log(user, "delete", "demos", f"Deleted expense {old['number']}", old["number"])
    return {"ok": True}


@router.post("/demos/expenses/{eid}/decide")
async def decide_expense(eid: str, body: DecisionIn, approve: bool = True,
                         user: dict = Depends(admin_only)):
    old = await db.demo_expenses.find_one({"id": eid}, {"_id": 0})
    if not old:
        raise HTTPException(404, "Expense not found.")
    if not approve and not (body.remarks or "").strip():
        raise HTTPException(400, "Please add a remark explaining the rejection.")
    status = "Approved" if approve else "Rejected"
    await db.demo_expenses.update_one({"id": eid}, {"$set": {
        "status": status, "decision_remarks": body.remarks or "", "decision_by_name": user["name"],
        "decided_at": now_iso(), "updated_at": now_iso()}})
    await log(user, "approve" if approve else "update", "demos",
              f"Expense {old['number']} {status.lower()}", old["number"],
              [{"field": "status", "from": old.get("status"), "to": status}])
    await notify(old.get("created_by"), f"Expense {status.lower()}",
                 f"{old['number']} ({old['category']}, Rs. {old['amount']:,.2f}) was {status.lower()}"
                 + (f": {body.remarks}" if body.remarks else "."), 
                 "success" if approve else "danger", "/app/demos")
    return await db.demo_expenses.find_one({"id": eid}, {"_id": 0})


@router.get("/demos/bills/{bid}")
async def get_bill(bid: str, user: dict = Depends(require("demos", "view"))):
    doc = await db.demo_bills.find_one({"id": bid}, {"_id": 0})
    if not doc:
        raise HTTPException(404, "This bill image is no longer available - bills are kept for "
                                 f"{BILL_DAYS} days only.")
    return {"data": doc["data"], "mime": doc["mime"], "name": doc["name"],
            "uploaded_at": doc["uploaded_at"]}


@router.post("/demos/expenses/scan-bill")
async def scan_bill(file: UploadFile = File(...), user: dict = Depends(require("demos", "edit"))):
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "The uploaded file is empty.")
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(400, "Please upload a bill smaller than 12 MB.")
    try:
        parsed = await read_expense_bill(raw, file.filename or "bill", file.content_type or "")
    except Exception as e:
        raise HTTPException(502, f"The bill could not be read automatically. {e}")
    cat = (parsed.get("category") or "Other").strip()
    if cat not in CATEGORIES:
        low = cat.lower()
        cat = next((c for c in CATEGORIES if c.lower().split()[0] in low), "Other")
    return {
        "category": cat, "vendor": parsed.get("vendor", ""), "date": parsed.get("date", ""),
        "amount": float(parsed.get("total") or 0), "tax": float(parsed.get("tax") or 0),
        "reference": parsed.get("reference", ""),
        "description": parsed.get("description", ""),
        "raw": parsed,
    }


# ---------------------------------------------------------------- analytics
@router.get("/demos/analytics/team")
async def demo_analytics(user: dict = Depends(admin_only),
                         date_from: Optional[str] = None, date_to: Optional[str] = None):
    f = {}
    if date_from or date_to:
        rng = {}
        if date_from:
            rng["$gte"] = date_from
        if date_to:
            rng["$lte"] = date_to + "T23:59:59"
        f["created_at"] = rng
    demos = await db.demos.find(f, {"_id": 0}).to_list(2000)
    expenses = await db.demo_expenses.find({}, {"_id": 0}).to_list(3000)
    exp_by_demo = {}
    for e in expenses:
        exp_by_demo[e["demo_id"]] = exp_by_demo.get(e["demo_id"], 0) + float(e.get("amount") or 0)

    people, totals = {}, {"demos": 0, "completed": 0, "days": 0.0, "rating_sum": 0, "rated": 0,
                          "converted": 0, "expense": 0.0, "cancelled": 0, "rescheduled": 0}
    dist = {str(i): 0 for i in range(1, 6)}
    perf = {}
    for d in demos:
        totals["demos"] += 1
        totals["expense"] += exp_by_demo.get(d["id"], 0)
        if d["status"] == "Cancelled":
            totals["cancelled"] += 1
        totals["rescheduled"] += int(d.get("reschedule_count") or 0)
        done = d["status"] in ("Completed", "Feedback Received")
        if done:
            totals["completed"] += 1
            totals["days"] += float(d.get("actual_days") or 0)
            perf[d.get("performance") or "Not rated"] = perf.get(d.get("performance") or "Not rated", 0) + 1
        if d.get("outcome") == "Converted":
            totals["converted"] += 1
        fb = d.get("feedback") or {}
        if fb.get("rating"):
            totals["rated"] += 1
            totals["rating_sum"] += int(fb["rating"])
            dist[str(int(fb["rating"]))] = dist.get(str(int(fb["rating"])), 0) + 1
        for i, name in enumerate(d.get("assigned_to_names") or ["Unassigned"]):
            p = people.setdefault(name, {"name": name, "demos": 0, "completed": 0, "days": 0.0,
                                         "rating_sum": 0, "rated": 0, "converted": 0,
                                         "cancelled": 0, "expense": 0.0})
            p["demos"] += 1
            if done:
                p["completed"] += 1
                p["days"] += float(d.get("actual_days") or 0)
            if d["status"] == "Cancelled":
                p["cancelled"] += 1
            if d.get("outcome") == "Converted":
                p["converted"] += 1
            if fb.get("rating"):
                p["rated"] += 1
                p["rating_sum"] += int(fb["rating"])
            if i == 0:
                p["expense"] += exp_by_demo.get(d["id"], 0)

    team = []
    for p in people.values():
        team.append({**p,
                     "avg_rating": round(p["rating_sum"] / p["rated"], 2) if p["rated"] else 0,
                     "conversion": round(p["converted"] / p["demos"] * 100) if p["demos"] else 0,
                     "cost_per_demo": round(p["expense"] / p["demos"], 2) if p["demos"] else 0})
    team.sort(key=lambda x: (-x["completed"], -x["avg_rating"]))
    return {
        "team": team,
        "totals": {**totals, "expense": round(totals["expense"], 2),
                   "avg_rating": round(totals["rating_sum"] / totals["rated"], 2) if totals["rated"] else 0,
                   "conversion": round(totals["converted"] / totals["demos"] * 100) if totals["demos"] else 0},
        "rating_distribution": dist, "performance": perf,
    }
