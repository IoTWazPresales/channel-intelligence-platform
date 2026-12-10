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


# --------------------------------------------------- twins and the map drawer's evidence


def _ship(db: Session, cid: int, pid: int, pod: date, qty: float, n: int) -> None:
    from app.models.facts import FactInboundShipment

    key = f"cstmem-ship-{cid}-{pid}-{n}"
    db.add(
        FactInboundShipment(
            source_key=key,
            fact_upsert_key=key,
            source_row_number=n,
            report_type="order",
            line_state="shipped",
            raw_source_row={},
            product_id=pid,
            product_resolution_status="resolved",
            distributor_resolution_status="resolved",
            customer_id=cid,
            resolved_customer_id=cid,
            pod_date=pod,
            quantity=qty,
            status="scheduled",
        )
    )
    db.flush()


def _twins(db: Session, *, new_launch: date = date(2026, 5, 1)) -> tuple[DimProduct, DimProduct]:
    old = DimProduct(
        sku="CSTMEM-TWIN-OLD",
        name="Twin old",
        sales_model_name="CSTMEM-TWIN-MODEL",
        lifecycle_status="published",
        launch_date=date(2024, 1, 1),
    )
    new = DimProduct(
        sku="CSTMEM-TWIN-NEW",
        name="Twin new",
        sales_model_name="CSTMEM-TWIN-MODEL",
        lifecycle_status="published",
        launch_date=new_launch,
    )
    db.add_all([old, new])
    db.flush()
    invalidate_product_resolution_index_cache()
    return old, new


SM_SLOTS = {
    "Model": "raw_sales_model_token",
    "Stuks": "units_sold",
    "Voorraad": "reported_soh",
    "Verkoopdatum": "raw_period_ref",
}


def _upload_models(db: Session, cid: int, rows: list[list]) -> int:
    data = (
        "\n".join(
            ",".join(str(c) for c in r)
            for r in [["Model", "Stuks", "Voorraad", "Verkoopdatum"], *rows]
        )
        + "\n"
    ).encode()
    info = inspect_files_for_customer(db, cid, [("models.csv", data)])[0]
    new_layouts = (
        []
        if info.get("layout_id")
        else [{"signature": info["layout_signature"], "name": "Models", "field_mapping": SM_SLOTS}]
    )
    out = create_customer_upload_jobs(
        db,
        customer_id=cid,
        filenames_and_bytes=[("models.csv", data)],
        new_layouts=new_layouts,
        import_mode="validate",
    )
    return int(out[0]["import_job_id"])


def test_twins_only_one_of_which_is_current_on_the_row_date_resolve_by_lifecycle(session: Session) -> None:
    """D-068 step 6: lifecycle dates as of the row date narrow twins before the steward sees them."""
    old, _new = _twins(session)
    cid = _customer(session, "CSTMEM-TWINS-LC")
    job = _upload_models(session, cid, [["CSTMEM-TWIN-MODEL", 3, 9, "2025-09-01"]])
    (line,) = _lines(session, job)
    assert (line.resolved_product_id, line.product_match_tier) == (old.id, "lifecycle_narrowed")
    narrowing = line.product_identifier_check["narrowing"]
    assert narrowing["lifecycle_eligible"] == [old.id]
    assert narrowing["shipment"] == "skipped_not_customer_scoped"
    assert _candidate(session, job, "cstmem-twin-model") is None


def test_the_customers_steward_memory_beats_lifecycle_narrowing_of_twins(session: Session) -> None:
    """D-068 step 7: memory unchanged. The steward chose the newer twin for this customer; the
    catalogue's lifecycle guess (the older twin) does not overrule it."""
    _old, new = _twins(session)
    cid = _customer(session, "CSTMEM-TWINS-MEMORY")
    session.add(
        CustomerArticleAlias(
            customer_id=cid, article_no_normalized="cstmem-twin-model", product_id=new.id, status="confirmed"
        )
    )
    session.flush()
    job = _upload_models(session, cid, [["CSTMEM-TWIN-MODEL", 3, 9, "2025-09-01"]])
    (line,) = _lines(session, job)
    assert (line.resolved_product_id, line.product_match_tier) == (new.id, "customer_alias")
    assert line.product_identifier_check["steward_alias"]["product_id"] == new.id


def test_a_twin_pair_separated_by_this_customers_shipments_is_ready_with_evidence(
    session: Session,
) -> None:
    from app.services.imports.cst_mapping_candidates import cst_candidate_evidence_sync

    # Both twins are current on the row date (lifecycle cannot separate them): shipments rank them.
    old, new = _twins(session, new_launch=date(2025, 1, 1))
    cid = _customer(session, "CSTMEM-TWINS")
    _ship(session, cid, old.id, date(2025, 2, 10), 40, 1)
    _ship(session, cid, old.id, date(2025, 3, 5), 10, 2)
    _ship(session, cid, new.id, date(2026, 6, 2), 25, 3)

    job = _upload_models(session, cid, [["CSTMEM-TWIN-MODEL", 3, 9, "2025-09-01"]])
    cand = _candidate(session, job, "cstmem-twin-model")
    (sug,) = cand.context["suggestions"]
    assert sug["dim_id"] == old.id and sug["reason"] == "identifier_shortlist:twin_shipping_as_of"
    assert classify_cst_candidate_plan_class(serialize_cst_candidate(cand)) == (
        "ready_to_map",
        True,
    )

    ev = cst_candidate_evidence_sync(session, job, int(cand.id))
    assert (ev["period_from"], ev["period_to"]) == ("2025-09-01", "2025-09-01")
    by_id = {p["product_id"]: p for p in ev["products"]}
    assert set(by_id) == {old.id, new.id}
    assert by_id[old.id]["shipments"] == {
        "by_month": {"2025-02": 40.0, "2025-03": 10.0},
        "first": "2025-02-10",
        "last": "2025-03-05",
        "total_units": 50.0,
    }
    assert by_id[new.id]["shipments"]["first"] == "2026-06-02"
    assert by_id[old.id]["current_in_period"] is True
    assert (
        by_id[old.id]["sku"] == "CSTMEM-TWIN-OLD"
        and by_id[old.id]["lifecycle_status"] == "published"
    )


def test_twins_this_customers_shipments_cannot_separate_are_suggestions_only(
    session: Session,
) -> None:
    old, new = _twins(session, new_launch=date(2025, 1, 1))
    cid = _customer(session, "CSTMEM-TWINS-TIED")
    _ship(session, cid, old.id, date(2025, 2, 10), 40, 1)
    _ship(session, cid, new.id, date(2025, 3, 2), 25, 2)
    job = _upload_models(session, cid, [["CSTMEM-TWIN-MODEL", 3, 9, "2025-09-01"]])
    cand = _candidate(session, job, "cstmem-twin-model")
    assert sorted(s["dim_id"] for s in cand.context["suggestions"]) == sorted([old.id, new.id])
    assert classify_cst_candidate_plan_class(serialize_cst_candidate(cand)) == (
        "needs_review",
        False,
    )
