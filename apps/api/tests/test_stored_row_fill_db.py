"""Stored rows that would get a product now: list, fill in one step, take back (BACKLOG-347).

A tenant of its own inside one rolled-back transaction; cip_test only. ``_all_rows`` reads every row the
test made, in every table a step could touch: "as before" means every column of every row.
"""

from __future__ import annotations

import secrets
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.sync_url import sqlalchemy_sync_engine_url
from app.models.commercial_lineup import CommercialLineupCase, CommercialLineupLine
from app.models.dimensions import DimCustomer, DimDistributor, DimProduct
from app.models.fact_customer_sellthrough import FactCustomerSellthrough as Fact
from app.models.facts import FactInboundShipment, FactInventoryDistributor, FactSalesSellout
from app.models.iam import Tenant
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine as CstLine
from app.models.import_distributor_si import ImportDistributorSiStagingLine as DsiLine
from app.models.import_distributor_si import ImportEntityMappingCandidate as Candidate
from app.models.ingestion import ImportJob, SourceDefinition
from app.models.shipment_evidence import ShipmentEvidenceLine
from app.models.shipment_evidence_observation import ShipmentEvidenceObservation
from app.models.steward_audit import StewardAuditEvent
from app.services.imports.cst_mapping_candidates import CST_PRODUCT_ENTITY, upsert_cst_mapping_candidates
from app.services.imports.customer_sell_through_apply import apply_customer_sellthrough_staging
from app.services.imports.distributor_sales_inventory import upsert_dsi_facts_for_staging_job
from app.services.imports.product_resolution_index_cache import invalidate_product_resolution_index_cache
from app.services.imports.stored_row_fill import base

CST, SHIPMENTS, DSI, LINE_UPS = "customer_sell_through", "shipments", "distributor_sales", "line_ups"
WEEK = date(2025, 3, 10)
T0 = datetime(2026, 8, 1, tzinfo=timezone.utc)
USER = {"id": None, "display_name": "Some Steward", "email": "steward@example.invalid"}
TABLES = (
    "fact_customer_sellthrough", "fact_customer_sellthrough_superseded", "import_customer_sellthrough_staging_line",
    "import_entity_mapping_candidate", "customer_stock_position", "shipment_evidence_line", "fact_inbound_shipment",
    "fact_sales_sellout", "fact_returns", "fact_inventory_distributor", "fact_distributor_line_superseded",
    "import_distributor_si_staging_line", "commercial_lineup_line", "commercial_lineup_case", "import_job",
    "product_alias", "customer_article_alias", "dim_product",
)


class World:
    def __init__(self, db: Session) -> None:
        self.db, self.tag = db, secrets.token_hex(4)
        # The database holds millions of other rows; only what comes after these is this test's.
        db.info["first"] = {t: db.scalar(text(f"SELECT coalesce(max(id), 0) FROM {t}")) for t in TABLES}
        self.tenant = f"fill-{self.tag}"
        db.add(Tenant(id=self.tenant, name="fill"))
        db.flush()
        self.source = db.scalar(select(SourceDefinition.id).order_by(SourceDefinition.id).limit(1))
        if self.source is None:
            pytest.skip("cip_test needs a source")
        self.p1, self.p2, self.p3 = (self._product(n) for n in ("ONE", "TWO", "THREE"))
        self.customer = DimCustomer(tenant_id=self.tenant, code=f"C{self.tag}", name="Shop")
        self.distributor = DimDistributor(tenant_id=self.tenant, code=f"D{self.tag}", name="Wholesaler")
        db.add_all([self.customer, self.distributor])
        db.flush()

    def code(self, name: str) -> str:
        return f"{name}-{self.tag}".upper()

    def _product(self, name: str) -> int:
        p = DimProduct(
            tenant_id=self.tenant, sku=self.code(f"SKU{name}"), part_number=self.code(f"PN{name}"), name=name,
            sales_model_name=self.code(f"MODEL{name}"), is_active=True,
        )
        self.db.add(p)
        self.db.flush()
        return int(p.id)

    def job(self, slug: str, *, created: datetime = T0, stage: str = "loaded") -> ImportJob:
        job = ImportJob(
            tenant_id=self.tenant, source_id=self.source, template_slug=slug, import_mode="apply", status="completed",
            stage=stage, file_name="week.csv", created_at=created, staged_metadata={},
        )
        self.db.add(job)
        self.db.flush()
        return job

    # ------------------------------------------------------------- sell-through

    def cst(self, *rows: tuple, created: datetime = T0, stage: str = "loaded", load: bool = True) -> ImportJob:
        """Rows are (code, units, stock, product already matched or None[, week])."""
        job = self.job("customer_sell_through", created=created, stage=stage)
        for n, (code, units, stock, product, *week) in enumerate(rows, start=1):
            self.db.add(CstLine(
                import_job_id=job.id, source_row_number=n, raw_row_payload={"Model": code, "Units": units, "SOH": stock},
                raw_sales_model_token=code, resolved_customer_id=self.customer.id, resolved_product_id=product,
                period_start_date=week[0] if week else WEEK, period_type="weekly", period_grain="week",
                units_sold=units, reported_soh=stock, vat_basis="ex_vat",
                resolution_status="resolved" if product else "unresolved",
            ))
        self.db.flush()
        if load:
            assert apply_customer_sellthrough_staging(self.db, job.id).errors == []
        upsert_cst_mapping_candidates(self.db, job.id)
        self.db.expire_all()
        return job

    def candidate(self, job: ImportJob, code: str) -> Candidate:
        return self.db.scalar(
            select(Candidate).where(Candidate.import_job_id == job.id, Candidate.normalized_key == code.lower())
        )

    def figures(self) -> dict[tuple[int, date], tuple[float, float | None]]:
        self.db.expire_all()
        return {
            (f.product_id, f.period_start_date): (float(f.units_sold), None if f.reported_soh is None else float(f.reported_soh))
            for f in self.db.scalars(select(Fact).where(Fact.tenant_id == self.tenant))
        }

    # ------------------------------------------------------------- the service

    def listed(self, importer: str) -> dict:
        invalidate_product_resolution_index_cache()
        return base.preview(self.db, importer, self.tenant)

    def pick(self, importer: str, *codes: str) -> list[dict[str, str]]:
        found = [c for c in self.listed(importer)["codes"] if not codes or c["code"] in codes]
        return [{"key": c["key"], "stamp": c["stamp"]} for c in found]

    def fill(self, importer: str, *codes: str) -> dict:
        return base.fill(self.db, importer, self.pick(importer, *codes), tenant_id=self.tenant, user=USER)

    def undo(self, fill_id: int) -> dict:
        return base.undo(self.db, fill_id, tenant_id=self.tenant, user=USER)


def _all_rows(db: Session) -> dict[str, list[str]]:
    db.flush()
    return {t: sorted(db.scalars(text(f"SELECT to_jsonb(x)::text FROM {t} x WHERE id > {db.info['first'][t]}"))) for t in TABLES}


def _changed(before: dict[str, list[str]], after: dict[str, list[str]]) -> set[str]:
    return {t for t in before if before[t] != after[t]}


@pytest.fixture
def world():
    engine = create_engine(sqlalchemy_sync_engine_url(get_settings().database_url_sync))
    # Repeatable read: what other tests save meanwhile is not in ``_all_rows``.
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        if conn.execute(text("select current_database()")).scalar() != "cip_test":
            pytest.skip("cip_test only")
        conn.rollback()
        outer = conn.begin()
        db = Session(bind=conn, join_transaction_mode="create_savepoint", autoflush=False)
        try:
            yield World(db)
        finally:
            db.close()
            outer.rollback()
            invalidate_product_resolution_index_cache()
    engine.dispose()


# ------------------------------------------------------------------ the list


def test_the_list_shows_per_code_what_would_happen_and_writes_nothing(world: World) -> None:
    one, two = world.code("MODELONE"), world.code("MODELTWO")
    world.cst((one, 5, 20, None), (one, 3, 10, None, WEEK + timedelta(days=7)), (two, 1, 4, None), ("NO-SUCH", 9, 9, None))
    before = _all_rows(world.db)
    out = world.listed(CST)
    assert _changed(before, _all_rows(world.db)) == set()
    assert (out["open_rows"], out["rows"], out["units"]) == (4, 3, 9)
    first = out["codes"][0]
    assert {k: first[k] for k in ("code", "account", "step", "product_id", "product", "rows", "units", "facts_new", "facts_changed")} == {
        "code": one, "account": "Shop", "step": "Model name", "product_id": world.p1, "product": one,
        "rows": 2, "units": 8, "facts_new": 2, "facts_changed": 0,
    }
    assert [c["code"] for c in out["codes"]] == [one, two] and out["left_out"] == []


def test_rows_a_person_decided_or_a_later_file_replaced_are_left_out(world: World) -> None:
    one, two, three = (world.code(f"MODEL{n}") for n in ("ONE", "TWO", "THREE"))
    job = world.cst((one, 5, 20, None), (two, 6, 20, None), (three, 7, 20, None))
    world.candidate(job, one).status = "ignored"
    world.candidate(job, two).status = "resolved"
    world.cst((three, 70, 200, world.p3), created=T0 + timedelta(days=1))
    out = world.listed(CST)
    assert out["codes"] == []
    assert {x["reason"]: x["rows"] for x in out["left_out"]} == {
        base.IGNORED: 1, base.MATCHED_BY_PERSON: 1, base.REPLACED: 1,
    }


def test_a_file_that_was_never_loaded_is_not_in_the_list(world: World) -> None:
    world.cst((world.code("MODELONE"), 5, 20, None), stage="validated", load=False)
    out = world.listed(CST)
    assert (out["open_rows"], out["codes"]) == (0, [])


# ------------------------------------------------------------------ filling and undo


def test_only_the_picked_code_changes_and_undo_puts_everything_back(world: World) -> None:
    one, two = world.code("MODELONE"), world.code("MODELTWO")
    job = world.cst((one, 5, 20, None), (two, 1, 4, None))
    before = _all_rows(world.db)
    done = world.fill(CST, one)
    assert {k: done[k] for k in ("codes", "rows", "units", "facts_added", "facts_changed", "facts_replaced")} == {
        "codes": 1, "rows": 1, "units": 5, "facts_added": 1, "facts_changed": 0, "facts_replaced": 0,
    }
    assert world.figures() == {(world.p1, WEEK): (5, 20)}
    products = dict(world.db.execute(select(CstLine.raw_sales_model_token, CstLine.resolved_product_id).where(CstLine.import_job_id == job.id)).all())
    assert products == {one: world.p1, two: None}
    assert world.candidate(job, one) is None and world.candidate(job, two).status == "needs_review"
    assert _changed(before, _all_rows(world.db)) == {
        "fact_customer_sellthrough", "import_customer_sellthrough_staging_line", "import_entity_mapping_candidate",
        "customer_stock_position",
    }
    world.undo(done["fill_id"])
    assert _changed(before, _all_rows(world.db)) == set()
    # And the row can be filled again.
    assert [c["code"] for c in world.listed(CST)["codes"]] == [one, two]


def test_a_filled_row_adds_to_the_figure_its_file_already_loaded(world: World) -> None:
    """Part 1A of the same job: the second code of one product must not replace the first."""
    one, other = world.code("MODELONE"), world.code("PNONE")
    world.cst((other, 48, 150, world.p1), (one, 7, 20, None))
    before = _all_rows(world.db)
    assert world.figures() == {(world.p1, WEEK): (48, 150)}
    listed = world.listed(CST)["codes"][0]
    assert (listed["facts_new"], listed["facts_changed"]) == (0, 1)
    done = world.fill(CST)
    assert world.figures() == {(world.p1, WEEK): (55, 170)}
    world.undo(done["fill_id"])
    assert _changed(before, _all_rows(world.db)) == set()


def test_a_figure_that_an_older_file_loaded_is_replaced_and_comes_back(world: World) -> None:
    one = world.code("MODELONE")
    world.cst((one, 5, 20, world.p1))
    world.cst((one, 8, 30, None), created=T0 + timedelta(days=1))
    before = _all_rows(world.db)
    done = world.fill(CST)
    assert world.figures() == {(world.p1, WEEK): (8, 30)}
    world.undo(done["fill_id"])
    assert world.figures() == {(world.p1, WEEK): (5, 20)}
    assert _changed(before, _all_rows(world.db)) == set()


def test_a_row_moved_aside_by_the_step_comes_back_with_its_links(world: World) -> None:
    """The newer file reports the same week from another day: the older row moves aside, and returns."""
    one, two = world.code("MODELONE"), world.code("MODELTWO")
    old = world.cst((one, 5, 20, world.p1, WEEK + timedelta(days=2)))
    world.cst((one, 8, 30, None), (two, 1, 4, world.p2, WEEK + timedelta(days=7)), created=T0 + timedelta(days=1))
    before = _all_rows(world.db)
    done = world.fill(CST)
    assert done["facts_replaced"] == 1
    assert world.db.scalar(select(CstLine.fact_sellthrough_row_id).where(CstLine.import_job_id == old.id)) is None
    world.undo(done["fill_id"])
    assert _changed(before, _all_rows(world.db)) == set()


def test_two_files_filled_together_end_with_the_newest_figure(world: World) -> None:
    one = world.code("MODELONE")
    world.cst((one, 5, 20, None))
    world.cst((one, 8, 30, None), created=T0 + timedelta(days=1))
    before = _all_rows(world.db)
    done = world.fill(CST)
    assert done["rows"] == 2 and world.figures() == {(world.p1, WEEK): (8, 30)}
    world.undo(done["fill_id"])
    assert _changed(before, _all_rows(world.db)) == set()


def test_undo_is_refused_as_a_whole_when_a_filled_row_changed_since(world: World) -> None:
    one, two = world.code("MODELONE"), world.code("MODELTWO")
    world.cst((one, 5, 20, None), (two, 1, 4, None))
    done = world.fill(CST)
    world.cst((one, 9, 40, world.p1), created=T0 + timedelta(days=1))
    now = _all_rows(world.db)
    with pytest.raises(base.FillError, match="cannot be undone"):
        world.undo(done["fill_id"])
    assert _changed(now, _all_rows(world.db)) == set()


def test_other_figures_loaded_since_do_not_stop_the_undo(world: World) -> None:
    """Stock positions are worked out from all weeks: they are worked out again, not put back over newer ones."""
    one = world.code("MODELONE")
    world.cst((one, 5, 20, None))
    done = world.fill(CST)
    world.cst((one, 9, 40, world.p1, WEEK + timedelta(days=28)), created=T0 + timedelta(days=1))
    world.undo(done["fill_id"])
    assert world.figures() == {(world.p1, WEEK + timedelta(days=28)): (9, 40)}
    positions = world.db.scalars(
        text("select period_start_date from customer_stock_position where tenant_id = :t"), {"t": world.tenant}
    ).all()
    assert positions == [WEEK + timedelta(days=28)]


def test_undo_works_once_and_only_for_its_own_tenant(world: World) -> None:
    world.cst((world.code("MODELONE"), 5, 20, None))
    done = world.fill(CST)
    with pytest.raises(base.FillError, match="not found"):
        base.undo(world.db, done["fill_id"], tenant_id="default", user=USER)
    world.undo(done["fill_id"])
    with pytest.raises(base.FillError, match="already undone"):
        world.undo(done["fill_id"])
    step = base.steps(world.db, CST, world.tenant)[0]
    assert (step["fill_id"], step["filled_by"], step["undone_by"], step["rows"]) == (done["fill_id"], "Some Steward", "Some Steward", 1)


def test_a_list_that_is_out_of_date_fills_nothing(world: World) -> None:
    one, two = world.code("MODELONE"), world.code("MODELTWO")
    job = world.cst((one, 5, 20, None), (two, 1, 4, None))
    picks = world.pick(CST)
    world.candidate(job, one).status = "ignored"
    world.db.flush()
    now = _all_rows(world.db)
    with pytest.raises(base.FillError, match="Open it again"):
        base.fill(world.db, CST, picks, tenant_id=world.tenant, user=USER)
    assert _changed(now, _all_rows(world.db)) == set()


def test_rows_with_another_product_today_are_a_separate_list_and_never_change(world: World) -> None:
    one, two = world.code("MODELONE"), world.code("MODELTWO")
    job = world.cst((one, 5, 20, world.p2), (two, 1, 4, None))
    assert [c["code"] for c in world.listed(CST)["codes"]] == [two]
    other = base.other_products(world.db, CST, world.tenant)
    assert [(c["code"], c["account"], c["stored_product"], c["product"], c["rows"]) for c in other["codes"]] == [(one, "Shop", two, one, 1)]
    world.fill(CST)
    assert world.db.scalar(
        select(CstLine.resolved_product_id).where(CstLine.import_job_id == job.id, CstLine.raw_sales_model_token == one)
    ) == world.p2
    # A product a person chose is not in question.
    world.db.scalar(select(CstLine).where(CstLine.raw_sales_model_token == one)).product_match_tier = "steward"
    world.db.flush()
    assert base.other_products(world.db, CST, world.tenant)["codes"] == []


# ------------------------------------------------------------------ shipments


def _shipment(world: World, job: ImportJob, n: int, part: str, qty: float, *, product: int | None = None, replaced: bool = False) -> int:
    db = world.db
    same = dict(source_row_number=n, report_type="acza_workbook_shipped", line_state="shipped", item_code=part, quantity=qty)
    state = dict(product_id=product, product_resolution_status="resolved_unique" if product else "no_match", distributor_resolution_status="unresolved")
    line = ShipmentEvidenceLine(import_job_id=job.id, source_key=f"s{world.tag}{n}", raw_source_row={}, **same, **state,
                                corpus_superseded_at=T0 if replaced else None)
    db.add(line)
    db.flush()
    db.add(ShipmentEvidenceObservation(
        import_job_id=job.id, evidence_line_id=line.id, source_key=f"s{world.tag}{n}", line_identity_key=f"i{world.tag}{n}",
        source_row_hash=f"{n:040d}", raw_source_row={}, valid_from=T0, observed_at=T0, **same, **state,
    ))
    if not replaced:
        db.add(FactInboundShipment(
            tenant_id=world.tenant, import_job_id=job.id, source_key=f"s{world.tag}{n}", fact_upsert_key=f"f{world.tag}{n}",
            shipment_evidence_line_id=line.id, raw_source_row={}, **same, **state,
        ))
    db.flush()
    return int(line.id)


def test_a_stored_shipment_gets_its_product_and_loses_it_again(world: World) -> None:
    job = world.job("inbound_shipments")
    part = world.code("PNONE")
    a = _shipment(world, job, 1, part, 12)
    _shipment(world, job, 2, part, 30, replaced=True)
    _shipment(world, job, 3, "NO-SUCH", 5)
    kept = _shipment(world, job, 4, part, 7, product=world.p2)
    before = _all_rows(world.db)
    out = world.listed(SHIPMENTS)
    assert (out["open_rows"], out["rows"], out["units"]) == (2, 1, 12)
    assert (out["codes"][0]["step"], out["codes"][0]["facts_new"], out["codes"][0]["facts_changed"]) == ("Part number", 0, 1)
    assert [(x["reason"], x["rows"]) for x in out["left_out"]] == [(base.REPLACED, 1)]
    done = world.fill(SHIPMENTS)
    world.db.expire_all()
    assert world.db.get(ShipmentEvidenceLine, a).product_id == world.p1
    assert world.db.scalar(select(FactInboundShipment.product_id).where(FactInboundShipment.shipment_evidence_line_id == a)) == world.p1
    assert world.db.get(ShipmentEvidenceLine, kept).product_id == world.p2
    assert _changed(before, _all_rows(world.db)) == {"shipment_evidence_line", "fact_inbound_shipment"}
    assert [(c["code"], c["rows"]) for c in base.other_products(world.db, SHIPMENTS, world.tenant)["codes"]] == [(part, 1)]
    world.undo(done["fill_id"])
    assert _changed(before, _all_rows(world.db)) == set()


# ------------------------------------------------------------------ distributor sales


def _dsi(world: World, *rows: dict, created: datetime = T0, load: bool = True) -> ImportJob:
    job = world.job("distributor_inventory", created=created)
    job.field_mapping = {}
    for n, row in enumerate(rows, start=1):
        product = row.pop("product", None)
        world.db.add(DsiLine(**{
            "import_job_id": job.id, "source_row_number": n, "raw_distributor_token": world.distributor.name,
            "raw_customer_dealer_token": world.customer.name, "raw_row_payload": {"n": n}, "mapped_canonical": {},
            "resolved_distributor_id": world.distributor.id, "resolved_customer_id": world.customer.id,
            "resolved_product_id": product, "resolution_status": "ready_sellout" if product else "staged_only",
            "transaction_date": WEEK, "invoice_no": "INV1", "diagnostic_codes": [] if product else ["unresolved_product"], **row,
        }))
    world.db.flush()
    if load:
        *_n, errors = upsert_dsi_facts_for_staging_job(world.db, job)
        assert errors == []
        world.db.flush()
    world.db.expire_all()
    return job


def test_a_distributor_sale_is_added_to_the_same_invoice_and_taken_out_again(world: World) -> None:
    one = world.code("MODELONE")
    job = _dsi(
        world,
        {"raw_product_token": world.code("PNONE"), "quantity_sold": 4, "reported_revenue_amount": 40, "product": world.p1},
        {"raw_product_token": one, "quantity_sold": 3, "reported_revenue_amount": 30},
        {"raw_product_token": "NO-SUCH", "quantity_sold": 9},
    )
    loaded_summary = dict(job.staged_metadata)
    before = _all_rows(world.db)
    out = world.listed(DSI)
    assert _changed(before, _all_rows(world.db)) == set()
    assert (out["open_rows"], out["rows"], out["units"]) == (2, 1, 3)
    assert (out["codes"][0]["account"], out["codes"][0]["facts_new"], out["codes"][0]["facts_changed"]) == ("Wholesaler", 0, 1)
    done = world.fill(DSI)
    world.db.expire_all()
    sale = world.db.scalars(select(FactSalesSellout).where(FactSalesSellout.tenant_id == world.tenant)).one()
    assert (sale.product_id, float(sale.units), float(sale.revenue)) == (world.p1, 7, 70)
    assert job.staged_metadata == loaded_summary
    world.undo(done["fill_id"])
    assert _changed(before, _all_rows(world.db)) == set()


def test_distributor_rows_that_were_ignored_replaced_or_would_overwrite_stock_are_left_out(world: World) -> None:
    one, two, three = (world.code(f"MODEL{n}") for n in ("ONE", "TWO", "THREE"))
    _dsi(
        world,
        {"raw_product_token": one, "quantity_sold": 3, "diagnostic_codes": ["steward_ignored_line:ignore_no_catalogue"]},
        {"raw_product_token": two, "quantity_sold": 5},
        {"raw_product_token": world.code("PNTHREE"), "snapshot_date": WEEK, "stock_on_hand": 11, "product": world.p3},
        {"raw_product_token": three, "snapshot_date": WEEK, "stock_on_hand": 2},
    )
    _dsi(world, {"raw_product_token": two, "quantity_sold": 6, "product": world.p2}, created=T0 + timedelta(days=1))
    out = world.listed(DSI)
    assert out["codes"] == []
    assert {x["reason"]: x["rows"] for x in out["left_out"]} == {base.IGNORED: 1, base.REPLACED: 1, base.HELD: 1}


def test_a_distributor_stock_row_is_filled_and_undone(world: World) -> None:
    _dsi(world, {"raw_product_token": world.code("MODELONE"), "snapshot_date": WEEK, "stock_on_hand": 6})
    before = _all_rows(world.db)
    done = world.fill(DSI)
    stock = world.db.scalars(select(FactInventoryDistributor).where(FactInventoryDistributor.tenant_id == world.tenant)).one()
    assert (stock.product_id, float(stock.on_hand_units), done["facts_added"]) == (world.p1, 6, 1)
    world.undo(done["fill_id"])
    assert _changed(before, _all_rows(world.db)) == set()


# ------------------------------------------------------------------ line-ups


def test_a_line_up_row_in_use_is_filled_and_undone(world: World) -> None:
    job = world.job("current_lineup")
    use = CommercialLineupCase(import_job_id=job.id, inferred_period_start=WEEK)
    old = CommercialLineupCase(import_job_id=job.id, inferred_period_start=WEEK, commercial_status="superseded")
    world.db.add_all([use, old])
    world.db.flush()
    part = world.code("PNONE")
    for case in (use, old):
        world.db.add(CommercialLineupLine(case_id=case.id, part_number_raw=part, quantity_units=36, diagnostic_codes=["unresolved_product"]))
    world.db.flush()
    before = _all_rows(world.db)
    out = world.listed(LINE_UPS)
    assert (out["open_rows"], out["rows"], out["units"]) == (1, 1, 36)
    assert [(x["reason"], x["rows"]) for x in out["left_out"]] == [(base.REPLACED, 1)]
    done = world.fill(LINE_UPS)
    world.db.expire_all()
    line = world.db.scalars(select(CommercialLineupLine).where(CommercialLineupLine.case_id == use.id)).one()
    assert (line.product_id, line.diagnostic_codes) == (world.p1, None)
    world.undo(done["fill_id"])
    assert _changed(before, _all_rows(world.db)) == set()


# ------------------------------------------------------------------ record


def test_the_step_is_recorded_with_who_and_which_codes(world: World) -> None:
    one = world.code("MODELONE")
    world.cst((one, 5, 20, None))
    done = world.fill(CST)
    event = world.db.get(StewardAuditEvent, done["fill_id"])
    assert (event.action, event.importer, event.actor, event.tenant_id) == (base.FILL, CST, "Some Steward", world.tenant)
    assert [(c["code"], c["product_id"], c["rows"]) for c in event.payload_json["codes"]] == [(one, world.p1, 1)]
    assert CST_PRODUCT_ENTITY == "cst_product_token"


def test_the_audit_list_leaves_out_the_rows_kept_for_the_undo(world: World) -> None:
    world.cst((world.code("MODELONE"), 5, 20, None))
    world.fill(CST)
    payload = StewardAuditEvent.payload_json
    stored, shown = world.db.execute(
        select(payload, payload.op("-")(base.IMAGES)).where(StewardAuditEvent.tenant_id == world.tenant)
    ).one()
    assert base.IMAGES in stored and set(shown) == set(stored) - {base.IMAGES}


def test_a_file_that_gave_way_to_a_filled_row_comes_in_when_the_step_is_undone(world: World) -> None:
    one = world.code("MODELONE")
    world.cst((one, 8, 30, None), created=T0 + timedelta(days=1))
    done = world.fill(CST)
    world.cst((one, 5, 20, world.p1), created=T0)
    assert world.figures() == {(world.p1, WEEK): (8, 30)}
    world.undo(done["fill_id"])
    assert world.figures() == {(world.p1, WEEK): (5, 20)}
    position = world.db.execute(
        text("select reported_on_hand from customer_stock_position where tenant_id = :t"), {"t": world.tenant}
    ).all()
    assert [float(p[0]) for p in position] == [20.0]
