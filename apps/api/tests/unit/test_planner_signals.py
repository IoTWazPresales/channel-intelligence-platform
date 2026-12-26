"""Suggested price and quantity: the method, the empty states and both worked examples."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest
from app.services.cpor.planner_signals import compose as c
from app.services.cpor.planner_signals.memory import PastCase, WeekRow, measure

ST_PP = "Sell-Through PP"
PLAN = c.Plan(1, 1, ST_PP, date(2026, 6, 1), date(2026, 6, 14))
FIGURES = {
    "weekly_rate": 10.0,
    "weeks_used": 8,
    "weeks_out_of_stock": 0,
    "soh_units": 100.0,
    "units_since_stock": 0.0,
    "customer_last_week": "2026-05-25",
    "srp": 1000.0,
}


def past(n: int, uplift: float | None = 2.0, **over) -> c.PastResult:
    base = {
        "case_id": n,
        "case_code": f"C{n}",
        "customer_id": 1,
        "product_id": 1,
        "promotion_type": ST_PP,
        "start": date(2026, 1, 1) + timedelta(days=n),
        "end": date(2026, 1, 7) + timedelta(days=n),
        "base_rate": 10.0,
        "uplift": uplift,
        "outcome": c.SOLD,
    }
    return c.PastResult(**{**base, **over})


def quantity(plan=PLAN, results=(), figures=FIGURES, cover=4.0, **over):
    return c.suggest_quantity(
        plan,
        results=list(results),
        misses=c.past_misses(list(results)),
        figures=figures,
        cover_weeks=cover,
        **over,
    )


def price(results=(), shelf=None, regular=1000.0, plan=PLAN, **over):
    return c.suggest_price(
        plan,
        results=list(results),
        shelf=shelf,
        regular_price=regular,
        currency="ZAR",
        as_of=date(2026, 5, 31),
        **over,
    )


# --- uplift


@pytest.mark.parametrize("count", [0, 1, 9])
def test_too_few_past_results_keep_the_plain_run_rate_and_say_so(count):
    out = quantity(results=[past(n) for n in range(count)])
    assert out["uplift"]["value"] == 1.0
    assert out["uplift"]["reason"] == c.NOT_ENOUGH
    assert out["expected_units"] == {"value": 20, "low": None, "high": None}


def test_fifteen_results_move_the_estimate_halfway():
    rows = [past(n, customer_id=9, product_id=9, promotion_type="Stock PP (Direct)") for n in range(15)]
    got = c.learn(PLAN, rows, lambda r: r.uplift)
    assert got["value"] == pytest.approx(2.0**0.5)
    assert [s["results"] for s in got["steps"]] == [15, 0, 0, 0, 0]


def test_a_group_with_no_results_changes_nothing():
    rows = [past(n, customer_id=9, product_id=9) for n in range(12)]
    steps = c.learn(PLAN, rows, lambda r: r.uplift)["steps"]
    assert steps[-1]["results"] == 0
    assert steps[-1]["after"] == steps[-2]["after"]


def test_the_same_results_are_not_counted_twice_under_two_names():
    """Correction 7 leaves only customer promotions in the narrow groups."""
    steps = c.learn(PLAN, [past(n) for n in range(12)], lambda r: r.uplift)["steps"]
    assert [s["group"] for s in steps] == ["customer_product"]


@pytest.mark.parametrize("kind", ["Stock PP (In-Direct)", "SPIV (In-Direct)", "Sell out PP"])
def test_other_types_count_only_in_the_widest_average_and_never_for_prices(kind):
    rows = [past(n, promotion_type=kind, prices=(500.0,), regular_price=1000.0) for n in range(20)]
    steps = c.learn(PLAN, rows, lambda r: r.uplift)["steps"]
    assert steps[0]["label"] == "All past promotions, every type"
    assert [s["results"] for s in steps] == [20, 0, 0, 0, 0]
    out = price(rows)
    assert out["tried"] == [] and out["suggested"] is None
    assert out["empty_reason"] == c.NO_PRICE_EVIDENCE


def test_misses_use_only_cases_that_had_already_ended():
    early = [past(n, 1.0) for n in range(12)]
    late = past(200, 8.0)
    misses = c.past_misses([*early, late])
    # The last case is predicted from the twelve before it, at 1.0, and not from itself.
    assert max(m for _size, m in misses) == pytest.approx(2.0794, abs=1e-3)
    overlapping = [replace(r, start=date(2026, 1, 1), end=date(2026, 12, 1)) for r in early]
    assert c.past_misses(overlapping) == []


def test_range_uses_similar_sizes_when_there_are_twenty():
    small = [(2.0, 0.0)] * 20
    large = [(100.0, 1.0)] * 20
    assert c.miss_range(small + large, 3.0) == (1.0, 1.0)
    assert c.miss_range(small + large, 50.0)[1] == pytest.approx(2.718, abs=1e-3)
    assert c.miss_range(small[:9], 3.0) is None


# --- quantity


def test_sell_through_takes_expected_units_and_stock_takes_stock_to_add():
    assert c.quantity_basis(ST_PP) == "expected_units"
    assert c.quantity_basis("stock pp  (in-direct)") == "stock_to_add"
    for other in ("SPIV (In-Direct)", "Sell out PP", "Stock something", None):
        assert c.quantity_basis(other) is None


def test_both_quantities_show_on_every_line():
    out = quantity()
    assert out["expected_units"]["value"] == 20
    # 20 expected + 40 target - 100 in stock is below zero.
    assert out["stock_to_add"]["value"] == 0
    assert quantity(figures={**FIGURES, "soh_units": 30.0})["stock_to_add"]["value"] == 30


def test_stock_runs_down_from_the_last_report_to_the_start():
    figures = {**FIGURES, "customer_last_week": "2026-05-11", "units_since_stock": 5.0}
    assert c.stock_at_start(figures, date(2026, 6, 1)) == 100 - 5 - 2 * 10
    assert c.stock_at_start({**figures, "soh_units": 1.0}, date(2026, 6, 1)) == 0


def test_missing_stock_and_missing_sales_each_give_their_own_reason():
    no_stock = quantity(figures={**FIGURES, "soh_units": None})
    assert no_stock["expected_units"]["value"] == 20
    assert no_stock["stock_to_add"]["value"] is None and no_stock["stock_empty_reason"]
    no_sales = quantity(figures={**FIGURES, "weekly_rate": None})
    assert no_sales["expected_units"]["value"] is None and no_sales["empty_reason"]


def test_a_dip_lowers_the_refill_and_a_rise_does_not():
    low = {**FIGURES, "soh_units": 0.0}
    dip = quantity(results=[past(n, 1.0, dip=0.5) for n in range(30)], figures=low)
    rise = quantity(results=[past(n, 1.0, dip=2.0) for n in range(30)], figures=low)
    assert dip["target_stock"] < 40 == rise["target_stock"]
    assert dip["net_gain_units"] < 0


# --- price


def test_only_a_price_that_sold_is_suggested_and_it_is_a_real_price():
    rows = [
        past(100, prices=(900.0,)),
        past(110, prices=(800.0,)),
        past(120, prices=(950.0,), outcome=c.TOO_SLOW),
    ]
    out = price(rows)
    assert (out["tier"], out["suggested"], out["low"], out["high"]) == ("tried_here", 800, 800, 900)
    assert len(out["tried"]) == 3


def test_nothing_sold_shows_the_best_tried_and_uses_no_tried_price():
    rows = [
        past(100, 0.5, prices=(900.0,), outcome=c.TOO_SLOW),
        past(110, 1.5, prices=(850.0,), outcome=c.TOO_SLOW),
    ]
    out = price(rows)
    assert out["suggested"] is None and out["tier"] is None
    assert out["best_tried"]["price"] == 850
    assert out["best_tried"]["note"] == "Best tried, did not clear stock"


def test_an_unknown_outcome_is_neither_sold_nor_not_sold():
    out = price([past(100, prices=(900.0,), outcome=c.UNKNOWN)])
    assert out["suggested"] is None and out["best_tried"] is None and len(out["tried"]) == 1


def test_a_price_older_than_a_year_is_not_used():
    old = past(1, prices=(900.0,), start=date(2025, 1, 1), end=date(2025, 1, 7))
    assert price([old])["tried"] == []


def test_every_price_of_one_case_is_listed_and_never_averaged():
    out = price([past(100, prices=(900.0, 700.0))])
    assert [row["price"] for row in out["tried"]] == [900.0, 700.0]
    assert all(row["several_prices"] for row in out["tried"])
    assert out["suggested"] == 700


def test_usual_discount_needs_three_prices_and_prefers_this_customer():
    far = [
        past(n, customer_id=9, product_id=9, prices=(80.0,), regular_price=100.0) for n in range(3)
    ]
    out = price(far)
    assert (out["tier"], out["suggested"]) == ("usual_discount", 800)
    here = [past(n, product_id=8, prices=(90.0,), regular_price=100.0) for n in range(3)]
    assert price([*far, *here])["suggested"] == 900
    assert price(far[:2])["empty_reason"] == c.NO_PRICE_EVIDENCE
    assert price(far, regular=None)["suggested"] is None


def test_lower_shelf_price_needs_fourteen_days_and_sales():
    day = date(2026, 3, 2)
    seen = [(day, 90.0), (day + timedelta(days=14), 95.0), (day + timedelta(days=20), 120.0)]
    got = c.lower_shelf_price(seen, {day: 3.0})
    assert (got["price"], got["low"], got["current"]) == (95.0, 90.0, 120.0)
    assert c.lower_shelf_price(seen, {day: 0.0}) is None
    assert c.lower_shelf_price([(day, 90.0), seen[-1]], {day: 3.0}) is None
    assert c.lower_shelf_price([], {}) is None


# --- never at or above a price that did not clear stock


NINES = c.PriceEndings((99.0,), "customer")


def failed_at(n: int, *prices: float, **over) -> c.PastResult:
    return past(n, 0.5, prices=prices, outcome=c.TOO_SLOW, **over)


def discounts(cut: float, count: int = 3) -> list[c.PastResult]:
    """Past prices of another product at another customer: only the usual discount comes of them."""
    return [
        past(n, customer_id=9, product_id=9, prices=(100 - cut,), regular_price=100.0)
        for n in range(count)
    ]


def nothing(out: dict) -> bool:
    return out["suggested"] is out["low"] is out["high"] is out["tier"] is None


def test_both_prices_failed_and_the_usual_discount_lands_between_them():
    """6,499 and 6,999 both failed, the regular price is 7,999."""
    rows = [failed_at(100, 6499.0), failed_at(110, 6999.0), *discounts(15)]
    out = price(rows, regular=7999.0, endings=NINES)
    assert nothing(out)
    assert out["empty_reason"] == "6,499 did not clear stock. A lower price has not been tried."
    assert out["must_be_under"] == 6499
    assert out["best_tried"]["note"] == c.DID_NOT_CLEAR


def test_a_usual_discount_under_the_failed_price_is_suggested_and_its_range_is_cut():
    rows = [failed_at(100, 6999.0), *discounts(10, 1), *discounts(20, 1), *discounts(30, 1)]
    out = price(rows, regular=7999.0, endings=NINES)
    # 7,999 less 20% is 6,399.20. The top of the range would have been 7,039.
    assert (out["tier"], out["suggested"], out["high"]) == ("usual_discount", 6399, 6899)
    assert "Kept under 6,999" in out["limit_note"]


@pytest.mark.parametrize("outcome", [c.TOO_SLOW, c.NO_SALES])
def test_a_price_that_sold_before_a_lower_one_failed_is_not_suggested(outcome):
    rows = [past(100, prices=(900.0,)), past(110, 0.5, prices=(800.0,), outcome=outcome)]
    out = price(rows)
    assert nothing(out)
    assert out["empty_reason"] == "800 did not clear stock. A lower price has not been tried."


def test_the_range_of_sold_prices_leaves_out_those_at_or_above_the_failed_one():
    rows = [
        past(100, prices=(700.0,)),
        past(105, prices=(900.0,)),
        past(110, prices=(1000.0,)),
        failed_at(120, 900.0),
    ]
    out = price(rows)
    assert (out["suggested"], out["low"], out["high"]) == (700, 700, 700)


def test_a_later_sale_at_that_price_or_higher_lifts_the_limit():
    later = [failed_at(100, 800.0), past(110, prices=(900.0,))]
    assert (price(later)["suggested"], price(later)["must_be_under"]) == (900, None)
    lower = [failed_at(100, 800.0), past(110, prices=(700.0,))]
    assert (price(lower)["suggested"], price(lower)["must_be_under"]) == (700, 800)


def test_a_shelf_price_at_or_above_the_failed_one_is_passed_over_and_its_range_is_cut():
    shelf = {"price": 850.0, "low": 750.0, "current": 1000.0, "from": "a", "to": "b"}
    blocked = price([failed_at(100, 850.0)], shelf=shelf)
    assert nothing(blocked) and "850 did not clear" in blocked["empty_reason"]
    under = price([failed_at(100, 900.0)], shelf=shelf, endings=NINES)
    assert (under["tier"], under["low"], under["suggested"], under["high"]) == (
        "lower_shelf_price_here",
        699,
        799,
        899,
    )


def test_a_lower_price_with_no_known_result_is_not_called_untried():
    out = price([failed_at(100, 800.0), past(110, prices=(700.0,), outcome=c.UNKNOWN)])
    assert out["empty_reason"].startswith("800 did not clear stock. A lower price was tried")


def test_a_failed_price_older_than_a_year_does_not_count():
    old = failed_at(1, 500.0, start=date(2025, 1, 1), end=date(2025, 1, 7))
    assert price([old, past(100, prices=(900.0,))])["suggested"] == 900


# --- realistic shop prices


def test_a_suggestion_is_rounded_down_to_the_usual_ending():
    out = price(discounts(15), regular=7999.0, endings=NINES)  # 6,799.15
    assert (out["low"], out["suggested"], out["high"]) == (6799, 6799, 6799)
    out = price(discounts(16), regular=7999.0, endings=NINES)  # 6,719.16
    assert out["suggested"] == 6699
    assert out["rounding_note"] == "Rounded down from 6,719: prices here usually end in 99"
    # Rounded down onto the failed price is still at the failed price.
    assert nothing(price([failed_at(100, 6699.0), *discounts(16)], regular=7999.0, endings=NINES))


def test_without_evidence_the_plain_figure_shows_and_says_so():
    for endings, regular in ((None, 7999.0), (NINES, 100.0)):  # 84 has no 99 under it
        out = price(discounts(16), regular=regular, endings=endings)
        assert out["suggested"] == round(regular * 0.84, 2)
        assert out["rounding_note"].startswith("Not rounded")


def test_endings_come_from_this_customer_first_then_from_everyone():
    own = {1: [199.0, 299.0, 399.0], 9: [150.0, 250.0, 350.0, 450.0]}
    assert c.price_endings(own, 1) == c.PriceEndings((99.0,), "customer")
    assert c.price_endings(own, 2) == c.PriceEndings((50.0, 99.0), "all")
    assert c.price_endings({1: [199.0, 299.0]}, 1) is None
    assert c.price_endings({}, 1) is None


def test_a_rare_ending_and_one_repeated_price_are_not_usual():
    nines = [n * 100 + 99.0 for n in range(10)]
    rare = [110.0, 210.0, 310.0]
    assert c.price_endings({1: [*nines, *rare, *[19.0] * 50]}, 1).values == (99.0,)


def test_cents_are_part_of_the_ending():
    cents = c.price_endings({1: [199.95, 299.95, 399.95]}, 1)
    assert cents.values == (99.95,)
    assert c.round_down(450.0, cents) == 399.95
    assert c.round_down(399.95, cents) == 399.95


# --- flags


def flags(floor=None, cost=700.0, at=1000.0, figures=FIGURES, results=()):
    got = c.build_flags(
        price=price(results),
        quantity=quantity(results=results, figures=figures),
        line_price=at,
        cost=cost,
        vat_rate=0.15,
        margin_floor=floor,
        as_of=date(2026, 5, 31),
    )
    assert all(f["blocks"] is False for f in got)
    return {f["key"] for f in got}


def test_margin_floor_is_off_until_it_is_set():
    # 1000 is 869.57 without VAT, so a cost of 700 leaves 19.5%.
    assert "below_margin_floor" not in flags()
    assert "below_margin_floor" in flags(floor=0.2)
    assert "below_margin_floor" not in flags(floor=0.19)


def test_other_flags():
    assert "below_cost" in flags(cost=900.0)
    assert "will_not_clear" in flags()
    assert "may_run_out" in flags(figures={**FIGURES, "soh_units": 5.0})
    assert "old_data" in flags(figures={**FIGURES, "customer_last_week": "2026-04-27"})
    assert "old_data" not in flags()


# --- one past case


def weeks_from(start: date, count: int) -> list[date]:
    return [start + timedelta(weeks=n) for n in range(count)]


def past_case(**over) -> PastCase:
    base = {
        "case_id": 1,
        "case_code": "C1",
        "customer_id": 1,
        "product_id": 1,
        "promotion_type": ST_PP,
        "start": date(2026, 3, 2),
        "end": date(2026, 3, 15),
        "prices": [80.0],
    }
    return PastCase(**{**base, **over})


def measured(units: list[float], *, stock: float | None = 500.0, promotions=(), case=None, cover=4.0):
    weeks = weeks_from(date(2026, 1, 5), len(units))
    return measure(
        case or past_case(),
        rows=[WeekRow(w, u, stock) for w, u in zip(weeks, units, strict=True)],
        prices={w: 100.0 for w in weeks},
        customer_weeks=weeks,
        promotions=[(date(2026, 3, 2), date(2026, 3, 15)), *promotions],
        cover_weeks=cover,
    )


def test_one_case_is_measured_against_the_weeks_before_it():
    got = measured([10.0] * 8 + [30.0, 30.0] + [5.0] * 4)
    assert got.base_rate == 10
    assert got.uplift == pytest.approx(60.5 / 20.5)
    assert got.dip == pytest.approx(20.5 / 40.5)
    assert got.regular_price == 100
    assert got.outcome == c.TOO_SLOW  # 60 sold, 500 - 40 had to go


def test_outcomes():
    units = [10.0] * 8 + [30.0, 30.0]
    assert measured(units, stock=90.0).outcome == c.SOLD
    assert measured(units, stock=None).outcome == c.UNKNOWN
    assert measured([10.0] * 8 + [0.0, 0.0], stock=90.0).outcome == c.NO_SALES


def test_weeks_inside_another_promotion_are_left_out_of_the_base():
    units = [10.0] * 6 + [90.0, 90.0] + [30.0, 30.0]
    other = (date(2026, 2, 16), date(2026, 3, 1))
    assert measured(units).base_rate == 30
    assert measured(units, promotions=[other]).base_rate == 10


def test_a_case_needs_four_weeks_before_it_and_most_of_its_own_weeks():
    assert measured([10.0] * 8).uplift is None
    late = past_case(start=date(2026, 1, 19), end=date(2026, 2, 1))
    assert measured([10.0] * 8, case=late).uplift is None


# --- the two worked examples, frozen with what was known on their day

EXAMPLES = json.loads(
    (Path(__file__).parents[1] / "fixtures/planner_worked_examples.json").read_text("utf-8")
)


def example(key: str, start: date, end: date, landed: float = 0.0):
    data = EXAMPLES[key]
    results = [
        c.PastResult(
            case_id=r[0],
            case_code=f"C{r[0]}",
            customer_id=r[1],
            product_id=r[2],
            promotion_type=r[3],
            start=date.fromisoformat(r[4]),
            end=date.fromisoformat(r[5]),
            base_rate=r[6],
            uplift=r[7],
            dip=r[8],
            outcome=r[9],
            prices=tuple(r[10]),
            regular_price=r[11],
        )
        for r in data["results"]
    ]
    shelf = c.lower_shelf_price(
        [(date.fromisoformat(d), p) for d, p in data["shelf"]],
        {date.fromisoformat(d): u for d, u in data["weekly"].items()},
    )
    return c.compose(
        c.Plan(1, 1, ST_PP, start, end),
        results=results,
        misses=c.past_misses(results),
        figures=data["figures"],
        cover_weeks=4.0,
        cover_source="tenant_default",
        shelf=shelf,
        shelf_state="used" if shelf else "no_data",
        memory_state="used",
        currency="ZAR",
        vat_rate=0.15,
        margin_floor=None,
        line_price=None,
        as_of=date.fromisoformat(data["as_of"]),
        landed_units=landed,
        # Learned on cip from this customer's own past and shelf prices.
        endings=NINES,
    )


def test_worked_example_a_good_history():
    out = example("a", date(2026, 3, 30), date(2026, 4, 6))
    q, p = out["quantity"], out["price"]
    assert q["run_rate"]["weekly"] == pytest.approx(99.625)
    assert q["run_rate_only_units"] == 114
    assert q["expected_units"] == {"value": 149, "low": 39, "high": 313}
    assert (q["stock_at_start"], q["target_stock"]) == (670, 398)
    assert q["stock_to_add"]["value"] == 0
    # Correction 3: the design suggested 6,999, the middle of three prices. None of them sold.
    assert [(r["price"], r["outcome"]) for r in p["tried"]] == [
        (6499.0, "too_slow"),
        (6999.0, "too_slow"),
        (6999.0, "too_slow"),
    ]
    assert p["best_tried"]["price"] == 6499
    # The usual discount gives 6,768, above the 6,499 that did not clear stock. So: nothing.
    assert nothing(p)
    assert p["empty_reason"] == "6,499 did not clear stock. A lower price has not been tried."
    assert "will_not_clear" in {f["key"] for f in out["flags"]}


def test_worked_example_b_thin_history():
    out = example("b", date(2027, 1, 11), date(2027, 1, 24))
    q, p = out["quantity"], out["price"]
    assert q["run_rate"]["weekly"] == pytest.approx(8.8571)
    assert (q["run_rate"]["weeks_used"], q["run_rate"]["weeks_out_of_stock"]) == (7, 1)
    assert q["expected_units"] == {"value": 21, "low": 6, "high": 57}
    assert q["stock_at_start"] == 0
    assert q["stock_to_add"]["value"] == 52
    assert (p["tier"], p["low"], p["suggested"], p["high"]) == (
        "lower_shelf_price_here",
        29499,
        29999,
        39999,
    )
    assert p["case_count"] == 0
    assert {"thin_history", "old_data", "may_run_out"} <= {f["key"] for f in out["flags"]}
    # The 48 units due before the start, had they landed, less what sells until then.
    landed = example("b", date(2027, 1, 11), date(2027, 1, 24), landed=37.0)
    assert landed["quantity"]["stock_to_add"]["value"] == 15
