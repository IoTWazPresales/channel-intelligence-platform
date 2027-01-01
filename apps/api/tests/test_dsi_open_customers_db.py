"""An unknown customer does not hold up a distributor file (Warren, 31 Dec 2026).

The matched rows load, the others stay open, and a later match adds them. A customer that is only
guessed looks the same at validation and at load: open. cip_test only, one rolled-back transaction per test.
"""

from __future__ import annotations

import io
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import func, select, text

from app.models.import_distributor_si import CustomerSourceTokenAlias, ImportEntityMappingCandidate
from app.models.import_distributor_si import ImportDistributorSiStagingLine as Line
from app.models.dimensions import DimCustomer
from app.models.ingestion import ImportJob, ImportRowResult
from app.services.imports import dsi_apply_completion, dsi_follow_up
from app.services.imports.distributor_sales_inventory import customer_source_token_alias_key
from app.services.imports.dsi_apply_completion import DsiApplyCompletionError, complete_dsi_import_job_to_loaded
from app.services.imports.dsi_file_distributor import sniff_banner_company_token
from app.services.imports.dsi_file_snapshot import sniff_banner_application_date_token
from tests.test_dsi_own_file_rule_db import D0, World, w  # noqa: F401 - the fixture


@pytest.fixture(autouse=True)
def _nothing_in_the_background(monkeypatch):
    started = []
    for name in ("_dispatch_derived",):
        monkeypatch.setattr(dsi_apply_completion, name, lambda *a, **k: started.append("derived"), raising=False)
    monkeypatch.setattr(dsi_follow_up, "_enqueue", lambda task, job_id, payload, run: started.append(task) or "t", raising=False)
    monkeypatch.setattr("app.services.imports.merged_id_leftover_check.run_import_complete_rail", lambda db, job: None)
    return started


def _staged(w: World, rows: int = 3000, unknown: int = 40) -> ImportJob:
    """A weekly file as validation leaves it, with raw names and codes; ``unknown`` rows have a name nobody knows."""
    w.db.execute(text("UPDATE dim_product SET part_number = sku, sales_model_name = name WHERE id = ANY(:p)"), {"p": w.products})
    lines = []
    for i in range(rows):
        open_row = i < unknown
        name = "Nobody Knows Ltd" if open_row else f"OFR C{i % 40}"
        line = w.sale(i % 60, i % 7, 1 + i % 3, f"INV{i}", customer=i % 40)
        line.update(
            raw_distributor_token="Own File Dist 0", raw_product_token=f"OFR-P{i % 60}", raw_customer_dealer_token=name,
            mapped_canonical={"product_identifier": f"OFR-P{i % 60}", "invoice_no": f"INV{i}"},
        )
        if open_row:
            line.update(resolved_customer_id=None, resolution_status="blocked", severity="error",
                        diagnostic_codes=["customer_unresolved", "sellout_blocked_missing_customer"])
        lines.append(line)
    job = w.job(lines, "weekly.xlsx")
    w.db.add(ImportEntityMappingCandidate(
        import_job_id=job.id, source_definition_id=w.source, entity_type="customer_dealer_token",
        normalized_key="nobody knows ltd", status="needs_review", row_count=unknown, sample_raw_values=["Nobody Knows Ltd"], context={}))
    w.db.commit()
    return job


def _units(rows: range) -> int:
    return sum(1 + i % 3 for i in rows)


def test_matched_rows_load_while_unknown_customers_stay_open_and_a_match_adds_them(w: World) -> None:  # noqa: F811
    job = _staged(w)
    out = complete_dsi_import_job_to_loaded(w.db, int(job.id))
    assert (job.stage, job.status) == ("loaded", "completed")
    assert (out["open_customer_rows"], out["open_customer_units"]) == (40, _units(range(40)))
    assert w.units() == _units(range(40, 3000))

    from app.services.imports.dsi_own_file_rule import job_file_kinds

    shown = job_file_kinds(w.db, job)["distributors"][0]
    assert (shown["open_customer_rows"], shown["open_customer_units"]) == (40, _units(range(40)))
    assert dsi_follow_up.load_matched_rows(w.db, job)["rows"] == 0

    w.db.add(CustomerSourceTokenAlias(
        customer_id=w.customers[0], raw_token="Nobody Knows Ltd", normalized_token=customer_source_token_alias_key("Nobody Knows Ltd"),
        source_definition_id=w.source, status="approved", tenant_id=w.tenant))
    w.db.commit()
    added = dsi_follow_up.load_matched_rows(w.db, job)
    w.db.commit()
    assert (added["rows"], added["units"], added["rows_open"]) == (40, _units(range(40)), 0)
    assert w.units() == _units(range(3000))
    assert dsi_follow_up.load_matched_rows(w.db, job)["rows"] == 0
    assert w.units() == _units(range(3000))
    assert not w.db.scalar(select(func.count()).select_from(ImportEntityMappingCandidate).where(
        ImportEntityMappingCandidate.import_job_id == job.id, ImportEntityMappingCandidate.status == "needs_review"))


def test_a_row_matched_late_does_not_replace_the_figure_of_a_newer_file(w: World) -> None:  # noqa: F811
    job = _staged(w, rows=200, unknown=1)
    complete_dsi_import_job_to_loaded(w.db, int(job.id))
    newer = w.load([w.sale(0, 0, 9, "INV0", customer=0)], "newer.xlsx")
    w.db.add(CustomerSourceTokenAlias(
        customer_id=w.customers[0], raw_token="Nobody Knows Ltd", normalized_token=customer_source_token_alias_key("Nobody Knows Ltd"),
        source_definition_id=w.source, status="approved", tenant_id=w.tenant))
    w.db.commit()
    assert dsi_follow_up.load_matched_rows(w.db, job)["rows"] == 0
    where = "FROM fact_sales_sellout WHERE invoice_no = 'INV0' AND distributor_id = :d"
    assert w.db.scalar(text("SELECT units::float " + where), {"d": w.dist[0]}) == 9
    w.delete(newer)
    assert w.db.scalar(text("SELECT units::float " + where), {"d": w.dist[0]}) == 1


def test_any_other_open_question_still_stops_the_load(w: World) -> None:  # noqa: F811
    job = _staged(w, rows=100, unknown=2)
    w.db.execute(text("UPDATE import_distributor_si_staging_line SET raw_distributor_token = 'No Such Distributor' "
                      "WHERE import_job_id = :j AND source_row_number = 50"), {"j": job.id})
    w.db.commit()
    with pytest.raises(DsiApplyCompletionError, match="1 staging line"):
        complete_dsi_import_job_to_loaded(w.db, int(job.id))


def test_every_distributor_of_the_file_is_worked_out_again(w: World, monkeypatch) -> None:  # noqa: F811
    done = []
    monkeypatch.setattr(dsi_apply_completion, "_dispatch_derived", lambda db, job, dist, period, **k: done.append((dist, period)), raising=False)
    lines = []
    for d in range(2):
        line = w.sale(0, d, 1, f"I{d}", dist=d)
        line.update(raw_distributor_token=f"Own File Dist {d}", raw_product_token="OFR-P0", raw_customer_dealer_token="OFR C0",
                    mapped_canonical={"product_identifier": "OFR-P0"})
        lines.append(line)
    job = w.job(lines)
    w.db.commit()
    complete_dsi_import_job_to_loaded(w.db, int(job.id))
    assert [d for d, _p in done] == sorted(w.dist)


def test_a_guessed_customer_is_open_at_validation_as_at_the_load(w: World, monkeypatch, tmp_path) -> None:  # noqa: F811
    from app.services.imports import distributor_sales_inventory as dsi

    w.db.execute(text("UPDATE dim_product SET part_number = sku WHERE id = ANY(:p)"), {"p": w.products})
    df = pd.DataFrame({
        "Distributor": ["Own File Dist 0"] * 30, "Snapshot Date": [None] * 30, "SKU": [f"OFR-P{i}" for i in range(30)],
        "Customer": ["OFR C1"] * 29 + ["Guessed Trading Cc"], "Qty": [1] * 30, "Date": [D0.isoformat()] * 30,
        "Invoice": [f"I{i}" for i in range(30)],
    })
    job = ImportJob(
        tenant_id=w.tenant, source_id=w.source, template_slug="distributor_inventory", import_mode="validate", status="running",
        stage="uploaded", file_name="weekly.csv", staged_metadata={"dsi_workflow_mode": "weekly"},
        field_mapping={"Distributor": "distributor_token", "SKU": "product_identifier", "Customer": "customer_dealer_token",
                       "Qty": "quantity_sold", "Date": "transaction_date", "Invoice": "invoice_no"})
    w.db.add(job)
    w.db.commit()
    monkeypatch.setattr(
        "app.services.imports.dsi_weekly_auto_resolution.check_customer_auto_resolution_at_validate",
        lambda *a, **k: SimpleNamespace(outcome="resolved", entity_id=w.customers[5], conflict_prior=None))
    _validate(dsi, w.db, job, df)
    line = w.db.scalars(select(Line).where(Line.import_job_id == job.id, Line.source_row_number == 30)).one()
    assert (line.resolved_customer_id, line.resolution_status) == (None, "blocked")
    question = w.db.scalars(select(ImportEntityMappingCandidate).where(ImportEntityMappingCandidate.import_job_id == job.id)).one()
    assert question.status == "needs_review"
    assert question.context["guessed_customer_id"] == w.customers[5]
    assert question.context["guessed_customer_name"] == "OFR C5"
    import json

    summary = json.loads(w.db.scalar(select(ImportRowResult.message).where(
        ImportRowResult.job_id == job.id, ImportRowResult.code == "distributor_si_summary")))
    assert (summary["open_customer_rows"], summary["open_customer_units"], summary["human_fixable_blocking_rows"]) == (1, 1.0, 0)


def _validate(dsi, db, job, df) -> None:
    dsi.process_distributor_sales_inventory(db, job, df, dict(job.field_mapping))
    db.flush()


@pytest.mark.parametrize("second", ["Snapshot Date", "Product", "Customer name", "Invoice number"])
def test_the_heading_after_distributor_is_not_the_distributor(second: str) -> None:
    table = pd.DataFrame([["Distributor", second, "SKU", "SOH"], ["Acme", "2026-11-15", "X1", 4]])
    buf = io.BytesIO()
    table.to_excel(buf, header=False, index=False)
    assert sniff_banner_company_token("stock.xlsx", buf.getvalue(), header_row=0) is None
    flipped = pd.DataFrame([["Snapshot Date", "Distributor", "SKU", "SOH"], [date(2026, 11, 15).isoformat(), "Acme", "X1", 4]])
    buf = io.BytesIO()
    flipped.to_excel(buf, header=False, index=False)
    assert sniff_banner_application_date_token("stock.xlsx", buf.getvalue(), header_row=0) is None


def test_a_company_name_in_the_banner_is_still_found() -> None:
    form = pd.DataFrame([["Company Name", "Acme Distributors"], ["Application Date", "2026W26"], ["SKU", "SOH"], ["X1", 4]])
    buf = io.BytesIO()
    form.to_excel(buf, header=False, index=False)
    assert sniff_banner_company_token("f.xlsx", buf.getvalue(), header_row=2) == "Acme Distributors"
    assert sniff_banner_application_date_token("f.xlsx", buf.getvalue(), header_row=2) == "2026W26"
