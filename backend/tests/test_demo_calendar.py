"""Iteration 6 API tests for demo calendar, clash detection, role scope, and cleanup."""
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
MARKER = "TEST_QA_ITERATION_6"


def read_credentials():
    path = Path("/app/memory/test_credentials.md")
    if not path.exists():
        pytest.skip("Missing /app/memory/test_credentials.md")
    text = path.read_text(encoding="utf-8")
    rows = re.findall(r"\|\s*(Admin|Sales|Telecaller)\s*\|\s*([^|\s]+)\s*\|\s*([^|\s]+)\s*\|", text)
    found = {}
    for role, email, password in rows:
        found.setdefault(role.lower(), (email, password))
    if not {"admin", "sales", "telecaller"}.issubset(found):
        pytest.skip("Admin, Sales, or Telecaller credentials are missing")
    return found


def clean_test_records(db):
    demos = list(db.demos.find({"agenda": {"$regex": f"^{MARKER}"}}, {"id": 1, "number": 1}))
    ids = [row["id"] for row in demos]
    numbers = [row.get("number", "") for row in demos]
    if ids:
        db.demo_bills.delete_many({"demo_id": {"$in": ids}})
        db.demo_expenses.delete_many({"demo_id": {"$in": ids}})
        db.demos.delete_many({"id": {"$in": ids}})
    if numbers:
        db.followups.delete_many({"source_demo": {"$in": numbers}})
        db.email_outbox.delete_many({"$or": [{"meta.demo_id": {"$in": ids}}, {"meta.number": {"$in": numbers}}]})
        db.notifications.delete_many({"body": {"$regex": "|".join(re.escape(n) for n in numbers)}})
        db.activity_logs.delete_many({"ref": {"$in": numbers}})


@pytest.fixture(scope="module")
def calendar_ctx():
    if not BASE_URL:
        pytest.fail("REACT_APP_BACKEND_URL is missing")
    mongo_url, db_name = BACKEND_ENV.get("MONGO_URL"), BACKEND_ENV.get("DB_NAME")
    if not mongo_url or not db_name:
        pytest.fail("Mongo cleanup configuration is missing")
    mongo = MongoClient(mongo_url)
    db = mongo[db_name]
    clean_test_records(db)

    session = requests.Session()
    session.headers.update({"Content-Type": "application/json"})
    credentials = read_credentials()
    tokens, users = {}, {}
    for role, (email, password) in credentials.items():
        response = session.post(f"{API}/auth/login", json={"email": email, "password": password}, timeout=30)
        if response.status_code != 200:
            pytest.fail(f"{role} login failed: {response.status_code} {response.text[:300]}")
        body = response.json()
        assert isinstance(body.get("token"), str) and body["token"]
        tokens[role], users[role] = body["token"], body["user"]

    ctx = {"session": session, "tokens": tokens, "users": users, "db": db}
    yield ctx
    clean_test_records(db)
    mongo.close()


def headers(ctx, role="admin"):
    return {"Authorization": f"Bearer {ctx['tokens'][role]}"}


def api_get(ctx, path, role="admin", **kwargs):
    return ctx["session"].get(f"{API}{path}", headers=headers(ctx, role), timeout=30, **kwargs)


def api_post(ctx, path, payload, role="admin", **kwargs):
    return ctx["session"].post(f"{API}{path}", headers=headers(ctx, role), json=payload, timeout=30, **kwargs)


def create_demo(ctx, suffix, staff_id, start, end, travel_start=None, travel_end=None, mode="On-site"):
    payload = {
        "kind": "Demo",
        "customer_name": f"{MARKER}_{suffix}",
        "company_name": "QA Calendar Company",
        "contact_person": "QA Tester",
        "contact_email": "",
        "mode": mode,
        "location": "QA Calendar Venue",
        "proposed_start": start,
        "proposed_end": end,
        "days": 1,
        "travel_start": travel_start if travel_start is not None else (start if mode == "On-site" else ""),
        "travel_end": travel_end if travel_end is not None else (end if mode == "On-site" else ""),
        "assigned_to_ids": [staff_id],
        "agenda": f"{MARKER}_{suffix}",
        "notify_customer": False,
    }
    response = api_post(ctx, "/demos", payload)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["customer_name"] == payload["customer_name"]
    assert isinstance(data["id"], str) and data["id"]
    return data


class TestDemoCalendarIteration6:
    """Calendar and clash API behavior, including persistence, cancellation, overlap, and role scope."""

    def test_01_create_overlap_fixture_and_verify_persistence(self, calendar_ctx):
        ctx = calendar_ctx
        rohan = ctx["users"]["sales"]
        admin = ctx["users"]["admin"]
        a = create_demo(ctx, "A", rohan["id"], "2030-01-10", "2030-01-12", "2030-01-09", "2030-01-13")
        b = create_demo(ctx, "B", rohan["id"], "2030-01-11", "2030-01-11")
        other = create_demo(ctx, "OTHER_STAFF", admin["id"], "2030-01-11", "2030-01-11")
        cancelled = create_demo(ctx, "CANCELLED", rohan["id"], "2030-01-11", "2030-01-11")
        cancel_response = api_post(ctx, f"/demos/{cancelled['id']}/cancel", {"remarks": "QA cancellation"})
        assert cancel_response.status_code == 200, cancel_response.text
        assert cancel_response.json()["status"] == "Cancelled"
        ctx.update({"a": a, "b": b, "other": other, "cancelled": cancelled})

        for expected in (a, b, other, cancelled):
            response = api_get(ctx, f"/demos/{expected['id']}")
            assert response.status_code == 200
            saved = response.json()
            assert saved["id"] == expected["id"]
            assert saved["customer_name"] == expected["customer_name"]

    def test_02_admin_calendar_fields_cancel_exclusion_and_pairwise_clashes(self, calendar_ctx):
        ctx = calendar_ctx
        response = api_get(ctx, "/demos/calendar", params={"date_from": "2030-01-01", "date_to": "2030-01-31"})
        assert response.status_code == 200, response.text
        rows = response.json()
        by_id = {row["id"]: row for row in rows}
        assert {ctx["a"]["id"], ctx["b"]["id"], ctx["other"]["id"]}.issubset(by_id)
        assert ctx["cancelled"]["id"] not in by_id

        a, b, other = by_id[ctx["a"]["id"]], by_id[ctx["b"]["id"]], by_id[ctx["other"]["id"]]
        assert a["start"] == "2030-01-10" and a["end"] == "2030-01-12"
        assert a["travel_start"] == "2030-01-09" and a["travel_end"] == "2030-01-13"
        assert ctx["b"]["number"] in a["clash_with"] and ctx["a"]["number"] in b["clash_with"]
        assert "Rohan Mehta" in a["clash_people"] and "Rohan Mehta" in b["clash_people"]
        assert other["clash_with"] == [] and other["clash_people"] == []
        for row in (a, b, other):
            assert isinstance(row["assigned_to_names"], list)
            assert isinstance(row["clash_with"], list)

    def test_03_calendar_returns_session_that_encloses_requested_window(self, calendar_ctx):
        """A session touching the window must be returned even if neither endpoint falls inside it."""
        ctx = calendar_ctx
        response = api_get(ctx, "/demos/calendar", params={"date_from": "2030-01-11", "date_to": "2030-01-11"})
        assert response.status_code == 200, response.text
        ids = {row["id"] for row in response.json()}
        assert ctx["a"]["id"] in ids, "Multi-day session enclosing the requested day was omitted"

    def test_04_clashes_share_staff_overlap_cancel_and_exclude(self, calendar_ctx):
        ctx = calendar_ctx
        rohan_id = ctx["users"]["sales"]["id"]
        response = api_get(ctx, "/demos/clashes", params={"start": "2030-01-11", "end": "2030-01-11", "staff": rohan_id})
        assert response.status_code == 200, response.text
        rows = response.json()
        ids = {row["id"] for row in rows}
        assert {ctx["a"]["id"], ctx["b"]["id"]}.issubset(ids)
        assert ctx["cancelled"]["id"] not in ids and ctx["other"]["id"] not in ids
        for row in rows:
            assert row["people"] == ["Rohan Mehta"]
            assert row["start"] <= "2030-01-11" <= row["end"]

        excluded = api_get(ctx, "/demos/clashes", params={
            "start": "2030-01-11", "end": "2030-01-11", "staff": rohan_id, "exclude": ctx["a"]["id"]
        })
        assert excluded.status_code == 200
        excluded_ids = {row["id"] for row in excluded.json()}
        assert ctx["a"]["id"] not in excluded_ids and ctx["b"]["id"] in excluded_ids

    def test_05_calendar_role_scope_sales_own_telecaller_everyone(self, calendar_ctx):
        ctx = calendar_ctx
        params = {"date_from": "2030-01-01", "date_to": "2030-01-31"}
        sales = api_get(ctx, "/demos/calendar", "sales", params=params)
        tele = api_get(ctx, "/demos/calendar", "telecaller", params=params)
        assert sales.status_code == tele.status_code == 200
        sales_ids = {row["id"] for row in sales.json()}
        tele_ids = {row["id"] for row in tele.json()}
        assert {ctx["a"]["id"], ctx["b"]["id"]}.issubset(sales_ids)
        assert ctx["other"]["id"] not in sales_ids and ctx["cancelled"]["id"] not in sales_ids
        assert {ctx["a"]["id"], ctx["b"]["id"], ctx["other"]["id"]}.issubset(tele_ids)
        assert ctx["cancelled"]["id"] not in tele_ids

    def test_06_clashes_respects_sales_record_scope(self, calendar_ctx):
        """Sales sees genuine own clashes but cannot probe another user's booking; Admin remains global."""
        ctx = calendar_ctx
        admin_id = ctx["users"]["admin"]["id"]
        rohan_id = ctx["users"]["sales"]["id"]

        hidden = api_get(ctx, "/demos/clashes", "sales", params={
            "start": "2030-01-11", "end": "2030-01-11", "staff": admin_id
        })
        assert hidden.status_code == 200, hidden.text
        assert ctx["other"]["id"] not in {row["id"] for row in hidden.json()}

        own = api_get(ctx, "/demos/clashes", "sales", params={
            "start": "2030-01-11", "end": "2030-01-11", "staff": rohan_id
        })
        assert own.status_code == 200, own.text
        own_ids = {row["id"] for row in own.json()}
        assert {ctx["a"]["id"], ctx["b"]["id"]}.issubset(own_ids)
        assert ctx["cancelled"]["id"] not in own_ids and ctx["other"]["id"] not in own_ids

        admin_global = api_get(ctx, "/demos/clashes", "admin", params={
            "start": "2030-01-11", "end": "2030-01-11", "staff": admin_id
        })
        assert admin_global.status_code == 200, admin_global.text
        assert ctx["other"]["id"] in {row["id"] for row in admin_global.json()}
