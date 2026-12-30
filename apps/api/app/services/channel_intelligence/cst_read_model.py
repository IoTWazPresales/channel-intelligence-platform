"""CPOR U4.6 — CST channel intelligence read-model (compute-on-read).

Per (customer, product [, site]): trailing velocity, weeks-of-cover, aged/dead-stock
flag, velocity trend. Explainable factors only — no composite score. No schema writes.

Stock follows the "Reported stock on hand" tile (``sell_through_overview.load_stock_positions``): the
customer's latest stock report on or before the day measured to, every row of that report added up,
and 0 for a product that report does not list. A customer that never reports stock has no figure.

The table is wide and long, so rows are never loaded as ORM objects: the database picks the products
that can be on the answer and only the columns the rule reads are fetched for those.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Float,
    Integer,
    Text,
    and_,
    case,
    cast,
    column,
    func,
    literal,
    or_,
    select,
    values,
)
from sqlalchemy.orm import Session

from app.models.dimensions import DimCustomer, DimProduct
from app.models.fact_customer_sellthrough import FactCustomerSellthrough, reported_units
from app.services.channel_ops_derived_stock import VELOCITY_NEAR_ZERO, weeks_of_cover_or_none

# Grain policy (A3): monthly rows contribute as weekly-equivalent units (÷ 4.345).
MONTHLY_TO_WEEKLY = Decimal("4.345")
# Sparse threshold (A4): need this many weekly-equivalent observations before metrics fire.
DEFAULT_MIN_OBSERVED_WEEKS = 4
# Aged/dead-stock: SOH > 0 and velocity ≈ 0 over this many trailing weeks.
DEFAULT_AGED_LOOKBACK_WEEKS = 8
# Trend: compare recent 4wk vs prior 4wk.
TREND_WINDOW_WEEKS = 4
TREND_FLAT_PCT = Decimal("0.05")

GRAIN_POLICY = "normalize_monthly_to_weekly_avg"


@dataclass(frozen=True)
class PeriodObs:
    period_start: date
    period_type: str
    units_sold: Decimal
    reported_soh: Decimal | None
    unit_sell_price: Decimal | None
    weekly_equiv_units: Decimal
    # False: a row with stock only. It says nothing about sales, so it is not a week without sales.
    units_reported: bool = True


def _weekly_equiv(units: Decimal, period_type: str) -> Decimal:
    pt = (period_type or "weekly").strip().lower()
    if pt.startswith("month"):
        return units / MONTHLY_TO_WEEKLY
    return units


def _period_end(period_start: date, period_type: str) -> date:
    pt = (period_type or "weekly").strip().lower()
    if pt.startswith("month"):
        # Approximate month end for window membership
        if period_start.month == 12:
            return date(period_start.year + 1, 1, 1) - timedelta(days=1)
        return date(period_start.year, period_start.month + 1, 1) - timedelta(days=1)
    if pt.startswith("da"):
        return period_start  # N-0110: a day row is that day
    return period_start + timedelta(days=6)


def _dec(v: Any) -> Decimal:
    return v if isinstance(v, Decimal) else Decimal(str(v))


def build_observations(rows: list[Any]) -> list[PeriodObs]:
    out: list[PeriodObs] = []
    # By date, then by row id: which row is "last" never depends on the order the database returns.
    for r in sorted(rows, key=lambda x: (x.period_start_date, getattr(x, "id", None) or 0)):
        units = _dec(r.units_sold or 0)
        soh = _dec(r.reported_soh) if r.reported_soh is not None else None
        price = _dec(r.unit_sell_price) if r.unit_sell_price is not None else None
        pt = str(r.period_type or "weekly")
        out.append(
            PeriodObs(
                period_start=r.period_start_date,
                period_type=pt,
                units_sold=units,
                reported_soh=soh,
                unit_sell_price=price,
                weekly_equiv_units=_weekly_equiv(units, pt),
                units_reported=r.units_sold is not None,
            )
        )
    return out


# Not given: work the stock date out from the series itself.
_FROM_SERIES: Any = object()


def reported_stock(obs: list[PeriodObs], *, as_of: date, stock_date: Any = _FROM_SERIES) -> tuple[Decimal | None, date | None]:
    """Stock on hand and the report date it is from.

    ``stock_date`` is the customer's latest stock report (None: the customer never reports stock).
    Every row of that date counts, so two rows for one product, store and date are added together. A
    product the report does not list holds 0.
    """
    if stock_date is _FROM_SERIES:
        stock_date = max((o.period_start for o in obs if o.reported_soh is not None and o.period_start <= as_of), default=None)
    if stock_date is None:
        return None, None
    held = [o.reported_soh for o in obs if o.period_start == stock_date and o.reported_soh is not None]
    return sum(held, Decimal("0")), stock_date


def sum_weekly_equiv_in_window(
    obs: list[PeriodObs],
    *,
    as_of: date,
    window_weeks: int,
) -> tuple[Decimal, int]:
    """Sum weekly-equivalent units whose period_start falls in [as_of - window*7 + 1, as_of]."""
    cutoff = as_of - timedelta(days=window_weeks * 7 - 1)
    total = Decimal("0")
    n = 0
    for o in obs:
        if cutoff <= o.period_start <= as_of:
            total += o.weekly_equiv_units
            n += 1
    return total, n


def velocity_units_per_week(window_sum: Decimal, window_weeks: int) -> Decimal:
    if window_weeks <= 0:
        return Decimal("0")
    return window_sum / Decimal(window_weeks)


def classify_trend(recent: Decimal, prior: Decimal) -> str:
    if prior <= VELOCITY_NEAR_ZERO and recent <= VELOCITY_NEAR_ZERO:
        return "flat"
    if prior <= VELOCITY_NEAR_ZERO:
        return "rising" if recent > VELOCITY_NEAR_ZERO else "flat"
    delta = (recent - prior) / prior
    if abs(delta) <= TREND_FLAT_PCT:
        return "flat"
    return "rising" if delta > 0 else "falling"


def compute_entity_metrics(
    obs: list[PeriodObs],
    *,
    as_of: date | None = None,
    min_observed_weeks: int = DEFAULT_MIN_OBSERVED_WEEKS,
    aged_lookback_weeks: int = DEFAULT_AGED_LOOKBACK_WEEKS,
    stock_date: Any = _FROM_SERIES,
) -> dict[str, Any]:
    """Pure metrics for one (customer, product [, site]) observation series.

    ``stock_date``: the customer's latest stock report date, see ``reported_stock``.
    """
    if not obs:
        return {
            "data_state": "insufficient_data",
            "reason": "no_observations",
            "grain_policy": GRAIN_POLICY,
            "velocity_4wk": None,
            "velocity_13wk": None,
            "weeks_of_cover": None,
            "weeks_of_cover_reason": "no_observations",
            "aged_dead_stock": False,
            "velocity_trend": None,
            "factors": {"observed_weeks": 0, "min_observed_weeks": min_observed_weeks},
        }

    anchor = as_of or max(o.period_start for o in obs)
    # Count distinct ISO weeks covered by weekly rows + monthly as ~4 weeks each
    # N-0111: day rows roll up into Monday-Sunday weeks; each such week counts once.
    observed_weeks = 0
    day_weeks: set[date] = set()
    for o in obs:
        if not o.units_reported:
            continue
        pt = o.period_type.lower()
        if pt.startswith("month"):
            observed_weeks += 4
        elif pt.startswith("da"):
            day_weeks.add(o.period_start - timedelta(days=o.period_start.weekday()))
        else:
            observed_weeks += 1
    observed_weeks += len(day_weeks)

    sum4, n4 = sum_weekly_equiv_in_window(obs, as_of=anchor, window_weeks=4)
    sum13, n13 = sum_weekly_equiv_in_window(obs, as_of=anchor, window_weeks=13)
    v4 = velocity_units_per_week(sum4, 4)
    v13 = velocity_units_per_week(sum13, 13)

    # Prior 4wk window for trend (weeks 5–8 before as_of)
    prior_end = anchor - timedelta(days=4 * 7)
    sum_prior, _ = sum_weekly_equiv_in_window(obs, as_of=prior_end, window_weeks=4)
    v_prior = velocity_units_per_week(sum_prior, 4)
    trend = classify_trend(v4, v_prior)

    latest_soh, latest_soh_date = reported_stock(obs, as_of=anchor, stock_date=stock_date)
    latest_price: Decimal | None = next(
        (o.unit_sell_price for o in reversed(obs) if o.period_start <= anchor and o.unit_sell_price is not None),
        None,
    )

    aged_sum, _ = sum_weekly_equiv_in_window(obs, as_of=anchor, window_weeks=aged_lookback_weeks)
    aged_vel = velocity_units_per_week(aged_sum, aged_lookback_weeks)

    factors: dict[str, Any] = {
        "as_of": anchor.isoformat(),
        "observed_weeks": observed_weeks,
        "min_observed_weeks": min_observed_weeks,
        "window_4wk_units": float(sum4),
        "window_4wk_periods": n4,
        "window_13wk_units": float(sum13),
        "window_13wk_periods": n13,
        "velocity_4wk_raw": float(v4),
        "velocity_13wk_raw": float(v13),
        "prior_4wk_velocity": float(v_prior),
        "latest_soh": float(latest_soh) if latest_soh is not None else None,
        "latest_soh_date": latest_soh_date.isoformat() if latest_soh_date else None,
        "unit_sell_price": float(latest_price) if latest_price is not None else None,
        "aged_lookback_weeks": aged_lookback_weeks,
        "aged_window_units": float(aged_sum),
        "aged_velocity": float(aged_vel),
        "velocity_near_zero": float(VELOCITY_NEAR_ZERO),
        "grain_policy": GRAIN_POLICY,
    }

    if observed_weeks < min_observed_weeks:
        return {
            "data_state": "insufficient_data",
            "reason": "below_min_observed_weeks",
            "grain_policy": GRAIN_POLICY,
            "velocity_4wk": float(v4),
            "velocity_13wk": float(v13),
            "weeks_of_cover": None,
            "weeks_of_cover_reason": "insufficient_data",
            "aged_dead_stock": False,
            "velocity_trend": trend,
            "factors": factors,
        }

    woc = weeks_of_cover_or_none(latest_soh, v4)
    woc_reason = None
    if woc is None:
        if latest_soh is None:
            woc_reason = "missing_soh"
        else:
            woc_reason = "velocity_near_zero"

    aged = bool(
        latest_soh is not None
        and latest_soh > 0
        and aged_vel <= VELOCITY_NEAR_ZERO
    )
    aged_factors = {
        **{k: factors[k] for k in ("latest_soh", "latest_soh_date", "unit_sell_price", "aged_velocity", "aged_lookback_weeks")},
        "interpretation": (
            "not selling at the given price"
            if aged and latest_price is not None
            else ("dead stock / no movement" if aged else "not aged")
        ),
    }

    return {
        "data_state": "ok",
        "reason": None,
        "grain_policy": GRAIN_POLICY,
        "velocity_4wk": float(v4),
        "velocity_13wk": float(v13),
        "weeks_of_cover": woc,
        "weeks_of_cover_reason": woc_reason,
        "aged_dead_stock": aged,
        "aged_factors": aged_factors,
        "velocity_trend": trend,
        "factors": factors,
    }


def _site_key(site_label: str | None) -> str | None:
    if site_label is None:
        return None
    s = str(site_label).strip()
    return s or None


def _result_rows(result: Any) -> list[Any]:
    all_fn = getattr(result, "all", None)
    if callable(all_fn):
        got = all_fn()
        if isinstance(got, (list, tuple)):
            return list(got)
        return []
    if isinstance(result, (list, tuple)):
        return list(result)
    return []


def _attach_display_names(session: Session, items: list[dict[str, Any]]) -> None:
    """Join dim names for display. Does not change stored CST facts or filter keys."""
    for it in items:
        it.setdefault("customer_code", None)
        it.setdefault("customer_name", None)
        it.setdefault("product_sku", None)
        it.setdefault("product_name", None)
        it.setdefault("sales_model_name", None)
    if not items:
        return
    cids = sorted({int(i["customer_id"]) for i in items})
    pids = sorted({int(i["product_id"]) for i in items})
    cust: dict[int, tuple[str, str]] = {}
    prod: dict[int, tuple[str, str, str | None]] = {}
    try:
        for row in _result_rows(
            session.execute(select(DimCustomer.id, DimCustomer.code, DimCustomer.name).where(DimCustomer.id.in_(cids)))
        ):
            cust[int(row.id)] = (str(row.code), str(row.name))
        for row in _result_rows(
            session.execute(
                select(DimProduct.id, DimProduct.sku, DimProduct.name, DimProduct.sales_model_name).where(
                    DimProduct.id.in_(pids)
                )
            )
        ):
            prod[int(row.id)] = (
                str(row.sku),
                str(row.name),
                str(row.sales_model_name) if row.sales_model_name else None,
            )
    except (TypeError, AttributeError):
        return
    for it in items:
        c = cust.get(int(it["customer_id"]))
        p = prod.get(int(it["product_id"]))
        if c:
            it["customer_code"], it["customer_name"] = c
        if p:
            it["product_sku"], it["product_name"], it["sales_model_name"] = p


# What ``str.strip`` removes that a store label can carry; ``btrim`` alone removes spaces only.
_LABEL_BLANKS = " \t\n\r\f\v\u00a0"


def _conditions(
    f: Any, *, tenant_id: str, customer_id: int | None, product_id: int | None, site_label: str | None
) -> list[Any]:
    out = [f.tenant_id == tenant_id]
    if customer_id is not None:
        out.append(f.customer_id == customer_id)
    if product_id is not None:
        out.append(f.product_id == product_id)
    if site_label is not None:
        out.append(f.site_label == site_label)
    return out


def _report_dates(session: Session, conds: list[Any], as_of: date | None) -> dict[int, tuple[date, date | None]]:
    """customer -> (latest row of any kind, latest stock report on or before ``as_of``)."""
    f = FactCustomerSellthrough
    has_stock = f.reported_soh.is_not(None)
    if as_of is not None:
        has_stock = and_(has_stock, f.period_start_date <= as_of)
    stmt = (
        select(
            f.customer_id,
            func.max(f.period_start_date).label("last_row"),
            func.max(f.period_start_date).filter(has_stock).label("last_stock"),
        )
        .where(*conds)
        .group_by(f.customer_id)
    )
    return {int(r.customer_id): (r.last_row, r.last_stock) for r in session.execute(stmt)}


def _site_expr(f: Any) -> Any:
    return func.coalesce(func.btrim(f.site_label, _LABEL_BLANKS), "")


def _weekly_units_expr(f: Any) -> Any:
    """``_weekly_equiv`` in SQL."""
    monthly = func.lower(func.btrim(func.coalesce(f.period_type, ""))).like("month%")
    return case((monthly, f.units_sold / literal(MONTHLY_TO_WEEKLY)), else_=f.units_sold)


def _aged_keys(conds: list[Any], stock_dates: dict[int, date | None], *, as_of: date, aged_lookback_weeks: int) -> Any | None:
    """The customer, product and store keys that can be aged: stock on the customer's latest report at a store
    where the product did not move. A little wider than the rule, which decides on the rows."""
    f = FactCustomerSellthrough
    reports = [and_(f.customer_id == cid, f.period_start_date == d) for cid, d in sorted(stock_dates.items()) if d]
    if not reports:
        return None
    site = _site_expr(f).label("site")
    held = select(f.customer_id, f.product_id, site).where(*conds, f.reported_soh > 0, or_(*reports)).distinct().subquery("held")
    moves = (
        select(f.customer_id, f.product_id, site)
        .where(*conds, f.period_start_date.between(as_of - timedelta(days=aged_lookback_weeks * 7 - 1), as_of))
        .group_by(f.customer_id, f.product_id, site)
        .having(func.sum(_weekly_units_expr(f)) > literal(VELOCITY_NEAR_ZERO * aged_lookback_weeks + Decimal("0.001")))
        .subquery("moves")
    )
    same = and_(
        moves.c.customer_id == held.c.customer_id, moves.c.product_id == held.c.product_id, moves.c.site == held.c.site
    )
    return (
        select(held.c.customer_id, held.c.product_id, held.c.site)
        .select_from(held.outerjoin(moves, same))
        .where(moves.c.product_id.is_(None))
        .subquery("picked")
    )


def _page_keys(
    session: Session, conds: list[Any], *, as_of: date, page: int, page_size: int
) -> tuple[list[tuple[int, int, str | None]], int]:
    """The keys on one page of the full list, and how many there are: most recently reported first,
    then the busiest sellers over the last four weeks."""
    f = FactCustomerSellthrough
    site = _site_expr(f).label("site")
    recent = f.period_start_date.between(as_of - timedelta(days=4 * 7 - 1), as_of)
    keys = (
        select(
            f.customer_id,
            f.product_id,
            site,
            func.max(f.period_start_date).label("last_period"),
            cast(func.coalesce(func.sum(_weekly_units_expr(f)).filter(recent), 0), Float).label("recent_units"),
        )
        .where(*conds)
        .group_by(f.customer_id, f.product_id, site)
        .subquery("keys")
    )
    total = int(session.scalar(select(func.count()).select_from(keys)) or 0)
    rows = session.execute(
        select(keys.c.customer_id, keys.c.product_id, keys.c.site)
        .order_by(
            keys.c.last_period.desc(),
            keys.c.recent_units.desc(),
            keys.c.customer_id,
            keys.c.product_id,
            keys.c.site,
        )
        .offset(max(0, (page - 1) * page_size))
        .limit(page_size)
    )
    return [(int(r.customer_id), int(r.product_id), _site_key(r.site)) for r in rows], total


def _read_rows(session: Session, conds: list[Any], picked: Any) -> list[Any]:
    """The columns the rule reads, for the picked customer, product and store keys only."""
    f = FactCustomerSellthrough
    same = and_(
        picked.c.customer_id == f.customer_id, picked.c.product_id == f.product_id, picked.c.site == _site_expr(f)
    )
    return list(
        session.execute(
            select(
                f.id,
                f.customer_id,
                f.product_id,
                f.site_label,
                f.period_start_date,
                f.period_type,
                reported_units(f).label("units_sold"),
                f.reported_soh,
                f.unit_sell_price,
            )
            .join(picked, same)
            .where(*conds)
        ).all()
    )


def _picked(keys: list[tuple[int, int, str | None]]) -> Any:
    columns = (column("customer_id", Integer), column("product_id", Integer), column("site", Text))
    return values(*columns, name="picked").data([(c, p, site or "") for c, p, site in keys])


def build_items(
    rows: list[Any],
    *,
    as_of: date,
    stock_dates: dict[int, date | None],
    min_observed_weeks: int = DEFAULT_MIN_OBSERVED_WEEKS,
    aged_lookback_weeks: int = DEFAULT_AGED_LOOKBACK_WEEKS,
) -> list[dict[str, Any]]:
    """The rule on rows already read: one item per customer, product and store."""
    grouped: dict[tuple[int, int, str | None], list[Any]] = defaultdict(list)
    for r in rows:
        grouped[(int(r.customer_id), int(r.product_id), _site_key(r.site_label))].append(r)
    items: list[dict[str, Any]] = []
    for (cid, pid, site), group_rows in grouped.items():
        obs = build_observations(group_rows)
        items.append(
            {
                "customer_id": cid,
                "product_id": pid,
                "site_label": site,
                "last_period": obs[-1].period_start.isoformat(),
                **compute_entity_metrics(
                    obs,
                    as_of=as_of,
                    min_observed_weeks=min_observed_weeks,
                    aged_lookback_weeks=aged_lookback_weeks,
                    stock_date=stock_dates.get(cid),
                ),
            }
        )
    return items


def load_cst_read_model(
    session: Session,
    *,
    customer_id: int | None = None,
    product_id: int | None = None,
    site_label: str | None = None,
    as_of: date | None = None,
    page: int = 1,
    page_size: int = 50,
    min_observed_weeks: int = DEFAULT_MIN_OBSERVED_WEEKS,
    aged_lookback_weeks: int = DEFAULT_AGED_LOOKBACK_WEEKS,
    tenant_id: str = "default",
    aged_only: bool = False,
) -> dict[str, Any]:
    """Aggregate CST facts → per-entity metrics. Compute-on-read; no writes."""
    tid = (tenant_id or "default").strip() or "default"
    scope = {"tenant_id": tid, "customer_id": customer_id, "site_label": site_label}
    conds = _conditions(FactCustomerSellthrough, product_id=product_id, **scope)
    dates = _report_dates(session, conds, as_of)
    if not dates:
        return {
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
            "data_unavailable": True,
            "grain_policy": GRAIN_POLICY,
            "message": "No fact_customer_sellthrough rows for filters",
        }

    # Warren 2026-10-19: every row is measured up to the same day (the latest figures in view), so
    # a product with nothing since January reads as not selling now, not as "ok" in January.
    if as_of is None:
        as_of = max(last_row for last_row, _stock in dates.values())
    if product_id is not None:
        # A product filter narrows what is counted on a report, never which report is the latest.
        dates = _report_dates(session, _conditions(FactCustomerSellthrough, product_id=None, **scope), as_of)
    stock_dates = {cid: last_stock for cid, (_row, last_stock) in dates.items()}
    rule = {
        "as_of": as_of,
        "stock_dates": stock_dates,
        "min_observed_weeks": min_observed_weeks,
        "aged_lookback_weeks": aged_lookback_weeks,
    }

    if aged_only:
        # Dashboard stock health: only aged / no-movement stock, the most units on hand first.
        picked = _aged_keys(conds, stock_dates, as_of=as_of, aged_lookback_weeks=aged_lookback_weeks)
        rows = _read_rows(session, conds, picked) if picked is not None else []
        items = [x for x in build_items(rows, **rule) if x.get("aged_dead_stock")]
        items.sort(
            key=lambda x: (
                -float((x.get("aged_factors") or {}).get("latest_soh") or 0),
                x["customer_id"],
                x["product_id"],
                x["site_label"] or "",
            )
        )
        total = len(items)
        start = max(0, (page - 1) * page_size)
        page_items = items[start : start + page_size]
    else:
        keys, total = _page_keys(session, conds, as_of=as_of, page=page, page_size=page_size)
        rows = _read_rows(session, conds, _picked(keys)) if keys else []
        by_key = {(x["customer_id"], x["product_id"], x["site_label"]): x for x in build_items(rows, **rule)}
        page_items = [by_key[k] for k in keys if k in by_key]
    _attach_display_names(session, page_items)

    return {
        "items": page_items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "data_unavailable": False,
        "as_of": as_of.isoformat(),
        "grain_policy": GRAIN_POLICY,
        "thresholds": {
            "min_observed_weeks": min_observed_weeks,
            "aged_lookback_weeks": aged_lookback_weeks,
            "velocity_near_zero": float(VELOCITY_NEAR_ZERO),
        },
    }
