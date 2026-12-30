"""An ignored sell-through code can be brought back: its rows need a match again, and nothing else happens.

One rolled-back transaction; cip_test only.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.models.fact_customer_sellthrough import FactCustomerSellthrough as Fact
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine as Line
from app.models.import_distributor_si import ImportEntityMappingCandidate as Candidate
from app.models.ingestion import ImportJob
from app.services.imports.cst_mapping_candidates import (
    CST_PRODUCT_ENTITY,
    CstCandidateOpError,
    cst_gap_actionable,
    ignore_cst_candidate_sync,
    list_cst_mapping_candidates_sync,
    resolve_cst_candidate_sync,
    restore_cst_candidate_sync,
    upsert_cst_mapping_candidates,
)
from app.services.imports.cst_steward_bulk import apply_cst_steward_bulk, preview_cst_steward_bulk
from tests.test_cst_later_match_adds_db import _apply, _facts, _ids, _job, session  # noqa: F401

CODES = ("ZZ-RESTORE-1", "ZZ-RESTORE-2", "ZZ-RESTORE-3")


def _job_with_codes(db) -> tuple[int, dict[str, int]]:
    """A job with one unmatched row per code, and the id of each code's candidate."""
    job_id, _lines = _job(db, *({"code": c, "units_sold": 3, "reported_soh": 5} for c in CODES))
    db.get(ImportJob, job_id).staged_metadata = {"customer_id": _ids(db)[1]}
    db.flush()
    upsert_cst_mapping_candidates(db, job_id)
    ids = {
        c.sample_raw_values[0]: int(c.id)
        for c in db.scalars(select(Candidate).where(Candidate.import_job_id == job_id, Candidate.entity_type == CST_PRODUCT_ENTITY))
    }
    assert set(ids) == set(CODES)
    return job_id, ids


def _rows(db, job_id: int) -> list[tuple]:
    db.expire_all()
    return [
        (x.raw_product_token, x.resolution_status, x.resolved_product_id, x.apply_status)
        for x in db.scalars(select(Line).where(Line.import_job_id == job_id).order_by(Line.id))
    ]


def test_bringing_back_needs_a_match_again_and_matches_and_loads_nothing(session) -> None:  # noqa: F811
    job_id, ids = _job_with_codes(session)
    before = _rows(session, job_id)
    ignore_cst_candidate_sync(session, job_id, ids[CODES[0]])
    start = datetime.now(timezone.utc)
    out = restore_cst_candidate_sync(session, job_id, ids[CODES[0]], actor="Someone")

    assert out["status"] == "needs_review"
    assert out["context"]["steward_restored_by"] == "Someone"
    assert datetime.fromisoformat(out["context"]["steward_restored_at"]) >= start
    assert "steward_ignore_reason_code" not in out["context"] and "catalogue_gap" not in out["context"]
    assert cst_gap_actionable(out["status"], out["context"])
    assert _rows(session, job_id) == before
    assert _apply(session, job_id).applied == 0 and _facts(session) == []


def test_who_brought_it_back_is_still_there_after_the_file_is_checked_again(session) -> None:  # noqa: F811
    job_id, ids = _job_with_codes(session)
    ignore_cst_candidate_sync(session, job_id, ids[CODES[0]])
    restore_cst_candidate_sync(session, job_id, ids[CODES[0]], actor="Someone")
    upsert_cst_mapping_candidates(session, job_id)
    cand = session.get(Candidate, ids[CODES[0]])
    assert cand.status == "needs_review" and cand.context["steward_restored_by"] == "Someone"


def test_only_an_ignored_code_can_be_brought_back(session) -> None:  # noqa: F811
    job_id, ids = _job_with_codes(session)
    with pytest.raises(CstCandidateOpError) as err:
        restore_cst_candidate_sync(session, job_id, ids[CODES[0]])
    assert err.value.status_code == 409


def test_many_at_once_with_a_preview_that_changes_nothing(session) -> None:  # noqa: F811
    job_id, ids = _job_with_codes(session)
    for code in CODES[:2]:
        ignore_cst_candidate_sync(session, job_id, ids[code])
    every = list(ids.values())
    preview = preview_cst_steward_bulk(session, job_id, action="restore", candidate_ids=every)
    assert preview["totals"] == {"ok_count": 2, "not_ok_count": 1}
    assert {r["skip_reason"] for r in preview["results"]} == {None, "not_ignored"}
    assert list_cst_mapping_candidates_sync(session, job_id, status="ignored")["total"] == 2

    out = apply_cst_steward_bulk(session, job_id, action="restore", candidate_ids=every, actor="Someone")
    assert (out["applied"], out["failed"]) == (2, 1)
    assert list_cst_mapping_candidates_sync(session, job_id, status="ignored")["total"] == 0
    assert list_cst_mapping_candidates_sync(session, job_id, status="open", entity="product")["total"] == 3
    assert {session.get(Candidate, ids[c]).context["steward_restored_by"] for c in CODES[:2]} == {"Someone"}


def test_a_code_that_was_brought_back_can_be_matched_and_loaded(session) -> None:  # noqa: F811
    job_id, ids = _job_with_codes(session)
    product = _ids(session)[2][0]
    ignore_cst_candidate_sync(session, job_id, ids[CODES[0]])
    restore_cst_candidate_sync(session, job_id, ids[CODES[0]])
    resolve_cst_candidate_sync(session, job_id, ids[CODES[0]], product)
    assert _apply(session, job_id).applied == 1
    assert session.scalars(select(Fact.product_id).where(Fact.import_job_id == job_id)).all() == [product]


def test_ignoring_a_matched_code_takes_its_waiting_rows_out(session) -> None:  # noqa: F811
    """Matched first, then ignored, before loading: the rows must not load."""
    job_id, ids = _job_with_codes(session)
    product = _ids(session)[2][0]
    for code in CODES[:2]:
        resolve_cst_candidate_sync(session, job_id, ids[code], product)
    ignore_cst_candidate_sync(session, job_id, ids[CODES[0]])
    assert _rows(session, job_id)[0] == (CODES[0], "unresolved", None, None)
    _apply(session, job_id)
    assert [(r[0], r[3], r[4]) for r in _facts(session)] == [(product, 3.0, 5.0)]
    # Bringing it back does not bring the old match back.
    assert restore_cst_candidate_sync(session, job_id, ids[CODES[0]])["status"] == "needs_review"
    assert _rows(session, job_id)[0] == (CODES[0], "unresolved", None, None)
