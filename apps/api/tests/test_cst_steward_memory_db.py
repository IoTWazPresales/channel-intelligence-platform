"""Steward memory and learned trailers (Warren 2026-12-04). Rolled back; cip_test only.

- mapping a product token on job A writes a CONFIRMED article alias for that customer, effective
  from the job's first period, with the steward as actor; the same token on job B then resolves;
- confirming a catalogue prefix ("...-3YR-SN" -> the part number) teaches that customer the
  trailer (count, who confirmed), and a later token of the SAME customer with it is ready;
- another customer's identical token is neither resolved by the first customer's alias nor ready;
- a confirmed alias to ANOTHER product is left alone and reported; the job's mapping still applies.
"""

from __future__ import annotations

from datetime import date

import pytest
from app.core.config import get_settings
from app.db.sync_url import sqlalchemy_sync_engine_url
from app.models.customer_article_alias import CustomerArticleAlias
from app.models.customer_report_config import CustomerReportConfig
from app.models.dimensions import DimCustomer, DimProduct
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine
from app.models.import_distributor_si import ImportEntityMappingCandidate
from app.services.imports.cst_d1 import LEARNED_TRAILERS_KEY
from app.services.imports.cst_layouts import create_customer_upload_jobs, inspect_files_for_customer
from app.services.imports.cst_mapping_candidates import (
    classify_cst_candidate_plan_class,
    resolve_cst_candidate_sync,
    serialize_cst_candidate,
)
from app.services.imports.product_resolution_index_cache import (
    invalidate_product_resolution_index_cache,
)
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

STEWARD = "steward.one@example.test"


@pytest.fixture
def session():
    engine = create_engine(sqlalchemy_sync_engine_url(get_settings().database_url_sync))
    with engine.connect() as conn:
        if conn.execute(text("select current_database()")).scalar() != "cip_test":
            pytest.skip("cip_test only")
        conn.rollback()
        outer = conn.begin()
        db = Session(bind=conn, join_transaction_mode="create_savepoint")
        invalidate_product_resolution_index_cache()
        try:
            yield db
        finally:
            db.close()
            outer.rollback()
            invalidate_product_resolution_index_cache()
    engine.dispose()


def _customer(db: Session, code: str) -> int:
    cust = DimCustomer(code=code, name=f"{code} name", is_key_account=True)
    db.add(cust)
    db.flush()
    db.add(
        CustomerReportConfig(customer_id=cust.id, reports_expected=True, expected_cadence="weekly")
    )
    db.flush()
    return int(cust.id)


def _product(db: Session, tag: str) -> DimProduct:
    p = DimProduct(
        sku=f"CSTMEM-SKU-{tag}",
        name=f"Memory product {tag}",
        part_number=f"CSTMEM-PN-{tag}",
        lifecycle_status="published",
    )
    db.add(p)
    db.flush()
    invalidate_product_resolution_index_cache()
    return p


HEADER = ["PN", "Stuks", "Voorraad", "Verkoopdatum"]
SLOTS = {
    "PN": "raw_part_number_token",
    "Stuks": "units_sold",
    "Voorraad": "reported_soh",
    "Verkoopdatum": "raw_period_ref",
}


def _upload(db: Session, cid: int, rows: list[list], name: str = "file.csv") -> int:
    data = ("\n".join(",".join(str(c) for c in r) for r in [HEADER, *rows]) + "\n").encode()
    info = inspect_files_for_customer(db, cid, [(name, data)])[0]
    new_layouts = (
        []
        if info.get("layout_id")
        else [{"signature": info["layout_signature"], "name": "Memory", "field_mapping": SLOTS}]
    )
    out = create_customer_upload_jobs(
        db,
        customer_id=cid,
        filenames_and_bytes=[(name, data)],
        new_layouts=new_layouts,
        import_mode="validate",
    )
    assert [o["outcome"] for o in out] == ["created"], out
    return int(out[0]["import_job_id"])


def _candidate(db: Session, job_id: int, key: str) -> ImportEntityMappingCandidate | None:
    return db.scalar(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.import_job_id == job_id,
            ImportEntityMappingCandidate.entity_type == "cst_product_token",
            ImportEntityMappingCandidate.normalized_key == key,
        )
    )


def _lines(db: Session, job_id: int) -> list[ImportCustomerSellthroughStagingLine]:
    return list(
        db.scalars(
            select(ImportCustomerSellthroughStagingLine).where(
                ImportCustomerSellthroughStagingLine.import_job_id == job_id
            )
        )
    )


def _aliases(db: Session, cid: int) -> list[CustomerArticleAlias]:
    return list(
        db.scalars(select(CustomerArticleAlias).where(CustomerArticleAlias.customer_id == cid))
    )


def test_map_on_job_a_resolves_on_job_b_and_teaches_the_trailer(session: Session) -> None:
    a = _product(session, "A")
    b = _product(session, "B")
    cid = _customer(session, "CSTMEM-ONE")

    job_a = _upload(
        session,
        cid,
        [["CSTMEM-PN-A-3YR-SN", 2, 5, "2026-03-09"], ["CSTMEM-PN-A-3YR-SN", 1, 4, "2026-03-02"]],
    )
    cand = _candidate(session, job_a, "cstmem-pn-a-3yr-sn")
    assert cand is not None
    sug = cand.context["suggestions"]
    assert [s["dim_id"] for s in sug] == [a.id] and sug[0]["leftover"] == "-3yr-sn"
    assert sug[0]["matched_identifier"] == "cstmem-pn-a"
    assert classify_cst_candidate_plan_class(serialize_cst_candidate(cand)) == (
        "needs_review",
        False,
    )

    resolve_cst_candidate_sync(session, job_a, int(cand.id), int(a.id), actor=STEWARD)

    (alias,) = _aliases(session, cid)
    assert (alias.article_no_normalized, alias.product_id, alias.status) == (
        "cstmem-pn-a-3yr-sn",
        a.id,
        "confirmed",
    )
    assert alias.valid_from == date(2026, 3, 2) and alias.valid_to is None
    assert alias.evidence_json["steward_events"][0]["actor"] == STEWARD
    cfg = session.scalar(
        select(CustomerReportConfig).where(CustomerReportConfig.customer_id == cid)
    )
    (trailer,) = cfg.feed_profile_json[LEARNED_TRAILERS_KEY]
    assert (trailer["trailer"], trailer["count"], trailer["confirmed_by"]) == (
        "-3yr-sn",
        1,
        [STEWARD],
    )

    # Job B, same customer: the mapped token resolves by itself (no candidate) ...
    job_b = _upload(
        session,
        cid,
        [["CSTMEM-PN-A-3YR-SN", 3, 2, "2026-03-16"], ["CSTMEM-PN-B-3YR-SN", 1, 1, "2026-03-16"]],
        name="b.csv",
    )
    by_token = {ln.raw_part_number_token: ln for ln in _lines(session, job_b)}
    mapped = by_token["CSTMEM-PN-A-3YR-SN"]
    assert (mapped.resolved_product_id, mapped.product_match_tier, mapped.resolution_status) == (
        a.id,
        "customer_alias",
        "resolved",
    )
    assert _candidate(session, job_b, "cstmem-pn-a-3yr-sn") is None
    # ... and a new token with the learned trailer is ready on an exact catalogue match.
    nxt = _candidate(session, job_b, "cstmem-pn-b-3yr-sn")
    assert nxt.context["suggestions"][0]["reason"] == "learned_trailer:part_number"
    assert nxt.context["suggestions"][0]["dim_id"] == b.id
    assert classify_cst_candidate_plan_class(serialize_cst_candidate(nxt)) == ("ready_to_map", True)


def test_another_customer_learns_its_own(session: Session) -> None:
    a = _product(session, "A")
    _product(session, "B")
    one = _customer(session, "CSTMEM-ONE")
    two = _customer(session, "CSTMEM-TWO")
    job_a = _upload(session, one, [["CSTMEM-PN-A-3YR-SN", 1, 1, "2026-03-02"]])
    resolve_cst_candidate_sync(
        session,
        job_a,
        int(_candidate(session, job_a, "cstmem-pn-a-3yr-sn").id),
        int(a.id),
        actor=STEWARD,
    )

    job_two = _upload(
        session,
        two,
        [["CSTMEM-PN-A-3YR-SN", 1, 1, "2026-03-09"], ["CSTMEM-PN-B-3YR-SN", 1, 1, "2026-03-09"]],
    )
    for key in ("cstmem-pn-a-3yr-sn", "cstmem-pn-b-3yr-sn"):
        cand = _candidate(session, job_two, key)
        assert cand is not None, key  # not resolved by the other customer's alias
        assert cand.context["suggestions"][0]["reason"].startswith("catalogue_prefix")
        assert classify_cst_candidate_plan_class(serialize_cst_candidate(cand)) == (
            "needs_review",
            False,
        )


def test_a_confirmed_alias_to_another_product_is_reported_not_overwritten(session: Session) -> None:
    a = _product(session, "A")
    b = _product(session, "B")
    cid = _customer(session, "CSTMEM-CONFLICT")
    session.add(
        CustomerArticleAlias(
            customer_id=cid,
            article_no_normalized="cstmem-pn-a-3yr-sn",
            product_id=b.id,
            status="confirmed",
            valid_from=date(2026, 3, 9),
        )
    )
    session.flush()
    job = _upload(session, cid, [["CSTMEM-PN-A-3YR-SN", 1, 1, "2026-03-02"]])
    cand = _candidate(session, job, "cstmem-pn-a-3yr-sn")
    out = resolve_cst_candidate_sync(session, job, int(cand.id), int(a.id), actor=STEWARD)
    assert out["context"]["steward_memory"]["alias"]["outcome"] == "alias_conflict"
    assert {(x.product_id, x.status) for x in _aliases(session, cid)} == {(b.id, "confirmed")}
    assert {ln.resolved_product_id for ln in _lines(session, job)} == {a.id}


def test_a_proposed_alias_for_the_mapped_product_is_confirmed_by_the_steward(
    session: Session,
) -> None:
    a = _product(session, "A")
    cid = _customer(session, "CSTMEM-PROPOSED")
    session.add(
        CustomerArticleAlias(
            customer_id=cid,
            article_no_normalized="cstmem-pn-a-3yr-sn",
            product_id=a.id,
            status="proposed",
        )
    )
    session.flush()
    job = _upload(session, cid, [["CSTMEM-PN-A-3YR-SN", 1, 1, "2026-03-02"]])
    resolve_cst_candidate_sync(
        session,
        job,
        int(_candidate(session, job, "cstmem-pn-a-3yr-sn").id),
        int(a.id),
        actor=STEWARD,
    )
    (alias,) = _aliases(session, cid)
    assert (alias.status, alias.valid_from) == ("confirmed", date(2026, 3, 2))
    assert alias.evidence_json["steward_events"][-1]["actor"] == STEWARD
