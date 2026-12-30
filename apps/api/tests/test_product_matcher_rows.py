"""What each importer hands to the one product matcher (D-068): every code of the row, from its own
column, the row's own date, and what the row's distributor received. Pure: no database.
"""

from __future__ import annotations

import asyncio
import io
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest

from app.services.imports.dsi_distributor_receipt_disambiguation import (
    DistributorReceiptProductIndex,
    ReceiptLineEvidence,
)
from app.services.imports.dsi_temporal_supersession import ProductShipmentWindowIndex, ShipmentWindow
from app.services.imports.received_products import ReceivedProducts
from tests.test_product_resolution_d068 import _index, _row

CATALOGUE = [
    _row(1, part_number="PN-0001-AA", sales_model_name="ALPHA-1000", ean="4711000000019"),
    _row(2, part_number="PN-0002-BB", sales_model_name="BRAVO-2000", ean="4711000000026"),
    _row(11, part_number="PN-0011-OLD", sales_model_name="TWIN-7000", retired=date(2024, 6, 30)),
    _row(12, part_number="PN-0012-NEW", sales_model_name="TWIN-7000", launch=date(2024, 7, 1)),
]
IDX = _index(CATALOGUE)
SEPTEMBER = date(2024, 9, 1)
MINE, OTHER = 5, 6  # distributors: MINE received only version 11


def _received() -> ReceivedProducts:
    receipts = DistributorReceiptProductIndex()
    receipts._dist[("mine", "twin-7000")][11].append(
        ReceiptLineEvidence(product_id=11, ship_date=date(2024, 5, 2), pod_date=date(2024, 6, 1), quantity=20.0)
    )
    windows = ProductShipmentWindowIndex.from_windows(
        distributor_windows={("mine", 11): ShipmentWindow(11, date(2024, 5, 2), date(2024, 5, 2))}
    )
    out = ReceivedProducts()
    out._loaded = (receipts, windows, {MINE: "mine", OTHER: "other"})
    return out


class _Distributor:
    def __init__(self, id: int) -> None:
        self.id = id


# ------------------------------------------------------------------ received comes before the dates


@pytest.mark.parametrize(("distributor", "product"), [("Mine", 11), ("Other", 12), ("", 12)])
def test_a_line_up_row_takes_what_its_distributor_received_before_the_dates(distributor: str, product: int) -> None:
    from app.services.commercial_planner.lineup_case_parser import _parse_file_to_row_dicts

    rows, *_ = _parse_file_to_row_dicts(
        "lineup.csv",
        f"Model,Distributor,Qty\nTWIN-7000,{distributor},5\n".encode(),
        product_index=IDX,
        customer_map={},
        distributor_map={"mine": _Distributor(MINE), "other": _Distributor(OTHER)},
        period_start=SEPTEMBER,
        received=_received(),
    )
    assert rows[0]["product_id"] == product
    note = rows[0]["raw_row_payload"]["product_match"]["note"]
    if product == 11:
        assert "the one the distributor received" in note
    else:
        assert "valid on the date" in note


@pytest.mark.parametrize(("code", "product"), [("MINE", 11), ("OTHER", 12), (None, 12)])
def test_a_forecast_takes_what_its_distributor_received_before_the_dates(monkeypatch, code, product) -> None:
    from app.api.v1.endpoints import forecasts

    monkeypatch.setattr(forecasts, "_resolve_customer_id", AsyncMock(return_value=1))
    monkeypatch.setattr(forecasts, "_resolve_distributor_id", AsyncMock(return_value=MINE if code != "OTHER" else OTHER))
    db = MagicMock()
    found = MagicMock()
    found.scalar_one_or_none.return_value = None
    db.execute = AsyncMock(return_value=found)
    row = forecasts.ForecastRowIn(sku="TWIN-7000", period_start="2024-09-01", forecast_units=3, distributor_code=code)
    made, _note = asyncio.run(forecasts._upsert_manual_row(db, row, catalogue=IDX, received=_received()))
    assert made.product_id == product


def test_receipts_are_read_once_per_file_and_only_when_a_row_needs_them(monkeypatch) -> None:
    from app.services.imports import received_products
    from app.services.imports.product_resolution_standard import SLOT_ANY, resolve_product_by_identifiers

    ready, reads = _received()._loaded, []
    monkeypatch.setattr(received_products, "_read", lambda session, lines=None: reads.append(session) or ready)
    received = ReceivedProducts(MagicMock())

    def product(code: str) -> int | None:
        tie_break = received.tie_break(MINE, SEPTEMBER)
        return resolve_product_by_identifiers(IDX, [(SLOT_ANY, code)], as_of=SEPTEMBER, tie_break=tie_break).product_id

    assert product("ALPHA-1000") == 1 and reads == []
    assert [product("TWIN-7000"), product("TWIN-7000")] == [11, 11]
    assert len(reads) == 1


# ------------------------------------------------------------------ each case with its own period


def _workbook(rows: list[list[str]]) -> bytes:
    out = io.BytesIO()
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        pd.DataFrame(rows).to_excel(writer, sheet_name="NB", index=False, header=False)
    return out.getvalue()


def _half_year_proposals(overrides: dict | None = None):
    from app.services.commercial_planner.lineup_bulk_backfill_preview import (
        BulkFileInput,
        build_case_proposals_for_file,
    )

    catalogue = _index([
        _row(21, part_number="PN-21", sales_model_name="SPLIT-1", retired=date(2026, 3, 31)),
        _row(22, part_number="PN-22", sales_model_name="SPLIT-1", launch=date(2026, 4, 1)),
    ])
    content = _workbook([["2026 1H NEW PLAN", "", ""], ["Model", "Qty", "Customer"], ["SPLIT-1", "11", "Shop"]])
    proposals, _misses, _report = build_case_proposals_for_file(
        "f0",
        BulkFileInput(filename="lineup.xlsx", file_bytes=content, folder_path=r"NB\2026\26Q1"),
        product_index=catalogue,
        business_unit_by_product_id={21: "NB", 22: "NR"},
        customer_map={},
        manual_overrides=overrides,
    )
    return proposals


def test_the_bulk_preview_matches_each_case_with_its_own_period() -> None:
    by_period = {p.period_label: p for p in _half_year_proposals()}
    assert by_period["2026 Q1"].business_unit == "NB"
    assert by_period["2026 Q2"].business_unit == "NR"
    assert all(p.resolved_product_count == 1 for p in by_period.values())


def test_the_bulk_preview_uses_the_period_a_person_chose() -> None:
    q1 = next(p for p in _half_year_proposals() if p.period_label == "2026 Q1")
    changed = {q1.proposal_key: {"period_label": "2025 Q4"}}
    again = next(p for p in _half_year_proposals(changed) if p.proposal_key == q1.proposal_key)
    assert (again.period_label, again.resolved_product_count, again.business_unit) == ("2025 Q4", 1, "NB")


def _one_quarter(rows: list[list[str]], overrides: dict | None = None, sheet: str = "Plan"):
    """A sheet for 2026 Q1 whose name says nothing about the business unit."""
    from app.services.commercial_planner.lineup_bulk_backfill_preview import (
        BulkFileInput,
        build_case_proposals_for_file,
    )

    march, april = date(2026, 3, 31), date(2026, 4, 1)
    catalogue = _index([
        _row(21, part_number="PN-21", sales_model_name="SPLIT-1", retired=march),
        _row(22, part_number="PN-22", sales_model_name="SPLIT-1", launch=april),
        _row(23, part_number="PN-23", sales_model_name="STAYS-1"),
        _row(24, part_number="PN-24", sales_model_name="ALWAYS-NR"),
    ])
    out = io.BytesIO()
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        pd.DataFrame([["Model", "Qty", "Customer"], *rows]).to_excel(writer, sheet_name=sheet, index=False, header=False)
    proposals, _misses, _report = build_case_proposals_for_file(
        "f0",
        BulkFileInput(filename="lineup.xlsx", file_bytes=out.getvalue(), folder_path=r"Plans\2026\26Q1"),
        product_index=catalogue,
        business_unit_by_product_id={21: "NB", 22: "NR", 23: "NB", 24: "NR"},
        customer_map={},
        manual_overrides=overrides,
    )
    return proposals


def _after_changing_the_period(rows: list[list[str]], **also):
    [first] = _one_quarter(rows)
    assert (first.period_label, first.business_unit) == ("2026 Q1", "NB")
    [again] = _one_quarter(rows, {first.proposal_key: {"period_label": "2026 Q2", **also}})
    assert (again.proposal_key, again.period_label) == (first.proposal_key, "2026 Q2")
    return again


def test_a_changed_period_gets_the_business_unit_of_that_period() -> None:
    again = _after_changing_the_period([["SPLIT-1", "11", "Shop"]])
    assert (again.business_unit, again.status) == ("NR", "ready")
    assert "NR" in str(again.supersession_group_key)


def test_a_changed_period_keeps_the_business_unit_a_person_chose() -> None:
    assert _after_changing_the_period([["SPLIT-1", "11", "Shop"]], business_unit="PF").business_unit == "PF"


def test_a_changed_period_with_rows_of_several_units_waits_for_a_person() -> None:
    again = _after_changing_the_period([["SPLIT-1", "11", "Shop"], ["STAYS-1", "4", "Shop"]])
    assert (again.business_unit, again.status) == (None, "needs_attention")
    assert "several_units_in_changed_period" in again.attention_reasons


def test_rows_of_one_sheet_that_become_one_case_do_not_replace_each_other() -> None:
    from app.services.commercial_planner.lineup_bulk_backfill_preview import detect_supersession_collisions

    rows = [["SPLIT-1", "11", "Shop"], ["ALWAYS-NR", "4", "Shop"]]
    parts = _one_quarter(rows)
    assert {p.business_unit for p in parts} == {"NB", "NR"} and len(parts) == 2
    moved = _one_quarter(rows, {p.proposal_key: {"period_label": "2026 Q2"} for p in parts})
    assert [(p.business_unit, p.status) for p in moved] == [("NR", "needs_attention")] * 2
    assert all("same_case_as_other_rows_of_sheet" in p.attention_reasons for p in moved)
    assert detect_supersession_collisions(moved) == []


# ------------------------------------------------------------------ claim files: every column counts


def _claim_products(content: str) -> list[tuple[str, int | None]]:
    from app.services.cpor.claim_evidence import resolve_claim_product_id
    from app.services.cpor.claim_evidence_apply import load_claim_evidence_frames, parse_claim_evidence_dataframe

    rows, errors = parse_claim_evidence_dataframe(load_claim_evidence_frames("claim.csv", content.encode()))
    assert errors == []
    return [
        (r["source_model_token"], resolve_claim_product_id(IDX, **r["identifiers"], as_of=r["sale_date"])[0])
        for r in rows
    ]


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("Part Number,Model,Date,Qty\nPN-0001-AA,BRAVO-2000,2024-09-01,1\n", [("BRAVO-2000", 1)]),
        ("SKU,EAN,Date,Qty\n,4711000000019,2024-09-01,1\n", [("4711000000019", 1)]),
        ("EAN,Date,Qty\n4711000000026,2024-09-01,1\n", [("4711000000026", 2)]),
        ("Part Number,Date,Qty\nPN-0001-AA,2024-09-01,1\n", [("PN-0001-AA", 1)]),
        # The file's one product column may hold any code, whatever its header says.
        ("Model,Date,Qty\nPN-0001-AA,2024-09-01,1\nALPHA-1000,2024-09-01,1\n", [("PN-0001-AA", 1), ("ALPHA-1000", 1)]),
        ("SKU,EAN,Model,Date,Qty\nPN-0001-AA,4711000000026,ALPHA-1000,2024-09-01,1\n", [("PN-0001-AA", 2)]),
        ("SKU,Date,Qty\n,2024-09-01,1\n", []),  # nothing says which product
    ],
)
def test_a_claim_file_uses_every_product_column(content: str, expected: list) -> None:
    assert _claim_products(content) == expected


def test_a_claim_file_without_any_product_column_is_refused() -> None:
    from app.services.cpor.claim_evidence_apply import parse_claim_evidence_dataframe

    rows, errors = parse_claim_evidence_dataframe(pd.DataFrame({"Date": ["2024-09-01"], "Qty": [1]}))
    assert rows == [] and [e["code"] for e in errors] == ["missing_product"]


# ------------------------------------------------------------------ the customer's own article link


def _older_row(article: str | None, links: dict[str, int], **payload: str):
    from app.services.imports.customer_sell_through import older_column_match

    return older_column_match(
        IDX,
        "PN-0001-AA",
        article_token=article,
        raw_row_payload=payload or None,
        customer_alias=lambda token: links.get(token),
        as_of=SEPTEMBER,
    )


def test_a_confirmed_article_link_against_the_part_number_stays_with_a_person() -> None:
    """Also when the customer's article number is the model name of the product it is linked to."""
    product, check = _older_row("BRAVO-2000", {"BRAVO-2000": 2})
    assert product is None and check["result"] == "conflict"
    assert check["customer_alias_disagrees_with_part_number"] == [{"token": "BRAVO-2000", "product_id": 2}]


def test_a_link_saved_on_the_model_name_does_not_override_the_part_number() -> None:
    assert _older_row(None, {"BRAVO-2000": 2}, sales_model="BRAVO-2000")[0] == 1
    # An article number that nobody linked is only another code of the row.
    assert _older_row("BRAVO-2000", {})[0] == 1


def test_an_article_only_in_the_uploaded_row_is_still_the_customers_article() -> None:
    assert _older_row(None, {"BRAVO-2000": 2}, Article="BRAVO-2000", sales_model="BRAVO-2000")[0] is None


# ------------------------------------------------------------------ what a person should know


NOTE = "Matched on the part number. The model name points to another product."


def test_the_note_of_a_part_number_over_a_model_reaches_the_cost_preview(monkeypatch) -> None:
    from app.services.commercial_planner import sku_economics_import as costs

    product, why, note = costs.resolve_product_id({"part_number": "PN-0001-AA", "sales_model": "BRAVO-2000"}, IDX)
    assert (product, why) == (1, None) and note.startswith(NOTE)

    row = {"part_number": "PN-0001-AA", "sales_model": "BRAVO-2000", "quarter": "2024 Q3", "customer": "All customers"}
    monkeypatch.setattr(costs, "read_file", lambda _content: ([(2, row)], None))
    monkeypatch.setattr(costs, "_wrong_file", lambda *_a: None)
    monkeypatch.setattr(costs, "load_catalogue", lambda _s: IDX)
    monkeypatch.setattr(costs, "load_values", lambda *_a, **_k: None)
    session = MagicMock()
    session.scalars.return_value.all.return_value = [MagicMock(id=1, sku="A", product_line="NB")]
    shown, to_save = costs.preview_upload(session, b"", quarter="2024 Q3")
    assert to_save == [] and shown["rows"][0]["status"] == "empty"  # the note is no reason to refuse
    assert shown["rows"][0]["messages"] == [note]


def test_a_sku_only_entry_says_when_the_product_is_outside_its_dates() -> None:
    from app.services.imports.product_code_lookup import product_id_for_code

    assert product_id_for_code(IDX, "PN-0011-OLD", as_of=SEPTEMBER) == (
        11, None, "The product is retired or outside its catalogue dates."
    )
    assert product_id_for_code(IDX, "PN-0001-AA", as_of=SEPTEMBER) == (1, None, None)


def test_sell_through_counts_a_part_number_over_a_model_for_the_worklist() -> None:
    from app.services.imports.customer_sell_through import product_flag_summary, tally_product_flags

    product, check = _older_row(None, {}, sales_model="BRAVO-2000")
    tally: dict = {}
    for _ in range(2):
        tally_product_flags(tally, check, customer_id=7)
    summary = product_flag_summary(tally)
    (entry,) = summary["notes"]
    assert summary["entries"] == []  # information, not a task
    assert product == 1
    assert (entry["code"], entry["part_number"], entry["token"], entry["rows"]) == (
        "part_number_over_model", "PN-0001-AA", "BRAVO-2000", 2
    )


def test_a_cost_file_is_matched_on_the_first_day_of_its_quarter(monkeypatch) -> None:
    from app.services.commercial_planner import sku_economics_import as costs

    row = {"sales_model": "TWIN-7000"}
    monkeypatch.setattr(costs, "read_file", lambda _content: ([(2, row)], None))
    monkeypatch.setattr(costs, "_wrong_file", lambda *_a: None)
    monkeypatch.setattr(costs, "load_catalogue", lambda _s: IDX)
    monkeypatch.setattr(costs, "load_values", lambda *_a, **_k: None)
    session = MagicMock()
    session.scalars.return_value.all.return_value = []
    for quarter, product in (("2024Q2", 11), ("2024Q3", 12), ("2024 Q3", 12)):
        shown, _to_save = costs.preview_upload(session, b"", quarter=quarter)
        assert shown["rows"][0]["product_id"] == product


@pytest.mark.parametrize(
    ("row", "product", "status"),
    [
        ({"EAN": "", "UPC": "4711000000026"}, 2, "resolved"),  # the first barcode column is empty
        ({"EAN": "4711000000019", "UPC": "4711000000026"}, None, "ambiguous"),
        ({"SKU": "PN-0001-AA", "Item": "4711000000026"}, 2, "resolved"),  # a barcode wins, whatever its column
        ({"SKU": "PN-0001-AA", "Item": "PN-0002-BB"}, None, "ambiguous"),
        ({"SKU": "PN-0001-AA", "Item": "PN-0001-AA"}, 1, "resolved"),
    ],
)
def test_a_claim_row_keeps_every_filled_code_column(row: dict, product: int | None, status: str) -> None:
    from types import SimpleNamespace

    from app.services.cpor.claim_evidence import resolve_claim_product_id
    from app.services.cpor.claim_evidence_apply import parse_claim_evidence_dataframe
    from app.services.imports import product_master_gap_resolve as gap

    rows, errors = parse_claim_evidence_dataframe(pd.DataFrame([{**row, "Date": "2024-09-01", "Qty": 1}]))
    assert errors == [] and len(rows) == 1
    (parsed,) = rows
    assert parsed["source_model_token"] == next(code for code in row.values() if code)
    assert resolve_claim_product_id(IDX, **parsed["identifiers"], as_of=SEPTEMBER)[::2] == (product, status)
    # A catalogue gap reads the stored row the same way.
    line = SimpleNamespace(raw_source_row=parsed["raw_source_row"], sale_date=SEPTEMBER)
    assert [p for p in (1, 2) if gap._claim_line_names(IDX, line, parsed["source_model_token"], p)] == (
        [product] if product else []
    )


# ------------------------------------------------------------------ what a person chose


@pytest.mark.parametrize("older_layout", [False, True])
def test_two_different_choices_of_a_person_for_one_row_leave_it_open(older_layout: bool) -> None:
    from app.services.imports.customer_sell_through import _steward_resolved_product_id_for_line

    if older_layout:
        line = {"raw_product_token": "OPEN-PART", "raw_article_token": "OPEN-MODEL"}
    else:
        line = {"raw_part_number_token": "OPEN-PART", "raw_sales_model_token": "OPEN-MODEL"}
    assert _steward_resolved_product_id_for_line({"open-part": 1, "open-model": 2}, line) is None
    assert _steward_resolved_product_id_for_line({"open-part": 1, "open-model": 1}, line) == 1
    assert _steward_resolved_product_id_for_line({"open-model": 2}, line) == 2


def test_the_worklist_shows_a_part_number_over_a_model_as_matched() -> None:
    from app.services.imports.customer_sell_through import product_flag_summary
    from app.services.imports.product_master_gap_worklist import _merge_cst_product_flags

    entry = {"token": "BRAVO-2000", "product_id": 1, "rows": 2, "barcode": "4711000000026"}
    summary = product_flag_summary({
        1: {**entry, "code": "part_number_over_model", "part_number": "PN-0001-AA"},
        2: {**entry, "code": "barcode_missing_in_catalogue"},
    })
    found = MagicMock()
    found.all.return_value = [(5, summary, None, None)]
    rows: dict = {}
    asyncio.run(_merge_cst_product_flags(MagicMock(execute=AsyncMock(return_value=found)), rows))
    assert {r["resolution_statuses"][0]: (r["status"], r["actionable"]) for r in rows.values()} == {
        "part_number_over_model": ("matched", False),
        "barcode_missing_in_catalogue": ("unresolved", False),  # someone must complete the catalogue
    }


# ------------------------------------------------------------------ catalogue gaps: the whole row decides


def test_a_gap_resolve_leaves_a_row_whose_barcode_names_another_product() -> None:
    from app.services.imports import product_master_gap_resolve as gap

    class Line:
        has_payload = True
        item_code, ean_code, upc_code, sales_model_name = "PN-0001-AA", "4711000000026", None, None
        pod_date = est_pod_date = promise_date = schedule_ship_date = None
        ship_confirm_date = erd_date = exwork_date = None

    line = Line()
    assert not gap._shipment_line_names(IDX, line, "PN-0001-AA", 1)
    assert gap._shipment_line_names(IDX, line, "4711000000026", 2)
    line.ean_code = None
    assert gap._shipment_line_names(IDX, line, "PN-0001-AA", 1)


def test_a_gap_code_only_finds_the_row_and_is_not_read_as_a_barcode() -> None:
    """The part number of one product is the barcode number of another: the row's own columns decide."""
    from types import SimpleNamespace

    from app.services.imports import product_master_gap_resolve as gap

    idx = _index([
        _row(1, part_number="12345678", sales_model_name="ALPHA-1000"),
        _row(2, part_number="PN-0002-BB", sales_model_name="BRAVO-2000", ean="12345678"),
    ])
    line = SimpleNamespace(
        has_payload=True, item_code="12345678", ean_code=None, upc_code=None, sales_model_name="ALPHA-1000",
        **dict.fromkeys(gap._SHIPMENT_DATES),
    )
    for code in ("12345678", "ALPHA-1000"):
        assert [gap._shipment_line_names(idx, line, code, product) for product in (1, 2)] == [True, False]
    # A code outside the row's own columns is read only when those name no product.
    assert not gap._shipment_line_names(idx, line, "PN-0002-BB", 2)
    line.item_code, line.sales_model_name = "NOT-IN-CATALOGUE", None
    assert gap._shipment_line_names(idx, line, "PN-0002-BB", 2)


# ------------------------------------------------------------------ the tenant of the job


class _Stop(Exception):
    pass


def _asked_tenant(monkeypatch, module) -> list:
    asked: list = []

    def load(_db, *, tenant_id=None):
        asked.append(tenant_id)
        raise _Stop

    monkeypatch.setattr(module, "_load_product_resolution_index", load)
    return asked


def test_a_shipment_job_reads_the_catalogue_of_its_own_tenant(monkeypatch) -> None:
    from app.services.imports import shipment_evidence_import as shipments

    asked = _asked_tenant(monkeypatch, shipments)
    monkeypatch.setattr(shipments, "get_storage_backend", MagicMock())
    monkeypatch.setattr(shipments, "_load_frames_for_job", lambda *_a: [])
    for tenant in ("t-one", "t-two"):
        with pytest.raises(_Stop):
            shipments.process_shipment_evidence_import(
                MagicMock(), MagicMock(id=1, tenant_id=tenant, field_mapping={}), pd.DataFrame(), {}
            )
    assert asked == ["t-one", "t-two"]


def test_rechecking_a_sell_through_job_reads_the_catalogue_of_its_own_tenant(monkeypatch) -> None:
    from app.api.v1.endpoints import cst_steward
    from app.services.imports import distributor_sales_inventory

    asked = _asked_tenant(monkeypatch, distributor_sales_inventory)
    session = MagicMock()
    monkeypatch.setattr(cst_steward, "SessionLocal", MagicMock(return_value=MagicMock(__enter__=lambda _s: session)))
    for tenant in ("t-one", "t-two"):
        session.get.return_value = MagicMock(tenant_id=tenant, staged_metadata={"customer_id": 1})
        with pytest.raises(_Stop):
            cst_steward.reresolve_job_residuals(job_id=1, apply=False, x_user_id=None)
    assert asked == ["t-one", "t-two"]
