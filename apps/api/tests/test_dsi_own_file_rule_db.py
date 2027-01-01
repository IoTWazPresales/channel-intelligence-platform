"""A sale counts once when it arrives in a distributor's own file and in a combined file (Warren, 31 Dec 2026).

For the period of an own file, and the products in it, the own file counts. The rows of a combined file
stop counting and are kept. Every load goes through the real load step; cip_test only, one rolled-back
transaction per test.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, func, insert, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.sync_url import sqlalchemy_sync_engine_url
from app.models.dimensions import DimCustomer, DimDistributor, DimProduct
from app.models.import_distributor_si import ImportDistributorSiStagingLine as Line
from app.models.ingestion import ImportJob, SourceDefinition
from app.services.imports.distributor_sales_inventory import OPEN_CHANNEL_CUSTOMER_CODE, upsert_dsi_facts_for_staging_job
from app.services.imports.import_job_bulk_delete import bulk_delete_import_jobs

T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)
D0 = date(2026, 3, 2)


class World:
    """Two distributors, 60 products and 40 customers of our own, and loads on them."""

    def __init__(self, db: Session) -> None:
        self.db = db
        # One tenant per test: the product list of a tenant is kept in memory between loads.
        self.tenant = f"own-file-{uuid.uuid4().hex[:12]}"
        db.execute(text("INSERT INTO tenant (id, name) VALUES (:t, :t)"), {"t": self.tenant})
        self.source = db.scalar(select(SourceDefinition.id).order_by(SourceDefinition.id).limit(1))
        self.dist = [self._add(DimDistributor(code=f"OFR-D{i}", name=f"Own File Dist {i}", tenant_id=self.tenant)) for i in range(2)]
        self.products = [self._add(DimProduct(sku=f"OFR-P{i}", name=f"OFR P{i}", tenant_id=self.tenant)) for i in range(60)]
        self.customers = [self._add(DimCustomer(code=f"OFR-C{i}", name=f"OFR C{i}", tenant_id=self.tenant)) for i in range(40)]
        self.loads = 0

    def _add(self, row) -> int:
        self.db.add(row)
        self.db.flush()
        return int(row.id)

    def open_channel(self) -> int:
        found = self.db.scalar(select(DimCustomer.id).where(DimCustomer.code == OPEN_CHANNEL_CUSTOMER_CODE))
        return int(found) if found else self._add(DimCustomer(code=OPEN_CHANNEL_CUSTOMER_CODE, name="Open Channel", tenant_id=self.tenant))

    def sale(self, product: int, day: int, units: float = 1, invoice: str | None = None, customer: int = 0, dist: int = 0, **more) -> dict:
        return {
            "resolved_distributor_id": self.dist[dist], "resolved_product_id": self.products[product],
            "resolved_customer_id": self.customers[customer] if customer >= 0 else self.open_channel(),
            "transaction_date": D0 + timedelta(days=day), "quantity_sold": units, "invoice_no": invoice,
            "raw_row_payload": {"Qty": units}, **more,
        }

    def job(self, lines: list[dict], name: str = "file.xlsx", **job_fields) -> ImportJob:
        self.loads += 1
        job = ImportJob(tenant_id=self.tenant, source_id=self.source, template_slug="distributor_inventory", import_mode="apply",
                        status="pending", stage="validated", file_name=name, staged_metadata={},
                        created_at=T0 + timedelta(days=self.loads), **job_fields)
        self.db.add(job)
        self.db.flush()
        base = {"import_job_id": job.id, "resolution_status": "ready_sellout", "apply_status": "pending", "severity": "info"}
        columns = {k for ln in lines for k in ln}
        self.db.execute(insert(Line), [{**base, **dict.fromkeys(columns), **ln, "source_row_number": i} for i, ln in enumerate(lines, 1)])
        return job

    def apply(self, job: ImportJob) -> None:
        *_counts, errors = upsert_dsi_facts_for_staging_job(self.db, job)
        assert errors == []
        job.stage, job.status = "loaded", "completed"
        self.db.flush()
        self.db.expire_all()

    def load(self, lines: list[dict], name: str = "file.xlsx") -> ImportJob:
        job = self.job(lines, name)
        self.apply(job)
        return job

    def delete(self, job: ImportJob) -> dict:
        out = bulk_delete_import_jobs(self.db, [int(job.id)], delete_semantic_artifacts=False)
        self.db.flush()
        self.db.expire_all()
        return out

    def units(self, *, dist: int = 0, product: int | None = None, returns: bool = False) -> float:
        table, col = ("fact_returns", "return_quantity") if returns else ("fact_sales_sellout", "units")
        where = "distributor_id = :d" + (" AND product_id = :p" if product is not None else "")
        args = {"d": self.dist[dist], **({"p": self.products[product]} if product is not None else {})}
        return float(self.db.scalar(text(f"SELECT coalesce(sum({col}), 0) FROM {table} WHERE {where}"), args))

    def state(self) -> tuple:
        """Everything that is stored, without the moments it was written."""
        def rows(sql: str) -> list:
            return sorted(str(tuple(r)) for r in self.db.execute(text(sql), {"d": self.dist}))
        return (
            rows("SELECT source_key, units, revenue, source_import_job_id FROM fact_sales_sellout WHERE distributor_id = ANY(:d)"),
            rows("SELECT source_key, return_quantity, import_job_id FROM fact_returns WHERE distributor_id = ANY(:d)"),
            rows("SELECT fact_table, source_key, previous_import_job_id, superseded_by_import_job_id "
                 "FROM fact_distributor_line_superseded WHERE distributor_id = ANY(:d)"),
        )

    def kept(self) -> float:
        return float(self.db.scalar(text(
            "SELECT coalesce(sum(coalesce((row_json->>'units')::numeric, (row_json->>'return_quantity')::numeric)), 0) "
            "FROM fact_distributor_line_superseded WHERE distributor_id = ANY(:d)"), {"d": self.dist}))


@pytest.fixture
def w():
    engine = create_engine(sqlalchemy_sync_engine_url(get_settings().database_url_sync))
    with engine.connect() as conn:
        if conn.execute(text("select current_database()")).scalar() != "cip_test":
            pytest.skip("cip_test only")
        conn.rollback()
        outer = conn.begin()
        db = Session(bind=conn, join_transaction_mode="create_savepoint")
        try:
            yield World(db)
        finally:
            db.close()
            outer.rollback()
    engine.dispose()


def _own(w: World, days: range, products: range, per_day: int = 3) -> list[dict]:
    """An own file: every product on every day, with invoice numbers, and a return now and then."""
    out = []
    for day in days:
        for p in products:
            for k in range(per_day):
                units = -1 if (day + p + k) % 17 == 0 else 1 + (p + k) % 3
                out.append(w.sale(p, day, units, f"INV{day}-{p}-{k}", customer=(p + k) % 40))
    return out


def _combined(w: World, own: list[dict]) -> list[dict]:
    """The same sales as a combined file brings them: without an invoice number."""
    return [{**ln, "invoice_no": None, "raw_row_payload": {"Qty": ln["quantity_sold"], "DISTI": "x"}} for ln in own]


def _sum(lines: list[dict], sign: int = 1) -> float:
    return float(sum(abs(ln["quantity_sold"]) for ln in lines if ln["quantity_sold"] * sign > 0))


@pytest.mark.parametrize("own_first", [False, True])
def test_a_sale_in_both_files_counts_once_in_both_orders(w: World, own_first: bool) -> None:
    own = _own(w, range(0, 28), range(0, 40))
    only_combined = [w.sale(p, d, 2, customer=p % 40) for d in range(0, 28) for p in range(50, 60)]
    after_the_period = [w.sale(1, d, 5, customer=3) for d in range(28, 40)]
    combined = _combined(w, own) + only_combined + after_the_period
    assert len(own) + len(combined) > 6000
    first, second = (own, combined) if own_first else (combined, own)
    w.load(first)
    w.load(second)
    assert w.units() == _sum(own) + _sum(only_combined) + _sum(after_the_period)
    assert w.units(returns=True) == _sum(own, -1)
    assert w.kept() == _sum(own) + _sum(own, -1)


def test_the_order_of_loading_gives_the_same_stored_rows(w: World) -> None:
    own, combined = [w.sale(0, 1, 4, "A1"), w.sale(1, 5, 2, "A2")], [w.sale(0, 3, 4), w.sale(2, 3, 7), w.sale(1, 9, 1)]
    w.load(own)
    w.load(combined)
    one = (w.units(), w.kept())
    w.load([w.sale(0, 3, 4, dist=1), w.sale(2, 3, 7, dist=1), w.sale(1, 9, 1, dist=1)])
    w.load([w.sale(0, 1, 4, "A1", dist=1), w.sale(1, 5, 2, "A2", dist=1)])
    assert one == (14.0, 4.0)
    assert (w.units(dist=1), w.kept()) == (14.0, 8.0)


def test_a_gap_between_two_own_files_is_not_covered(w: World) -> None:
    combined = [w.sale(0, d, 1) for d in range(0, 30)]
    w.load(combined)
    w.load([w.sale(0, 0, 1, "A"), w.sale(0, 9, 1, "B")])
    w.load([w.sale(0, 20, 1, "C"), w.sale(0, 29, 1, "D")])
    assert w.units() == 4 + 10  # the four own sales and days 10 to 19


def test_a_product_the_own_file_of_that_period_does_not_hold_keeps_its_combined_rows(w: World) -> None:
    """A file with consumer products only says nothing about business products, also when a later own file holds them."""
    w.load([w.sale(0, 5, 3), w.sale(30, 5, 8), w.sale(30, 45, 6)])
    w.load([w.sale(0, 0, 1, "A"), w.sale(0, 20, 1, "B")])
    w.load([w.sale(0, 40, 1, "C"), w.sale(30, 50, 1, "D")])
    assert w.units(product=0) == 3
    assert w.units(product=30) == 8 + 1


def test_loading_or_applying_the_same_file_again_changes_nothing(w: World) -> None:
    own = _own(w, range(0, 7), range(0, 20))
    combined = _combined(w, own) + [w.sale(50, 2, 9)]
    c = w.load(combined)
    o = w.load(own)
    before = w.state()
    w.apply(c)
    assert w.state() == before
    w.apply(o)
    assert w.state() == before
    totals = (w.units(), w.units(returns=True), w.kept())
    w.load(combined)
    w.load(own)
    assert (w.units(), w.units(returns=True), w.kept()) == totals


def test_deleting_the_own_file_brings_the_combined_rows_back(w: World) -> None:
    own = _own(w, range(0, 14), range(0, 30))
    w.load(_combined(w, own))
    before = w.state()
    o = w.load(own)
    assert w.state() != before
    w.delete(o)
    assert w.state() == before


def test_deleting_one_of_two_own_files_keeps_what_the_other_covers(w: World) -> None:
    w.load([w.sale(0, d, 1) for d in range(0, 20)])
    w.load([w.sale(0, 0, 1, "A"), w.sale(0, 9, 1, "B")])
    newer = w.load([w.sale(0, 5, 1, "C"), w.sale(0, 14, 1, "D")])
    assert w.units() == 4 + 5
    w.delete(newer)
    assert w.units() == 2 + 10


def test_deleting_the_combined_file_leaves_the_own_file_and_no_kept_rows(w: World) -> None:
    own = [w.sale(0, 0, 2, "A"), w.sale(0, 9, 1, "B")]
    earlier = w.load([w.sale(0, 4, 5)])
    c = w.load([w.sale(0, 4, 7), w.sale(0, 5, 1)])
    o = w.load(own)
    assert (w.units(), w.kept() >= 8) == (3.0, True)
    w.delete(c)
    assert w.units() == 3
    w.delete(o)
    assert w.units() == 5  # the earlier combined file's figure, as before the deleted one
    w.delete(earlier)
    assert (w.units(), w.kept()) == (0.0, 0.0)


def test_two_own_files_in_one_upload_each_count_for_their_own_distributor(w: World) -> None:
    w.load([w.sale(0, 5, 1), w.sale(0, 25, 1), w.sale(0, 5, 1, dist=1), w.sale(0, 25, 1, dist=1)])
    w.load([w.sale(0, 0, 1, "A"), w.sale(0, 10, 1, "B"), w.sale(0, 20, 1, "A", dist=1), w.sale(0, 30, 1, "B", dist=1)])
    assert (w.units(dist=0), w.units(dist=1)) == (3.0, 3.0)
    left = w.db.execute(text("SELECT distributor_id, transaction_date FROM fact_sales_sellout "
                             "WHERE distributor_id = ANY(:d) AND invoice_no = ''"), {"d": w.dist}).all()
    assert sorted(left) == sorted([(w.dist[0], D0 + timedelta(days=25)), (w.dist[1], D0 + timedelta(days=5))])


@pytest.mark.parametrize("named_first", [False, True])
def test_an_own_file_without_customer_names_gives_way_to_one_with_names(w: World, named_first: bool) -> None:
    no_names = [w.sale(p, d, 2, customer=-1) for p in range(0, 10) for d in range(0, 20)]
    combined = [w.sale(p, d, 2, customer=p) for p in range(0, 5) for d in (0, 9)]
    for lines in ((combined, no_names) if named_first else (no_names, combined)):
        w.load(lines)
    # 5 products over days 0 to 9 give way: 50 of the 200 rows.
    assert w.units() == 150 * 2 + _sum(combined)


def test_identical_rows_without_an_invoice_number_add_up(w: World) -> None:
    """202 rows of -1 are 202 returned units; with an invoice number a repeated row counts once (D-0091)."""
    rows = [w.sale(0, 3, -1) for _ in range(202)] + [w.sale(1, 3, 2) for _ in range(30)]
    job = w.load(rows)
    assert (w.units(returns=True), w.units()) == (202.0, 60.0)
    before = w.state()
    w.apply(job)
    assert w.state() == before
    w.load(rows)
    assert (w.units(returns=True), w.units()) == (202.0, 60.0)
    w.load([w.sale(2, 3, 2, "SAME") for _ in range(3)])
    assert w.units(product=2) == 2


def test_the_same_rows_in_two_files_of_one_upload_count_once(w: World) -> None:
    rows = [w.sale(0, 3, 1) for _ in range(4)]
    upload = [{**ln, "raw_row_payload": {"Qty": 1, "_dsi_source_file": f}} for f in ("a.xlsx", "b.xlsx") for ln in rows]
    w.load(upload)
    assert w.units() == 4


def test_an_invoice_number_read_as_a_decimal_is_the_same_invoice(w: World) -> None:
    """A weekly and a yearly own file hold the same line; one reader gives 1394913 and the other 1394913.0."""
    w.load([w.sale(0, 3, 2, "1394913")])
    w.load([w.sale(0, 3, 2, "1394913.0")])
    assert w.units() == 2


def _stock(w: World, job: ImportJob | None = None) -> dict[int, float]:
    return {w.products.index(p): float(u) for p, u in w.db.execute(
        text("SELECT product_id, on_hand_units FROM fact_inventory_distributor WHERE distributor_id = :d"), {"d": w.dist[0]})}


def test_two_stock_lines_of_one_product_add_up_and_an_identical_line_counts_once(w: World) -> None:
    def line(product: int, soh: float, **raw) -> dict:
        return {"resolved_distributor_id": w.dist[0], "resolved_product_id": w.products[product], "snapshot_date": D0,
                "stock_on_hand": soh, "raw_row_payload": {"SOH": soh, **raw}, "raw_product_token": raw.get("Model")}
    rows = [line(0, 40, Model="M"), line(0, 7, Model="M-FIRESALE"), line(1, 5, Model="N"), line(1, 5, Model="N"), line(2, 0, Model="O")]
    first = w.load(rows)
    assert _stock(w) == {0: 47.0, 1: 5.0, 2: 0.0}
    w.apply(first)
    assert _stock(w) == {0: 47.0, 1: 5.0, 2: 0.0}
    newer = w.load([line(0, 3, Model="M")])
    assert _stock(w)[0] == 3.0
    w.delete(newer)
    assert _stock(w)[0] == 47.0


def test_stock_repeated_on_every_sale_row_is_one_stock_figure(w: World) -> None:
    w.load([w.sale(0, 0, 1, f"I{k}", customer=k, snapshot_date=D0, stock_on_hand=25) for k in range(4)])
    assert _stock(w) == {0: 25.0}


def test_a_steward_sees_what_stopped_counting_and_for_which_file(w: World) -> None:
    c = w.load([w.sale(0, 5, 3), w.sale(0, 6, -1), w.sale(9, 6, 1)], "combined.xlsx")
    o = w.load([w.sale(0, 0, 1, "A"), w.sale(0, 9, 1, "B")], "own.xlsx")
    from app.services.imports.dsi_own_file_rule import job_file_kinds

    mine = job_file_kinds(w.db, c)["distributors"][0]
    assert (mine["kind"], mine["suggested"]) == ("combined", "combined")
    assert [(g["file_name"], g["rows"], g["units"], g["return_units"]) for g in mine["gave_way_to"]] == [("own.xlsx", 2, 3.0, 1.0)]
    other = job_file_kinds(w.db, o)["distributors"][0]
    assert other["kind"] == "own"
    assert [(g["file_name"], g["rows"]) for g in other["took_over_from"]] == [("combined.xlsx", 2)]


def test_changing_the_kind_of_a_loaded_file_shows_first_and_can_be_taken_back(w: World) -> None:
    c = w.load([w.sale(0, d, 2) for d in range(10)], "combined.xlsx")
    o = w.load([w.sale(0, 0, 1, "A"), w.sale(0, 9, 1, "B")], "own.xlsx")
    with_rule = w.state()
    assert w.units() == 2
    from app.services.imports.dsi_own_file_rule import preview_kinds, set_kinds

    seen = preview_kinds(w.db, o, {w.dist[0]: "combined"})[0]
    assert (seen["rows_back"], seen["units_back"], seen["rows_stop"]) == (10, 20.0, 0)
    assert w.state() == with_rule
    set_kinds(w.db, o, {w.dist[0]: "combined"}, user="steward@example.com")
    assert w.units() == 22
    # Turned round: the other file is the own file now.
    set_kinds(w.db, c, {w.dist[0]: "own"}, user="steward@example.com")
    assert w.units() == 20
    set_kinds(w.db, c, {w.dist[0]: "combined"}, user="steward@example.com")
    set_kinds(w.db, o, {w.dist[0]: "own"}, user="steward@example.com")
    assert w.state() == with_rule


def test_a_file_that_is_not_loaded_yet_shows_what_it_will_change(w: World) -> None:
    w.load([w.sale(0, d, 2) for d in range(10)] + [w.sale(5, 3, 1)], "combined.xlsx")
    job = w.job([w.sale(0, 2, 1, "A"), w.sale(0, 6, 1, "B")], "own.xlsx")
    from app.services.imports.dsi_own_file_rule import job_file_kinds, preview_kinds

    assert job_file_kinds(w.db, job)["distributors"][0]["suggested"] == "own"
    seen = preview_kinds(w.db, job, {})[0]
    assert (seen["rows_stop"], seen["units_stop"]) == (5, 10.0)
    assert preview_kinds(w.db, job, {w.dist[0]: "combined"})[0]["rows_stop"] == 0
    own = w.load([w.sale(0, 2, 1, "A"), w.sale(0, 6, 1, "B")], "own.xlsx")
    late = w.job([w.sale(0, d, 2, customer=2) for d in range(10)], "combined2.xlsx")
    seen = preview_kinds(w.db, late, {})[0]
    assert (seen["own_rows_not_counted"], seen["own_units_not_counted"]) == (5, 10.0)
    assert own.id != late.id


def test_jobs_loaded_before_the_rule_wait_for_their_kind(w: World) -> None:
    """A deploy changes no figure: a loaded job without a stored kind neither gives way nor takes over."""
    old = w.load([w.sale(0, 5, 3)], "combined.xlsx")
    old.staged_metadata = {k: v for k, v in old.staged_metadata.items() if k != "dsi_file_kinds"}
    w.db.flush()
    w.load([w.sale(0, 0, 1, "A"), w.sale(0, 9, 1, "B")], "own.xlsx")
    assert w.units() == 5
    from app.services.imports.dsi_own_file_rule import set_kinds

    set_kinds(w.db, old, {w.dist[0]: "combined"}, user=None)
    assert w.units() == 2


def test_a_customer_merged_while_the_row_was_aside_gets_the_row_back(w: World) -> None:
    w.load([w.sale(0, 5, 3, customer=1)])
    o = w.load([w.sale(0, 0, 1, "A"), w.sale(0, 9, 1, "B")])
    w.db.execute(text("UPDATE dim_customer SET merged_into_customer_id = :k WHERE id = :l"), {"k": w.customers[2], "l": w.customers[1]})
    w.delete(o)
    assert w.db.execute(text("SELECT customer_id, units::float FROM fact_sales_sellout WHERE distributor_id = :d"),
                        {"d": w.dist[0]}).all() == [(w.customers[2], 3.0)]


def test_two_distributors_are_never_mixed(w: World) -> None:
    w.load([w.sale(0, 5, 3), w.sale(0, 5, 3, dist=1)])
    w.load([w.sale(0, 0, 1, "A"), w.sale(0, 9, 1, "B")])
    assert (w.units(dist=0), w.units(dist=1)) == (2.0, 3.0)
    assert Counter(w.db.scalars(select(Line.apply_status).where(Line.resolved_distributor_id == w.dist[0]))) == {"sellout": 3}
    assert w.db.scalar(select(func.count()).select_from(ImportJob).where(ImportJob.tenant_id == w.tenant)) == 2


@pytest.mark.parametrize("own_first", [False, True])
def test_a_sale_with_the_same_key_in_both_files_keeps_both_figures_apart(w: World, own_first: bool) -> None:
    """An own file with a blank invoice number here and there: the combined row never overwrites it."""
    own = [w.sale(0, 0, 1, "A"), w.sale(0, 5, 4), w.sale(0, 6, -2), w.sale(0, 9, 1, "B")]
    combined = [w.sale(0, 5, 7), w.sale(0, 6, -3)]
    jobs = {}
    for name in ("own", "combined") if own_first else ("combined", "own"):
        jobs[name] = w.load(own if name == "own" else combined)
    assert (w.units(), w.units(returns=True), w.kept()) == (6.0, 2.0, 10.0)
    both = w.state()
    for name in ("combined", "own"):
        w.apply(jobs[name])
        assert w.state() == both
    w.delete(jobs["own"])
    assert (w.units(), w.units(returns=True), w.kept()) == (7.0, 3.0, 0.0)


def test_deleting_the_combined_file_with_the_same_key_leaves_the_own_figure(w: World) -> None:
    w.load([w.sale(0, 0, 1, "A"), w.sale(0, 5, 4), w.sale(0, 9, 1, "B")])
    c = w.load([w.sale(0, 5, 7)])
    w.delete(c)
    assert (w.units(), w.kept()) == (6.0, 0.0)


def test_a_newer_combined_file_replaces_the_figure_of_an_older_one_that_gave_way(w: World) -> None:
    w.load([w.sale(0, 5, 7)])
    w.load([w.sale(0, 0, 1, "A"), w.sale(0, 9, 1, "B")])
    newer = w.load([w.sale(0, 5, 8)])
    own = w.db.scalar(text("SELECT max(source_import_job_id) FROM fact_sales_sellout WHERE distributor_id = :d"), {"d": w.dist[0]})
    w.delete(w.db.get(ImportJob, own))
    assert w.units() == 8
    w.delete(newer)
    assert w.units() == 7


def test_filling_a_product_later_follows_the_rule_and_can_be_undone(w: World) -> None:
    """A combined row without a product gets one: it gives way like the others, and the undo takes it out again."""
    from app.models.dimensions import DimProduct as P
    from app.services.imports.stored_row_fill import base

    c = w.load([w.sale(0, 5, 3), {**w.sale(1, 5, 4), "resolved_product_id": None, "raw_product_token": "NEWCODE1",
                                 "raw_distributor_token": "Own File Dist 0", "raw_customer_dealer_token": "OFR C0",
                                 "mapped_canonical": {"product_identifier": "NEWCODE1"}}])
    w.load([w.sale(0, 0, 1, "A"), w.sale(1, 2, 1, "B"), w.sale(0, 9, 1, "C")])
    assert (w.units(), w.kept()) == (3.0, 3.0)
    w.db.get(P, w.products[1]).part_number = "NEWCODE1"
    w.db.get(P, w.products[1]).sku = "NEWCODE1"
    w.db.flush()
    before = w.state()
    seen = base.preview(w.db, "distributor_sales", w.tenant)
    assert [(x["code"], x["rows"], x["units"]) for x in seen["codes"]] == [("NEWCODE1", 1, 4.0)]
    done = base.fill(w.db, "distributor_sales", [{"key": x["key"], "stamp": x["stamp"]} for x in seen["codes"]], tenant_id=w.tenant, user=None)
    assert (w.units(), w.kept()) == (3.0, 7.0)
    base.undo(w.db, done["fill_id"], tenant_id=w.tenant, user=None)
    assert w.state() == before
    assert c.id


# ---------------------------------------------------------------------- found by the independent review


def _in(lines: list[dict], name: str) -> list[dict]:
    return [{**ln, "raw_row_payload": {**ln["raw_row_payload"], "_dsi_source_file": name}} for ln in lines]


def test_a_gap_between_two_own_files_of_one_upload_is_not_covered(w: World) -> None:
    w.load([w.sale(0, 2, 1), w.sale(0, 40, 5), w.sale(0, 70, 1)])
    w.load(_in([w.sale(0, 0, 1, "A"), w.sale(0, 10, 1, "B")], "january.xlsx") + _in([w.sale(0, 60, 1, "C"), w.sale(0, 80, 1, "D")], "march.xlsx"))
    assert (w.units(), w.kept()) == (4.0 + 5.0, 2.0)


def test_rows_of_an_own_file_that_are_left_out_do_not_push_out_combined_rows(w: World) -> None:
    left_out = {"resolution_status": "staged_only", "resolved_customer_id": None}
    w.load([w.sale(0, 2, 7), w.sale(1, 2, 3), w.sale(1, 30, 4)])
    w.load([w.sale(1, 1, 3, "A"), w.sale(1, 3, 1, "B"),
            {**w.sale(0, 2, 7, "C"), **left_out}, {**w.sale(1, 40, 1, "D"), **left_out}])
    assert (w.units(product=0), w.units(product=1), w.kept()) == (7.0, 4.0 + 4.0, 3.0)


def test_a_suggested_kind_follows_the_content_and_a_chosen_kind_stays(w: World) -> None:
    from app.services.imports import dsi_own_file_rule as rule

    job = w.load([w.sale(0, 1, 2)])
    assert rule.kinds_of(w.db, job) == {w.dist[0]: rule.COMBINED}
    w.db.execute(text("UPDATE import_distributor_si_staging_line SET resolved_customer_id = :c WHERE import_job_id = :j"), {"c": w.open_channel(), "j": job.id})
    w.db.expire_all()
    rule.keep_suggested_kinds(w.db, job)
    assert rule.kinds_of(w.db, job) == {w.dist[0]: rule.NO_CUSTOMER_NAMES}
    rule.set_kinds(w.db, job, {w.dist[0]: rule.OWN}, user="someone")
    rule.keep_suggested_kinds(w.db, job)
    assert rule.kinds_of(w.db, job) == {w.dist[0]: rule.OWN}


def test_merging_two_distributors_applies_the_rule(w: World, monkeypatch) -> None:
    from app.services import distributor_full_merge as merge
    from app.services.imports import dsi_follow_up

    started: list = []
    monkeypatch.setattr(dsi_follow_up, "recompute_after_change", lambda ids, *, tenant_id: started.append((set(ids), tenant_id)))
    monkeypatch.setattr(merge, "preview_distributor_full_merge", lambda *_a, **_k: {
        "survivor_id": w.dist[0], "loser_ids": [w.dist[1]], "loser_plans": []})

    def repoint(db, *, loser_id, keeper_id, **_k):
        for table, col in (("fact_sales_sellout", "distributor_id"), ("fact_returns", "distributor_id"),
                           ("import_distributor_si_staging_line", "resolved_distributor_id")):
            db.execute(text(f"UPDATE {table} SET {col} = :k WHERE {col} = :l"), {"k": keeper_id, "l": loser_id})
        return {}

    monkeypatch.setattr(merge, "repoint_distributor_footprint_full", repoint)
    w.load([w.sale(0, 0, 4, "A"), w.sale(0, 5, 2, "B")])
    w.load([w.sale(0, 2, 6, dist=1)])
    assert w.units() + w.units(dist=1) == 12.0
    merge.confirm_distributor_full_merge_sync(w.db, similarity_key="k", survivor_id=w.dist[0], audit_note="same company")
    assert (w.units(), w.kept()) == (6.0, 6.0)
    assert started == [({w.dist[0]}, w.tenant)]


def test_files_cannot_be_left_out_of_a_loaded_import(w: World) -> None:
    from app.services.imports.dsi_batch import set_dsi_file_exclusions_sync

    job = w.load([w.sale(0, 0, 4, "A")])
    with pytest.raises(ValueError, match="loaded already"):
        set_dsi_file_exclusions_sync(w.db, int(job.id), excluded_filenames=["a.xlsx"])
    assert w.db.scalar(select(func.count()).select_from(Line).where(Line.import_job_id == job.id)) == 1


def test_an_upload_with_two_kinds_of_file_for_one_distributor_is_pointed_out(w: World) -> None:
    from app.services.imports.dsi_own_file_rule import job_file_kinds

    job = w.job(_in([w.sale(0, 0, 4, "A")], "own.xlsx") + _in([w.sale(0, 0, 4), w.sale(1, 0, 1, dist=1)], "all.xlsx"))
    assert {d["distributor_id"]: d["files_of_two_kinds"] for d in job_file_kinds(w.db, job)["distributors"]} == {w.dist[0]: True, w.dist[1]: False}


def test_stock_of_two_files_in_one_upload_and_stock_beside_sales_do_not_add_up() -> None:
    from types import SimpleNamespace

    from app.services.imports.dsi_line_supersede import stock_on_hand

    def line(i: int, soh: float, file: str | None = None, sold: float = 0, token: str = "P"):
        return SimpleNamespace(id=i, stock_on_hand=soh, quantity_sold=sold, raw_product_token=token,
                               raw_row_payload={"n": i, **({"_dsi_source_file": file} if file else {})}, mapped_canonical={})

    assert stock_on_hand([line(1, 10, "a"), line(2, 4, "b"), line(3, 5, "b")]) == 9.0
    assert stock_on_hand([line(1, 10, sold=1), line(2, 8, sold=1)]) == 8.0
    assert stock_on_hand([line(1, 10, sold=1), line(2, 8, sold=1, token="Q")]) == 18.0
