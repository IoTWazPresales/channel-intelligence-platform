"""Distributor sales and stock on the one matcher (D-068, BACKLOG-302): the steps, and that validate and
the re-check after import give a row the same product. The first part needs no database.
"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.db.session_sync import SessionLocal
from app.ingestion.pipeline import process_import_job_sync
from app.models.dimensions import DimProduct
from app.models.import_distributor_si import ImportDistributorSiStagingLine, ImportEntityMappingCandidate
from app.models.ingestion import ImportJob
from app.services.imports import dsi_product_match as m
from app.services.imports.dsi_distributor_receipt_disambiguation import DistributorReceiptProductIndex, ReceiptLineEvidence
from app.services.imports.dsi_product_running_change import (
    IGNORE_REASON_CUSTOMER_EXCLUDED,
    IGNORE_REASON_NO_CATALOGUE,
    compute_dsi_hard_row_with_product_auto_exclude,
    parse_steward_ignored_line_reason,
)
from app.services.imports.dsi_temporal_supersession import ProductShipmentWindowIndex, ShipmentWindow
from app.services.imports.product_resolution_index_cache import invalidate_product_resolution_index_cache
from tests.rolled_back_async_session import rolled_back_async_session
from tests.test_distributor_sales_inventory_import import _csv_bytes, _private_dsi_catalog, _run_dsi_job, _seed_dsi_catalog
from tests.test_product_resolution_d068 import _index, _row

DAY = date(2026, 6, 15)
#: Two versions of one model: only 12 is valid on DAY; two others without any date.
IDX = _index([
    _row(11, part_number="PN-0011-OLD", sales_model_name="TWIN-7000", retired=date(2025, 6, 30)),
    _row(12, part_number="PN-0012-NEW", sales_model_name="TWIN-7000", launch=date(2025, 7, 1)),
    _row(13, part_number="PN-0013-X", sales_model_name="SAME-8000"),
    _row(14, part_number="PN-0014-X", sales_model_name="SAME-8000"),
    _row(15, part_number="PN-0015-X", sales_model_name="SOLO-9000"),
])


def _receipts(*lines: tuple[str, int, date, float]) -> DistributorReceiptProductIndex:
    index = DistributorReceiptProductIndex()
    for code, product, shipped, quantity in lines:
        index._dist[("disti", code)][product].append(
            ReceiptLineEvidence(product_id=product, ship_date=shipped, pod_date=None, quantity=quantity)
        )
        index._line_counts[("disti", code)] += 1
    return index


def _month(*products: int) -> MagicMock:
    cache = MagicMock()
    cache.product_corroboration.return_value = {
        "distinct_resolved_product_ids": list(products), "distinct_ids_scope": "distributor_specific", "match_count": 1,
    } if products else None
    return cache


def _ctx(**kw) -> m.DsiProductMatchContext:
    return m.DsiProductMatchContext(index=IDX, dist_id_to_canonical={7: "disti"}, **{"corr_cache": _month(), **kw})


def _ask(ctx: m.DsiProductMatchContext, code: str, second: str | None = None, *, day=DAY, dist=7, qty=1, **kw):
    return ctx.resolve(code, second, evidence_date=day, distributor_id=dist, qty_sold=qty, **kw)


def test_what_the_distributor_received_comes_before_the_catalogue_dates() -> None:
    """Rows 5602598 and 5603826 (Warren 2026-12-30): received that month, but outside the catalogue dates."""
    found = _ask(_ctx(corr_cache=_month(11)), "TWIN-7000-E", qty=0)
    assert (found.product_id, found.match.decided_by) == (11, m.STEP_MONTH)
    assert found.tag == "product_resolved_sales_model_name_shipment_disambiguated"
    assert _ask(_ctx(), "TWIN-7000").tag == m.TAG_DATES
    assert _ask(_ctx(), "TWIN-7000").product_id == 12


def test_the_steps_run_in_their_order() -> None:
    receipts = _receipts(("same-8000", 13, date(2026, 6, 1), 50))
    windows = ProductShipmentWindowIndex.from_windows(distributor_windows={
        ("disti", 14): ShipmentWindow(product_id=14, first_ship=date(2026, 1, 1), last_ship=date(2026, 9, 1)),
    })
    earlier = {"same-8000": [(1, 14, 7), (2, 14, 7)]}
    everything = dict(corr_cache=_month(14), receipt_index=receipts, window_index=windows, priors=earlier)
    assert _ask(_ctx(**everything), "SAME-8000").match.decided_by == m.STEP_MONTH
    everything["corr_cache"] = _month()
    by_receipt = _ask(_ctx(**everything), "SAME-8000")
    assert (by_receipt.product_id, by_receipt.match.decided_by) == (13, m.STEP_RECEIPTS)
    # A decided row does not carry the code of an open one.
    assert "ambiguous_product_match" not in by_receipt.diagnostics()
    everything["receipt_index"] = None
    by_stock = _ask(_ctx(**everything), "SAME-8000")
    assert (by_stock.product_id, by_stock.match.decided_by) == (14, m.STEP_STOCK_PERIOD)
    everything["window_index"] = None
    last = _ask(_ctx(**everything), "SAME-8000")
    assert (last.product_id, last.tag) == (14, m.TAG_EARLIER_FILES)


def test_receipts_are_read_once_and_only_when_several_products_are_left() -> None:
    reads = []

    def load():
        reads.append(1)
        return _receipts(("same-8000", 13, date(2026, 6, 1), 50)), None

    ctx = _ctx(load_received=load)
    assert _ask(ctx, "SOLO-9000").product_id == 15
    assert reads == []
    assert [_ask(ctx, "SAME-8000", day=date(2026, 6, d)).product_id for d in (14, 15, 16)] == [13, 13, 13]
    assert reads == [1]


def test_earlier_files_choose_only_among_the_products_left() -> None:
    assert _ask(_ctx(priors={"same-8000": [(1, 15, 7), (2, 15, 7)]}), "SAME-8000").product_id is None
    assert _ask(_ctx(priors={"same-8000": [(1, 13, 8), (2, 13, 8)]}), "SAME-8000").product_id is None  # another distributor
    assert _ask(_ctx(priors={"no-such-code": [(1, 15, 7), (2, 15, 7)]}), "NO-SUCH-CODE").product_id == 15


def test_two_earlier_files_that_disagree_are_told_and_choose_nothing() -> None:
    for code in ("same-8000", "no-such-code"):
        found = _ask(_ctx(priors={code: [(1, 13, 7), (2, 14, 7)]}), code)
        assert found.product_id is None
        assert [p["product_id"] for p in found.evidence.prior_resolution_conflict] == [13, 14]


def test_the_second_code_of_the_row_chooses_between_versions() -> None:
    assert _ask(_ctx(), "SAME-8000", "PN-0014-X").product_id == 14
    found = _ask(_ctx(), "SOLO-9000", "PN-0014-X")
    assert found.product_id == 14
    assert any(n.startswith(m.NOTE_PREFIX + "Matched on the part number.") for n in found.diagnostics())


@pytest.mark.parametrize(("raw", "first", "second", "expected"), [
    ("A", "A", "B", "B"), ("A", "A", " a ", None), ("B", None, "B", None), ("A", "A", None, None)])
def test_second_product_code(raw, first, second, expected) -> None:
    assert m.second_product_code(raw, first, second) == expected


def test_the_quantity_of_each_row_counts_when_it_matters() -> None:
    lines = _receipts(("same-8000", 13, date(2026, 6, 1), 100), ("same-8000", 14, date(2026, 6, 1), 5))
    ctx = _ctx(receipt_index=lines)
    results = [_ask(ctx, "SAME-8000", qty=q).product_id for q in (50, 1, 50)]
    fresh = [_ask(_ctx(receipt_index=lines), "SAME-8000", qty=q).product_id for q in (50, 1, 50)]
    assert results == fresh == [13, None, 13]


def test_a_code_a_person_ignored_never_gets_a_product() -> None:
    ctx = _ctx(ignored={"solo-9000": IGNORE_REASON_CUSTOMER_EXCLUDED, "no-such-code": IGNORE_REASON_NO_CATALOGUE})
    found = _ask(ctx, "SOLO-9000")
    assert (found.product_id, found.error, found.tag) == (None, m.ERROR_IGNORED, None)
    assert _ask(ctx, "NO-SUCH-CODE").error == m.ERROR_UNKNOWN
    diag: list[str] = []
    blocked, reason = compute_dsi_hard_row_with_product_auto_exclude(
        derr=None, rdid=7, perr=found.error, rpid=None, pev=found.evidence, diag=diag,
        steward_ignored_reason=found.ignored_reason,
    )
    assert (blocked, reason, parse_steward_ignored_line_reason(diag)) == (
        False, IGNORE_REASON_CUSTOMER_EXCLUDED, IGNORE_REASON_CUSTOMER_EXCLUDED)
    # The row had its product before the code was ignored: ignoring never covered it.
    assert _ask(ctx, "SOLO-9000", had_product=True).product_id == 15


def test_the_plan_leaves_a_retired_product_to_a_person_except_in_old_files() -> None:
    from app.services.imports.dsi_resolution_plan import plan_dsi_candidate_sync

    idx = _index([_row(1, sales_model_name="GONE-1000", retired=date(2020, 1, 1), active=False)])
    cand = SimpleNamespace(
        id=1, entity_type="product_identifier", normalized_key="gone-1000", status="needs_review", row_count=1,
        total_units=None, total_reported_value=None, sample_raw_values=["GONE-1000"], context={"product_match_status": "no_match"},
    )
    for relaxed in (False, True):
        job = SimpleNamespace(id=1, source=None, staged_metadata={"dsi_historical_product_eligibility_relaxed": relaxed})
        row = plan_dsi_candidate_sync(MagicMock(), cand, job, idx, default_region_id=None, default_channel_id=None)
        assert row["ready"] is relaxed


# --------------------------------------------------------------------------- through the real import


@pytest.fixture(scope="module")
def dsi_source_id() -> int:
    return _seed_dsi_catalog()


@pytest.fixture(autouse=True)
def _no_auto_apply(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.ingestion.dsi_validate_post_sync.schedule_or_enqueue_dsi_post_validate_auto_apply", lambda *a, **k: None)


def _rows(job_id: int) -> list[tuple]:
    with SessionLocal() as db:
        lines = db.scalars(
            select(ImportDistributorSiStagingLine)
            .where(ImportDistributorSiStagingLine.import_job_id == job_id)
            .order_by(ImportDistributorSiStagingLine.source_row_number)
        ).all()
        return [
            (ln.raw_product_token, ln.resolved_product_id, ln.resolution_status,
             parse_steward_ignored_line_reason(ln.diagnostic_codes),
             [c for c in ln.diagnostic_codes or [] if "product" in c and not c.startswith("{") and "shipment_corr" not in c])
            for ln in lines
        ]


def _recheck(job_id: int) -> list[tuple]:
    from app.services.imports.distributor_sales_inventory import refresh_dsi_staging_lines_for_job

    with SessionLocal() as db:
        refresh_dsi_staging_lines_for_job(db, db.get(ImportJob, job_id))
        db.commit()
    return _rows(job_id)


def _candidate(db, job_id: int, code: str) -> ImportEntityMappingCandidate | None:
    return db.scalar(select(ImportEntityMappingCandidate).where(
        ImportEntityMappingCandidate.import_job_id == job_id,
        ImportEntityMappingCandidate.entity_type == "product_identifier",
        ImportEntityMappingCandidate.normalized_key == code.lower(),
    ))


def test_an_ignored_code_stays_ignored_when_the_catalogue_gets_the_product(dsi_source_id: int) -> None:
    with _private_dsi_catalog() as (master, jobs):
        code = f"later-{master.suffix}"
        name = f"dsi_ignored_product_{master.suffix}.csv"
        jobs.file_names.append(name)
        job_id = _run_dsi_job(dsi_source_id, _csv_bytes(
            "distributor_code,sku,date,qty,customer_name\n"
            f"{master.distributor_code},{code},2024-04-01,1,Isolated Customer {master.suffix}\n"
            f"{master.distributor_code},{master.sku},2024-04-01,1,Isolated Customer {master.suffix}\n"
        ), import_mode="validate", filename=name).id
        jobs.ids.append(job_id)
        product_id = None
        try:
            with SessionLocal() as db:
                _candidate(db, job_id, code).status = "ignored"
                product = DimProduct(sku=code, name="Came later", category="Audio", tenant_id="default")
                db.add(product)
                db.commit()
                product_id = int(product.id)
            invalidate_product_resolution_index_cache()
            for rows in (_recheck(job_id), _validate_again(job_id), _recheck(job_id)):
                assert rows[0][1:4] == (None, "staged_only", IGNORE_REASON_NO_CATALOGUE)
                assert rows[1][1] == master.product_id
            with SessionLocal() as db:
                cand = _candidate(db, job_id, code)
                assert cand.status == "ignored"
                assert cand.context["product_match_summary"].startswith("Ignored by a person.")
                # The person opens the code again: now it gets the product.
                cand.status = "needs_review"
                db.commit()
            assert _validate_again(job_id)[0][1] == product_id
        finally:
            _drop_products([product_id], [job_id])


def _validate_again(job_id: int) -> list[tuple]:
    with SessionLocal() as db:
        process_import_job_sync(db, job_id)
    return _rows(job_id)


def _drop_products(ids: list[int | None], job_ids: list[int]) -> None:
    from sqlalchemy import delete, update

    with SessionLocal() as db:
        db.execute(update(ImportDistributorSiStagingLine).where(
            ImportDistributorSiStagingLine.import_job_id.in_(job_ids)).values(resolved_product_id=None))
        db.execute(delete(DimProduct).where(DimProduct.id.in_([i for i in ids if i])))
        db.commit()
    invalidate_product_resolution_index_cache()


def test_the_recheck_gives_the_products_of_validate_with_every_step(dsi_source_id: int, monkeypatch) -> None:
    """The re-check used to skip the receipts, the stock period and the earlier weekly files."""
    with _private_dsi_catalog() as (master, jobs):
        s = master.suffix
        model, unknown, split = f"model-{s}", f"known-by-people-{s}", f"people-disagree-{s}"
        name = f"dsi_same_steps_{s}.csv"
        jobs.file_names.append(name)
        ids: list[int] = []
        with SessionLocal() as db:
            for i in (1, 2):
                product = DimProduct(sku=f"v{i}-{s}", sales_model_name=model, name=f"Version {i}", category="Audio", tenant_id="default")
                db.add(product)
                db.flush()
                ids.append(int(product.id))
            db.commit()
        invalidate_product_resolution_index_cache()
        receipts = DistributorReceiptProductIndex()
        canonical = "the-distributor"
        receipts._dist[(canonical, model)][ids[0]].append(
            ReceiptLineEvidence(product_id=ids[0], ship_date=date(2024, 3, 1), pod_date=None, quantity=99))
        receipts._line_counts[(canonical, model)] = 1
        monkeypatch.setattr(DistributorReceiptProductIndex, "load", classmethod(lambda cls, db, canon: receipts))
        monkeypatch.setattr(
            "app.services.imports.provisional_entity_consolidation.build_distributor_id_to_canonical_key",
            lambda db: {master.distributor_id: canonical})
        monkeypatch.setattr(m, "_earlier_weekly_choices", lambda db, job: {
            unknown: [(1, ids[1], master.distributor_id), (2, ids[1], master.distributor_id)],
            split: [(1, ids[0], master.distributor_id), (2, ids[1], master.distributor_id)],
        })
        job_id = _run_dsi_job(dsi_source_id, _csv_bytes(
            "distributor_code,sku,date,qty,customer_name\n" + "".join(
                f"{master.distributor_code},{code},2024-04-0{n},1,Isolated Customer {s}\n"
                for n, code in enumerate((model, unknown, split, master.sku), 1))
        ), import_mode="validate", filename=name, dsi_workflow_mode_explicit="weekly").id
        jobs.ids.append(job_id)
        try:
            at_validate = _rows(job_id)
            assert [r[1] for r in at_validate] == [ids[0], ids[1], None, master.product_id]
            assert "ambiguous_product_match" not in at_validate[0][4]
            # What the row says about its customer and its receipt stays.
            with SessionLocal() as db:
                codes = db.scalars(select(ImportDistributorSiStagingLine.diagnostic_codes).where(
                    ImportDistributorSiStagingLine.import_job_id == job_id)
                    .order_by(ImportDistributorSiStagingLine.source_row_number)).first()
            assert "distributor_receipt_single" in codes and any("customer" in c for c in codes)
            # Two earlier files that disagree used to stop the whole import: the note was written into
            # an object that is no dict.
            with SessionLocal() as db:
                cand = _candidate(db, job_id, split)
                assert cand.context["conflict_flag"] is True
                assert [p["product_id"] for p in cand.context["prior_resolution_conflict"]] == ids
            assert _recheck(job_id) == at_validate
        finally:
            _drop_products(ids, [job_id])


# --- independent review, 30 Dec 2026 ---------------------------------------------------------------------


def test_two_saved_links_that_differ_in_their_spaces_keep_their_own_product() -> None:
    index = _index([_row(11, part_number="PN-0011"), _row(12, part_number="PN-0012")],
                   steward={"code z": 11, "code  z": 12})
    for order in (("CODE Z", "CODE  Z"), ("CODE  Z", "CODE Z")):
        ctx = m.DsiProductMatchContext(index=index, corr_cache=_month())
        assert {code: _ask(ctx, code).product_id for code in order} == {"CODE Z": 11, "CODE  Z": 12}


def test_the_quantity_counts_as_it_is_stored() -> None:
    """The re-check reads four decimals; the import must not decide on a fifth."""
    lines = _receipts(("same-8000", 13, date(2026, 6, 1), 10), ("same-8000", 14, date(2026, 6, 1), 20))
    at_import, stored = (_ask(_ctx(receipt_index=lines), "SAME-8000", qty=Decimal(q)) for q in ("10.00001", "10.0000"))
    assert at_import.product_id == stored.product_id
    assert _ask(_ctx(receipt_index=lines), "SAME-8000", qty=Decimal("10.0001")).product_id == 14


def test_a_choice_for_an_unknown_distributor_or_twice_from_one_file_is_no_choice() -> None:
    assert _ask(_ctx(priors={"same-8000": [(1, 13, None), (2, 13, None)]}), "SAME-8000").product_id is None
    assert _ask(_ctx(priors={"same-8000": [(1, 13, 8), (2, 13, 9)]}), "SAME-8000", dist=None).product_id is None
    assert _ask(_ctx(priors={"same-8000": [(2, 13, 7), (2, 13, 7)]}), "SAME-8000").product_id is None
    assert _ask(_ctx(priors={"same-8000": [(2, 13, 7), (1, 13, 7)]}), "SAME-8000").product_id == 13


def test_earlier_weekly_choices_know_their_distributor_and_leave_out_later_and_other_files(dsi_source_id: int, monkeypatch) -> None:
    monkeypatch.setattr("app.services.imports.dsi_weekly_auto_resolution.weekly_auto_resolution_active", lambda job: True)
    monkeypatch.setattr("app.services.imports.dsi_weekly_auto_resolution.intelligence_tier_from_job", lambda job: "automatic")
    code = f"weekly-{uuid4().hex}"
    with SessionLocal() as db:
        product = db.scalar(select(DimProduct.id).limit(1))
        jobs = []
        for context in ({"dominant_unresolved_distributor_id": 8}, {"unresolved_distributor_ids": [7, 8]}, {},
                        {"dominant_unresolved_distributor_id": 9}, {}, None):
            job = ImportJob(source_id=dsi_source_id, tenant_id="default", status="completed", file_name=f"{code}.csv",
                            staged_metadata={"dsi_workflow_mode": "historical" if context == {"dominant_unresolved_distributor_id": 9} else "weekly"})
            db.add(job)
            db.flush()
            jobs.append(job)
            if len(jobs) != 5:
                db.add(ImportEntityMappingCandidate(
                    import_job_id=job.id, source_definition_id=dsi_source_id, entity_type="product_identifier",
                    normalized_key=code, status="resolved", suggested_entity_id=product, context=context or {"later": True}))
        db.flush()
        found = m._earlier_weekly_choices(db, jobs[4])[code]
        assert sorted(found, key=str) == sorted([
            (jobs[0].id, product, 8), (jobs[1].id, product, 7), (jobs[1].id, product, 8), (jobs[2].id, product, None),
        ], key=str)
        db.rollback()


def test_the_recheck_keeps_a_distributor_the_import_found_by_itself(dsi_source_id: int) -> None:
    from app.services.imports.distributor_sales_inventory import DISTRIBUTOR_FOUND_BY_IMPORT

    with _private_dsi_catalog() as (master, jobs):
        name = f"dsi_found_distributor_{master.suffix}.csv"
        jobs.file_names.append(name)
        job_id = _run_dsi_job(dsi_source_id, _csv_bytes(
            "distributor_code,sku,date,qty,customer_name\n"
            f"no-such-{master.suffix},{master.sku},2024-04-01,1,Isolated Customer {master.suffix}\n"
            f"no-such-{master.suffix},{master.sku},2024-04-02,1,Isolated Customer {master.suffix}\n"
        ), import_mode="validate", filename=name).id
        jobs.ids.append(job_id)
        with SessionLocal() as db:
            line = db.scalars(select(ImportDistributorSiStagingLine).where(
                ImportDistributorSiStagingLine.import_job_id == job_id)
                .order_by(ImportDistributorSiStagingLine.source_row_number)).first()
            line.resolved_distributor_id = master.distributor_id
            line.diagnostic_codes = [*(line.diagnostic_codes or []), DISTRIBUTOR_FOUND_BY_IMPORT[1]]
            db.commit()
        _recheck(job_id)
        with SessionLocal() as db:
            lines = db.scalars(select(ImportDistributorSiStagingLine).where(
                ImportDistributorSiStagingLine.import_job_id == job_id)
                .order_by(ImportDistributorSiStagingLine.source_row_number)).all()
            assert [ln.resolved_distributor_id for ln in lines] == [master.distributor_id, None]
            assert DISTRIBUTOR_FOUND_BY_IMPORT[1] in lines[0].diagnostic_codes


def test_confirming_an_existing_link_makes_it_a_saved_choice(dsi_source_id: int) -> None:
    from app.models.mapping import ProductAlias
    from app.services.imports.dsi_steward_candidate_ops import execute_resolve_dsi_product

    code = f"link-{uuid4().hex}"
    async def confirm() -> None:
        async with rolled_back_async_session() as db:
            product = DimProduct(sku=f"P{uuid4().hex}", name="Linked before", category="Audio", tenant_id="default")
            job = ImportJob(source_id=dsi_source_id, tenant_id="default", status="completed", file_name=f"{code}.csv")
            db.add_all([product, job])
            await db.flush()
            link = ProductAlias(tenant_id="default", product_id=product.id, alias_value=code, alias_kind="old", confidence="medium")
            cand = ImportEntityMappingCandidate(
                import_job_id=job.id, source_definition_id=dsi_source_id, entity_type="product_identifier",
                normalized_key=code, status="needs_review", sample_raw_values=[code], context={})
            db.add_all([link, cand])
            await db.flush()
            await execute_resolve_dsi_product(
                db, cand, product_id=product.id, raw_token=None, confirm_ineligible_product=True, audit_note="test")
            assert (link.confidence, cand.status) == ("steward_approved", "resolved")

    asyncio.run(confirm())
    invalidate_product_resolution_index_cache()


def test_a_saved_link_stays_when_its_text_is_a_barcode_or_another_column_says_otherwise() -> None:
    barcode = "4711081465669"
    index = _index([_row(11, part_number="PN-0011", ean=barcode), _row(12, part_number="PN-0012", ean=barcode),
                    _row(13, part_number="PN-0013", ean="4711081465676")], steward={barcode: 12, "4711081465676": 12})
    for month in ((11,), ()):
        ctx = m.DsiProductMatchContext(index=index, corr_cache=_month(*month))
        assert [_ask(ctx, *codes).product_id for codes in (
            (barcode,), ("4711081465676",), (barcode, "PN-0011"), (barcode, "4711081465676"))] == [12] * 4


def test_the_months_of_a_file_are_those_of_its_rows() -> None:
    import pandas as pd
    from app.services.imports.distributor_sales_inventory import _evidence_months_from_df

    file = pd.DataFrame({"date": ["2026-06-01", "07/15/2026", "no date", None]})
    assert _evidence_months_from_df(file, "date") == {"2026-06", "2026-07"}


def test_what_only_other_distributors_received_is_no_evidence_in_the_plan() -> None:
    from app.services.imports.dsi_product_shipment_tiebreak import parse_candidate_shipment_evidence

    found = parse_candidate_shipment_evidence({
        "shipment_distinct_product_ids": [11, 12], "dominant_unresolved_distributor_id": 7,
        "shipment_cross_distributor_corroboration": {"distinct_resolved_product_ids": [11]}})
    assert found.stored_distinct_product_ids == (12,)
