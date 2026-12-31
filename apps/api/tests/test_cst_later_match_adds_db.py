"""A code matched after an apply adds to the figure its file already loaded; it never replaces it.

Seen on job 1723: two codes of one file are the same product, customer and week. One was matched and
applied first, the other later, and the second apply replaced the first figure. The figure of a key
is the sum of all its loaded lines, whatever the order in which the codes were matched.

One rolled-back transaction; cip_test only.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from itertools import permutations

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.sync_url import sqlalchemy_sync_engine_url
from app.models.dimensions import DimCustomer, DimProduct
from app.models.fact_customer_sellthrough import FactCustomerSellthrough as Fact
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine as Line
from app.models.ingestion import ImportJob, SourceDefinition
from app.services.imports.customer_sell_through_apply import apply_customer_sellthrough_staging

TENANT = "cst_later_match"
WEEK = date(2025, 3, 10)
T0 = datetime(2026, 8, 1, tzinfo=timezone.utc)
FIGS = ("units_sold", "reported_soh", "in_transit_units", "on_order_units")


@pytest.fixture
def session():
    engine = create_engine(sqlalchemy_sync_engine_url(get_settings().database_url_sync))
    with engine.connect() as conn:
        if conn.execute(text("select current_database()")).scalar() != "cip_test":
            pytest.skip("cip_test only")
        conn.rollback()
        outer = conn.begin()
        db = Session(bind=conn, join_transaction_mode="create_savepoint")
        try:
            yield db
        finally:
            db.close()
            outer.rollback()
    engine.dispose()


def _ids(db: Session) -> tuple[int, int, list[int]]:
    source = db.scalar(select(SourceDefinition.id).order_by(SourceDefinition.id).limit(1))
    customer = db.scalar(select(DimCustomer.id).order_by(DimCustomer.id).limit(1))
    products = list(db.scalars(select(DimProduct.id).order_by(DimProduct.id).limit(2)).all())
    if source is None or customer is None or len(products) < 2:
        pytest.skip("cip_test needs a source, a customer and two products")
    return int(source), int(customer), [int(p) for p in products]


def _job(db: Session, *rows: dict, created: datetime = T0) -> tuple[int, list[Line]]:
    """A job with one held (unmatched) line per row; ``product`` is what a match will give it."""
    source, customer, _ = _ids(db)
    job = ImportJob(
        tenant_id=TENANT, source_id=source, template_slug="customer_sell_through", import_mode="validate",
        status="completed", stage="validated", file_name="week.csv", created_at=created, staged_metadata={},
    )
    db.add(job)
    db.flush()
    lines = []
    for n, row in enumerate(rows, start=1):
        num = {k: (Decimal(str(row[k])) if row.get(k) is not None else None) for k in FIGS}
        line = Line(
            import_job_id=job.id, source_row_number=row.get("row", n),
            raw_row_payload={"Code": row["code"], "Site": row.get("site"), **{k: row.get(k) for k in FIGS}},
            raw_product_token=row["code"], resolved_customer_id=customer, period_start_date=row.get("start", WEEK),
            period_type="monthly" if row.get("grain") == "month" else "weekly", period_grain=row.get("grain", "week"),
            site_label=row.get("site"), unit_sell_price=row.get("price"), vat_basis="ex_vat",
            resolution_status="unresolved", **num,
        )
        db.add(line)
        lines.append(line)
    db.flush()
    return int(job.id), lines


def _match(db: Session, line: Line, product: int) -> None:
    line.resolved_product_id = product
    line.resolution_status = "resolved"
    db.flush()


def _apply(db: Session, job_id: int, **kw):
    out = apply_customer_sellthrough_staging(db, job_id, recompute_stock_gap=False, **kw)
    assert out.errors == []
    db.flush()
    db.expire_all()
    return out


def _facts(db: Session) -> list[tuple]:
    cols = (Fact.product_id, Fact.period_start_date, Fact.site_label, *[getattr(Fact, f) for f in FIGS], Fact.unit_sell_price)
    return [
        tuple(float(v) if isinstance(v, Decimal) else v for v in row)
        for row in db.execute(select(*cols).where(Fact.tenant_id == TENANT).order_by(Fact.source_key)).all()
    ]


def _totals(db: Session) -> tuple[float, float]:
    row = db.execute(
        select(func.coalesce(func.sum(Fact.units_sold), 0), func.coalesce(func.sum(Fact.reported_soh), 0))
        .where(Fact.tenant_id == TENANT)
    ).one()
    return float(row[0]), float(row[1])


ROWS = (
    {"code": "A", "units_sold": 48, "reported_soh": 150, "price": 10},
    {"code": "B", "units_sold": 7, "reported_soh": 20, "price": 11},
    {"code": "C", "units_sold": 5, "reported_soh": 20, "in_transit_units": 3, "price": 12},
)


def _run_in_order(db: Session, order, *, together: bool = False) -> list[tuple]:
    """The facts after matching ROWS' codes in ``order``; undone again."""
    nested = db.begin_nested()
    product = _ids(db)[2][0]
    job, lines = _job(db, *ROWS)
    for i in order:
        _match(db, lines[i], product)
        if not together:
            _apply(db, job)
    _apply(db, job)
    out = _facts(db)
    nested.rollback()
    db.expire_all()
    return out


def test_the_order_in_which_codes_are_matched_does_not_change_the_result(session: Session) -> None:
    together = _run_in_order(session, range(3), together=True)
    assert [r[3:5] for r in together] == [(60.0, 190.0)]
    for order in permutations(range(3)):
        assert _run_in_order(session, order) == together, order


def test_applying_again_changes_nothing(session: Session) -> None:
    product = _ids(session)[2][0]
    job, lines = _job(session, *ROWS)
    for line in lines[:2]:
        _match(session, line, product)
        _apply(session, job)
    before = _facts(session)
    again = _apply(session, job)
    assert again.applied == 0 and _facts(session) == before


def test_only_the_newly_matched_lines_are_counted_as_applied(session: Session) -> None:
    product = _ids(session)[2][0]
    job, lines = _job(session, *ROWS)
    _match(session, lines[0], product)
    assert _apply(session, job).applied == 1
    _match(session, lines[1], product)
    assert _apply(session, job).applied == 1
    assert lines[0].fact_sellthrough_row_id == lines[1].fact_sellthrough_row_id


def test_a_copy_of_a_loaded_row_counts_once_when_it_is_applied_later(session: Session) -> None:
    product = _ids(session)[2][0]
    job, lines = _job(session, ROWS[0], ROWS[0], ROWS[1])
    for line in lines:
        _match(session, line, product)
    for line in lines:
        _apply(session, job, only_line_ids={line.id})
    assert _totals(session) == (55.0, 170.0)
    assert sorted(str(line.apply_status) for line in lines) == ["applied", "applied", "duplicate"]


def test_chosen_lines_add_to_what_the_file_already_loaded(session: Session) -> None:
    product = _ids(session)[2][0]
    job, lines = _job(session, *ROWS)
    _match(session, lines[0], product)
    _apply(session, job)
    _match(session, lines[1], product)
    _match(session, lines[2], product)
    _apply(session, job, only_line_ids={lines[1].id})
    assert _totals(session) == (55.0, 170.0)
    assert lines[2].apply_status is None


def test_a_line_that_stays_without_a_product_does_not_count(session: Session) -> None:
    product = _ids(session)[2][0]
    job, lines = _job(session, *ROWS)
    for i in (0, 2):
        _match(session, lines[i], product)
        _apply(session, job)
    assert _totals(session) == (53.0, 170.0)


def test_a_newer_load_keeps_the_figure_it_set_and_only_that_figure(session: Session) -> None:
    """Units and stock apart: the newer file reported units only, so late stock still adds."""
    product = _ids(session)[2][0]
    job, lines = _job(session, ROWS[0], ROWS[1])
    _match(session, lines[0], product)
    _apply(session, job)
    newer, (new_line,) = _job(session, {"code": "A", "units_sold": 60}, created=T0 + timedelta(days=1))
    _match(session, new_line, product)
    _apply(session, newer)
    assert _totals(session) == (60.0, 150.0)

    _match(session, lines[1], product)
    _apply(session, job)
    assert _totals(session) == (60.0, 170.0)
    fact = session.scalar(select(Fact).where(Fact.tenant_id == TENANT))
    assert fact.figure_import_jobs == {"units_sold": newer, "reported_soh": job}
    assert fact.import_job_id == newer


def test_an_older_file_applied_after_a_newer_one_does_not_replace_it(session: Session) -> None:
    product = _ids(session)[2][0]
    job, (line,) = _job(session, ROWS[0])
    newer, (new_line,) = _job(
        session, {"code": "A", "units_sold": 60, "price": 9}, created=T0 + timedelta(days=1)
    )
    _match(session, new_line, product)
    _apply(session, newer)
    _match(session, line, product)
    _apply(session, job)
    ((_, _, _, units, soh, _, _, price),) = _facts(session)
    assert (units, soh, price) == (60.0, 150.0, 9.0)


@pytest.mark.parametrize("first_applied", [True, False])
def test_a_late_line_does_not_come_back_beside_a_newer_load_under_another_key(session: Session, first_applied: bool) -> None:
    """The newer file names its shop, so it is stored under another key and moved the older row aside."""
    product = _ids(session)[2][0]
    job, lines = _job(session, ROWS[0], ROWS[1])
    if first_applied:
        _match(session, lines[0], product)
        _apply(session, job)
    newer, (new_line,) = _job(
        session, {"code": "A", "units_sold": 60, "reported_soh": 99, "site": "Shop 1"}, created=T0 + timedelta(days=1)
    )
    _match(session, new_line, product)
    _apply(session, newer)
    assert _totals(session) == (60.0, 99.0)
    _match(session, lines[1], product)
    _apply(session, job)
    assert _totals(session) == (60.0, 99.0)
    assert lines[1].apply_status == "applied"
    assert _apply(session, job).applied == 0


def test_a_late_line_of_the_same_file_still_adds_after_an_older_load_gave_way(session: Session) -> None:
    product = _ids(session)[2][0]
    older, (old_line,) = _job(session, {"code": "A", "units_sold": 100, "reported_soh": 1})
    _match(session, old_line, product)
    _apply(session, older)
    job, lines = _job(session, ROWS[0], ROWS[1], created=T0 + timedelta(days=1))
    for line in lines:
        _match(session, line, product)
        _apply(session, job)
    assert _totals(session) == (55.0, 170.0)


@pytest.mark.parametrize("together", [True, False])
def test_the_span_of_a_file_does_not_depend_on_which_codes_are_matched(session: Session, together: bool) -> None:
    """An older month row gives way to a file that covers the month, also when its codes come one by one."""
    first, second = _ids(session)[2]
    older, (old_line,) = _job(session, {"code": "A", "units_sold": 100, "start": date(2025, 3, 1), "grain": "month"})
    _match(session, old_line, first)
    _apply(session, older)
    job, lines = _job(
        session,
        {"code": "A", "units_sold": 10, "start": date(2025, 3, 10)},
        {"code": "B", "units_sold": 1, "start": date(2025, 2, 24)},
        {"code": "B", "units_sold": 1, "start": date(2025, 3, 31)},
        created=T0 + timedelta(days=1),
    )
    for line, product in zip(lines, (first, second, second)):
        _match(session, line, product)
        if not together:
            _apply(session, job)
    _apply(session, job)
    assert _totals(session)[0] == 12.0


def test_the_recheck_adds_to_what_the_file_already_loaded(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """The route that applies only chosen lines: the preview shows the sum and the apply writes it."""
    from app.services.imports import cst_residual_recheck as recheck

    _, customer, products = _ids(session)
    job_id, lines = _job(session, *ROWS)
    _match(session, lines[0], products[0])
    _apply(session, job_id)
    job = session.get(ImportJob, job_id)
    job.stage, job.staged_metadata = "loaded", {"customer_id": customer}
    session.flush()
    monkeypatch.setattr(
        recheck, "resolve_line_product",
        lambda idx, line, **kw: (products[0] if line.raw_product_token == "B" else None, "sku", {}),
    )
    plan = recheck.build_cst_residual_preview(session, job)
    (change,) = plan.preview["fact_changes"]
    assert (change["action"], float(change["before"]["units_sold"]), float(change["after"]["units_sold"])) == ("update", 48, 55)
    assert float(change["after"]["reported_soh"]) == 170
    assert (plan.preview["rows_to_load"], plan.preview["rows_still_held"]) == (1, 1)
    summary = recheck.apply_confirmed_cst_residual_preview(session, job, plan.preview["token"])
    session.expire_all()
    assert summary.applied == 1 and _totals(session) == (55.0, 170.0)


def test_a_late_line_adds_to_an_older_chain_row_that_holds_a_named_shop(session: Session) -> None:
    """A loaded line counts on the row it is stored on, not on the key it would get today."""
    product = _ids(session)[2][0]
    job, lines = _job(session, {**ROWS[0], "site": "Shop 1"}, ROWS[1])
    _match(session, lines[0], product)
    lines[0].site_label = None
    _apply(session, job)
    lines[0].site_label = "Shop 1"  # as rows stored before the shop was part of the key
    _match(session, lines[1], product)
    _apply(session, job, only_line_ids={lines[1].id})
    assert _totals(session) == (55.0, 170.0)
    assert len(_facts(session)) == 1


def test_a_late_match_beside_an_older_chain_row_that_moves_to_its_shop(session: Session) -> None:
    """The full apply re-keys the older chain row while another product of the job gets a late line."""
    one, two = _ids(session)[2]
    job, lines = _job(
        session, {**ROWS[0], "site": "Shop 1"}, ROWS[1], ROWS[2], {"code": "D", "units_sold": 2, "reported_soh": 1},
    )
    for line, product in zip(lines[:3], (one, one, two), strict=True):
        _match(session, line, product)
    lines[0].site_label = None
    _apply(session, job)
    lines[0].site_label = "Shop 1"
    _match(session, lines[3], two)
    _apply(session, job)
    assert sorted((p, site or "", units, soh) for p, _w, site, units, soh, *_r in _facts(session)) == sorted(
        [(one, "", 7.0, 20.0), (one, "Shop 1", 48.0, 150.0), (two, "", 7.0, 21.0)]
    )
    before = _facts(session)
    _apply(session, job)
    assert _facts(session) == before


@pytest.mark.parametrize("site", [None, "Shop 1"])
def test_a_figure_held_back_for_a_newer_file_comes_in_when_that_file_is_deleted(session: Session, site: str | None) -> None:
    from app.services.imports.import_job_delete_figures import remove_job_data

    product = _ids(session)[2][0]
    old, (late,) = _job(session, ROWS[0])
    new, (line,) = _job(session, {"code": "A", "units_sold": 60, "reported_soh": 99, "site": site}, created=T0 + timedelta(days=1))
    _match(session, line, product)
    _apply(session, new)
    _match(session, late, product)
    _apply(session, old)
    assert _totals(session) == (60.0, 99.0)
    remove_job_data(session, [new])
    session.expire_all()
    assert _totals(session) == (48.0, 150.0)
    assert [f[2] for f in _facts(session)] == [None]


def test_two_files_held_back_come_in_as_if_the_newest_never_was(session: Session) -> None:
    from app.services.imports.import_job_delete_figures import remove_job_data

    product = _ids(session)[2][0]
    oldest, (a,) = _job(session, ROWS[1])
    middle, (b,) = _job(session, {**ROWS[0], "site": "Shop 1"}, created=T0 + timedelta(days=1))
    newest, (c,) = _job(session, {"code": "A", "units_sold": 60, "site": "Shop 2"}, created=T0 + timedelta(days=2))
    for job, line in ((newest, c), (middle, b), (oldest, a)):
        _match(session, line, product)
        _apply(session, job)
    assert _totals(session) == (60.0, 150.0)  # the newest file has no stock
    remove_job_data(session, [newest])
    session.expire_all()
    assert _totals(session) == (48.0, 150.0)
    remove_job_data(session, [middle])
    session.expire_all()
    assert _totals(session) == (7.0, 20.0)


def test_a_held_back_figure_of_another_week_stays_as_it_is(session: Session) -> None:
    """Only rows of the weeks the deleted file held are looked at again."""
    from app.services.imports.import_job_delete_figures import remove_job_data

    product = _ids(session)[2][0]
    old, (late, other) = _job(session, ROWS[0], {**ROWS[1], "start": WEEK - timedelta(days=70)})
    new, (line,) = _job(session, {"code": "A", "units_sold": 60, "reported_soh": 99}, created=T0 + timedelta(days=1))
    _match(session, line, product)
    _apply(session, new)
    for x in (late, other):
        _match(session, x, product)
    _apply(session, old)
    session.execute(text("delete from fact_customer_sellthrough where tenant_id = :t and period_start_date < :w"), {"t": TENANT, "w": WEEK})
    remove_job_data(session, [new])
    session.expire_all()
    assert _totals(session) == (48.0, 150.0)
