"""Focused API and integration tests for Repair Estimates and Data Processing modules."""
import datetime as dt
import re
import time
from pathlib import Path

import pytest
import requests
from dotenv import dotenv_values
from pymongo import MongoClient

FRONTEND_ENV = dotenv_values("/app/frontend/.env")
BACKEND_ENV = dotenv_values("/app/backend/.env")
BASE_URL = (FRONTEND_ENV.get("REACT_APP_BACKEND_URL") or "").rstrip("/")
API = f"{BASE_URL}/api"
MARKER = "TEST_T1_SERVICES"


def credentials():
    path = Path("/app/memory/test_credentials.md")
    if not path.exists():
        pytest.skip("Missing /app/memory/test_credentials.md")
    text = path.read_text(encoding="utf-8")
    rows = re.findall(r"\|\s*(Admin|Sales|Telecaller|Service Engineer)\s*\|\s*([^|\s]+)\s*\|\s*([^|\s]+)\s*\|", text)
    found = {role.lower().replace(" ", "_"): (email, password) for role, email, password in rows}
    required = {"admin", "sales", "telecaller", "service_engineer"}
    if not required.issubset(found):
        pytest.skip("Required service-module credentials are absent")
    return found


@pytest.fixture(scope="session")
def ctx():
    if not BASE_URL:
        pytest.fail("REACT_APP_BACKEND_URL is missing")
    session = requests.Session()
    session.headers.update({"Content-Type": "application/json"})
    tokens, users, permissions = {}, {}, {}
    for role, (email, password) in credentials().items():
        response = session.post(f"{API}/auth/login", json={"email": email, "password": password}, timeout=30)
        if response.status_code != 200:
            pytest.fail(f"{role} authentication failed: {response.status_code} {response.text[:300]}")
        body = response.json()
        assert isinstance(body.get("token"), str) and body["token"]
        tokens[role], users[role], permissions[role] = body["token"], body["user"], body["permissions"]

    mongo_url, db_name = BACKEND_ENV.get("MONGO_URL"), BACKEND_ENV.get("DB_NAME")
    if not mongo_url or not db_name:
        pytest.fail("Mongo cleanup configuration is missing")
    mongo = MongoClient(mongo_url)
    db = mongo[db_name]
    counter_keys = ["repair", "processing_job", "invoice", "stock"]
    counter_backup = {k: db.counters.find_one({"_id": k}) for k in counter_keys}
    state = {
        "session": session, "tokens": tokens, "users": users, "permissions": permissions, "db": db,
        "repair_ids": [], "processing_ids": [], "invoice_ids": [], "move_ids": [],
        "inventory_backups": {}, "created_product_ids": [], "counter_backup": counter_backup,
        "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    yield state

    # Clean every test-created service record and side effect, and restore stock/counters.
    repair_numbers = [r.get("number") for r in db.repair_jobs.find({"id": {"$in": state["repair_ids"]}})]
    processing_numbers = [r.get("number") for r in db.processing_jobs.find({"id": {"$in": state["processing_ids"]}})]
    invoice_numbers = [r.get("number") for r in db.invoices.find({"id": {"$in": state["invoice_ids"]}})]
    db.stock_moves.delete_many({"$or": [
        {"id": {"$in": state["move_ids"]}}, {"invoice_id": {"$in": state["invoice_ids"]}},
        {"reference": {"$in": invoice_numbers}},
    ]})
    for product_id, backup in state["inventory_backups"].items():
        db.inventory.replace_one({"product_id": product_id}, backup, upsert=True)
    if state["created_product_ids"]:
        db.inventory.delete_many({"product_id": {"$in": state["created_product_ids"]}})
        db.products.delete_many({"id": {"$in": state["created_product_ids"]}})
    db.invoices.delete_many({"id": {"$in": state["invoice_ids"]}})
    db.repair_jobs.delete_many({"id": {"$in": state["repair_ids"]}})
    db.processing_jobs.delete_many({"id": {"$in": state["processing_ids"]}})
    db.email_outbox.delete_many({"$or": [
        {"meta.repair_id": {"$in": state["repair_ids"]}}, {"meta.number": {"$in": repair_numbers + invoice_numbers}},
    ]})
    refs = repair_numbers + processing_numbers + invoice_numbers
    db.notifications.delete_many({"$or": [{"body": {"$regex": MARKER}}, {"body": {"$regex": "|".join(re.escape(x) for x in refs if x)}}]})
    db.activity_logs.delete_many({"created_at": {"$gte": state["started_at"]}, "$or": [
        {"record": {"$regex": MARKER}}, {"ref": {"$in": refs}},
    ]})
    for key, old in state["counter_backup"].items():
        if old is None:
            db.counters.delete_one({"_id": key})
        else:
            db.counters.replace_one({"_id": key}, old, upsert=True)
    mongo.close()


def headers(ctx, role="admin"):
    return {"Authorization": f"Bearer {ctx['tokens'][role]}"}


def get(ctx, path, role="admin", timeout=30, **kwargs):
    return ctx["session"].get(f"{API}{path}", headers=headers(ctx, role), timeout=timeout, **kwargs)


def post(ctx, path, payload, role="admin", timeout=30, **kwargs):
    return ctx["session"].post(f"{API}{path}", headers=headers(ctx, role), json=payload, timeout=timeout, **kwargs)


def patch(ctx, path, payload, role="admin", timeout=30, **kwargs):
    return ctx["session"].patch(f"{API}{path}", headers=headers(ctx, role), json=payload, timeout=timeout, **kwargs)


class TestRepairAndProcessingServices:
    """Lifecycle, calculations, role scoping, AI, timer, analytics and stock integration."""

    def test_01_roles_and_module_authorization(self, ctx):
        assert ctx["users"]["service_engineer"]["role"] == "engineer"
        assert "add" in ctx["permissions"]["service_engineer"].get("repairs", [])
        assert "add" in ctx["permissions"]["service_engineer"].get("processing", [])
        assert "add" in ctx["permissions"]["sales"].get("repairs", [])
        assert not ctx["permissions"]["sales"].get("processing")
        assert not ctx["permissions"]["telecaller"].get("repairs")
        assert not ctx["permissions"]["telecaller"].get("processing")
        for path in ("/repairs", "/repairs/meta", "/processing", "/processing/meta"):
            assert get(ctx, path, "telecaller").status_code == 403
        assert get(ctx, "/processing", "sales").status_code == 403
        assert get(ctx, "/repairs", "sales").status_code == 200

    def test_02_admin_creates_repair_with_correct_totals_and_persistence(self, ctx):
        contacts = get(ctx, "/demos/contacts").json()
        customer = next(c for c in contacts if c.get("kind") == "customer")
        products = get(ctx, "/products").json()
        product = next(p for p in products if p.get("active", True))
        ctx["catalogue_product"] = product
        inventory = ctx["db"].inventory.find_one({"product_id": product["id"]})
        assert inventory is not None
        ctx["inventory_backups"][product["id"]] = inventory
        payload = {
            "lead_id": customer["id"], "customer_name": customer["customer_name"],
            "company": customer.get("company", ""), "email": "qa.services@example.test",
            "phone": customer.get("phone", ""), "equipment": "TEST_T1 drone controller",
            "model_no": "TEST-M1", "serial_no": "TEST-SERIAL-001", "complaint": f"{MARKER} intermittent power",
            "inspection": "Loose power connector", "diagnosis": "Connector replacement needed",
            "parts": [{"product_id": product["id"], "name": product["name"], "qty": 2, "price": 1000, "tax_rate": 18, "remarks": "catalogue part"}],
            "labour": [{"description": "Bench diagnosis and repair", "hours": 2, "rate": 750, "tax_rate": 18}],
            "other_costs": [{"description": "Courier", "amount": 100, "tax_rate": 18}],
            "discount": 50, "advance_amount": 500, "warranty_months": 6,
            "expected_delivery": "2026-08-20", "valid_until": "2026-08-25", "terms": "TEST terms",
            "notes": "TEST customer-facing repair note",
            "engineer_id": ctx["users"]["service_engineer"]["id"],
        }
        response = post(ctx, "/repairs", payload)
        assert response.status_code == 200, response.text
        job = response.json()
        ctx["repair"] = job
        ctx["repair_payload"] = payload
        ctx["repair_ids"].append(job["id"])
        assert job["number"].startswith("EST-") and job["status"] == "Draft"
        assert job["lead_id"] == customer["id"] and job["engineer_id"] == ctx["users"]["service_engineer"]["id"]
        assert job["subtotal"] == 3600
        assert job["tax_total"] == 648
        assert job["total"] == 4198
        assert job["balance_due"] == 3698
        saved = get(ctx, f"/repairs/{job['id']}")
        assert saved.status_code == 200
        detail = saved.json()
        assert detail["subtotal"] == 3600 and detail["tax_total"] == 648
        assert detail["total"] == 4198 and detail["balance_due"] == 3698
        assert detail["parts"][0]["product_id"] == product["id"]
        assert job["id"] in {r["id"] for r in get(ctx, "/repairs").json()}

    def test_03_ai_repair_suggestion_shape(self, ctx):
        response = post(ctx, "/repairs/ai-suggest", {
            "equipment": "Falcon X7 survey drone", "model_no": "FX7",
            "complaint": "Drone drifts left and gimbal shakes during flight", "inspection": "No visible propeller damage",
        }, timeout=120)
        assert response.status_code == 200, response.text
        data = response.json()
        assert isinstance(data.get("likely_faults"), list) and data["likely_faults"]
        assert isinstance(data.get("diagnosis"), str) and data["diagnosis"].strip()
        assert isinstance(data.get("parts"), list)
        assert isinstance(data.get("labour"), list) and data["labour"]
        for row in data["parts"]:
            assert {"name", "qty", "price"}.issubset(row)
        for row in data["labour"]:
            assert {"description", "hours", "rate"}.issubset(row)
        ctx["ai_suggestion"] = data

    def test_04_print_toggles_email_preview_send_and_outbox(self, ctx):
        job = ctx["repair"]
        fields = {k: True for k in ["serial_no", "inspection", "diagnosis", "parts", "labour", "other_costs", "advance", "warranty", "expected_delivery", "terms", "notes", "bank"]}
        fields.update({"serial_no": False, "advance": False, "terms": False})
        ctx["repair_payload"]["print_fields"] = fields
        response = post(ctx, f"/repairs/{job['id']}/print-fields", {"print_fields": fields})
        assert response.status_code == 200 and response.json()["print_fields"]["serial_no"] is False
        preview = get(ctx, f"/repairs/{job['id']}/email-preview")
        assert preview.status_code == 200, preview.text
        mail = preview.json()
        assert mail["to"] == ["qa.services@example.test"]
        assert f"/estimate/{job['approval_token']}" in mail["body"]
        assert "TEST-SERIAL-001" not in mail["body"]
        assert "Advance payable" not in mail["body"] and "TEST terms" not in mail["body"]
        response = post(ctx, f"/repairs/{job['id']}/email", mail)
        assert response.status_code == 200, response.text
        assert response.json()["status"] in {"outbox", "sent"}
        detail = get(ctx, f"/repairs/{job['id']}").json()
        assert detail["status"] == "Sent"
        outbox = get(ctx, "/email-outbox").json()
        assert any((x.get("meta") or {}).get("repair_id") == job["id"] and x.get("kind") == "repair_estimate" for x in outbox)
        expected_public_link = f"{BASE_URL}/estimate/{job['approval_token']}"
        assert expected_public_link in mail["body"], "Email approval URL must use the public frontend origin, not an internal cluster host"

    def test_05_sent_revision_rejects_missing_reason(self, ctx):
        payload = {**ctx["repair_payload"], "diagnosis": "Changed without an audit reason", "revision_reason": ""}
        response = patch(ctx, f"/repairs/{ctx['repair']['id']}", payload)
        assert response.status_code in (400, 422), "A sent estimate was revised without the required reason"

    def test_06_valid_revision_updates_and_preserves_snapshot(self, ctx):
        payload = {**ctx["repair_payload"], "diagnosis": "Revised connector diagnosis", "revision_reason": "Customer requested technical detail"}
        response = patch(ctx, f"/repairs/{ctx['repair']['id']}", payload)
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["rev"] >= 1 and data["diagnosis"] == "Revised connector diagnosis"
        assert data["revisions"][-1]["reason"] == "Customer requested technical detail"
        assert data["revisions"][-1]["status"] == "Sent"
        assert any(h["action"].startswith("Revised to Rev") for h in data["history"])

    def test_07_public_link_no_auth_approval_and_single_submission(self, ctx):
        token = ctx["repair"]["approval_token"]
        info = ctx["session"].get(f"{API}/public/repair-estimate/{token}", timeout=30)
        assert info.status_code == 200
        data = info.json()
        assert data["number"] == ctx["repair"]["number"] and data["decided"] is False
        assert data["print_fields"]["serial_no"] is False and data["print_fields"]["advance"] is False
        decision = ctx["session"].post(f"{API}/public/repair-estimate/{token}", json={
            "approve": True, "remarks": "Proceed with repair", "name": "TEST Customer",
        }, timeout=30)
        assert decision.status_code == 200 and decision.json()["status"] == "Approved"
        second = ctx["session"].post(f"{API}/public/repair-estimate/{token}", json={"approve": False}, timeout=30)
        assert second.status_code == 400 and "already" in second.json()["detail"].lower()
        detail = get(ctx, f"/repairs/{ctx['repair']['id']}").json()
        assert detail["status"] == "Approved" and detail["approval"]["mode"] == "customer"

    def test_08_repair_run_manual_decision_and_timeline(self, ctx):
        # Use a separate estimate to verify engineer-recorded approval/rejection behavior without overwriting public approval.
        payload = {**ctx["repair_payload"], "complaint": f"{MARKER} manual decision flow", "parts": [], "labour": [], "other_costs": []}
        created = post(ctx, "/repairs", payload).json()
        ctx["repair_ids"].append(created["id"])
        approved = post(ctx, f"/repairs/{created['id']}/status", {"status": "Approved", "remarks": "Approved by phone"})
        assert approved.status_code == 200
        assert approved.json()["approval"]["mode"] == "engineer" and approved.json()["approval"]["remarks"] == "Approved by phone"

        started = post(ctx, f"/repairs/{ctx['repair']['id']}/status", {"status": "Repair in Progress", "remarks": ""})
        assert started.status_code == 200 and started.json()["repair_started_at"]
        completed = post(ctx, f"/repairs/{ctx['repair']['id']}/status", {"status": "Completed", "remarks": "Replaced connector and recalibrated"})
        assert completed.status_code == 200
        final = completed.json()
        assert final["work_done"] == "Replaced connector and recalibrated" and final["repair_completed_at"]
        actions = [h["action"] for h in final["history"]]
        assert "Marked Repair in Progress" in actions and "Marked Completed" in actions

    def test_09_convert_to_invoice_stock_only_catalogue_part(self, ctx):
        job = ctx["repair"]
        response = post(ctx, f"/repairs/{job['id']}/invoice", {})
        assert response.status_code == 200, response.text
        data = response.json()
        invoice = data["invoice"]
        ctx["invoice_ids"].append(invoice["id"])
        ctx["repair_invoice"] = invoice
        assert data["existing"] is False and invoice["repair_id"] == job["id"]
        assert invoice["paid_amount"] == 500 and invoice["status"] == "Partially Paid"
        assert len(invoice["items"]) == 3
        assert invoice["items"][0].get("no_stock") is not True
        assert invoice["items"][1]["no_stock"] is True and invoice["items"][2]["no_stock"] is True
        assert invoice["stock_out"]["lines"] == 1 and invoice["stock_out"]["created_products"] == []
        moves = list(ctx["db"].stock_moves.find({"invoice_id": invoice["id"]}))
        ctx["move_ids"].extend(m["id"] for m in moves)
        assert len(moves) == 1 and moves[0]["product_id"] == ctx["catalogue_product"]["id"] and moves[0]["qty"] == 2
        assert ctx["db"].products.find_one({"name": "Bench diagnosis and repair"}) is None
        assert ctx["db"].products.find_one({"name": "Courier"}) is None
        saved = get(ctx, f"/repairs/{job['id']}").json()
        assert saved["status"] == "Invoiced" and saved["invoice_id"] == invoice["id"]
        assert post(ctx, f"/repairs/{job['id']}/invoice", {}).json()["existing"] is True

    def test_10_processing_create_benchmark_timer_sessions_rework_delivery(self, ctx):
        engineer_id = ctx["users"]["service_engineer"]["id"]
        due = (dt.date.today() - dt.timedelta(days=2)).isoformat()
        payload = {
            "customer_name": f"{MARKER} Customer", "company": "QA Mapping", "project_name": f"{MARKER} Plant Survey",
            "service_type": "Orthomosaic", "engineer_id": engineer_id, "images": 1000, "size_gb": 20,
            "area_sqkm": 1, "sensor": "P1", "complexity": "High", "expected_hours": 0,
            "due_date": due, "input_notes": "QA input", "output_format": "GeoTIFF", "priority": "High",
        }
        response = post(ctx, "/processing", payload)
        assert response.status_code == 200, response.text
        job = response.json()
        ctx["processing"] = job
        ctx["processing_ids"].append(job["id"])
        assert job["number"].startswith("DPJ-") and job["stage"] == "Queued"
        assert job["size_units"] == 2 and job["expected_hours"] == 6.25
        assert get(ctx, f"/processing/{job['id']}").json()["expected_hours"] == 6.25

        started = post(ctx, f"/processing/{job['id']}/timer", {"action": "start"})
        assert started.status_code == 200 and started.json()["stage"] == "Processing" and started.json()["running"] is True
        time.sleep(1.2)
        paused = post(ctx, f"/processing/{job['id']}/timer", {"action": "pause"})
        assert paused.status_code == 200 and paused.json()["running"] is False
        assert len(paused.json()["sessions"]) == 1 and paused.json()["sessions"][0]["seconds"] >= 1
        resumed = post(ctx, f"/processing/{job['id']}/timer", {"action": "start"})
        assert resumed.status_code == 200 and resumed.json()["running"] is True
        time.sleep(1.2)
        finished = post(ctx, f"/processing/{job['id']}/timer", {"action": "finish"})
        assert finished.status_code == 200 and finished.json()["stage"] == "Internal QC"
        assert len(finished.json()["sessions"]) == 2
        manual = post(ctx, f"/processing/{job['id']}/log-time", {"hours": 0.5, "note": "Offline review"})
        assert manual.status_code == 200
        assert len(manual.json()["sessions"]) == 3 and manual.json()["sessions"][-1]["manual"] is True
        efficiency_before = manual.json()["efficiency"]
        rework = post(ctx, f"/processing/{job['id']}/rework", {"reason": "Alignment mismatch", "raised_by": "Internal QC"})
        assert rework.status_code == 200
        rw = rework.json()
        assert rw["stage"] == "Rework" and rw["rework_count"] == 1 and rw["efficiency"] < efficiency_before
        delivered = post(ctx, f"/processing/{job['id']}/stage", {
            "stage": "Delivered", "output_link": "https://example.test/output", "output_notes": "QA delivered",
        })
        assert delivered.status_code == 200
        final = delivered.json()
        assert final["stage"] == "Delivered" and final["output_link"] == "https://example.test/output"
        assert final["output_notes"] == "QA delivered" and final["delivered_at"]
        assert final["late_days"] >= 2 and final["efficiency"] > 0
        assert len(final["sessions"]) == 3
        ctx["processing_final"] = final

    def test_11_processing_analytics_dashboard_and_ai(self, ctx):
        response = get(ctx, "/processing/analytics")
        assert response.status_code == 200
        data = response.json()
        assert {"kpis", "engineers", "types", "projects", "trend", "delayed_jobs", "benchmarks", "formula"}.issubset(data)
        assert data["kpis"]["jobs"] >= 1 and data["kpis"]["delivered"] >= 1
        engineer = next(e for e in data["engineers"] if e["name"] == ctx["users"]["service_engineer"]["name"])
        assert {"jobs", "delivered", "active_hours", "expected_hours", "units", "rework_pct", "late", "efficiency"}.issubset(engineer)
        assert engineer["efficiency"] == ctx["processing_final"]["efficiency"], (
            "Dashboard engineer efficiency must apply the same rework and late-delivery penalties as the job score"
        )
        assert any(t["name"] == "Orthomosaic" for t in data["types"])
        assert any(p["name"] == f"{MARKER} Plant Survey" for p in data["projects"])
        assert "complexity factor" in data["formula"] and "rework" in data["formula"].lower()
        ai = get(ctx, "/processing/insights", params={"refresh": "true"}, timeout=120)
        assert ai.status_code == 200, ai.text
        insight = ai.json()
        assert isinstance(insight.get("headline"), str) and insight["headline"]
        assert isinstance(insight.get("observations"), list)
        assert isinstance(insight.get("watch_outs"), list)
        assert isinstance(insight.get("recommendations"), list)

    def test_12_service_and_sales_create_own_scope_telecaller_denied(self, ctx):
        service_payload = {
            "customer_name": f"{MARKER} Engineer Customer", "equipment": "Engineer equipment",
            "complaint": f"{MARKER} own repair", "parts": [], "labour": [], "other_costs": [],
        }
        own_repair_response = post(ctx, "/repairs", service_payload, "service_engineer")
        assert own_repair_response.status_code == 200, own_repair_response.text
        own_repair = own_repair_response.json()
        ctx["repair_ids"].append(own_repair["id"])
        assert own_repair["created_by"] == ctx["users"]["service_engineer"]["id"]
        service_repairs = get(ctx, "/repairs", "service_engineer").json()
        assert own_repair["id"] in {x["id"] for x in service_repairs}
        assert ctx["repair"]["id"] in {x["id"] for x in service_repairs}  # assigned to engineer

        proc_payload = {
            "customer_name": f"{MARKER} Engineer Customer", "project_name": f"{MARKER} Engineer Project",
            "service_type": "Point cloud", "images": 500, "complexity": "Normal",
        }
        own_proc_response = post(ctx, "/processing", proc_payload, "service_engineer")
        assert own_proc_response.status_code == 200, own_proc_response.text
        own_proc = own_proc_response.json()
        ctx["processing_ids"].append(own_proc["id"])
        assert own_proc["engineer_id"] == ctx["users"]["service_engineer"]["id"]
        assert own_proc["id"] in {x["id"] for x in get(ctx, "/processing", "service_engineer").json()}

        sales_payload = {**service_payload, "customer_name": f"{MARKER} Sales Customer", "complaint": f"{MARKER} sales repair"}
        sales_response = post(ctx, "/repairs", sales_payload, "sales")
        assert sales_response.status_code == 200, sales_response.text
        sales_repair = sales_response.json()
        ctx["repair_ids"].append(sales_repair["id"])
        sales_list = get(ctx, "/repairs", "sales").json()
        assert sales_repair["id"] in {x["id"] for x in sales_list}
        assert own_repair["id"] not in {x["id"] for x in sales_list}
        assert post(ctx, "/processing", proc_payload, "sales").status_code == 403
        assert post(ctx, "/repairs", service_payload, "telecaller").status_code == 403
        assert post(ctx, "/processing", proc_payload, "telecaller").status_code == 403

    def test_13_auto_stop_uses_india_1830_and_pending_resume(self, ctx):
        payload = {
            "customer_name": f"{MARKER} Auto Stop", "project_name": f"{MARKER} Auto Stop Project",
            "service_type": "Other", "images": 100, "complexity": "Normal",
        }
        response = post(ctx, "/processing", payload, "service_engineer")
        assert response.status_code == 200
        job = response.json()
        ctx["processing_ids"].append(job["id"])
        # 12:00 UTC is 17:30 IST. Required India day-end is 18:30 IST = 13:00 UTC.
        yesterday = dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=1)
        started = dt.datetime.combine(yesterday, dt.time(12, 0), tzinfo=dt.timezone.utc)
        ctx["db"].processing_jobs.update_one({"id": job["id"]}, {"$set": {
            "stage": "Processing", "running": True, "running_since": started.isoformat(),
            "active_seconds": 0, "sessions": [], "needs_resume": False,
        }})
        pending = get(ctx, "/processing/pending-resume", "service_engineer")
        assert pending.status_code == 200
        assert job["id"] in {x["id"] for x in pending.json()}
        saved = ctx["db"].processing_jobs.find_one({"id": job["id"]}, {"_id": 0})
        assert saved["running"] is False and saved["needs_resume"] is True
        assert saved["sessions"][-1]["auto_stopped"] is True
        expected_end = dt.datetime.combine(yesterday, dt.time(13, 0), tzinfo=dt.timezone.utc)
        actual_end = dt.datetime.fromisoformat(saved["sessions"][-1]["end"]).astimezone(dt.timezone.utc)
        assert actual_end == expected_end, "6:30 pm cutoff must use the business timezone (Asia/Kolkata), not container UTC"
        assert saved["sessions"][-1]["seconds"] == 3600

    def test_14_normal_invoice_still_issues_stock_and_core_regression(self, ctx):
        product = get(ctx, "/products").json()[1]
        if product["id"] not in ctx["inventory_backups"]:
            ctx["inventory_backups"][product["id"]] = ctx["db"].inventory.find_one({"product_id": product["id"]})
        response = post(ctx, "/documents/invoices", {
            "customer_name": f"{MARKER} Invoice Customer", "email": "qa.invoice@example.test",
            "items": [{"product_id": product["id"], "name": product["name"], "description": "Normal invoice stock regression", "qty": 1, "price": 123, "tax_rate": 18}],
            "discount": 0, "status": "Draft", "notes": MARKER,
        })
        assert response.status_code == 200, response.text
        invoice = response.json()
        ctx["invoice_ids"].append(invoice["id"])
        assert invoice["stock_out"]["lines"] == 1
        move = ctx["db"].stock_moves.find_one({"invoice_id": invoice["id"]})
        assert move is not None and move["product_id"] == product["id"] and move["qty"] == 1
        ctx["move_ids"].append(move["id"])
        assert get(ctx, "/demos").status_code == 200
        assert get(ctx, "/customers").status_code == 200
        assert get(ctx, "/inventory").status_code == 200


    def test_15_email_preview_includes_enabled_notes_and_bank_fields(self, ctx):
        preview = get(ctx, f"/repairs/{ctx['repair']['id']}/email-preview")
        assert preview.status_code == 200
        body = preview.json()["body"]
        assert "TEST customer-facing repair note" in body, "Enabled customer notes are missing from email/print HTML"
        assert "HDFC Bank" in body, "Enabled bank details are missing from email/print HTML"

    def test_16_public_estimate_includes_enabled_notes_and_inspection_fields(self, ctx):
        token = ctx["repair"]["approval_token"]
        response = ctx["session"].get(f"{API}/public/repair-estimate/{token}", timeout=30)
        assert response.status_code == 200
        data = response.json()
        assert data["inspection"] == "Loose power connector"
        assert data.get("notes") == "TEST customer-facing repair note", "Public approval payload omits enabled customer notes"
        assert data.get("bank"), "Public approval payload omits enabled bank details"
