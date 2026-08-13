"""Iteration 9 focused verification for the six repaired service-module defects."""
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
MARKER = "TEST_T1_ITER9"


def read_credentials():
    path = Path("/app/memory/test_credentials.md")
    if not path.exists():
        pytest.skip("Missing /app/memory/test_credentials.md")
    text = path.read_text(encoding="utf-8")
    rows = re.findall(r"\|\s*(Admin|Service Engineer)\s*\|\s*([^|\s]+)\s*\|\s*([^|\s]+)\s*\|", text)
    found = {}
    for role, email, password in rows:
        found.setdefault(role.lower().replace(" ", "_"), (email, password))
    if not {"admin", "service_engineer"}.issubset(found):
        pytest.skip("Admin or Service Engineer credentials are absent")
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
    tokens, users = {}, {}
    for role, (email, password) in read_credentials().items():
        response = session.post(f"{API}/auth/login", json={"email": email, "password": password}, timeout=30)
        if response.status_code != 200:
            pytest.fail(f"{role} authentication failed: {response.status_code} {response.text[:300]}")
        data = response.json()
        assert isinstance(data.get("token"), str) and data["token"]
        tokens[role], users[role] = data["token"], data["user"]

    counter_keys = ["repair", "processing_job", "invoice", "demo", "stock"]
    state = {
        "session": session, "db": db, "tokens": tokens, "users": users,
        "repair_ids": [], "processing_ids": [], "invoice_ids": [], "demo_ids": [],
        "counter_backup": {key: db.counters.find_one({"_id": key}) for key in counter_keys},
        "insight_backup": db.ai_insights.find_one({"_id": "processing"}),
        "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    yield state

    repair_rows = list(db.repair_jobs.find({"id": {"$in": state["repair_ids"]}}, {"number": 1}))
    processing_rows = list(db.processing_jobs.find({"id": {"$in": state["processing_ids"]}}, {"number": 1}))
    invoice_rows = list(db.invoices.find({"id": {"$in": state["invoice_ids"]}}, {"number": 1}))
    demo_rows = list(db.demos.find({"id": {"$in": state["demo_ids"]}}, {"number": 1}))
    refs = [r.get("number", "") for r in repair_rows + processing_rows + invoice_rows + demo_rows]
    refs = [x for x in refs if x]

    db.stock_moves.delete_many({"invoice_id": {"$in": state["invoice_ids"]}})
    db.invoices.delete_many({"id": {"$in": state["invoice_ids"]}})
    db.email_outbox.delete_many({"$or": [
        {"meta.repair_id": {"$in": state["repair_ids"]}},
        {"meta.demo_id": {"$in": state["demo_ids"]}},
        {"meta.number": {"$in": refs}},
    ]})
    db.notifications.delete_many({"$or": [
        {"body": {"$regex": MARKER}}, {"title": {"$regex": MARKER}},
        {"body": {"$regex": "|".join(re.escape(x) for x in refs) if refs else "a^"}},
    ]})
    db.activity_logs.delete_many({"created_at": {"$gte": state["started_at"]}, "$or": [
        {"record": {"$regex": MARKER}}, {"ref": {"$in": refs}},
    ]})
    db.followups.delete_many({"source_demo": {"$in": [r.get("number") for r in demo_rows]}})
    db.demo_bills.delete_many({"demo_id": {"$in": state["demo_ids"]}})
    db.demo_expenses.delete_many({"demo_id": {"$in": state["demo_ids"]}})
    db.demos.delete_many({"id": {"$in": state["demo_ids"]}})
    db.repair_jobs.delete_many({"id": {"$in": state["repair_ids"]}})
    db.processing_jobs.delete_many({"id": {"$in": state["processing_ids"]}})
    if state["insight_backup"] is None:
        db.ai_insights.delete_one({"_id": "processing"})
    else:
        db.ai_insights.replace_one({"_id": "processing"}, state["insight_backup"], upsert=True)
    for key, old in state["counter_backup"].items():
        if old is None:
            db.counters.delete_one({"_id": key})
        else:
            db.counters.replace_one({"_id": key,}, old, upsert=True)

    # Guard against every side effect this suite is required to remove.
    assert db.repair_jobs.count_documents({"id": {"$in": state["repair_ids"]}}) == 0
    assert db.processing_jobs.count_documents({"id": {"$in": state["processing_ids"]}}) == 0
    assert db.invoices.count_documents({"id": {"$in": state["invoice_ids"]}}) == 0
    assert db.demos.count_documents({"id": {"$in": state["demo_ids"]}}) == 0
    mongo.close()


def auth(ctx, role="admin"):
    return {"Authorization": f"Bearer {ctx['tokens'][role]}", "X-App-Origin": BASE_URL}


def get(ctx, path, role="admin", timeout=30, **kwargs):
    return ctx["session"].get(f"{API}{path}", headers=auth(ctx, role), timeout=timeout, **kwargs)


def post(ctx, path, payload, role="admin", timeout=30, **kwargs):
    return ctx["session"].post(f"{API}{path}", headers=auth(ctx, role), json=payload, timeout=timeout, **kwargs)


def patch(ctx, path, payload, role="admin", timeout=30, **kwargs):
    return ctx["session"].patch(f"{API}{path}", headers=auth(ctx, role), json=payload, timeout=timeout, **kwargs)


def hrefs(html):
    return re.findall(r'href=["\']([^"\']+)["\']', html or "")


class TestIteration9ServiceFixes:
    """Public links, revision guard, print parity, IST cutoff, penalised analytics, and regression."""

    def test_01_create_estimate_ai_and_enabled_print_field_parity(self, ctx):
        payload = {
            "customer_name": f"{MARKER} Repair Customer", "company": "QA Services",
            "email": "qa.iter9@example.test", "phone": "9999999999",
            "equipment": "Survey drone controller", "model_no": "I9-M1", "serial_no": "I9-SERIAL",
            "complaint": f"{MARKER} controller loses power intermittently",
            "inspection": "TEST inspection: loose DC connector",
            "diagnosis": "Power connector replacement required",
            "parts": [],
            "labour": [{"description": "TEST labour calibration", "hours": 1.5, "rate": 800, "tax_rate": 18}],
            "other_costs": [{"description": "TEST courier charge", "amount": 200, "tax_rate": 18}],
            "discount": 0, "advance_amount": 0, "warranty_months": 3,
            "notes": "TEST notes: back up controller settings before repair",
            "terms": "TEST repair terms",
            "engineer_id": ctx["users"]["service_engineer"]["id"],
            "print_fields": {key: True for key in [
                "serial_no", "inspection", "diagnosis", "parts", "labour", "other_costs",
                "advance", "warranty", "expected_delivery", "terms", "notes", "bank",
            ]},
        }
        response = post(ctx, "/repairs", payload)
        assert response.status_code == 200, response.text
        job = response.json()
        ctx["repair_ids"].append(job["id"])
        ctx["repair"], ctx["repair_payload"] = job, payload
        assert job["subtotal"] == 1400 and job["tax_total"] == 252 and job["total"] == 1652

        suggestion = post(ctx, "/repairs/ai-suggest", {
            "equipment": payload["equipment"], "model_no": payload["model_no"],
            "complaint": payload["complaint"], "inspection": payload["inspection"],
        }, timeout=120)
        assert suggestion.status_code == 200, suggestion.text
        ai = suggestion.json()
        assert isinstance(ai.get("diagnosis"), str) and ai["diagnosis"].strip()
        assert isinstance(ai.get("labour"), list)

        preview = get(ctx, f"/repairs/{job['id']}/email-preview")
        assert preview.status_code == 200, preview.text
        body = preview.json()["body"]
        settings = ctx["db"].settings.find_one({"_id": "app"}) or {}
        bank_name = ((settings.get("bank") or {}).get("bank_name") or "").strip()
        for text in (payload["inspection"], payload["notes"]):
            assert text in body
        if bank_name:
            assert bank_name in body
        public = ctx["session"].get(f"{API}/public/repair-estimate/{job['approval_token']}", timeout=30)
        assert public.status_code == 200
        data = public.json()
        assert data["inspection"] == payload["inspection"] and data["notes"] == payload["notes"]
        assert data.get("bank") == settings.get("bank")
        internal = get(ctx, f"/repairs/{job['id']}").json()
        assert internal["inspection"] == payload["inspection"] and internal["notes"] == payload["notes"]
        assert internal.get("bank") == settings.get("bank")

    def test_02_email_and_outbox_exact_public_link_opens_without_login(self, ctx):
        job = ctx["repair"]
        preview = get(ctx, f"/repairs/{job['id']}/email-preview")
        mail = preview.json()
        approval_links = [x for x in hrefs(mail["body"]) if "/estimate/" in x]
        assert approval_links == [f"{BASE_URL}/estimate/{job['approval_token']}"]
        sent = post(ctx, f"/repairs/{job['id']}/email", mail)
        assert sent.status_code == 200, sent.text
        assert sent.json()["status"] in {"outbox", "sent"}
        outbox = get(ctx, "/email-outbox").json()
        row = next(x for x in outbox if (x.get("meta") or {}).get("repair_id") == job["id"])
        outbox_links = [x for x in hrefs(row["body"]) if "/estimate/" in x]
        assert outbox_links == approval_links
        # Exact customer-facing href in a session with no token must render the React public route.
        fresh = requests.Session()
        page = fresh.get(approval_links[0], timeout=30, allow_redirects=True)
        assert page.status_code == 200 and "Megatronix Vision" in page.text
        assert get(ctx, f"/repairs/{job['id']}").json()["status"] == "Sent"
        ctx["approval_link"] = approval_links[0]

    def test_03_sent_revision_reason_is_required_then_rev1_is_saved(self, ctx):
        job, base = ctx["repair"], ctx["repair_payload"]
        rejected = patch(ctx, f"/repairs/{job['id']}", {
            **base, "diagnosis": "Changed without reason", "revision_reason": "",
        })
        assert rejected.status_code == 400
        assert "why" in rejected.json()["detail"].lower()
        unchanged = get(ctx, f"/repairs/{job['id']}").json()
        assert unchanged["rev"] == 0 and unchanged["diagnosis"] == base["diagnosis"]

        accepted = patch(ctx, f"/repairs/{job['id']}", {
            **base, "diagnosis": "Revised diagnosis for Rev 1", "revision_reason": "Customer asked for detail",
        })
        assert accepted.status_code == 200, accepted.text
        revised = accepted.json()
        assert revised["rev"] == 1 and revised["diagnosis"] == "Revised diagnosis for Rev 1"
        assert revised["revisions"][-1]["reason"] == "Customer asked for detail"
        assert revised["revisions"][-1]["status"] == "Sent"

    def test_04_exact_public_link_records_approval_and_disabled_fields_disappear(self, ctx):
        job = ctx["repair"]
        token = job["approval_token"]
        fresh = requests.Session()
        info = fresh.get(f"{API}/public/repair-estimate/{token}", timeout=30)
        assert info.status_code == 200 and info.json()["decided"] is False
        decision = fresh.post(f"{API}/public/repair-estimate/{token}", json={
            "approve": True, "remarks": "Approved through exact email URL", "name": "Iteration 9 Customer",
        }, timeout=30)
        assert decision.status_code == 200 and decision.json()["status"] == "Approved"
        saved = get(ctx, f"/repairs/{job['id']}").json()
        assert saved["status"] == "Approved" and saved["approval"]["mode"] == "customer"

        fields = dict(saved["print_fields"])
        fields.update({"inspection": False, "notes": False, "bank": False})
        toggled = post(ctx, f"/repairs/{job['id']}/print-fields", {"print_fields": fields})
        assert toggled.status_code == 200
        preview = get(ctx, f"/repairs/{job['id']}/email-preview").json()["body"]
        assert ctx["repair_payload"]["inspection"] not in preview
        assert ctx["repair_payload"]["notes"] not in preview
        public = fresh.get(f"{API}/public/repair-estimate/{token}", timeout=30).json()
        assert public["print_fields"]["inspection"] is False
        assert public["print_fields"]["notes"] is False
        assert public["print_fields"]["bank"] is False

    def test_05_repair_completion_invoice_has_no_service_products_or_stock_moves(self, ctx):
        job = ctx["repair"]
        assert post(ctx, f"/repairs/{job['id']}/status", {"status": "Repair in Progress", "remarks": ""}).status_code == 200
        completed = post(ctx, f"/repairs/{job['id']}/status", {
            "status": "Completed", "remarks": "Connector repaired and controller calibrated",
        })
        assert completed.status_code == 200 and completed.json()["work_done"]
        names = ["TEST labour calibration", "TEST courier charge"]
        before = {name: ctx["db"].products.count_documents({"name": name}) for name in names}
        invoice_response = post(ctx, f"/repairs/{job['id']}/invoice", {})
        assert invoice_response.status_code == 200, invoice_response.text
        invoice = invoice_response.json()["invoice"]
        ctx["invoice_ids"].append(invoice["id"])
        assert len(invoice["items"]) == 2 and all(x.get("no_stock") is True for x in invoice["items"])
        assert invoice["stock_out"]["lines"] == 0 and invoice["stock_out"]["created_products"] == []
        assert ctx["db"].stock_moves.count_documents({"invoice_id": invoice["id"]}) == 0
        for name in names:
            assert ctx["db"].products.count_documents({"name": name}) == before[name]

    def test_06_demo_feedback_outbox_link_uses_public_origin_and_opens(self, ctx):
        demo_payload = {
            "kind": "Demo", "customer_name": f"{MARKER} Demo Customer", "company_name": "QA Demo Co",
            "contact_person": "QA Attendee", "contact_email": "qa.feedback@example.test",
            "mode": "Online", "location": "Video call", "proposed_start": "2026-08-20",
            "proposed_end": "2026-08-20", "days": 1,
            "assigned_to_ids": [ctx["users"]["admin"]["id"]], "agenda": f"{MARKER} feedback link",
            "notify_customer": False,
        }
        created = post(ctx, "/demos", demo_payload)
        assert created.status_code == 200, created.text
        demo = created.json()
        ctx["demo_ids"].append(demo["id"])
        complete = post(ctx, f"/demos/{demo['id']}/complete", {
            "attendees": [{"name": "QA Attendee", "designation": "Manager", "email": "qa.feedback@example.test", "phone": ""}],
            "actual_days": 1, "summary": f"{MARKER} completed", "performance": "Good",
            "outcome": "Follow-up required", "request_feedback": True,
        })
        assert complete.status_code == 200, complete.text
        expected = f"{BASE_URL}/feedback/{demo['feedback_token']}"
        assert complete.json()["email"]["meta"]["link"] == expected
        outbox = get(ctx, "/email-outbox").json()
        row = next(x for x in outbox if (x.get("meta") or {}).get("demo_id") == demo["id"])
        assert row["meta"]["link"] == expected and expected in row["body"]
        fresh = requests.Session()
        public_page = fresh.get(expected, timeout=30, allow_redirects=True)
        assert public_page.status_code == 200 and "Megatronix Vision" in public_page.text
        form = fresh.get(f"{API}/public/demo-feedback/{demo['feedback_token']}", timeout=30)
        assert form.status_code == 200 and form.json()["number"] == demo["number"]
        ctx["feedback_link"] = expected

    def test_07_ist_autostop_closes_at_1830_and_lists_pending_resume(self, ctx):
        created = post(ctx, "/processing", {
            "customer_name": f"{MARKER} Auto Stop Customer", "project_name": f"{MARKER} Auto Stop",
            "service_type": "Other", "engineer_id": ctx["users"]["service_engineer"]["id"],
            "images": 100, "complexity": "Normal",
        }, role="service_engineer")
        assert created.status_code == 200, created.text
        job = created.json()
        ctx["processing_ids"].append(job["id"])
        yesterday = dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=1)
        start = dt.datetime.combine(yesterday, dt.time(12, 0), tzinfo=dt.timezone.utc)  # 17:30 IST
        ctx["db"].processing_jobs.update_one({"id": job["id"]}, {"$set": {
            "stage": "Processing", "running": True, "running_since": start.isoformat(),
            "active_seconds": 0, "sessions": [], "needs_resume": False,
            "created_at": "2020-01-01T00:00:00+00:00",
        }})
        pending = get(ctx, "/processing/pending-resume", role="service_engineer")
        assert pending.status_code == 200
        row = next(x for x in pending.json() if x["id"] == job["id"])
        assert row["active_hours"] == 1.0
        saved = ctx["db"].processing_jobs.find_one({"id": job["id"]}, {"_id": 0})
        session = saved["sessions"][-1]
        expected_end = dt.datetime.combine(yesterday, dt.time(13, 0), tzinfo=dt.timezone.utc)  # 18:30 IST
        assert dt.datetime.fromisoformat(session["end"]).astimezone(dt.timezone.utc) == expected_end
        assert session["seconds"] == 3600 and session["auto_stopped"] is True
        assert saved["running"] is False and saved["needs_resume"] is True

    def test_08_processing_penalised_efficiency_matches_job_kpi_and_every_row(self, ctx):
        created = post(ctx, "/processing", {
            "customer_name": f"{MARKER} Analytics Customer", "project_name": f"{MARKER} Analytics Project",
            "service_type": "Orthomosaic", "engineer_id": ctx["users"]["admin"]["id"],
            "images": 500, "complexity": "Normal", "expected_hours": 1,
            "due_date": (dt.date.today() - dt.timedelta(days=5)).isoformat(),
        })
        assert created.status_code == 200, created.text
        job = created.json()
        ctx["processing_ids"].append(job["id"])
        started = post(ctx, f"/processing/{job['id']}/timer", {"action": "start"})
        assert started.status_code == 200 and started.json()["running"] is True
        time.sleep(1.1)
        paused = post(ctx, f"/processing/{job['id']}/timer", {"action": "pause"})
        assert paused.status_code == 200 and paused.json()["sessions"]
        # Make the score deterministic: 1 allowed hour / 1 active hour, then -12% rework and -20% >3-day delay.
        ctx["db"].processing_jobs.update_one({"id": job["id"]}, {"$set": {"active_seconds": 3600}})
        rework = post(ctx, f"/processing/{job['id']}/rework", {"reason": f"{MARKER} alignment correction"})
        assert rework.status_code == 200 and rework.json()["rework_count"] == 1
        delivered = post(ctx, f"/processing/{job['id']}/stage", {
            "stage": "Delivered", "output_link": "https://example.test/iter9-output", "output_notes": "QA delivered",
        })
        assert delivered.status_code == 200, delivered.text
        final = delivered.json()
        assert final["late_days"] >= 5 and final["efficiency"] == 70
        ctx["processing_final"] = final

        analytics = get(ctx, "/processing/analytics")
        assert analytics.status_code == 200
        data = analytics.json()
        engineer = next(x for x in data["engineers"] if x["name"] == job["engineer_name"])
        service_type = next(x for x in data["types"] if x["name"] == job["service_type"])
        month = next(x for x in data["trend"] if x["name"] == job["created_at"][:7])
        assert data["kpis"]["avg_efficiency"] == final["efficiency"]
        assert engineer["efficiency"] == final["efficiency"]
        assert service_type["efficiency"] == final["efficiency"]
        assert month["efficiency"] == final["efficiency"]

        insight = get(ctx, "/processing/insights", timeout=120, params={"refresh": "true"})
        assert insight.status_code == 200, insight.text
        ai = insight.json()
        assert isinstance(ai.get("headline"), str) and ai["headline"].strip()
        assert isinstance(ai.get("recommendations"), list)
