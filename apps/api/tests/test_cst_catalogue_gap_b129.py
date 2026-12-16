"""BACKLOG-129 — CST catalogue-gap ignore + worklist source."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from app.services.imports.cst_mapping_candidates import (
    CST_PRODUCT_ENTITY,
    ignore_cst_candidate_sync,
)
from app.services.imports.cst_mapping_candidates import cst_gap_actionable
from app.services.imports.product_master_gap_worklist import _deep_link, _upsert_token_row


def test_ignore_cst_product_stamps_ignore_no_catalogue(monkeypatch) -> None:
    cand = SimpleNamespace(
        id=42,
        import_job_id=797,
        entity_type=CST_PRODUCT_ENTITY,
        status="needs_review",
        context={},
        normalized_key="4711636028608",
        row_count=1,
        total_units=1,
        total_reported_value=None,
        sample_raw_values=["4711636028608"],
        suggested_entity_id=None,
        match_reason=None,
        confidence_score=None,
        created_at=None,
        updated_at=None,
    )
    session = MagicMock()
    session.get.return_value = cand

    def _flush():
        return None

    session.flush.side_effect = _flush
    out = ignore_cst_candidate_sync(session, 797, 42)
    assert cand.status == "ignored"
    assert cand.context.get("steward_ignore_reason_code") == "ignore_no_catalogue"
    assert cand.context.get("catalogue_gap") is True
    assert out["status"] == "ignored"


def test_cst_gap_deep_link() -> None:
    link = _deep_link("cst", {797})
    assert link["href"] == "/admin/imports?job=797"
    assert "CST" in link["label"]


def test_cst_gap_deep_link_opens_the_newest_job() -> None:
    link = _deep_link("cst", {1712, 1715, 1713})
    assert link["href"] == "/admin/imports?job=1715"


def test_gap_predicate_keeps_catalogue_misses_only() -> None:
    assert cst_gap_actionable("needs_review", {}) is True
    assert cst_gap_actionable("ignored", {"steward_ignore_reason_code": "ignore_no_catalogue"}) is True
    assert cst_gap_actionable("ignored", {"catalogue_gap": True}) is True
    assert cst_gap_actionable("ignored", {}) is False
    assert cst_gap_actionable(
        "ignored",
        {"steward_ignore_reason_code": "ignore_catalogue_has_product", "catalogue_gap": False},
    ) is False


def test_identifier_warning_is_not_summed_into_the_gap() -> None:
    rows: dict = {}
    common = dict(
        source="cst",
        status="unresolved",
        sample_identifiers="x",
        job_ids={1715},
        first_seen=None,
        last_seen=None,
    )
    _upsert_token_row(
        rows, token="4711081935261", resolution_status="needs_review",
        occurrence_count=10, quantity_impact=2, row_key="cst:1", extra={"actionable": True}, **common,
    )
    _upsert_token_row(
        rows, token="4711081935261", resolution_status="identifier_disagrees_with_barcode",
        occurrence_count=5215, quantity_impact=0,
        row_key="cst-flag:1715:identifier_disagrees_with_barcode:4711081935261:none",
        extra={"actionable": False, "category": "warning"}, **common,
    )
    assert rows["cst:1"]["occurrence_count"] == 10
    assert rows["cst:1"]["actionable"] is True
    warning = rows["cst-flag:1715:identifier_disagrees_with_barcode:4711081935261:none"]
    assert warning["occurrence_count"] == 5215
    assert warning["actionable"] is False
