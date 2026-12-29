# PLAN (Phase 5 Channel Operations)
# - CREATE: this file — GET summary|sell-out|inventory|movements|forecasts under /channel-ops
# - MODIFY: apps/api/app/api/v1/router.py — register channel_ops router
# - CREATE: apps/api/tests/test_channel_ops_api.py
# - MODIFY: apps/web/src/app/(app)/sell-out/page.tsx — wrap tabs + intel depth; preserve sell-out tab
# - CREATE: sell-out/SellOutTab.tsx, ChannelOpsKpiCards.tsx, ChannelOpsOverviewTab.tsx,
#   ChannelOpsInventoryTab.tsx, ChannelOpsMovementsTab.tsx, intelDepth.ts, page.test.tsx
# - MODIFY: apps/web/src/features/shell/navConfig.ts — rename nav label
# - EXTEND (not replace): existing sell-out uses /sellout/commercial-* ; new KPI/tabs use /channel-ops/*
# - PATTERN: async endpoints like sellout.py + shipping.py; React Query + MUI like sell-out/shipping pages
# - SHIPMENT TABLE: shipment_evidence read model (Plan D current-state view), NOT FactForecast
# - EXISTING SELL-OUT PAGE: PageHeader, 4 KPI papers, smart chips, Autocomplete filters,
#   /sellout/commercial-summary, commercial-lines, filter-options, zero-sellout-products

"""Channel Operations read APIs (sell-out, inventory, velocity, DSI forecasts, movements)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import Date, Integer, cast, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.inspection import inspect as sa_inspect

from app.api.deps import get_db
from app.db.parallel_reads import gather_reads
from app.core.security import get_optional_current_user
from app.core.tenant_scope import where_tenant
from app.models.dimensions import DimCustomer, DimDistributor, DimProduct
from app.models.fact_customer_velocity import FactCustomerVelocity
from app.models.fact_dsi_forecast import FactDsiForecast
from app.models.facts import FactInboundShipment, FactInventoryReconciliation, FactSalesSellout
from app.services.shipment_live_line import live_line
from app.services.shipment_strict_pair import twin_remainder
from app.services.channel_ops_config import REPLENISHMENT_WOC_THRESHOLD_WEEKS
from app.services.channel_ops_derived_stock import (
    derived_stock_by_dist_product,
    derived_stock_rows_for_distributor,
    replenishment_flag_v1,
    sellout_velocity_52wk_by_dist_product,
    weeks_of_cover_or_none,
    yoy_pct_or_none,
)
from app.services.woc_observation_read import (
    latest_woc_observations,
    observations_to_stock_vel,
)
from app.services.imports.shipment_evidence_read import (
    apply_active_evidence_filter,
    shipment_evidence_read_model,
)

EV = shipment_evidence_read_model()

router = APIRouter()


def _parse_opt_date(s: str | None) -> date | None:
    if not s or not str(s).strip():
        return None
    try:
        return date.fromisoformat(str(s).strip()[:10])
    except ValueError:
        return None


async def _table_exists(db: AsyncSession, table_name: str) -> bool:
    try:
        conn = await db.connection()

        def _check(sync_conn: Any) -> bool:
            return bool(sa_inspect(sync_conn).has_table(table_name))

        return await conn.run_sync(_check)
    except Exception:
        return False


async def _has_rows(db: AsyncSession, table_name: str) -> bool:
    if not await _table_exists(db, table_name):
        return False
    model_map = {
        "fact_customer_velocity": FactCustomerVelocity,
        "fact_dsi_forecast": FactDsiForecast,
        "fact_inventory_reconciliation": FactInventoryReconciliation,
    }
    model = model_map.get(table_name)
    if model is None:
        return False
    try:
        n = int(await db.scalar(select(func.count()).select_from(model)) or 0)
        return n > 0
    except Exception:
        return False


def _quarter_bounds(d: date) -> tuple[date, date]:
    q_start_month = ((d.month - 1) // 3) * 3 + 1
    start = date(d.year, q_start_month, 1)
    if q_start_month == 10:
        end = date(d.year, 12, 31)
    else:
        end = date(d.year, q_start_month + 3, 1) - timedelta(days=1)
    return start, end


def _prior_year_quarter_bounds(d: date) -> tuple[date, date]:
    start, end = _quarter_bounds(d)
    return start.replace(year=start.year - 1), end.replace(year=end.year - 1)


@router.get("/weekly-series")
async def channel_ops_weekly_series(
    db: AsyncSession = Depends(get_db),
    distributor_id: int | None = None,
    weeks: int = Query(13, ge=1, le=52),
) -> dict[str, Any]:
    """Sell-out units by ISO week (last N weeks) for overview charts."""
    end = date.today()
    start = end - timedelta(days=weeks * 7)
    week_col = _iso_week_start_expr(FactSalesSellout.transaction_date)
    q = (
        select(week_col.label("week_start"), func.sum(FactSalesSellout.units).label("units"))
        .where(FactSalesSellout.transaction_date >= start)
        .group_by(week_col)
        .order_by(week_col)
    )
    if distributor_id is not None:
        q = q.where(FactSalesSellout.distributor_id == int(distributor_id))
    rows = (await db.execute(q)).all()
    points: list[dict[str, Any]] = []
    for r in rows:
        ws = _week_monday(r.week_start)
        if ws is None:
            continue
        points.append({"week_start": ws.isoformat(), "units": float(r.units or 0)})
    return {"weeks": weeks, "points": points}


def _iso_week_label(value: date) -> str:
    return f"W{value.isocalendar().week:02d}"


# CIP sessions run Africa/Johannesburg (UTC+2, no DST). date_trunc('week', date)
# is promoted to timestamptz at Monday 00:00 local = Sunday 22:00 UTC; Python
# `.date()` then yields Sunday and Monday-keyed lookups miss (Movement W24 → 0).
_SAST = timezone(timedelta(hours=2))


def _iso_week_start_expr(column: Any):
    """Monday of the ISO week as `date` — do not use date_trunc('week') here."""
    as_date = cast(column, Date)
    return as_date - (cast(func.extract("isodow", as_date), Integer) - 1)


def _week_monday(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        value = value.astimezone(_SAST).date() if value.tzinfo is not None else value.date()
    if isinstance(value, date):
        return value - timedelta(days=value.weekday())
    return None


@router.get("/movement-lens")
async def channel_ops_movement_lens(
    db: AsyncSession = Depends(get_db),
    user: dict | None = Depends(get_optional_current_user),
    weeks: int = Query(13, ge=4, le=52),
) -> dict[str, Any]:
    """Stock · Movement headlines and charts from sell-out tape + current derived SOH."""
    from app.core.tenant_scope import tenant_id_from_user

    tid = tenant_id_from_user(user if isinstance(user, dict) else None)
    so_max = await db.scalar(
        select(func.max(FactSalesSellout.transaction_date)).where(FactSalesSellout.tenant_id == tid)
    )
    in_date = func.coalesce(FactInboundShipment.ship_confirm_date, FactInboundShipment.pod_date)
    in_max = await db.scalar(
        select(func.max(in_date)).where(FactInboundShipment.tenant_id == tid, live_line(FactInboundShipment.line_state))
    )

    if so_max is None and in_max is None:
        return {
            "data_unavailable": True,
            "headlines": {
                "sell_out_week": None,
                "sell_out_units": None,
                "sell_out_wow_pct": None,
                "shipped_week": None,
                "shipped_units": None,
                "soh": 0.0,
                "families_growing": 0,
                "families_total": 0,
            },
            "sell_out_weekly": [],
            "family_week": [],
        }

    soh = 0.0
    obs = await latest_woc_observations(db, tenant_id=tid)
    for r in obs:
        soh += float(r.derived_stock or 0)

    sell_out_weekly: list[dict[str, Any]] = []
    sell_out_week = None
    sell_out_units = None
    sell_out_wow_pct = None
    if so_max is not None:
        start = so_max - timedelta(days=weeks * 7)
        so_week = _iso_week_start_expr(FactSalesSellout.transaction_date)
        so_rows = (
            await db.execute(
                select(so_week.label("wk"), func.coalesce(func.sum(FactSalesSellout.units), 0))
                .where(FactSalesSellout.tenant_id == tid)
                .where(FactSalesSellout.transaction_date >= start)
                .where(FactSalesSellout.transaction_date <= so_max)
                .group_by(so_week)
                .order_by(so_week)
            )
        ).all()
        sell_map: dict[date, float] = {}
        for r in so_rows:
            wk = _week_monday(r.wk)
            if wk is None:
                continue
            sell_map[wk] = float(r[1] or 0)
        cursor = (so_max - timedelta(days=so_max.weekday())) - timedelta(days=7 * (weeks - 1))
        end_monday = so_max - timedelta(days=so_max.weekday())
        while cursor <= end_monday:
            sell_out_weekly.append(
                {"week": _iso_week_label(cursor), "week_start": cursor.isoformat(), "sellOut": sell_map.get(cursor, 0.0)}
            )
            cursor += timedelta(days=7)
        if sell_out_weekly:
            sell_out_week = sell_out_weekly[-1]["week"]
            sell_out_units = sell_out_weekly[-1]["sellOut"]
            if len(sell_out_weekly) >= 2 and sell_out_weekly[-2]["sellOut"]:
                prev = float(sell_out_weekly[-2]["sellOut"])
                sell_out_wow_pct = round((float(sell_out_units) - prev) / prev * 100, 1)

    shipped_week = None
    shipped_units = None
    if in_max is not None:
        ship_monday = in_max - timedelta(days=in_max.weekday())
        # Counted quantity: a covered open twin is skipped, a partly shipped one adds its remainder (D-0065).
        twin = twin_remainder(FactInboundShipment)
        shipped_units_val = await db.scalar(
            select(func.coalesce(func.sum(twin.counted_quantity), 0))
            .select_from(FactInboundShipment)
            .outerjoin(twin.subquery, twin.onclause)
            .where(
                FactInboundShipment.tenant_id == tid,
                in_date.is_not(None),
                in_date >= ship_monday,
                in_date < ship_monday + timedelta(days=7),
                twin.kept,
            )
        )
        shipped_week = _iso_week_label(ship_monday)
        shipped_units = float(shipped_units_val or 0)

    family_week: list[dict[str, Any]] = []
    families_growing = 0
    if so_max is not None:
        family_col = func.coalesce(
            func.nullif(DimProduct.product_line, ""),
            func.nullif(DimProduct.category, ""),
            "Unclassified",
        )
        so_week = _iso_week_start_expr(FactSalesSellout.transaction_date)
        end_monday = so_max - timedelta(days=so_max.weekday())
        prev_monday = end_monday - timedelta(days=7)
        fam_rows = (
            await db.execute(
                select(family_col.label("family"), so_week.label("wk"), func.coalesce(func.sum(FactSalesSellout.units), 0))
                .join(DimProduct, FactSalesSellout.product_id == DimProduct.id)
                .where(FactSalesSellout.tenant_id == tid)
                .where(FactSalesSellout.transaction_date >= prev_monday)
                .where(FactSalesSellout.transaction_date < end_monday + timedelta(days=7))
                .group_by(family_col, so_week)
            )
        ).all()
        this_map: dict[str, float] = {}
        prev_map: dict[str, float] = {}
        for r in fam_rows:
            wk = _week_monday(r.wk)
            fam = str(r.family or "Unclassified")
            units = float(r[2] or 0)
            if wk == end_monday:
                this_map[fam] = units
            else:
                prev_map[fam] = units
        names = sorted(set(this_map) | set(prev_map), key=lambda n: -this_map.get(n, 0.0))
        for fam in names:
            curr = this_map.get(fam, 0.0)
            prev = prev_map.get(fam, 0.0)
            wow = ((curr - prev) / prev) if prev else None
            if curr > prev:
                families_growing += 1
            family_week.append({"family": fam, "units": curr, "wow": wow})

    return {
        "data_unavailable": False,
        "headlines": {
            "sell_out_week": sell_out_week,
            "sell_out_units": sell_out_units,
            "sell_out_wow_pct": sell_out_wow_pct,
            "shipped_week": shipped_week,
            "shipped_units": shipped_units,
            "soh": round(soh, 1),
            "families_growing": families_growing,
            "families_total": len(family_week),
        },
        "sell_out_weekly": sell_out_weekly,
        "family_week": family_week,
        "sell_out_through": so_max.isoformat() if so_max else None,
        "shipped_through": in_max.isoformat() if in_max else None,
    }


def _wants_live_woc(woc_source: str | None, recompute: str | None) -> bool:
    if str(woc_source or "").strip().lower() == "live":
        return True
    return str(recompute or "").strip().lower() in {"1", "true", "yes"}


@router.get("/summary")
async def channel_ops_summary(
    db: AsyncSession = Depends(get_db),
    distributor_id: int | None = None,
    woc_source: str | None = Query(None),
    recompute: str | None = Query(None),
    user: dict | None = Depends(get_optional_current_user),
) -> dict[str, Any]:
    today = date.today()
    q_start, q_end = _quarter_bounds(today)
    py_start, py_end = _prior_year_quarter_bounds(today)

    sell_q = select(
        func.coalesce(func.sum(FactSalesSellout.units), 0),
        func.coalesce(func.sum(FactSalesSellout.revenue), 0),
    ).where(
        FactSalesSellout.transaction_date >= q_start,
        FactSalesSellout.transaction_date <= q_end,
    )
    sell_py = select(
        func.coalesce(func.sum(FactSalesSellout.units), 0),
        func.coalesce(func.sum(FactSalesSellout.revenue), 0),
    ).where(
        FactSalesSellout.transaction_date >= py_start,
        FactSalesSellout.transaction_date <= py_end,
    )
    if distributor_id is not None:
        did = int(distributor_id)
        sell_q = sell_q.where(FactSalesSellout.distributor_id == did)
        sell_py = sell_py.where(FactSalesSellout.distributor_id == did)

    cur = (await db.execute(sell_q)).one()
    prior = (await db.execute(sell_py)).one()
    cur_units, cur_rev = float(cur[0]), float(cur[1])
    py_units, py_rev = float(prior[0]), float(prior[1])

    # Coverage (COMMERCIAL_SEMANTICS): zero units with no rows in-window is "no data",
    # not a true zero — do not emit −100% YoY against a prior quarter that has volume.
    cur_row_count = int(
        await db.scalar(
            select(func.count())
            .select_from(FactSalesSellout)
            .where(
                FactSalesSellout.transaction_date >= q_start,
                FactSalesSellout.transaction_date <= q_end,
                *(
                    [FactSalesSellout.distributor_id == int(distributor_id)]
                    if distributor_id is not None
                    else []
                ),
            )
        )
        or 0
    )
    sell_out_max = await db.scalar(select(func.max(FactSalesSellout.transaction_date)))
    current_quarter_has_data = cur_row_count > 0
    # Denominator sanity + coverage: missing current OR zero/missing prior → n/a.
    yoy_pct = (
        yoy_pct_or_none(cur_units, py_units) if current_quarter_has_data else None
    )

    # Channel stock / WoC: observation tape by default (BACKLOG-097). Live calculator
    # only when woc_source=live or recompute=1 — never a silent fallback.
    from app.core.tenant_scope import tenant_id_from_user

    tid = tenant_id_from_user(user if isinstance(user, dict) else None)
    use_live = _wants_live_woc(woc_source, recompute)
    woc_src = "live" if use_live else "observations"
    if use_live:
        stock_by_pair = await derived_stock_by_dist_product(
            db, distributor_id=int(distributor_id) if distributor_id is not None else None, tenant_id=tid
        )
        vel_by_pair = await sellout_velocity_52wk_by_dist_product(
            db, distributor_id=int(distributor_id) if distributor_id is not None else None, tenant_id=tid
        )
    else:
        obs = await latest_woc_observations(
            db,
            tenant_id=tid,
            distributor_id=int(distributor_id) if distributor_id is not None else None,
        )
        stock_by_pair, vel_by_pair = observations_to_stock_vel(obs)
    total_inv = float(sum(stock_by_pair.values())) if stock_by_pair else 0.0
    pair_count = len(stock_by_pair)
    total_weekly_velocity = sum(vel_by_pair.values()) if vel_by_pair else 0.0
    weeks_of_cover = weeks_of_cover_or_none(total_inv, total_weekly_velocity or None)
    has_sellout_velocity = bool(vel_by_pair) or bool(stock_by_pair)

    threshold = float(REPLENISHMENT_WOC_THRESHOLD_WEEKS)
    pairs_below = 0
    for key, stock in stock_by_pair.items():
        woc = weeks_of_cover_or_none(stock, vel_by_pair.get(key))
        if replenishment_flag_v1(woc, threshold_weeks=threshold):
            pairs_below += 1
    portfolio_replenishment = replenishment_flag_v1(weeks_of_cover, threshold_weeks=threshold)

    since_35 = today - timedelta(days=35)
    dist_reporting_q = select(func.count(func.distinct(FactSalesSellout.distributor_id))).where(
        FactSalesSellout.distributor_id.isnot(None),
        FactSalesSellout.transaction_date >= since_35,
    )
    dist_expected_q = select(func.count(func.distinct(FactSalesSellout.distributor_id))).where(
        FactSalesSellout.distributor_id.isnot(None),
        FactSalesSellout.transaction_date >= since_35,
    )
    distributors_reporting = int(await db.scalar(dist_reporting_q) or 0)
    distributors_expected = int(await db.scalar(dist_expected_q) or 0)

    period_days = 90
    d_now = today - timedelta(days=period_days)
    d_prev_start = today - timedelta(days=period_days * 2)
    cust_now_q = select(func.count(func.distinct(FactSalesSellout.customer_id))).where(
        FactSalesSellout.transaction_date >= d_now
    )
    cust_prev_q = select(func.count(func.distinct(FactSalesSellout.customer_id))).where(
        FactSalesSellout.transaction_date >= d_prev_start,
        FactSalesSellout.transaction_date < d_now,
    )
    if distributor_id is not None:
        did = int(distributor_id)
        cust_now_q = cust_now_q.where(FactSalesSellout.distributor_id == did)
        cust_prev_q = cust_prev_q.where(FactSalesSellout.distributor_id == did)

    return {
        "sell_out_this_quarter": {
            "units": cur_units,
            "revenue": cur_rev,
            "has_data": current_quarter_has_data,
            "period_start": q_start.isoformat(),
            "period_end": q_end.isoformat(),
        },
        "sell_out_prior_year_quarter": {
            "units": py_units,
            "revenue": py_rev,
            "period_start": py_start.isoformat(),
            "period_end": py_end.isoformat(),
        },
        "sell_out_yoy_pct": yoy_pct,
        "sell_out_data_vintage": {
            "max_transaction_date": sell_out_max.isoformat() if sell_out_max else None,
            "current_quarter_has_data": current_quarter_has_data,
            "as_of_date": today.isoformat(),
        },
        "total_inventory_units": int(total_inv),
        "weeks_of_cover": weeks_of_cover,
        "woc_source": woc_src,
        "missing_data_alert": not stock_by_pair,
        "replenishment_threshold_weeks": threshold,
        "replenishment_flag": portfolio_replenishment,
        "replenishment_pairs_below_threshold": pairs_below,
        "replenishment_pair_count": pair_count,
        "distributors_reporting": distributors_reporting,
        "distributors_expected": distributors_expected,
        "active_customers_this_period": int(await db.scalar(cust_now_q) or 0),
        "active_customers_prior_period": int(await db.scalar(cust_prev_q) or 0),
        "has_velocity_data": has_sellout_velocity
        or await _has_rows(db, "fact_customer_velocity"),
        "has_forecast_data": await _has_rows(db, "fact_dsi_forecast"),
        "has_reconciliation_data": await _has_rows(db, "fact_inventory_reconciliation"),
        "velocity_grain": "distributor_product",
        "velocity_weekly_units": float(total_weekly_velocity),
    }


@router.get("/sell-out")
async def channel_ops_sell_out(
    db: AsyncSession = Depends(get_db),
    distributor_id: int | None = None,
    product_id: int | None = None,
    customer_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    user: dict | None = Depends(get_optional_current_user),
) -> dict[str, Any]:
    df = _parse_opt_date(date_from)
    dt = _parse_opt_date(date_to)
    skip = (page - 1) * page_size
    tenant_f = where_tenant(FactSalesSellout.tenant_id, user)

    q = (
        select(
            FactSalesSellout,
            DimProduct.sku,
            DimProduct.sales_model_name.label("sales_model_name"),
            DimProduct.name.label("product_name"),
            DimCustomer.name.label("customer_name"),
            DimCustomer.code.label("customer_code"),
            DimDistributor.name.label("distributor_name"),
            DimDistributor.code.label("distributor_code"),
        )
        .join(DimProduct, FactSalesSellout.product_id == DimProduct.id)
        .join(DimCustomer, FactSalesSellout.customer_id == DimCustomer.id)
        .outerjoin(DimDistributor, FactSalesSellout.distributor_id == DimDistributor.id)
        .where(tenant_f)
    )
    if distributor_id is not None:
        q = q.where(FactSalesSellout.distributor_id == int(distributor_id))
    if product_id is not None:
        q = q.where(FactSalesSellout.product_id == int(product_id))
    if customer_id is not None:
        q = q.where(FactSalesSellout.customer_id == int(customer_id))
    if df is not None:
        q = q.where(FactSalesSellout.transaction_date >= df)
    if dt is not None:
        q = q.where(FactSalesSellout.transaction_date <= dt)

    total = int(await db.scalar(select(func.count()).select_from(q.subquery())) or 0)

    prior_units_map: dict[tuple[int, int, int], float] = {}
    if df is not None and dt is not None:
        span = (dt - df).days + 1
        p_end = df - timedelta(days=1)
        p_start = p_end - timedelta(days=span - 1)
        prior_q = (
            select(
                FactSalesSellout.distributor_id,
                FactSalesSellout.product_id,
                FactSalesSellout.customer_id,
                func.sum(FactSalesSellout.units),
            )
            .where(
                FactSalesSellout.transaction_date >= p_start,
                FactSalesSellout.transaction_date <= p_end,
                tenant_f,
            )
            .group_by(
                FactSalesSellout.distributor_id,
                FactSalesSellout.product_id,
                FactSalesSellout.customer_id,
            )
        )
        if distributor_id is not None:
            prior_q = prior_q.where(FactSalesSellout.distributor_id == int(distributor_id))
        if product_id is not None:
            prior_q = prior_q.where(FactSalesSellout.product_id == int(product_id))
        if customer_id is not None:
            prior_q = prior_q.where(FactSalesSellout.customer_id == int(customer_id))
        for row in (await db.execute(prior_q)).all():
            key = (int(row[0] or 0), int(row[1]), int(row[2]))
            prior_units_map[key] = float(row[3] or 0)

    rows = (
        await db.execute(
            q.order_by(desc(FactSalesSellout.transaction_date)).offset(skip).limit(page_size)
        )
    ).all()

    items: list[dict[str, Any]] = []
    for row in rows:
        s = row[0]
        prior_units: float | None = None
        if prior_units_map:
            key = (int(s.distributor_id or 0), int(s.product_id), int(s.customer_id))
            if key in prior_units_map:
                prior_units = prior_units_map[key]
        items.append(channel_sellout_row_dict(s, row, prior_units))

    return {"total": total, "page": page, "page_size": page_size, "items": items}


def channel_sellout_row_dict(s: Any, labels: Any, prior_units: float | None) -> dict[str, Any]:
    """One channel-ops sell-out row (grid ``channel-ops.sell-out``); codes come from the list query's joins."""
    unit_price: float | None = None
    if s.units and float(s.units) != 0:
        unit_price = float(s.revenue) / float(s.units)
    return {
        "date": s.transaction_date.isoformat(),
        "distributor_name": labels.distributor_name,
        "distributor_code": labels.distributor_code,
        "customer_name": labels.customer_name,
        "customer_code": labels.customer_code,
        "product_name": labels.product_name,
        "sku": labels.sku,
        "sales_model_name": labels.sales_model_name,
        "units": float(s.units),
        "unit_price": unit_price,
        "revenue": float(s.revenue),
        "prior_period_units": prior_units,
    }


@router.get("/inventory")
async def channel_ops_inventory(
    db: AsyncSession = Depends(get_db),
    distributor_id: int | None = Query(None),
    product_id: int | None = None,
    woc_source: str | None = Query(None),
    recompute: str | None = Query(None),
    user: dict | None = Depends(get_optional_current_user),
) -> dict[str, Any]:
    if distributor_id is None:
        raise HTTPException(status_code=400, detail="distributor_id is required")

    from app.core.tenant_scope import tenant_id_from_user

    tid = tenant_id_from_user(user if isinstance(user, dict) else None)
    use_live = _wants_live_woc(woc_source, recompute)
    woc_src = "live" if use_live else "observations"

    if use_live:
        derived_rows = await derived_stock_rows_for_distributor(
            db, distributor_id=int(distributor_id), product_id=product_id, tenant_id=tid
        )
        vel_by_pair = await sellout_velocity_52wk_by_dist_product(
            db, distributor_id=int(distributor_id), tenant_id=tid
        )
        velocity_by_product = {pid: vel for (_did, pid), vel in vel_by_pair.items()}
    else:
        obs = await latest_woc_observations(
            db,
            tenant_id=tid,
            distributor_id=int(distributor_id),
            product_id=int(product_id) if product_id is not None else None,
        )
        derived_rows = [
            {
                "distributor_id": r.distributor_id,
                "product_id": r.product_id,
                "snapshot_date": r.snapshot_date.isoformat() if r.snapshot_date else None,
                "reported_soh": r.reported_soh,
                "sell_out_since": r.sell_out_since,
                "landed_since": r.landed_since,
                "derived_stock": r.derived_stock,
                "calculated_soh": None,
                "variance_units": None,
                "reconciliation_status": None,
                "weeks_of_cover": r.weeks_of_cover,
                "weekly_velocity": r.weekly_velocity,
                "replenishment_flag": r.replenishment_flag,
                "cover_as_of_date": r.cover_as_of_date.isoformat(),
                "trigger": r.trigger,
            }
            for r in obs
        ]
        velocity_by_product = {
            r.product_id: r.weekly_velocity for r in obs if r.weekly_velocity is not None
        }

    product_ids = [int(r["product_id"]) for r in derived_rows]
    product_meta: dict[int, tuple[str | None, str | None, str | None]] = {}
    dist_name: str | None = None
    dist_code: str | None = None
    if product_ids:
        prod_rows = (
            await db.execute(
                select(
                    DimProduct.id,
                    DimProduct.sku,
                    DimProduct.name,
                    DimProduct.sales_model_name,
                ).where(DimProduct.id.in_(product_ids))
            )
        ).all()
        product_meta = {int(r[0]): (r[1], r[2], r[3]) for r in prod_rows}
        dist_row = (
            await db.execute(
                select(DimDistributor.code, DimDistributor.name).where(DimDistributor.id == int(distributor_id))
            )
        ).first()
        if dist_row is not None:
            dist_code, dist_name = dist_row[0], dist_row[1]

    threshold = float(REPLENISHMENT_WOC_THRESHOLD_WEEKS)

    # B1-04: distributor×product rollup of demand forecast (next 13 weeks from today).
    demand_by_product: dict[int, float] = {}
    if await _table_exists(db, "fact_demand_forecast"):
        from datetime import date as date_cls

        from app.models.fact_demand_forecast import FactDemandForecast

        today = date_cls.today()
        horizon = today + timedelta(weeks=13)
        fc_rows = (
            await db.execute(
                select(
                    FactDemandForecast.product_id,
                    func.coalesce(func.sum(FactDemandForecast.forecast_units), 0),
                )
                .where(
                    FactDemandForecast.distributor_id == int(distributor_id),
                    FactDemandForecast.period_start >= today,
                    FactDemandForecast.period_start <= horizon,
                    FactDemandForecast.tenant_id == tid,
                )
                .group_by(FactDemandForecast.product_id)
            )
        ).all()
        demand_by_product = {int(r[0]): float(r[1] or 0) for r in fc_rows}

    items: list[dict[str, Any]] = []
    for row in derived_rows:
        pid = int(row["product_id"])
        v52 = velocity_by_product.get(pid)
        derived = float(row["derived_stock"])
        if "weeks_of_cover" in row and not use_live:
            weeks = row.get("weeks_of_cover")
            flag = bool(row.get("replenishment_flag"))
        else:
            weeks = weeks_of_cover_or_none(derived, v52)
            flag = replenishment_flag_v1(weeks, threshold_weeks=threshold)
        items.append(
            channel_inventory_row_dict(
                row,
                product=product_meta.get(pid, (None, None, None)),
                distributor=(dist_code, dist_name),
                velocity_52wk=v52,
                weeks_of_cover=weeks,
                flag=flag,
                threshold=threshold,
                demand_13w=demand_by_product.get(pid),
                woc_source=woc_src,
            )
        )

    return {
        "items": items,
        "total": len(items),
        "woc_source": woc_src,
        "missing_data_alert": not items,
        "replenishment_threshold_weeks": threshold,
        "replenishment_pairs_below_threshold": sum(1 for i in items if i["replenishment_flag"]),
    }


def channel_inventory_row_dict(
    row: dict[str, Any],
    *,
    product: tuple[str | None, str | None, str | None],
    distributor: tuple[str | None, str | None],
    velocity_52wk: float | None,
    weeks_of_cover: float | None,
    flag: bool,
    threshold: float,
    demand_13w: float | None,
    woc_source: str,
) -> dict[str, Any]:
    """One channel-ops inventory row (grid ``channel-ops.inventory``); product = (sku, name, sales model)."""
    sku, pname, sales_model = product
    dist_code, dist_name = distributor
    return {
        "distributor_id": int(row["distributor_id"]),
        "distributor_name": dist_name,
        "distributor_code": dist_code,
        "product_id": int(row["product_id"]),
        "sku": sku,
        "sales_model_name": sales_model,
        "product_name": pname,
        "snapshot_date": row.get("snapshot_date"),
        "reported_soh": float(row["reported_soh"]),
        "sell_out_since": float(row["sell_out_since"]),
        "landed_since": float(row["landed_since"]),
        "derived_stock": float(row["derived_stock"]),
        "calculated_soh": row.get("calculated_soh"),
        "variance_units": row.get("variance_units"),
        "variance_pct": None,
        "reconciliation_status": row.get("reconciliation_status"),
        "velocity_52wk": velocity_52wk,
        "weeks_of_cover": weeks_of_cover,
        "computed_through_date": None,
        "replenishment_flag": flag,
        "replenishment_threshold_weeks": threshold,
        "reorder_signal": flag,  # alias — prefer replenishment_flag (A3-03)
        "velocity_grain": "distributor_product",
        "demand_forecast_units_13w": demand_13w,
        "woc_source": woc_source,
        "cover_as_of_date": row.get("cover_as_of_date"),
    }


@router.get("/movements")
async def channel_ops_movements(
    db: AsyncSession = Depends(get_db),
    distributor_id: int | None = Query(None),
    date_from: str | None = None,
    date_to: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
) -> dict[str, Any]:
    if distributor_id is None:
        raise HTTPException(status_code=400, detail="distributor_id is required")
    df = _parse_opt_date(date_from)
    dt = _parse_opt_date(date_to)
    skip = (page - 1) * page_size

    ship_date_col = func.coalesce(
        EV.ship_confirm_date,
        EV.schedule_ship_date,
    )

    q = apply_active_evidence_filter(
        select(
            EV,
            DimProduct.sku,
            DimProduct.sales_model_name.label("sales_model_name"),
            DimProduct.name.label("product_name"),
            DimDistributor.name.label("distributor_name"),
            DimDistributor.code.label("distributor_code"),
            ship_date_col.label("ship_date"),
        )
        .outerjoin(DimProduct, EV.product_id == DimProduct.id)
        .outerjoin(DimDistributor, EV.distributor_id == DimDistributor.id)
        .where(EV.distributor_id == int(distributor_id)),
        model=EV,
    )
    if df is not None:
        q = q.where(ship_date_col >= df)
    if dt is not None:
        q = q.where(ship_date_col <= dt)

    total = int(await db.scalar(select(func.count()).select_from(q.subquery())) or 0)
    rows = (await db.execute(q.order_by(desc(ship_date_col)).offset(skip).limit(page_size))).all()

    items = [channel_movement_row_dict(row[0], row) for row in rows]
    return {"total": total, "page": page, "page_size": page_size, "items": items}


def channel_movement_row_dict(line: Any, labels: Any) -> dict[str, Any]:
    """One channel-ops movement row (grid ``channel-ops.movements``); names and codes come from the list joins."""
    return {
        "product_id": line.product_id,
        "sku": labels.sku,
        "sales_model_name": labels.sales_model_name,
        "product_name": labels.product_name,
        "order_no": line.order_no,
        "delivery_no": line.delivery_no,
        "ship_date": labels.ship_date.isoformat() if labels.ship_date else None,
        "units_shipped": float(line.quantity) if line.quantity is not None else None,
        "line_state": line.line_state,
        "distributor_name": labels.distributor_name,
        "distributor_code": labels.distributor_code,
    }


@router.get("/forecasts")
async def channel_ops_forecasts(
    db: AsyncSession = Depends(get_db),
    distributor_id: int | None = Query(None),
    product_id: int | None = None,
    weeks_ahead: int = Query(13, ge=1, le=26),
) -> dict[str, Any]:
    if distributor_id is None:
        raise HTTPException(status_code=400, detail="distributor_id is required")
    if not await _table_exists(db, "fact_dsi_forecast"):
        return {"items": [], "total": 0}

    today = date.today()
    horizon = today + timedelta(days=weeks_ahead * 7)
    q = (
        select(
            FactDsiForecast,
            DimProduct.sku,
            DimProduct.sales_model_name.label("sales_model_name"),
            DimProduct.name.label("product_name"),
        )
        .join(DimProduct, FactDsiForecast.product_id == DimProduct.id)
        .where(
            FactDsiForecast.distributor_id == int(distributor_id),
            FactDsiForecast.forecast_date <= horizon,
            FactDsiForecast.forecast_date >= today,
        )
    )
    if product_id is not None:
        q = q.where(FactDsiForecast.product_id == int(product_id))

    rows = (await db.execute(q.order_by(FactDsiForecast.forecast_date.asc()))).all()
    items = []
    for row in rows:
        f = row[0]
        items.append(
            {
                "product_id": f.product_id,
                "sku": row.sku,
                "sales_model_name": row.sales_model_name,
                "product_name": row.product_name,
                "forecast_date": f.forecast_date.isoformat(),
                "forecast_units": float(f.forecast_units),
                "upper_band": float(f.upper_band) if f.upper_band is not None else None,
                "lower_band": float(f.lower_band) if f.lower_band is not None else None,
                "confidence_level": f.confidence_level,
                "velocity_basis": f.velocity_basis,
                "generated_at": f.generated_at.isoformat() if f.generated_at else None,
            }
        )
    return {"items": items, "total": len(items)}


LAB_WOC_BUCKETS = ("<1w", "1–2w", "2–4w", "4–6w", "6–8w", "8w+")


def _woc_histogram_bucket(weeks: float | None) -> str | None:
    if weeks is None:
        return None
    if weeks < 2:
        return "lt2"
    if weeks < 4:
        return "2to4"
    if weeks < 8:
        return "4to8"
    if weeks < 13:
        return "8to13"
    return "gte13"


def _lab_woc_bucket(weeks: float | None) -> str | None:
    """Six-bucket histogram from design-lab Cover (8w+ is ≥8)."""
    if weeks is None:
        return None
    if weeks < 1:
        return "<1w"
    if weeks < 2:
        return "1–2w"
    if weeks < 4:
        return "2–4w"
    if weeks < 6:
        return "4–6w"
    if weeks < 8:
        return "6–8w"
    return "8w+"


def _cover_pair_status(weeks: float | None) -> str | None:
    """Lab status bands: <2 breach, 2–4 watch, >8 excess, else ok. Null WOC is unbanded."""
    if weeks is None:
        return None
    if weeks < 2:
        return "breach"
    if weeks < 4:
        return "watch"
    if weeks > 8:
        return "excess"
    return "ok"


def _empty_cover_distribution() -> dict[str, Any]:
    return {
        "data_unavailable": True,
        "pair_count": 0,
        "under_4w": 0,
        "mean_woc": None,
        "buckets": {"lt2": 0, "2to4": 0, "4to8": 0, "8to13": 0, "gte13": 0},
        "lab_buckets": [{"bucket": b, "pairs": 0} for b in LAB_WOC_BUCKETS],
        "headlines": {
            "soh": 0.0,
            "network_cover": None,
            "pairs": 0,
            "with_woc": 0,
            "distributor_count": 0,
            "breach": 0,
            "watch": 0,
            "excess": 0,
        },
        "items": [],
        "cover_as_of_date": None,
        "weekly_flow": {"points": [], "sell_out_through": None, "shipped_through": None},
        "scopes": {"distributors": [], "families": []},
    }


async def _cover_weekly_flow(db: AsyncSession, tid: str, weeks: int = 13) -> dict[str, Any]:
    """Last N ISO weeks of sell-out units vs inbound quantity, anchored at the later tape date."""
    so_max = await db.scalar(
        select(func.max(FactSalesSellout.transaction_date)).where(FactSalesSellout.tenant_id == tid)
    )
    in_date = func.coalesce(FactInboundShipment.ship_confirm_date, FactInboundShipment.pod_date)
    in_max = await db.scalar(
        select(func.max(in_date)).where(FactInboundShipment.tenant_id == tid, live_line(FactInboundShipment.line_state))
    )
    dates =[d for d in (so_max, in_max) if d is not None]
    empty = {"points": [], "sell_out_through": so_max.isoformat() if so_max else None, "shipped_through": in_max.isoformat() if in_max else None}
    if not dates:
        return empty
    end = max(dates)
    start = end - timedelta(days=weeks * 7)

    so_week = _iso_week_start_expr(FactSalesSellout.transaction_date)
    so_rows = (
        await db.execute(
            select(so_week.label("wk"), func.coalesce(func.sum(FactSalesSellout.units), 0))
            .where(FactSalesSellout.tenant_id == tid)
            .where(FactSalesSellout.transaction_date >= start)
            .where(FactSalesSellout.transaction_date <= end)
            .group_by(so_week)
        )
    ).all()
    in_week = _iso_week_start_expr(in_date)
    twin = twin_remainder(FactInboundShipment)  # counted quantity (D-0057 + D-0065)
    in_rows = (
        await db.execute(
            select(in_week.label("wk"), func.coalesce(func.sum(twin.counted_quantity), 0))
            .select_from(FactInboundShipment)
            .outerjoin(twin.subquery, twin.onclause)
            .where(FactInboundShipment.tenant_id == tid)
            .where(in_date.is_not(None))
            .where(in_date >= start)
            .where(in_date <= end)
            .where(twin.kept)
            .group_by(in_week)
        )
    ).all()

    sell = {_week_monday(r.wk): float(r[1] or 0) for r in so_rows}
    ship = {_week_monday(r.wk): float(r[1] or 0) for r in in_rows}
    cursor = start - timedelta(days=start.weekday())
    points: list[dict[str, Any]] = []
    while cursor <= end:
        iso = cursor.isocalendar()
        points.append(
            {
                "week": f"W{iso.week:02d}",
                "week_start": cursor.isoformat(),
                "sellOut": sell.get(cursor, 0.0),
                "shipped": ship.get(cursor, 0.0),
            }
        )
        cursor += timedelta(days=7)
    return {
        "points": points,
        "sell_out_through": so_max.isoformat() if so_max else None,
        "shipped_through": in_max.isoformat() if in_max else None,
    }


def cover_item_dict(
    r: Any,
    *,
    distributor: tuple[str, str],
    product: tuple[str, str, str, str],
    inbound_open: float,
    status: str | None,
    lab_bucket: str | None,
    today: date,
) -> dict[str, Any]:
    """One cover-distribution pair row (grid ``cover.distribution``); product = (sku, name, family, sales model)."""
    d_code, d_name = distributor
    sku, p_name, family, sales_model_name = product
    return {
        "id": f"{r.distributor_id}-{r.product_id}",
        "distributor_id": r.distributor_id,
        "distributor_code": d_code,
        "distributor_name": d_name or d_code or f"Distributor {r.distributor_id}",
        "product_id": r.product_id,
        "sku": sku,
        "sales_model_name": sales_model_name,
        "product_name": p_name or sku or f"Product {r.product_id}",
        "family": family,
        "weeks_of_cover": r.weeks_of_cover,
        "derived_stock": r.derived_stock,
        "weekly_velocity": r.weekly_velocity,
        "inbound_open": inbound_open,
        "vintage_days": max(0, (today - r.cover_as_of_date).days),
        "status": status,
        "lab_bucket": lab_bucket,
        "replenishment_flag": r.replenishment_flag,
        "cover_as_of_date": r.cover_as_of_date.isoformat(),
    }


async def _open_inbound_by_pair(db: AsyncSession, tid: str) -> dict[tuple[int, int], float]:
    """Open inbound units per (distributor, product): not landed, still on the book.

    Counted quantity (D-0057 + D-0065): a covered open twin is skipped, a partly shipped one adds its
    remainder. ``twin.kept`` also leaves out every closed fact (the shared live-line rule, GOV-008 B1).
    """
    twin = twin_remainder(FactInboundShipment)
    open_rows = (
        await db.execute(
            select(
                FactInboundShipment.distributor_id,
                FactInboundShipment.product_id,
                func.coalesce(func.sum(twin.counted_quantity), 0),
            )
            .select_from(FactInboundShipment)
            .outerjoin(twin.subquery, twin.onclause)
            .where(FactInboundShipment.tenant_id == tid)
            .where(FactInboundShipment.pod_date.is_(None))
            .where(FactInboundShipment.distributor_id.is_not(None))
            .where(FactInboundShipment.product_id.is_not(None))
            .where(twin.kept)
            .group_by(FactInboundShipment.distributor_id, FactInboundShipment.product_id)
        )
    ).all()
    return {(int(r.distributor_id), int(r.product_id)): float(r[2] or 0) for r in open_rows}


@router.get("/cover-distribution")
async def channel_ops_cover_distribution(
    db: AsyncSession = Depends(get_db),
    user: dict | None = Depends(get_optional_current_user),
) -> dict[str, Any]:
    """Book-wide weeks-of-cover histogram for Stock · Cover lens (read-model only).

    The Dashboard, the Stock header and the Cover view ask for the same answer: identical calls share
    one load (``shared_read``: per tenant, role, product lines and My accounts).
    """
    from app.core.tenant_scope import tenant_id_from_user
    from app.query.shared_reads import shared_read

    tid = tenant_id_from_user(user if isinstance(user, dict) else None)
    return await shared_read(
        "cover-distribution", {"today": date.today()}, tid, lambda: _cover_distribution(db, tid)
    )


async def _cover_distribution(db: AsyncSession, tid: str) -> dict[str, Any]:
    # The latest tape, open inbound, and the weekly flow do not depend on each
    # other. Overlapping them is what keeps this route inside its time budget.
    obs, inbound_open, weekly_flow = await gather_reads(
        db,
        lambda s: latest_woc_observations(s, tenant_id=tid),
        lambda s: _open_inbound_by_pair(s, tid),
        lambda s: _cover_weekly_flow(s, tid),
    )
    if not obs:
        return _empty_cover_distribution()

    dist_ids = {r.distributor_id for r in obs}
    prod_ids = {r.product_id for r in obs}
    dist_map: dict[int, tuple[str, str]] = {}
    prod_map: dict[int, tuple[str, str, str, str]] = {}
    if dist_ids:
        dist_rows = (
            await db.execute(
                select(DimDistributor.id, DimDistributor.code, DimDistributor.name).where(
                    DimDistributor.id.in_(dist_ids)
                )
            )
        ).all()
        dist_map = {int(r.id): (str(r.code or ""), str(r.name or "")) for r in dist_rows}
    if prod_ids:
        prod_rows = (
            await db.execute(
                select(
                    DimProduct.id,
                    DimProduct.sku,
                    DimProduct.name,
                    DimProduct.sales_model_name,
                    DimProduct.product_line,
                    DimProduct.category,
                ).where(DimProduct.id.in_(prod_ids))
            )
        ).all()
        for r in prod_rows:
            family = (r.product_line or r.category or "Unclassified").strip() or "Unclassified"
            prod_map[int(r.id)] = (
                str(r.sku or ""),
                str(r.name or ""),
                family,
                str(r.sales_model_name or ""),
            )

    buckets: dict[str, int] = {"lt2": 0, "2to4": 0, "4to8": 0, "8to13": 0, "gte13": 0}
    lab_counts = {b: 0 for b in LAB_WOC_BUCKETS}
    woc_values: list[float] = []
    items: list[dict[str, Any]] = []
    max_cover_date: date | None = None
    soh_total = 0.0
    vel_total = 0.0
    breach = watch = excess = 0
    dist_pair_counts: dict[int, int] = {}
    family_pair_counts: dict[str, int] = {}
    today = date.today()

    for r in obs:
        bucket = _woc_histogram_bucket(r.weeks_of_cover)
        if bucket:
            buckets[bucket] += 1
        lab_b = _lab_woc_bucket(r.weeks_of_cover)
        if lab_b:
            lab_counts[lab_b] += 1
        status = _cover_pair_status(r.weeks_of_cover)
        if status == "breach":
            breach += 1
        elif status == "watch":
            watch += 1
        elif status == "excess":
            excess += 1
        if r.weeks_of_cover is not None:
            woc_values.append(float(r.weeks_of_cover))
        if max_cover_date is None or r.cover_as_of_date > max_cover_date:
            max_cover_date = r.cover_as_of_date
        soh_total += float(r.derived_stock or 0)
        if r.weekly_velocity is not None:
            vel_total += float(r.weekly_velocity)
        d_code, d_name = dist_map.get(r.distributor_id, ("", f"Distributor {r.distributor_id}"))
        sku, p_name, family, sales_model_name = prod_map.get(
            r.product_id, ("", f"Product {r.product_id}", "Unclassified", "")
        )
        dist_pair_counts[r.distributor_id] = dist_pair_counts.get(r.distributor_id, 0) + 1
        family_pair_counts[family] = family_pair_counts.get(family, 0) + 1
        items.append(
            cover_item_dict(
                r,
                distributor=(d_code, d_name),
                product=(sku, p_name, family, sales_model_name),
                inbound_open=inbound_open.get((r.distributor_id, r.product_id), 0.0),
                status=status,
                lab_bucket=lab_b,
                today=today,
            )
        )

    pair_count = len(obs)
    under_4w = buckets["lt2"] + buckets["2to4"]
    mean_woc = round(sum(woc_values) / len(woc_values), 1) if woc_values else None
    network_cover = round(soh_total / vel_total, 1) if vel_total else None
    scopes_distributors = [
        {
            "id": did,
            "code": dist_map.get(did, ("", ""))[0] or str(did),
            "name": dist_map.get(did, ("", f"Distributor {did}"))[1] or dist_map.get(did, ("", ""))[0],
            "pairs": n,
        }
        for did, n in sorted(dist_pair_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    scopes_families = [
        {"family": fam, "pairs": n} for fam, n in sorted(family_pair_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    return {
        "data_unavailable": False,
        "pair_count": pair_count,
        "under_4w": under_4w,
        "mean_woc": mean_woc,
        "buckets": buckets,
        "lab_buckets": [{"bucket": b, "pairs": lab_counts[b]} for b in LAB_WOC_BUCKETS],
        "headlines": {
            "soh": round(soh_total, 1),
            "network_cover": network_cover,
            "pairs": pair_count,
            "with_woc": len(woc_values),
            "distributor_count": len(dist_pair_counts),
            "breach": breach,
            "watch": watch,
            "excess": excess,
        },
        "items": items,
        "cover_as_of_date": max_cover_date.isoformat() if max_cover_date else None,
        "weekly_flow": weekly_flow,
        "scopes": {"distributors": scopes_distributors, "families": scopes_families},
    }
