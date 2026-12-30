"""One product matcher (D-068) on real rows: two tenants that share a model name never see each other's
product, a catalogue gap is closed only for rows whose codes agree, and an ignored row stays ignored.

cip_test, synthetic records, one rolled-back transaction per test.
"""

from __future__ import annotations

import io
import secrets
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest
from app.core.tenant_scope import request_tenant_id
from app.db.session_sync import SessionLocal
from app.models.cpor import CporCase, CporClaimEvidenceLine
from app.models.customer_article_alias import CustomerArticleAlias
from app.models.dimensions import DimCustomer, DimProduct
from app.models.historical_lineup import HistoricalLineupImportHeader, HistoricalLineupImportLine
from app.models.iam import Tenant
from app.models.import_distributor_si import ImportDistributorSiStagingLine, ImportEntityMappingCandidate
from app.models.ingestion import ImportJob, ImportTemplate, SourceDefinition
from app.models.mapping import ProductAlias
from app.services.imports import product_master_gap_resolve as gap
from app.services.imports.historical_lineup import process_historical_lineup_import
from sqlalchemy import select, text
from tests.shipment_evidence_fixtures import add_evidence_line


class World:
    def __init__(self, db, tag: str) -> None:
        self.db, self.tag, self.n = db, tag, 0
        self.model = f"SHARED-{tag}"
        self.tenants = (f"t-{tag}-a", f"t-{tag}-b")
        db.add_all([Tenant(id=t, name=t) for t in self.tenants])
        db.flush()
        self.products = {t: self.product(t, self.model) for t in self.tenants}
        self.customers = {}
        for t in self.tenants:
            self.customers[t] = DimCustomer(code=f"C-{t}", name=f"Customer {t}", tenant_id=t)
            db.add(self.customers[t])
        db.flush()

    def product(self, tenant: str, model: str, **fields) -> DimProduct:
        self.n += 1
        code = f"PN-{self.tag}-{self.n}"
        row = DimProduct(sku=code, part_number=code, name=code, sales_model_name=model, tenant_id=tenant, **fields)
        self.db.add(row)
        self.db.flush()
        return row

    def job(self, tenant: str) -> ImportJob:
        self.n += 1
        code = f"pm-{self.tag}-{self.n}"
        template = ImportTemplate(slug=code, display_name=code, pipeline_handler="inbound_shipments")
        self.db.add(template)
        self.db.flush()
        source = SourceDefinition(
            tenant_id=tenant, import_template_id=int(template.id), code=code, name=code, source_kind="file"
        )
        self.db.add(source)
        self.db.flush()
        job = ImportJob(tenant_id=tenant, source_id=int(source.id), template_slug=code, file_name=f"{code}.xlsx")
        self.db.add(job)
        self.db.flush()
        return job

    def shipment(self, job: ImportJob, **codes):
        self.n += 1
        return add_evidence_line(
            self.db, import_job_id=int(job.id), source_sheet="S", source_row_number=self.n,
            source_key=f"pm:{self.tag}:{self.n}", product_resolution_status="no_match", raw_source_row={},
            quantity=1, **codes,
        )


@pytest.fixture
def world():
    session = SessionLocal()
    try:
        assert session.execute(text("SELECT current_database()")).scalar() == "cip_test"
        yield World(session, secrets.token_hex(4).upper())
    finally:
        session.rollback()
        session.close()
        gap.invalidate_product_resolution_index_cache()


def test_an_article_list_links_to_the_product_of_its_own_tenant(world) -> None:
    from app.services.imports.cst_article_alias_import import import_article_alias_rows

    for tenant in world.tenants:
        rows = [{"customer": f"Customer {tenant}", "article": f"ART-{world.tag}", "sales_model": world.model}]
        assert import_article_alias_rows(world.db, rows, tenant_id=tenant).proposed == 1
        link = world.db.scalars(
            select(CustomerArticleAlias).where(CustomerArticleAlias.customer_id == world.customers[tenant].id)
        ).one()
        assert (link.product_id, link.tenant_id) == (world.products[tenant].id, tenant)


def test_article_periods_use_the_products_of_the_request_tenant(world) -> None:
    from app.services.imports.cst_alias_era_derive import derive_alias_eras_from_shipping

    for tenant in world.tenants:
        other = world.product(tenant, f"SECOND-{world.tag}")
        group = {
            "customer_id": world.customers[tenant].id, "article": f"ERA-{world.tag}",
            "sales_models": [world.model, f"SECOND-{world.tag}"],
        }
        token = request_tenant_id.set(tenant)
        try:
            derive_alias_eras_from_shipping(world.db, multi_model_groups=[group])
        finally:
            request_tenant_id.reset(token)
        world.db.flush()
        links = world.db.scalars(
            select(CustomerArticleAlias.product_id).where(CustomerArticleAlias.customer_id == world.customers[tenant].id)
        ).all()
        assert set(links) == {world.products[tenant].id, other.id}


def test_a_catalogue_gap_is_closed_only_in_its_own_tenant(world) -> None:
    mine, other = world.tenants
    lines = {t: world.shipment(world.job(t), sales_model_name=world.model) for t in world.tenants}
    preview = gap.preview_gap_resolve(world.db, [world.model], tenant_id=mine)
    assert preview["items"][0]["product_id"] == world.products[mine].id
    assert preview["items"][0]["counts"]["shipment"] == 1
    gap.apply_gap_resolve(world.db, tokens=[world.model], confirm=True, write_alias=False, tenant_id=mine)
    world.db.expire_all()
    assert lines[mine].product_id == world.products[mine].id
    assert lines[other].product_id is None


def test_a_gap_leaves_the_rows_whose_barcode_names_another_product(world) -> None:
    tenant = world.tenants[0]
    part = world.product(tenant, f"PART-{world.tag}")
    barcode = f"47{secrets.randbelow(10**11):011d}"
    world.product(tenant, f"BAR-{world.tag}", ean=barcode)
    job = world.job(tenant)
    clean = world.shipment(job, item_code=part.part_number)
    against = world.shipment(job, item_code=part.part_number, ean_code=barcode)

    preview = gap.preview_gap_resolve(world.db, [part.part_number], tenant_id=tenant)
    out = gap.apply_gap_resolve(world.db, tokens=[part.part_number], confirm=True, write_alias=False, tenant_id=tenant)
    assert preview["items"][0]["counts"]["shipment"] == 1
    assert out["items"][0]["updated"]["shipment_lines"] == 1
    world.db.expire_all()
    assert clean.product_id == part.id
    assert against.product_id is None and against.product_resolution_status == "no_match"


def test_a_gap_leaves_a_claim_whose_barcode_names_another_product(world) -> None:
    tenant = world.tenants[0]
    part = world.product(tenant, f"PART-{world.tag}")
    barcode = f"47{secrets.randbelow(10**11):011d}"
    world.product(tenant, f"BAR-{world.tag}", ean=barcode)
    case = CporCase(
        channel="reseller", currency_code="ZAR", tenant_id=tenant, case_code=f"PM-{world.tag}",
        customer_id=world.customers[tenant].id, promotion_type="Fixture promo",
        window_start=date(2026, 1, 1), window_end=date(2026, 1, 31),
    )
    world.db.add(case)
    world.db.flush()
    lines = [
        CporClaimEvidenceLine(
            case_id=case.id, source_model_token=part.part_number, sale_date=date(2026, 1, 2), units=1,
            source_key=f"pm:{world.tag}:{n}", raw_source_row={"SKU": part.part_number, "EAN": ean},
        )
        for n, ean in enumerate((None, barcode))
    ]
    world.db.add_all(lines)
    world.db.flush()
    out = gap.apply_gap_resolve(world.db, tokens=[part.part_number], confirm=True, write_alias=False, tenant_id=tenant)
    assert out["items"][0]["updated"]["cpor_claim_lines"] == 1
    assert [line.product_id for line in lines] == [part.id, None]


def test_an_ignored_distributor_code_stays_ignored(world) -> None:
    tenant = world.tenants[0]
    job = world.job(tenant)
    candidate = ImportEntityMappingCandidate(
        import_job_id=job.id, entity_type="product_identifier", normalized_key=world.model, status="ignored", row_count=1
    )
    line = ImportDistributorSiStagingLine(
        import_job_id=job.id, source_row_number=1, raw_product_token=world.model,
        resolution_status="pending", apply_status="pending",
    )
    world.db.add_all([candidate, line])
    world.db.flush()
    for pick in ({"tokens": [world.model]}, {"tokens": [], "candidate_ids": [candidate.id]}):
        preview = gap.preview_gap_resolve(world.db, pick["tokens"], pick.get("candidate_ids"), tenant_id=tenant)
        assert preview["items"][0]["counts"]["dsi_staging"] == 0
        gap.apply_gap_resolve(world.db, confirm=True, tenant_id=tenant, **pick)
        world.db.flush()
        assert candidate.status == "ignored" and line.resolved_product_id is None


@pytest.mark.parametrize("model_first", [False, True])
def test_the_order_of_the_gaps_does_not_decide_the_product_of_a_shipment(world, model_first: bool) -> None:
    """One product's part number is the barcode number of another; the line itself names the first."""
    tenant = world.tenants[0]
    number = f"{secrets.randbelow(9 * 10**11) + 10**11}"
    mine = world.product(tenant, f"NUM-{world.tag}")
    mine.part_number = number
    world.product(tenant, f"BAR-{world.tag}", ean=number)
    line = world.shipment(world.job(tenant), item_code=number, sales_model_name=f"NUM-{world.tag}")
    codes = [number, f"NUM-{world.tag}"]
    gap.apply_gap_resolve(
        world.db, tokens=codes[::-1] if model_first else codes, confirm=True, write_alias=False, tenant_id=tenant
    )
    world.db.expire_all()
    assert line.product_id == mine.id


def _distributor_gap(world, job: ImportJob, *diagnostics: list | None):
    candidate = ImportEntityMappingCandidate(
        import_job_id=job.id, entity_type="product_identifier", normalized_key=world.model, status="needs_review", row_count=1
    )
    lines = [
        ImportDistributorSiStagingLine(
            import_job_id=job.id, source_row_number=n, raw_product_token=world.model,
            resolution_status="pending", apply_status="pending", diagnostic_codes=codes,
        )
        for n, codes in enumerate(diagnostics, start=1)
    ]
    world.db.add_all([candidate, *lines])
    world.db.flush()
    return candidate, lines


def test_a_distributor_line_a_person_ignored_stays_ignored_beside_an_open_one(world) -> None:
    tenant = world.tenants[0]
    diagnostics = (None, ["unresolved_product"], ["unresolved_product", "steward_ignored_line:not_ours"])
    for by_candidate in (False, True):
        candidate, lines = _distributor_gap(world, world.job(tenant), *diagnostics)
        pick = {"tokens": [], "candidate_ids": [candidate.id]} if by_candidate else {"tokens": [world.model]}
        preview = gap.preview_gap_resolve(world.db, pick["tokens"], pick.get("candidate_ids"), tenant_id=tenant)
        assert preview["items"][0]["counts"]["dsi_staging"] == 2
        out = gap.apply_gap_resolve(world.db, confirm=True, write_alias=False, tenant_id=tenant, **pick)
        assert out["items"][0]["updated"]["dsi_staging_candidates"] == 2
        product = world.products[tenant].id
        assert [line.resolved_product_id for line in lines] == [product, product, None]


def test_one_code_open_in_two_jobs_gets_one_alias(world) -> None:
    tenant = world.tenants[0]
    candidates = [_distributor_gap(world, world.job(tenant), None)[0] for _ in range(2)]
    out = gap.apply_gap_resolve(
        world.db, tokens=[], candidate_ids=[c.id for c in candidates], confirm=True, tenant_id=tenant
    )
    assert [c.status for c in candidates] == ["resolved", "resolved"]
    assert [i["alias_written"] for i in out["items"]] == [True, False]
    saved = select(ProductAlias.product_id).where(ProductAlias.tenant_id == tenant)
    assert world.db.scalars(saved).all() == [world.products[tenant].id]


def test_a_shipment_line_someone_else_resolved_meanwhile_keeps_its_product(world) -> None:
    tenant = world.tenants[0]
    job = world.job(tenant)
    lines = [world.shipment(job, sales_model_name=world.model) for _ in range(3)]
    ids = [int(line.id) for line in lines]
    other = world.product(tenant, f"CHOSEN-{world.tag}")
    loaded = gap._unresolved_shipment_rows(world.db, tenant_id=tenant)
    for values in (
        {"id": ids[0], "product_id": other.id, "product_resolution_status": "resolved"},
        {"id": ids[1], "product_id": None, "product_resolution_status": "steward_ignored"},
    ):
        world.db.execute(
            text("update shipment_evidence_line set product_id = :product_id, "
                 "product_resolution_status = :product_resolution_status where id = :id"),
            values,
        )
    assert gap._repoint_shipment(world.db, world.model, world.products[tenant].id, lines=loaded) == 1
    world.db.expire_all()
    assert [line.product_id for line in lines] == [other.id, None, world.products[tenant].id]


def _historical_job(world, tenant: str, rows: list[dict]) -> list[HistoricalLineupImportLine]:
    """The saved rows of a historical line-up file, through its real parser and import."""
    out = io.BytesIO()
    pd.DataFrame(rows).to_excel(out, sheet_name="Historical Lineup", index=False)
    job = world.job(tenant)
    job.import_mode = "apply"
    process_historical_lineup_import(world.db, job, "lineup.xlsx", out.getvalue())
    world.db.flush()
    lines = select(HistoricalLineupImportLine).join(HistoricalLineupImportHeader)
    return world.db.scalars(
        lines.where(HistoricalLineupImportHeader.import_job_id == job.id).order_by(HistoricalLineupImportLine.source_row_number)
    ).all()


def test_each_historical_line_up_row_is_matched_on_its_own_period(world) -> None:
    tenant = world.tenants[0]
    model = f"TWICE-{world.tag}"
    old = world.product(tenant, model, launch_date=date(2024, 1, 1), retired_date=date(2024, 6, 30))
    new = world.product(tenant, model, launch_date=date(2024, 7, 1))
    row = {"Model name": model, "Qty": 1}
    lines = _historical_job(
        world, tenant, [{**row, "Start_date": "2024-01-01"}, {**row, "Start_date": "2024-09-01"}]
    )
    assert [line.product_id for line in lines] == [old.id, new.id]


def test_an_ai_answer_without_a_product_leaves_the_historical_row_open(world, monkeypatch) -> None:
    from app.services.imports import ai_resolver_wiring

    monkeypatch.setattr(
        ai_resolver_wiring, "try_ai_token_resolution",
        lambda **_k: (None, None, SimpleNamespace(best_match_id=None, confidence=0.1, reasoning="unknown")),
    )
    (row,) = _historical_job(world, world.tenants[0], [{"Model name": f"NOBODY-{world.tag}", "Qty": 1}])
    assert row.product_id is None and "unknown_product" in row.diagnostic_codes
    assert "ai_suggested_product_id" not in row.raw_row_payload["product_match"]


def _code_lookup(index, model: str) -> int | None:
    from app.services.imports.product_code_lookup import product_id_for_code

    return product_id_for_code(index, model)[0]


def _cost_row(index, model: str) -> int | None:
    from app.services.commercial_planner.sku_economics_import import resolve_product_id

    return resolve_product_id({"sales_model": model}, index)[0]


def _line_up_row(index, model: str) -> int | None:
    from app.services.commercial_planner.lineup_case_parser import lineup_row_product

    return lineup_row_product(index, sku=None, part_number=None, model=model, as_of=None).product_id


@pytest.mark.parametrize("ask", [_code_lookup, _cost_row, _line_up_row])
def test_a_request_reads_the_catalogue_of_its_own_tenant(world, ask) -> None:
    """The screens of costs, SKU-only uploads, plan items and line-ups: the tenant comes with the request."""
    from app.services.imports.product_code_lookup import load_catalogue

    for tenant in world.tenants:
        token = request_tenant_id.set(tenant)
        try:
            assert ask(load_catalogue(world.db), world.model) == world.products[tenant].id
        finally:
            request_tenant_id.reset(token)


def test_a_claim_file_reads_the_catalogue_of_the_tenant_of_its_case(world) -> None:
    from app.services.cpor.claim_evidence_apply import apply_claim_evidence_to_case

    for n, tenant in enumerate(world.tenants):
        case = CporCase(
            channel="reseller", currency_code="ZAR", tenant_id=tenant, case_code=f"PM{n}-{world.tag}",
            customer_id=world.customers[tenant].id, promotion_type="Fixture promo",
            window_start=date(2026, 1, 1), window_end=date(2026, 1, 31),
        )
        world.db.add(case)
        world.db.flush()
        content = f"Sales Model,Date,Qty\n{world.model},2026-01-05,1\n".encode()
        assert apply_claim_evidence_to_case(world.db, case_id=case.id, filename="claim.csv", raw_bytes=content)["ok"]
        saved = select(CporClaimEvidenceLine.product_id).where(CporClaimEvidenceLine.case_id == case.id)
        assert world.db.scalars(saved).all() == [world.products[tenant].id]
