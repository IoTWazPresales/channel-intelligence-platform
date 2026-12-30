"""Past promotions measured against sell-through, and shelf prices. Reads only, once per draft.

Units come from weekly sell-through, never from the settled quantity: a stock promotion settles on
units bought. Prices come from ``line_file_values``, so a 0 that means "not in the file" is not a
price.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import median

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session, load_only

from app.models.commercial_planner import CommercialCustomerTerm
from app.models.cpor import CporCase, CporCaseLine
from app.models.dimensions import DimCustomer
from app.models.fact_customer_sellthrough import FactCustomerSellthrough as ST
from app.models.fact_customer_sellthrough import reported_units
from app.models.listing_capture import CustomerListing, ListingObservation
from app.services.cpor.intelligence_scope import where_commercial_intelligence
from app.services.cpor.line_file_values import line_srp
from app.services.cpor.planner_sellthrough import (
    _weekly_clause,
    fill_reported_weeks,
    run_rate_from_weekly,
    srp_from_price,
    weeks_in_window,
)
from app.services.cpor.planner_signals.compose import (
    DIP_WEEKS,
    NO_SALES,
    SOLD,
    TOO_SLOW,
    UNKNOWN,
    PastResult,
    past_misses,
    window_weeks,
)
from app.services.cpor.promotion_type_vocab import CUSTOMER_SELL_THROUGH, promotion_family
from app.services.lineup.cover_policy import weeks_from_term

ENDED = ("ended", "settled")
BASE_WEEKS = 8
BASE_DAYS = 84
MIN_BASE_WEEKS = 4
MIN_REPORTED = 0.75
WEEK = timedelta(days=7)

Pair = tuple[int, int]
Window = tuple[date, date]


@dataclass
class PastCase:
    """One case, customer and product, every line together."""

    case_id: int
    case_code: str
    customer_id: int
    product_id: int
    promotion_type: str
    start: date
    end: date
    prices: list[float] = field(default_factory=list)


@dataclass
class WeekRow:
    week: date
    units: float | None  # None: a row with stock only
    stock: float | None


@dataclass
class Memory:
    results: list[PastResult]
    misses: list[tuple[float, float]]


def measure(
    case: PastCase,
    *,
    rows: Sequence[WeekRow],
    prices: dict[date, float],
    customer_weeks: Sequence[date],
    promotions: Sequence[Window],
    cover_weeks: float,
) -> PastResult:
    """Uplift, dip and outcome of one past case from the weekly rows of that product there."""
    result = {
        "case_id": case.case_id,
        "case_code": case.case_code,
        "customer_id": case.customer_id,
        "product_id": case.product_id,
        "promotion_type": case.promotion_type,
        "start": case.start,
        "end": case.end,
        "prices": tuple(case.prices),
    }
    others = [w for w in promotions if w != (case.start, case.end)]
    first_day = case.start - timedelta(days=BASE_DAYS)
    last_day = case.end + WEEK * DIP_WEEKS
    near = [r for r in rows if first_day <= r.week <= last_day]
    if not near:
        return PastResult(**result)
    seen = min(r.week for r in rows)
    weeks = [w for w in customer_weeks if first_day <= w <= last_day]
    filled, _zero, _out = fill_reported_weeks(
        [(r.week, "week", "week", r.units, r.stock, None) for r in near],
        {r.week: r.units for r in near if r.units is not None},
        customer_weeks=weeks,
        first_seen=seen,
    )
    promoted = {w for window in others for w in weeks_in_window(weeks, *window)}
    before = [w for w in weeks if w + WEEK <= case.start]
    regular = [prices[w] for w in before if w in prices and w not in promoted]
    result["regular_price"] = median(regular) if regular else None
    base_weeks = {w: filled[w] for w in before if w in filled and w not in promoted}
    base, used = run_rate_from_weekly(base_weeks, BASE_WEEKS)
    if base is None or base <= 0 or used < MIN_BASE_WEEKS:
        return PastResult(**result)
    result["base_rate"] = base

    inside = weeks_in_window(weeks, case.start, case.end)
    sold_weeks = [filled[w] for w in inside if w in filled]
    wanted = max(1, round(window_weeks(case.start, case.end)))
    if len(sold_weeks) < MIN_REPORTED * wanted:
        return PastResult(**result)
    a_week = sum(sold_weeks) / len(sold_weeks)
    # Half a unit on both sides, so a promotion that sold nothing still counts as a low result.
    result["uplift"] = (a_week * wanted + 0.5) / (base * wanted + 0.5)

    after = [
        w
        for w in weeks
        if w > case.end and w < case.end + WEEK * DIP_WEEKS and w not in promoted and w in filled
    ]
    if len(after) >= DIP_WEEKS - 1:
        result["dip"] = (sum(filled[w] for w in after) + 0.5) / (base * len(after) + 0.5)

    units = a_week * window_weeks(case.start, case.end)
    counted = [r for r in near if r.stock is not None and r.week + WEEK <= case.start]
    if not counted:
        result["outcome"] = UNKNOWN
    elif units <= 0:
        result["outcome"] = NO_SALES
    else:
        last = max(counted, key=lambda r: r.week)
        since = [w for w in before if w > last.week]
        sold_since = sum(filled.get(w, 0.0) for w in since)
        reported_to = (max(since) if since else last.week) + WEEK
        gap = max(0, (case.start - reported_to).days) / 7.0
        stock = max(0.0, float(last.stock or 0) - sold_since - gap * base)
        result["outcome"] = TOO_SLOW if units < stock - cover_weeks * base else SOLD
    return PastResult(**result)


def past_cases(session: Session, *, tenant_id: str, before: date) -> list[PastCase]:
    """Ended and settled cases that ended before the date. One entry per case, customer and product."""
    rows = session.execute(
        select(CporCase, CporCaseLine)
        .join(CporCaseLine, CporCaseLine.case_id == CporCase.id)
        .options(
            load_only(
                CporCase.case_code,
                CporCase.promotion_type,
                CporCase.window_start,
                CporCase.window_end,
            ),
            load_only(
                CporCaseLine.customer_id, CporCaseLine.product_id, CporCaseLine.srp, CporCaseLine.not_in_file
            ),
        )
        .where(
            CporCase.tenant_id == tenant_id,
            where_commercial_intelligence(),
            CporCase.superseded_by_case_id.is_(None),
            CporCase.status.in_(ENDED),
            CporCase.window_end < before,
        )
        .order_by(CporCase.window_end, CporCase.id, CporCaseLine.id)
    ).all()
    found: dict[tuple[int, int, int], PastCase] = {}
    for case, line in rows:
        entry = found.setdefault(
            (int(case.id), int(line.customer_id), int(line.product_id)),
            PastCase(
                case_id=int(case.id),
                case_code=case.case_code,
                customer_id=int(line.customer_id),
                product_id=int(line.product_id),
                promotion_type=case.promotion_type,
                start=case.window_start,
                end=case.window_end,
            ),
        )
        price = line_srp(line)
        # Distributor, stock and incentive promotions never supply a price.
        if (
            price
            and price > 0
            and price not in entry.prices
            and promotion_family(case.promotion_type) == CUSTOMER_SELL_THROUGH
        ):
            entry.prices.append(price)
    return list(found.values())


def _weekly_rows(
    session: Session, *, tenant_id: str, pairs: Iterable[Pair], known_to: date
) -> dict[Pair, list[WeekRow]]:
    """Weekly units and stock per customer and product. Site rows win over chain rows."""
    wanted = sorted(set(pairs))
    if not wanted:
        return {}
    has_site = func.coalesce(func.trim(ST.site_label), "") != ""
    rows = session.execute(
        select(
            ST.customer_id,
            ST.product_id,
            ST.period_start_date,
            has_site.label("site"),
            func.sum(reported_units(ST)),
            func.sum(ST.reported_soh),
        )
        .where(
            ST.tenant_id == tenant_id,
            tuple_(ST.customer_id, ST.product_id).in_(wanted),
            _weekly_clause(),
            ST.period_start_date <= known_to,
        )
        .group_by(ST.customer_id, ST.product_id, ST.period_start_date, has_site)
    ).all()
    sites = {(int(r[0]), int(r[1])) for r in rows if r[3]}
    out: dict[Pair, list[WeekRow]] = defaultdict(list)
    for customer_id, product_id, week, site, units, stock in rows:
        pair = (int(customer_id), int(product_id))
        if pair in sites and not site:
            continue
        out[pair].append(WeekRow(week, None if units is None else float(units), None if stock is None else float(stock)))
    return out


def _weekly_prices(
    session: Session,
    *,
    tenant_id: str,
    pairs: Iterable[Pair],
    known_to: date,
    vat_rate: float | None,
) -> dict[Pair, dict[date, float]]:
    """Reported price including VAT per week: the row with the most units, as the planner does."""
    wanted = sorted(set(pairs))
    if not wanted:
        return {}
    rows = session.execute(
        select(
            ST.customer_id, ST.product_id, ST.period_start_date, ST.unit_sell_price, ST.vat_basis
        )
        .where(
            ST.tenant_id == tenant_id,
            tuple_(ST.customer_id, ST.product_id).in_(wanted),
            _weekly_clause(),
            ST.unit_sell_price > 0,
            ST.period_start_date <= known_to,
        )
        .distinct(ST.customer_id, ST.product_id, ST.period_start_date)
        .order_by(
            ST.customer_id,
            ST.product_id,
            ST.period_start_date,
            ST.units_sold.desc(),
            ST.id.desc(),
        )
    ).all()
    out: dict[Pair, dict[date, float]] = defaultdict(dict)
    for customer_id, product_id, week, price, basis in rows:
        shelf, _reason = srp_from_price(float(price), basis, vat_rate)
        if shelf:
            out[(int(customer_id), int(product_id))][week] = shelf
    return out


def load_memory(
    session: Session, *, tenant_id: str, as_of: date, vat_rate: float | None
) -> Memory:
    """Every past result known on ``as_of``. Later cases and later weeks are not read."""
    cases = past_cases(session, tenant_id=tenant_id, before=as_of)
    if not cases:
        return Memory([], [])
    known_to = as_of - timedelta(days=6)
    pairs = {(c.customer_id, c.product_id) for c in cases}
    customers = sorted({c.customer_id for c in cases})
    rows = _weekly_rows(session, tenant_id=tenant_id, pairs=pairs, known_to=known_to)
    prices = _weekly_prices(
        session,
        tenant_id=tenant_id,
        pairs={(c.customer_id, c.product_id) for c in cases if c.prices},
        known_to=known_to,
        vat_rate=vat_rate,
    )
    customer_weeks: dict[int, list[date]] = defaultdict(list)
    for customer_id, week in session.execute(
        select(ST.customer_id, ST.period_start_date)
        .where(
            ST.tenant_id == tenant_id,
            ST.customer_id.in_(customers),
            _weekly_clause(),
            ST.period_start_date <= known_to,
        )
        .distinct()
    ).all():
        customer_weeks[int(customer_id)].append(week)
    cover = {
        int(term.customer_id): weeks_from_term(term)[0]
        for term in session.scalars(
            select(CommercialCustomerTerm).where(CommercialCustomerTerm.customer_id.in_(customers))
        ).all()
    }
    default_cover = weeks_from_term(None)[0]
    promotions: dict[Pair, list[Window]] = defaultdict(list)
    for c in cases:
        if promotion_family(c.promotion_type) == CUSTOMER_SELL_THROUGH:
            promotions[(c.customer_id, c.product_id)].append((c.start, c.end))
    results = [
        measure(
            c,
            rows=rows.get((c.customer_id, c.product_id), []),
            prices=prices.get((c.customer_id, c.product_id), {}),
            customer_weeks=sorted(customer_weeks.get(c.customer_id, [])),
            promotions=promotions[(c.customer_id, c.product_id)],
            cover_weeks=cover.get(c.customer_id, default_cover),
        )
        for c in cases
    ]
    return Memory(results, past_misses(results))


def price_points(
    session: Session, *, tenant_id: str, as_of: date, results: Iterable[PastResult]
) -> dict[int, set[float]]:
    """Every different past promotion price and shelf price per customer, to learn price endings."""
    out: dict[int, set[float]] = defaultdict(set)
    for result in results:
        if result.is_customer_promotion:
            out[result.customer_id].update(result.prices)
    for customer_id, price in session.execute(
        select(CustomerListing.customer_id, ListingObservation.extracted_price)
        .join(ListingObservation, ListingObservation.listing_id == CustomerListing.id)
        .join(DimCustomer, DimCustomer.id == CustomerListing.customer_id)
        .where(
            DimCustomer.tenant_id == tenant_id,
            ListingObservation.parse_status == "ok",
            ListingObservation.extracted_price > 0,
            ListingObservation.buy_box_own.isnot(False),
            ListingObservation.fetched_at >= as_of - timedelta(days=365),
            ListingObservation.fetched_at < as_of + timedelta(days=1),
        )
        .distinct()
    ).all():
        out[int(customer_id)].add(float(price))
    return dict(out)


def shelf_prices(
    session: Session, *, customer_id: int, product_ids: Iterable[int], as_of: date
) -> dict[int, list[tuple[date, float]]]:
    """Daily shelf prices of the listing seen most recently, for each product, over 12 months."""
    ids = sorted({int(p) for p in product_ids})
    if not ids:
        return {}
    rows = session.execute(
        select(
            CustomerListing.product_id,
            ListingObservation.listing_id,
            ListingObservation.fetched_at,
            ListingObservation.extracted_price,
        )
        .join(ListingObservation, ListingObservation.listing_id == CustomerListing.id)
        .where(
            CustomerListing.customer_id == int(customer_id),
            CustomerListing.product_id.in_(ids),
            ListingObservation.parse_status == "ok",
            ListingObservation.extracted_price > 0,
            # Another seller's offer on a marketplace page is not this customer's price.
            ListingObservation.buy_box_own.isnot(False),
            ListingObservation.fetched_at >= as_of - timedelta(days=365),
            ListingObservation.fetched_at < as_of + timedelta(days=1),
        )
        .order_by(ListingObservation.fetched_at)
    ).all()
    by_listing: dict[tuple[int, int], dict[date, float]] = defaultdict(dict)
    for product_id, listing_id, at, price in rows:
        by_listing[(int(product_id), int(listing_id))][at.date()] = float(price)
    out: dict[int, list[tuple[date, float]]] = {}
    for (product_id, _listing), days in by_listing.items():
        series = sorted(days.items())
        if product_id not in out or series[-1][0] > out[product_id][-1][0]:
            out[product_id] = series
    return out
