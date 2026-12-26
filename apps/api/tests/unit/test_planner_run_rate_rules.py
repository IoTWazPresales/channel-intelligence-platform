"""Run-rate rules of docs/specs/PLANNER_INTELLIGENCE.md section 3.1. Pure functions, no database."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from app.services.cpor import planner_sellthrough as st

WEEK0 = date(2026, 1, 5)


def _wk(i: int) -> date:
    return WEEK0 + timedelta(weeks=i)


def _row(i: int, units: float, soh: float | None = None, site: str | None = None) -> tuple:
    return (_wk(i), "week", "week", units, soh, site)


def _figures(rows, weeks=8, first_seen=None):
    return st.figures_from_rows(
        rows,
        None,
        None,
        window_weeks=8,
        customer_weeks=[_wk(i) for i in range(weeks)],
        first_seen=first_seen,
    )


def test_a_reported_week_with_no_row_counts_as_zero():
    rows = [_row(i, 10.0, 200.0) for i in (0, 1, 2, 3, 6, 7)]
    fig = _figures(rows)
    assert fig["weekly_rate"] == pytest.approx(60 / 8)
    assert (fig["weeks_used"], fig["weeks_zero"], fig["weeks_out_of_stock"]) == (8, 2, 0)


def test_a_week_after_stock_ran_out_is_left_out():
    rows = [_row(i, 10.0, 200.0) for i in (0, 1, 2, 3)] + [_row(4, 10.0, 2.0)]
    rows += [_row(i, 10.0, 100.0) for i in (6, 7)]
    fig = _figures(rows)
    assert fig["weekly_rate"] == pytest.approx(10.0)
    assert (fig["weeks_used"], fig["weeks_zero"], fig["weeks_out_of_stock"]) == (7, 0, 1)


def test_site_stock_is_added_up_before_the_out_of_stock_check():
    rows = [_row(i, 5.0, 6.0, site) for i in (0, 1, 2) for site in ("A", "B")]
    fig = _figures(rows, weeks=4)
    # 12 units held against 10 a week: the missing week is a real zero.
    assert (fig["weeks_zero"], fig["weeks_out_of_stock"]) == (1, 0)


def test_weeks_before_the_product_was_first_seen_do_not_count():
    rows = [_row(i, 10.0) for i in (4, 5, 6, 7)]
    assert _figures(rows)["weekly_rate"] == pytest.approx(10.0)
    # Seen before the window: the missing weeks inside it are zeros.
    assert _figures(rows, first_seen=_wk(-3))["weekly_rate"] == pytest.approx(5.0)


@pytest.mark.parametrize(("weeks", "thin"), [(3, True), (4, False)])
def test_fewer_than_four_weeks_is_flagged_thin(weeks, thin):
    fig = _figures([_row(i, 10.0) for i in range(weeks)], weeks=weeks)
    assert fig["thin_run_rate"] is thin
    assert st.volume_from_figures(fig, horizon_weeks=2)["thin_run_rate"] is thin


def test_a_product_with_no_row_in_the_window_stays_missing_not_zero():
    fig = _figures([], first_seen=_wk(-20))
    assert fig["weekly_rate"] is None and fig["units_reason"] == st.NO_SELLTHROUGH


def test_the_last_reported_week_is_a_week_the_product_was_really_reported():
    fig = _figures([_row(0, 10.0, 500.0)], weeks=3)
    assert fig["last_reported_week"] == _wk(0).isoformat()
