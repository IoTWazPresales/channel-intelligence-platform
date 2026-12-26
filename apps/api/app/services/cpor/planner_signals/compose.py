"""Suggested price and quantity for one planned line. Pure functions: no database access.

Method: docs/specs/PLANNER_INTELLIGENCE.md section 3. Everything here is a suggestion with its
evidence. A flag never blocks, and a figure without evidence is None with a plain reason.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cached_property
from statistics import median, median_low
from typing import Any

from app.services.cpor.promotion_type_vocab import (
    CUSTOMER_SELL_THROUGH,
    is_stock_purchase_type,
    promotion_family,
)

VERSION = "planner-signals.v1"

# A group of this many past results moves the estimate halfway to its own median.
CAUTION_RESULTS = 15
MIN_PAST_RESULTS = 10
MIN_SIMILAR_SIZE = 20
MIN_DISCOUNTS = 3
SIZE_BANDS = (5.0, 20.0)
DIP_WEEKS = 4
# A figure whose newest input is older than this is flagged. It is still used.
OLD_DATA_DAYS = 28
LOWER_PRICE_DAYS = 14
# A price ending counts once this many different prices use it, and at least half as many as the
# most used one. Different prices, so one price repeated on many pages or days counts once.
MIN_ENDING_PRICES = 3

SOLD = "sold"
TOO_SLOW = "too_slow"
NO_SALES = "no_sales"
UNKNOWN = "unknown"

TIER_TRIED = "tried_here"
TIER_SHELF = "lower_shelf_price_here"
TIER_DISCOUNT = "usual_discount"

BASIS_EXPECTED = "expected_units"
BASIS_STOCK = "stock_to_add"

NO_PRICE_EVIDENCE = "No price evidence"
NOT_ENOUGH = "Not enough past promotions to learn from"
DID_NOT_CLEAR = "Best tried, did not clear stock"

_STEP_LABEL = {
    "all": "All past promotions, every type",
    "type": "Same promotion type",
    "customer": "Same customer",
    "customer_type": "Same customer and type",
    "customer_product": "Same customer and product",
}


@dataclass(frozen=True)
class PastResult:
    """One past case and one product: units over all its lines, against the run rate before it."""

    case_id: int
    case_code: str
    customer_id: int
    product_id: int
    promotion_type: str
    start: date
    end: date
    base_rate: float | None = None
    uplift: float | None = None
    dip: float | None = None
    outcome: str = UNKNOWN
    # One entry per different price on the case. Prices are never averaged.
    prices: tuple[float, ...] = ()
    regular_price: float | None = None

    @cached_property
    def is_customer_promotion(self) -> bool:
        return promotion_family(self.promotion_type) == CUSTOMER_SELL_THROUGH

    @property
    def weeks(self) -> float:
        return window_weeks(self.start, self.end)


@dataclass(frozen=True)
class Plan:
    customer_id: int
    product_id: int
    promotion_type: str
    start: date
    end: date

    @property
    def weeks(self) -> float:
        return window_weeks(self.start, self.end)


def window_weeks(start: date, end: date) -> float:
    return max(1, (end - start).days + 1) / 7.0


def quantity_basis(promotion_type: str | None) -> str | None:
    """Which of the two quantities fills the case estimate. None: the planner chooses."""
    if promotion_family(promotion_type) == CUSTOMER_SELL_THROUGH:
        return BASIS_EXPECTED
    if is_stock_purchase_type(promotion_type):
        return BASIS_STOCK
    return None


def _same_type(a: str, b: str) -> bool:
    return " ".join(a.lower().split()) == " ".join(b.lower().split())


def _groups(plan: Plan, results: Sequence[PastResult]) -> list[tuple[str, list[PastResult]]]:
    """Widest to narrowest. Only the widest holds distributor, stock and incentive promotions."""
    customer_promotions = [r for r in results if r.is_customer_promotion]
    same_type = [r for r in customer_promotions if _same_type(r.promotion_type, plan.promotion_type)]
    here = [r for r in customer_promotions if r.customer_id == plan.customer_id]
    steps = [
        ("all", list(results)),
        ("type", same_type),
        ("customer", here),
        ("customer_type", [r for r in here if _same_type(r.promotion_type, plan.promotion_type)]),
        ("customer_product", [r for r in here if r.product_id == plan.product_id]),
    ]
    out: list[tuple[str, list[PastResult]]] = []
    for name, group in steps:
        # The same results under a second name are not more evidence.
        if out and group and [id(r) for r in group] == [id(r) for r in out[-1][1]]:
            out.pop()
        out.append((name, group))
    return out


def learn(
    plan: Plan, results: Sequence[PastResult], value: Callable[[PastResult], float | None]
) -> dict[str, Any]:
    """A cautious ratio: from 1.0 toward each narrower group's median, on a log scale."""
    known = [r for r in results if (value(r) or 0) > 0]
    if len(known) < MIN_PAST_RESULTS:
        return {"value": 1.0, "learned": False, "steps": [], "results": len(known)}
    current = 0.0
    steps: list[dict[str, Any]] = []
    for name, group in _groups(plan, known):
        logs = [math.log(float(value(r))) for r in group]  # type: ignore[arg-type]
        n = len(logs)
        before = current
        middle = median(logs) if logs else None
        if middle is not None:
            current = (n * middle + CAUTION_RESULTS * current) / (n + CAUTION_RESULTS)
        steps.append(
            {
                "group": name,
                "label": _STEP_LABEL[name],
                "results": n,
                "cases": len({r.case_id for r in group}),
                "median": None if middle is None else round(math.exp(middle), 4),
                "after": round(math.exp(current), 4),
                "moved": abs(current - before),
            }
        )
    top = max(steps, key=lambda s: s["moved"])
    for step in steps:
        step["most_effect"] = step is top
        del step["moved"]
    return {"value": math.exp(current), "learned": True, "steps": steps, "results": len(known)}


def _uplift(result: PastResult) -> float | None:
    return result.uplift


def past_misses(results: Sequence[PastResult]) -> list[tuple[float, float]]:
    """(expected units, log of actual over expected), each learned only from cases already ended."""
    known = sorted((r for r in results if (r.uplift or 0) > 0), key=lambda r: r.end)
    out: list[tuple[float, float]] = []
    for r in known:
        earlier = [e for e in known if e.end < r.start]
        got = learn(
            Plan(r.customer_id, r.product_id, r.promotion_type, r.start, r.end), earlier, _uplift
        )
        if got["learned"]:
            expected = float(r.base_rate or 0) * r.weeks * got["value"]
            out.append((expected, math.log(float(r.uplift or 0)) - math.log(got["value"])))
    return out


def _band(units: float) -> int:
    return sum(units >= edge for edge in SIZE_BANDS)


def percentile(values: Iterable[float], share: float) -> float:
    ordered = sorted(values)
    at = (len(ordered) - 1) * share
    low = math.floor(at)
    high = math.ceil(at)
    return ordered[low] + (ordered[high] - ordered[low]) * (at - low)


def miss_range(
    misses: Sequence[tuple[float, float]], expected: float
) -> tuple[float, float] | None:
    """Middle 80% of past misses as factors. Similar sizes when there are enough of them."""
    similar = [m for size, m in misses if _band(size) == _band(expected)]
    use = similar if len(similar) >= MIN_SIMILAR_SIZE else [m for _, m in misses]
    if len(use) < MIN_PAST_RESULTS:
        return None
    # The range always holds the estimate itself.
    return min(1.0, math.exp(percentile(use, 0.1))), max(1.0, math.exp(percentile(use, 0.9)))


def suggest_quantity(
    plan: Plan,
    *,
    results: Sequence[PastResult],
    misses: Sequence[tuple[float, float]],
    figures: dict[str, Any],
    cover_weeks: float | None,
    cover_source: str | None = None,
    landed_units: float = 0.0,
) -> dict[str, Any]:
    """Units expected to sell in the window, and stock to add. Both, always."""
    rate = figures.get("weekly_rate")
    basis = quantity_basis(plan.promotion_type)
    uplift = learn(plan, results, _uplift)
    dip = learn(plan, results, lambda r: r.dip)
    # Only a dip counts: sales that stayed high afterwards are no reason to refill more.
    dip["value"] = min(1.0, float(dip["value"]))
    factor = float(uplift["value"])
    out: dict[str, Any] = {
        "basis": basis,
        "window_weeks": round(plan.weeks, 4),
        "expected_units": {"value": None, "low": None, "high": None},
        "run_rate_only_units": None,
        "stock_to_add": {"value": None, "low": None, "high": None},
        "stock_at_start": None,
        "target_stock": None,
        "target_cover_weeks": cover_weeks,
        "target_cover_source": cover_source,
        "net_gain_units": None,
        "run_rate": {
            "weekly": None if rate is None else round(float(rate), 4),
            "weeks_used": int(figures.get("weeks_used") or 0),
            "weeks_out_of_stock": int(figures.get("weeks_out_of_stock") or 0),
            "weeks_in_promotion": int(figures.get("weeks_in_promotion") or 0),
            "inside_promotion": bool(figures.get("run_rate_inside_promotion")),
            "thin": bool(figures.get("thin_run_rate")),
            "as_of": figures.get("customer_last_week"),
        },
        "uplift": {
            "value": round(factor, 4),
            "low": None,
            "high": None,
            "results": uplift["results"],
            "steps": uplift["steps"],
            "reason": None if uplift["learned"] else NOT_ENOUGH,
        },
        "dip_factor": round(float(dip["value"]), 4) if dip["learned"] else None,
        "empty_reason": None,
        "stock_empty_reason": None,
    }
    if rate is None:
        reason = "No weekly sell-through for this product at this customer"
        out["empty_reason"] = out["stock_empty_reason"] = reason
        return out
    rate = float(rate)
    plain = rate * plan.weeks
    expected = plain * factor
    spread = miss_range(misses, expected) if uplift["learned"] else None
    low = expected * spread[0] if spread else None
    high = expected * spread[1] if spread else None
    if spread:
        out["uplift"]["low"] = round(factor * spread[0], 4)
        out["uplift"]["high"] = round(factor * spread[1], 4)
    out["run_rate_only_units"] = round(plain)
    out["expected_units"] = _whole(expected, low, high)
    if dip["learned"]:
        lost = (1.0 - float(dip["value"])) * rate * DIP_WEEKS
        out["net_gain_units"] = round(expected - plain - lost)

    stock = figures.get("soh_units")
    if stock is None:
        out["stock_empty_reason"] = "No reported stock for this product at this customer"
        return out
    if not cover_weeks:
        out["stock_empty_reason"] = "No target cover for this customer"
        return out
    at_start = stock_at_start(figures, plan.start) + float(landed_units)
    target = float(cover_weeks) * rate * float(dip["value"])

    def add(units: float | None) -> float | None:
        return None if units is None else max(0.0, units + target - at_start)

    out["stock_at_start"] = round(at_start)
    out["target_stock"] = round(target)
    out["stock_to_add"] = _whole(add(expected) or 0.0, add(low), add(high))
    return out


def stock_at_start(figures: dict[str, Any], start: date) -> float:
    """Last reported stock, less units reported sold since, less the run rate up to the start."""
    stock = float(figures.get("soh_units") or 0.0) - float(figures.get("units_since_stock") or 0.0)
    last = figures.get("customer_last_week")
    if last:
        reported_to = date.fromisoformat(str(last)[:10]) + timedelta(days=7)
        gap = max(0, (start - reported_to).days) / 7.0
        stock -= gap * float(figures.get("weekly_rate") or 0.0)
    return max(0.0, stock)


@dataclass(frozen=True)
class PriceEndings:
    """How shop prices end here: the last two digits and the cents, as 99.0 for 6,499."""

    values: tuple[float, ...]
    source: str  # "customer" or "all"


def price_endings(
    prices: Mapping[int, Iterable[float]], customer_id: int
) -> PriceEndings | None:
    """Usual endings of this customer's past and shelf prices, else of every customer's."""

    def usual(values: Iterable[float]) -> tuple[float, ...]:
        counts = Counter(round(v % 100, 2) for v in {round(float(v), 2) for v in values} if v > 0)
        top = max(counts.values(), default=0)
        return tuple(
            sorted(e for e, n in counts.items() if n >= MIN_ENDING_PRICES and 2 * n >= top)
        )

    own = usual(prices.get(customer_id, ()))
    if own:
        return PriceEndings(own, "customer")
    every = usual(v for values in prices.values() for v in values)
    return PriceEndings(every, "all") if every else None


def round_down(price: float, endings: PriceEndings | None) -> float | None:
    """The highest price at or under this one with a usual ending. None: there is none."""
    if endings is None:
        return None
    found = [
        round(math.floor((price - ending) / 100 + 1e-9) * 100 + ending, 2)
        for ending in endings.values
    ]
    return max((p for p in found if p > 0), default=None)


def _price_text(price: float) -> str:
    return f"{price:,.0f}" if float(price).is_integer() else f"{price:,.2f}"


def _failed_price(tried: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The lowest price that did not clear stock, unless one as high or higher sold after it."""
    sold = [row for row in tried if row["outcome"] == SOLD]
    failed = [
        row
        for row in tried
        if row["outcome"] in (TOO_SLOW, NO_SALES)
        and not any(s["price"] >= row["price"] and s["to"] > row["to"] for s in sold)
    ]
    return min(failed, key=lambda row: row["price"], default=None)


def _whole(value: float, low: float | None, high: float | None) -> dict[str, int | None]:
    return {
        "value": round(value),
        "low": None if low is None else round(low),
        "high": None if high is None else round(high),
    }


def suggest_price(
    plan: Plan,
    *,
    results: Sequence[PastResult],
    shelf: dict[str, Any] | None,
    regular_price: float | None,
    currency: str | None,
    as_of: date,
    endings: PriceEndings | None = None,
) -> dict[str, Any]:
    """The first source with data: prices that sold here, lower shelf prices, the usual discount.

    No tier, and no end of its range, reaches a price that did not clear stock here in the last
    12 months, unless a price as high or higher sold here after that. A source that would is passed
    over; it is not lowered, because nothing shows that a lower price works.
    """
    year_ago = as_of - timedelta(days=365)
    here = sorted(
        (
            r
            for r in results
            if r.is_customer_promotion
            and r.customer_id == plan.customer_id
            and r.product_id == plan.product_id
            and r.prices
            and r.end >= year_ago
        ),
        key=lambda r: r.start,
        reverse=True,
    )
    tried = [
        {
            "case_id": r.case_id,
            "case_code": r.case_code,
            "price": price,
            "from": r.start.isoformat(),
            "to": r.end.isoformat(),
            "uplift": None if r.uplift is None else round(r.uplift, 2),
            "outcome": r.outcome,
            "several_prices": len(r.prices) > 1,
        }
        for r in here
        for price in r.prices
    ]
    out: dict[str, Any] = {
        "suggested": None,
        "low": None,
        "high": None,
        "currency": currency,
        "vat": "incl",
        "tier": None,
        "case_count": len(here),
        "regular_price": regular_price,
        "tried": tried,
        "best_tried": None,
        # The lowest price that did not clear stock. Everything suggested is under it.
        "must_be_under": None,
        "limit_note": None,
        "rounding_note": None,
        "evidence": None,
        "empty_reason": None,
    }
    failed = _failed_price(tried)
    limit = math.inf if failed is None else float(failed["price"])
    if failed is not None:
        out["must_be_under"] = limit

    def shop(price: float) -> float:
        return round_down(price, endings) or round(price, 2)

    def answer(tier: str, price: float, low: float, high: float, evidence: str) -> bool:
        """Fill in the suggestion. False: this source is at or above a price that failed here."""
        shown = shop(price)
        if shown >= limit:
            return False
        top = shop(high)
        if failed is not None and top >= limit:
            top = max(shown, round_down(limit - 0.01, endings) or shown)
            out["limit_note"] = (
                f"Kept under {_price_text(limit)}, which did not clear stock here "
                f"on {failed['case_code']}"
            )
        out.update(
            tier=tier,
            suggested=shown,
            low=min(shop(low), shown),
            high=top,
            evidence=evidence,
        )
        if endings is None or round_down(price, endings) is None:
            out["rounding_note"] = "Not rounded: no past or shelf prices show how prices end here"
        elif shown != round(price, 2):
            ends = " or ".join(f"{e:05.2f}".removesuffix(".00") for e in endings.values)
            whose = "here" if endings.source == "customer" else "at all customers"
            out["rounding_note"] = (
                f"Rounded down from {_price_text(round(price))}: "
                f"prices {whose} usually end in {ends}"
            )
        return True

    sold = [row["price"] for row in tried if row["outcome"] == SOLD and row["price"] < limit]
    if sold:
        # The lower middle one, so the suggestion starts from a price that was really used.
        many = "" if len(sold) == 1 else "s"
        answer(
            TIER_TRIED,
            median_low(sold),
            min(sold),
            max(sold),
            f"Middle of {len(sold)} price{many} that sold here in the last 12 months",
        )
        return out
    scored = [row for row in tried if row["uplift"] is not None]
    if any(row["outcome"] in (TOO_SLOW, NO_SALES) for row in tried):
        best = max(
            (r for r in scored if r["outcome"] in (TOO_SLOW, NO_SALES)),
            key=lambda row: row["uplift"],
            default=None,
        )
        if best is not None:
            out["best_tried"] = {**best, "note": DID_NOT_CLEAR}
    if shelf and answer(
        TIER_SHELF,
        shelf["price"],
        shelf["low"],
        shelf["current"],
        f"Shelf price seen here from {shelf['from']} to {shelf['to']} while units sold. "
        f"The price now is {shelf['current']:,.0f}",
    ):
        return out
    discount = usual_discount(plan, results)
    if regular_price and discount:
        whose = "this customer" if discount["group"] == "customer" else "all customers"
        if answer(
            TIER_DISCOUNT,
            regular_price * (1 - discount["value"]),
            regular_price * (1 - discount["high"]),
            regular_price * (1 - discount["low"]),
            f"Regular price less {discount['value']:.0%}, the middle discount of "
            f"{discount['results']} past prices at {whose}",
        ):
            return out
    if failed is None:
        out["empty_reason"] = NO_PRICE_EVIDENCE
    else:
        lower = any(row["price"] < limit for row in tried)
        out["empty_reason"] = f"{_price_text(limit)} did not clear stock. " + (
            "A lower price was tried, but is not known to have cleared it."
            if lower
            else "A lower price has not been tried."
        )
    return out


def usual_discount(plan: Plan, results: Sequence[PastResult]) -> dict[str, Any] | None:
    """Middle discount of past customer promotions: this customer first, then every customer."""

    def cuts(rows: Iterable[PastResult]) -> list[float]:
        return [
            1 - price / r.regular_price
            for r in rows
            if r.regular_price
            for price in r.prices
            # A price at or above the reported one shows no discount: the report was already lower.
            if 0 < price < r.regular_price
        ]

    promotions = [r for r in results if r.is_customer_promotion]
    for group, rows in (
        ("customer", [r for r in promotions if r.customer_id == plan.customer_id]),
        ("all", promotions),
    ):
        found = cuts(rows)
        if len(found) >= MIN_DISCOUNTS:
            return {
                "group": group,
                "results": len(found),
                "value": median(found),
                "low": percentile(found, 0.1),
                "high": percentile(found, 0.9),
            }
    return None


def lower_shelf_price(
    observations: Sequence[tuple[date, float]], weekly_units: dict[date, float]
) -> dict[str, Any] | None:
    """The latest stretch of 14 days or more under today's shelf price, while units sold."""
    if not observations:
        return None
    ordered = sorted(observations)
    current = ordered[-1][1]
    stretches: list[list[tuple[date, float]]] = [[]]
    for day, price in ordered:
        if price < current:
            stretches[-1].append((day, price))
        elif stretches[-1]:
            stretches.append([])
    for stretch in reversed([s for s in stretches if s]):
        first, last = stretch[0][0], stretch[-1][0]
        if (last - first).days < LOWER_PRICE_DAYS:
            continue
        units = sum(u for week, u in weekly_units.items() if first <= week <= last)
        if units <= 0:
            continue
        return {
            "price": stretch[-1][1],
            "low": min(p for _, p in stretch),
            "current": current,
            "from": first.isoformat(),
            "to": last.isoformat(),
            "units": round(units),
            "as_of": ordered[-1][0].isoformat(),
        }
    return None


def _flag(key: str, severity: str, text: str) -> dict[str, Any]:
    return {"key": key, "severity": severity, "text": text, "blocks": False}


def build_flags(
    *,
    price: dict[str, Any],
    quantity: dict[str, Any],
    line_price: float | None,
    cost: float | None,
    vat_rate: float | None,
    margin_floor: float | None,
    as_of: date,
) -> list[dict[str, Any]]:
    """Warnings for the planner. None of them stops anything."""
    flags: list[dict[str, Any]] = []
    at = line_price if line_price else price.get("suggested")
    if at and cost and vat_rate is not None:
        ex_vat = float(at) / (1 + float(vat_rate))
        margin = 1 - float(cost) / ex_vat
        if ex_vat < float(cost):
            flags.append(
                _flag(
                    "below_cost",
                    "warning",
                    f"{at:,.0f} is {ex_vat:,.0f} excluding VAT, under the cost of {cost:,.0f}",
                )
            )
        if margin_floor is not None and margin < float(margin_floor):
            flags.append(
                _flag(
                    "below_margin_floor",
                    "warning",
                    f"Dealer margin at {at:,.0f} is {margin:.1%}, under your floor of "
                    f"{float(margin_floor):.1%}",
                )
            )
    expected = quantity["expected_units"]
    start_stock = quantity["stock_at_start"]
    if start_stock is not None and expected["value"] is not None:
        left = start_stock - expected["value"]
        if left > (quantity["target_stock"] or 0):
            flags.append(
                _flag(
                    "will_not_clear",
                    "warning",
                    f"About {left:,} units would be left. The target is "
                    f"{quantity['target_stock']:,}",
                )
            )
        if (expected["high"] or expected["value"]) > start_stock:
            flags.append(
                _flag(
                    "may_run_out",
                    "warning",
                    f"Up to {expected['high'] or expected['value']:,} could sell. About "
                    f"{start_stock:,} would be in stock at the start",
                )
            )
    rate = quantity["run_rate"]
    if rate["weekly"] is not None and rate["thin"]:
        flags.append(
            _flag("thin_run_rate", "info", f"Run rate rests on {rate['weeks_used']} weeks only")
        )
    if rate["inside_promotion"]:
        flags.append(
            _flag(
                "run_rate_inside_promotion",
                "info",
                "Every recent week was inside a promotion, so the run rate may be high",
            )
        )
    if not any(
        step["results"] for step in quantity["uplift"]["steps"] if step["group"] == "customer_product"
    ):
        flags.append(
            _flag("thin_history", "info", "No past promotion of this product at this customer")
        )
    if rate["as_of"]:
        last = date.fromisoformat(str(rate["as_of"])[:10])
        age = (as_of - last).days
        if age > OLD_DATA_DAYS:
            flags.append(
                _flag("old_data", "warning", f"Latest sell-through week is {last}, {age} days ago")
            )
    return flags


def compose(
    plan: Plan,
    *,
    results: Sequence[PastResult],
    misses: Sequence[tuple[float, float]],
    figures: dict[str, Any],
    cover_weeks: float | None,
    cover_source: str | None,
    shelf: dict[str, Any] | None,
    shelf_state: str,
    memory_state: str,
    currency: str | None,
    vat_rate: float | None,
    margin_floor: float | None,
    line_price: float | None,
    as_of: date,
    landed_units: float = 0.0,
    endings: PriceEndings | None = None,
) -> dict[str, Any]:
    price = suggest_price(
        plan,
        results=results,
        shelf=shelf,
        regular_price=figures.get("srp"),
        currency=currency,
        as_of=as_of,
        endings=endings,
    )
    quantity = suggest_quantity(
        plan,
        results=results,
        misses=misses,
        figures=figures,
        cover_weeks=cover_weeks,
        cover_source=cover_source,
        landed_units=landed_units,
    )
    if memory_state == "failed":
        failed = "Past promotions could not be read. Try again"
        quantity["uplift"]["reason"] = failed
        if price["suggested"] is None:
            price["empty_reason"] = failed
    elif shelf_state == "failed" and price["suggested"] is None:
        price["empty_reason"] = "Shelf prices could not be read. Try again"
    flags = build_flags(
        price=price,
        quantity=quantity,
        line_price=line_price,
        cost=figures.get("cost"),
        vat_rate=vat_rate,
        margin_floor=margin_floor,
        as_of=as_of,
    )
    if memory_state == "failed":
        flags = [f for f in flags if f["key"] != "thin_history"]
    rate = figures.get("weekly_rate")
    learned = quantity["uplift"]["results"]
    signals = [
        {
            "key": "sell_through",
            "state": "no_data" if rate is None else "used",
            "effect": "run_rate",
            "value": None if rate is None else round(float(rate), 2),
            "unit": "units_a_week",
            "source": "fact_customer_sellthrough",
            "as_of": figures.get("customer_last_week"),
            "reason": quantity["empty_reason"],
        },
        {
            "key": "past_promotions",
            "state": "failed"
            if memory_state == "failed"
            else ("used" if learned >= MIN_PAST_RESULTS else "no_data"),
            "effect": "uplift",
            "value": learned,
            "unit": "past_results",
            "source": "cpor_case",
            "as_of": None,
            "reason": quantity["uplift"]["reason"],
        },
        {
            "key": "stock",
            "state": "no_data" if figures.get("soh_units") is None else "used",
            "effect": "stock_at_start",
            "value": figures.get("soh_units"),
            "unit": "units",
            "source": "fact_customer_sellthrough",
            "as_of": figures.get("soh_as_of"),
            "reason": quantity["stock_empty_reason"],
        },
        {
            "key": "shelf_price",
            "state": shelf_state,
            "effect": "price",
            "value": (shelf or {}).get("price"),
            "unit": currency,
            "source": "listing_observation",
            "as_of": (shelf or {}).get("as_of"),
            "reason": None
            if shelf
            else (
                "Shelf prices could not be read"
                if shelf_state == "failed"
                else "No lower shelf price seen here for 14 days or more"
            ),
        },
        {
            "key": "inbound",
            "state": "not_checked",
            "effect": "stock_at_start",
            "value": None,
            "unit": "units",
            "source": "fact_inbound_shipment",
            "as_of": None,
            "reason": "Deliveries before the start are not read yet",
        },
    ]
    return {
        "version": VERSION,
        "price": price,
        "quantity": quantity,
        "signals": signals,
        "flags": flags,
    }
