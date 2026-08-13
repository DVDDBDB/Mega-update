"""Repair estimates and service jobs: one record from enquiry to invoice."""
import datetime as dt
import secrets
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..ai import ask_json
from ..db import db, next_number
from ..emailer import default_cc, send_email
from ..security import new_id, now_iso, require
from ..stock import stock_out_for_invoice
from ..utils import admin_ids, clean, log, notify, public_base

router = APIRouter(tags=["repairs"])

STATUSES = ["Draft", "Sent", "Approved", "Rejected", "Repair in Progress",
            "Completed", "Invoiced", "Cancelled"]
OPEN = ("Draft", "Sent", "Approved", "Repair in Progress")
PRINT_FIELDS = ["serial_no", "inspection", "diagnosis", "parts", "labour", "other_costs",
                "advance", "warranty", "expected_delivery", "terms", "notes", "bank"]


def scope(user: dict, extra=None) -> dict:
    f = dict(extra or {})
    if user.get("role") in ("admin", "accountant"):
        return f
    own = {"$or": [{"engineer_id": user["id"]}, {"created_by": user["id"]}]}
    return {"$and": [f, own]} if f else own


def money(v) -> str:
    return f"Rs. {float(v or 0):,.2f}"


def totals(job: dict) -> dict:
    lines = []
    for p in job.get("parts") or []:
        lines.append((float(p.get("qty") or 0) * float(p.get("price") or 0), float(p.get("tax_rate") or 0)))
    for l in job.get("labour") or []:
        lines.append((float(l.get("hours") or 0) * float(l.get("rate") or 0), float(l.get("tax_rate") or 0)))
    for o in job.get("other_costs") or []:
        lines.append((float(o.get("amount") or 0), float(o.get("tax_rate") or 0)))
    sub = sum(a for a, _ in lines)
    tax = sum(a * r / 100 for a, r in lines)
    disc = float(job.get("discount") or 0)
    total = max(0, sub + tax - disc)
    adv = float(job.get("advance_amount") or 0)
    return {"subtotal": round(sub, 2), "tax_total": round(tax, 2), "total": round(total, 2),
            "balance_due": round(max(0, total - adv), 2)}


async def touch(job_id: str, user: dict, action: str, note: str = ""):
    await db.repair_jobs.update_one({"id": job_id}, {"$push": {"history": {
        "action": action, "note": note, "by": user.get("name"), "at": now_iso()}}})


class Part(BaseModel):
    product_id: Optional[str] = ""
    name: str
    qty: float = 1
    price: float = 0
    tax_rate: float = 18
    remarks: Optional[str] = ""


class Labour(BaseModel):
    description: str
    hours: float = 1
    rate: float = 0
    tax_rate: float = 18


class Cost(BaseModel):
    description: str
    amount: float = 0
    tax_rate: float = 18


class RepairIn(BaseModel):
    lead_id: Optional[str] = ""
    customer_name: str = ""
    company: Optional[str] = ""
    email: Optional[str] = ""
    phone: Optional[str] = ""
    address: Optional[str] = ""
    gstin: Optional[str] = ""
    product_id: Optional[str] = ""
    equipment: Optional[str] = ""
    model_no: Optional[str] = ""
    serial_no: Optional[str] = ""
    accessories: Optional[str] = ""
    under_warranty: bool = False
    complaint: Optional[str] = ""
    inspection: Optional[str] = ""
    diagnosis: Optional[str] = ""
    parts: List[Part] = []
    labour: List[Labour] = []
    other_costs: List[Cost] = []
    discount: float = 0
    advance_amount: float = 0
    warranty_months: float = 3
    expected_delivery: Optional[str] = ""
    valid_until: Optional[str] = ""
    terms: Optional[str] = ""
    notes: Optional[str] = ""
    engineer_id: Optional[str] = ""
    print_fields: Optional[dict] = None
    revision_reason: Optional[str] = ""


DEFAULT_TERMS = (
    "1. This is an estimate based on the inspection carried out; hidden faults found during "
    "repair will be informed before proceeding.\n"
    "2. Prices are in INR and GST is charged as shown.\n"
    "3. Repair starts only after written approval and the advance shown above.\n"
    "4. Replaced parts are returned only if asked for at the time of approval.\n"
    "5. Equipment not collected within 30 days of intimation will attract storage charges."
)


async def defaults() -> dict:
    s = await db.settings.find_one({"_id": "app"}) or {}
    rep = s.get("repairs") or {}
    return {
        "terms": rep.get("terms") or DEFAULT_TERMS,
        "labour_rate": float(rep.get("labour_rate") or 750),
        "validity_days": int(rep.get("validity_days") or 15),
        "warranty_months": float(rep.get("warranty_months") or 3),
        "turnaround_days": int(rep.get("turnaround_days") or 7),
        "print_fields": rep.get("print_fields") or {k: True for k in PRINT_FIELDS},
    }


@router.get("/repairs/meta")
async def repair_meta(user: dict = Depends(require("repairs", "view"))):
    d = await defaults()
    engineers = await db.users.find({"active": True, "role": {"$in": ["engineer", "admin"]}},
                                    {"_id": 0, "id": 1, "name": 1, "role": 1}).to_list(50)
    return {"statuses": STATUSES, "print_fields": PRINT_FIELDS, "defaults": d, "engineers": engineers}


@router.get("/repairs")
async def list_repairs(user: dict = Depends(require("repairs", "view")),
                       q: Optional[str] = None, status: Optional[str] = None,
                       engineer: Optional[str] = None):
    f = {}
    if status == "open":
        f["status"] = {"$in": list(OPEN)}
    elif status and status != "all":
        f["status"] = status
    if engineer and engineer != "all":
        f["engineer_id"] = engineer
    if q:
        f["$or"] = [{k: {"$regex": q, "$options": "i"}} for k in
                    ("number", "customer_name", "company", "equipment", "model_no", "serial_no")]
    return await db.repair_jobs.find(scope(user, f), {"_id": 0, "history": 0, "revisions": 0}) \
        .sort("created_at", -1).to_list(300)


@router.get("/repairs/{jid}")
async def get_repair(jid: str, user: dict = Depends(require("repairs", "view"))):
    job = await db.repair_jobs.find_one(scope(user, {"id": jid}), {"_id": 0})
    if not job:
        raise HTTPException(404, "Estimate not found or you do not have access to it.")
    s = await db.settings.find_one({"_id": "app"}, {"_id": 0}) or {}
    return {**job, "org": s.get("company"), "bank": s.get("bank")}


@router.post("/repairs")
async def create_repair(body: RepairIn, user: dict = Depends(require("repairs", "add"))):
    d = await defaults()
    job = body.model_dump()
    job["parts"] = [p.model_dump() for p in body.parts]
    job["labour"] = [l.model_dump() for l in body.labour]
    job["other_costs"] = [o.model_dump() for o in body.other_costs]
    today = dt.date.today()
    number = await next_number("repair")
    eng_id = body.engineer_id or user["id"]
    eng = await db.users.find_one({"id": eng_id}, {"_id": 0, "name": 1}) or {}
    job.update({
        "id": new_id(), "number": number, "rev": 0, "status": "Draft",
        "date": today.isoformat(),
        "valid_until": body.valid_until or (today + dt.timedelta(days=d["validity_days"])).isoformat(),
        "expected_delivery": body.expected_delivery or (today + dt.timedelta(days=d["turnaround_days"])).isoformat(),
        "terms": body.terms or d["terms"],
        "print_fields": body.print_fields or d["print_fields"],
        "engineer_id": eng_id, "engineer_name": eng.get("name") or user["name"],
        "approval_token": secrets.token_urlsafe(16),
        "approval": None, "invoice_id": "", "invoice_number": "",
        "work_done": "", "repair_started_at": "", "repair_completed_at": "",
        "created_by": user["id"], "created_by_name": user["name"],
        "created_at": now_iso(), "updated_at": now_iso(),
        "revisions": [], "history": [{"action": "Estimate created", "note": number,
                                      "by": user["name"], "at": now_iso()}],
    })
    job.pop("revision_reason", None)
    job.update(totals(job))
    await db.repair_jobs.insert_one(dict(job))
    await log(user, "create", "repairs", f"Created repair estimate {number}", number)
    return clean(job)


@router.patch("/repairs/{jid}")
async def update_repair(jid: str, body: RepairIn, user: dict = Depends(require("repairs", "edit"))):
    old = await db.repair_jobs.find_one(scope(user, {"id": jid}), {"_id": 0})
    if not old:
        raise HTTPException(404, "Estimate not found or you do not have access to it.")
    upd = body.model_dump()
    upd["parts"] = [p.model_dump() for p in body.parts]
    upd["labour"] = [l.model_dump() for l in body.labour]
    upd["other_costs"] = [o.model_dump() for o in body.other_costs]
    reason = (upd.pop("revision_reason", "") or "").strip()
    if old.get("status") != "Draft" and not reason:
        raise HTTPException(400, "Please say why this estimate is changing - it is kept as a revision.")
    if body.engineer_id and body.engineer_id != old.get("engineer_id"):
        eng = await db.users.find_one({"id": body.engineer_id}, {"_id": 0, "name": 1}) or {}
        upd["engineer_name"] = eng.get("name") or old.get("engineer_name")
    upd.update(totals({**old, **upd}), updated_at=now_iso())
    push = {}
    if old.get("status") != "Draft":
        snap = {k: old.get(k) for k in ("rev", "status", "parts", "labour", "other_costs",
                                        "discount", "advance_amount", "subtotal", "tax_total",
                                        "total", "complaint", "inspection", "diagnosis")}
        snap.update({"reason": reason, "by": user["name"], "at": now_iso()})
        push["revisions"] = snap
        upd["rev"] = int(old.get("rev") or 0) + 1
    ops = {"$set": upd}
    if push:
        ops["$push"] = push
    await db.repair_jobs.update_one({"id": jid}, ops)
    await touch(jid, user, f"Revised to Rev {upd['rev']}" if push else "Estimate updated", reason)
    await log(user, "update", "repairs", f"Updated {old.get('number')}", old.get("number"))
    return await db.repair_jobs.find_one({"id": jid}, {"_id": 0})


class PrintFieldsIn(BaseModel):
    print_fields: dict


@router.post("/repairs/{jid}/print-fields")
async def set_print_fields(jid: str, body: PrintFieldsIn, user: dict = Depends(require("repairs", "edit"))):
    job = await db.repair_jobs.find_one(scope(user, {"id": jid}), {"_id": 0, "id": 1})
    if not job:
        raise HTTPException(404, "Estimate not found or you do not have access to it.")
    fields = {k: bool(v) for k, v in (body.print_fields or {}).items() if k in PRINT_FIELDS}
    await db.repair_jobs.update_one({"id": jid}, {"$set": {"print_fields": fields,
                                                          "updated_at": now_iso()}})
    return {"print_fields": fields}


class StatusIn(BaseModel):
    status: str
    remarks: Optional[str] = ""


@router.post("/repairs/{jid}/status")
async def set_status(jid: str, body: StatusIn, user: dict = Depends(require("repairs", "edit"))):
    if body.status not in STATUSES:
        raise HTTPException(400, "Unknown status.")
    job = await db.repair_jobs.find_one(scope(user, {"id": jid}), {"_id": 0})
    if not job:
        raise HTTPException(404, "Estimate not found or you do not have access to it.")
    upd = {"status": body.status, "updated_at": now_iso()}
    if body.status == "Repair in Progress" and not job.get("repair_started_at"):
        upd["repair_started_at"] = now_iso()
    if body.status == "Completed":
        upd["repair_completed_at"] = now_iso()
        if body.remarks:
            upd["work_done"] = body.remarks
    if body.status in ("Approved", "Rejected"):
        upd["approval"] = {"decision": body.status, "mode": "engineer", "by": user["name"],
                           "at": now_iso(), "remarks": body.remarks or ""}
    await db.repair_jobs.update_one({"id": jid}, {"$set": upd})
    await touch(jid, user, f"Marked {body.status}", body.remarks or "")
    await log(user, "update", "repairs", f"{job.get('number')} marked {body.status}", job.get("number"))
    if body.status in ("Approved", "Rejected", "Completed"):
        await notify(list({job.get("engineer_id"), job.get("created_by")} | set(await admin_ids())),
                     f"Repair {body.status.lower()}",
                     f"{job.get('number')} for {job.get('customer_name')} is {body.status.lower()}.",
                     "success" if body.status != "Rejected" else "warning", "/app/repairs")
    return await db.repair_jobs.find_one({"id": jid}, {"_id": 0})


# ---------------------------------------------------------------- email
class EmailIn(BaseModel):
    to: List[str]
    cc: Optional[List[str]] = []
    subject: str
    body: str


def estimate_html(job: dict, company: dict, link: str = "") -> str:
    def rows(title, items):
        if not items:
            return ""
        body = "".join(
            f'<tr><td style="padding:5px 0;font-size:13px;color:#241f1c">{i[0]}</td>'
            f'<td style="padding:5px 0;font-size:13px;text-align:right;color:#241f1c">{i[1]}</td></tr>'
            for i in items)
        return (f'<tr><td colspan="2" style="padding:12px 0 4px;font-size:11px;letter-spacing:.1em;'
                f'text-transform:uppercase;color:#a4520d;font-weight:700">{title}</td></tr>{body}')
    pf = job.get("print_fields") or {}
    parts = [(f"{p['name']} x {p.get('qty', 1)}", money(float(p.get('qty') or 0) * float(p.get('price') or 0)))
             for p in (job.get("parts") or [])] if pf.get("parts", True) else []
    labour = [(f"{l['description']} ({l.get('hours', 0)} hr)", money(float(l.get('hours') or 0) * float(l.get('rate') or 0)))
              for l in (job.get("labour") or [])] if pf.get("labour", True) else []
    other = [(o["description"], money(o.get("amount"))) for o in (job.get("other_costs") or [])] \
        if pf.get("other_costs", True) else []
    meta = [("Equipment", job.get("equipment")), ("Model", job.get("model_no"))]
    if pf.get("serial_no", True):
        meta.append(("Serial number", job.get("serial_no")))
    meta.append(("Complaint", job.get("complaint")))
    if pf.get("inspection", True):
        meta.append(("Inspection findings", job.get("inspection")))
    if pf.get("diagnosis", True):
        meta.append(("Diagnosis", job.get("diagnosis")))
    if pf.get("expected_delivery", True):
        meta.append(("Expected delivery", job.get("expected_delivery")))
    if pf.get("warranty", True):
        meta.append(("Repair warranty", f"{job.get('warranty_months')} month(s)"))
    if pf.get("advance", True):
        meta.append(("Advance payable", money(job.get("advance_amount"))))
    meta.append(("Estimate valid until", job.get("valid_until")))
    info = "".join(
        f'<tr><td style="padding:4px 14px 4px 0;color:#8a7f74;font-size:13px;white-space:nowrap">{k}</td>'
        f'<td style="padding:4px 0;font-size:13px;color:#241f1c;font-weight:600">{v}</td></tr>'
        for k, v in meta if v)
    button = (f'<a href="{link}" style="display:inline-block;margin-top:18px;background:#c2500d;color:#fff;'
              f'text-decoration:none;padding:12px 22px;border-radius:999px;font-size:14px;font-weight:700">'
              f'Approve or reject this estimate</a>') if link else ""
    notes = (f'<p style="margin:16px 0 0;font-size:12px;line-height:1.7;color:#4b4139;white-space:pre-line">'
             f'<b>Notes:</b> {job.get("notes")}</p>') if (pf.get("notes", True) and job.get("notes")) else ""
    bank_d = job.get("bank") or {}
    bank = (f'<div style="margin-top:16px;border:1px solid #e7ded3;border-radius:10px;padding:12px;'
            f'background:#faf7f2"><p style="margin:0 0 4px;font-size:11px;letter-spacing:.1em;'
            f'text-transform:uppercase;color:#a4520d;font-weight:700">Bank details</p>'
            f'<p style="margin:0;font-size:12px;color:#4b4139">{bank_d.get("account_name", "")}<br>'
            f'A/C {bank_d.get("account_number", "")} &middot; IFSC {bank_d.get("ifsc", "")}<br>'
            f'{bank_d.get("bank_name", "")} {bank_d.get("branch", "")}</p></div>') \
        if (pf.get("bank", True) and bank_d.get("bank_name")) else ""
    return f"""<div style="font-family:Segoe UI,Helvetica,Arial,sans-serif;background:#f9f6f1;padding:24px">
  <div style="max-width:600px;margin:0 auto;background:#fff;border:1px solid #e7ded3;border-radius:14px;padding:26px">
    <p style="margin:0 0 4px;font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:#a4520d;font-weight:700">{company.get('name', 'Megatronix Vision')}</p>
    <h2 style="margin:0 0 6px;font-size:19px;color:#241f1c">Repair estimate {job.get('number')}{f" Rev {job.get('rev')}" if job.get('rev') else ""}</h2>
    <p style="margin:0 0 16px;font-size:14px;color:#4b4139">Dear {job.get('customer_name')}, here is our estimate for the repair of your equipment.</p>
    <table style="border-collapse:collapse;width:100%">{info}</table>
    <table style="border-collapse:collapse;width:100%;margin-top:10px">{rows('Parts', parts)}{rows('Service and labour', labour)}{rows('Other charges', other)}
      <tr><td style="padding-top:10px;border-top:1px solid #e7ded3;font-size:13px;color:#8a7f74">Subtotal</td><td style="padding-top:10px;border-top:1px solid #e7ded3;text-align:right;font-size:13px">{money(job.get('subtotal'))}</td></tr>
      <tr><td style="font-size:13px;color:#8a7f74">GST</td><td style="text-align:right;font-size:13px">{money(job.get('tax_total'))}</td></tr>
      <tr><td style="font-size:15px;font-weight:700;padding-top:6px">Total estimate</td><td style="text-align:right;font-size:16px;font-weight:700;color:#c2500d;padding-top:6px">{money(job.get('total'))}</td></tr>
    </table>
    {button}
    {notes}
    {bank}
    <p style="margin:18px 0 0;font-size:11px;line-height:1.7;color:#8a7f74;white-space:pre-line">{job.get('terms') if pf.get('terms', True) else ''}</p>
  </div>
</div>"""


@router.get("/repairs/{jid}/email-preview")
async def email_preview(jid: str, request: Request, user: dict = Depends(require("repairs", "email"))):
    job = await db.repair_jobs.find_one(scope(user, {"id": jid}), {"_id": 0})
    if not job:
        raise HTTPException(404, "Estimate not found or you do not have access to it.")
    s = await db.settings.find_one({"_id": "app"}) or {}
    company = s.get("company") or {}
    link = f"{public_base(request)}/estimate/{job.get('approval_token')}"
    return {"to": [job["email"]] if job.get("email") else [], "cc": await default_cc("quotation"),
            "subject": f"Repair estimate {job.get('number')} - {job.get('equipment') or 'your equipment'}",
            "body": estimate_html({**job, "bank": s.get("bank")}, company, link)}


@router.post("/repairs/{jid}/email")
async def email_estimate(jid: str, body: EmailIn, user: dict = Depends(require("repairs", "email"))):
    job = await db.repair_jobs.find_one(scope(user, {"id": jid}), {"_id": 0})
    if not job:
        raise HTTPException(404, "Estimate not found or you do not have access to it.")
    if not body.to:
        raise HTTPException(400, "Please add at least one recipient.")
    res = await send_email(body.to, body.subject, body.body, body.cc, kind="repair_estimate",
                           meta={"repair_id": jid, "number": job.get("number")})
    if job.get("status") == "Draft":
        await db.repair_jobs.update_one({"id": jid}, {"$set": {"status": "Sent", "sent_at": now_iso()}})
    await touch(jid, user, "Estimate emailed", ", ".join(body.to))
    await log(user, "email", "repairs", f"Emailed {job.get('number')}", job.get("number"))
    return res


# ---------------------------------------------------------------- customer decision
@router.get("/public/repair-estimate/{token}")
async def public_estimate(token: str):
    job = await db.repair_jobs.find_one({"approval_token": token}, {"_id": 0})
    if not job:
        raise HTTPException(404, "This estimate link is not valid any more.")
    s = await db.settings.find_one({"_id": "app"}, {"_id": 0}) or {}
    keep = ("number", "rev", "status", "customer_name", "company", "equipment", "model_no",
            "serial_no", "complaint", "inspection", "diagnosis", "parts", "labour",
            "other_costs", "discount", "advance_amount", "subtotal", "tax_total", "total",
            "balance_due", "valid_until", "expected_delivery", "warranty_months", "terms",
            "notes", "accessories", "under_warranty", "print_fields", "approval", "date")
    return {**{k: job.get(k) for k in keep}, "company": s.get("company"),
            "bank": s.get("bank"), "decided": bool(job.get("approval"))}


class DecisionIn(BaseModel):
    approve: bool
    remarks: Optional[str] = ""
    name: Optional[str] = ""


@router.post("/public/repair-estimate/{token}")
async def public_decide(token: str, body: DecisionIn):
    job = await db.repair_jobs.find_one({"approval_token": token}, {"_id": 0})
    if not job:
        raise HTTPException(404, "This estimate link is not valid any more.")
    if job.get("approval"):
        raise HTTPException(400, "A decision has already been recorded for this estimate.")
    status = "Approved" if body.approve else "Rejected"
    approval = {"decision": status, "mode": "customer", "by": body.name or job.get("customer_name"),
                "at": now_iso(), "remarks": body.remarks or ""}
    await db.repair_jobs.update_one({"id": job["id"]}, {
        "$set": {"status": status, "approval": approval, "updated_at": now_iso()},
        "$push": {"history": {"action": f"Customer {status.lower()} the estimate",
                              "note": body.remarks or "", "by": approval["by"], "at": now_iso()}}})
    await notify(list({job.get("engineer_id"), job.get("created_by")} | set(await admin_ids())),
                 f"Estimate {status.lower()} by customer",
                 f"{job.get('number')} for {job.get('customer_name')} was {status.lower()}.",
                 "success" if body.approve else "warning", "/app/repairs")
    return {"ok": True, "status": status}


# ---------------------------------------------------------------- invoice
@router.post("/repairs/{jid}/invoice")
async def to_invoice(jid: str, user: dict = Depends(require("invoices", "add"))):
    job = await db.repair_jobs.find_one(scope(user, {"id": jid}), {"_id": 0})
    if not job:
        raise HTTPException(404, "Estimate not found or you do not have access to it.")
    if job.get("invoice_id"):
        inv = await db.invoices.find_one({"id": job["invoice_id"]}, {"_id": 0})
        if inv:
            return {"invoice": inv, "existing": True}
    s = await db.settings.find_one({"_id": "app"}) or {}
    items = [{"product_id": p.get("product_id") or "", "name": p["name"],
              "description": p.get("remarks") or "", "qty": float(p.get("qty") or 0),
              "price": float(p.get("price") or 0), "tax_rate": float(p.get("tax_rate") or 18)}
             for p in (job.get("parts") or [])]
    items += [{"product_id": "", "name": l["description"], "description": f"{l.get('hours', 0)} hour(s) service",
               "qty": float(l.get("hours") or 0), "price": float(l.get("rate") or 0),
               "tax_rate": float(l.get("tax_rate") or 18), "no_stock": True}
              for l in (job.get("labour") or [])]
    items += [{"product_id": "", "name": o["description"], "description": "", "qty": 1,
               "price": float(o.get("amount") or 0), "tax_rate": float(o.get("tax_rate") or 18),
               "no_stock": True} for o in (job.get("other_costs") or [])]
    if not items:
        raise HTTPException(400, "Add at least one part, service or charge before invoicing.")
    sub = sum(i["qty"] * i["price"] for i in items)
    tax = sum(i["qty"] * i["price"] * i["tax_rate"] / 100 for i in items)
    disc = float(job.get("discount") or 0)
    today = dt.date.today()
    number = await next_number("invoice")
    doc = {
        "id": new_id(), "number": number, "kind": "invoices", "status": "Unpaid",
        "lead_id": job.get("lead_id") or "", "customer_name": job.get("customer_name"),
        "company": job.get("company") or "", "email": job.get("email") or "",
        "phone": job.get("phone") or "", "address": job.get("address") or "",
        "gstin": job.get("gstin") or "", "date": today.isoformat(),
        "due_date": (today + dt.timedelta(days=7)).isoformat(),
        "items": items, "discount": disc, "subtotal": round(sub, 2),
        "tax_total": round(tax, 2), "total": round(max(0, sub + tax - disc), 2),
        "terms": (s.get("terms") or {}).get("invoice", ""),
        "notes": f"Against repair estimate {job.get('number')} - {job.get('equipment') or ''}".strip(),
        "source_doc": job.get("number"), "repair_id": job["id"],
        "paid_amount": float(job.get("advance_amount") or 0), "attachments": [],
        "created_by": user["id"], "created_by_name": user["name"], "assigned_to": user["id"],
        "created_at": now_iso(), "updated_at": now_iso(),
    }
    if doc["paid_amount"] > 0:
        doc["status"] = "Paid" if doc["paid_amount"] >= doc["total"] - 0.5 else "Partially Paid"
    await db.invoices.insert_one(dict(doc))
    if job.get("lead_id"):
        lead = await db.leads.find_one({"id": job["lead_id"]}, {"_id": 0})
        if lead and not lead.get("is_customer"):
            await db.leads.update_one({"id": job["lead_id"]}, {"$set": {
                "is_customer": True, "customer_no": await next_number("customer"),
                "customer_since": now_iso(), "status": "Invoice Created", "updated_at": now_iso()}})
    await db.repair_jobs.update_one({"id": jid}, {"$set": {
        "status": "Invoiced", "invoice_id": doc["id"], "invoice_number": number, "updated_at": now_iso()}})
    await touch(jid, user, "Invoice raised", number)
    await log(user, "convert", "invoices", f"Repair {job.get('number')} invoiced as {number}", number)
    doc["stock_out"] = await stock_out_for_invoice(user, doc)
    return {"invoice": clean(doc), "existing": False}


# ---------------------------------------------------------------- AI help
class SuggestIn(BaseModel):
    equipment: Optional[str] = ""
    model_no: Optional[str] = ""
    complaint: str = ""
    inspection: Optional[str] = ""


@router.post("/repairs/ai-suggest")
async def ai_suggest(body: SuggestIn, user: dict = Depends(require("repairs", "add"))):
    if not (body.complaint or "").strip():
        raise HTTPException(400, "Write the complaint first so the suggestion has something to work with.")
    d = await defaults()
    products = await db.products.find({}, {"_id": 0, "name": 1, "sku": 1, "selling_price": 1,
                                           "category": 1}).to_list(200)
    q = {"status": {"$in": ["Completed", "Invoiced"]}}
    if body.model_no:
        q["$or"] = [{"model_no": {"$regex": body.model_no, "$options": "i"}},
                    {"equipment": {"$regex": body.equipment or body.model_no, "$options": "i"}}]
    past = await db.repair_jobs.find(q, {"_id": 0, "equipment": 1, "model_no": 1, "complaint": 1,
                                         "diagnosis": 1, "parts": 1, "labour": 1, "total": 1}) \
        .sort("created_at", -1).to_list(15)
    history = [{
        "equipment": p.get("equipment"), "model": p.get("model_no"), "complaint": p.get("complaint"),
        "diagnosis": p.get("diagnosis"),
        "parts": [x.get("name") for x in (p.get("parts") or [])],
        "labour": [{"description": x.get("description"), "hours": x.get("hours")}
                   for x in (p.get("labour") or [])],
        "total": p.get("total"),
    } for p in past]
    out = await ask_json(
        "You are a senior service engineer at an Indian drone, hard case and field equipment company. "
        "You reply with ONLY a JSON object, no prose and no markdown fences.",
        f"""Suggest the likely repair for this job.

Equipment: {body.equipment or 'not stated'}
Model: {body.model_no or 'not stated'}
Customer complaint: {body.complaint}
Inspection notes so far: {body.inspection or 'none yet'}

Our product / spare catalogue (use the exact "name" when a part matches):
{[{'name': p['name'], 'sku': p.get('sku'), 'price': p.get('selling_price'), 'category': p.get('category')} for p in products]}

Our own past completed repairs of similar equipment:
{history if history else 'no comparable history yet'}

Standard labour rate: Rs. {d['labour_rate']} per hour.

Reply exactly in this shape:
{{
  "likely_faults": ["short fault description", "..."],
  "diagnosis": "one short paragraph an engineer can paste into the estimate",
  "parts": [{{"name": "catalogue name or new part name", "qty": 1, "price": 0, "in_catalogue": true, "reason": ""}}],
  "labour": [{{"description": "", "hours": 1, "rate": {d['labour_rate']}}}],
  "estimated_total": 0,
  "turnaround_days": {d['turnaround_days']},
  "notes": "anything the engineer should check before quoting"
}}
Rules: never invent a catalogue price, set in_catalogue false and your best estimate when the part is
not in the list; keep at most 5 parts and 3 labour lines; be specific and practical.""",
        session=f"repair-suggest-{user['id']}")
    if not out:
        raise HTTPException(503, "The AI assistant is not available right now. Please fill the estimate manually.")
    out["history_used"] = len(history)
    return out
