"""Iteration 11 regression coverage for Invoice Profitability and Cost Analysis fixes."""
import datetime as dt
import math
import re
from pathlib import Path

import pytest
import requests
from dotenv import dotenv_values
from pymongo import MongoClient

FRONTEND_ENV = dotenv_values("/app/frontend/.env")
BACKEND_ENV = dotenv_values("/app/backend/.env")
BASE_URL = (FRONTEND_ENV.get("REACT_APP_BACKEND_URL") or "").rstrip("/")
API = f"{BASE_URL}/api"
MARKER = "TEST_T1_PROFIT"


def read_credentials():
    path = Path("/app/memory/test_credentials.md")
    if not path.exists():
        pytest.skip("Missing /app/memory/test_credentials.md")
    text = path.read_text(encoding="utf-8")
    rows = re.findall(
        r"\|\s*(Admin|Accountant|Sales|Telecaller|Service Engineer)\s*\|\s*([^|\s]+)\s*\|\s*([^|\s]+)\s*\|",
        text,
    )
    found = {}
    for role, email, password in rows:
        found.setdefault(role.lower().replace(" ", "_"), (email, password))
    required = {"admin", "accountant", "sales", "telecaller", "service_engineer"}
    if not required.issubset(found):
        pytest.skip("Required profitability role credentials are absent")
    return found


@pytest.fixture(scope="session")
def ctx():
    if not BASE_URL:
        pytest.fail("REACT_APP_BACKEND_URL is missing")
    mongo_url, db_name = BACKEND_ENV.get("MONGO_URL"), BACKEND_ENV.get("DB_NAME")
    if not mongo_url or not db_name:
        pytest.fail("Mongo cleanup configuration is missing")
    mongo = MongoClient(mongo_url)
    db = mongo[db_name]
    session = requests.Session()
    session.headers.update({"Content-Type": "application/json", "X-App-Origin": BASE_URL})
    tokens, users, permissions = {}, {}, {}
    for role, (email, password) in read_credentials().items():
        response = session.post(f"{API}/auth/login", json={"email": email, "password": password}, timeout=30)
        if response.status_code != 200:
            pytest.fail(f"{role} login failed: {response.status_code} {response.text[:300]}")
        data = response.json()
        assert isinstance(data.get("token"), str) and data["token"]
        tokens[role], users[role], permissions[role] = data["token"], data["user"], data["permissions"]

    settings = db.settings.find_one({"_id": "app"}) or {}
    touched_users = [users["admin"]["id"]]
    counter_keys = ["purchase_order", "invoice", "stock", "grn", "direct_expense", "demo", "expense"]
    state = {
        "session": session,
        "db": db,
        "tokens": tokens,
        "users": users,
        "permissions": permissions,
        "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "invoice_ids": [],
        "po_ids": [],
        "expense_ids": [],
        "demo_ids": [],
        "demo_expense_ids": [],
        "processing_job_ids": [],
        "repair_job_ids": [],
        "product_ids": [],
        "inventory_backups": {},
        "override_backups": {},
        "counter_backup": {key: db.counters.find_one({"_id": key}) for key in counter_keys},
        "profit_config_exists": "profit" in settings,
        "profit_config_backup": settings.get("profit"),
        "salary_backup": {
            uid: (db.users.find_one({"id": uid}) or {}).get("monthly_salary") for uid in touched_users
        },
        "insight_backups": {},
        "baseline": {
            "invoices": db.invoices.count_documents({}),
            "direct_expenses": db.direct_expenses.count_documents({}),
            "overrides": db.profit_overrides.count_documents({}),
            "goods_receipts": db.goods_receipts.count_documents({}),
        },
    }
    yield state

    # Cleanup all API-created profitability data and restore shared stock/config/counters.
    invoice_rows = list(db.invoices.find({"id": {"$in": state["invoice_ids"]}}, {"number": 1}))
    invoice_numbers = [x.get("number", "") for x in invoice_rows]
    po_rows = list(db.purchase_orders.find({"id": {"$in": state["po_ids"]}}, {"number": 1}))
    po_numbers = [x.get("number", "") for x in po_rows]
    demo_rows = list(db.demos.find({"id": {"$in": state["demo_ids"]}}, {"number": 1}))
    demo_numbers = [x.get("number", "") for x in demo_rows]
    refs = [x for x in invoice_numbers + po_numbers + demo_numbers if x]

    db.stock_moves.delete_many({"$or": [
        {"invoice_id": {"$in": state["invoice_ids"]}},
        {"reference": {"$in": invoice_numbers + [f"{MARKER}-BILL"]}},
        {"po_number": {"$in": po_numbers}},
    ]})
    db.goods_receipts.delete_many({"po_id": {"$in": state["po_ids"]}})
    db.direct_expenses.delete_many({"id": {"$in": state["expense_ids"]}})
    db.demo_expenses.delete_many({"id": {"$in": state["demo_expense_ids"]}})
    db.demo_bills.delete_many({"demo_id": {"$in": state["demo_ids"]}})
    db.followups.delete_many({"source_demo": {"$in": demo_numbers}})
    db.email_outbox.delete_many({"$or": [
        {"meta.demo_id": {"$in": state["demo_ids"]}}, {"meta.number": {"$in": refs}}
    ]})
    db.demos.delete_many({"id": {"$in": state["demo_ids"]}})
    db.processing_jobs.delete_many({"id": {"$in": state["processing_job_ids"]}})
    db.repair_jobs.delete_many({"id": {"$in": state["repair_job_ids"]}})
    db.invoices.delete_many({"id": {"$in": state["invoice_ids"]}})
    db.purchase_orders.delete_many({"id": {"$in": state["po_ids"]}})
    db.inventory.delete_many({"product_id": {"$in": state["product_ids"]}})
    db.products.delete_many({"id": {"$in": state["product_ids"]}})
    for invoice_id, backup in state["override_backups"].items():
        if backup is None:
            db.profit_overrides.delete_one({"invoice_id": invoice_id})
        else:
            db.profit_overrides.replace_one({"invoice_id": invoice_id}, backup, upsert=True)
    for product_id, backup in state["inventory_backups"].items():
        db.inventory.replace_one({"product_id": product_id}, backup, upsert=True)
    for uid, salary in state["salary_backup"].items():
        if salary is None:
            db.users.update_one({"id": uid}, {"$unset": {"monthly_salary": ""}})
        else:
            db.users.update_one({"id": uid}, {"$set": {"monthly_salary": salary}})
    if state["profit_config_exists"]:
        db.settings.update_one({"_id": "app"}, {"$set": {"profit": state["profit_config_backup"]}})
    else:
        db.settings.update_one({"_id": "app"}, {"$unset": {"profit": ""}})
    for key, backup in state["insight_backups"].items():
        if backup is None:
            db.ai_insights.delete_one({"_id": key})
        else:
            db.ai_insights.replace_one({"_id": key}, backup, upsert=True)
    db.notifications.delete_many({"$or": [{"body": {"$regex": MARKER}}, {"title": {"$regex": MARKER}}]})
    db.activity_logs.delete_many({"created_at": {"$gte": state["started_at"]}, "$or": [
        {"record": {"$regex": MARKER}}, {"ref": {"$in": refs}}
    ]})
    for key, old in state["counter_backup"].items():
        if old is None:
            db.counters.delete_one({"_id": key})
        else:
            db.counters.replace_one({"_id": key}, old, upsert=True)

    assert db.invoices.count_documents({}) == state["baseline"]["invoices"]
    assert db.direct_expenses.count_documents({}) == state["baseline"]["direct_expenses"]
    assert db.profit_overrides.count_documents({}) == state["baseline"]["overrides"]
    assert db.goods_receipts.count_documents({}) == state["baseline"]["goods_receipts"]
    assert db.invoices.count_documents({"customer_name": {"$regex": MARKER}}) == 0
    mongo.close()


def auth(ctx, role="admin"):
    return {"Authorization": f"Bearer {ctx['tokens'][role]}", "X-App-Origin": BASE_URL}


def get(ctx, path, role="admin", timeout=30, **kwargs):
    return ctx["session"].get(f"{API}{path}", headers=auth(ctx, role), timeout=timeout, **kwargs)


def post(ctx, path, payload, role="admin", timeout=30, **kwargs):
    return ctx["session"].post(f"{API}{path}", headers=auth(ctx, role), json=payload, timeout=timeout, **kwargs)


def patch(ctx, path, payload, role="admin", timeout=30, **kwargs):
    return ctx["session"].patch(f"{API}{path}", headers=auth(ctx, role), json=payload, timeout=timeout, **kwargs)


def delete(ctx, path, role="admin", timeout=30, **kwargs):
    return ctx["session"].delete(f"{API}{path}", headers=auth(ctx, role), timeout=timeout, **kwargs)


def remember_inventory(ctx, product_id):
    if product_id not in ctx["inventory_backups"]:
        row = ctx["db"].inventory.find_one({"product_id": product_id})
        assert row is not None
        ctx["inventory_backups"][product_id] = row


def create_invoice(ctx, customer, product, qty, price, date, role="admin"):
    remember_inventory(ctx, product["id"])
    response = post(ctx, "/documents/invoices", {
        "customer_name": customer,
        "company": f"{MARKER} Company",
        "email": "profit.qa@example.test",
        "date": date,
        "items": [{
            "product_id": product["id"], "name": product["name"], "description": MARKER,
            "qty": qty, "price": price, "tax_rate": 18,
        }],
        "discount": 0,
        "status": "Draft",
        "notes": MARKER,
    }, role=role)
    assert response.status_code == 200, response.text
    invoice = response.json()
    ctx["invoice_ids"].append(invoice["id"])
    return invoice


class TestProfitability:
    """Permissions, costing, freight, direct/employee cost, settings, audit, AI and regressions."""

    def test_01_role_permissions_and_sales_invoice_scope(self, ctx):
        assert "view" in ctx["permissions"]["admin"].get("profitability", [])
        assert "edit" in ctx["permissions"]["accountant"].get("profitability", [])
        assert ctx["permissions"]["sales"].get("profitability") == ["view"]
        assert not ctx["permissions"]["telecaller"].get("profitability")
        assert not ctx["permissions"]["service_engineer"].get("profitability")

        current_month = dt.date.today().isoformat()[:7]
        for role in ("admin", "accountant", "sales"):
            for path in ("/profit/meta", "/profit/invoices", "/profit/dashboard"):
                response = get(ctx, path, role, params={"month": current_month}) if path != "/profit/meta" else get(ctx, path, role)
                assert response.status_code == 200, f"{role} {path}: {response.text}"
        for role in ("telecaller", "service_engineer"):
            for path in ("/profit/meta", "/profit/invoices", "/profit/dashboard", "/profit/expenses"):
                assert get(ctx, path, role, params={"month": current_month}).status_code == 403

        admin_rows = get(ctx, "/profit/invoices", params={"date_from": "2000-01-01", "date_to": "2099-12-31"}).json()["rows"]
        sales_rows = get(ctx, "/profit/invoices", "sales", params={"date_from": "2000-01-01", "date_to": "2099-12-31"}).json()["rows"]
        sales_id = ctx["users"]["sales"]["id"]
        expected = list(ctx["db"].invoices.find({"$or": [{"created_by": sales_id}, {"assigned_to": sales_id}]}, {"_id": 0, "id": 1}))
        assert {r["invoice_id"] for r in sales_rows} == {r["id"] for r in expected}
        assert len(sales_rows) < len(admin_rows)
        other = next(r for r in admin_rows if r["invoice_id"] not in {x["invoice_id"] for x in sales_rows})
        assert get(ctx, f"/profit/invoice/{other['invoice_id']}", "sales").status_code == 404
        assert post(ctx, "/profit/expenses", {
            "date": dt.date.today().isoformat(), "category": "Other direct cost", "amount": 1,
            "customer_name": MARKER,
        }, "sales").status_code == 403
        ctx["baseline_admin_rows"] = admin_rows

    def test_02_seeded_invoice_revenue_and_real_product_cost_trails(self, ctx):
        invoices = list(ctx["db"].invoices.find({}, {"_id": 0}))
        assert len(invoices) == ctx["baseline"]["invoices"] == 7
        for invoice in invoices:
            response = get(ctx, f"/profit/invoice/{invoice['id']}")
            assert response.status_code == 200, response.text
            row = response.json()
            assert row["revenue"] == round(max(0, float(invoice.get("subtotal") or 0) - float(invoice.get("discount") or 0)), 2)
            assert row["gross_total"] == round(float(invoice.get("total") or 0), 2)
            assert len(row["trail"]["cogs"]) == len(invoice.get("items") or [])
            for line in row["trail"]["cogs"]:
                assert math.isclose(line["amount"], round(float(line["qty"]) * line["unit_cost"], 2), abs_tol=0.01)
                assert "weighted average of receipts" in line["basis"] or "product purchase cost" in line["basis"] or "no cost on record" in line["basis"]
            assert row["total_cost"] == round(row["cogs"] + row["freight"] + row["expenses"] + row["employee"] + row["other"], 2)
            assert row["profit"] == round(row["revenue"] - row["total_cost"], 2)

    def test_03_po_receipt_freight_is_value_weighted_into_invoice_goods_trail(self, ctx):
        products = []
        for index, base_cost in ((1, 100), (2, 300)):
            created = post(ctx, "/products", {
                "name": f"{MARKER} Freight Product {index}", "sku": f"T1PF-{index}",
                "category": "Other Products", "description": MARKER,
                "purchase_cost": base_cost, "selling_price": base_cost * 2,
                "tax_rate": 18, "uom": "Nos", "min_stock": 0, "active": True,
            })
            assert created.status_code == 200, created.text
            products.append(created.json())
            ctx["product_ids"].append(created.json()["id"])
        p1, p2 = products
        ctx["products"] = products
        supplier = get(ctx, "/suppliers").json()[0]
        po_response = post(ctx, "/documents/purchase-orders", {
            "supplier_id": supplier["id"], "supplier_name": supplier["name"],
            "date": dt.date.today().isoformat(), "notes": MARKER,
            "items": [
                {"product_id": p1["id"], "name": p1["name"], "qty": 10, "price": 100, "tax_rate": 18},
                {"product_id": p2["id"], "name": p2["name"], "qty": 10, "price": 300, "tax_rate": 18},
            ],
        })
        assert po_response.status_code == 200, po_response.text
        po = po_response.json()
        ctx["po_ids"].append(po["id"])
        receipt = post(ctx, "/inventory/receive", {
            "po_id": po["id"], "supplier_name": supplier["name"],
            "supplier_invoice_no": f"{MARKER}-BILL", "supplier_invoice_date": dt.date.today().isoformat(),
            "freight": 400, "other_charges": 100, "bill_total": 5220,
            "mark_fully_received": True,
            "items": [
                {"product_id": p1["id"], "name": p1["name"], "qty": 10, "price": 100, "tax_rate": 18},
                {"product_id": p2["id"], "name": p2["name"], "qty": 10, "price": 300, "tax_rate": 18},
            ],
        })
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()["po_status"] == "Fully Received" and receipt.json()["received"] == 2

        invoice_response = post(ctx, "/documents/invoices", {
            "customer_name": f"{MARKER} Freight Customer", "date": dt.date.today().isoformat(),
            "items": [
                {"product_id": p1["id"], "name": p1["name"], "qty": 2, "price": 500, "tax_rate": 18},
                {"product_id": p2["id"], "name": p2["name"], "qty": 1, "price": 1000, "tax_rate": 18},
            ], "notes": MARKER,
        })
        assert invoice_response.status_code == 200, invoice_response.text
        invoice = invoice_response.json()
        ctx["invoice_ids"].append(invoice["id"])
        ctx["freight_invoice"] = invoice
        row = get(ctx, f"/profit/invoice/{invoice['id']}").json()
        lines = {x["product"]: x for x in row["trail"]["cogs"]}
        # Rs 500 receipt charges: 25%/75% by product value => Rs 12.50/Rs 37.50 per unit.
        assert lines[p1["name"]]["unit_cost"] == 112.5
        assert lines[p1["name"]]["base_cost"] == 100
        assert lines[p1["name"]]["freight_per_unit"] == 12.5
        assert lines[p1["name"]]["freight_in_cost"] == 25
        assert lines[p2["name"]]["unit_cost"] == 337.5
        assert lines[p2["name"]]["base_cost"] == 300
        assert lines[p2["name"]]["freight_per_unit"] == 37.5
        assert lines[p2["name"]]["freight_in_cost"] == 37.5
        for line in lines.values():
            assert line["receipts"], "Goods trail must expose the receipt allocation"
            receipt_line = line["receipts"][0]
            assert {"date", "qty", "rate", "freight_share", "reference"}.issubset(receipt_line)
            assert receipt_line["date"] == dt.date.today().isoformat()
            assert receipt_line["qty"] == 10
            assert receipt_line["reference"] == f"{MARKER}-BILL"
        assert lines[p1["name"]]["receipts"][0]["rate"] == 100
        assert lines[p1["name"]]["receipts"][0]["freight_share"] == 125
        assert lines[p2["name"]]["receipts"][0]["rate"] == 300
        assert lines[p2["name"]]["receipts"][0]["freight_share"] == 375
        assert all("weighted average of receipts" in x["basis"] for x in lines.values())
        assert row["cogs"] == 500 and row["freight"] == 62.5
        assert row["gross_profit"] == row["revenue"] - row["cogs"] - row["freight"]

    def test_04_customer_and_invoice_direct_cost_allocation_includes_tax(self, ctx):
        p1 = ctx["products"][0]
        month = dt.date.today().isoformat()[:7]
        date = f"{month}-10"
        customer = f"{MARKER} Allocation Customer"
        inv1 = create_invoice(ctx, customer, p1, 1, 1000, date)
        inv2 = create_invoice(ctx, customer, p1, 1, 3000, date)
        customer_cost = post(ctx, "/profit/expenses", {
            "date": date, "category": "Outsourced work - drawing", "amount": 100, "tax": 20,
            "customer_name": customer, "description": MARKER,
        })
        assert customer_cost.status_code == 200, customer_cost.text
        e1 = customer_cost.json()
        ctx["expense_ids"].append(e1["id"])
        specific = post(ctx, "/profit/expenses", {
            "date": date, "category": "Other direct cost", "amount": 50, "tax": 9,
            "invoice_id": inv1["id"], "description": MARKER,
        })
        assert specific.status_code == 200, specific.text
        e2 = specific.json()
        ctx["expense_ids"].append(e2["id"])

        r1 = get(ctx, f"/profit/invoice/{inv1['id']}").json()
        r2 = get(ctx, f"/profit/invoice/{inv2['id']}").json()
        first_shared = next(x for x in r1["trail"]["expenses"] if x["number"] == e1["number"])
        second_shared = next(x for x in r2["trail"]["expenses"] if x["number"] == e1["number"])
        direct = next(x for x in r1["trail"]["expenses"] if x["number"] == e2["number"])
        assert first_shared["full_amount"] == 120 and first_shared["charged"] == 30
        assert second_shared["charged"] == 90
        assert "25%" in first_shared["how"] and "75%" in second_shared["how"]
        assert direct["full_amount"] == 59 and direct["charged"] == 59
        assert direct["how"] == "booked directly on this invoice"
        assert not any(x["number"] == e2["number"] for x in r2["trail"]["expenses"])
        ctx["allocation_invoices"] = (inv1, inv2)
        ctx["allocation_customer"] = customer
        sales_expenses = get(ctx, "/profit/expenses", "sales").json()
        leaked_ids = {x["id"] for x in sales_expenses} & {e1["id"], e2["id"]}
        assert not leaked_ids, f"Sales can read direct costs for invoices outside own scope: {sorted(leaked_ids)}"
        for role in ("admin", "accountant"):
            visible_ids = {x["id"] for x in get(ctx, "/profit/expenses", role).json()}
            assert {e1["id"], e2["id"]}.issubset(visible_ids)

        edited = patch(ctx, f"/profit/expenses/{e2['id']}", {
            "date": date, "category": "Consumables", "amount": 75, "tax": 5,
            "invoice_id": inv1["id"], "customer_name": customer,
            "vendor": "QA updated vendor", "description": f"{MARKER} edited",
        })
        assert edited.status_code == 200, edited.text
        assert edited.json()["category"] == "Consumables" and edited.json()["amount"] == 75
        after_edit = get(ctx, f"/profit/invoice/{inv1['id']}").json()
        edited_line = next(x for x in after_edit["trail"]["expenses"] if x["number"] == e2["number"])
        assert edited_line["full_amount"] == 80 and edited_line["charged"] == 80
        assert after_edit["expenses"] == r1["expenses"] + 21
        assert after_edit["profit"] == r1["profit"] - 21

    def test_05_demo_expense_and_employee_day_rate_residual_salary_trails(self, ctx):
        admin_id = ctx["users"]["admin"]["id"]
        month = dt.date.today().isoformat()[:7]
        date = f"{month}-10"
        customer = ctx["allocation_customer"]
        salaries = post(ctx, "/profit/salaries", {"salaries": {admin_id: 26000}})
        assert salaries.status_code == 200, salaries.text
        assert next(x for x in salaries.json() if x["id"] == admin_id)["monthly_salary"] == 26000

        demo_response = post(ctx, "/demos", {
            "kind": "Demo", "customer_name": customer, "company_name": f"{MARKER} Company",
            "contact_person": "QA Contact", "contact_email": "", "mode": "On-site",
            "location": MARKER, "proposed_start": date, "proposed_end": date, "days": 2,
            "assigned_to_ids": [admin_id], "agenda": MARKER, "notify_customer": False,
        })
        assert demo_response.status_code == 200, demo_response.text
        demo = demo_response.json()
        ctx["demo_ids"].append(demo["id"])
        confirmed = post(ctx, f"/demos/{demo['id']}/confirm", {
            "start_date": date, "end_date": date, "days": 2, "note": MARKER, "notify_customer": False,
        })
        assert confirmed.status_code == 200, confirmed.text
        completed = post(ctx, f"/demos/{demo['id']}/complete", {
            "attendees": [{"name": "QA Contact"}], "actual_days": 2,
            "summary": MARKER, "performance": "Good", "outcome": "Completed", "request_feedback": False,
        })
        assert completed.status_code == 200, completed.text
        demo_cost = post(ctx, f"/demos/{demo['id']}/expenses", {
            "category": "Travel", "description": MARKER, "vendor": "QA Travel",
            "date": date, "amount": 200, "tax": 36,
        })
        assert demo_cost.status_code == 200, demo_cost.text
        de = demo_cost.json()
        ctx["demo_expense_ids"].append(de["id"])
        approved = post(ctx, f"/demos/expenses/{de['id']}/decide", {"remarks": MARKER}, params={"approve": "true"})
        assert approved.status_code == 200 and approved.json()["status"] == "Approved"

        inv1, inv2 = ctx["allocation_invoices"]
        rows = [get(ctx, f"/profit/invoice/{x['id']}").json() for x in (inv1, inv2)]
        expected_shares = [0.25, 0.75]
        for row, share in zip(rows, expected_shares):
            engagement = next(x for x in row["trail"]["employee"] if x["days"] == 2)
            assert engagement["full_cost"] == 2000
            assert engagement["charged"] == 2000 * share
            assert engagement["items"][0]["day_rate"] == 1000
            assert engagement["items"][0]["days"] == 2
            assert demo["number"] == engagement["items"][0]["ref"]
            residual = next(x for x in row["trail"]["employee"] if x["days"] == 0)
            assert "salary left after 2000.0 of customer work" in residual["how"]
            assert "divided across" in residual["how"] and month in residual["how"]
            demo_line = next(x for x in row["trail"]["expenses"] if x["source"] == f"demo {demo['number']}")
            assert demo_line["full_amount"] == 236 and demo_line["charged"] == round(236 * share, 2)
            assert "customer cost shared by invoice value" in demo_line["how"]

        config_20 = {"working_days": 20, "hours_per_day": 8, "freight_basis": "value", "revenue_basis": "net", "thin_margin_pct": 15}
        changed = post(ctx, "/profit/config", config_20)
        assert changed.status_code == 200 and changed.json()["working_days"] == 20
        changed_row = get(ctx, f"/profit/invoice/{inv1['id']}").json()
        changed_engagement = next(x for x in changed_row["trail"]["employee"] if x["days"] == 2)
        assert changed_engagement["items"][0]["day_rate"] == 1300
        assert changed_engagement["full_cost"] == 2600
        restored = post(ctx, "/profit/config", {**config_20, "working_days": 26})
        assert restored.status_code == 200
        ctx["demo"] = demo

    def test_06_net_and_gross_revenue_setting_recalculates(self, ctx):
        invoice = ctx["allocation_invoices"][0]
        config = {"working_days": 26, "hours_per_day": 8, "freight_basis": "value", "revenue_basis": "net", "thin_margin_pct": 15}
        assert post(ctx, "/profit/config", config).status_code == 200
        net = get(ctx, f"/profit/invoice/{invoice['id']}").json()
        assert net["revenue"] == invoice["subtotal"] - invoice["discount"]
        config["revenue_basis"] = "gross"
        assert post(ctx, "/profit/config", config).status_code == 200
        gross = get(ctx, f"/profit/invoice/{invoice['id']}").json()
        assert gross["revenue"] == invoice["total"]
        assert gross["revenue"] == net["revenue"] + invoice["tax_total"]
        config["revenue_basis"] = "net"
        assert post(ctx, "/profit/config", config).status_code == 200

    def test_07_manual_correction_reason_audit_reset_and_negative_guard(self, ctx):
        invoice = ctx["freight_invoice"]
        ctx["override_backups"][invoice["id"]] = ctx["db"].profit_overrides.find_one({"invoice_id": invoice["id"]})
        before = get(ctx, f"/profit/invoice/{invoice['id']}").json()
        blank = post(ctx, f"/profit/invoice/{invoice['id']}/override", {
            "field": "freight", "value": 80, "reason": "   ",
        })
        assert blank.status_code == 400
        corrected = post(ctx, f"/profit/invoice/{invoice['id']}/override", {
            "field": "freight", "value": 80, "reason": f"{MARKER} allocation correction",
        })
        assert corrected.status_code == 200, corrected.text
        row = corrected.json()
        assert row["freight"] == 80 and "freight" in row["overridden"]
        assert row["base"]["freight"] == before["base"]["freight"]
        assert row["profit"] == before["profit"] - (80 - before["freight"])
        entry = row["history"][-1]
        assert entry["from"] == before["freight"] and entry["to"] == 80
        assert entry["calculated"] == before["base"]["freight"]
        assert entry["reason"] == f"{MARKER} allocation correction" and entry["by"] == ctx["users"]["admin"]["name"]

        reset = delete(ctx, f"/profit/invoice/{invoice['id']}/override/freight")
        assert reset.status_code == 200, reset.text
        restored = reset.json()
        assert restored["freight"] == before["base"]["freight"] and "freight" not in restored["overridden"]
        reset_entry = restored["history"][-1]
        assert reset_entry["from"] == 80
        assert reset_entry["to"] == before["base"]["freight"]
        assert reset_entry["calculated"] == before["base"]["freight"]
        assert reset_entry["reason"] == "Correction removed - back to the calculated figure"
        assert reset_entry["by"] == ctx["users"]["admin"]["name"]
        assert isinstance(reset_entry["at"], str) and reset_entry["at"]

        negative = post(ctx, f"/profit/invoice/{invoice['id']}/override", {
            "field": "freight", "value": -100, "reason": f"{MARKER} negative should be rejected",
        })
        if negative.status_code == 200:
            delete(ctx, f"/profit/invoice/{invoice['id']}/override/freight")
        assert negative.status_code == 422, "Negative direct-cost corrections must be rejected with validation error"
        assert isinstance(negative.json().get("detail"), list)

    def test_08_dashboard_totals_and_requested_groupings(self, ctx):
        month = dt.date.today().isoformat()[:7]
        process_id = f"{MARKER}-PROCESSING-ID"
        repair_id = f"{MARKER}-REPAIR-ID"
        ctx["processing_job_ids"].append(process_id)
        ctx["repair_job_ids"].append(repair_id)
        ctx["db"].processing_jobs.insert_one({
            "id": process_id, "number": f"{MARKER}-PROC", "project_name": "QA Drone Project",
            "customer_name": ctx["allocation_customer"], "engineer_id": ctx["users"]["admin"]["id"],
            "active_seconds": 7200, "created_at": f"{month}-10T10:00:00+00:00",
            "service_type": "Drone mapping", "rework_count": 1,
        })
        ctx["db"].repair_jobs.insert_one({
            "id": repair_id, "number": f"{MARKER}-REPAIR", "status": "Completed",
            "customer_name": ctx["allocation_customer"], "equipment": "QA Survey Drone",
            "engineer_id": ctx["users"]["admin"]["id"],
            "repair_completed_at": f"{month}-10T12:00:00+00:00",
            "created_at": f"{month}-09T12:00:00+00:00", "labour": [{"hours": 3}],
        })
        response = get(ctx, "/profit/dashboard", params={"month": month})
        assert response.status_code == 200, response.text
        data = response.json()
        required = {"totals", "customers", "products", "employees", "salespeople", "months", "projects", "best_invoices", "loss_invoices", "thin_margin", "invoice_count"}
        assert required.issubset(data)
        assert data["invoice_count"] == len(get(ctx, "/profit/invoices", params={"month": month}).json()["rows"])
        totals = data["totals"]
        assert totals["cost"] == round(totals["cogs"] + totals["freight"] + totals["expenses"] + totals["employee"], 2)
        assert totals["profit"] == round(totals["revenue"] - totals["cost"], 2)
        assert any(x["name"] == ctx["allocation_customer"] for x in data["customers"])
        assert any(x["name"] == ctx["users"]["admin"]["name"] for x in data["employees"])
        project_names = {x["name"] for x in data["projects"]}
        assert f"{MARKER}-PROC · QA Drone Project" in project_names
        assert f"{MARKER}-REPAIR · QA Survey Drone" in project_names
        project_kinds = {x["service_type"] for x in data["projects"] if MARKER in x["name"]}
        assert project_kinds == {"Drone mapping", "Repair"}
        assert any(x["number"] == ctx["freight_invoice"]["number"] for x in data["best_invoices"] + data["loss_invoices"] + data["thin_margin"]) or data["invoice_count"] > 5

    def test_09_ai_review_shape_references_existing_invoices_and_is_role_scoped(self, ctx):
        month = dt.date.today().isoformat()[:7]
        admin_key = f"profit-{month}-all"
        sales_key = f"profit-{month}-{ctx['users']['sales']['id']}"
        for key in (admin_key, sales_key):
            ctx["insight_backups"][key] = ctx["db"].ai_insights.find_one({"_id": key})
        admin = get(ctx, "/profit/insights", timeout=120, params={"month": month, "refresh": "true"})
        assert admin.status_code == 200, admin.text
        insight = admin.json()
        assert isinstance(insight.get("headline"), str) and insight["headline"].strip()
        groups = ("missing_costs", "abnormal_expenses", "low_margins", "allocation_doubts")
        assert all(isinstance(insight.get(group), list) for group in groups)
        assert isinstance(insight.get("actions"), list)
        admin_numbers = {r["number"] for r in get(ctx, "/profit/invoices", params={"month": month}).json()["rows"]}
        for group in groups:
            for item in insight[group]:
                assert item["invoice"] in admin_numbers

        accountant = get(ctx, "/profit/insights", "accountant", timeout=30, params={"month": month})
        assert accountant.status_code == 200
        assert accountant.json()["generated_at"] == insight["generated_at"]
        assert ctx["db"].ai_insights.find_one({"_id": admin_key}) is not None

        sales = get(ctx, "/profit/insights", "sales", timeout=120, params={"month": month})
        assert sales.status_code == 200, sales.text
        assert ctx["db"].ai_insights.find_one({"_id": sales_key}) is not None
        sales_numbers = {r["number"] for r in get(ctx, "/profit/invoices", "sales", params={"month": month}).json()["rows"]}
        leaked = [item["invoice"] for group in groups for item in sales.json().get(group, []) if item.get("invoice") not in sales_numbers]
        assert not leaked, f"Sales received cached AI findings for invoices outside own scope: {leaked}"

    def test_10_invalid_profit_configuration_is_rejected(self, ctx):
        valid = {"working_days": 26, "hours_per_day": 8, "freight_basis": "value", "revenue_basis": "net", "thin_margin_pct": 15}
        invalid_variants = [
            {**valid, "working_days": -3},
            {**valid, "hours_per_day": 0},
            {**valid, "freight_basis": "weird"},
            {**valid, "revenue_basis": "x"},
            {**valid, "thin_margin_pct": 150},
        ]
        for payload in invalid_variants:
            invalid = post(ctx, "/profit/config", payload)
            assert invalid.status_code == 422, f"Invalid payload was not rejected: {payload} -> {invalid.status_code} {invalid.text}"
            detail = invalid.json().get("detail")
            assert isinstance(detail, list) and detail
        boundary = {**valid, "thin_margin_pct": 0}
        boundary_response = post(ctx, "/profit/config", boundary)
        assert boundary_response.status_code == 200
        restored = post(ctx, "/profit/config", valid)
        assert restored.status_code == 200
        assert restored.json() == valid
        assert boundary_response.json() == boundary, "A valid zero thin-margin threshold must not be replaced by the default"

    def test_11_staff_salary_persistence_and_core_module_regression(self, ctx):
        admin_id = ctx["users"]["admin"]["id"]
        updated = patch(ctx, f"/staff/{admin_id}", {"monthly_salary": 12345})
        assert updated.status_code == 200, updated.text
        assert updated.json()["monthly_salary"] == 12345
        staff = get(ctx, "/staff").json()
        assert next(x for x in staff if x["id"] == admin_id)["monthly_salary"] == 12345
        salary_rows = get(ctx, "/profit/salaries").json()
        assert next(x for x in salary_rows if x["id"] == admin_id)["monthly_salary"] == 12345
        for path in ("/documents/invoices", "/inventory", "/demos", "/repairs", "/processing"):
            response = get(ctx, path, params={"limit": 10})
            assert response.status_code == 200, f"Regression {path}: {response.text}"
