"""The shared version scoring on its own: units, nearness, levels and wording. No database."""

from __future__ import annotations

from datetime import date

import pytest
from app.services.imports.product_version_evidence import (
    CUTOFFS,
    HIGH,
    LOW,
    MEDIUM,
    Scope,
    Units,
    VersionEvidence,
    decide_version,
)

D = date
SCOPE = Scope(1, 9, D(2025, 10, 6), D(2025, 11, 2))
A, B = 11, 22


def _u(day, units, end=None):
    return Units(day, end or day, units)


def _decide(scope=SCOPE, **evidence):
    return decide_version([A, B], scope, VersionEvidence(**evidence))


def test_stock_and_later_sales_are_the_same_units():
    """30 in stock, then 20 of them sold: 30 units, not 50."""
    got = _decide(
        customer_stock={(1, A): [_u(D(2025, 10, 10), 30)]},
        customer_sold={(1, A): [_u(D(2025, 10, 20), 20)]},
    )
    assert got.versions[0].score == pytest.approx(30)


def test_stock_counts_are_never_added_up():
    got = _decide(customer_stock={(1, A): [_u(D(2025, 10, d), 30) for d in (7, 14, 21)]})
    assert got.versions[0].score == pytest.approx(30)


def test_sources_are_never_added_up():
    """The same 40 units landed, were sold on, and were sold here. Only the last step counts."""
    got = _decide(
        landed={(9, A): [_u(D(2025, 9, 1), 40)]},
        distributor_sold={(9, 1, A): [_u(D(2025, 9, 10), 40)]},
        customer_sold={(1, A): [_u(D(2025, 10, 10), 40)]},
    )
    assert (got.source, got.versions[0].score) == ("customer", pytest.approx(40))


def test_distributor_stock_is_part_of_what_landed():
    got = _decide(
        landed={(9, A): [_u(D(2025, 10, 7), 40)]}, distributor_stock={(9, A): [_u(D(2025, 10, 8), 25)]}
    )
    assert got.versions[0].score == pytest.approx(40)


def test_units_near_the_promotion_outweigh_a_bigger_old_total():
    got = _decide(customer_sold={
        (1, A): [_u(D(2024, 11, 1), 200)], (1, B): [_u(D(2025, 10, 10), 100)],
    })
    assert got.product_id == B


def test_returns_cancel_sales():
    got = _decide(customer_sold={
        (1, A): [_u(D(2025, 10, 10), 50), _u(D(2025, 10, 11), -50)], (1, B): [_u(D(2025, 10, 10), 5)],
    })
    assert (got.product_id, got.level) == (B, HIGH)


def test_one_unit_is_not_enough_for_high():
    got = _decide(customer_sold={(1, A): [_u(D(2025, 10, 10), 1)]})
    assert (got.level, got.product_id) == (MEDIUM, A)
    assert got.reason == "1 unit sold here in Oct 2025; the other version none. Too few units to be sure."


def test_old_history_alone_is_not_high():
    got = _decide(customer_sold={(1, A): [_u(D(2025, 5, 1), 500)]})
    assert got.level == MEDIUM and "Nothing newer near this promotion." in got.reason


def test_a_period_that_runs_past_the_end_is_not_read():
    got = _decide(customer_sold={(1, A): [_u(D(2025, 11, 1), 500, end=D(2025, 11, 30))]})
    assert (got.level, got.product_id) == (LOW, None)


def test_high_is_only_for_measured_sources():
    assert CUTOFFS.high_sources == ("customer",)
    got = _decide(distributor_sold={(9, 1, A): [_u(D(2025, 10, 10), 500)]})
    assert got.level == MEDIUM


@pytest.mark.parametrize("scope", [
    Scope(1, 9, None, D(2025, 11, 2)), Scope(1, 9, D(2025, 11, 2), D(2025, 10, 6)),
])
def test_without_dates_nothing_is_guessed(scope):
    got = _decide(scope, customer_sold={(1, A): [_u(D(2025, 10, 10), 500)]})
    assert (got.level, got.product_id) == (LOW, None)


def test_the_reason_reads_like_a_person_wrote_it():
    got = _decide(customer_sold={
        (1, A): [_u(D(2025, 10, 6), 212), _u(D(2025, 11, 1), 200)], (1, B): [_u(D(2025, 10, 7), 3)],
    })
    assert got.reason == "412 units sold here Oct to Nov 2025; the other version 3 (last in Oct 2025)."
    assert got.level == HIGH
