"""Proposed terms: how one value is chosen from the evidence. Pure functions, no database."""

from __future__ import annotations

from datetime import date, timedelta

from app.services.commercial_planner import term_proposals as tp

DAY = date(2026, 6, 1)


def _deal(n: int, values: list[float], *, kind: str = tp.CASE, days_ago: int = 0):
    on = DAY - timedelta(days=days_ago)
    return [tp.Evidence(v, kind, n, f"{kind}-{n}", on) for v in values]


def _many(*deals):
    return [row for deal in deals for row in deal]


def test_no_evidence_is_unknown_not_zero():
    out = tp.propose([])
    assert out["value"] is None and out["note"] == tp.NO_EVIDENCE


def test_a_clear_leader_is_the_standing_value():
    out = tp.propose(_many(*[_deal(i, [0.08], days_ago=i) for i in range(5)], _deal(9, [0.05])))
    assert (out["value"], out["basis"], out["note"]) == (0.08, tp.BASIS_LEADING, None)
    assert out["deals"] == 6


def test_a_long_case_counts_once():
    out = tp.propose(
        _many(_deal(1, [0.2] * 50), *[_deal(i, [0.08], days_ago=i) for i in range(2, 8)])
    )
    assert out["value"] == 0.08 and out["basis"] == tp.BASIS_LEADING


def test_when_margins_vary_the_last_case_is_used_and_it_says_so():
    out = tp.propose(
        _many(
            _deal(1, [0.14], days_ago=90),
            _deal(2, [0.20], days_ago=60),
            _deal(3, [0.10], days_ago=5),
            _deal(4, [0.16], kind=tp.LINEUP),
        )
    )
    assert out["note"] == tp.VARIES
    assert (out["value"], out["basis"]) == (0.10, tp.BASIS_LAST_CASE)
    assert out["last"]["label"] == "case-3"


def test_cases_and_lineups_that_disagree_are_not_a_standing_value():
    cases = [_deal(i, [0.10], days_ago=i) for i in range(9)]
    lineups = [_deal(i, [0.16], kind=tp.LINEUP, days_ago=i) for i in range(3)]
    assert tp.propose(_many(*cases, *lineups))["note"] == tp.VARIES


def test_a_second_common_value_means_it_varies():
    deals = [_deal(i, [0.14, 0.14, 0.14, 0.16], days_ago=i) for i in range(4)]
    assert tp.propose(_many(*deals))["note"] == tp.VARIES


def test_old_evidence_does_not_vote():
    old = [_deal(i, [0.02], days_ago=500 + i) for i in range(20)]
    new = [_deal(100 + i, [0.06], days_ago=i) for i in range(3)]
    assert tp.propose(_many(*old, *new))["value"] == 0.06


def test_one_or_two_deals_are_labelled_thin():
    out = tp.propose(_deal(1, [0.12], kind=tp.LINEUP))
    assert (out["note"], out["basis"]) == (tp.FEW_DEALS, tp.BASIS_LAST_LINEUP)


def test_blank_zero_and_impossible_rates_are_not_evidence():
    # The older imports stored 0 for a blank cell.
    assert [tp._number(v) for v in (None, "", " ", "0", "0.0", "1", "x", "-0.1")] == [None] * 8
    assert tp._number("0.108") == 0.108
