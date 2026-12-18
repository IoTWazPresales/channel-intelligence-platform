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
    monkeypatch.setattr(apply, "_existing_brand", lambda *_a, **_k: None)
    monkeypatch.setattr(apply, "_existing_product", lambda *_a, **_k: None)
    monkeypatch.setattr(apply, "_existing_mapping", lambda *_a, **_k: None)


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
    assert mappings[0].approval_status == "approved"
    assert {"id": "auto", "reason": "not_review"} in result["skipped"]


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
