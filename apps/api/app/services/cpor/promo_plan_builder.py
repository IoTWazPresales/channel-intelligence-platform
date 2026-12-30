"""B4 — promotion plan builder draft (per-line grid, create-from-draft).

Compose is the primary surface. Optional create-from-draft writes a **draft** CPOR case
via the existing case/line path (no parallel economics ledger). Create carries operator
edits (D-051–D-053).

Price, cost, stock and run rate for a line come from the customer's own
``fact_customer_sellthrough`` rows; see ``planner_sellthrough`` for the definitions. A figure
sell-through does not carry is returned as missing with a reason. The suggested price and quantity
come from ``planner_signals``, with ranges and evidence. The planned reservation of the
budget check is the line-up's own (``lineup.budget_position``), with what it covers. See
``docs/specs/PLANNER_INTELLIGENCE.md``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, load_only

from app.models.cpor import CporCase, CporCaseLine
from app.models.customer_report_config import CustomerReportConfig
from app.models.dimensions import DimCompetitorBrand, DimCompetitorProduct, DimCustomer, DimProduct
from app.models.facts import FactCompetitorMapping, FactCompetitorPrice
from app.services import commercial_tenant_profile as tenant_profile
from app.services.commercial_planner.lineup_period_canonical import (
    normalize_period_label,
    parse_period_filter_to_year_quarter,
    period_label_sql_variants,
    quarter_bounds_from_period_start,
)
from app.services.cpor import planner_sellthrough
from app.services.cpor.case_customers import case_customer_ids, line_customer_id
from app.services.cpor.intake_weighted_mac import suggest_sellthrough_mac
from app.services.cpor.line_file_values import line_srp
from app.services.cpor.pivot import counted_support_sql
from app.services.cpor.planner_signals.compose import (
    Plan,
    PriceEndings,
    compose,
    lower_shelf_price,
    price_endings,
)
from app.services.cpor.planner_signals.memory import (
    Memory,
    load_memory,
    price_points,
    shelf_prices,
)
from app.services.cpor.promotion_type_vocab import (
    DEFAULT_CUSTOMER_PROMOTION_TYPE,
    require_channel,
    require_promotion_type,
)
from app.services.lineup.budget_position import (
    RESERVATION_PARTIAL,
    derive_planned_reservations_sync,
)
from app.services.lineup.cover_policy import resolve_target_cover_weeks_sync
from app.services.store_dc.rules import (
    DEFAULT_SLOW_COVER_MULTIPLE,
    is_slow,
)
from app.services.store_dc.rules import (
    slow_multiple as configured_slow_multiple,
)

logger = logging.getLogger(__name__)

EDITABLE_PLANNER_FIELDS = (
    "estimate_qty",
    "cost_basis",
    "srp",
    "cover_weeks",
    "distributor_id",
    "pod_quarter",
)
COST_SOURCE_MANUAL = "manual"
COST_SOURCE_SELLTHROUGH = "cst_reported"
PRODUCT_SET_SELLTHROUGH = "customer_sellthrough"
PRODUCT_SET_SEED = "seed_case_lines"
PRODUCT_SET_EXPLICIT = "line_specs"
# A proposed plan is a customer promotion: the first customer sell-through type from the vocabulary
# (Warren: "Correct, Sell through, sell out is disti to reseller and is still valuable but not here.").
DEFAULT_PROPOSAL_PROMOTION_TYPE = DEFAULT_CUSTOMER_PROMOTION_TYPE
# The operator typed the planned support, so the line-up reservation is not used.
RESERVATION_TYPED = "typed"
MONEY_STATUS_NOT_AVAILABLE = "not_available"
SUGGESTED_QTY_KEY = "suggested_estimate_qty"


def window_from_period_label(period_label: str | None) -> tuple[date, date]:
    """Inclusive quarter window for a period token (``2026Q2`` / ``2026 Q2`` / ``26Q2``)."""
    if not period_label or not str(period_label).strip():
        raise ValueError("unparseable_period_label")
    year, q = parse_period_filter_to_year_quarter(period_label)
    if year is None or q is None:
        raise ValueError(f"unparseable_period_label={period_label!r}")
    start_month = 3 * (int(q) - 1) + 1
    start = date(int(year), start_month, 1)
    q_start, q_end_excl = quarter_bounds_from_period_start(start)
    return q_start, q_end_excl - timedelta(days=1)


# Reads used by propose. Window columns stay on the model for the case-line grain;
# these queries do not need them, so a database that has not added them yet still loads.
_CASE_LINE_PROPOSE_READ = (
    CporCaseLine.id,
    CporCaseLine.case_id,
    CporCaseLine.customer_id,
    CporCaseLine.product_id,
    CporCaseLine.distributor_id,
    CporCaseLine.pod_quarter,
    CporCaseLine.srp,
    CporCaseLine.not_in_file,
    CporCaseLine.estimate_qty,
)


def _seed_lines(
    session: Session, case_id: int, *, customer_id: int | None, product_id: int | None = None
) -> list[CporCaseLine]:
    """The seed case's lines for the customer being planned.

    A customer that is not on the case (a case copied to someone else) takes every line.
    """
    stmt = select(CporCaseLine).options(load_only(*_CASE_LINE_PROPOSE_READ)).where(CporCaseLine.case_id == case_id)
    if product_id is not None:
        stmt = stmt.where(CporCaseLine.product_id == int(product_id))
    lines = list(session.scalars(stmt.order_by(CporCaseLine.id.asc())).all())
    own = [line for line in lines if customer_id is not None and getattr(line, "customer_id", None) == int(customer_id)]
    return own or lines


def _specs_from_sellthrough(
    session: Session, *, customer_id: int, period_label: str, tenant_id: str = "default"
) -> list[dict[str, Any]]:
    """The customer's own sell-through products: sold, or held stock, inside the run-rate window.

    Price, cost and units are filled per line from the same sell-through (see
    ``_compose_suggestion_row``); a spec carries only the product and the quarter.
    """
    cutoff = planner_sellthrough.window_cutoff(
        session,
        tenant_id=tenant_id,
        customer_id=int(customer_id),
        window_weeks=planner_sellthrough.run_rate_weeks(),
    )
    product_ids = planner_sellthrough.products_in_window(
        session, tenant_id=tenant_id, customer_id=int(customer_id), cutoff=cutoff
    )
    return [
        {
            "seed_line_id": None,
            "product_id": int(pid),
            "distributor_id": None,
            "srp": None,
            "estimate_qty": 0.0,
            "pod_quarter": normalize_period_label(period_label),
            "cover_override": None,
        }
        for pid in product_ids
    ]


def product_specs_for_customer_period(
    session: Session, *, customer_id: int, period_label: str, tenant_id: str = "default"
) -> tuple[list[dict[str, Any]], str | None]:
    specs = _specs_from_sellthrough(
        session, customer_id=customer_id, period_label=period_label, tenant_id=tenant_id
    )
    if specs:
        return specs, PRODUCT_SET_SELLTHROUGH
    return [], None


def sellthrough_volume_sync(
    session: Session,
    *,
    product_id: int | None,
    customer_id: int | None,
    horizon_weeks: int = 13,
    tenant_id: str = "default",
    book: planner_sellthrough.SellthroughBook | None = None,
) -> dict[str, Any]:
    """Expected units: the customer's sell-through run rate for the product times the horizon."""
    if book is None and customer_id is not None and product_id is not None:
        book = planner_sellthrough.read_book(
            session,
            tenant_id=tenant_id,
            customer_id=int(customer_id),
            product_ids=[int(product_id)],
            want=("window",),
        )
    if book is None or product_id is None:
        book = planner_sellthrough.SellthroughBook(
            customer_id=None, window_weeks=planner_sellthrough.run_rate_weeks()
        )
    volume = planner_sellthrough.volume_from_figures(
        book.figures(int(product_id) if product_id is not None else 0), horizon_weeks=horizon_weeks
    )
    volume["grain_filters"] = {"product_id": product_id, "customer_id": customer_id}
    return volume


def derive_planned_reservation_sync(
    session: Session,
    *,
    period_label: str | None = None,
    limit: int = 5000,
) -> dict[str, Any]:
    """Planned reservation for the budget check: the budget position's own calculation, totalled.

    ``status`` is ``ok``, ``partial``, ``not_configured`` or ``no_lineup`` and ``coverage`` says
    which items were left out and why. With nothing calculated every amount is ``None``, never 0.
    """
    planned, coverage = derive_planned_reservations_sync(
        session, period_label=period_label, limit=limit
    )
    return {
        "available": bool(planned),
        "status": coverage["status"],
        "coverage": coverage,
        "planned_reservation_usd": sum(p["reserved_amount"] for p in planned) if planned else None,
        "planned_revenue_usd": sum(p["revenue"] for p in planned) if planned else None,
        "from_lineup_derived": bool(planned),
    }


def _cost_payload(sug: Any) -> dict[str, Any]:
    """Per-line cost payload. ``intake_weighted`` is the response key the planner screens read."""
    evidence = dict(sug.evidence or {})
    return {
        "cost_basis": float(sug.cost_basis) if sug.cost_basis is not None else None,
        "cost_source": sug.cost_source,
        "evidence": evidence,
        "flags": list(sug.flags or []),
        # Compatibility keys for sources the planner no longer uses.
        "bucket_a_on_hand": None,
        "bucket_b_intake": None,
        "planned_supply": None,
        "sellout_value": None,
        "disti_cost": None,
        "blend": evidence.get("blend"),
        "not_in_blend": list(evidence.get("not_in_blend") or []),
    }


def _row_key(
    *,
    product_id: int,
    distributor_id: int | None,
    pod_quarter: str | None,
    seed_line_id: int | None,
) -> str:
    dist = "" if distributor_id is None else str(int(distributor_id))
    qtr = pod_quarter or ""
    seed = "new" if seed_line_id is None else str(int(seed_line_id))
    return f"{int(product_id)}:{dist}:{qtr}:{seed}"


def _spec_from_seed_line(line: CporCaseLine) -> dict[str, Any]:
    return {
        "seed_line_id": int(line.id),
        "product_id": int(line.product_id),
        "distributor_id": int(line.distributor_id) if line.distributor_id is not None else None,
        "srp": line_srp(line),
        "estimate_qty": float(line.estimate_qty or 0),
        "pod_quarter": line.pod_quarter,
        "cover_override": None,
    }


def _normalize_line_spec(raw: dict[str, Any]) -> dict[str, Any]:
    pid = int(raw["product_id"])
    did = raw.get("distributor_id")
    cover = raw.get("cover_override")
    return {
        "seed_line_id": int(raw["seed_line_id"]) if raw.get("seed_line_id") is not None else None,
        "product_id": pid,
        "distributor_id": int(did) if did is not None else None,
        "srp": float(raw["srp"]) if raw.get("srp") is not None else None,
        "estimate_qty": float(raw["estimate_qty"] or 0)
        if raw.get("estimate_qty") is not None
        else 0.0,
        "pod_quarter": raw.get("pod_quarter"),
        "cover_override": float(cover) if cover is not None else None,
    }


def _collect_line_specs(
    session: Session,
    *,
    seed: CporCase | None,
    product_id: int | None,
    extra_lines: list[dict[str, Any]] | None,
    line_specs: list[dict[str, Any]] | None,
    customer_id: int | None = None,
    period_label: str | None = None,
    tenant_id: str = "default",
) -> tuple[list[dict[str, Any]], str | None]:
    if line_specs is not None:
        return [_normalize_line_spec(s) for s in line_specs], PRODUCT_SET_EXPLICIT
    specs: list[dict[str, Any]] = []
    source: str | None = None
    if seed is not None:
        for line in _seed_lines(
            session,
            int(seed.id),
            customer_id=customer_id if customer_id is not None else seed.customer_id,
            product_id=product_id,
        ):
            specs.append(_spec_from_seed_line(line))
        if specs:
            source = PRODUCT_SET_SEED
    elif customer_id is not None and period_label:
        specs, source = product_specs_for_customer_period(
            session, customer_id=int(customer_id), period_label=period_label, tenant_id=tenant_id
        )
        if product_id is not None:
            specs = [s for s in specs if int(s["product_id"]) == int(product_id)]
    for extra in extra_lines or []:
        specs.append(_normalize_line_spec(extra))
        if source is None:
            source = PRODUCT_SET_EXPLICIT
    return specs, source


COVER_NOTE = (
    "Observed cover is customer stock divided by this customer's sell-through run rate. It does "
    "not change the stored cover target and it is not stored. Units above that target can feed "
    "the suggested quantity. The flag does not block a save."
)


def _cover_from_figures(
    figures: dict[str, Any], *, target_weeks: float | None, multiple: float
) -> dict[str, Any]:
    weeks = figures.get("cover_weeks")
    flag = None
    if weeks is not None:
        flag = (
            "high_cover"
            if target_weeks is not None and is_slow(weeks, float(target_weeks), multiple)
            else "observed_cover"
        )
    rate = figures.get("weekly_rate")
    soh = figures.get("soh_units")
    return {
        "weeks": None if weeks is None else round(float(weeks), 4),
        "flag": flag,
        "grain": "customer_sku",
        "writes_target_cover": False,
        "soh_units": None if soh is None else round(float(soh), 4),
        "weekly_rate": None if rate is None else round(float(rate), 4),
        "window_weeks": figures.get("window_weeks"),
        "weeks_used": figures.get("weeks_used"),
        "last_reported_week": figures.get("last_reported_week"),
        "cover_reason": figures.get("cover_reason"),
        "soh_reason": figures.get("soh_reason"),
        "units_reason": figures.get("units_reason"),
        "note": COVER_NOTE,
    }


def customer_sku_cover_from_rows(
    rows: list[Any],
    *,
    target_weeks: float | None,
    multiple: float = DEFAULT_SLOW_COVER_MULTIPLE,
    window_weeks: int | None = None,
) -> dict[str, Any]:
    """Customer × product cover from reported sell-through. Not stored, and not a target.

    Rows are ``(period, grain, kind, units, soh, site)``. The run rate is the mean weekly
    units over the most recent ``window_weeks`` reported weeks (configured, default 8); stock is
    each site's latest report; cover is stock divided by the run rate. Grain follows the
    store/DC read model: when any row names a site, rows with no site label are the collapsed
    chain grain and are left out, so a chain report is never added on top of its sites.
    """
    weeks = int(window_weeks) if window_weeks is not None else planner_sellthrough.run_rate_weeks()
    figures = planner_sellthrough.figures_from_rows(rows, None, None, window_weeks=weeks)
    return _cover_from_figures(figures, target_weeks=target_weeks, multiple=multiple)


def _approved_competitor_prices(session: Session, product_id: int) -> list[dict[str, Any]]:
    """Latest approved competitor price per brand and SKU. Empty when nothing is mapped."""
    price_rows = session.execute(
        select(
            DimCompetitorBrand.name,
            DimCompetitorProduct.sku,
            DimCompetitorProduct.name,
            FactCompetitorPrice.price,
            FactCompetitorPrice.observed_at,
        )
        .select_from(FactCompetitorMapping)
        .join(
            DimCompetitorProduct,
            DimCompetitorProduct.id == FactCompetitorMapping.competitor_product_id,
        )
        .join(DimCompetitorBrand, DimCompetitorBrand.id == DimCompetitorProduct.brand_id)
        .join(
            FactCompetitorPrice,
            FactCompetitorPrice.competitor_product_id == DimCompetitorProduct.id,
        )
        .where(
            FactCompetitorMapping.product_id == int(product_id),
            FactCompetitorMapping.approval_status.in_(("approved", "auto")),
        )
        .order_by(FactCompetitorPrice.observed_at.desc())
    ).all()
    seen: set[tuple[Any, ...]] = set()
    prices: list[dict[str, Any]] = []
    for brand, sku, name, price, observed in price_rows:
        if price is None:
            continue
        key = (brand, sku, name)
        if key in seen:
            continue
        seen.add(key)
        label = " ".join(
            part for part in (str(brand or "").strip(), str(name or sku or "").strip()) if part
        )
        prices.append({"label": label, "price": float(price), "observed": str(observed)[:10]})
    return prices


def _customer_slow_multiple(session: Session, customer_id: int) -> float:
    cfg = session.scalar(
        select(CustomerReportConfig).where(CustomerReportConfig.customer_id == int(customer_id))
    )
    return configured_slow_multiple(cfg)


def load_promotion_line_evidence(
    session: Session,
    *,
    customer_id: int | None,
    product_id: int,
    distributor_id: int | None,
    target_weeks: float | None = None,
    tenant_id: str = "default",
    slow_multiple: float | None = None,
    book: planner_sellthrough.SellthroughBook | None = None,
) -> dict[str, Any]:
    """Customer × product stock health for one plan line, from sell-through only.

    The shopper listing, the approved competitor prices and the distributor's weeks of cover are
    not read any more. Their response keys stay and say they are unavailable.
    ``distributor_id`` is accepted for callers and unused.
    ``slow_multiple`` defaults to the customer's configured slow-cover multiple, the same setting
    the store and DC board uses, and the shared fallback when none is stored. ``book`` carries
    sell-through already read for the whole draft; without it one read is made for this product.
    """
    del distributor_id
    unused = "The planner uses customer sell-through only. This source is not read."
    listing: dict[str, Any] = {
        "listed": None,
        "listing_count": None,
        "status": None,
        "last_observed_price": None,
        "data_unavailable": True,
        "reason": "not_a_sellthrough_source",
        "note": unused,
    }
    competitor: dict[str, Any] = {
        "data_unavailable": True,
        "row_count": 0,
        "price": None,
        "prices": [],
        "mapped": False,
        "reason": "not_a_sellthrough_source",
        "note": unused,
    }
    cover: dict[str, Any] = {
        "weeks": None,
        "flag": None,
        "grain": "customer_sku",
        "writes_target_cover": False,
        "distributor_product_weeks": None,
        "soh_units": None,
        "weekly_rate": None,
        "window_weeks": planner_sellthrough.run_rate_weeks(),
        "cover_reason": planner_sellthrough.NO_CUSTOMER,
        "note": COVER_NOTE,
    }
    try:
        if customer_id is not None:
            multiple = slow_multiple
            if multiple is None:
                multiple = _customer_slow_multiple(session, int(customer_id))
            cover["slow_multiple"] = float(multiple)
            if book is None:
                book = planner_sellthrough.read_book(
                    session,
                    tenant_id=tenant_id,
                    customer_id=int(customer_id),
                    product_ids=[int(product_id)],
                    want=("window",),
                )
            cover.update(
                _cover_from_figures(
                    book.figures(int(product_id)), target_weeks=target_weeks, multiple=multiple
                )
            )
    except Exception:
        logger.exception(
            "promotion line evidence read failed customer_id=%s product_id=%s",
            customer_id,
            product_id,
        )
        listing["data_unavailable"] = True
        competitor["data_unavailable"] = True
        cover["data_unavailable"] = True
        return {
            "listing": listing,
            "competitor_price": competitor,
            "observed_cover": cover,
            "read_failed": True,
        }
    return {
        "listing": listing,
        "competitor_price": competitor,
        "observed_cover": cover,
        "read_failed": False,
    }


QUANTITY_FORMULA = (
    "Expected units: run rate a week, times the weeks of the promotion, times the usual uplift. "
    "Stock to add: expected units and the cover target, less the stock at the start. A Sell-Through "
    "promotion uses expected units, a stock promotion uses stock to add, and any other type is "
    "yours to choose. Nothing here blocks a save."
)
NO_AUTOMATIC_CHOICE = "no_automatic_choice_for_type"


@dataclass
class PlannerSignals:
    """Past promotions, shelf prices and settings, read once for the whole draft."""

    as_of: date
    plan_type: str
    window_start: date
    window_end: date
    memory: Memory = field(default_factory=lambda: Memory([], []))
    memory_state: str = "used"
    shelf: dict[int, list[tuple[date, float]]] = field(default_factory=dict)
    shelf_state: str = "used"
    endings: PriceEndings | None = None
    vat_rate: float | None = None
    margin_floor: float | None = None
    currency: str | None = None


def load_planner_signals(
    session: Session,
    *,
    tenant_id: str,
    customer_id: int | None,
    product_ids: list[int],
    plan_type: str,
    window_start: date,
    window_end: date,
    as_of: date | None = None,
) -> PlannerSignals:
    """A failed read marks its own signal as failed. The rest of the draft still loads."""
    day = as_of or date.today()
    out = PlannerSignals(day, plan_type, window_start, window_end)
    out.vat_rate = tenant_profile.configured_vat_rate_pct(tenant_id)
    out.margin_floor = tenant_profile.planner_margin_floor_pct(tenant_id)
    out.currency = tenant_profile.tenant_currency_code(tenant_id)
    try:
        with session.begin_nested():
            out.memory = load_memory(
                session, tenant_id=tenant_id, as_of=day, vat_rate=out.vat_rate
            )
    except Exception:
        logger.exception("planner past promotions read failed customer_id=%s", customer_id)
        out.memory_state = "failed"
    if customer_id is not None:
        try:
            with session.begin_nested():
                out.shelf = shelf_prices(
                    session, customer_id=int(customer_id), product_ids=product_ids, as_of=day
                )
        except Exception:
            logger.exception("planner shelf price read failed customer_id=%s", customer_id)
            out.shelf_state = "failed"
    try:
        with session.begin_nested():
            points = price_points(
                session, tenant_id=tenant_id, as_of=day, results=out.memory.results
            )
        out.endings = price_endings(points, int(customer_id or 0))
    except Exception:
        # Without endings the plain figure is shown, and the line says it is not rounded.
        logger.exception("planner price endings read failed customer_id=%s", customer_id)
    return out


def _line_intelligence(
    signals: PlannerSignals,
    *,
    customer_id: int | None,
    product_id: int,
    figures: dict[str, Any],
    weekly_units: dict[date, float],
    cover_weeks: float | None,
    cover_source: str | None,
    line_price: float | None,
) -> dict[str, Any]:
    shelf = lower_shelf_price(signals.shelf.get(int(product_id), []), weekly_units)
    state = signals.shelf_state
    if state != "failed":
        state = "used" if shelf else "no_data"
    return compose(
        # No customer: id 0 matches nobody, so only the widest groups can count.
        Plan(
            int(customer_id or 0),
            int(product_id),
            signals.plan_type,
            signals.window_start,
            signals.window_end,
        ),
        results=signals.memory.results,
        misses=signals.memory.misses,
        figures=figures,
        cover_weeks=cover_weeks,
        cover_source=cover_source,
        shelf=shelf,
        shelf_state=state,
        memory_state=signals.memory_state,
        currency=signals.currency,
        vat_rate=signals.vat_rate,
        margin_floor=signals.margin_floor,
        line_price=line_price,
        as_of=signals.as_of,
        endings=signals.endings,
    )


def _quantity_evidence(intelligence: dict[str, Any]) -> dict[str, Any]:
    """The figure that fills the case estimate, or None with the reason."""
    quantity = intelligence["quantity"]
    basis = quantity["basis"]
    value = None if basis is None else quantity[basis]["value"]
    reason: str | None = None
    if value is None:
        if quantity["expected_units"]["value"] is None:
            reason = "no_sellthrough_units"
        elif basis is None:
            reason = NO_AUTOMATIC_CHOICE
        else:
            reason = "no_reported_stock"
    return {
        "suggested_estimate_qty": None if value is None else float(value),
        "basis": basis,
        "unavailable_reason": reason,
        "forecast_units": quantity["run_rate_only_units"],
        "history_line_count": quantity["uplift"]["results"],
        "blocks": False,
        "formula": QUANTITY_FORMULA,
        "flags": ["cip_qty_unavailable"] if value is None else [],
    }


def _compose_suggestion_row(
    session: Session,
    *,
    seed: CporCase | None,
    spec: dict[str, Any],
    customer_id: int | None,
    horizon_weeks: int,
    period_label: str | None,
    signals: PlannerSignals,
    book: planner_sellthrough.SellthroughBook | None = None,
    tenant_id: str = "default",
) -> dict[str, Any]:
    pid = int(spec["product_id"])
    did = spec.get("distributor_id")
    cover_override = spec.get("cover_override")
    prod = session.get(DimProduct, pid)
    if customer_id is not None:
        weeks, cover_source = resolve_target_cover_weeks_sync(
            session, int(customer_id), override_weeks=cover_override
        )
    else:
        weeks, cover_source = (None, "unknown")

    if book is None:
        book = planner_sellthrough.read_book(
            session,
            tenant_id=tenant_id,
            customer_id=int(customer_id) if customer_id is not None else None,
            product_ids=[pid],
        )
    figures = book.figures(pid)
    if customer_id is not None:
        sug = suggest_sellthrough_mac(
            session, customer_id=int(customer_id), product_id=pid, tenant_id=tenant_id, book=book
        )
        cost_json = _cost_payload(sug)
    else:
        cost_json = {
            "cost_basis": None,
            "cost_source": None,
            "evidence": {},
            "flags": ["no_customer_for_cost"],
            "bucket_a_on_hand": None,
            "bucket_b_intake": None,
            "planned_supply": None,
            "sellout_value": None,
            "disti_cost": None,
            "blend": None,
            "not_in_blend": [],
        }

    volume = planner_sellthrough.volume_from_figures(figures, horizon_weeks=horizon_weeks)
    volume["grain_filters"] = {"product_id": pid, "customer_id": customer_id}

    # Recompute supplies evidence; the client separately preserves deliberate dirty edits.
    # Opus R-04: SRP is the VAT-inclusive price (ex-VAT grossed up by the tenant rate).
    if figures.get("srp") is not None:
        srp, srp_source = float(figures["srp"]), planner_sellthrough.SOURCE_LABEL
    else:
        srp, srp_source = None, None

    pod_quarter = spec.get("pod_quarter") or (
        period_label
        or (
            f"{str(seed.window_start.year)[2:]}Q{(seed.window_start.month - 1) // 3 + 1}"
            if seed is not None
            else None
        )
    )
    seed_line_id = spec.get("seed_line_id")
    evidence = load_promotion_line_evidence(
        session,
        customer_id=int(customer_id) if customer_id is not None else None,
        product_id=pid,
        distributor_id=int(did) if did is not None else None,
        target_weeks=float(weeks) if weeks is not None else None,
        tenant_id=tenant_id,
        book=book,
    )
    observed = evidence.get("observed_cover") or {}
    weekly_units: dict[date, float] = {}
    if customer_id is not None:
        weekly_units, _stock = planner_sellthrough.weekly_units_and_stock(
            book.window_rows.get(pid, [])
        )
    intelligence = _line_intelligence(
        signals,
        customer_id=customer_id,
        product_id=pid,
        figures=figures,
        weekly_units=weekly_units,
        cover_weeks=float(weeks) if weeks is not None else None,
        cover_source=cover_source,
        line_price=float(spec["srp"]) if spec.get("srp") else None,
    )
    quantity = _quantity_evidence(intelligence)
    flags = list(cost_json.get("flags") or [])
    if observed.get("flag") == "high_cover":
        flags.append("observed_cover_high")
    for flag in quantity["flags"]:
        if flag not in flags:
            flags.append(flag)
    return {
        "row_key": _row_key(
            product_id=pid,
            distributor_id=int(did) if did is not None else None,
            pod_quarter=pod_quarter,
            seed_line_id=int(seed_line_id) if seed_line_id is not None else None,
        ),
        "seed_line_id": int(seed_line_id) if seed_line_id is not None else None,
        "product_id": pid,
        "product_sku": prod.sku if prod is not None else None,
        "product_sales_model_name": prod.sales_model_name if prod is not None else None,
        "product_name": prod.name if prod is not None else None,
        "distributor_id": int(did) if did is not None else None,
        "customer_id": int(customer_id) if customer_id is not None else None,
        "pod_quarter": pod_quarter,
        "srp": srp,
        "srp_source": srp_source,
        "suggested_estimate_qty": quantity["suggested_estimate_qty"],
        "quantity_evidence": quantity,
        "intelligence": intelligence,
        "suggested_cost_basis": cost_json.get("cost_basis"),
        "suggested_cost_source": cost_json.get("cost_source"),
        "cover": {
            "weeks": round(float(weeks), 4) if weeks is not None else None,
            "source": cover_source,
            "override_weeks": float(cover_override) if cover_override is not None else None,
        },
        "volume": volume,
        "promotion_evidence": evidence,
        "intake_weighted": cost_json,
        # Why a figure is missing. A key is None when sell-through supplied the figure.
        "missing": {
            "price": None
            if srp is not None
            else (figures.get("srp_reason") or figures.get("price_reason")),
            "cost": None if cost_json.get("cost_basis") is not None else figures.get("cost_reason"),
            "units": None if volume.get("available") else volume.get("reason"),
            "stock": figures.get("soh_reason"),
        },
        "flags": flags,
        "editable_fields": list(EDITABLE_PLANNER_FIELDS),
        "display_only_fields": [],
    }


def _sum_line_volumes(
    rows: list[dict[str, Any]],
    *,
    horizon_weeks: int,
    book: planner_sellthrough.SellthroughBook,
) -> dict[str, Any]:
    """Draft-level expected units: the sum of the lines that have a sell-through run rate."""
    available = [r["volume"] for r in rows if (r.get("volume") or {}).get("available")]
    base = planner_sellthrough.volume_from_figures(
        {
            "weekly_rate": None,
            "window_weeks": book.window_weeks,
            "units_reason": planner_sellthrough.NO_SELLTHROUGH,
        },
        horizon_weeks=horizon_weeks,
    )
    if not available:
        return base
    base.update(
        {
            "forecast_units": sum(float(v["forecast_units"]) for v in available),
            "weekly_run_rate": sum(float(v["weekly_run_rate"]) for v in available),
            "available": True,
            "reason": None,
            "line_count": len(available),
        }
    )
    return base


def build_promo_plan_draft(
    session: Session,
    *,
    seed_case_id: int | None = None,
    product_id: int | None = None,
    customer_id: int | None = None,
    planned_support_usd: float | None = None,
    planned_revenue_usd: float | None = None,
    period_label: str | None = None,
    horizon_weeks: int = 13,
    comparable_limit: int = 10,
    extra_lines: list[dict[str, Any]] | None = None,
    line_specs: list[dict[str, Any]] | None = None,
    tenant_id: str = "default",
    plan_window: tuple[date, date] | None = None,
    promotion_type: str | None = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Compose a promotion-plan draft for operator review / case authoring.

    Seed case id remains the B4 path. Customer + period proposes without a seed.
    Returns per-line suggestion rows (D-051). Server is stateless on dirty flags (D-052).
    ``as_of``: use only what was known on that day. Default: everything known now.
    """
    if seed_case_id is None and (customer_id is None or not period_label):
        raise ValueError("missing_seed_or_customer_period")

    seed = session.get(CporCase, int(seed_case_id)) if seed_case_id is not None else None
    seed_customer_id = int(seed.customer_id) if seed is not None else customer_id
    effective_customer = customer_id if customer_id is not None else seed_customer_id

    window_start: date | None = seed.window_start if seed is not None else None
    window_end: date | None = seed.window_end if seed is not None else None
    # The quarter is only an assumption: a promotion rarely runs for the whole of it.
    window_assumed = plan_window is None and window_start is None
    if plan_window is not None:
        window_start, window_end = plan_window
    if window_start is None and period_label:
        window_start, window_end = window_from_period_label(period_label)

    # Past promotions are read by ``planner_signals``. This older comparables block stays empty.
    # ``comparable_limit`` stays on the signature for the endpoints that pass it.
    del comparable_limit
    comparables = {"items": [], "error": "see_line_intelligence", "same_customer_only": True}

    # A planned support the operator typed wins. None means nothing could be calculated.
    reserved: float | None
    planned_rev: float | None = (
        float(planned_revenue_usd) if planned_revenue_usd is not None else None
    )
    reservation_coverage: dict[str, Any] | None = None
    if planned_support_usd is not None:
        reserved = float(planned_support_usd)
        reservation_status = RESERVATION_TYPED
    else:
        derived = derive_planned_reservation_sync(session, period_label=period_label)
        reserved = derived["planned_reservation_usd"]
        reservation_status = derived["status"]
        reservation_coverage = derived["coverage"]
        if planned_rev is None:
            planned_rev = derived["planned_revenue_usd"]

    drawn_stmt = select(
        func.coalesce(func.sum(counted_support_sql(CporCaseLine, "ttl_support_usd", tenant=CporCase.tenant_id)), 0),
        func.count(CporCaseLine.id),
    ).join(CporCase, CporCase.id == CporCaseLine.case_id).where(CporCase.tenant_id == (tenant_id or "default"))
    if period_label:
        variants = period_label_sql_variants(period_label)
        if variants:
            drawn_stmt = drawn_stmt.where(CporCaseLine.pod_quarter.in_(tuple(variants)))
        else:
            drawn_stmt = drawn_stmt.where(CporCaseLine.pod_quarter == period_label)
    drawn_usd, line_n = session.execute(drawn_stmt).one()
    drawn = float(drawn_usd or 0)
    drawn_source = "case_lines"
    from app.services.budget_ledger import used_usd

    ledger_drawn = used_usd(session, landed_quarter=period_label)
    if ledger_drawn is not None:
        drawn = ledger_drawn
        drawn_source = "budget_ledger"
    # A partial reservation is too low by definition: comparing it with money drawn would be false,
    # so it has no remaining figure and never warns or blocks.
    partial = reservation_status == RESERVATION_PARTIAL
    remaining = None if reserved is None or partial else reserved - drawn
    support_pct = (
        (reserved / planned_rev)
        if reserved and planned_rev is not None and planned_rev > 0
        else None
    )

    if reserved is None:
        money_status = MONEY_STATUS_NOT_AVAILABLE
    elif partial:
        money_status = RESERVATION_PARTIAL
    elif reserved > 0 and drawn > reserved:
        money_status = "over"
    elif reserved > 0:
        money_status = "ok"
    else:
        money_status = "no_planned_reservation"

    over_budget_warn = money_status == "over"
    snap = tenant_profile.profile_snapshot()
    over_action = str(snap.get("over_budget_action") or tenant_profile.OVER_BUDGET_ACTION)
    hard = bool(snap.get("hard_enforce_budget", tenant_profile.HARD_ENFORCE_BUDGET)) or (
        over_action == "block"
    )

    budget = {
        "hard_enforce": hard,
        "constraint_type": snap.get("constraint_axis", tenant_profile.CONSTRAINT_AXIS),
        "binding_axis": snap.get("constraint_axis", tenant_profile.CONSTRAINT_AXIS),
        "over_budget_action": over_action,
        "tenant_profile": snap,
        "tracks": {
            "money": {
                "planned_reservation_usd": None if reserved is None else round(reserved, 4),
                "drawn_cpor_usd": round(drawn, 4),
                "remaining_usd": None if remaining is None else round(remaining, 4),
                "status": money_status,
                "binding": tenant_profile.CONSTRAINT_AXIS in ("money", "dual"),
            },
            "support_pct": {
                "planned_support_pct_of_sell_in": support_pct,
                "binding": tenant_profile.CONSTRAINT_AXIS in ("support_pct", "dual"),
            },
        },
        "drawn_source": drawn_source,
        "cpor_line_count": int(line_n or 0),
        "period_label": period_label,
        "period_label_normalized": normalize_period_label(period_label),
        "reservation_source": tenant_profile.RESERVATION_SOURCE,
        "q002_reservation_source": tenant_profile.RESERVATION_SOURCE,
        "planned_from_lineup_derived": reserved is not None and planned_support_usd is None,
        "reservation_status": reservation_status,
        "reservation_coverage": reservation_coverage,
        "over_budget_warn": over_budget_warn,
        "create_blocked": bool(hard and over_budget_warn),
    }

    specs, product_set_source = _collect_line_specs(
        session,
        seed=seed,
        product_id=product_id,
        extra_lines=extra_lines,
        line_specs=line_specs,
        customer_id=int(effective_customer) if effective_customer is not None else None,
        period_label=period_label,
        tenant_id=tenant_id,
    )
    plan_type = (
        promotion_type or (seed.promotion_type if seed is not None else None) or ""
    ).strip()
    type_assumed = not plan_type
    plan_type = plan_type or DEFAULT_PROPOSAL_PROMOTION_TYPE
    # One sell-through read for every product in the draft, not one per line.
    book = planner_sellthrough.read_book(
        session,
        tenant_id=tenant_id,
        customer_id=int(effective_customer) if effective_customer is not None else None,
        product_ids=[int(spec["product_id"]) for spec in specs],
        as_of=as_of,
    )
    today = as_of or date.today()
    signals = load_planner_signals(
        session,
        tenant_id=tenant_id,
        customer_id=int(effective_customer) if effective_customer is not None else None,
        product_ids=[int(spec["product_id"]) for spec in specs],
        plan_type=plan_type,
        window_start=window_start or today,
        window_end=window_end or window_start or today,
        as_of=today,
    )
    suggestion_rows = [
        _compose_suggestion_row(
            session,
            signals=signals,
            seed=seed,
            spec=spec,
            customer_id=effective_customer,
            horizon_weeks=horizon_weeks,
            period_label=period_label,
            book=book,
            tenant_id=tenant_id,
        )
        for spec in specs
    ]
    volume = _sum_line_volumes(suggestion_rows, horizon_weeks=horizon_weeks, book=book)
    estimates = [
        float(r["suggested_estimate_qty"])
        for r in suggestion_rows
        if r.get("suggested_estimate_qty") is not None
    ]
    suggested_estimate: float | None = sum(estimates) if estimates else None

    seed_lines: list[dict[str, Any]] = []
    if seed is not None:
        for line in _seed_lines(session, int(seed.id), customer_id=effective_customer):
            seed_lines.append(
                {
                    "line_id": int(line.id),
                    "product_id": int(line.product_id),
                    "distributor_id": int(line.distributor_id)
                    if line.distributor_id is not None
                    else None,
                    "srp": line_srp(line),
                    "estimate_qty": float(line.estimate_qty or 0),
                    "pod_quarter": line.pod_quarter,
                }
            )

    return {
        "draft": True,
        "seed_case_id": seed_case_id,
        "seed_case_found": seed is not None,
        "seed_customer_id": seed_customer_id,
        "seed_promotion_type": seed.promotion_type if seed is not None else None,
        "seed_window_start": seed.window_start.isoformat()
        if seed is not None
        else (window_start.isoformat() if window_start else None),
        "seed_window_end": seed.window_end.isoformat()
        if seed is not None
        else (window_end.isoformat() if window_end else None),
        "window_start": window_start.isoformat() if window_start else None,
        "window_end": window_end.isoformat() if window_end else None,
        "window_assumed": window_assumed,
        "promotion_type": plan_type,
        "promotion_type_assumed": type_assumed,
        "customer_id": int(effective_customer) if effective_customer is not None else None,
        "product_set_source": product_set_source,
        "seed_lines": seed_lines,
        "lines": suggestion_rows,
        "comparables": {
            "count": len(comparables.get("items") or []),
            "top": [],
            "error": comparables.get("error"),
            "same_customer_only": bool(comparables.get("same_customer_only")),
        },
        "volume": volume,
        "suggested_estimate_qty": None
        if suggested_estimate is None
        else round(float(suggested_estimate), 4),
        "budget_check": budget,
        "next_step": (
            "POST /cpor/intelligence/promo-plan-draft/create-case with lines[] "
            "to write a draft CPOR case"
        ),
        "notes": [
            "Price, cost, stock and run rate come from the customer's "
            "sell-through (units sold, unit sell price, MAC or cost, reported stock). A figure "
            "it does not carry is shown as not available, with the reason, and is not filled from "
            "another source.",
            "The run rate is the mean weekly units over the latest "
            f"{planner_sellthrough.run_rate_weeks()} "
            "reported weeks, less weeks out of stock or inside another promotion. Cover is "
            "reported stock divided by that run rate.",
            "Uplift and the suggested price come from past promotions and shelf prices. Each one "
            "shows its evidence, or the reason there is none.",
            "The planned reservation comes from the line-up, with each customer's and "
            "distributor's own terms. Items that could not be calculated are listed. A planned "
            "support figure typed by the operator is used as entered.",
            "Cover is session cover_override only — never writes commercial_customer_term",
            "Dirty-flag is client-owned; Refresh must not clobber dirty cells",
            "Customer+period product set is the products this customer's sell-through reports; "
            "never other customers",
            QUANTITY_FORMULA,
        ],
        "uncovered": [
            "deliveries_before_the_start",
        ],
    }


def _grain_key(
    product_id: int, distributor_id: int | None, pod_quarter: str | None
) -> tuple[int, int | None, str]:
    return (
        int(product_id),
        int(distributor_id) if distributor_id is not None else None,
        str(pod_quarter or ""),
    )


def _write_specs_from_draft_or_payload(
    *,
    draft: dict[str, Any],
    lines: list[dict[str, Any]] | None,
    product_id: int | None,
) -> list[dict[str, Any]]:
    if lines is not None:
        return list(lines)
    rows = list(draft.get("lines") or [])
    if product_id is not None:
        rows = [r for r in rows if int(r["product_id"]) == int(product_id)]
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append(
            {
                "product_id": int(row["product_id"]),
                "distributor_id": row.get("distributor_id"),
                "srp": row.get("srp"),
                "estimate_qty": row.get("suggested_estimate_qty") or 0,
                "cost_basis": row.get("suggested_cost_basis"),
                "pod_quarter": row.get("pod_quarter"),
                "cover_override": (row.get("cover") or {}).get("override_weeks"),
                "dirty_fields": [],
                "seed_line_id": row.get("seed_line_id"),
            }
        )
    return out


def _promotion_evidence_for_written_line(
    session: Session,
    *,
    draft_line: dict[str, Any] | None,
    spec: dict[str, Any],
    customer_id: int,
    product_id: int,
    distributor_id: int | None,
    tenant_id: str,
) -> dict[str, Any] | None:
    """Evidence for a line that is being written.

    A draft row already carries evidence when the product was discovered.
    An explicit line that the draft omitted keeps the evidence supplied with
    it, or the evidence read for that product. The discovered set is not the
    only source.
    """
    evidence = (draft_line or {}).get("promotion_evidence")
    if evidence:
        return evidence
    supplied = spec.get("promotion_evidence")
    if isinstance(supplied, dict) and supplied:
        return supplied
    weeks, _source = resolve_target_cover_weeks_sync(session, int(customer_id))
    return load_promotion_line_evidence(
        session,
        customer_id=int(customer_id),
        product_id=int(product_id),
        distributor_id=int(distributor_id) if distributor_id is not None else None,
        target_weeks=float(weeks) if weeks is not None else None,
        tenant_id=tenant_id,
    )


def create_case_from_promo_draft(
    session: Session,
    *,
    seed_case_id: int | None = None,
    customer_id: int | None = None,
    promotion_type: str | None = None,
    channel: str | None = None,
    tenant_id: str = "default",
    product_id: int | None = None,
    period_label: str | None = None,
    planned_support_usd: float | None = None,
    planned_revenue_usd: float | None = None,
    horizon_weeks: int = 13,
    confirm_over_budget: bool = False,
    actor: str | None = None,
    lines: list[dict[str, Any]] | None = None,
    plan_window: tuple[date, date] | None = None,
    stock_action: str | None = None,
    case_origin: str | None = None,
    case_name_override: str | None = None,
    intelligence_exclude: bool = False,
    generate_case_code,
    record_event,
    recompute_case_line,
    resolve_default_margin,
    suggest_cost_basis,
) -> dict[str, Any]:
    """Create a draft CPOR case from B4 compose / planner grid (existing case/line path).

    Payload ``lines[]`` is authoritative (D-053). ``suggest_cost_basis`` is unused for draft
    cost — Approve still snapshots it. A line with no sell-through cost and no manual cost is
    written with no cost basis and no cost source. Cover overrides are not persisted to
    customer terms (D-054).
    """
    del suggest_cost_basis  # draft cost is the sell-through MAC or a manual dirty MAC
    if seed_case_id is None and (customer_id is None or not period_label):
        raise ValueError("missing_seed_or_customer_period")
    draft = build_promo_plan_draft(
        session,
        seed_case_id=seed_case_id,
        customer_id=customer_id,
        product_id=product_id if lines is None else None,
        period_label=period_label,
        planned_support_usd=planned_support_usd,
        planned_revenue_usd=planned_revenue_usd,
        horizon_weeks=horizon_weeks,
        line_specs=None,
        tenant_id=tenant_id,
        plan_window=plan_window,
        promotion_type=promotion_type,
    )
    seed = session.get(CporCase, int(seed_case_id)) if seed_case_id is not None else None
    if seed_case_id is not None and seed is None:
        raise ValueError("seed_case_not_found")
    if seed is None:
        if customer_id is None:
            raise ValueError("missing_seed_or_customer_period")
        cust = session.get(DimCustomer, int(customer_id))
        if cust is None:
            raise ValueError("customer_not_found")

    budget = draft["budget_check"]
    # Move and return are logistics, not a support claim. Promote still uses this gate.
    if case_origin != "stock_action" and budget.get("create_blocked") and not confirm_over_budget:
        raise ValueError(
            "over_budget_requires_confirm — pass confirm_over_budget=true "
            f"(action={budget.get('over_budget_action')})"
        )

    write_specs = _write_specs_from_draft_or_payload(
        draft=draft, lines=lines, product_id=product_id
    )
    if not write_specs:
        raise ValueError("no_lines_to_create — no customer sell-through products, or pass lines[]")

    seen_grains: set[tuple[int, int | None, str]] = set()
    for spec in write_specs:
        grain = _grain_key(
            int(spec["product_id"]),
            spec.get("distributor_id"),
            spec.get("pod_quarter") or period_label,
        )
        if grain in seen_grains:
            raise ValueError(
                f"duplicate_line_grain product_id={grain[0]} distributor_id={grain[1]} "
                f"pod_quarter={grain[2]}"
            )
        seen_grains.add(grain)

    if seed is not None:
        # A seed case already stores its type and channel. Copy them. Fill only a blank from tenant config.
        tenant = seed.tenant_id or tenant_id or "default"
        resolved_channel = (seed.channel or "").strip() or require_channel(tenant, channel)
        promo = (seed.promotion_type or "").strip() or require_promotion_type(tenant, promotion_type)
        win_start, win_end = plan_window or (seed.window_start, seed.window_end)
        cid = int(seed.customer_id)
        origin = "proposed_by_cip"
        case_name = f"B4 draft from {seed.case_code}"
        notes = (
            f"Created from B4 promo-plan-draft seed={seed_case_id}; "
            f"budget_status={budget.get('tracks', {}).get('money', {}).get('status')}; "
            f"over_warn={budget.get('over_budget_warn')}; "
            f"seed_channel={seed.channel}; line_count={len(write_specs)}"
        )
        roe = seed.roe_snapshot
        currency = seed.currency_code or tenant_profile.require_tenant_currency_code(tenant)
    else:
        tenant = tenant_id or "default"
        resolved_channel = require_channel(tenant, channel)
        promo = require_promotion_type(tenant, promotion_type)
        win_start, win_end = plan_window or window_from_period_label(period_label)
        cid = int(customer_id)  # type: ignore[arg-type]
        origin = "proposed_by_cip"
        case_name = f"Proposed {period_label}"
        notes = (
            f"Created from customer+period compose customer_id={cid} period={period_label}; "
            f"product_set_source={draft.get('product_set_source')}; "
            f"budget_status={budget.get('tracks', {}).get('money', {}).get('status')}; "
            f"line_count={len(write_specs)}"
        )
        roe = None
        currency = tenant_profile.require_tenant_currency_code(tenant)
    if case_origin:
        origin = case_origin
    if case_name_override:
        case_name = case_name_override
    if stock_action:
        marker = f"stock_action={stock_action}"
        if intelligence_exclude:
            marker += ";not_a_support_claim=true"
        notes = marker + ("\n" + notes if notes else "")

    actor_s = actor or "b4_promo_draft"
    code = generate_case_code(session)
    case = CporCase(
        case_code=code,
        case_name=case_name,
        tenant_id=tenant,
        customer_id=cid,
        promotion_type=promo,
        window_start=win_start,
        window_end=win_end,
        status="draft",
        origin=origin,
        roe_snapshot=roe,
        currency_code=currency,
        channel=resolved_channel,
        notes=notes,
        created_by=actor_s,
        export_version=1,
        workflow_status="draft",
        intelligence_exclude=bool(intelligence_exclude),
    )
    session.add(case)
    session.flush()

    # Opus R-05: line VAT is the tenant's own rate; no country rate is built in.
    from app.services.commercial_tenant_profile import configured_vat_rate_pct

    line_vat_rate = configured_vat_rate_pct(tenant)
    if line_vat_rate is None:
        raise ValueError("vat_rate_not_configured")

    margin, margin_source = resolve_default_margin(session, case.customer_id)
    if margin is None:
        tenant_margins = tenant_profile.profit_reservation_margins(tenant)
        if tenant_margins is None:
            raise ValueError("customer_terms_not_configured")
        margin = tenant_margins["customer_margin_pct"]
        margin_source = "tenant_profile"

    created_lines: list[CporCaseLine] = []
    line_reports: list[dict[str, Any]] = []
    default_pod = period_label or (
        f"{str(case.window_start.year)[2:]}Q{(case.window_start.month - 1) // 3 + 1}"
        if case.window_start is not None
        else None
    )

    for spec in write_specs:
        pid = int(spec["product_id"])
        prod = session.get(DimProduct, pid)
        if prod is None:
            raise ValueError(f"unknown_product_id={pid}")
        srp = spec.get("srp")
        if srp is None or float(srp) <= 0:
            raise ValueError(f"seed_line_missing_srp product_id={pid}")
        estimate = float(spec.get("estimate_qty") or 0)
        if estimate <= 0:
            raise ValueError(f"no_positive_estimate_qty product_id={pid}")

        dirty = {str(f) for f in (spec.get("dirty_fields") or [])}
        did = spec.get("distributor_id")
        pod = spec.get("pod_quarter") or default_pod
        intake = suggest_sellthrough_mac(
            session,
            customer_id=case.customer_id,
            product_id=pid,
            tenant_id=case.tenant_id or tenant_id,
        )
        intake_json = _cost_payload(intake)
        supplied_cost = spec.get("cost_basis")
        if "cost_basis" in dirty and supplied_cost is not None:
            cost_basis = float(supplied_cost)
            cost_source = COST_SOURCE_MANUAL
        else:
            cost_basis = float(intake.cost_basis) if intake.cost_basis is not None else None
            cost_source = COST_SOURCE_SELLTHROUGH if cost_basis is not None else None
        cover_override = spec.get("cover_override")
        cost_evidence = {
            **intake_json["evidence"],
            "flags": list(intake_json.get("flags") or []),
            "planner": {
                "dirty_fields": sorted(dirty),
                "cost_source": cost_source,
                "cover_override": float(cover_override) if cover_override is not None else None,
                "cover_not_persisted_to_customer_term": True,
            },
        }
        draft_line = next(
            (row for row in (draft.get("lines") or []) if int(row.get("product_id") or 0) == pid),
            None,
        )
        # Remember a quantity taken from the suggestion, so a later refresh may update it.
        suggested = (draft_line or {}).get("suggested_estimate_qty")
        if "estimate_qty" not in dirty and suggested is not None and float(suggested) == estimate:
            cost_evidence["planner"][SUGGESTED_QTY_KEY] = estimate
        evidence = _promotion_evidence_for_written_line(
            session,
            draft_line=draft_line,
            spec=spec,
            customer_id=case.customer_id,
            product_id=pid,
            distributor_id=int(did) if did is not None else None,
            tenant_id=case.tenant_id,
        )
        if evidence and (evidence.get("observed_cover") or {}).get("flag") == "high_cover":
            flags = list(cost_evidence.get("flags") or [])
            if "observed_cover_high" not in flags:
                flags.append("observed_cover_high")
            cost_evidence["flags"] = flags
        if evidence:
            cost_evidence["promotion_evidence"] = evidence
        if stock_action:
            cost_evidence["stock_action"] = stock_action
            if "site_labels" in spec:
                cost_evidence["site_labels"] = [
                    None if raw is None or str(raw).strip() == "" else str(raw).strip()
                    for raw in (spec.get("site_labels") or [])
                ]

        line = CporCaseLine(
            case_id=case.id,
            product_id=pid,
            distributor_id=int(did) if did is not None else None,
            pod_quarter=pod,
            srp=float(srp),
            vat_rate=line_vat_rate,
            dealer_margin_pct=float(margin),
            margin_source=margin_source or "customer_default",
            cost_basis=cost_basis,
            cost_source=cost_source,
            cost_evidence_json=cost_evidence,
            estimate_qty=estimate,
            remark="b4_promo_plan_draft",
            window_start=case.window_start,
            window_end=case.window_end,
        )
        session.add(line)
        session.flush()
        rep = recompute_case_line(session, line, case=case, actor=actor_s, write_event=False)
        record_event(
            session,
            case_id=case.id,
            event_type="line_created",
            actor=actor_s,
            payload={
                "line_id": line.id,
                "recompute_flags": rep.get("flags"),
                "source": "b4",
                "cost_source": cost_source,
                "dirty_fields": sorted(dirty),
            },
        )
        created_lines.append(line)
        line_reports.append(
            {
                "line_id": int(line.id),
                "product_id": pid,
                "estimate_qty": float(line.estimate_qty or 0),
                "cost_basis": float(line.cost_basis) if line.cost_basis is not None else None,
                "cost_source": line.cost_source,
                "dirty_fields": sorted(dirty),
            }
        )

    record_event(
        session,
        case_id=case.id,
        event_type="created",
        actor=actor_s,
        payload={
            "case_code": code,
            "from": "b4_promo_plan_draft",
            "seed_case_id": seed_case_id,
            "line_count": len(created_lines),
        },
    )
    session.commit()
    session.refresh(case)
    first = created_lines[0]
    session.refresh(first)

    return {
        "created": True,
        "case_id": int(case.id),
        "case_code": case.case_code,
        "line_id": int(first.id),
        "line_ids": [int(line.id) for line in created_lines],
        "lines": line_reports,
        "estimate_qty": float(first.estimate_qty or 0),
        "over_budget_warn": bool(budget.get("over_budget_warn")),
        "budget_status": budget.get("tracks", {}).get("money", {}).get("status"),
        "draft": draft,
        "href": f"/commercial-planner/cpor-cases/{case.id}",
    }


def _quantity_public_row(row: dict[str, Any]) -> dict[str, Any]:
    evidence = dict(row.get("quantity_evidence") or {})
    evidence["blocks"] = False
    return {
        "line_id": int(row["seed_line_id"]) if row.get("seed_line_id") is not None else None,
        "product_id": row.get("product_id"),
        "suggested_estimate_qty": row.get("suggested_estimate_qty"),
        "quantity_evidence": evidence,
        "intelligence": row.get("intelligence"),
        "flags": list(row.get("flags") or []),
        "blocks": False,
    }


def _quantity_lines(session: Session, case_id: int) -> list[CporCaseLine]:
    """One live target per customer and SKU for the quantity suggestion.

    Voided lines and split-source lines stay retired. ``is_voided_line`` is the
    same check the export uses, so a suggestion cannot put units back on them.
    The first live line by ID receives the suggestion; other layers keep their
    quantities. Forecast, history and cover are not independent layer volumes.
    """
    from app.services.cpor.pivot import is_voided_line

    rows = list(
        session.scalars(
            select(CporCaseLine)
            .where(CporCaseLine.case_id == int(case_id))
            .order_by(CporCaseLine.id.asc())
        ).all()
    )
    targets: dict[tuple[int | None, int], CporCaseLine] = {}
    for line in rows:
        if line.product_id is not None and not is_voided_line(line):
            targets.setdefault((line.customer_id, int(line.product_id)), line)
    return list(targets.values())


def preview_cip_quantities(
    session: Session,
    *,
    case_id: int,
    tenant_id: str = "default",
) -> dict[str, Any]:
    """Suggested quantities for the case's live lines. Does not write."""
    case = session.get(CporCase, int(case_id))
    if case is None:
        raise ValueError("case_not_found")
    eligible = _quantity_lines(session, case.id)
    if not eligible:
        return {
            "case_id": int(case.id),
            "blocks": False,
            "formula": QUANTITY_FORMULA,
            "lines": [],
        }
    rows: list[dict[str, Any]] = []
    for customer_id in case_customer_ids(case, eligible):
        draft = build_promo_plan_draft(
            session,
            seed_case_id=int(case.id),
            customer_id=customer_id,
            tenant_id=tenant_id,
            line_specs=[
                _spec_from_seed_line(line) for line in eligible if line_customer_id(line, case) == customer_id
            ],
            # A case that has started must not learn from its own result.
            as_of=case.window_start if case.window_start <= date.today() else None,
        )
        rows += draft.get("lines") or []
    return {
        "case_id": int(case.id),
        "blocks": False,
        "formula": QUANTITY_FORMULA,
        "lines": [_quantity_public_row(row) for row in rows],
    }


def _quantity_was_typed(line: CporCaseLine) -> bool:
    """A quantity that is there and that this planner did not put there."""
    current = float(line.estimate_qty or 0)
    if current <= 0:
        return False
    applied = ((line.cost_evidence_json or {}).get("planner") or {}).get(SUGGESTED_QTY_KEY)
    return applied is None or float(applied) != current


def apply_cip_quantities(
    session: Session,
    case: CporCase,
    *,
    tenant_id: str = "default",
) -> dict[str, Any]:
    """Fill empty quantities, and refresh ones this planner filled before. Does not block.

    A quantity somebody typed is kept and reported in ``kept``.
    """
    from app.services.cpor.pivot import is_voided_line
    from app.services.cpor.recompute import changed_inputs, recompute_case_line

    eligible = _quantity_lines(session, case.id)
    preview = preview_cip_quantities(session, case_id=int(case.id), tenant_id=tenant_id)
    by_line = {
        int(row["line_id"]): row for row in preview["lines"] if row.get("line_id") is not None
    }
    written: list[dict[str, Any]] = []
    unavailable: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    for line in eligible:
        if is_voided_line(line):
            continue
        row = by_line.get(int(line.id))
        if row is None:
            continue
        if row.get("suggested_estimate_qty") is None:
            # Sell-through gives no units for this product: keep the line's estimate, say why.
            unavailable.append(
                {
                    "line_id": int(line.id),
                    "reason": (row.get("quantity_evidence") or {}).get("unavailable_reason"),
                }
            )
            continue
        if _quantity_was_typed(line):
            kept.append({"line_id": int(line.id), "estimate_qty": float(line.estimate_qty)})
            continue
        suggested = float(row["suggested_estimate_qty"])
        changed_input = changed_inputs(line, {"estimate_qty": suggested})
        line.estimate_qty = suggested
        evidence = dict(line.cost_evidence_json or {})
        evidence["planner"] = {
            **(evidence.get("planner") or {}),
            SUGGESTED_QTY_KEY: float(line.estimate_qty),
        }
        line.cost_evidence_json = evidence
        recompute_case_line(session, line, case=case, write_event=False, changed_input=changed_input)
        written.append(
            {
                "line_id": int(line.id),
                "estimate_qty": float(line.estimate_qty or 0),
                "quantity_evidence": row.get("quantity_evidence"),
                "flags": row.get("flags") or [],
                "blocks": False,
            }
        )
    return {
        "case_id": int(case.id),
        "blocks": False,
        "formula": QUANTITY_FORMULA,
        "lines": written,
        "unavailable": unavailable,
        "kept": kept,
    }
