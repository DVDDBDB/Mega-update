"""Iteration 12 API coverage for document additional charges, learning, AI and profitability."""
import copy
import datetime as dt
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
MARKER = "TEST_T1_CHARGE"
STANDARD_NAMES = [
    "Freight / Shipping Charges", "Drawing / Design Charges", "Packing Charges",
    "Installation Charges", "Training / Demo Charges", "Travel / Conveyance Charges",
    "Handling Charges", "Insurance Charges", "Other Charges",
]


def credentials():
    path = Path("/app/memory/test_credentials.md")
    if not path.exists():
        pytest.skip("Missing /app/memory/test_credentials.md")
    text = path.read_text(encoding="utf-8")
    match = re.search(r"\|\s*Admin\s*\|\s*([^|\s]+)\s*\|\s*([^|\s]+)\s*\|", text)
    if not match:
        pytest.skip("Admin credentials are absent")
    return match.groups()


@pytest.fixture(scope="class")
def ctx():
    if not BASE_URL:
        pytest.fail("REACT_APP_BACKEND_URL is missing")
    email, password = credentials()
    session = requests.Session()
    session.headers.update({"Content-Type": "application/json", "X-App-Origin": BASE_URL})
    login = session.post(f"{API}/auth/login", json={"email": email, "password": password}, timeout=30)
    if login.status_code != 200:
        pytest.fail(f"Admin authentication failed: {login.status_code} {login.text[:300]}")
    body = login.json()
    assert isinstance(body.get("token"), str) and body["token"]
    session.headers.update({"Authorization": f"Bearer {body['token']}"})

    mongo = MongoClient(BACKEND_ENV.get("MONGO_URL"))
    db = mongo[BACKEND_ENV.get("DB_NAME")]
    product = db.products.find_one({}, {"_id": 0})
    assert product, "Seed product required for invoice stock regression"
    inventory_backup = db.inventory.find_one({"product_id": product["id"]})
    counters = {key: db.counters.find_one({"_id": key}) for key in ("quotation", "invoice", "proforma", "stock")}
    usage = list(db.charge_usage.find({}))
    baseline = {
        "quotations": db.quotations.count_documents({}),
        "invoices": db.invoices.count_documents({}),
        "proformas": db.proformas.count_documents({}),
        "stock_moves": db.stock_moves.count_documents({}),
    }
    state = {
        "session": session, "db": db, "product": product, "inventory_backup": inventory_backup,
        "counter_backup": counters, "usage_backup": usage, "baseline": baseline,
        "quotation_ids": [], "invoice_ids": [], "proforma_ids": [], "numbers": [],
        "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    yield state

    # Restore all shared records touched by tests, including learning and numbering state.
    db.stock_moves.delete_many({"invoice_id": {"$in": state["invoice_ids"]}})
    if inventory_backup is None:
        db.inventory.delete_one({"product_id": product["id"]})
    else:
        db.inventory.replace_one({"product_id": product["id"]}, inventory_backup, upsert=True)
    db.quotations.delete_many({"id": {"$in": state["quotation_ids"]}})
    db.invoices.delete_many({"id": {"$in": state["invoice_ids"]}})
    db.proformas.delete_many({"id": {"$in": state["proforma_ids"]}})
    db.charge_usage.delete_many({})
    if usage:
        db.charge_usage.insert_many(usage)
    for key, old in counters.items():
        if old is None:
            db.counters.delete_one({"_id": key})
        else:
            db.counters.replace_one({"_id": key}, old, upsert=True)
    db.activity_logs.delete_many({"created_at": {"$gte": state["started_at"]}, "ref": {"$in": state["numbers"]}})
    db.notifications.delete_many({"body": {"$regex": MARKER}})
    assert db.quotations.count_documents({}) == baseline["quotations"]
    assert db.invoices.count_documents({}) == baseline["invoices"]
    assert db.proformas.count_documents({}) == baseline["proformas"]
    assert db.stock_moves.count_documents({}) == baseline["stock_moves"]
    mongo.close()


def get(ctx, path, **kwargs):
    return ctx["session"].get(f"{API}{path}", timeout=30, **kwargs)


def post(ctx, path, payload, timeout=30, **kwargs):
    return ctx["session"].post(f"{API}{path}", json=payload, timeout=timeout, **kwargs)


def patch(ctx, path, payload):
    return ctx["session"].patch(f"{API}{path}", json=payload, timeout=30)


def item(ctx, price=20000, name=None):
    p = ctx["product"]
    return {
        "product_id": p["id"], "name": name or p["name"], "description": MARKER,
        "qty": 1, "price": price, "tax_rate": 18,
    }


def create_doc(ctx, kind, charges=None, discount=0, price=20000, name=None):
    payload = {
        "customer_name": f"{MARKER} Customer", "company": f"{MARKER} Co",
        "email": "charges.qa@example.test", "date": dt.date.today().isoformat(),
        "items": [item(ctx, price, name)], "charges": charges or [],
        "discount": discount, "status": "Draft", "notes": MARKER,
    }
    response = post(ctx, f"/documents/{kind}", payload)
    assert response.status_code == 200, response.text
    doc = response.json()
    ctx[f"{kind[:-1]}_ids"].append(doc["id"])
    ctx["numbers"].append(doc["number"])
    return payload, doc


class TestAdditionalCharges:
    """Charge calculations, persistence, catalogue learning, AI suggestions and legacy regressions."""

    def test_01_root_catalogue_and_auth(self, ctx):
        root = get(ctx, "/")
        assert root.status_code == 200 and isinstance(root.json(), dict)
        response = get(ctx, "/charge-catalogue")
        assert response.status_code == 200, response.text
        rows = response.json()
        assert isinstance(rows, list)
        by_name = {row["name"]: row for row in rows}
        assert set(STANDARD_NAMES).issubset(by_name)
        for name in STANDARD_NAMES:
            row = by_name[name]
            assert isinstance(row["count"], int) and row["count"] >= 0
            assert row["kind"] in {"fixed", "percent"}
            assert isinstance(row["taxable"], bool)
            assert row["standard"] is True

    def test_02_fixed_charge_exact_totals_and_persistence(self, ctx):
        freight = {
            "name": "Freight / Shipping Charges", "kind": "fixed", "value": 1500,
            "taxable": True, "tax_rate": 18, "remarks": "Internal freight vendor",
            "show_on_print": True, "cost_amount": 1200,
        }
        _, doc = create_doc(ctx, "quotations", [freight], discount=500)
        assert doc["subtotal"] == 20000
        assert doc["charges_total"] == 1500
        assert doc["tax_total"] == 3870
        assert doc["total"] == 24870
        assert doc["charges"] == [freight]
        saved = get(ctx, f"/documents/quotations/{doc['id']}")
        assert saved.status_code == 200, saved.text
        stored = saved.json()["doc"]
        assert stored["subtotal"] == 20000 and stored["charges_total"] == 1500
        assert stored["tax_total"] == 3870 and stored["total"] == 24870
        assert stored["charges"][0]["remarks"] == "Internal freight vendor"
        ctx["fixed_quote"] = stored

    def test_03_percent_uses_item_subtotal_and_non_taxable_adds_no_tax(self, ctx):
        handling = {
            "name": "Handling Charges", "kind": "percent", "value": 2,
            "taxable": False, "tax_rate": 0, "remarks": "", "show_on_print": False,
            "cost_amount": 0,
        }
        _, doc = create_doc(ctx, "quotations", [handling], discount=500)
        assert doc["subtotal"] == 20000
        assert doc["charges_total"] == 400
        assert doc["tax_total"] == 3600
        assert doc["total"] == 23500
        assert doc["charges"][0]["show_on_print"] is False

    def test_04_learning_orders_used_names_and_prefills_last_settings(self, ctx):
        before = {r["name"]: r["count"] for r in get(ctx, "/charge-catalogue").json()}
        packing = {
            "name": "Packing Charges", "kind": "percent", "value": 1.5,
            "taxable": False, "tax_rate": 0, "remarks": "", "show_on_print": True,
            "cost_amount": 500,
        }
        freight = {
            "name": "Freight / Shipping Charges", "kind": "fixed", "value": 800,
            "taxable": True, "tax_rate": 12, "remarks": "", "show_on_print": True,
            "cost_amount": 1200,
        }
        create_doc(ctx, "quotations", [freight, packing], price=10000)
        rows = get(ctx, "/charge-catalogue").json()
        by_name = {r["name"]: r for r in rows}
        assert by_name[freight["name"]]["count"] == before.get(freight["name"], 0) + 1
        assert by_name[packing["name"]]["count"] == before.get(packing["name"], 0) + 1
        assert by_name[freight["name"]]["kind"] == "fixed"
        assert by_name[freight["name"]]["value"] == 800
        assert by_name[freight["name"]]["taxable"] is True
        assert by_name[freight["name"]]["tax_rate"] == 12
        assert by_name[packing["name"]]["kind"] == "percent"
        assert by_name[packing["name"]]["value"] == 1.5
        assert by_name[packing["name"]]["taxable"] is False
        assert by_name[packing["name"]]["tax_rate"] == 0
        used_counts = [r["count"] for r in rows]
        assert used_counts == sorted(used_counts, reverse=True)

    def test_05_ai_is_suggestion_only_and_returns_relevant_shape(self, ctx):
        before = {
            "quotations": ctx["db"].quotations.count_documents({}),
            "invoices": ctx["db"].invoices.count_documents({}),
            "usage": list(ctx["db"].charge_usage.find({})),
        }
        response = post(ctx, "/charge-suggest", {
            "kind": "quotations", "customer_name": f"{MARKER} AI Customer",
            "subtotal": 150000,
            "items": [
                {"name": "Survey drone", "qty": 1, "price": 140000, "tax_rate": 18},
                {"name": "Drone operator training", "qty": 1, "price": 10000, "tax_rate": 18},
            ],
        }, timeout=120)
        assert response.status_code == 200, response.text
        data = response.json()
        suggestions = data.get("suggestions")
        assert isinstance(suggestions, list) and 1 <= len(suggestions) <= 4
        for suggestion in suggestions:
            assert suggestion["name"] in STANDARD_NAMES
            assert suggestion["kind"] in {"fixed", "percent"}
            assert isinstance(suggestion["reason"], str) and suggestion["reason"].strip()
            assert isinstance(suggestion["value"], (int, float))
        assert ctx["db"].quotations.count_documents({}) == before["quotations"]
        assert ctx["db"].invoices.count_documents({}) == before["invoices"]
        assert list(ctx["db"].charge_usage.find({})) == before["usage"]

    def test_06_invoice_two_charges_and_profitability_cost_trail(self, ctx):
        charges = [
            {"name": "Freight / Shipping Charges", "kind": "fixed", "value": 1500,
             "taxable": True, "tax_rate": 18, "remarks": "Carrier actual", "show_on_print": True,
             "cost_amount": 1200},
            {"name": "Packing Charges", "kind": "fixed", "value": 800,
             "taxable": False, "tax_rate": 0, "remarks": "Packing actual", "show_on_print": True,
             "cost_amount": 500},
        ]
        _, doc = create_doc(ctx, "invoices", charges, discount=0, price=10000)
        assert doc["subtotal"] == 10000 and doc["charges_total"] == 2300
        assert doc["tax_total"] == 2070 and doc["total"] == 14370
        saved = get(ctx, f"/documents/invoices/{doc['id']}").json()["doc"]
        assert saved["charges"] == charges
        row_response = get(ctx, f"/profit/invoice/{doc['id']}")
        assert row_response.status_code == 200, row_response.text
        row = row_response.json()
        assert row["revenue"] == 12300
        assert row["freight"] >= 1200
        assert row["other"] == 500
        charge_lines = [x for x in row["trail"]["expenses"] if x["source"] == "invoice charge"]
        assert len(charge_lines) == 2
        by_category = {x["category"]: x for x in charge_lines}
        assert by_category["Freight / Shipping Charges"]["charged"] == 1200
        assert by_category["Packing Charges"]["charged"] == 500
        assert all(x["how"] == "actual cost entered against the charge on this invoice" for x in charge_lines)
        ctx["invoice"] = doc

    def test_07_no_charge_edit_proforma_and_existing_document_regression(self, ctx):
        payload, quote = create_doc(ctx, "quotations", [], discount=250, price=5000)
        original = (quote["subtotal"], quote["charges_total"], quote["tax_total"], quote["total"])
        payload["notes"] = f"{MARKER} edited without charges"
        updated = patch(ctx, f"/documents/quotations/{quote['id']}", payload)
        assert updated.status_code == 200, updated.text
        body = updated.json()
        assert body["charges"] == []
        assert (body["subtotal"], body["charges_total"], body["tax_total"], body["total"]) == original

        _, proforma = create_doc(ctx, "proformas", [], price=7500)
        assert proforma["charges"] == [] and proforma["charges_total"] == 0
        fetched = get(ctx, f"/documents/proformas/{proforma['id']}")
        preview = get(ctx, f"/documents/proformas/{proforma['id']}/email-preview")
        assert fetched.status_code == 200 and fetched.json()["doc"]["total"] == proforma["total"]
        assert preview.status_code == 200 and preview.json()["subject"] is not None

    def test_08_invalid_negative_charge_is_rejected(self, ctx):
        response = post(ctx, "/documents/quotations", {
            "customer_name": f"{MARKER} Invalid", "items": [item(ctx, 1000)],
            "charges": [{"name": "Freight / Shipping Charges", "kind": "fixed", "value": -500,
                         "taxable": True, "tax_rate": 18}],
        })
        if response.status_code == 200:
            doc = response.json()
            ctx["quotation_ids"].append(doc["id"])
            ctx["numbers"].append(doc["number"])
        assert response.status_code == 422, "Negative additional charges must be rejected by API validation"
