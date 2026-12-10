"""Unit 5 (Warren 2026-12-04): rebuild loaded sell-through rows from staging, never purge;
re-score open candidates; rows held back for an unmapped product load once it is mapped.

Runs on cip_test only, inside a transaction that is rolled back.
"""

from __future__ import annotations

from unittest.mock import patch

import pandas as pd
import pytest
from app.core.config import get_settings
from app.db.sync_url import sqlalchemy_sync_engine_url
from app.models.customer_report_config import CustomerReportConfig
from app.models.customer_sellthrough_layout import CustomerSellthroughLayout
from app.models.dimensions import DimCustomer, DimProduct
from app.models.fact_customer_sellthrough import FactCustomerSellthrough
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine
from app.models.import_distributor_si import ImportEntityMappingCandidate
from app.models.ingestion import ImportJob
from app.services.imports.cst_apply_sync import run_cst_apply_sync
from app.services.imports.cst_d1 import record_learned_trailer
from app.services.imports.cst_layouts import (
    create_customer_upload_jobs,
    customer_feed_layouts,
    inspect_files_for_customer,
)
from app.services.imports.cst_mapping_candidates import resolve_cst_candidate_sync
from app.services.imports.cst_rebuild import (
    STATUS_NEEDS_REUPLOAD,
    STATUS_REBUILD,
    STATUS_UNCHANGED,
    plan_job,
    rebuild_job,
    rescore_open_candidates,
    rescore_plan,
)
from app.services.imports.parsers.customer_sell_through_pivoted import _parse_pivoted_dataframe
from app.services.imports.product_resolution_index_cache import (
    invalidate_product_resolution_index_cache,
)
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

RATE = 0.15
STEWARD = "steward.two@example.test"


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
        with (
            patch(
                "app.services.imports.customer_sell_through.cst_vat_rate_for_customer",
                return_value=RATE,
            ),
            patch("app.services.imports.cst_rebuild.cst_vat_rate_for_customer", return_value=RATE),
        ):
            try:
                yield db
            finally:
                db.close()
                outer.rollback()
                invalidate_product_resolution_index_cache()
    engine.dispose()


def _customer(db: Session, code: str, basis: str = "ex_vat") -> int:
    cust = DimCustomer(code=code, name=f"{code} name", is_key_account=True)
    db.add(cust)
    db.flush()
    db.add(
        CustomerReportConfig(
            customer_id=cust.id,
            reports_expected=True,
            expected_cadence="weekly",
            feed_profile_json={"vat_basis": basis},
        )
    )
    db.flush()
    return int(cust.id)


def _product(db: Session, tag: str) -> DimProduct:
    p = DimProduct(
        sku=f"CSTRB-SKU-{tag}",
        name=f"Rebuild product {tag}",
        part_number=f"CSTRB-PN-{tag}",
        lifecycle_status="published",
    )
    db.add(p)
    db.flush()
    invalidate_product_resolution_index_cache()
    return p


HEADER = ["PN", "Stuks", "Voorraad", "Verkoopdatum", "Prijs", "Actieprijs"]
BASE = {
    "PN": "raw_part_number_token",
    "Stuks": "units_sold",
    "Voorraad": "reported_soh",
    "Verkoopdatum": "raw_period_ref",
}


def _upload(
    db: Session, cid: int, rows: list[list], mapping: dict[str, str], mode: str = "apply"
) -> int:
    data = ("\n".join(",".join(str(c) for c in r) for r in [HEADER, *rows]) + "\n").encode()
    info = inspect_files_for_customer(db, cid, [("week.csv", data)])[0]
    new_layouts = (
        []
        if info.get("layout_id")
        else [{"signature": info["layout_signature"], "name": "Rebuild", "field_mapping": mapping}]
    )
    out = create_customer_upload_jobs(
        db,
        customer_id=cid,
        filenames_and_bytes=[("week.csv", data)],
        new_layouts=new_layouts,
        import_mode=mode,
    )
    assert [o["outcome"] for o in out] == ["created"], out
    return int(out[0]["import_job_id"])


def _layout(db: Session, cid: int) -> CustomerSellthroughLayout:
    return db.scalar(
        select(CustomerSellthroughLayout).where(customer_feed_layouts(cid))
    )


def _remap(db: Session, cid: int, mapping: dict[str, str]) -> None:
    lay = _layout(db, cid)
    lay.field_mapping = mapping
    db.add(lay)
    db.flush()


def _facts(db: Session, cid: int) -> list[FactCustomerSellthrough]:
    db.expire_all()
    return list(
        db.scalars(
            select(FactCustomerSellthrough)
            .where(FactCustomerSellthrough.customer_id == cid)
            .order_by(FactCustomerSellthrough.period_start_date)
        )
    )


def test_a_promo_column_mapped_after_the_load_is_rebuilt_into_the_same_rows(
    session: Session,
) -> None:
    cid = _customer(session, "CSTRB-PROMO")
    p = _product(session, "PROMO")
    rows = [
        [p.part_number, 4, 10, "2026-11-02", 115.00, 92.00],  # promo week
        [p.part_number, 2, 8, "2026-11-09", 115.00, 0],  # promo price 0: no promo
    ]
    job = _upload(session, cid, rows, {**BASE, "Prijs": "unit_sell_price_inc_vat"})
    before = _facts(session, cid)
    assert [float(f.units_sold) for f in before] == [4.0, 2.0]
    assert all(f.unit_promo_price is None and f.on_promo is None for f in before)
    ids = [f.id for f in before]

    _remap(
        session,
        cid,
        {**BASE, "Prijs": "unit_sell_price_inc_vat", "Actieprijs": "unit_promo_price_inc_vat"},
    )
    plan = plan_job(session, session.get(ImportJob, job))
    assert plan.status == STATUS_REBUILD
    assert plan.owned_facts == 2 and plan.changed_owned_lines == 2
    assert plan.on_promo_owned == 1

    out = rebuild_job(session, session.get(ImportJob, job))
    assert out["errors"] == [] and out["reapplied_lines"] == 2
    after = _facts(session, cid)
    assert [f.id for f in after] == ids  # updated in place, nothing new, nothing removed
    assert [float(f.units_sold) for f in after] == [4.0, 2.0]
    promo, regular = after
    # Both prices incl VAT and no other money: the row stays on incl VAT, figures as given.
    assert promo.vat_basis == "inc_vat"
    assert float(promo.unit_sell_price) == pytest.approx(115.0)
    assert float(promo.unit_promo_price) == pytest.approx(92.0)
    assert promo.on_promo is True
    assert regular.unit_promo_price is None and regular.on_promo is False

    # A second rebuild finds nothing to change.
    assert plan_job(session, session.get(ImportJob, job)).status == STATUS_UNCHANGED


def test_incl_vat_prices_beside_an_ex_vat_cost_are_converted_to_the_customers_basis(
    session: Session,
) -> None:
    cid = _customer(session, "CSTRB-MIX")
    p = _product(session, "MIX")
    job = _upload(
        session,
        cid,
        [[p.part_number, 4, 10, "2026-11-02", 115.00, 92.00]],
        dict(BASE),
    )
    _remap(
        session,
        cid,
        {
            **BASE,
            "Voorraad": "reported_soh",
            "Prijs": "unit_sell_price_inc_vat",
            "Actieprijs": "unit_promo_price_inc_vat",
        },
    )
    line = session.scalar(
        select(ImportCustomerSellthroughStagingLine).where(
            ImportCustomerSellthroughStagingLine.import_job_id == job
        )
    )
    line.unit_mac = 50.0  # stored ex VAT (the customer's basis), not in the file's columns
    line.vat_basis = "ex_vat"
    session.flush()
    rebuild_job(session, session.get(ImportJob, job))
    (fact,) = _facts(session, cid)
    assert fact.vat_basis == "ex_vat"
    assert float(fact.unit_sell_price) == pytest.approx(100.0)  # 115 incl at 15 %
    assert float(fact.unit_promo_price) == pytest.approx(80.0)
    assert float(fact.unit_mac) == pytest.approx(50.0)
    assert fact.on_promo is True


def test_a_price_column_moved_to_ex_vat_moves_the_rows_basis_without_changing_figures(
    session: Session,
) -> None:
    cid = _customer(session, "CSTRB-BASIS", basis="inc_vat")
    p = _product(session, "BASIS")
    job = _upload(
        session,
        cid,
        [[p.part_number, 3, 5, "2026-11-02", 870.0, ""]],
        {**BASE, "Prijs": "unit_sell_price_inc_vat"},
    )
    (fact,) = _facts(session, cid)
    assert fact.vat_basis == "inc_vat" and float(fact.unit_sell_price) == pytest.approx(870.0)

    _remap(session, cid, {**BASE, "Prijs": "unit_sell_price_ex_vat"})
    plan = plan_job(session, session.get(ImportJob, job))
    assert plan.basis_moves == {"inc_vat->ex_vat": 1}
    rebuild_job(session, session.get(ImportJob, job))
    (fact,) = _facts(session, cid)
    assert fact.vat_basis == "ex_vat" and float(fact.unit_sell_price) == pytest.approx(870.0)


def test_a_column_the_payload_does_not_hold_needs_a_re_upload_and_nothing_is_written(
    session: Session,
) -> None:
    cid = _customer(session, "CSTRB-MISS")
    p = _product(session, "MISS")
    job = _upload(session, cid, [[p.part_number, 3, 5, "2026-11-02", 50, ""]], dict(BASE))
    _remap(session, cid, {**BASE, "Kostprijs": "unit_cost_ex_vat"})
    plan = plan_job(session, session.get(ImportJob, job))
    assert plan.status == STATUS_NEEDS_REUPLOAD
    assert plan.missing_columns == {"week.csv": ["Kostprijs"]}
    assert rebuild_job(session, session.get(ImportJob, job))["status"] == STATUS_NEEDS_REUPLOAD


def test_a_figure_the_layout_does_not_map_keeps_its_stored_value(session: Session) -> None:
    cid = _customer(session, "CSTRB-KEEP")
    p = _product(session, "KEEP")
    job = _upload(session, cid, [[p.part_number, 3, 5, "2026-11-02", 115, 92]], dict(BASE))
    # A companion sheet filled the cost on the original load (the payload never held it).
    line = session.scalar(
        select(ImportCustomerSellthroughStagingLine).where(
            ImportCustomerSellthroughStagingLine.import_job_id == job
        )
    )
    line.unit_cost = 61.25
    session.flush()
    _remap(session, cid, {**BASE, "Actieprijs": "unit_promo_price_ex_vat"})
    rebuild_job(session, session.get(ImportJob, job))
    session.refresh(line)
    assert float(line.unit_cost) == pytest.approx(61.25)
    assert float(line.unit_promo_price) == pytest.approx(92.0)
    assert line.raw_row_payload["_cst_money"]["kept_from_staging"] == {"unit_cost": 61.25}


def test_an_older_load_does_not_rewrite_a_row_a_newer_load_owns(session: Session) -> None:
    cid = _customer(session, "CSTRB-OWN")
    p = _product(session, "OWN")
    older = _upload(
        session,
        cid,
        [[p.part_number, 3, 5, "2026-11-02", 115, 92]],
        {**BASE, "Prijs": "unit_sell_price_inc_vat"},
    )
    newer = _upload(session, cid, [[p.part_number, 7, 5, "2026-11-02", 115, 92]], {})
    (fact,) = _facts(session, cid)
    assert fact.import_job_id == newer and float(fact.units_sold) == 7.0

    _remap(
        session,
        cid,
        {**BASE, "Prijs": "unit_sell_price_inc_vat", "Actieprijs": "unit_promo_price_inc_vat"},
    )
    out = rebuild_job(session, session.get(ImportJob, older))
    assert out["status"] == "no_owned_change"
    (fact,) = _facts(session, cid)
    assert fact.import_job_id == newer and float(fact.units_sold) == 7.0
    assert fact.unit_promo_price is None

    rebuild_job(session, session.get(ImportJob, newer))
    (fact,) = _facts(session, cid)
    assert fact.import_job_id == newer and float(fact.units_sold) == 7.0
    assert float(fact.unit_promo_price) == pytest.approx(92.0) and fact.on_promo is True


def test_a_row_held_back_for_an_unmapped_product_loads_once_it_is_mapped(session: Session) -> None:
    """Trace: steward map -> staging line resolved -> Apply (mark_steward_mapped_cst_lines_resolved
    and the apply step) -> fact row."""
    cid = _customer(session, "CSTRB-HELD")
    p = _product(session, "HELD")
    job = _upload(session, cid, [["NOT-IN-CATALOGUE-1", 6, 2, "2026-11-02", 10, ""]], dict(BASE))
    assert _facts(session, cid) == []
    (line,) = session.scalars(
        select(ImportCustomerSellthroughStagingLine).where(
            ImportCustomerSellthroughStagingLine.import_job_id == job
        )
    ).all()
    assert line.resolution_status != "resolved" and line.apply_status is None

    cand = session.scalar(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.import_job_id == job,
            ImportEntityMappingCandidate.entity_type == "cst_product_token",
        )
    )
    resolve_cst_candidate_sync(session, job, int(cand.id), int(p.id), actor=STEWARD)
    out = run_cst_apply_sync(session, job)
    assert out["outcome"] == "loaded" and out["applied"] == 1
    (fact,) = _facts(session, cid)
    assert fact.product_id == p.id and float(fact.units_sold) == 6.0


def test_re_scoring_gives_open_candidates_the_new_suggestions(session: Session) -> None:
    cid = _customer(session, "CSTRB-SCORE")
    job = _upload(session, cid, [["CSTRB-PN-SCORE-3YR", 1, 1, "2026-11-02", 10, ""]], dict(BASE))
    before = rescore_plan(session)
    p = _product(session, "SCORE")
    plan = rescore_plan(session)
    assert plan["gain_a_suggestion"] == before["gain_a_suggestion"] + 1
    mine = [e for e in plan["examples"] if e["job_id"] == job]
    assert mine and mine[0]["product_id"] == p.id and mine[0]["leftover"] == "-3yr"
    assert mine[0]["ready"] is False  # a catalogue prefix is a suggestion only

    record_learned_trailer(
        session, customer_id=cid, trailer="-3yr", actor=STEWARD, product_id=int(p.id), token="x-3yr"
    )
    plan = rescore_plan(session)
    mine = [e for e in plan["examples"] if e["job_id"] == job]
    assert mine[0]["ready"] is True and mine[0]["reason"].startswith("learned_trailer")

    rescore_open_candidates(session)
    cand = session.scalar(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.import_job_id == job,
            ImportEntityMappingCandidate.entity_type == "cst_product_token",
        )
    )
    assert cand.suggested_entity_id == p.id


def test_the_pivoted_parser_reads_the_promo_price() -> None:
    df = pd.DataFrame(
        [{"Vendor Prod Code": "X1", "MAC": 50, "Incl SP": "115.00", "Prom SP": 92, "45-2026": 3}]
    )
    out = _parse_pivoted_dataframe(
        df,
        field_mapping={
            "Vendor Prod Code": "raw_product_token",
            "MAC": "unit_mac",
            "incl sp": "unit_sell_price",
            "prom sp": "unit_promo_price",
        },
        expected_columns={},
        job_id=1,
        first_data_row=2,
        filename="dispo.xlsx",
        warnings=[],
    )
    assert out.error is None, out.error
    (row,) = out.rows
    assert row["unit_sell_price"] == 115.0 and row["unit_promo_price"] == 92.0


def test_a_layout_made_from_a_job_matches_files_with_the_same_stored_columns(
    session: Session,
) -> None:
    """Multi-row headers: the layout keeps the first row, the stored rows the composed names."""
    from app.services.imports.cst_rebuild import _layouts_for_job, _missing_columns

    cid = _customer(session, "CSTRB-ORIGIN")
    p = _product(session, "ORIGIN")
    first = _upload(session, cid, [[p.part_number, 1, 1, "2026-11-02", 10, ""]], dict(BASE))
    second = _upload(session, cid, [[p.part_number, 2, 1, "2026-11-09", 10, ""]], {})
    lay = _layout(session, cid)
    lay.header_signature = "first-row-only"
    lay.headers = ["zar", "ea"]
    lay.origin_import_job_id = first
    lay.field_mapping = {**BASE, "Unnamed: 6": "name"}
    session.flush()
    cols = [*HEADER, "col_6"]
    found = _layouts_for_job(session, session.get(ImportJob, second), cid, {"week.csv": cols})
    assert found["week.csv"].id == lay.id
    assert _missing_columns(lay, cols) == []
    assert _missing_columns(lay, HEADER) == ["Unnamed: 6"]


def test_a_job_that_owns_no_rows_is_not_re_applied(session: Session) -> None:
    """Rehearsal finding: re-applying a validate-only job loaded its never-loaded lines."""
    from app.services.imports.cst_rebuild import STATUS_NO_OWNED_CHANGE

    cid = _customer(session, "CSTRB-VALID")
    p = _product(session, "VALID")
    job = _upload(
        session, cid, [[p.part_number, 5, 1, "2026-11-02", 115, 92]], dict(BASE), mode="validate"
    )
    assert _facts(session, cid) == []
    _remap(session, cid, {**BASE, "Actieprijs": "unit_promo_price_ex_vat"})
    plan = plan_job(session, session.get(ImportJob, job))
    assert plan.owned_facts == 0 and plan.changed_owned_lines == 0
    out = rebuild_job(session, session.get(ImportJob, job))
    assert out["status"] == STATUS_NO_OWNED_CHANGE
    assert _facts(session, cid) == []
