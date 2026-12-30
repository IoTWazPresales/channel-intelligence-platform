"""N-0111 (Warren 2026-10-19): sell-through product identifiers are separate slots, resolved in the
platform order Part number -> Barcode -> Sales model (customer product code through the customer's
aliases). One rolled-back transaction; cip_test only.

- a file whose part number, barcode and sales model all agree;
- a file with only the EAN; only the UPC (matches Product Master UPC); only the sales model;
- identifiers that disagree are flagged and not loaded as a guess; the steward sees every identifier;
- the customer's own product code resolves only through that customer's aliases;
- totals-only pricing: unit price and cost are derived, marked, and the totals stay as given;
- a file read through an older layout (one product column) loads exactly as before;
- a saved older layout can be re-mapped into the new slots.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.sync_url import sqlalchemy_sync_engine_url
from app.models.customer_article_alias import CustomerArticleAlias
from app.models.customer_cst_report_slot import CustomerCstReportSlot
from app.models.customer_report_config import CustomerReportConfig
from app.models.customer_sellthrough_layout import CustomerSellthroughLayout
from app.models.dimensions import DimCustomer, DimProduct
from app.models.fact_customer_sellthrough import FactCustomerSellthrough
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine
from app.models.import_distributor_si import ImportEntityMappingCandidate
from app.models.ingestion import ImportJob
from app.services.imports.cst_batch import create_cst_batch_job_sync
from app.services.imports.cst_layouts import (
    customer_feed_layouts,
    create_customer_upload_jobs,
    find_matching_layout,
    get_or_create_anchor_source,
    inspect_files_for_customer,
)
from app.services.imports.cst_mapping_candidates import resolve_cst_candidate_sync
from app.services.imports.customer_sell_through import resolve_product_id_for_sellthrough
from app.services.imports.distributor_sales_inventory import _load_product_resolution_index
from app.services.imports.import_load_report import load_report_sync
from app.services.imports.product_resolution_index_cache import invalidate_product_resolution_index_cache


@pytest.fixture
def session():
    engine = create_engine(sqlalchemy_sync_engine_url(get_settings().database_url_sync))
    with engine.connect() as conn:
        if conn.execute(text("select current_database()")).scalar() != "cip_test":
            pytest.skip("cip_test only")
        if not conn.execute(
            text(
                "select count(*) from information_schema.columns where table_name = "
                "'import_customer_sellthrough_staging_line' and column_name = 'product_match_tier'"
            )
        ).scalar():
            pytest.skip("20261019_0044 is not applied")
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
    db.add(CustomerReportConfig(customer_id=cust.id, reports_expected=True, expected_cadence="weekly"))
    db.flush()
    return int(cust.id)


def _product(db: Session, tag: str, n: int) -> DimProduct:
    p = DimProduct(
        sku=f"N0111M-SKU-{tag}",
        name=f"N0111M product {tag}",
        part_number=f"N0111M-PN-{tag}",
        ean=f"99900011100{n}1",
        upc=f"99900011100{n}2"[1:],
        sales_model_name=f"N0111M-MODEL-{tag}",
    )
    db.add(p)
    db.flush()
    invalidate_product_resolution_index_cache()
    return p


def _two_products(db: Session) -> tuple[DimProduct, DimProduct]:
    return _product(db, "A", 1), _product(db, "B", 2)


def _csv(header: list[str], rows: list[list]) -> bytes:
    return ("\n".join(",".join("" if c is None else str(c) for c in r) for r in [header, *rows]) + "\n").encode()


# Headers no alias knows, so the mapping step has to map them; the layout names each identifier.
HEADER = ["PN", "Strekkode", "Modelnaam", "Stuks", "Voorraad", "Verkoopdatum"]
SLOTS = {
    "PN": "raw_part_number_token",
    "Strekkode": "raw_barcode_token",
    "Modelnaam": "raw_sales_model_token",
    "Stuks": "units_sold",
    "Voorraad": "reported_soh",
    "Verkoopdatum": "raw_period_ref",
}
DAY = "2026-03-02"


def _upload(db: Session, cid: int, data: bytes, mapping: dict[str, str], *, name: str = "Layout") -> dict:
    info = inspect_files_for_customer(db, cid, [("file.csv", data)])[0]
    out = create_customer_upload_jobs(
        db,
        customer_id=cid,
        filenames_and_bytes=[("file.csv", data)],
        new_layouts=[{"signature": info["layout_signature"], "name": name, "field_mapping": mapping}],
        import_mode="apply",
    )
    assert [o["outcome"] for o in out] == ["created"], out
    return out[0]


def _lines(db: Session, job_id: int) -> list[ImportCustomerSellthroughStagingLine]:
    return list(
        db.scalars(
            select(ImportCustomerSellthroughStagingLine)
            .where(ImportCustomerSellthroughStagingLine.import_job_id == job_id)
            .order_by(ImportCustomerSellthroughStagingLine.source_row_number)
        ).all()
    )


def _fact_products(db: Session, cid: int) -> list[int]:
    return sorted(
        int(p) for p in db.scalars(select(FactCustomerSellthrough.product_id).where(FactCustomerSellthrough.customer_id == cid))
    )


def test_a_file_with_all_three_identifiers_agreeing_loads_on_the_part_number_tier(session: Session) -> None:
    a, b = _two_products(session)
    cid = _customer(session, "N0111M-AGREE")
    data = _csv(
        HEADER,
        [
            [a.part_number, a.ean, a.sales_model_name, 3, 20, DAY],
            [b.part_number, b.ean, b.sales_model_name, 5, 30, DAY],
        ],
    )
    out = _upload(session, cid, data, SLOTS)
    lines = _lines(session, out["import_job_id"])
    assert [ln.resolved_product_id for ln in lines] == [a.id, b.id]
    assert {ln.product_match_tier for ln in lines} == {"part_number"}
    first = lines[0]
    # Each identifier is stored separately, as the file gave it.
    assert (first.raw_part_number_token, first.raw_barcode_token, first.raw_sales_model_token) == (
        a.part_number,
        a.ean,
        a.sales_model_name,
    )
    assert first.raw_product_token is None
    check = first.product_identifier_check
    assert check["result"] == "resolved" and check["product_id"] == a.id
    assert [(o["slot"], o["status"]) for o in check["outcomes"]] == [
        ("part_number", "unique"),
        ("barcode", "unique"),
        ("sales_model", "unique"),
    ]
    assert _fact_products(session, cid) == sorted([a.id, b.id])


@pytest.mark.parametrize(
    "column, header, value, tier",
    [
        ("raw_barcode_token", "Strekkode", lambda p: p.ean, "ean"),
        ("raw_barcode_token", "Strekkode", lambda p: p.upc, "upc"),
        ("raw_sales_model_token", "Modelnaam", lambda p: p.sales_model_name, "sales_model_name"),
        ("raw_part_number_token", "PN", lambda p: p.part_number, "part_number"),
    ],
    ids=["only-EAN", "only-UPC-matches-PM-UPC", "only-sales-model", "only-part-number"],
)
def test_a_file_with_one_identifier_resolves_on_that_identifiers_tier(session: Session, column, header, value, tier) -> None:
    a, b = _two_products(session)
    cid = _customer(session, f"N0111M-ONE-{tier.upper()}")
    mapping = {header: column, "Stuks": "units_sold", "Voorraad": "reported_soh", "Verkoopdatum": "raw_period_ref"}
    data = _csv([header, "Stuks", "Voorraad", "Verkoopdatum"], [[value(a), 4, 10, DAY], [value(b), 6, 12, DAY]])
    out = _upload(session, cid, data, mapping)
    lines = _lines(session, out["import_job_id"])
    assert [ln.resolved_product_id for ln in lines] == [a.id, b.id]
    assert {ln.product_match_tier for ln in lines} == {tier}
    assert getattr(lines[0], column) == value(a)
    assert _fact_products(session, cid) == sorted([a.id, b.id])
    assert float(session.scalar(select(func.sum(FactCustomerSellthrough.units_sold)).where(FactCustomerSellthrough.customer_id == cid))) == 10.0


def test_a_barcode_decides_and_a_disagreeing_part_number_is_flagged_not_blocking(session: Session) -> None:
    """D-068 step 3 (Warren 2026-12-10): replaces the former part-number conflict."""
    a, b = _two_products(session)
    cid = _customer(session, "N0111M-DISAGREE")
    data = _csv(
        HEADER,
        [
            [a.part_number, a.ean, a.sales_model_name, 3, 20, DAY],  # agrees
            [a.part_number, b.ean, None, 7, 9, DAY],  # part number says A, barcode says B
            ["N0111M-UNKNOWN", b.upc, None, 2, 4, DAY],  # unknown part number, barcode finds B
        ],
    )
    out = _upload(session, cid, data, SLOTS)
    job_id = out["import_job_id"]
    ok, flagged, by_barcode = _lines(session, job_id)
    assert (ok.resolved_product_id, ok.product_match_tier) == (a.id, "part_number")
    assert (flagged.resolved_product_id, flagged.product_match_tier) == (b.id, "barcode_override")
    flags = flagged.product_identifier_check["flags"]
    assert [(f["code"], f["slot"], f["product_ids"]) for f in flags] == [
        ("identifier_disagrees_with_barcode", "part_number", [a.id])
    ]
    assert (by_barcode.resolved_product_id, by_barcode.product_match_tier) == (b.id, "upc")
    assert _fact_products(session, cid) == sorted([a.id, b.id])
    assert float(session.scalar(select(func.sum(FactCustomerSellthrough.units_sold)).where(FactCustomerSellthrough.customer_id == cid))) == 12.0
    # The disagreement is on the job for the Product Master worklist.
    job = session.get(ImportJob, job_id)
    entries = job.staged_metadata["cst_product_flags"]["entries"]
    assert [(e["code"], e["token"], e["product_id"], e["rows"]) for e in entries] == [
        ("identifier_disagrees_with_barcode", a.part_number, b.id, 1)
    ]


def test_the_part_number_decides_over_the_model_name_and_the_row_shows_both_products(session: Session) -> None:
    """D-068, Warren 2026-12-29: without a deciding barcode the row is matched and flagged, not held."""
    a, b = _two_products(session)
    cid = _customer(session, "N0111M-PN-OVER-MODEL")
    out = _upload(session, cid, _csv(HEADER, [[a.part_number, None, b.sales_model_name, 7, 9, DAY]]), SLOTS)
    job_id = out["import_job_id"]
    (line,) = _lines(session, job_id)
    assert (line.resolved_product_id, line.resolution_status, line.product_match_tier) == (a.id, "resolved", "part_number")
    check = line.product_identifier_check
    assert check["decided_by"] == "part_number_over_model"
    assert [(f["code"], f["product_id"], f["product_ids"]) for f in check["flags"]] == [
        ("part_number_over_model", a.id, [b.id])
    ]
    assert _fact_products(session, cid) == [a.id]
    # It is information, not a task: no candidate and no Product Master worklist entry.
    assert not session.scalar(
        select(func.count(ImportEntityMappingCandidate.id)).where(
            ImportEntityMappingCandidate.import_job_id == job_id,
            ImportEntityMappingCandidate.entity_type == "cst_product_token",
        )
    )
    assert not (session.get(ImportJob, job_id).staged_metadata.get("cst_product_flags") or {}).get("entries")


def test_identifiers_that_disagree_without_a_barcode_are_a_conflict_for_the_steward(session: Session) -> None:
    """The customer's own confirmed article link against the part number (unchanged)."""
    a, b = _two_products(session)
    cid = _customer(session, "N0111M-DISAGREE-NB")
    for art, p in (("art-1", a), ("art-2", b)):
        session.add(CustomerArticleAlias(customer_id=cid, article_no_normalized=art, product_id=p.id, status="confirmed"))
    session.flush()
    data = _csv(
        ["PN", "Artikel", "Stuks", "Voorraad", "Verkoopdatum"],
        [
            [a.part_number, "ART-1", 3, 20, DAY],  # agrees
            [a.part_number, "ART-2", 7, 9, DAY],  # part number says A, the customer's article says B
        ],
    )
    slots = {"PN": "raw_part_number_token", "Artikel": "raw_article_token", "Stuks": "units_sold",
             "Voorraad": "reported_soh", "Verkoopdatum": "raw_period_ref"}
    out = _upload(session, cid, data, slots)
    job_id = out["import_job_id"]
    ok, bad = _lines(session, job_id)
    assert (ok.resolved_product_id, ok.product_match_tier) == (a.id, "part_number")
    assert bad.resolved_product_id is None and bad.resolution_status == "unresolved"
    assert bad.product_match_tier == "identifier_conflict"
    assert bad.product_identifier_check["result"] == "conflict"
    assert {tuple(o["product_ids"]) for o in bad.product_identifier_check["outcomes"]} == {(a.id,), (b.id,)}
    assert _fact_products(session, cid) == [a.id]

    cand = session.scalar(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.import_job_id == job_id,
            ImportEntityMappingCandidate.entity_type == "cst_product_token",
        )
    )
    assert cand is not None and cand.normalized_key == a.part_number.lower() and cand.row_count == 1
    assert cand.context["identifier_conflict_rows"] == 1
    shown = cand.context["identifier_rows"][0]
    assert shown["identifiers"] == {"part_number": a.part_number, "customer_code": "ART-2"}
    assert shown["tier"] == "identifier_conflict"
    # Both products are in the catalogue: an ignore would not call this a catalogue gap.
    assert sorted(cand.context["catalogue_product_ids"]) == sorted([a.id, b.id])

    # The steward chooses A; reprocessing the job then loads the row.
    from app.ingestion.pipeline import process_import_job_sync
    from app.services.imports.cst_resolution_plan import build_cst_resolution_plan_sync

    assert build_cst_resolution_plan_sync(session, job_id)["summary"]["ready"] == 0
    resolve_cst_candidate_sync(session, job_id, int(cand.id), int(a.id))
    process_import_job_sync(session, job_id)
    lines = _lines(session, job_id)
    assert [ln.resolved_product_id for ln in lines] == [a.id, a.id]
    assert lines[1].product_match_tier == "steward"
    assert float(session.scalar(select(func.sum(FactCustomerSellthrough.units_sold)).where(FactCustomerSellthrough.customer_id == cid))) == 10.0


def test_a_catalogue_gap_leaves_a_row_whose_confirmed_article_names_another_product(session: Session) -> None:
    from app.services.imports.product_master_gap_resolve import apply_gap_resolve, preview_gap_resolve

    a, b = _two_products(session)
    cid = _customer(session, "N0111M-GAP-ARTICLE")
    session.add(CustomerArticleAlias(customer_id=cid, article_no_normalized="art-2", product_id=b.id, status="confirmed"))
    session.flush()
    slots = {"PN": "raw_part_number_token", "Artikel": "raw_article_token", "Stuks": "units_sold",
             "Voorraad": "reported_soh", "Verkoopdatum": "raw_period_ref"}
    out = _upload(session, cid, _csv(list(slots), [[a.part_number, "ART-2", 7, 9, DAY]]), slots)
    (line,) = _lines(session, out["import_job_id"])
    candidate = session.scalar(
        select(ImportEntityMappingCandidate.id).where(
            ImportEntityMappingCandidate.import_job_id == line.import_job_id,
            ImportEntityMappingCandidate.entity_type == "cst_product_token",
        )
    )
    item = preview_gap_resolve(session, [], [candidate])["items"][0]
    assert (item["product_id"], item["counts"]["cst_staging"]) == (a.id, 0)
    result = apply_gap_resolve(session, tokens=[], candidate_ids=[candidate], confirm=True)
    assert result["items"][0]["action"] == "skipped_no_lines"
    session.refresh(line)
    assert line.resolved_product_id is None


@pytest.mark.parametrize("per_customer", [False, True])
def test_the_automatic_recheck_leaves_out_codes_a_person_ignored(session: Session, monkeypatch, per_customer) -> None:
    from contextlib import nullcontext

    from app.api.v1.endpoints import cst_steward
    from app.services.imports.cst_feed_customers import scoped_key

    cid = _customer(session, "N0111M-RECHECK")
    data = _csv(HEADER, [["N0111M-PN-A", None, None, 3, 20, DAY], ["N0111M-PN-B", None, None, 2, 5, DAY]])
    job_id = _upload(session, cid, data, SLOTS)["import_job_id"]
    ignored, waiting = _lines(session, job_id)
    candidate = session.scalar(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.import_job_id == job_id,
            ImportEntityMappingCandidate.normalized_key == "n0111m-pn-a",
        )
    )
    candidate.status = "ignored"
    if per_customer:  # a feed with a customer column keeps the decision per customer
        ignored.raw_customer_token = "Shop 1"
        candidate.normalized_key = scoped_key("Shop 1", "n0111m-pn-a")
    session.flush()
    _a, b = _two_products(session)
    monkeypatch.setattr(cst_steward, "SessionLocal", lambda: nullcontext(session))
    out = cst_steward.reresolve_job_residuals(job_id=job_id, apply=False, x_user_id=None)
    assert (out["unresolved_before"], out["newly_resolved"]) == (1, 1)
    assert [ignored.resolved_product_id, waiting.resolved_product_id] == [None, b.id]


def test_a_product_whose_catalogue_barcode_differs_is_a_ready_suggestion_not_a_resolution(session: Session) -> None:
    """D-068 step 5: the barcode names nothing; the model names A, which holds another barcode."""
    from app.services.imports.cst_mapping_candidates import (
        classify_cst_candidate_plan_class,
        ignore_cst_candidate_sync,
        serialize_cst_candidate,
    )

    a, _b = _two_products(session)
    cid = _customer(session, "N0111M-BC-DIFFERS")
    file_code = "4719999900017"
    out = _upload(session, cid, _csv(HEADER, [[None, file_code, a.sales_model_name, 3, 20, DAY]]), SLOTS)
    job_id = out["import_job_id"]
    (line,) = _lines(session, job_id)
    assert line.resolved_product_id is None and line.product_match_tier == "barcode_differs"
    assert line.product_identifier_check["suggested_product_ids"] == [a.id]
    assert _fact_products(session, cid) == []

    cand = session.scalar(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.import_job_id == job_id,
            ImportEntityMappingCandidate.entity_type == "cst_product_token",
        )
    )
    (sug,) = cand.context["suggestions"]
    assert (sug["dim_id"], sug["reason"]) == (a.id, "identifier_match_barcode_differs")
    assert sug["file_barcodes"] == [file_code]
    assert sorted(sug["catalogue_barcodes"]) == sorted([a.ean, a.upc])
    assert classify_cst_candidate_plan_class(serialize_cst_candidate(cand)) == ("ready_to_map", True)
    job = session.get(ImportJob, job_id)
    (entry,) = job.staged_metadata["cst_product_flags"]["entries"]
    assert (entry["code"], entry["barcode"], entry["product_id"]) == ("barcode_missing_in_catalogue", file_code, a.id)

    # Ignoring it does not call it a catalogue gap: the catalogue has the product.
    ignore_cst_candidate_sync(session, job_id, int(cand.id))
    session.refresh(cand)
    assert cand.context["steward_ignore_reason_code"] == "ignore_catalogue_has_product"
    assert cand.context["catalogue_gap"] is False


def test_the_customers_own_product_code_resolves_only_through_the_customers_aliases(session: Session) -> None:
    a, b = _two_products(session)
    cid = _customer(session, "N0111M-CODE")
    other = _customer(session, "N0111M-CODE-OTHER")
    session.add(CustomerArticleAlias(customer_id=cid, article_no_normalized="art-77", product_id=a.id, status="confirmed"))
    # Another customer's alias for the same code must not be used.
    session.add(CustomerArticleAlias(customer_id=other, article_no_normalized="art-88", product_id=b.id, status="confirmed"))
    session.flush()
    header = ["Kliente Kode", "Stuks", "Voorraad", "Verkoopdatum"]
    mapping = {"Kliente Kode": "raw_article_token", "Stuks": "units_sold", "Voorraad": "reported_soh", "Verkoopdatum": "raw_period_ref"}
    data = _csv(
        header,
        [
            ["ART-77", 3, 20, DAY],  # this customer's alias -> A
            ["ART-88", 1, 5, DAY],  # only another customer has this alias
            [b.sku, 2, 5, DAY],  # equals a Product Master SKU, but a customer code is not matched to Product Master
        ],
    )
    out = _upload(session, cid, data, mapping)
    lines = _lines(session, out["import_job_id"])
    assert [ln.resolved_product_id for ln in lines] == [a.id, None, None]
    assert lines[0].product_match_tier == "customer_alias"
    assert _fact_products(session, cid) == [a.id]


def test_barcode_override_loads_and_preserves_the_confirmed_alias(
    session: Session, monkeypatch
) -> None:
    a, b = _two_products(session)
    cid = _customer(session, "N0111M-CODE-CONFLICT")
    session.add(CustomerArticleAlias(customer_id=cid, article_no_normalized="art-77", product_id=a.id, status="confirmed"))
    session.flush()
    header = ["Strekkode", "Kliente Kode", "Stuks", "Voorraad", "Verkoopdatum"]
    mapping = {
        "Strekkode": "raw_barcode_token",
        "Kliente Kode": "raw_article_token",
        "Stuks": "units_sold",
        "Voorraad": "reported_soh",
        "Verkoopdatum": "raw_period_ref",
    }
    proposals = []
    from app.services.imports.customer_sell_through import propose_customer_article_alias

    def record_proposal(*args, **kwargs):
        proposals.append(kwargs["product_id"])
        return propose_customer_article_alias(*args, **kwargs)

    monkeypatch.setattr(
        "app.services.imports.customer_sell_through.propose_customer_article_alias", record_proposal
    )
    data = _csv(header, [[b.ean, "ART-77", 3, 20, DAY], [a.ean, "ART-77", 2, 20, DAY]])
    out = _upload(session, cid, data, mapping)
    job = session.get(ImportJob, out["import_job_id"])
    override, good = _lines(session, job.id)
    assert (override.resolved_product_id, override.product_match_tier) == (b.id, "barcode_override")
    assert override.product_identifier_check["override"] == "barcode"
    overridden = override.product_identifier_check["overridden_slots"]
    assert [(o["slot"], o["product_ids"]) for o in overridden] == [
        ("customer_code", [a.id]),
    ]
    assert (good.resolved_product_id, good.product_match_tier) == (a.id, "ean")
    assert _fact_products(session, cid) == sorted([a.id, b.id])
    assert proposals == [a.id]
    aliases = session.scalars(
        select(CustomerArticleAlias).where(CustomerArticleAlias.customer_id == cid)
    ).all()
    assert [(alias.product_id, alias.status) for alias in aliases] == [(a.id, "confirmed")]
    report = load_report_sync(session, job)
    assert report["rows_loaded"] == 2 and report["rows_not_loaded"] == 0
    assert report["rows_loaded_with_article_barcode_override"] == 1


def test_multi_week_file_records_each_week_and_older_file_keeps_last_report_date(
    session: Session,
) -> None:
    a, _ = _two_products(session)
    cid = _customer(session, "N0111M-REPORT-WEEKS")
    period = "Week Start (Mon)"
    header = [*HEADER[:-1], period]
    mapping = {name: field for name, field in SLOTS.items() if name != "Verkoopdatum"}
    mapping[period] = "raw_period_ref"
    dates = [date(2026, 3, 2), date(2026, 3, 16)]
    data = _csv(header, [[None, a.ean, None, 2, 10, day] for day in dates])
    out = _upload(session, cid, data, mapping)
    job = session.get(ImportJob, out["import_job_id"])
    file_period, = job.staged_metadata["cst_file_periods"]
    assert (file_period["period_start_date"], file_period["source"], file_period["flags"]) == (
        dates[-1].isoformat(), "row_periods", [],
    )
    flat = job.staged_metadata["customer_sellthrough_flat"]
    assert flat["period_start_date"] == dates[-1].isoformat()
    assert [line.period_start_date for line in _lines(session, job.id)] == dates
    slots = select(CustomerCstReportSlot).where(CustomerCstReportSlot.customer_id == cid)
    assert {slot.week_start_date: slot.status for slot in session.scalars(slots)} == {
        day: "received" for day in dates
    }
    older = date(2026, 3, 9)
    result, = create_customer_upload_jobs(
        session, customer_id=cid,
        filenames_and_bytes=[("older.csv", _csv(header, [[None, a.ean, None, 1, 5, older]]))],
        import_mode="validate",
    )
    older_job = session.get(ImportJob, result["import_job_id"])
    older_period, = older_job.staged_metadata["cst_file_periods"]
    assert older_period["period_start_date"] == older.isoformat()
    assert older_period["flags"] == ["period_steward_missing"]
    assert {slot.week_start_date for slot in session.scalars(slots)} == {*dates, older}
    cfg = session.scalar(
        select(CustomerReportConfig).where(CustomerReportConfig.customer_id == cid)
    )
    assert cfg.last_report_received == dates[-1]


def test_pivoted_weekly_report_records_receipt_for_each_week(session: Session) -> None:
    cid = _customer(session, "N0111M-PIVOTED-RECEIPTS")
    fixture = Path(__file__).parent / "fixtures" / "customer_reports" / "pivoted_weekly.xlsx"
    job = create_cst_batch_job_sync(
        session,
        customer_id=cid,
        filenames_and_bytes=[(fixture.name, fixture.read_bytes())],
        report_structure_type="pivoted",
        field_mapping={
            "SKU": "raw_product_token", "Store": "raw_location_token", "SOH": "reported_soh"
        },
    )
    assert job.stage == "validated"
    weeks = {line.period_start_date for line in _lines(session, job.id)}
    assert len(weeks) >= 3
    summary = job.staged_metadata["customer_sellthrough_pivoted"]
    assert summary["period_start_date"] == max(weeks).isoformat()
    assert "period_steward_missing" not in summary["warnings"]
    receipt_weeks = session.scalars(
        select(CustomerCstReportSlot.week_start_date)
        .where(CustomerCstReportSlot.customer_id == cid)
    ).all()
    assert set(receipt_weeks) == weeks


def _residual_fixture(session: Session):
    from app.services.imports.customer_sell_through import customer_sellthrough_source_key

    a, b = _two_products(session)
    ignored_product = _product(session, "C", 3)
    cid = _customer(session, "CST-RECHECK")
    first, latest = date(2026, 3, 2), date(2026, 3, 9)
    source = get_or_create_anchor_source(session)
    cfg = session.scalar(select(CustomerReportConfig).where(CustomerReportConfig.customer_id == cid))
    cfg.last_report_received = first
    older = ImportJob(
        source_id=source.id, template_slug="customer_sell_through", file_name="prior.csv",
        created_at=datetime(2026, 3, 20, tzinfo=UTC), stage="loaded", status="completed",
    )
    job = ImportJob(
        source_id=source.id, template_slug="customer_sell_through", file_name="compiled.csv",
        created_at=datetime(2026, 3, 23, tzinfo=UTC), stage="loaded", status="completed",
        staged_metadata={
            "customer_id": cid,
            "cst_file_periods": [{
                "filename": "compiled.csv", "period_start_date": first.isoformat(),
                "flags": ["period_steward_missing"],
            }],
            "customer_sellthrough_flat": {
                "period_start_date": first.isoformat(),
                "warnings": ["compiled.csv: period_steward_missing"],
            },
        },
    )
    session.add_all([older, job])
    session.flush()

    def fact(owner, p, when, site, units, stock=None):
        return FactCustomerSellthrough(
            source_key=customer_sellthrough_source_key(
                customer_id=cid, product_id=p.id, period_start_date=when,
                customer_location_id=None, site_label=site,
            ),
            import_job_id=owner.id, customer_id=cid, product_id=p.id, period_start_date=when,
            period_type="weekly", period_grain="week", units_sold=units, reported_soh=stock,
            site_label=site,
        )

    def line(n, p, when, status="unresolved", units=31):
        return ImportCustomerSellthroughStagingLine(
            import_job_id=job.id, source_row_number=n, raw_row_payload={"SKU": p.sku},
            resolved_customer_id=cid, raw_barcode_token=p.ean, period_start_date=when,
            period_type="weekly", period_grain="week", units_sold=units, site_label="Store One",
            resolution_status=status, resolved_product_id=p.id if status == "resolved" else None,
        )

    current_fact = fact(job, a, latest, "Store One", 11)
    same_key = fact(older, b, first, "Store One", 3, stock=6)
    chain = fact(older, b, first, None, 4)
    held = line(1, b, first)
    blocked = line(2, a, latest)
    ignored = line(3, ignored_product, latest)
    manual_match = line(4, a, first, status="resolved")
    ignore_candidate = ImportEntityMappingCandidate(
        import_job_id=job.id, entity_type="cst_product_token", normalized_key=ignored_product.ean,
        status="ignored", row_count=1,
    )
    session.add_all([current_fact, same_key, chain, held, blocked, ignored, manual_match, ignore_candidate])
    session.flush()
    return job, cfg, held, blocked, ignored, manual_match, same_key, chain


def test_cst_recheck_preview_and_confirm_share_the_same_fact_changes(session: Session) -> None:
    from app.services.imports.cst_residual_recheck import (
        apply_confirmed_cst_residual_preview,
        build_cst_residual_preview,
    )

    job, cfg, held, blocked, ignored, manual_match, same_key, chain = _residual_fixture(session)
    plan = build_cst_residual_preview(session, job)
    assert len(session.dirty) == 0 and held.resolved_product_id is None
    assert cfg.last_report_received == date(2026, 3, 2)
    assert plan.preview["rows_to_load"] == 1
    assert plan.preview["rows_matching_but_blocked"] == 1
    assert plan.preview["rows_with_steward_decisions"] == 1
    assert [(r["action"], r["fact_id"]) for r in plan.preview["fact_changes"]] == [
        ("retire", chain.id), ("update", same_key.id),
    ]
    assert plan.preview["file_period_changes"] == [{
        "filename": "compiled.csv", "before": "2026-03-02", "after": "2026-03-09",
    }]
    summary = apply_confirmed_cst_residual_preview(session, job, plan.preview["token"])
    assert (summary.applied, summary.superseded_rows) == (1, 1)
    session.refresh(same_key)
    assert (same_key.units_sold, same_key.reported_soh) == (31, 6)
    assert held.apply_status == "applied"
    assert all(line.apply_status is None for line in (blocked, ignored, manual_match))
    assert blocked.resolved_product_id is None and ignored.resolved_product_id is None
    assert cfg.last_report_received == date(2026, 3, 9)
    assert job.staged_metadata["cst_file_periods"][0]["period_start_date"] == "2026-03-09"
    session.flush()
    rerun = build_cst_residual_preview(session, job).preview
    assert rerun["rows_to_load"] == 0
    assert rerun["report_weeks_to_mark_received"] == []
    assert rerun["file_period_changes"] == []


def test_stale_cst_recheck_preview_cannot_change_staging_or_facts(session: Session) -> None:
    from app.services.imports.cst_residual_recheck import (
        CstRecheckError,
        apply_confirmed_cst_residual_preview,
        build_cst_residual_preview,
    )

    job, cfg, held, _, _, _, same_key, _ = _residual_fixture(session)
    plan = build_cst_residual_preview(session, job)
    same_key.units_sold = 7
    session.flush()
    with pytest.raises(CstRecheckError, match="Open a fresh preview"):
        apply_confirmed_cst_residual_preview(session, job, plan.preview["token"])
    assert same_key.units_sold == 7
    assert held.resolved_product_id is None
    assert cfg.last_report_received == date(2026, 3, 2)


def test_cst_recheck_preview_uses_a_scoped_read_only_snapshot(session: Session, monkeypatch) -> None:
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.v1.endpoints import imports
    from app.core.product_line_scope import (
        request_editable_product_lines,
        request_product_lines,
        request_role,
    )
    from app.services.imports import cst_residual_recheck

    async def signed_in_steward() -> dict:
        request_product_lines.set(frozenset({"FIXTURE"}))
        request_editable_product_lines.set(frozenset())
        request_role.set("steward")
        return {"tenant_id": "default", "role": "steward"}

    def check_snapshot(db: Session, job: ImportJob) -> SimpleNamespace:
        statement = text(
            "SELECT current_database(), current_setting('transaction_isolation'), "
            "current_setting('transaction_read_only'), current_setting('cip.product_lines'), "
            "current_setting('cip.request_role')"
        )
        state = db.execute(statement).one()
        assert tuple(state) == ("cip_test", "repeatable read", "on", "FIXTURE", "steward")
        return SimpleNamespace(preview={"job_id": job.id, "rows_to_load": 0})

    job = ImportJob(id=1, tenant_id="default", status="completed")
    monkeypatch.setattr(imports, "_get_cst_job_sync", lambda db, job_id: job)
    monkeypatch.setattr(cst_residual_recheck, "build_cst_residual_preview", check_snapshot)
    app = FastAPI()
    app.include_router(imports.router)
    app.dependency_overrides[imports.get_current_user] = signed_in_steward
    with TestClient(app) as client:
        response = client.get("/jobs/1/cst-recheck-preview")
    assert response.status_code == 200
    assert response.json() == {"job_id": 1, "rows_to_load": 0}


def test_confirm_dispatches_only_the_preview_and_duplicate_delivery_keeps_the_result(
    session: Session, monkeypatch
) -> None:
    from app.api.v1.endpoints import imports
    from app.services.imports.cst_apply_sync import run_cst_apply_sync
    from app.services.imports.cst_residual_recheck import build_cst_residual_preview

    job, _, held, _, _, manual_match, _, _ = _residual_fixture(session)
    token = build_cst_residual_preview(session, job).preview["token"]
    queued = {}

    @contextmanager
    def isolated_session():
        yield session

    def enqueue(jid, **options):
        queued.update(options)
        assert jid == job.id
        return True, options["task_id"]

    monkeypatch.setattr(imports, "SessionLocal", isolated_session)
    monkeypatch.setattr(imports, "enqueue_import_worker_task", enqueue)
    monkeypatch.setattr(imports, "record_steward_audit_sync", lambda *args, **kwargs: None)
    result = imports.cst_load_matched_rows(
        job.id, imports.CstLoadBody(preview_token=token), {"tenant_id": "default"}
    )
    task_id = result["task_id"]
    assert queued["task_name"] == "imports.cst_apply"
    assert queued["task_args"] == (token, task_id)
    assert result["status"] == "running" and held.resolved_product_id is None

    # This fixture already owns its outer transaction. The production worker sets its isolation
    # before the first statement on its own connection.
    bound = session.connection()
    monkeypatch.setattr(session, "connection", lambda **kwargs: bound)
    done = run_cst_apply_sync(session, job.id, preview_token=token, preview_task_id=task_id)
    assert done["outcome"] == "loaded"
    assert held.apply_status == "applied" and manual_match.apply_status is None
    assert job.status == "completed"
    assert "celery_task_id" not in job.staged_metadata
    again = run_cst_apply_sync(session, job.id, preview_token=token, preview_task_id=task_id)
    assert again["outcome"] == "already_finished"
    assert job.status == "completed"


def test_totals_only_pricing_derives_the_unit_figures_and_marks_them(session: Session) -> None:
    a, b = _two_products(session)
    cid = _customer(session, "N0111M-TOTALS")
    header = ["PN", "Stuks", "Voorraad", "Verkoopdatum", "Omset", "Koste"]
    mapping = {
        "PN": "raw_part_number_token",
        "Stuks": "units_sold",
        "Voorraad": "reported_soh",
        "Verkoopdatum": "raw_period_ref",
        # Warren 2026-12-04: money targets carry their VAT basis.
        "Omset": "total_sell_amount_ex_vat",
        "Koste": "total_cost_amount_ex_vat",
    }
    data = _csv(header, [[a.part_number, 4, 10, DAY, 400, 300], [b.part_number, 0, 10, DAY, 50, 30]])
    out = _upload(session, cid, data, mapping)
    la, lb = _lines(session, out["import_job_id"])
    assert (float(la.unit_sell_price), float(la.unit_cost)) == (100.0, 75.0)
    derived = la.raw_row_payload["_cst_derived"]
    assert derived["unit_sell_price_from_total"] and derived["unit_cost_from_total"]
    # Totals stay as the file gave them.
    assert derived["total_sell_amount"] == 400.0 and derived["total_cost_amount"] == 300.0
    assert la.raw_row_payload["Omset"] == "400" and la.raw_row_payload["Koste"] == "300"
    # Zero units: nothing is derived.
    assert lb.unit_sell_price is None and lb.unit_cost is None
    fact_a = session.scalar(
        select(FactCustomerSellthrough).where(FactCustomerSellthrough.customer_id == cid, FactCustomerSellthrough.product_id == a.id)
    )
    assert (float(fact_a.unit_sell_price), float(fact_a.unit_cost)) == (100.0, 75.0)
    assert fact_a.raw_source_row["_cst_derived"]["unit_sell_price_from_total"] is True
    # Revenue / units is also the realised price; with no regular price the data cannot call promo.
    assert float(fact_a.realised_unit_price) == 100.0 and fact_a.on_promo is None
    assert fact_a.vat_basis == "ex_vat"


def test_a_file_read_through_an_older_layout_loads_exactly_as_before(session: Session) -> None:
    a, b = _two_products(session)
    cid = _customer(session, "N0111M-OLD")
    header = ["Artikel Nr", "Stuks", "Voorraad", "Verkoopdatum", "Sales Model Name"]
    old_mapping = {
        "Artikel Nr": "raw_product_token",
        "Stuks": "units_sold",
        "Voorraad": "reported_soh",
        "Verkoopdatum": "raw_period_ref",
    }
    data = _csv(
        header,
        [
            [a.ean, 3, 20, DAY, None],  # barcode in the old single column
            [b.sku, 5, 30, DAY, None],  # item code in the old single column
            ["N0111M-NOPE", 1, 9, DAY, a.sales_model_name],  # found through an unmapped payload column, as before
            ["N0111M-NOPE-2", 1, 9, DAY, None],  # nothing matches
        ],
    )
    out = _upload(session, cid, data, old_mapping)
    lines = _lines(session, out["import_job_id"])
    idx = _load_product_resolution_index(session)
    # The same answer the former resolver gives, row by row.
    expected = [
        resolve_product_id_for_sellthrough(
            idx,
            ln.raw_product_token,
            session=session,
            customer_id=cid,
            article_token=ln.raw_article_token,
            raw_row_payload=ln.raw_row_payload,
            as_of=ln.period_start_date,
        )
        for ln in lines
    ]
    assert expected == [a.id, b.id, a.id, None]
    assert [ln.resolved_product_id for ln in lines] == expected
    assert [ln.product_match_tier for ln in lines] == ["any_identifier", "any_identifier", "any_identifier", None]
    # The new slots stay empty; every row now keeps its per-identifier evidence (D-068 step 8).
    for ln in lines:
        assert ln.raw_part_number_token is None and ln.raw_barcode_token is None and ln.raw_sales_model_token is None
    assert [ln.product_identifier_check["result"] for ln in lines] == ["resolved", "resolved", "resolved", "unmatched"]
    assert lines[0].product_identifier_check["tier"] == "ean"
    assert _fact_products(session, cid) == sorted([a.id, b.id])  # rows 1 and 3 are one product and week
    layout = find_matching_layout(session, cid, header)
    assert layout.field_mapping == old_mapping  # not rewritten


def test_an_older_layout_is_offered_a_re_map_and_keeps_loading_until_it_is_re_mapped(session: Session) -> None:
    a, b = _two_products(session)
    cid = _customer(session, "N0111M-REMAP")
    header = ["Artikel Nr", "Stuks", "Voorraad", "Verkoopdatum"]
    old_mapping = {"Artikel Nr": "raw_product_token", "Stuks": "units_sold", "Voorraad": "reported_soh", "Verkoopdatum": "raw_period_ref"}
    first = _csv(header, [[a.ean, 3, 20, DAY]])
    _upload(session, cid, first, old_mapping, name="Weekly")
    layout = find_matching_layout(session, cid, header)

    info = inspect_files_for_customer(session, cid, [("next.csv", _csv(header, [[b.ean, 1, 5, "2026-03-09"]]))])[0]
    assert info["layout"]["id"] == layout.id and info["layout"]["legacy_product_slot"] is True
    assert info["layout"]["mapping"] == old_mapping

    # Uploading again without a re-map still works through the older column.
    nxt = _csv(header, [[b.ean, 1, 5, "2026-03-09"]])
    out = create_customer_upload_jobs(session, customer_id=cid, filenames_and_bytes=[("next.csv", nxt)], import_mode="apply")
    assert [o["outcome"] for o in out] == ["created"]
    assert [ln.product_match_tier for ln in _lines(session, out[0]["import_job_id"])] == ["any_identifier"]

    # Re-map the old column to the barcode slot: the layout is updated in place, not duplicated.
    new_mapping = {**old_mapping, "Artikel Nr": "raw_barcode_token"}
    out = create_customer_upload_jobs(
        session,
        customer_id=cid,
        filenames_and_bytes=[("again.csv", _csv(header, [[b.ean, 2, 5, "2026-03-16"]]))],
        new_layouts=[{"signature": info["layout_signature"], "layout_id": layout.id, "name": "Weekly", "field_mapping": new_mapping}],
        import_mode="apply",
    )
    assert [o["outcome"] for o in out] == ["created"]
    session.refresh(layout)
    assert layout.field_mapping == new_mapping
    assert session.scalar(select(func.count(CustomerSellthroughLayout.id)).where(customer_feed_layouts(cid))) == 1
    (line,) = _lines(session, out[0]["import_job_id"])
    assert (line.resolved_product_id, line.product_match_tier, line.raw_barcode_token) == (b.id, "ean", b.ean)
    info2 = inspect_files_for_customer(session, cid, [("x.csv", first)])[0]
    assert info2["layout"]["legacy_product_slot"] is False


def test_a_re_map_without_an_identifier_is_refused_and_leaves_the_layout_alone(session: Session) -> None:
    a, _b = _two_products(session)
    cid = _customer(session, "N0111M-REMAP-BAD")
    header = ["Artikel Nr", "Stuks", "Voorraad", "Verkoopdatum"]
    old_mapping = {"Artikel Nr": "raw_product_token", "Stuks": "units_sold", "Voorraad": "reported_soh", "Verkoopdatum": "raw_period_ref"}
    data = _csv(header, [[a.ean, 3, 20, DAY]])
    _upload(session, cid, data, old_mapping)
    layout = find_matching_layout(session, cid, header)
    sig = inspect_files_for_customer(session, cid, [("a.csv", data)])[0]["layout_signature"]
    out = create_customer_upload_jobs(
        session,
        customer_id=cid,
        filenames_and_bytes=[("a.csv", data)],
        new_layouts=[{"signature": sig, "layout_id": layout.id, "name": "x", "field_mapping": {"Stuks": "units_sold"}}],
        import_mode="apply",
    )
    assert out[0]["outcome"] == "error" and "product identifier" in out[0]["error"]
    session.refresh(layout)
    assert layout.field_mapping == old_mapping


def test_a_job_row_that_is_unresolved_is_counted_in_the_candidate_with_all_its_identifiers(session: Session) -> None:
    """No match anywhere: the candidate is keyed by the first identifier in the platform order and lists the rest."""
    _two_products(session)
    cid = _customer(session, "N0111M-NOMATCH")
    data = _csv(HEADER, [["N0111M-X1", "5550001110001", "N0111M-MODEL-X", 3, 20, DAY], ["N0111M-X1", "5550001110001", None, 2, 5, "2026-03-09"]])
    out = _upload(session, cid, data, SLOTS)
    cand = session.scalar(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.import_job_id == out["import_job_id"],
            ImportEntityMappingCandidate.entity_type == "cst_product_token",
        )
    )
    assert cand.normalized_key == "n0111m-x1" and cand.row_count == 2
    assert cand.context["identifier_rows"][0]["identifiers"] == {
        "part_number": "N0111M-X1",
        "barcode": "5550001110001",
        "sales_model": "N0111M-MODEL-X",
    }
    assert "identifier_conflict_rows" not in cand.context
    job = session.get(ImportJob, out["import_job_id"])
    assert job.staged_metadata["customer_sellthrough_flat"]["unresolved"] == 2


def _apply_step(db: Session, job_id: int):
    """What the wizard's Apply step (POST /jobs/{id}/cst-load) runs."""
    from app.services.imports.cst_mapping_candidates import mark_steward_mapped_cst_lines_resolved
    from app.services.imports.customer_sell_through_apply import apply_customer_sellthrough_staging

    mark_steward_mapped_cst_lines_resolved(db, job_id)
    return apply_customer_sellthrough_staging(db, job_id)


def test_a_token_mapped_in_the_steward_loads_its_rows_on_apply(session: Session) -> None:
    """N-0111: mapping a token marks its rows resolved, so Apply loads them without a re-process.
    Before, the rows kept their unresolved status and the load step never took them."""
    from app.services.imports.cst_mapping_candidates import mark_steward_mapped_cst_lines_resolved

    a, _b = _two_products(session)
    cid = _customer(session, "N0111M-STEWARD-LOAD")
    data = _csv(HEADER, [["N0111M-Y1", "5550001110002", None, 3, 20, DAY], ["N0111M-Y1", "5550001110002", None, 2, 5, "2026-03-09"]])
    out = _upload(session, cid, data, SLOTS)
    jid = out["import_job_id"]
    assert _fact_products(session, cid) == []
    cand = session.scalar(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.import_job_id == jid,
            ImportEntityMappingCandidate.entity_type == "cst_product_token",
        )
    )

    resolve_cst_candidate_sync(session, jid, int(cand.id), int(a.id))
    assert {(ln.resolved_product_id, ln.resolution_status) for ln in _lines(session, jid)} == {(a.id, "resolved")}
    assert _apply_step(session, jid).applied >= 1
    assert set(_fact_products(session, cid)) == {a.id}
    # Nothing left to repair or load a second time.
    assert mark_steward_mapped_cst_lines_resolved(session, jid) == 0
    assert _apply_step(session, jid).applied == 0


def test_rows_mapped_before_the_fix_are_repaired_and_loaded_on_apply(session: Session) -> None:
    a, _b = _two_products(session)
    cid = _customer(session, "N0111M-STEWARD-OLD")
    out = _upload(session, cid, _csv(HEADER, [["N0111M-Z1", None, None, 4, 20, DAY]]), SLOTS)
    jid = out["import_job_id"]
    for ln in _lines(session, jid):  # what an earlier steward mapping left behind
        ln.resolved_product_id = int(a.id)
        ln.resolution_status = "unresolved"
    session.flush()
    assert _apply_step(session, jid).applied == 1
    assert _fact_products(session, cid) == [a.id]


def test_an_upload_in_validate_mode_loads_nothing_until_apply(session: Session) -> None:
    """N-0111: the sell-through upload used to ignore the wizard's import mode (always validate) and
    the wizard had no Apply step. Apply loads the matched rows once."""
    a, _b = _two_products(session)
    cid = _customer(session, "N0111M-VALIDATE-LOAD")
    data = _csv(HEADER, [[a.part_number, None, None, 3, 20, DAY]])
    info = inspect_files_for_customer(session, cid, [("file.csv", data)])[0]
    out = create_customer_upload_jobs(
        session,
        customer_id=cid,
        filenames_and_bytes=[("file.csv", data)],
        new_layouts=[{"signature": info["layout_signature"], "name": "L", "field_mapping": SLOTS}],
        import_mode="validate",
    )
    jid = out[0]["import_job_id"]
    assert _fact_products(session, cid) == []
    assert _apply_step(session, jid).applied == 1
    assert _fact_products(session, cid) == [a.id]
    assert _apply_step(session, jid).applied == 0  # never twice


def test_the_apply_worker_loads_matched_rows_and_marks_the_job_loaded(session: Session) -> None:
    """N-0111 Apply step (imports.cst_apply → run_cst_apply_sync), as shipment apply: facts written,
    job loaded, and a second run writes nothing."""
    from app.services.imports.cst_apply_sync import run_cst_apply_sync

    a, _b = _two_products(session)
    cid = _customer(session, "N0111M-APPLY-WORKER")
    data = _csv(HEADER, [[a.part_number, None, None, 3, 20, DAY], ["N0111M-NOPE", None, None, 1, 1, DAY]])
    info = inspect_files_for_customer(session, cid, [("file.csv", data)])[0]
    out = create_customer_upload_jobs(
        session,
        customer_id=cid,
        filenames_and_bytes=[("file.csv", data)],
        new_layouts=[{"signature": info["layout_signature"], "name": "L", "field_mapping": SLOTS}],
        import_mode="validate",
    )
    jid = out[0]["import_job_id"]
    seen: list[str] = []
    res = run_cst_apply_sync(session, jid, on_progress=lambda phase, *_: seen.append(phase))
    assert res["outcome"] == "loaded" and res["applied"] == 1 and res["skipped_unresolved"] == 1
    job = session.get(ImportJob, jid)
    assert (job.stage, job.status, job.import_mode) == ("loaded", "completed", "apply")
    assert _fact_products(session, cid) == [a.id]
    assert "writing_facts" in seen
    assert run_cst_apply_sync(session, jid)["applied"] == 0
