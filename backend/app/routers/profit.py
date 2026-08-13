"""Invoice profitability: landed product cost, freight, direct expenses and employee cost,
all read from what the rest of the app already records."""
import datetime as dt
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..ai import ask_json
from ..db import db, next_number
from ..security import new_id, now_iso, require
from ..utils import clean, log

router = APIRouter(tags=["profitability"])

EXPENSE_CATEGORIES = [
    "Freight / courier", "Travel", "Accommodation", "Food & local conveyance",
    "Installation visit", "Repair visit", "Demo / training", "Drone shoot",
    "Outsourced work - drawing", "Outsourced work - foam cutting",
    "Outsourced work - designing", "Outsourced work - other",
    "Packing material", "Bank / payment charges", "Warranty provision",
    "Consumables", "Other direct cost",
]
COST_FIELDS = ["cogs", "freight", "expenses", "employee", "other"]


def money(v) -> float:
    return round(float(v or 0), 2)


async def conf() -> dict:
    s = await db.settings.find_one({"_id": "app"}, {"_id": 0, "profit": 1}) or {}
    p = s.get("profit") or {}
    def num(key, default):
        v = p.get(key)
        return float(v) if isinstance(v, (int, float)) else default

    return {
        "working_days": num("working_days", 26) or 26,
        "hours_per_day": num("hours_per_day", 8) or 8,
        "freight_basis": p.get("freight_basis") or "value",     # value | qty
        "revenue_basis": p.get("revenue_basis") or "net",       # net | gross
        "thin_margin_pct": num("thin_margin_pct", 15),
    }


# ---------------------------------------------------------------- landed cost
async def landed_costs(basis: str = "value") -> dict:
    """Weighted-average landed unit cost per product, built from actual receipts."""
    products = {p["id"]: p async for p in db.products.find({}, {"_id": 0})}
    pos = await db.purchase_orders.find({}, {"_id": 0, "number": 1, "items": 1}).to_list(500)
    po_price = {}
    for po in pos:
        for it in po.get("items") or []:
            key = (po.get("number"), it.get("product_id") or (it.get("name") or "").lower())
            po_price[key] = float(it.get("price") or 0)
    receipts = await db.goods_receipts.find({}, {"_id": 0}).to_list(500)
    charge_by_ref = {}
    for r in receipts:
        ref = r.get("supplier_invoice_no") or r.get("po_number") or ""
        charge = float(r.get("freight") or 0) + float(r.get("other_charges") or 0)
        if ref:
            charge_by_ref[ref] = charge_by_ref.get(ref, 0) + charge

    ins = await db.stock_moves.find({"direction": "in"}, {"_id": 0}).to_list(3000)
    by_ref = {}
    for m in ins:
        price = po_price.get((m.get("po_number"), m.get("product_id"))) \
            or po_price.get((m.get("po_number"), (m.get("product_name") or "").lower())) \
            or float((products.get(m.get("product_id")) or {}).get("purchase_cost") or 0)
        m["_price"] = price
        by_ref.setdefault(m.get("reference") or "", []).append(m)

    agg = {}
    for ref, moves in by_ref.items():
        charge = charge_by_ref.get(ref, 0)
        weight_total = sum((float(x["qty"]) * x["_price"]) if basis == "value" else float(x["qty"])
                           for x in moves) or 1
        for m in moves:
            w = (float(m["qty"]) * m["_price"]) if basis == "value" else float(m["qty"])
            share = charge * w / weight_total
            a = agg.setdefault(m["product_id"], {"qty": 0, "cost": 0, "freight": 0, "receipts": []})
            a["qty"] += float(m["qty"])
            a["cost"] += float(m["qty"]) * m["_price"]
            a["freight"] += share
            a["receipts"].append({"date": (m.get("created_at") or "")[:10], "qty": m["qty"],
                                  "rate": money(m["_price"]), "reference": ref,
                                  "freight_share": money(share)})

    out = {}
    for pid, p in products.items():
        a = agg.get(pid)
        if a and a["qty"] > 0:
            base = a["cost"] / a["qty"]
            fr = a["freight"] / a["qty"]
            out[pid] = {"name": p.get("name"), "unit_cost": money(base + fr), "base_cost": money(base),
                        "freight_per_unit": money(fr), "source": "weighted average of receipts",
                        "received_qty": a["qty"], "receipts": a["receipts"][-6:]}
        else:
            out[pid] = {"name": p.get("name"), "unit_cost": money(p.get("purchase_cost")),
                        "base_cost": money(p.get("purchase_cost")), "freight_per_unit": 0,
                        "source": "product purchase cost (no receipt history)",
                        "received_qty": 0, "receipts": []}
    return out


def match_product(costs: dict, item: dict) -> Optional[str]:
    pid = item.get("product_id")
    if pid and pid in costs:
        return pid
    name = (item.get("name") or "").strip().lower()
    for k, v in costs.items():
        if (v.get("name") or "").strip().lower() == name:
            return k
    return None


# ---------------------------------------------------------------- the engine
async def build(date_from: str, date_to: str, user: dict) -> dict:
    cfg = await conf()
    costs = await landed_costs(cfg["freight_basis"])
    inv_filter = {"date": {"$gte": date_from, "$lte": date_to}}
    if user.get("role") not in ("admin", "accountant"):
        inv_filter["$or"] = [{"created_by": user["id"]}, {"assigned_to": user["id"]}]
    invoices = await db.invoices.find(inv_filter, {"_id": 0}).sort("date", 1).to_list(1000)
    if not invoices:
        return {"config": cfg, "rows": [], "costs": costs}

    numbers = [i["number"] for i in invoices]
    outs = await db.stock_moves.find({"direction": "out", "reference": {"$in": numbers}},
                                     {"_id": 0}).to_list(3000)
    moves_by_inv = {}
    for m in outs:
        moves_by_inv.setdefault(m["reference"], []).append(m)

    # customer / month buckets so shared costs follow invoice value
    buckets = {}
    for i in invoices:
        key = ((i.get("customer_name") or "").strip().lower(), (i.get("date") or "")[:7])
        b = buckets.setdefault(key, {"total": 0, "ids": []})
        net = money(i.get("subtotal", 0)) + money(i.get("charges_total", 0)) - money(i.get("discount", 0))
        b["total"] += max(0.0, net)
        b["ids"].append(i["id"])

    users = {u["id"]: u async for u in db.users.find({}, {"_id": 0, "id": 1, "name": 1,
                                                          "monthly_salary": 1, "role": 1})}
    months = sorted({(i.get("date") or "")[:7] for i in invoices})
    month_from, month_to = (months[0] + "-01"), (months[-1] + "-31")

    # ---- direct engagement days per (user, customer, month)
    engage = {}

    def add_engage(uid, customer, month, days, label, ref):
        u = users.get(uid) or {}
        rate = float(u.get("monthly_salary") or 0) / (cfg["working_days"] or 26)
        if rate <= 0 or days <= 0:
            return
        e = engage.setdefault((uid, (customer or "").strip().lower(), month),
                              {"user": u.get("name"), "days": 0, "cost": 0, "items": []})
        e["days"] += days
        e["cost"] += rate * days
        e["items"].append({"what": label, "ref": ref, "days": round(days, 2),
                           "day_rate": money(rate), "cost": money(rate * days)})

    demos = await db.demos.find({"status": {"$in": ["Completed", "Feedback Received"]},
                                 "start_date": {"$gte": month_from, "$lte": month_to}},
                                {"_id": 0}).to_list(500)
    for d in demos:
        month = (d.get("start_date") or d.get("proposed_start") or "")[:7]
        days = float(d.get("actual_days") or d.get("days") or 0)
        for uid in d.get("assigned_to_ids") or []:
            add_engage(uid, d.get("customer_name"), month, days,
                       f"{d.get('kind', 'Demo')} at customer site", d.get("number"))

    repairs = await db.repair_jobs.find({"status": {"$in": ["Completed", "Invoiced"]}},
                                        {"_id": 0}).to_list(500)
    for r in repairs:
        month = (r.get("repair_completed_at") or r.get("created_at") or "")[:7]
        hours = sum(float(l.get("hours") or 0) for l in (r.get("labour") or []))
        add_engage(r.get("engineer_id"), r.get("customer_name"), month,
                   hours / (cfg["hours_per_day"] or 8), "Repair work", r.get("number"))

    jobs = await db.processing_jobs.find({}, {"_id": 0, "number": 1, "project_name": 1,
                                             "customer_name": 1, "engineer_id": 1,
                                             "active_seconds": 1, "delivered_at": 1,
                                             "created_at": 1, "service_type": 1,
                                             "rework_count": 1}).to_list(1000)
    for j in jobs:
        month = (j.get("delivered_at") or j.get("created_at") or "")[:7]
        hours = float(j.get("active_seconds") or 0) / 3600
        add_engage(j.get("engineer_id"), j.get("customer_name"), month,
                   hours / (cfg["hours_per_day"] or 8),
                   f"{j.get('service_type')} processing", j.get("number"))

    # ---- residual salary spread over the invoices each person raised that month
    raised = {}
    for i in invoices:
        raised.setdefault((i.get("created_by"), (i.get("date") or "")[:7]), []).append(i["id"])
    residual = {}
    for (uid, month), ids in raised.items():
        u = users.get(uid) or {}
        salary = float(u.get("monthly_salary") or 0)
        if salary <= 0:
            continue
        used = sum(v["cost"] for (u2, _c, m2), v in engage.items() if u2 == uid and m2 == month)
        left = max(0.0, salary - used)
        residual[(uid, month)] = {"name": u.get("name"), "salary": money(salary),
                                  "engaged_cost": money(used), "spread": money(left),
                                  "invoices": len(ids), "per_invoice": money(left / len(ids))}

    # ---- expenses
    manual = await db.direct_expenses.find({"date": {"$gte": month_from, "$lte": month_to}},
                                           {"_id": 0}).to_list(2000)
    demo_exp = await db.demo_expenses.find({"status": "Approved",
                                            "date": {"$gte": month_from, "$lte": month_to}},
                                           {"_id": 0}).to_list(2000)
    expense_pool = []
    for e in manual:
        expense_pool.append({"source": "manual", "id": e["id"], "number": e.get("number"),
                             "category": e.get("category"),
                             "amount": money(e.get("amount")) + money(e.get("tax")),
                             "date": e.get("date"), "note": e.get("description") or e.get("vendor") or "",
                             "invoice_id": e.get("invoice_id") or "",
                             "customer": (e.get("customer_name") or "").strip().lower(),
                             "is_freight": (e.get("category") or "").startswith("Freight")})
    for e in demo_exp:
        expense_pool.append({"source": f"demo {e.get('demo_number')}", "id": e["id"],
                             "number": e.get("number"), "category": e.get("category"),
                             "amount": money(e.get("amount")) + money(e.get("tax")),
                             "date": e.get("date"), "note": e.get("description") or "",
                             "invoice_id": "",
                             "customer": (e.get("customer_name") or "").strip().lower(),
                             "is_freight": (e.get("category") or "").lower().startswith("freight")})

    overrides = {o["invoice_id"]: o async for o in db.profit_overrides.find({}, {"_id": 0})}

    rows = []
    for i in invoices:
        net = max(0.0, money(i.get("subtotal", 0)) + money(i.get("charges_total", 0))
                  - money(i.get("discount", 0)))
        revenue = net if cfg["revenue_basis"] == "net" else money(i.get("total"))
        month = (i.get("date") or "")[:7]
        ckey = (i.get("customer_name") or "").strip().lower()
        bucket = buckets.get((ckey, month)) or {"total": revenue or 1}
        share = (net / bucket["total"]) if bucket["total"] > 0 else 1.0

        # cost of goods
        cogs, cogs_lines = 0.0, []
        used_moves = moves_by_inv.get(i["number"]) or []
        if used_moves:
            for m in used_moves:
                c = costs.get(m.get("product_id")) or {"unit_cost": 0, "source": "unknown product"}
                amount = float(m.get("qty") or 0) * c["unit_cost"]
                cogs += amount
                cogs_lines.append({"product": m.get("product_name"), "qty": m.get("qty"),
                                   "unit_cost": c["unit_cost"], "amount": money(amount),
                                   "base_cost": c.get("base_cost", 0),
                                   "freight_per_unit": c.get("freight_per_unit", 0),
                                   "freight_in_cost": money(float(m.get("qty") or 0) * c.get("freight_per_unit", 0)),
                                   "receipts": c.get("receipts") or [],
                                   "basis": f"stock issued \u00b7 {c['source']}"})
        else:
            for it in i.get("items") or []:
                pid = match_product(costs, it)
                c = costs.get(pid) if pid else None
                if not c:
                    cogs_lines.append({"product": it.get("name"), "qty": it.get("qty"),
                                       "unit_cost": 0, "amount": 0, "freight_in_cost": 0,
                                       "basis": "no cost on record - service or unlisted item"})
                    continue
                amount = float(it.get("qty") or 0) * c["unit_cost"]
                cogs += amount
                cogs_lines.append({"product": it.get("name"), "qty": it.get("qty"),
                                   "unit_cost": c["unit_cost"], "amount": money(amount),
                                   "base_cost": c.get("base_cost", 0),
                                   "freight_per_unit": c.get("freight_per_unit", 0),
                                   "freight_in_cost": money(float(it.get("qty") or 0) * c.get("freight_per_unit", 0)),
                                   "receipts": c.get("receipts") or [],
                                   "basis": f"invoice line \u00b7 {c['source']}"})
        freight_in_cogs = sum(l["freight_in_cost"] for l in cogs_lines)
        cogs_ex_freight = money(cogs - freight_in_cogs)

        # expenses attributable to this invoice
        exp_lines, freight_extra, other_exp = [], 0.0, 0.0
        for e in expense_pool:
            if e["invoice_id"] == i["id"]:
                part, how = e["amount"], "booked directly on this invoice"
            elif not e["invoice_id"] and e["customer"] and e["customer"] == ckey and e["date"][:7] == month:
                part, how = e["amount"] * share, f"customer cost shared by invoice value ({round(share * 100)}%)"
            else:
                continue
            if part <= 0:
                continue
            exp_lines.append({**{k: e[k] for k in ("source", "number", "category", "date", "note")},
                              "full_amount": e["amount"], "charged": money(part), "how": how})
            if e["is_freight"]:
                freight_extra += part
            else:
                other_exp += part

        # employee cost
        emp_lines, employee = [], 0.0
        for (uid, cust, m2), v in engage.items():
            if cust != ckey or m2 != month:
                continue
            part = v["cost"] * share
            if part <= 0:
                continue
            employee += part
            emp_lines.append({"who": v["user"], "days": round(v["days"], 2),
                              "charged": money(part), "full_cost": money(v["cost"]),
                              "how": f"days spent for this customer, shared by invoice value ({round(share * 100)}%)",
                              "items": v["items"]})
        res = residual.get((i.get("created_by"), month))
        if res and res["per_invoice"] > 0:
            employee += res["per_invoice"]
            emp_lines.append({"who": res["name"], "days": 0, "charged": res["per_invoice"],
                              "full_cost": res["salary"],
                              "how": (f"salary left after {money(res['engaged_cost'])} of customer work, "
                                      f"divided across {res['invoices']} invoice(s) raised in {month}"),
                              "items": []})

        # what the billed charges actually cost us, if the user filled that in
        charge_cost, charge_freight = 0.0, 0.0
        for c in i.get("charges") or []:
            amount = money(c.get("cost_amount"))
            if amount <= 0:
                continue
            is_freight = (c.get("name") or "").lower().startswith("freight")
            exp_lines.append({"source": "invoice charge", "number": i["number"],
                              "category": c.get("name"), "date": i.get("date"),
                              "note": c.get("remarks") or "what this billed charge costs us",
                              "full_amount": amount, "charged": amount,
                              "how": "actual cost entered against the charge on this invoice"})
            if is_freight:
                charge_freight += amount
            else:
                charge_cost += amount

        base = {"cogs": money(cogs_ex_freight),
                "freight": money(freight_in_cogs + freight_extra + charge_freight),
                "expenses": money(other_exp), "employee": money(employee),
                "other": money(charge_cost)}
        ov = overrides.get(i["id"]) or {}
        applied = dict(base)
        for f in COST_FIELDS:
            if f in (ov.get("fields") or {}):
                applied[f] = money(ov["fields"][f])
        total_cost = money(sum(applied.values()))
        profit = money(revenue - total_cost)
        rows.append({
            "invoice_id": i["id"], "number": i["number"], "date": i.get("date"),
            "month": month, "customer_name": i.get("customer_name"),
            "lead_id": i.get("lead_id") or "", "status": i.get("status"),
            "salesperson": (users.get(i.get("assigned_to")) or users.get(i.get("created_by")) or {}).get("name")
            or i.get("created_by_name"),
            "salesperson_id": i.get("assigned_to") or i.get("created_by"),
            "revenue": money(revenue), "gross_total": money(i.get("total")),
            "tax": money(i.get("tax_total")),
            **applied, "total_cost": total_cost, "profit": profit,
            "gross_profit": money(revenue - applied["cogs"] - applied["freight"]),
            "margin": round(100 * profit / revenue, 1) if revenue > 0 else 0,
            "share_of_customer_month": round(share, 4),
            "base": base, "overridden": [f for f in COST_FIELDS if f in (ov.get("fields") or {})],
            "trail": {"cogs": cogs_lines, "expenses": exp_lines, "employee": emp_lines},
            "items": i.get("items") or [],
            "history": ov.get("history") or [],
        })
    return {"config": cfg, "rows": rows, "costs": costs, "jobs": jobs}


def period(date_from: Optional[str], date_to: Optional[str], month: Optional[str]):
    if month:
        y, m = int(month[:4]), int(month[5:7])
        last = (dt.date(y + (m == 12), (m % 12) + 1, 1) - dt.timedelta(days=1))
        return f"{month}-01", last.isoformat()
    today = dt.date.today()
    return (date_from or today.replace(day=1).isoformat()), (date_to or today.isoformat())


# ---------------------------------------------------------------- endpoints
@router.get("/profit/meta")
async def meta(user: dict = Depends(require("profitability", "view"))):
    return {"categories": EXPENSE_CATEGORIES, "config": await conf(), "fields": COST_FIELDS}


class ConfigIn(BaseModel):
    working_days: float = Field(default=26, ge=1, le=31)
    hours_per_day: float = Field(default=8, ge=1, le=24)
    freight_basis: Literal["value", "qty"] = "value"
    revenue_basis: Literal["net", "gross"] = "net"
    thin_margin_pct: float = Field(default=15, ge=0, le=100)


@router.post("/profit/config")
async def save_config(body: ConfigIn, user: dict = Depends(require("settings", "edit"))):
    await db.settings.update_one({"_id": "app"}, {"$set": {"profit": body.model_dump()}})
    await log(user, "update", "profitability", "Updated profitability settings", "")
    return await conf()


@router.get("/profit/invoices")
async def invoice_profit(user: dict = Depends(require("profitability", "view")),
                         date_from: Optional[str] = None, date_to: Optional[str] = None,
                         month: Optional[str] = None):
    a, b = period(date_from, date_to, month)
    data = await build(a, b, user)
    return {"period": {"from": a, "to": b}, "config": data["config"],
            "rows": [{k: v for k, v in r.items() if k not in ("trail", "items", "history")}
                     for r in data["rows"]]}


@router.get("/profit/invoice/{invoice_id}")
async def invoice_trail(invoice_id: str, user: dict = Depends(require("profitability", "view"))):
    inv = await db.invoices.find_one({"id": invoice_id}, {"_id": 0, "date": 1})
    if not inv:
        raise HTTPException(404, "Invoice not found.")
    month = (inv.get("date") or "")[:7]
    a, b = period(None, None, month)
    data = await build(a, b, user)
    row = next((r for r in data["rows"] if r["invoice_id"] == invoice_id), None)
    if not row:
        raise HTTPException(404, "This invoice is not in your view.")
    return row


class OverrideIn(BaseModel):
    field: str
    value: float = Field(ge=0)
    reason: str


@router.post("/profit/invoice/{invoice_id}/override")
async def override(invoice_id: str, body: OverrideIn,
                   user: dict = Depends(require("profitability", "edit"))):
    if body.field not in COST_FIELDS:
        raise HTTPException(400, "That cost cannot be corrected.")
    if not body.reason.strip():
        raise HTTPException(400, "Please say why you are correcting this figure.")
    inv = await db.invoices.find_one({"id": invoice_id}, {"_id": 0, "number": 1, "date": 1})
    if not inv:
        raise HTTPException(404, "Invoice not found.")
    a, b = period(None, None, (inv.get("date") or "")[:7])
    data = await build(a, b, user)
    row = next((r for r in data["rows"] if r["invoice_id"] == invoice_id), None)
    before = (row or {}).get(body.field, 0)
    await db.profit_overrides.update_one({"invoice_id": invoice_id}, {
        "$set": {f"fields.{body.field}": money(body.value), "invoice_number": inv.get("number"),
                 "updated_at": now_iso()},
        "$push": {"history": {"field": body.field, "from": money(before), "to": money(body.value),
                              "calculated": money((row or {}).get("base", {}).get(body.field, 0)),
                              "reason": body.reason, "by": user["name"], "at": now_iso()}},
        "$setOnInsert": {"id": new_id(), "created_at": now_iso()},
    }, upsert=True)
    await log(user, "update", "profitability",
              f"Corrected {body.field} on {inv.get('number')} to {money(body.value)}", inv.get("number"))
    return await invoice_trail(invoice_id, user)


@router.delete("/profit/invoice/{invoice_id}/override/{field}")
async def clear_override(invoice_id: str, field: str,
                         user: dict = Depends(require("profitability", "edit"))):
    inv = await db.invoices.find_one({"id": invoice_id}, {"_id": 0, "date": 1})
    if not inv:
        raise HTTPException(404, "Invoice not found.")
    row = next((r for r in (await build(*period(None, None, (inv.get("date") or "")[:7]), user))["rows"]
                if r["invoice_id"] == invoice_id), None)
    calculated = money((row or {}).get("base", {}).get(field, 0))
    await db.profit_overrides.update_one({"invoice_id": invoice_id}, {
        "$unset": {f"fields.{field}": ""},
        "$push": {"history": {"field": field, "from": money((row or {}).get(field, 0)),
                              "to": calculated, "calculated": calculated,
                              "reason": "Correction removed - back to the calculated figure",
                              "by": user["name"], "at": now_iso()}}})
    return await invoice_trail(invoice_id, user)


@router.get("/profit/dashboard")
async def dashboard(user: dict = Depends(require("profitability", "view")),
                    date_from: Optional[str] = None, date_to: Optional[str] = None,
                    month: Optional[str] = None):
    a, b = period(date_from, date_to, month)
    data = await build(a, b, user)
    rows, cfg = data["rows"], data["config"]

    def blank(name):
        return {"name": name, "invoices": 0, "revenue": 0, "cogs": 0, "freight": 0,
                "expenses": 0, "employee": 0, "cost": 0, "profit": 0}

    def bump(b2, r):
        b2["invoices"] += 1
        for f in ("revenue", "cogs", "freight", "expenses", "employee", "profit"):
            b2[f] = money(b2[f] + r[f])
        b2["cost"] = money(b2["cost"] + r["total_cost"])
        b2["margin"] = round(100 * b2["profit"] / b2["revenue"], 1) if b2["revenue"] > 0 else 0
        return b2

    customers, people, sales, months, products = {}, {}, {}, {}, {}
    for r in rows:
        bump(customers.setdefault(r["customer_name"] or "-", blank(r["customer_name"] or "-")), r)
        bump(sales.setdefault(r["salesperson"] or "-", blank(r["salesperson"] or "-")), r)
        bump(months.setdefault(r["month"], blank(r["month"])), r)
        for e in r["trail"]["employee"]:
            p = people.setdefault(e["who"] or "-", {"name": e["who"] or "-", "cost": 0,
                                                    "days": 0, "invoices": 0})
            p["cost"] = money(p["cost"] + e["charged"])
            p["days"] = round(p["days"] + (e["days"] or 0), 2)
            p["invoices"] += 1
        for line in r["trail"]["cogs"]:
            pr = products.setdefault(line["product"] or "-", {"name": line["product"] or "-",
                                                              "qty": 0, "revenue": 0, "cost": 0})
            pr["qty"] = round(pr["qty"] + float(line.get("qty") or 0), 2)
            pr["cost"] = money(pr["cost"] + line["amount"])
        for it in r["items"]:
            pr = products.setdefault(it.get("name") or "-", {"name": it.get("name") or "-",
                                                             "qty": 0, "revenue": 0, "cost": 0})
            pr["revenue"] = money(pr["revenue"] + float(it.get("qty") or 0) * float(it.get("price") or 0))
    for pr in products.values():
        pr["profit"] = money(pr["revenue"] - pr["cost"])
        pr["margin"] = round(100 * pr["profit"] / pr["revenue"], 1) if pr["revenue"] > 0 else 0

    projects = []
    service_refs = []
    for j in data.get("jobs") or []:
        service_refs.append({"number": j.get("number"), "name": f"{j.get('number')} \u00b7 {j.get('project_name')}",
                             "customer_name": j.get("customer_name"), "kind": j.get("service_type"),
                             "hours": round(float(j.get("active_seconds") or 0) / 3600, 2),
                             "rework": j.get("rework_count") or 0})
    for r0 in await db.repair_jobs.find({"status": {"$in": ["Completed", "Invoiced"]}},
                                        {"_id": 0, "number": 1, "customer_name": 1, "equipment": 1,
                                         "labour": 1}).to_list(300):
        service_refs.append({"number": r0.get("number"),
                             "name": f"{r0.get('number')} \u00b7 {r0.get('equipment') or 'Repair'}",
                             "customer_name": r0.get("customer_name"), "kind": "Repair",
                             "hours": round(sum(float(l.get("hours") or 0) for l in (r0.get("labour") or [])), 2),
                             "rework": 0})
    for j in service_refs:
        cust = (j.get("customer_name") or "").strip().lower()
        linked = [r for r in rows if (r["customer_name"] or "").strip().lower() == cust]
        emp = 0.0
        for r in linked:
            emp += sum(e["charged"] for e in r["trail"]["employee"]
                       if any(str(i.get("ref")) == j.get("number") for i in (e.get("items") or [])))
        projects.append({"name": j["name"], "customer_name": j.get("customer_name"),
                         "service_type": j.get("kind"), "hours": j.get("hours"),
                         "rework": j.get("rework"), "employee_cost": money(emp),
                         "linked_revenue": money(sum(r["revenue"] for r in linked))})

    totals = blank("Total")
    for r in rows:
        bump(totals, r)
    loss = sorted([r for r in rows if r["profit"] < 0], key=lambda x: x["profit"])
    thin = [r for r in rows if r["profit"] >= 0 and r["margin"] < cfg["thin_margin_pct"]]
    return {
        "period": {"from": a, "to": b}, "config": cfg,
        "totals": {**totals, "gross_profit": money(sum(r["gross_profit"] for r in rows))},
        "customers": sorted(customers.values(), key=lambda x: -x["profit"]),
        "products": sorted(products.values(), key=lambda x: -x["profit"]),
        "employees": sorted(people.values(), key=lambda x: -x["cost"]),
        "salespeople": sorted(sales.values(), key=lambda x: -x["profit"]),
        "months": sorted(months.values(), key=lambda x: x["name"]),
        "projects": sorted(projects, key=lambda x: -x["employee_cost"]),
        "best_invoices": sorted(rows, key=lambda x: -x["profit"])[:5],
        "loss_invoices": loss[:8], "thin_margin": thin[:8],
        "invoice_count": len(rows),
    }


@router.get("/profit/insights")
async def insights(user: dict = Depends(require("profitability", "view")),
                   month: Optional[str] = None, refresh: bool = False):
    wide = user.get("role") in ("admin", "accountant")
    key = f"profit-{month or 'current'}-{'all' if wide else user['id']}"
    cached = await db.ai_insights.find_one({"_id": key}, {"_id": 0})
    if cached and not refresh:
        return cached
    d = await dashboard(user, None, None, month)
    slim = [{"number": r["number"], "customer": r["customer_name"], "revenue": r["revenue"],
             "cogs": r["cogs"], "freight": r["freight"], "expenses": r["expenses"],
             "employee": r["employee"], "profit": r["profit"], "margin": r["margin"],
             "missing_cost_lines": [l["product"] for l in r["trail"]["cogs"] if l["amount"] == 0],
             "expense_count": len(r["trail"]["expenses"]),
             "employee_lines": len(r["trail"]["employee"])}
            for r in (await build(*period(None, None, month), user))["rows"]]
    out = await ask_json(
        "You are a cost accountant for an Indian drone and equipment company. Reply with ONLY a JSON "
        "object, no prose and no markdown fences. Amounts are INR.",
        f"""Review this invoice profitability data and flag what looks wrong.

Totals: {d['totals']}
Per invoice: {slim}
Per customer: {d['customers'][:10]}
Per product: {d['products'][:10]}
Employee cost charged: {d['employees'][:10]}
Loss making: {[r['number'] for r in d['loss_invoices']]}
Thin margin (below {d['config']['thin_margin_pct']}%): {[r['number'] for r in d['thin_margin']]}

Reply exactly in this shape:
{{
  "headline": "one sentence on overall profitability",
  "missing_costs": [{{"invoice": "INV-0001", "issue": "", "suggestion": ""}}],
  "abnormal_expenses": [{{"invoice": "INV-0001", "issue": "", "suggestion": ""}}],
  "low_margins": [{{"invoice": "INV-0001", "issue": "", "suggestion": ""}}],
  "allocation_doubts": [{{"invoice": "INV-0001", "issue": "", "suggestion": ""}}],
  "actions": ["2 to 4 practical next steps"]
}}
Rules: only mention an invoice that appears in the data; an invoice with zero freight, zero
employee cost or a cost line with no cost on record is very likely a missing cost; keep every
issue to one short sentence.""",
        session=f"profit-insights-{user['id']}")
    if not out:
        raise HTTPException(503, "The AI reviewer is not available right now. The figures above are live.")
    out["generated_at"] = now_iso()
    out["month"] = month or (dt.date.today().isoformat()[:7])
    await db.ai_insights.update_one({"_id": key}, {"$set": out}, upsert=True)
    return out


# ---------------------------------------------------------------- direct expenses
class ExpenseIn(BaseModel):
    date: str
    category: str
    amount: float = Field(ge=0)
    tax: float = 0
    customer_name: Optional[str] = ""
    lead_id: Optional[str] = ""
    invoice_id: Optional[str] = ""
    vendor: Optional[str] = ""
    description: Optional[str] = ""
    reference: Optional[str] = ""


@router.get("/profit/expenses")
async def list_expenses(user: dict = Depends(require("profitability", "view")),
                        date_from: Optional[str] = None, date_to: Optional[str] = None,
                        customer: Optional[str] = None):
    f = {}
    if date_from or date_to:
        f["date"] = {k: v for k, v in (("$gte", date_from), ("$lte", date_to)) if v}
    if customer:
        f["customer_name"] = {"$regex": customer, "$options": "i"}
    rows = await db.direct_expenses.find(f, {"_id": 0}).sort("date", -1).to_list(500)
    inv = {i["id"]: i["number"] async for i in db.invoices.find({}, {"_id": 0, "id": 1, "number": 1})}
    if user.get("role") not in ("admin", "accountant"):
        mine = await db.invoices.find({"$or": [{"created_by": user["id"]}, {"assigned_to": user["id"]}]},
                                      {"_id": 0, "id": 1, "customer_name": 1}).to_list(1000)
        my_ids = {i["id"] for i in mine}
        my_customers = {(i.get("customer_name") or "").strip().lower() for i in mine}
        rows = [r for r in rows if (r.get("invoice_id") in my_ids)
                or (not r.get("invoice_id")
                    and (r.get("customer_name") or "").strip().lower() in my_customers)]
    for r in rows:
        r["invoice_number"] = inv.get(r.get("invoice_id") or "", "")
    return rows


@router.post("/profit/expenses")
async def add_expense(body: ExpenseIn, user: dict = Depends(require("profitability", "edit"))):
    if body.amount <= 0:
        raise HTTPException(400, "Enter the amount.")
    doc = body.model_dump()
    if body.invoice_id and not body.customer_name:
        i = await db.invoices.find_one({"id": body.invoice_id}, {"_id": 0, "customer_name": 1})
        doc["customer_name"] = (i or {}).get("customer_name", "")
    doc.update({"id": new_id(), "number": await next_number("direct_expense"),
                "amount": money(body.amount), "tax": money(body.tax),
                "created_by": user["id"], "created_by_name": user["name"],
                "created_at": now_iso(), "updated_at": now_iso()})
    await db.direct_expenses.insert_one(dict(doc))
    await log(user, "create", "profitability",
              f"Added {doc['category']} cost of {doc['amount']}", doc["number"])
    return clean(doc)


@router.patch("/profit/expenses/{eid}")
async def edit_expense(eid: str, body: ExpenseIn,
                       user: dict = Depends(require("profitability", "edit"))):
    old = await db.direct_expenses.find_one({"id": eid}, {"_id": 0})
    if not old:
        raise HTTPException(404, "Expense not found.")
    upd = body.model_dump()
    upd.update({"amount": money(body.amount), "tax": money(body.tax), "updated_at": now_iso()})
    await db.direct_expenses.update_one({"id": eid}, {"$set": upd})
    await log(user, "update", "profitability", f"Updated cost {old.get('number')}", old.get("number"))
    return await db.direct_expenses.find_one({"id": eid}, {"_id": 0})


@router.delete("/profit/expenses/{eid}")
async def delete_expense(eid: str, user: dict = Depends(require("profitability", "delete"))):
    old = await db.direct_expenses.find_one({"id": eid}, {"_id": 0, "number": 1})
    if not old:
        raise HTTPException(404, "Expense not found.")
    await db.direct_expenses.delete_one({"id": eid})
    await log(user, "delete", "profitability", f"Deleted cost {old.get('number')}", old.get("number"))
    return {"ok": True}


class SalaryIn(BaseModel):
    salaries: dict


@router.get("/profit/salaries")
async def salaries(user: dict = Depends(require("staff", "view"))):
    users = await db.users.find({"active": True}, {"_id": 0, "id": 1, "name": 1, "role": 1,
                                                  "designation": 1, "monthly_salary": 1}).to_list(200)
    return users


@router.post("/profit/salaries")
async def save_salaries(body: SalaryIn, user: dict = Depends(require("staff", "edit"))):
    for uid, amount in (body.salaries or {}).items():
        await db.users.update_one({"id": uid}, {"$set": {"monthly_salary": money(amount)}})
    await log(user, "update", "staff", "Updated monthly salaries", "")
    return await salaries(user)
