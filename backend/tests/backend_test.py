"""Regression tests for Demos & Training v5 APIs, role authorization, reporting, feedback, and PO stock receipt."""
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


def _credentials():
    path = Path("/app/memory/test_credentials.md")
    if not path.exists():
        pytest.skip("Missing /app/memory/test_credentials.md")
    text = path.read_text(encoding="utf-8")
    rows = re.findall(r"\|\s*(Admin|Accountant|Sales|Telecaller)\s*\|\s*([^|\s]+)\s*\|\s*([^|\s]+)\s*\|", text)
    found = {}
    for role, email, password in rows:
        found.setdefault(role.lower(), (email, password))
    required = {"admin", "accountant", "sales", "telecaller"}
    if not required.issubset(found):
        pytest.skip("Required role credentials are absent from test_credentials.md")
    return found


@pytest.fixture(scope="session")
def ctx():
    if not BASE_URL:
        pytest.fail("REACT_APP_BACKEND_URL is missing")
    creds = _credentials()
    session = requests.Session()
    session.headers.update({"Content-Type": "application/json"})
    tokens = {}
    users = {}
    for role, (email, password) in creds.items():
        response = session.post(f"{API}/auth/login", json={"email": email, "password": password}, timeout=30)
        if response.status_code != 200:
            pytest.fail(f"{role} login failed: {response.status_code} {response.text[:300]}")
        body = response.json()
        assert isinstance(body.get("token"), str) and body["token"]
        tokens[role] = body["token"]
        users[role] = body["user"]

    mongo_url = BACKEND_ENV.get("MONGO_URL")
    db_name = BACKEND_ENV.get("DB_NAME")
    if not mongo_url or not db_name:
        pytest.fail("Mongo cleanup configuration is missing")
    mongo = MongoClient(mongo_url)
    db = mongo[db_name]
    state = {
        "session": session,
        "tokens": tokens,
        "users": users,
        "db": db,
        "demo_ids": [],
        "demo_numbers": [],
        "expense_ids": [],
        "po_ids": [],
        "move_ids": [],
        "lead_backup": None,
        "lead_id": None,
        "inventory_backup": None,
    }
    yield state

    # Remove all test-created records and restore the reused CRM/inventory records.
    if state["demo_ids"]:
        db.demo_bills.delete_many({"demo_id": {"$in": state["demo_ids"]}})
        db.demo_expenses.delete_many({"demo_id": {"$in": state["demo_ids"]}})
        db.demos.delete_many({"id": {"$in": state["demo_ids"]}})
    if state["demo_numbers"]:
        db.followups.delete_many({"source_demo": {"$in": state["demo_numbers"]}})
        db.email_outbox.delete_many({"meta.number": {"$in": state["demo_numbers"]}})
    if state["lead_backup"] and state["lead_id"]:
        db.leads.replace_one({"id": state["lead_id"]}, state["lead_backup"])
    if state["move_ids"]:
        db.stock_moves.delete_many({"id": {"$in": state["move_ids"]}})
    if state["inventory_backup"]:
        db.inventory.replace_one({"id": state["inventory_backup"]["id"]}, state["inventory_backup"])
    if state["po_ids"]:
        db.purchase_orders.delete_many({"id": {"$in": state["po_ids"]}})
    db.notifications.delete_many({"body": {"$regex": "TEST_QA_"}})
    mongo.close()


def auth(ctx, role):
    return {"Authorization": f"Bearer {ctx['tokens'][role]}"}


def get(ctx, path, role="admin", **kwargs):
    return ctx["session"].get(f"{API}{path}", headers=auth(ctx, role), timeout=30, **kwargs)


def post(ctx, path, payload, role="admin", **kwargs):
    return ctx["session"].post(f"{API}{path}", headers=auth(ctx, role), json=payload, timeout=30, **kwargs)


def patch(ctx, path, payload, role="admin", **kwargs):
    return ctx["session"].patch(f"{API}{path}", headers=auth(ctx, role), json=payload, timeout=30, **kwargs)


class TestDemosV5:
    """Full lifecycle and authorization tests for demos, trainings, expenses, reports and feedback."""

    def test_01_logins_and_permissions(self, ctx):
        assert ctx["users"]["admin"]["role"] == "admin"
        assert ctx["users"]["sales"]["role"] == "sales"
        assert ctx["users"]["telecaller"]["role"] == "telecaller"
        assert ctx["users"]["accountant"]["role"] == "accountant"
        for role in ctx["tokens"]:
            response = get(ctx, "/auth/me", role)
            assert response.status_code == 200
            data = response.json()
            assert data["user"]["role"] == ctx["users"][role]["role"]
            assert "view" in data["permissions"].get("demos", [])
        assert "edit" not in get(ctx, "/auth/me", "telecaller").json()["permissions"].get("demos", [])
        assert "edit" not in get(ctx, "/auth/me", "accountant").json()["permissions"].get("demos", [])

    def test_02_contacts_include_customers_and_leads_for_admin_and_sales(self, ctx):
        admin_response = get(ctx, "/demos/contacts")
        sales_response = get(ctx, "/demos/contacts", "sales")
        assert admin_response.status_code == sales_response.status_code == 200
        admin_rows, sales_rows = admin_response.json(), sales_response.json()
        assert any(r["kind"] == "customer" for r in admin_rows)
        assert any(r["kind"] == "lead" for r in admin_rows)
        assert {r["id"] for r in admin_rows} == {r["id"] for r in sales_rows}

        sales_id = ctx["users"]["sales"]["id"]
        other_owned = ctx["db"].leads.find_one({
            "is_customer": {"$ne": True},
            "$and": [
                {"$or": [{"assigned_to": {"$ne": sales_id}}, {"assigned_to": {"$exists": False}}]},
                {"$or": [{"assigned_to_ids": {"$nin": [sales_id]}}, {"assigned_to_ids": {"$exists": False}}]},
            ],
            "status": {"$ne": "Lost"},
        })
        assert other_owned is not None, "Seed data needs a lead not owned by the Sales account"
        assert other_owned["id"] in {r["id"] for r in sales_rows}
        ctx["other_contact"] = next(r for r in sales_rows if r["id"] == other_owned["id"])

    def test_03_admin_schedules_lead_demo_and_customer_training(self, ctx):
        contacts = get(ctx, "/demos/contacts").json()
        lead = next(r for r in contacts if r["kind"] == "lead" and r.get("customer_name"))
        customer = next(r for r in contacts if r["kind"] == "customer" and r.get("customer_name"))
        product_rows = get(ctx, "/products").json()
        assert product_rows
        product = product_rows[0]
        today = dt.date.today()
        start = (today + dt.timedelta(days=7)).isoformat()
        end = (today + dt.timedelta(days=8)).isoformat()
        travel_start = (today + dt.timedelta(days=6)).isoformat()
        travel_end = (today + dt.timedelta(days=9)).isoformat()

        lead_payload = {
            "kind": "Demo", "customer_id": "", "lead_id": lead["id"], "contact_source": "lead",
            "contact_ref": lead.get("ref", ""), "customer_name": lead["customer_name"],
            "company_name": lead.get("company", ""), "contact_person": lead["customer_name"],
            "contact_email": lead.get("email") or "qa.demo@example.test", "contact_phone": lead.get("phone", ""),
            "mode": "On-site", "location": "TEST_QA_Lead plant",
            "products": [{"product_id": product["id"], "name": product["name"], "sku": product.get("sku", "")}],
            "proposed_start": start, "proposed_end": end, "days": 2,
            "travel_start": travel_start, "travel_end": travel_end,
            "agenda": "TEST_QA_Lead demo", "notify_customer": True,
        }
        response = post(ctx, "/demos", lead_payload)
        assert response.status_code == 200, response.text
        demo = response.json()
        assert demo["status"] == "Proposed" and demo["kind"] == "Demo"
        assert demo["lead_id"] == lead["id"] and demo["contact_source"] == "lead"
        assert demo["products"][0]["product_id"] == product["id"]
        assert demo["travel_start"] == travel_start and demo["travel_end"] == travel_end
        assert (demo.get("email") or {}).get("status") in {"outbox", "sent"}
        ctx["lead_demo"] = demo
        ctx["lead_id"] = lead["id"]
        ctx["lead_backup"] = ctx["db"].leads.find_one({"id": lead["id"]})
        ctx["demo_ids"].append(demo["id"])
        ctx["demo_numbers"].append(demo["number"])

        training_payload = {
            **lead_payload, "kind": "Training", "lead_id": "", "customer_id": customer["id"],
            "contact_source": "customer", "contact_ref": customer.get("ref", ""),
            "customer_name": customer["customer_name"], "company_name": customer.get("company", ""),
            "contact_person": customer["customer_name"], "contact_email": "qa.training@example.test",
            "location": "TEST_QA_Customer plant", "agenda": "TEST_QA_Customer training",
        }
        response = post(ctx, "/demos", training_payload)
        assert response.status_code == 200, response.text
        training = response.json()
        assert training["status"] == "Proposed" and training["kind"] == "Training"
        assert training["customer_id"] == customer["id"] and not training["lead_id"]
        ctx["training"] = training
        ctx["demo_ids"].append(training["id"])
        ctx["demo_numbers"].append(training["number"])

        filtered = get(ctx, "/demos", params={"kind": "Training"})
        assert filtered.status_code == 200
        assert training["id"] in {row["id"] for row in filtered.json()}
        assert all(row["kind"] == "Training" for row in filtered.json())

    def test_04_sales_schedules_against_other_staff_contact(self, ctx):
        contact = ctx["other_contact"]
        payload = {
            "kind": "Demo", "customer_id": contact["id"] if contact["kind"] == "customer" else "",
            "lead_id": contact["id"] if contact["kind"] == "lead" else "", "contact_source": contact["kind"],
            "contact_ref": contact.get("ref", ""), "customer_name": contact["customer_name"],
            "company_name": contact.get("company", ""), "contact_person": contact["customer_name"],
            "contact_email": "", "mode": "Online", "location": "TEST_QA_Sales remote",
            "proposed_start": (dt.date.today() + dt.timedelta(days=10)).isoformat(),
            "proposed_end": (dt.date.today() + dt.timedelta(days=10)).isoformat(),
            "days": 1, "agenda": "TEST_QA_Sales cross-owner demo", "notify_customer": False,
        }
        response = post(ctx, "/demos", payload, "sales")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] == "Proposed" and data["created_by"] == ctx["users"]["sales"]["id"]
        assert data["customer_name"] == contact["customer_name"]
        ctx["demo_ids"].append(data["id"])
        ctx["demo_numbers"].append(data["number"])

    def test_05_confirm_reschedule_complete_and_crm_stamp(self, ctx):
        demo = ctx["lead_demo"]
        today = dt.date.today()
        confirmed_start = (today + dt.timedelta(days=7)).isoformat()
        confirmed_end = (today + dt.timedelta(days=8)).isoformat()
        response = post(ctx, f"/demos/{demo['id']}/confirm", {
            "start_date": confirmed_start, "end_date": confirmed_end, "days": 2,
            "travel_start": (today + dt.timedelta(days=6)).isoformat(),
            "travel_end": (today + dt.timedelta(days=9)).isoformat(),
            "note": "TEST_QA_Confirmed", "notify_customer": True,
        })
        assert response.status_code == 200, response.text
        confirmed = response.json()
        assert confirmed["status"] == "Confirmed" and confirmed["start_date"] == confirmed_start
        assert any(h["action"] == "Confirmed" for h in confirmed["history"])
        outbox = get(ctx, "/email-outbox").json()
        assert any((m.get("meta") or {}).get("demo_id") == demo["id"] and m.get("kind") == "demo_confirmed" for m in outbox)

        new_start = (today + dt.timedelta(days=14)).isoformat()
        new_end = (today + dt.timedelta(days=15)).isoformat()
        actual_travel_start = (today + dt.timedelta(days=13)).isoformat()
        actual_travel_end = (today + dt.timedelta(days=16)).isoformat()
        response = post(ctx, f"/demos/{demo['id']}/reschedule", {
            "start_date": new_start, "end_date": new_end, "days": 2,
            "travel_start": actual_travel_start, "travel_end": actual_travel_end,
            "reason": "TEST_QA_Customer shutdown", "notify_customer": True,
        })
        assert response.status_code == 200, response.text
        rescheduled = response.json()
        assert rescheduled["status"] == "Rescheduled" and rescheduled["reschedule_count"] == 1
        assert rescheduled["last_reschedule_reason"] == "TEST_QA_Customer shutdown"
        assert any(h["action"] == "Rescheduled" and "TEST_QA_Customer shutdown" in h["note"] for h in rescheduled["history"])

        product = demo["products"][0]
        response = post(ctx, f"/demos/{demo['id']}/complete", {
            "attendees": [{"name": "TEST_QA_Attendee", "designation": "Engineer", "email": "attendee@example.test"}],
            "actual_days": 1.5, "travel_start": actual_travel_start, "travel_end": actual_travel_end,
            "products_demonstrated": [product], "summary": "TEST_QA_Completed successfully",
            "performance": "Excellent", "outcome": "Follow-up required", "request_feedback": True,
        })
        assert response.status_code == 200, response.text
        completed = response.json()
        assert completed["status"] == "Completed" and completed["actual_days"] == 1.5
        assert completed["travel_start"] == actual_travel_start and completed["travel_end"] == actual_travel_end
        assert completed["products_demonstrated"] == [product]
        assert completed["attendees"][0]["name"] == "TEST_QA_Attendee"
        assert completed["summary"] == "TEST_QA_Completed successfully"
        assert (completed.get("email") or {}).get("status") in {"outbox", "sent"}
        ctx["completed"] = completed

        lead = ctx["db"].leads.find_one({"id": ctx["lead_id"]}, {"_id": 0})
        assert lead["last_demo_number"] == demo["number"]
        assert f"Demo completed on {today.isoformat()} ({demo['number']})" in lead["last_demo_note"]
        followup = ctx["db"].followups.find_one({"lead_id": ctx["lead_id"], "source_demo": demo["number"]}, {"_id": 0})
        assert followup is not None and followup["status"] == "Completed"
        assert f"Demo completed on {today.isoformat()} ({demo['number']})" in followup["remarks"]

    def test_06_expenses_approve_reject_totals_and_accountant_visibility(self, ctx):
        demo = ctx["lead_demo"]
        tiny_bill = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        response = post(ctx, f"/demos/{demo['id']}/expenses", {
            "category": "Train tickets", "description": "TEST_QA_Approved fare", "vendor": "TEST_QA_Rail",
            "date": dt.date.today().isoformat(), "amount": 123.45, "tax": 5, "reference": "TEST_QA_PNR",
            "bill_data": tiny_bill, "bill_name": "TEST_QA_bill.png",
        })
        assert response.status_code == 200, response.text
        first = response.json()
        assert first["status"] == "Pending Approval" and first["bill_id"]
        ctx["expense_ids"].append(first["id"])
        bill = get(ctx, f"/demos/bills/{first['bill_id']}")
        assert bill.status_code == 200 and bill.json()["data"] == tiny_bill
        decision = post(ctx, f"/demos/expenses/{first['id']}/decide", {"remarks": "TEST_QA_Verified"}, params={"approve": "true"})
        assert decision.status_code == 200 and decision.json()["status"] == "Approved"

        response = post(ctx, f"/demos/{demo['id']}/expenses", {
            "category": "Food", "description": "TEST_QA_Rejected fare", "vendor": "TEST_QA_Cafe",
            "date": dt.date.today().isoformat(), "amount": 67.89, "tax": 0,
        })
        assert response.status_code == 200
        second = response.json()
        ctx["expense_ids"].append(second["id"])
        no_reason = post(ctx, f"/demos/expenses/{second['id']}/decide", {"remarks": ""}, params={"approve": "false"})
        assert no_reason.status_code == 400
        rejected = post(ctx, f"/demos/expenses/{second['id']}/decide", {"remarks": "TEST_QA_Missing receipt"}, params={"approve": "false"})
        assert rejected.status_code == 200 and rejected.json()["status"] == "Rejected"
        assert rejected.json()["decision_remarks"] == "TEST_QA_Missing receipt"

        detail = get(ctx, f"/demos/{demo['id']}").json()
        assert math.isclose(detail["expense_total"], 191.34, abs_tol=0.01)
        assert math.isclose(detail["expense_approved"], 123.45, abs_tol=0.01)
        assert detail["expense_count"] == 2

        accountant = get(ctx, "/demos/expenses/all", "accountant")
        assert accountant.status_code == 200
        accountant_ids = {row["id"] for row in accountant.json()}
        assert {first["id"], second["id"]}.issubset(accountant_ids)
        denied = post(ctx, f"/demos/expenses/{second['id']}/decide", {"remarks": "should fail"}, "accountant")
        assert denied.status_code == 403

    def test_07_expense_report_periods_and_split_breakdowns(self, ctx):
        demo = ctx["lead_demo"]
        for period in ("month", "year", "all"):
            response = get(ctx, "/demos/expenses/summary", params={"period": period})
            assert response.status_code == 200, response.text
            data = response.json()
            assert data["period"] == period
            assert {"Demo", "Training", "total", "approved", "pending", "rejected", "count"}.issubset(data["totals"])
            for key in ("by_category", "by_person", "by_customer", "by_demo", "rows"):
                assert isinstance(data[key], list)
            row_ids = {row["id"] for row in data["rows"]}
            assert set(ctx["expense_ids"]).issubset(row_ids)
            assert data["totals"]["Demo"] >= 191.34
            assert data["totals"]["approved"] >= 123.45
            assert data["totals"]["rejected"] >= 67.89
            assert any(row["name"] == demo["customer_name"] for row in data["by_customer"])
        custom = get(ctx, "/demos/expenses/summary", params={
            "period": "custom", "date_from": dt.date.today().isoformat(), "date_to": dt.date.today().isoformat(),
        })
        assert custom.status_code == 200
        assert set(ctx["expense_ids"]).issubset({row["id"] for row in custom.json()["rows"]})

    def test_08_admin_override_persists_and_writes_timeline(self, ctx):
        demo = ctx["lead_demo"]
        response = patch(ctx, f"/demos/{demo['id']}/admin", {
            "location": "TEST_QA_Admin corrected venue", "reason": "TEST_QA_Correction after completion",
        })
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] == "Completed"
        assert data["location"] == "TEST_QA_Admin corrected venue"
        latest = data["history"][-1]
        assert latest["action"] == "Edited by administrator"
        assert "TEST_QA_Correction after completion" in latest["note"] and "location" in latest["note"]
        denied = patch(ctx, f"/demos/{demo['id']}/admin", {"location": "forbidden"}, "sales")
        assert denied.status_code == 403

    def test_09_public_feedback_single_submission(self, ctx):
        demo = ctx["lead_demo"]
        token = demo["feedback_token"]
        info = ctx["session"].get(f"{API}/public/demo-feedback/{token}", timeout=30)
        assert info.status_code == 200
        assert info.json()["number"] == demo["number"] and info.json()["submitted"] is False
        response = ctx["session"].post(f"{API}/public/demo-feedback/{token}", json={
            "rating": 5, "trainer_rating": 4, "content_rating": 5,
            "would_recommend": True, "comments": "TEST_QA_Excellent session",
        }, timeout=30)
        assert response.status_code == 200 and response.json() == {"ok": True, "rating": 5}
        second = ctx["session"].post(f"{API}/public/demo-feedback/{token}", json={"rating": 3}, timeout=30)
        assert second.status_code == 400 and "already received" in second.json()["detail"]
        detail = get(ctx, f"/demos/{demo['id']}").json()
        assert detail["status"] == "Feedback Received" and detail["feedback"]["rating"] == 5

    def test_10_role_mutation_authorization_and_visibility(self, ctx):
        demo = ctx["training"]
        for role in ("telecaller", "accountant"):
            listed = get(ctx, "/demos", role)
            assert listed.status_code == 200 and isinstance(listed.json(), list)
            assert post(ctx, "/demos", {"customer_name": "x", "proposed_start": "2099-01-01"}, role).status_code == 403
            assert post(ctx, f"/demos/{demo['id']}/confirm", {"start_date": "2099-01-01"}, role).status_code == 403
            assert post(ctx, f"/demos/{demo['id']}/complete", {
                "attendees": [{"name": "x"}], "summary": "x",
            }, role).status_code == 403
            assert post(ctx, f"/demos/{demo['id']}/expenses", {"amount": 1}, role).status_code == 403
        assert get(ctx, "/demos/expenses/all", "accountant").status_code == 200

    def test_11_team_analytics_numeric_and_admin_only(self, ctx):
        response = get(ctx, "/demos/analytics/team")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data["team"], list) and data["team"]
        required = {"name", "demos", "completed", "days", "avg_rating", "converted", "conversion", "expense", "cost_per_demo"}
        for row in data["team"]:
            assert required.issubset(row)
            for key in required - {"name"}:
                assert isinstance(row[key], (int, float)) and math.isfinite(row[key])
        for value in data["totals"].values():
            assert not isinstance(value, float) or math.isfinite(value)
        assert get(ctx, "/demos/analytics/team", "sales").status_code == 403
        assert get(ctx, "/demos/analytics/team", "accountant").status_code == 403

    def test_12_add_stock_updates_only_matching_po_line(self, ctx):
        inventory = get(ctx, "/inventory").json()
        assert len(inventory) >= 2
        selected, other = inventory[0], inventory[1]
        supplier = get(ctx, "/suppliers").json()[0]
        payload = {
            "supplier_id": supplier["id"], "supplier_name": supplier["name"],
            "items": [
                {"product_id": selected["product_id"], "name": selected["product_name"], "qty": 3, "price": 10, "tax_rate": 18},
                {"product_id": other["product_id"], "name": other["product_name"], "qty": 4, "price": 20, "tax_rate": 18},
            ],
            "notes": "TEST_QA_PO picker regression",
        }
        response = post(ctx, "/documents/purchase-orders", payload)
        assert response.status_code == 200, response.text
        po = response.json()
        ctx["po_ids"].append(po["id"])
        ctx["inventory_backup"] = ctx["db"].inventory.find_one({"product_id": selected["product_id"]})

        open_pos = get(ctx, "/purchase-orders/open").json()
        opened = next(p for p in open_pos if p["id"] == po["id"])
        selected_line = next(i for i in opened["items"] if i.get("product_id") == selected["product_id"])
        other_line = next(i for i in opened["items"] if i.get("product_id") == other["product_id"])
        assert selected_line["pending_qty"] == 3 and other_line["pending_qty"] == 4

        response = post(ctx, "/inventory/move", {
            "product_id": selected["product_id"], "direction": "in", "qty": 1,
            "reason": "Purchase order received", "po_id": po["id"], "reference": po["number"],
        })
        assert response.status_code == 200, response.text
        move = response.json()
        ctx["move_ids"].append(move["id"])
        assert move["po_status"] == "Partially Received"
        saved_po = ctx["db"].purchase_orders.find_one({"id": po["id"]}, {"_id": 0})
        selected_saved = next(i for i in saved_po["items"] if i.get("product_id") == selected["product_id"])
        other_saved = next(i for i in saved_po["items"] if i.get("product_id") == other["product_id"])
        assert selected_saved["received_qty"] == 1
        assert float(other_saved.get("received_qty") or 0) == 0
