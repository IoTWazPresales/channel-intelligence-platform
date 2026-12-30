"""A row with a product and a stock figure is kept when its units cell is empty.

Its units stay "not reported": not a reported 0, and never in the place of a units figure from another
load. A row with neither units nor stock is still skipped, with a count.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.services.channel_intelligence.cst_read_model import build_observations, compute_entity_metrics
from app.services.cpor.planner_sellthrough import fill_reported_weeks, weekly_units_and_stock
from app.services.imports.parsers.customer_sell_through_flat import EXPECTED_COLUMNS_META_KEY, parse_flat_report
from app.services.imports.parsers.customer_sell_through_mtd_delta import parse_mtd_delta_report
from app.services.imports.parsers.customer_sell_through_multi_sheet import parse_multi_sheet_report
from app.services.imports.parsers.customer_sell_through_pivoted import parse_pivoted_report
from app.services.imports.parsers.customer_sell_through_wide_extract import parse_wide_extract_report
from tests.test_cst_later_match_adds_db import _apply, _facts, _job, _match, _ids, session  # noqa: F401

FLAT = {
    "SKU": "raw_product_token", "Date": "raw_period_ref", "Units": "units_sold", "SOH": "reported_soh",
    "Transit": "in_transit_units", "Ordered": "on_order_units",
}
HEAD = "SKU,Date,Units,SOH,Transit,Ordered\n"


def _flat(body: str, mapping: dict = FLAT):
    return parse_flat_report((HEAD + body).encode(), "week.csv", {**mapping, EXPECTED_COLUMNS_META_KEY: {}}, 1)


def _brief(res, *fields):
    assert res.error is None, res.error
    return [tuple(r.get(f) for f in ("raw_product_token", *fields)) for r in res.rows]


@pytest.mark.parametrize(
    ("cells", "stock"),
    [(",9,,", (9.0, None, None)), (",0,,", (0.0, None, None)), (",,4,", (None, 4.0, None)), (",,,6", (None, None, 6.0))],
)
def test_any_stock_figure_keeps_the_row_and_its_units_are_not_reported(cells: str, stock: tuple) -> None:
    res = _flat(f"A1,2025-03-10,3,10,,\nA2,2025-03-10,{cells}\n")
    assert _brief(res, "units_sold", "reported_soh", "in_transit_units", "on_order_units")[1] == ("A2", None, *stock)
    assert res.skipped_rows == {}


def test_a_row_with_neither_units_nor_stock_is_skipped_and_counted() -> None:
    res = _flat("A1,2025-03-10,3,10,,\nA2,2025-03-10,,,,\nA3,2025-03-10,,5,,\n,2025-03-10,,5,,\n")
    assert _brief(res, "units_sold") == [("A1", 3.0), ("A3", None)]
    assert res.skipped_rows == {"missing_units": 1, "missing_product": 1}


def test_a_units_column_without_any_number_still_asks_to_check_the_mapping() -> None:
    res = _flat("A1,2025-03-10,,10,,\nA2,2025-03-10,,4,,\n")
    assert any("Units" in w and "no number in any row" in w for w in res.warnings)


@pytest.mark.parametrize(
    ("parse", "heads"),
    [(parse_pivoted_report, "2025-W10,2025-W11"), (parse_flat_report, "Units sold 010.2025,Units sold 011.2025")],
)
def test_wide_weeks_keep_the_stock_of_a_product_that_did_not_sell_in_the_latest_week(parse, heads) -> None:
    data = (
        f"SKU,{heads},SOH\n"
        "A1,2,3,10\n"
        "A2,4,,7\n"
        "A4,,,\n"
    ).encode()
    mapping = {"SKU": "raw_product_token", "SOH": "reported_soh", EXPECTED_COLUMNS_META_KEY: {}}
    res = parse(data, "weeks.csv", mapping, 1)
    assert res.error is None, res.error
    latest = max(r["period_start_date"] for r in res.rows)
    rows = {(r["raw_product_token"], r["period_start_date"] == latest): (r["units_sold"], r["reported_soh"]) for r in res.rows}
    assert rows == {
        ("A1", False): (2.0, None), ("A1", True): (3.0, 10.0),
        ("A2", False): (4.0, None), ("A2", True): (None, 7.0),
    }


def test_the_wide_extract_and_the_running_month_report_keep_it_too() -> None:
    wide = "SKU,Units,SOH\nA1,3,10\nA2,,7\nA3,,\n".encode()
    mapping = {"SKU": "raw_product_token", "Units": "units_sold", "SOH": "reported_soh", EXPECTED_COLUMNS_META_KEY: {}}
    res = parse_wide_extract_report(wide, "Week 11 2025.csv", mapping, 1)
    assert _brief(res, "units_sold", "reported_soh") == [("A1", 3.0, 10.0), ("A2", None, 7.0)]
    assert res.skipped_rows == {"missing_units": 1}

    mtd = {**mapping, "Units": "raw_mtd_units"}
    res = parse_mtd_delta_report(wide, "Week 11 2025.csv", mtd, 1, MagicMock())
    assert _brief(res, "units_sold", "raw_mtd_units", "reported_soh") == [("A1", 3.0, 3.0, 10.0), ("A2", None, None, 7.0)]
    assert res.skipped_rows == {"missing_units": 1}


def test_a_workbook_with_a_sheet_per_week_keeps_it_too(tmp_path) -> None:
    import openpyxl

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Week 11 2025"
    for row in (["SKU", "Units", "SOH"], ["A1", 3, 10], ["A2", None, 7], ["A3", None, None]):
        sheet.append(row)
    path = tmp_path / "weeks.xlsx"
    book.save(path)
    mapping = {"SKU": "raw_product_token", "Units": "units_sold", "SOH": "reported_soh", EXPECTED_COLUMNS_META_KEY: {}}
    res = parse_multi_sheet_report(path.read_bytes(), "weeks.xlsx", mapping, 1)
    assert _brief(res, "units_sold", "reported_soh") == [("A1", 3.0, 10.0), ("A2", None, 7.0)]
    assert res.skipped_rows == {"missing_units": 1}


def test_units_from_another_load_stay_when_a_newer_file_has_only_stock(session) -> None:  # noqa: F811
    product = _ids(session)[2][0]
    first, (line,) = _job(session, {"code": "A", "units_sold": 12, "reported_soh": 40})
    _match(session, line, product)
    _apply(session, first)
    from tests.test_cst_later_match_adds_db import T0

    second, (later,) = _job(session, {"code": "A", "reported_soh": 35}, created=T0 + timedelta(days=1))
    _match(session, later, product)
    _apply(session, second)
    ((_, _, _, units, soh, *_),) = _facts(session)
    assert (units, soh) == (12.0, 35.0)


def _row(week: int, units, soh=None):
    return SimpleNamespace(
        id=week, period_start_date=date(2025, 3, 3) + timedelta(weeks=week), period_type="weekly",
        units_sold=units, reported_soh=soh, unit_sell_price=None,
    )


def test_weeks_without_reported_units_do_not_count_as_weeks_without_sales() -> None:
    """Four stock-only weeks are not four weeks of not selling, so the stock is not called aged."""
    obs = build_observations([_row(i, None, 5) for i in range(4)])
    out = compute_entity_metrics(obs)
    assert out["factors"]["observed_weeks"] == 0
    assert out["aged_dead_stock"] is False and out["data_state"] == "insufficient_data"
    # The stock itself counts, and reported zeros still make it aged.
    assert out["factors"]["latest_soh"] == 5.0
    assert compute_entity_metrics(build_observations([_row(i, Decimal(0), 5) for i in range(4)]))["aged_dead_stock"] is True


def test_the_run_rate_leaves_out_a_week_without_reported_units() -> None:
    week = date(2025, 3, 3)
    rows = [(week, "week", "weekly", 4, 9, None), (week + timedelta(days=7), "week", "weekly", None, 0, None)]
    weekly, stock = weekly_units_and_stock(rows)
    assert weekly == {week: 4.0}
    assert list(stock.values()) == [(week + timedelta(days=7), 0.0)]


def test_the_readers_get_no_units_for_a_stock_only_row(session) -> None:  # noqa: F811
    from sqlalchemy import select

    from app.models.fact_customer_sellthrough import FactCustomerSellthrough as Fact
    from app.models.fact_customer_sellthrough import reported_units

    first, second = _ids(session)[2]
    job, lines = _job(session, {"code": "A", "reported_soh": 3}, {"code": "B", "units_sold": 0, "reported_soh": 3})
    _match(session, lines[0], first)
    _match(session, lines[1], second)
    _apply(session, job)
    got = dict(session.execute(select(Fact.product_id, reported_units(Fact)).where(Fact.import_job_id == job)).all())
    assert got == {first: None, second: Decimal(0)}


def test_a_week_with_stock_only_is_not_filled_in_as_a_zero_week() -> None:
    first = date(2025, 3, 3)
    second, third = first + timedelta(days=7), first + timedelta(days=14)
    rows = [(first, "week", "weekly", 4, 9, None), (second, "week", "weekly", None, 9, None)]
    filled, zero, _out = fill_reported_weeks(rows, {first: 4.0}, customer_weeks=[first, second, third], first_seen=first)
    # The third week does not list the product at all: that stays a week without sales.
    assert filled == {first: 4.0, third: 0.0} and zero == [third]


def test_what_a_customer_sold_is_known_only_through_weeks_with_reported_units(session) -> None:  # noqa: F811
    from app.models.fact_customer_sellthrough import FactCustomerSellthrough as Fact
    from app.services.cpor.close_for_review import _customers_covered_through
    from app.services.cpor.incremental_unit_cost import _period_units
    from app.services.cpor.planner_sellthrough import reported_weeks

    product = _ids(session)[2][0]
    sold, stock_only = date(2025, 3, 3), date(2025, 3, 10)
    job, lines = _job(
        session,
        {"code": "A", "units_sold": 4, "reported_soh": 9, "start": sold},
        {"code": "A", "reported_soh": 9, "start": stock_only},
    )
    for line in lines:
        _match(session, line, product)
    _apply(session, job)
    fact = session.query(Fact).filter(Fact.import_job_id == job).first()
    who = {"customer_id": fact.customer_id, "product_id": product}
    assert reported_weeks(session, tenant_id=fact.tenant_id, customer_id=fact.customer_id, window_weeks=4,
                          as_of=date(2025, 3, 31))[0] == sold
    assert _period_units(session, **who, start=sold, end=stock_only) == [4.0]
    case = SimpleNamespace(tenant_id=fact.tenant_id)
    assert _customers_covered_through(session, case, [fact.customer_id]) == sold + timedelta(days=6)
