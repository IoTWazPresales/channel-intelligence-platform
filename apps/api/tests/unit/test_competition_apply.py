"""Competition apply tiers. No database."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from app.models.dimensions import DimCompetitorProduct, DimProduct
from app.models.facts import FactCompetitorMapping
from app.models.steward_audit import StewardAuditEvent
from app.services.listing_capture.web_discovery import competition_apply as apply

APPROVAL = {"auto_min": 0.9, "review_min": 0.7}


class _Nested:
    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None


class FakeSession:
    def __init__(self, product: SimpleNamespace | None) -> None:
        self.product = product
        self.added: list[object] = []
        self.deleted: list[object] = []
        self._n = 1

    def get(self, model, ident):
        if model is DimProduct:
            return self.product if self.product and self.product.id == ident else None
        for row in self.added:
            if isinstance(row, model) and getattr(row, "id", None) == ident:
                return row
        return None

    def add(self, obj) -> None:
        self.added.append(obj)

    def delete(self, obj) -> None:
        self.deleted.append(obj)
        self.added = [row for row in self.added if row is not obj]

    def flush(self) -> None:
        for row in self.added:
            if getattr(row, "id", None) is None:
                row.id = self._n
                self._n += 1

    def begin_nested(self) -> _Nested:
        return _Nested()


def _plan(*rows: dict) -> dict:
    return {"approval": APPROVAL, "candidates": list(rows)}


def _row(**over) -> dict:
    body = {
        "id": "7|https://shop.example.test/p",
        "product_id": 7,
        "url": "https://shop.example.test/p",
        "brand": "Example Brand",
        "name": "Other notebook",
        "score": 0.95,
        "eligible": False,
    }
    body.update(over)
    return body


@pytest.fixture
def session() -> FakeSession:
    return FakeSession(SimpleNamespace(id=7, tenant_id="tenant-a", sku="SKU"))


@pytest.fixture
def lookups(monkeypatch):
    def brand(session, tenant_id, name):
        row = apply.DimCompetitorBrand(tenant_id=tenant_id, name=name)
        session.add(row)
        session.flush()
        return row.id

    def product(session, *, tenant_id, brand_id, sku, name, page_url):
        row = DimCompetitorProduct(
            tenant_id=tenant_id, brand_id=brand_id, sku=sku, name=name, page_url=page_url
        )
        session.add(row)
        session.flush()
        return row.id

    monkeypatch.setattr(apply, "upsert_brand", brand)
    monkeypatch.setattr(apply, "upsert_product", product)
    monkeypatch.setattr(apply, "_existing_mapping", lambda *_a, **_k: None)


def test_the_page_and_price_writers_upsert_on_their_natural_keys():
    from datetime import UTC, datetime

    from app.services.competition.prices import price_upsert_stmt
    from sqlalchemy.dialects import postgresql

    dialect = postgresql.dialect()
    product_sql = str(
        apply.product_upsert_stmt(
            tenant_id="tenant-a", brand_id=1, sku="abc", name="Other", page_url="https://shop.example.test/p"
        ).compile(dialect=dialect)
    )
    price_sql = str(
        price_upsert_stmt(
            competitor_product_id=1,
            observed_at=datetime(2026, 12, 18, tzinfo=UTC),
            price=10.0,
            currency="USD",
            channel="shop.example.test",
            on_promo=True,
        ).compile(dialect=dialect)
    )
    assert "ON CONFLICT" in product_sql and "page_url IS NOT NULL" in product_sql
    assert "ON CONFLICT ON CONSTRAINT uq_fact_competitor_price_observation" in price_sql


def test_a_boolean_or_a_missing_score_is_not_a_decision():
    assert apply.decision_for(True, APPROVAL) is None
    assert apply.decision_for(None, APPROVAL) is None
    assert apply.decision_for(0.95, None) is None
    assert apply.decision_for(0.95, APPROVAL) == "auto"
    assert apply.decision_for(0.7, APPROVAL) == "review"
    assert apply.decision_for(0.69, APPROVAL) == "drop"


def test_apply_writes_only_an_auto_score_and_queues_review(session, lookups):
    result = apply.apply_competition_plan(
        session,
        _plan(
            _row(score=0.95, eligible=False),
            _row(id="review", score=0.8, eligible=True),
            _row(id="drop", score=0.2, eligible=True),
            _row(id="flag", score=None, eligible=True, decision="auto"),
        ),
        tenant_id="tenant-a",
        user={"id": 3, "tenant_id": "tenant-a"},
    )
    mappings = [row for row in session.added if isinstance(row, FactCompetitorMapping)]
    assert result["auto"] == 1 and result["dropped"] == 1
    assert result["queued"] == [{"id": "review", "product_id": 7, "url": _row()["url"], "score": 0.8}]
    assert mappings[0].approval_status == "auto"
    assert {"id": "flag", "reason": "unscored"} in result["skipped"]
    assert any(isinstance(row, StewardAuditEvent) and row.action == "competition_mapping_auto" for row in session.added)


def test_review_rows_are_only_the_review_tier():
    plan = _plan(
        _row(id="auto", score=0.95),
        _row(id="review", score=0.8, url="https://shop.example.test/p"),
        _row(id="drop", score=0.2),
    )
    rows = apply.review_rows(plan)
    assert [row["id"] for row in rows] == ["review"]
    assert rows[0]["url"] == "https://shop.example.test/p"
    assert apply.review_rows({"candidates": [_row()]}) == []
    plan["confirmed"] = {"candidate_ids": ["review"]}
    assert apply.review_rows(plan) == []
    second = _plan(_row(id="a", score=0.8), _row(id="b", score=0.8, url="https://shop.example.test/q"))
    apply.store_confirm_result(second, {"candidate_ids": ["a"], "mapping_ids": [1], "confirmed": 1})
    apply.store_confirm_result(second, {"candidate_ids": ["b"], "mapping_ids": [2], "confirmed": 1})
    assert second["confirmed"]["candidate_ids"] == ["a", "b"]
    assert second["confirmed"]["mapping_ids"] == [1, 2]
    assert apply.review_rows(second) == []


def test_an_unset_plan_writes_nothing(session):
    result = apply.apply_competition_plan(session, {"candidates": [_row()]}, tenant_id="tenant-a", user=None)
    assert result["state"] == "unset" and result["auto"] == 0
    assert session.added == []


def test_confirm_writes_a_review_row_and_refuses_an_auto_row(session, lookups):
    plan = _plan(_row(id="review", score=0.8), _row(id="auto", score=0.95))
    result = apply.confirm_competition_rows(
        session,
        plan,
        tenant_id="tenant-a",
        user={"tenant_id": "tenant-a"},
        candidate_ids={"review", "auto"},
    )
    mappings = [row for row in session.added if isinstance(row, FactCompetitorMapping)]
    assert result["confirmed"] == 1
    assert result["candidate_ids"] == ["review"]
    assert mappings[0].approval_status == "approved"
    assert {"id": "auto", "reason": "not_review"} in result["skipped"]


def test_an_existing_mapping_leaves_the_review_queue(session, monkeypatch):
    plan = _plan(_row(id="review", score=0.8))
    monkeypatch.setattr(apply, "_write_row", lambda *args, **kwargs: ("existing", 0))
    result = apply.confirm_competition_rows(
        session,
        plan,
        tenant_id="tenant-a",
        user={"tenant_id": "tenant-a"},
        candidate_ids={"review"},
    )
    assert result["confirmed"] == 0
    assert result["candidate_ids"] == ["review"]
    apply.store_confirm_result(plan, result)
    assert apply.review_rows(plan) == []
    assert {"id": "review", "reason": "existing"} in result["skipped"]


def test_undo_removes_only_an_auto_mapping_for_this_tenant(session):
    own = DimCompetitorProduct(tenant_id="tenant-a", brand_id=1, sku="abc", name="Other", page_url="https://shop.example.test/p")
    other = DimCompetitorProduct(tenant_id="tenant-b", brand_id=1, sku="def", name="Other", page_url="https://shop.example.test/q")
    session.add(own)
    session.add(other)
    session.flush()
    auto = FactCompetitorMapping(product_id=7, competitor_product_id=own.id, score=0.95, explanation="auto", approval_status="auto")
    human = FactCompetitorMapping(product_id=7, competitor_product_id=own.id, score=0.8, explanation="human", approval_status="approved")
    foreign = FactCompetitorMapping(product_id=7, competitor_product_id=other.id, score=0.95, explanation="auto", approval_status="auto")
    session.add(auto)
    session.add(human)
    session.add(foreign)
    session.flush()
    result = apply.undo_auto_mappings(
        session,
        tenant_id="tenant-a",
        mapping_ids=[auto.id, human.id, foreign.id],
        user={"tenant_id": "tenant-a"},
    )
    assert result["mapping_ids"] == [auto.id]
    assert auto in session.deleted
    assert human not in session.deleted and foreign not in session.deleted


def test_a_preview_stamp_is_the_price_time_not_the_apply_time(monkeypatch):
    from datetime import UTC, datetime

    seen: dict = {}

    def capture(_session, **kwargs):
        seen.update(kwargs)
        return 1

    monkeypatch.setattr(apply, "upsert_competitor_price", capture)
    written = apply._record_price(
        None,
        {
            "price": "1499.00",
            "currency": "USD",
            "url": "https://shop.example.test/p",
            "observed_at": "2026-12-18T12:00:00+00:00",
            "on_promo": True,
        },
        3,
        datetime(2026, 12, 18, 18, 0, tzinfo=UTC),
    )
    assert written == 1
    assert seen["observed_at"] == datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    assert seen["price"] == 1499.0 and seen["on_promo"] is True
