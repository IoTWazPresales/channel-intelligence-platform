"""Which product an uploaded row is, and the plan currency. The upload: test_quarter_values_db.py."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_db
from app.main import app
from app.services.commercial_planner.sku_economics_import import build_product_index, resolve_product_id

client = TestClient(app)


@pytest.fixture(autouse=True)
def clear_overrides():
    yield
    app.dependency_overrides.clear()


def test_resolve_prefers_sku_over_part_number():
    p1 = SimpleNamespace(id=1, sku="A", part_number="PN1", sales_model_name="S", model_name="M")
    idx = build_product_index([p1])
    pid, err = resolve_product_id(
        {"sku": "A", "part_number": "WRONG", "sales_model": "", "model_name": ""},
        idx,
    )
    assert err is None
    assert pid == 1


def test_resolve_unique_sales_model_pair():
    p1 = SimpleNamespace(id=2, sku="", part_number="", sales_model_name="SM1", model_name="MN1")
    idx = build_product_index([p1])
    pid, err = resolve_product_id(
        {"sku": "", "part_number": "", "sales_model": "SM1", "model_name": "MN1"},
        idx,
    )
    assert err is None
    assert pid == 2


def test_patch_plan_currency_persisted_in_response():
    from datetime import date

    plan = SimpleNamespace(
        id=1,
        plan_name="P",
        status="draft",
        period_start=date(2026, 1, 1),
        period_end=None,
        owner=None,
        environment=None,
        country_code="ZA",
        currency_code="USD",
        notes=None,
    )

    async def fake_db():
        sess = MagicMock()
        sess.get = AsyncMock(return_value=plan)
        lc = MagicMock()
        lc.scalar_one = MagicMock(return_value=3)
        sess.execute = AsyncMock(return_value=lc)
        sess.commit = AsyncMock()
        sess.refresh = AsyncMock()
        yield sess

    app.dependency_overrides[get_db] = fake_db
    r = client.patch("/api/v1/commercial-planner/plans/1", json={"currency_code": "ZAR"})
    assert r.status_code == 200
    body = r.json()
    assert body["currency_code"] == "ZAR"
    assert body["line_count"] == 3
    assert plan.currency_code == "ZAR"
