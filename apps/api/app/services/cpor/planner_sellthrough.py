"""Customer sell-through is the base of every promotion planner figure (Warren 2026-11-19).

Past promotions and shelf prices may adjust it since 2026-12-26: see ``planner_signals``.

Price, cost, stock and run rate for the planner come from ``fact_customer_sellthrough``
for one customer and one product: units sold, ``unit_sell_price``, ``unit_cost``, ``unit_mac``
and ``reported_soh``. Line-ups, demand forecasts, shopper listings, competitor prices, distributor
cover, shipments, buy plans, distributor sell-out, SKU assumptions and earlier cases are not read
here and are not a fallback. A figure sell-through does not carry is returned as ``None`` with a
reason; it is never filled from another source and never replaced by a zero.

Definitions (one place, so every planner path agrees):

* **Run rate**: mean weekly units over the customer's most recent reported weeks. The window is
  ``run_rate_weeks()`` (default 8, env ``PLANNER_SELLTHROUGH_RUN_RATE_WEEKS``). "Reported weeks"
  are the distinct weekly periods the customer has sent, counted back from its own latest week,
  so a customer whose last file is old still has a run rate. Site rows in one week add up; when
  any row names a site, chain rows with no site are the collapsed grain and are left out.
  A reported week with no row for the product counts as zero once the product has been seen there,
  except when the last stock reported before it was under one week of sales: then the product was
  out of stock and the week is left out. Weeks inside a customer promotion of the same product
  there are left out too, unless that leaves none. Under ``THIN_RUN_RATE_WEEKS`` weeks the rate is
  ``thin``.
  A product with no row at all in the window has no run rate.
* **Stock**: each site's latest ``reported_soh`` inside the same window, counted once.
* **Cover**: stock divided by the run rate. Missing when the run rate is zero or unknown.
* **Price**: ``unit_sell_price`` of the latest reported week that has a positive price. When
  several sites report that week, the row with the most units sold is used.
* **SRP** (Opus R-04): the price as VAT-inclusive shelf price, which is what ``CporCaseLine.srp``
  and the waterfall expect. Incl-VAT prices are used as reported. Ex-VAT prices are grossed up
  by the tenant's own VAT rate; with no rate set the SRP is missing (``vat_rate_not_configured``).
  A price whose VAT basis is unknown gives no SRP (``price_vat_basis_unknown``).
* **Cost**: ``unit_mac`` of the latest reported week that has a positive ``unit_mac`` or
  ``unit_cost``; ``unit_cost`` when that week's ``unit_mac`` is missing or not positive.
* **Expected units**: run rate times the planning horizon in weeks.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models.cpor import CporCase, CporCaseLine
from app.models.fact_customer_sellthrough import FactCustomerSellthrough as ST
from app.models.fact_customer_sellthrough import reported_units
from app.services.commercial_tenant_profile import _env_int
from app.services.cpor.promotion_type_vocab import CUSTOMER_SELL_THROUGH, promotion_family
from app.services.store_dc.rules import is_weekly, norm_label, weekly_rate, weeks_of_cover

RUN_RATE_WEEKS_ENV = "PLANNER_SELLTHROUGH_RUN_RATE_WEEKS"
DEFAULT_RUN_RATE_WEEKS = 8
MAX_RUN_RATE_WEEKS = 52
THIN_RUN_RATE_WEEKS = 4

VOLUME_SOURCE = "customer_sellthrough_run_rate"
SOURCE_LABEL = "customer_sellthrough"

# Reasons a figure is missing. The planner screens show these as "Not available yet".
NO_SELLTHROUGH = "no_customer_sellthrough"
NO_WEEKLY = "no_weekly_sellthrough_reported"
NO_PRICE = "no_positive_unit_sell_price_reported"
NO_COST = "no_unit_mac_or_unit_cost_reported"
NO_SOH = "no_reported_stock"
NO_RATE = "run_rate_is_zero"
NO_CUSTOMER = "no_customer"
PRICE_VAT_UNKNOWN = "price_vat_basis_unknown"
VAT_RATE_UNSET = "vat_rate_not_configured"


def _vat_kind(basis: Any) -> str:
    from app.services.cpor.customer_soh_check import _vat_kind as kind

    return kind(None if basis is None else str(basis))


def srp_from_price(
    price: float | None, vat_basis: Any, vat_rate: float | None
) -> tuple[float | None, str | None]:
    """VAT-inclusive SRP from a reported price, or (None, reason). Never guesses a rate."""
    if price is None:
        return None, None
    kind = _vat_kind(vat_basis)
    if kind == "inc":
        return float(price), None
    if kind == "unknown":
        return None, PRICE_VAT_UNKNOWN
    if vat_rate is None:
        return None, VAT_RATE_UNSET
    return round(float(price) * (1.0 + float(vat_rate)), 4), None


def run_rate_weeks() -> int:
    """Run-rate window in reported weeks: env / settings, default 8, bounded 1..52."""
    return _env_int(RUN_RATE_WEEKS_ENV, DEFAULT_RUN_RATE_WEEKS, lo=1, hi=MAX_RUN_RATE_WEEKS)


def _positive(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _iso(value: Any) -> str | None:
    return (
        value.isoformat()
        if hasattr(value, "isoformat")
        else (None if value is None else str(value))
    )


def weekly_units_and_stock(
    rows: Iterable[Any],
) -> tuple[dict[Any, float], dict[str, tuple[Any, float]]]:
    """Weekly units and latest site stock from (period, grain, kind, units, soh, site)."""
    rows = list(rows)
    weekly: dict[Any, float] = {}
    latest_soh: dict[str, tuple[Any, float]] = {}
    has_sites = any(norm_label(row[5]) for row in rows)
    for row in rows:
        period, grain, kind, units, soh, site = row[0], row[1], row[2], row[3], row[4], row[5]
        site_key = norm_label(site)
        if has_sites and not site_key:
            continue
        if soh is not None:
            previous = latest_soh.get(site_key)
            if previous is None or period >= previous[0]:
                latest_soh[site_key] = (period, float(soh))
        if is_weekly(grain, kind) and units is not None:  # None: a row with stock only
            weekly[period] = weekly.get(period, 0.0) + float(units or 0)
    return weekly, latest_soh


def run_rate_from_weekly(weekly: dict[Any, float], window_weeks: int) -> tuple[float | None, int]:
    periods = sorted(weekly)[-max(1, int(window_weeks)) :]
    if not periods:
        return None, 0
    return weekly_rate([weekly[p] for p in periods]), len(periods)


def fill_reported_weeks(
    rows: Iterable[Any],
    weekly: dict[Any, float],
    *,
    customer_weeks: Iterable[Any],
    first_seen: Any | None,
) -> tuple[dict[Any, float], list[Any], list[Any]]:
    """(weekly units with zero weeks added, weeks counted as zero, weeks out of stock)."""
    if not weekly:
        return weekly, [], []
    rows = list(rows)
    has_sites = any(norm_label(row[5]) for row in rows)
    stock: dict[Any, float] = {}
    for row in rows:
        if row[4] is not None and (norm_label(row[5]) or not has_sites):
            stock[row[0]] = stock.get(row[0], 0.0) + float(row[4])
    one_week = weekly_rate(list(weekly.values())) or 0.0
    start = min(weekly) if first_seen is None else min(first_seen, min(weekly))
    filled = dict(weekly)
    zero: list[Any] = []
    out: list[Any] = []
    not_reported = {row[0] for row in rows if row[3] is None}  # listed with stock only
    for week in sorted(set(customer_weeks)):
        if week in weekly or week < start or week in not_reported:
            continue
        before = [w for w in stock if w < week]
        if before and stock[max(before)] < one_week:
            out.append(week)
        else:
            filled[week] = 0.0
            zero.append(week)
    return filled, zero, out


def weeks_in_window(weeks: Iterable[date], start: date, end: date) -> list[date]:
    """Reported weeks that belong to a date window: 4 days or more inside it, or the whole window.

    When a short window falls across two weeks, the one with the most days counts.
    """
    need = min(4, (end - start).days + 1)
    inside: dict[date, int] = {}
    for week in weeks:
        days = (min(end, week + timedelta(days=6)) - max(start, week)).days + 1
        if days > 0:
            inside[week] = days
    whole = sorted(w for w, days in inside.items() if days >= need)
    if whole or not inside:
        return whole
    return [max(sorted(inside), key=lambda w: inside[w])]


def figures_from_rows(
    window_rows: Iterable[Any],
    price_row: tuple[Any, Any] | None,
    cost_row: tuple[Any, Any, Any] | None,
    *,
    window_weeks: int,
    vat_rate: float | None = None,
    customer_weeks: Iterable[Any] | None = None,
    first_seen: Any | None = None,
    promotion_weeks: Iterable[Any] = (),
) -> dict[str, Any]:
    """Every planner figure for one customer and product.

    ``customer_weeks``: the weekly periods this customer reported in the window. Without them only
    the weeks that have a row for the product are used. ``first_seen``: the product's first weekly
    period at this customer, which can be before the window. ``promotion_weeks``: weeks inside a
    customer promotion of this product here.

    ``window_rows``: ``(period, grain, kind, units, soh, site)`` inside the run-rate window.
    ``price_row``: ``(period, unit_sell_price[, vat_basis])`` of the latest positive price, or ``None``.
    ``vat_rate``: the tenant's configured VAT rate, used only to gross an ex-VAT price up to SRP.
    ``cost_row``: ``(period, unit_mac, unit_cost[, fact_id, vat_basis])`` of the latest week with a
    positive cost, or ``None``.
    """
    window_rows = list(window_rows)
    has_any = bool(window_rows) or price_row is not None or cost_row is not None
    weekly, latest_soh = weekly_units_and_stock(window_rows)
    last_week = max(weekly) if weekly else None
    weeks_zero: list[Any] = []
    weeks_out: list[Any] = []
    if customer_weeks is not None:
        weekly, weeks_zero, weeks_out = fill_reported_weeks(
            window_rows, weekly, customer_weeks=customer_weeks, first_seen=first_seen
        )
    all_weeks = dict(weekly)
    promoted = set(promotion_weeks) & set(weekly)
    inside_promotion = bool(promoted) and len(promoted) == len(weekly)
    if promoted and not inside_promotion:
        weekly = {week: units for week, units in weekly.items() if week not in promoted}
    rate, used = run_rate_from_weekly(weekly, window_weeks)
    soh_as_of = max((item[0] for item in latest_soh.values()), default=None)
    customer_last = max([*(customer_weeks or []), *([last_week] if last_week else [])], default=None)
    soh = sum(item[1] for item in latest_soh.values()) if latest_soh else None
    weeks = weeks_of_cover(soh, rate)

    if rate is not None:
        units_reason = None
    else:
        units_reason = NO_WEEKLY if window_rows else NO_SELLTHROUGH
    if soh is not None:
        soh_reason = None
    else:
        soh_reason = NO_SOH if window_rows else NO_SELLTHROUGH
    if weeks is not None:
        cover_reason = None
    elif rate is None:
        cover_reason = units_reason
    elif rate <= 0:
        cover_reason = NO_RATE
    else:
        cover_reason = soh_reason

    price = _positive(price_row[1]) if price_row is not None else None
    price_reason = None if price is not None else (NO_PRICE if has_any else NO_SELLTHROUGH)
    price_vat_basis = price_row[2] if price is not None and len(price_row) > 2 else None
    srp, srp_reason = srp_from_price(price, price_vat_basis, vat_rate)
    if price is None:
        srp_reason = price_reason

    cost: float | None = None
    cost_field: str | None = None
    cost_as_of = None
    cost_fact_id = None
    cost_vat_basis = None
    if cost_row is not None:
        mac = _positive(cost_row[1])
        unit_cost = _positive(cost_row[2])
        if mac is not None:
            cost, cost_field = mac, "unit_mac"
        elif unit_cost is not None:
            cost, cost_field = unit_cost, "unit_cost"
        if cost is not None:
            cost_as_of = _iso(cost_row[0])
            cost_fact_id = cost_row[3] if len(cost_row) > 3 else None
            cost_vat_basis = cost_row[4] if len(cost_row) > 4 else None
    cost_reason = None if cost is not None else (NO_COST if has_any else NO_SELLTHROUGH)

    return {
        "source": SOURCE_LABEL,
        "price": price,
        "price_as_of": _iso(price_row[0]) if price is not None else None,
        "price_reason": price_reason,
        "price_vat_basis": price_vat_basis,
        "srp": srp,
        "srp_reason": srp_reason,
        "cost": cost,
        "cost_field": cost_field,
        "cost_as_of": cost_as_of,
        "cost_fact_id": cost_fact_id,
        "cost_vat_basis": cost_vat_basis,
        "cost_reason": cost_reason,
        "weekly_rate": None if rate is None else float(rate),
        "weeks_used": used,
        "weeks_zero": len(weeks_zero),
        "weeks_out_of_stock": len(weeks_out),
        "weeks_in_promotion": 0 if inside_promotion else len(promoted),
        "run_rate_inside_promotion": inside_promotion,
        "thin_run_rate": rate is not None and used < THIN_RUN_RATE_WEEKS,
        "window_weeks": int(window_weeks),
        "units_reason": units_reason,
        "soh_units": None if soh is None else float(soh),
        "soh_reason": soh_reason,
        "soh_as_of": _iso(soh_as_of),
        "units_since_stock": 0.0
        if soh_as_of is None
        else float(sum(units for week, units in all_weeks.items() if week > soh_as_of)),
        "customer_last_week": _iso(customer_last),
        "cover_weeks": None if weeks is None else float(weeks),
        "cover_reason": cover_reason,
        "last_reported_week": _iso(last_week),
    }


def volume_from_figures(
    figures: dict[str, Any], *, horizon_weeks: int, as_of: date | None = None
) -> dict[str, Any]:
    """Run rate times horizon weeks. Missing, with a reason, when no run rate."""
    start = as_of or date.today()
    horizon = max(1, int(horizon_weeks))
    rate = figures.get("weekly_rate")
    available = rate is not None
    return {
        "horizon_weeks": horizon,
        "period_from": start.isoformat(),
        "period_to": (start + timedelta(weeks=horizon)).isoformat(),
        "forecast_units": float(rate) * horizon if available else None,
        "weekly_run_rate": None if rate is None else float(rate),
        "run_rate_weeks_used": int(figures.get("weeks_used") or 0),
        "run_rate_window_weeks": figures.get("window_weeks"),
        "run_rate_weeks_zero": figures.get("weeks_zero"),
        "run_rate_weeks_out_of_stock": figures.get("weeks_out_of_stock"),
        "thin_run_rate": bool(figures.get("thin_run_rate")),
        "source": VOLUME_SOURCE,
        "available": available,
        "reason": None if available else figures.get("units_reason"),
    }


# --- reads -------------------------------------------------------------------------------


def _weekly_clause() -> Any:
    return or_(
        func.lower(func.coalesce(ST.period_grain, "")) == "week",
        func.lower(func.coalesce(ST.period_type, "")).in_(("week", "weekly")),
    )


def _scope(tenant_id: str, customer_id: int, as_of: date | None = None) -> list[Any]:
    """``as_of`` hides every week that had not ended by that day, to replay a past plan."""
    scope = [ST.tenant_id == tenant_id, ST.customer_id == int(customer_id)]
    if as_of is not None:
        scope.append(ST.period_start_date <= as_of - timedelta(days=6))
    return scope


def promotion_weeks(
    session: Session,
    *,
    tenant_id: str,
    customer_id: int,
    product_ids: Iterable[int],
    weeks: Iterable[date],
) -> dict[int, set[date]]:
    """Reported weeks inside a customer promotion that ran, per product."""
    weeks = sorted(weeks)
    if not weeks:
        return {}
    out: dict[int, set[date]] = {}
    for product_id, start, end, kind in session.execute(
        select(
            CporCaseLine.product_id,
            CporCase.window_start,
            CporCase.window_end,
            CporCase.promotion_type,
        )
        .join(CporCase, CporCase.id == CporCaseLine.case_id)
        .where(
            CporCase.tenant_id == tenant_id,
            CporCaseLine.customer_id == int(customer_id),
            CporCase.intelligence_exclude.is_(False),
            CporCase.superseded_by_case_id.is_(None),
            CporCase.status.in_(("approved", "active", "ended", "settled")),
            CporCase.window_end >= weeks[0],
            CporCase.window_start <= weeks[-1] + timedelta(days=6),
            CporCaseLine.product_id.in_([int(p) for p in product_ids]),
        )
        .distinct()
    ).all():
        if promotion_family(kind) == CUSTOMER_SELL_THROUGH:
            out.setdefault(int(product_id), set()).update(weeks_in_window(weeks, start, end))
    return out


def reported_weeks(
    session: Session,
    *,
    tenant_id: str,
    customer_id: int,
    window_weeks: int,
    as_of: date | None = None,
) -> list[date]:
    """The customer's most recent weekly periods with reported units, newest first."""
    return [
        row[0]
        for row in session.execute(
            select(ST.period_start_date)
            .where(*_scope(tenant_id, customer_id, as_of), _weekly_clause(), reported_units(ST).is_not(None))
            .distinct()
            .order_by(ST.period_start_date.desc())
            .limit(max(1, int(window_weeks)))
        ).all()
    ]


def window_cutoff(
    session: Session,
    *,
    tenant_id: str,
    customer_id: int,
    window_weeks: int,
    weeks: list[date] | None = None,
) -> date | None:
    """Window start: the Nth most recent weekly period this customer reported.

    A customer with no weekly rows falls back to its latest period of any grain (stock only).
    """
    if weeks is None:
        weeks = reported_weeks(
            session, tenant_id=tenant_id, customer_id=customer_id, window_weeks=window_weeks
        )
    if weeks:
        return min(weeks)
    latest = session.execute(
        select(func.max(ST.period_start_date)).where(*_scope(tenant_id, customer_id))
    ).first()
    return latest[0] if latest and latest[0] is not None else None


def products_in_window(
    session: Session, *, tenant_id: str, customer_id: int, cutoff: date | None
) -> list[int]:
    """Products this customer sold or held stock of inside the window."""
    if cutoff is None:
        return []
    rows = session.execute(
        select(ST.product_id)
        .where(
            *_scope(tenant_id, customer_id),
            ST.period_start_date >= cutoff,
            or_(ST.units_sold > 0, ST.reported_soh > 0),
        )
        .distinct()
        .order_by(ST.product_id)
    ).all()
    return [int(row[0]) for row in rows]


@dataclass
class SellthroughBook:
    """Sell-through reads for one customer and a set of products, done once."""

    customer_id: int | None
    window_weeks: int
    cutoff: date | None = None
    vat_rate: float | None = None
    customer_weeks: list[date] | None = None
    first_seen: dict[int, date] = field(default_factory=dict)
    promotion_weeks: dict[int, set[date]] = field(default_factory=dict)
    window_rows: dict[int, list[Any]] = field(default_factory=dict)
    price_rows: dict[int, tuple[Any, ...]] = field(default_factory=dict)
    cost_rows: dict[int, tuple[Any, ...]] = field(default_factory=dict)

    def figures(self, product_id: int) -> dict[str, Any]:
        pid = int(product_id)
        if self.customer_id is None:
            out = figures_from_rows([], None, None, window_weeks=self.window_weeks)
            for key in (
                "price_reason",
                "srp_reason",
                "cost_reason",
                "units_reason",
                "soh_reason",
                "cover_reason",
            ):
                out[key] = NO_CUSTOMER
            return out
        return figures_from_rows(
            self.window_rows.get(pid, []),
            self.price_rows.get(pid),
            self.cost_rows.get(pid),
            window_weeks=self.window_weeks,
            vat_rate=self.vat_rate,
            customer_weeks=self.customer_weeks,
            first_seen=self.first_seen.get(pid),
            promotion_weeks=self.promotion_weeks.get(pid, ()),
        )


def read_book(
    session: Session,
    *,
    tenant_id: str,
    customer_id: int | None,
    product_ids: Iterable[int],
    window_weeks: int | None = None,
    cutoff: date | None = None,
    cutoff_known: bool = False,
    want: Iterable[str] = ("window", "price", "cost"),
    as_of: date | None = None,
) -> SellthroughBook:
    """Read window rows, latest price and latest cost for the products. All from sell-through.

    ``want`` limits the reads to the parts the caller shows: ``window`` (run rate, stock, cover),
    ``price`` and ``cost``. A part that is not asked for stays empty and reads as missing.
    """
    parts = set(want)
    weeks = int(window_weeks) if window_weeks is not None else run_rate_weeks()
    book = SellthroughBook(
        customer_id=None if customer_id is None else int(customer_id), window_weeks=weeks
    )
    ids = sorted({int(p) for p in product_ids})
    if customer_id is None or not ids:
        return book
    if "window" in parts and not cutoff_known:
        book.customer_weeks = reported_weeks(
            session,
            tenant_id=tenant_id,
            customer_id=int(customer_id),
            window_weeks=weeks,
            as_of=as_of,
        )
        cutoff = window_cutoff(
            session,
            tenant_id=tenant_id,
            customer_id=int(customer_id),
            window_weeks=weeks,
            weeks=book.customer_weeks,
        )
    book.cutoff = cutoff
    scope = _scope(tenant_id, int(customer_id), as_of)
    if "window" in parts and cutoff is not None:
        book.promotion_weeks = promotion_weeks(
            session,
            tenant_id=tenant_id,
            customer_id=int(customer_id),
            product_ids=ids,
            weeks=book.customer_weeks or [],
        )
        for pid, first in session.execute(
            select(ST.product_id, func.min(ST.period_start_date))
            .where(*scope, ST.product_id.in_(ids), _weekly_clause())
            .group_by(ST.product_id)
        ).all():
            book.first_seen[int(pid)] = first
        for row in session.execute(
            select(
                ST.product_id,
                ST.period_start_date,
                ST.period_grain,
                ST.period_type,
                reported_units(ST),
                ST.reported_soh,
                ST.site_label,
            ).where(*scope, ST.product_id.in_(ids), ST.period_start_date >= cutoff)
        ).all():
            book.window_rows.setdefault(int(row[0]), []).append(tuple(row[1:]))
    if "price" in parts:
        for row in session.execute(
            select(ST.product_id, ST.period_start_date, ST.unit_sell_price, ST.vat_basis)
            .where(*scope, ST.product_id.in_(ids), _weekly_clause(), ST.unit_sell_price > 0)
            .distinct(ST.product_id)
            .order_by(
                ST.product_id, ST.period_start_date.desc(), ST.units_sold.desc(), ST.id.desc()
            )
        ).all():
            book.price_rows[int(row[0])] = (row[1], row[2], row[3])
        from app.services.commercial_tenant_profile import configured_vat_rate_pct

        book.vat_rate = configured_vat_rate_pct(tenant_id)
    if "cost" in parts:
        for row in session.execute(
            select(
                ST.product_id, ST.period_start_date, ST.unit_mac, ST.unit_cost, ST.id, ST.vat_basis
            )
            .where(
                *scope,
                ST.product_id.in_(ids),
                _weekly_clause(),
                or_(ST.unit_mac > 0, ST.unit_cost > 0),
            )
            .distinct(ST.product_id)
            .order_by(
                ST.product_id, ST.period_start_date.desc(), ST.units_sold.desc(), ST.id.desc()
            )
        ).all():
            book.cost_rows[int(row[0])] = tuple(row[1:])
    return book
