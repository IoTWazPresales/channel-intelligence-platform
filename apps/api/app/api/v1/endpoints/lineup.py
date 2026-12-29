from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_db
from app.core.security import get_current_user
from app.models.dimensions import DimChannel, DimCustomer, DimProduct
from app.models.lineup import FactLineupPlanItem, LineupPlanItemEvent
from app.services.lineup.audit import record_lineup_approval_event
from app.services.lineup.bias_correction import volume_bias_by_bu
from app.services.lineup.budget_position import build_budget_position
from app.services.lineup.bulk import bulk_upsert_lineup_items
from app.services.lineup.export_apply import (
    apply_net_requirement_to_lineup,
    build_tenant_workbook_export,
    half_year_period_starts,
    net_requirement_to_csv,
)
from app.services.lineup.net_requirement import (
    build_net_requirement_rows,
)
from app.services.lineup.profit_reservation import compute_profit_with_reservation
from app.services.commercial_planner.quarter_values import (
    RESERVATION_FIELDS,
    load_values_async,
    missing_fields,
    quarter_of,
)
from app.services.lineup.reservation_terms import load_reservation_inputs
from app.services.lineup.reporting_gate import (
    customer_is_reporting,
    not_reporting_detail,
    reporting_plan_items_clause,
)

router = APIRouter()


async def _refuse_if_not_reporting(db: AsyncSession, customer_id: int | None) -> None:
    """Line-up WRITES act on reporting customers only (same definition the reads use).

    A write for a non-reporting customer is refused with the shared reason and message; the
    rows stay untouched.
    """
    if not await customer_is_reporting(db, customer_id):
        raise HTTPException(status_code=409, detail=not_reporting_detail())


class BudgetPositionBody(BaseModel):
    planned_reservations: list[dict] = Field(default_factory=list)
    period_label: str | None = None


class BuilderEconomicsBody(BaseModel):
    product_id: int
    # Both are needed: the margins are this customer's and this distributor's own terms.
    customer_id: int | None = None
    distributor_id: int | None = None
    net_requirement_units: float = Field(ge=0)
    target_srp_local: float | None = None
    promo_srp_local: float | None = None
    normal_price_share: float = Field(default=0.5, ge=0, le=1)
    # The line-up's quarter. Without it only values saved with no quarter apply.
    period_label: str | None = None


class ApplyNetRequirementBody(BaseModel):
    period_start: date
    period_label: str | None = None
    distributor_id: int | None = None
    horizon_weeks: int = Field(default=13, ge=1, le=52)
    target_cover_weeks: float | None = Field(
        default=None,
        ge=0,
        le=52,
        description="Omit to use per-customer cover policy; set to override all customers.",
    )
    replace_matching: bool = True
    limit: int = Field(default=200, ge=1, le=2000)
    apply_bias: bool = False
    write_commercial_case: bool = True
    confirm: bool = False


class ClearConfirmBody(BaseModel):
    confirm: bool = False


_LINEUP_APPROVAL_STATUSES = frozenset({"draft", "pending_approval", "submitted", "approved", "rejected"})


_LINEUP_PENDING_STATUSES = frozenset({"draft", "pending_approval", "submitted"})


class LineupGroupApprovalBody(BaseModel):
    """Final wave (b): approve or reject one customer's line-up for one period."""

    customer_id: int
    period_start: date
    approval_status: Literal["approved", "rejected"]
    only_pending: bool = Field(
        default=True,
        description="Only change items still awaiting approval; decided items stay as they are.",
    )
    notes: str | None = None


class LineupItemPatch(BaseModel):
    approval_status: str | None = None
    notes: str | None = None
    planned_volume_units: float | None = Field(default=None, ge=0)


class LineupBulkRow(BaseModel):
    customer_code: str = Field(min_length=1, max_length=64)
    channel_code: str | None = Field(default=None, max_length=32)
    period_start: date
    period_label: str | None = Field(default=None, max_length=32)
    sku: str = Field(min_length=1, max_length=64)
    predecessor_sku: str | None = Field(default=None, max_length=64)
    successor_sku: str | None = Field(default=None, max_length=64)
    planned_range_summary: str | None = Field(default=None, max_length=256)
    current_range_summary: str | None = Field(default=None, max_length=256)
    planned_launch_date: date | None = None
    planned_eol_date: date | None = None
    planned_volume_units: float = Field(default=0.0)
    current_volume_units: float | None = None
    overlap_cannibalization_flag: bool = False
    whitespace_gap_flag: bool = False
    approval_status: str | None = Field(default="draft", max_length=32)
    notes: str | None = None


class LineupBulkBody(BaseModel):
    rows: list[LineupBulkRow] = Field(default_factory=list)
    replace_matching: bool = Field(
        default=False,
        description="When false, existing natural keys are skipped. When true, matching rows are updated in place.",
    )

    @model_validator(mode="after")
    def _cap_rows(self) -> LineupBulkBody:
        if len(self.rows) > 2000:
            raise ValueError("Too many rows (max 2000)")
        return self


@router.get("/items")
async def list_lineup_items(
    customer_id: int | None = Query(default=None),
    channel_id: int | None = Query(default=None),
    period_start: date | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    """Line-up plan rows of reporting customers only (reports expected, not merged away).

    Every Planning screen total and pending count comes from this list, so the restriction lives
    here; rows of non-reporting customers are never listed or counted.
    """
    stmt = (
        select(FactLineupPlanItem)
        .options(
            selectinload(FactLineupPlanItem.customer),
            selectinload(FactLineupPlanItem.channel),
            selectinload(FactLineupPlanItem.product),
            selectinload(FactLineupPlanItem.predecessor_product),
            selectinload(FactLineupPlanItem.successor_product),
        )
        .where(reporting_plan_items_clause())
    )
    if customer_id is not None:
        stmt = stmt.where(FactLineupPlanItem.customer_id == customer_id)
    if channel_id is not None:
        stmt = stmt.where(FactLineupPlanItem.channel_id == channel_id)
    if period_start is not None:
        stmt = stmt.where(FactLineupPlanItem.period_start == period_start)

    res = await db.execute(stmt.order_by(FactLineupPlanItem.period_start, FactLineupPlanItem.id))
    rows = res.scalars().unique().all()
    out: list[dict] = []
    for r in rows:
        cust: DimCustomer | None = r.customer
        ch: DimChannel | None = r.channel
        prod: DimProduct | None = r.product
        pred: DimProduct | None = r.predecessor_product
        succ: DimProduct | None = r.successor_product
        # The line's BU is the linked product's product_line, never a SKU prefix or channel.
        product_line = (prod.product_line or "").strip() or None if prod else None
        business_unit_reason = None
        if product_line is None:
            business_unit_reason = (
                "Product Master product line is empty"
                if prod
                else "Product is not linked to Product Master"
            )
        out.append(
            {
                "id": r.id,
                "customer_id": int(r.customer_id),
                "customer_code": cust.code if cust else None,
                "customer_name": cust.name if cust else None,
                "channel_code": ch.code if ch else None,
                "period_start": r.period_start.isoformat(),
                "period_label": r.period_label,
                "product_id": int(r.product_id),
                "sku": prod.sku if prod else None,
                "sales_model_name": prod.sales_model_name if prod else None,
                "product_name": prod.name if prod else None,
                "product_line": product_line,
                "business_unit_reason": business_unit_reason,
                "predecessor_sku": pred.sku if pred else None,
                "successor_sku": succ.sku if succ else None,
                "current_range_summary": r.current_range_summary,
                "planned_range_summary": r.planned_range_summary,
                "planned_launch_date": r.planned_launch_date.isoformat() if r.planned_launch_date else None,
                "planned_eol_date": r.planned_eol_date.isoformat() if r.planned_eol_date else None,
                "current_volume_units": float(r.current_volume_units) if r.current_volume_units is not None else None,
                "planned_volume_units": float(r.planned_volume_units),
                "overlap_cannibalization_flag": r.overlap_cannibalization_flag,
                "whitespace_gap_flag": r.whitespace_gap_flag,
                "approval_status": r.approval_status,
                "link_buy_plan_id": r.link_buy_plan_id,
                "link_pricing_id": r.link_pricing_id,
                "link_promotion_id": r.link_promotion_id,
                "link_budget_request_id": r.link_budget_request_id,
                "link_roadmap_id": r.link_roadmap_id,
                "notes": r.notes,
            }
        )
    return out


@router.get("/items/{item_id}/events")
async def list_lineup_item_events(item_id: int, db: AsyncSession = Depends(get_db)):
    parent = await db.get(FactLineupPlanItem, item_id)
    if not parent:
        raise HTTPException(status_code=404, detail="Line-up item not found")
    res = await db.execute(
        select(LineupPlanItemEvent)
        .where(LineupPlanItemEvent.lineup_item_id == item_id)
        .order_by(LineupPlanItemEvent.created_at.desc())
    )
    rows = res.scalars().all()
    return [
        {
            "id": e.id,
            "event_type": e.event_type,
            "old_approval_status": e.old_approval_status,
            "new_approval_status": e.new_approval_status,
            "notes": e.notes,
            "actor": e.actor,
            "created_at": e.created_at.isoformat() if e.created_at else None,
        }
        for e in rows
    ]


@router.post("/items/bulk", status_code=200)
async def bulk_import_lineup_items(body: LineupBulkBody, db: AsyncSession = Depends(get_db)):
    """Structured bulk upsert (CSV/XLSX should be parsed client-side or via imports pipeline into this JSON)."""
    payloads = [r.model_dump(mode="json") for r in body.rows]
    try:
        out = await bulk_upsert_lineup_items(db, payloads, replace_matching=body.replace_matching)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return out


@router.post("/items/group-approval")
async def group_approve_lineup_items(
    body: LineupGroupApprovalBody,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    """Approve or reject a customer's line-up for a period in one step (Final wave b).

    Each item changes exactly as ``PATCH /items/{id}`` would: the budget ledger reserve is
    applied or reversed and one approval event is written per item. All or nothing: one
    transaction.

    The items are locked (``FOR UPDATE``) and read fresh, and their status is checked after
    the lock is held, so two concurrent approvals (or an approval racing ``PATCH /items/{id}``,
    which takes the same lock) cannot both write a ledger reserve for one item. The actor is
    the authenticated user, never the client's ``X-User-Id`` header.
    """
    from app.services.budget_ledger import apply_lineup_approval

    actor = str(user["id"])
    await _refuse_if_not_reporting(db, body.customer_id)
    res = await db.execute(
        select(FactLineupPlanItem)
        .where(
            FactLineupPlanItem.customer_id == body.customer_id,
            FactLineupPlanItem.period_start == body.period_start,
        )
        .order_by(FactLineupPlanItem.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    rows = list(res.scalars().all())
    if not rows:
        raise HTTPException(status_code=404, detail="No line-up items for this customer and period")
    new_status = body.approval_status
    notes = (body.notes or "").strip() or None
    changed: list[int] = []
    for row in rows:
        old = row.approval_status
        if old == new_status or (body.only_pending and old not in _LINEUP_PENDING_STATUSES):
            continue
        row.approval_status = new_status
        await db.flush()
        item_id = int(row.id)
        await db.run_sync(
            lambda sync, iid=item_id, prev=old: apply_lineup_approval(
                sync,
                sync.get(FactLineupPlanItem, iid),
                prev,
                new_status,
                actor=actor,
            )
        )
        await record_lineup_approval_event(
            db,
            lineup_item_id=item_id,
            old_status=old,
            new_status=new_status,
            notes=notes,
            actor=actor,
        )
        changed.append(item_id)
    await db.commit()
    return {
        "customer_id": body.customer_id,
        "period_start": body.period_start.isoformat(),
        "approval_status": new_status,
        "changed": len(changed),
        "changed_ids": changed,
        "unchanged": len(rows) - len(changed),
    }


@router.patch("/items/{item_id}")
async def patch_lineup_item(
    item_id: int,
    body: LineupItemPatch,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    """Update approval workflow fields; logs an audit row when approval_status changes.

    The actor is the authenticated user, never the client's ``X-User-Id`` header.
    """
    actor = str(user["id"])
    # Row lock: serializes with group approval so one item cannot get two ledger reserves.
    row = await db.get(FactLineupPlanItem, item_id, with_for_update=True)
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    await _refuse_if_not_reporting(db, row.customer_id)
    data = body.model_dump(exclude_unset=True)
    old_approval = row.approval_status
    approval_changed = False
    if "approval_status" in data:
        st = (data["approval_status"] or "").strip()
        if st not in _LINEUP_APPROVAL_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid approval_status; use one of: {', '.join(sorted(_LINEUP_APPROVAL_STATUSES))}",
            )
        if st != old_approval:
            approval_changed = True
        row.approval_status = st
    if "notes" in data:
        row.notes = (data["notes"] or "").strip() or None
    if "planned_volume_units" in data and data["planned_volume_units"] is not None:
        row.planned_volume_units = float(data["planned_volume_units"])
    if not data:
        raise HTTPException(status_code=400, detail="No fields to update")
    if approval_changed:
        note_snap = data["notes"] if "notes" in data else None
        await db.flush()
        from app.services.budget_ledger import apply_lineup_approval

        item_id = int(row.id)
        new_status = row.approval_status
        await db.run_sync(
            lambda sync: apply_lineup_approval(
                sync,
                sync.get(FactLineupPlanItem, item_id),
                old_approval,
                new_status,
                actor=actor,
            )
        )
        await record_lineup_approval_event(
            db,
            lineup_item_id=row.id,
            old_status=old_approval,
            new_status=row.approval_status,
            notes=note_snap,
            actor=actor,
        )
    await db.commit()
    await db.refresh(row)
    return {
        "id": row.id,
        "approval_status": row.approval_status,
        "notes": row.notes,
        "planned_volume_units": float(row.planned_volume_units),
    }


@router.delete("/items/{item_id}", status_code=204)
async def delete_lineup_item(item_id: int, db: AsyncSession = Depends(get_db)):
    row = await db.get(FactLineupPlanItem, item_id)
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    await _refuse_if_not_reporting(db, row.customer_id)
    try:
        await db.delete(row)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Row is still referenced by other tables")
    return Response(status_code=204)


@router.post("/items/clear-all", status_code=200)
async def clear_lineup_items(body: ClearConfirmBody, db: AsyncSession = Depends(get_db)):
    """Delete the line-up rows of reporting customers only; rows of other customers are kept."""
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Set confirm to true")
    try:
        res = await db.execute(delete(FactLineupPlanItem).where(reporting_plan_items_clause()))
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Cannot clear: rows are still referenced by other tables. Delete dependent rows first.")
    return {"deleted": res.rowcount or 0}


@router.get("/net-requirement")
async def get_lineup_net_requirement(
    distributor_id: int | None = Query(default=None),
    product_id: int | None = Query(default=None),
    horizon_weeks: int = Query(default=13, ge=1, le=52),
    target_cover_weeks: float | None = Query(
        default=None,
        ge=0,
        le=52,
        description="Omit to use per-customer cover policy; set to override all customers.",
    ),
    include_customer_shares: bool = Query(default=True),
    apply_bias: bool = Query(
        default=False,
        description="When true, apply A1 volume bias by BU to inflate/deflate forecast",
    ),
    limit: int = Query(default=200, ge=1, le=2000),
    db: AsyncSession = Depends(get_db),
):
    """B2 - net requirement at distributor × product (stock subtract at that grain).

    Customer shares are allocation hints only. Optional A1 bias correction (B2-02).
    """
    try:
        product_bu: dict[int, str] = {}
        prod_res = await db.execute(
            select(DimProduct.id, DimProduct.product_line, DimProduct.business_unit)
        )
        for pid, pl, bu in prod_res.all():
            label = (bu or pl or "").strip()
            if label:
                product_bu[int(pid)] = label

        bias_meta: dict | None = None
        bias_by_bu: dict[str, float] = {}
        if apply_bias:
            bias_meta = await volume_bias_by_bu(db)
            bias_by_bu = dict(bias_meta.get("by_bu") or {})

        out = await build_net_requirement_rows(
            db,
            horizon_weeks=horizon_weeks,
            target_cover_weeks=target_cover_weeks,
            distributor_id=distributor_id,
            product_id=product_id,
            bias_by_bu=bias_by_bu,
            product_bu=product_bu,
            include_customer_shares=include_customer_shares,
            limit=limit,
        )
        out["bias"] = bias_meta or {"applied": False, "by_bu": {}}
        out["bias"]["applied"] = bool(apply_bias and bias_by_bu)
        return out
    except Exception:
        return {
            "data_unavailable": True,
            "row_count": 0,
            "rows": [],
            "message": "Net requirement read model unavailable",
        }


def _cannot_calculate(code: str, message: str) -> HTTPException:
    return HTTPException(status_code=400, detail={"code": code, "message": message})


@router.post("/builder-economics")
async def post_lineup_builder_economics(
    body: BuilderEconomicsBody,
    db: AsyncSession = Depends(get_db),
):
    """B2-02 - profit + embedded reservation + 50/50 treatments for a net-requirement qty.

    Q-002 interim: reservation derived from SKU ``reserve_total_pct`` (not explicit column).
    """
    quarter = quarter_of(body.period_label)
    if body.period_label and quarter is None:
        raise HTTPException(status_code=400, detail="period_label must be a quarter such as 2026Q2")
    book = await load_values_async(db, [body.product_id], customer_ids=[body.customer_id])
    values = book.get(int(body.product_id), quarter, body.customer_id)
    if values is None or missing_fields(values, RESERVATION_FIELDS):
        when = f" for {quarter}" if quarter else ""
        raise HTTPException(
            status_code=404, detail=f"No reserve, VAT or exchange rate is saved for this product{when}."
        )
    srp = body.target_srp_local
    if srp is None or srp <= 0:
        raise HTTPException(status_code=400, detail="target_srp_local required (> 0)")
    if body.customer_id is None or body.distributor_id is None:
        raise _cannot_calculate(
            "customer_and_distributor_required",
            "The reservation cannot be calculated without a customer and a distributor. "
            "Their own terms give the margins.",
        )
    customer_id, distributor_id = int(body.customer_id), int(body.distributor_id)
    inputs = await db.run_sync(
        lambda sync: load_reservation_inputs(
            sync, [(customer_id, int(body.product_id))], extra_distributor_ids=[distributor_id]
        )
    )
    terms = inputs.customer_terms.get(customer_id)
    if terms is None:
        name = inputs.customer_names.get(customer_id) or f"Customer {customer_id}"
        raise _cannot_calculate("missing_customer_terms", f"{name} has no commercial terms.")
    distributor_margin = inputs.margin_of([distributor_id]).margin_pct
    if distributor_margin is None:
        name = inputs.distributor_names.get(distributor_id) or f"Distributor {distributor_id}"
        raise _cannot_calculate("missing_distributor_terms", f"{name} has no commercial terms.")
    return compute_profit_with_reservation(
        net_requirement_units=body.net_requirement_units,
        target_srp_local=float(srp),
        promo_srp_local=body.promo_srp_local,
        controlled_cost_amount=values.controlled_cost_amount,
        reserve_total_pct=values.reserve_total_pct,
        promo_reserve_split_pct=values.promo_reserve_split_pct,
        customer_margin_pct=terms[0],
        customer_rebate_pct=terms[1],
        distributor_margin_pct=distributor_margin,
        vat_rate_pct=values.vat_rate_pct,
        fx_plan_currency_per_cost_currency=values.fx_plan_currency_per_cost_currency,
        normal_price_share=body.normal_price_share,
    )


@router.get("/budget-position")
async def get_lineup_budget_position(
    period_label: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    """B2-02 - dual-track budget position (money + support-%); no hard enforce."""
    return await build_budget_position(db, period_label=period_label)


@router.post("/budget-position")
async def post_lineup_budget_position(
    body: BudgetPositionBody,
    db: AsyncSession = Depends(get_db),
):
    """B2-02 - budget position with caller-supplied planned reservations."""
    return await build_budget_position(
        db,
        planned_reservations=body.planned_reservations,
        period_label=body.period_label,
    )


@router.get("/net-requirement/export.csv")
async def export_lineup_net_requirement_csv(
    distributor_id: int | None = Query(default=None),
    horizon_weeks: int = Query(default=13, ge=1, le=52),
    target_cover_weeks: float | None = Query(default=None, ge=0, le=52),
    apply_bias: bool = Query(default=False),
    limit: int = Query(default=500, ge=1, le=2000),
    db: AsyncSession = Depends(get_db),
):
    """B2 - CSV export skeleton of net-requirement (tenant-format on-ramp)."""
    product_bu: dict[int, str] = {}
    for pid, pl, bu in (
        await db.execute(select(DimProduct.id, DimProduct.product_line, DimProduct.business_unit))
    ).all():
        label = (bu or pl or "").strip()
        if label:
            product_bu[int(pid)] = label
    bias_by_bu: dict[str, float] = {}
    if apply_bias:
        bias_meta = await volume_bias_by_bu(db)
        bias_by_bu = dict(bias_meta.get("by_bu") or {})
    payload = await build_net_requirement_rows(
        db,
        horizon_weeks=horizon_weeks,
        target_cover_weeks=target_cover_weeks,
        distributor_id=distributor_id,
        bias_by_bu=bias_by_bu,
        product_bu=product_bu,
        include_customer_shares=False,
        limit=limit,
    )
    csv_text = net_requirement_to_csv(payload)
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="lineup_net_requirement.csv"'},
    )


@router.get("/net-requirement/export.xlsx")
async def export_lineup_net_requirement_xlsx(
    distributor_id: int | None = Query(default=None),
    horizon_weeks: int = Query(default=13, ge=1, le=52),
    target_cover_weeks: float | None = Query(default=None, ge=0, le=52),
    apply_bias: bool = Query(default=False),
    period_start: date | None = Query(default=None),
    period_label: str | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=2000),
    db: AsyncSession = Depends(get_db),
):
    """B2-3 - tenant workbook on-ramp (NetRequirement + DraftLineup sheets; titles from tenant profile)."""
    data = await build_tenant_workbook_export(
        db,
        period_start=period_start,
        period_label=period_label,
        distributor_id=distributor_id,
        horizon_weeks=horizon_weeks,
        target_cover_weeks=target_cover_weeks,
        apply_bias=apply_bias,
        limit=limit,
    )
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="lineup_net_requirement.xlsx"'},
    )


@router.get("/half-year-periods")
async def get_half_year_periods(
    year: int = Query(..., ge=2020, le=2100),
    half: int = Query(..., ge=1, le=2),
):
    """B2-03 - 1H → Q1+Q2 (uniform_half) period starts."""
    slots = half_year_period_starts(year, half)
    return {
        "year": year,
        "half": half,
        "periods": [{"period_start": d.isoformat(), "period_label": lbl} for d, lbl in slots],
        "rule": "uniform_half - steward override later",
    }


@router.post("/apply-net-requirement")
async def post_apply_net_requirement(
    body: ApplyNetRequirementBody,
    db: AsyncSession = Depends(get_db),
):
    """B2-03 - write customer-allocated net requirement into draft lineup items."""
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Set confirm to true")
    try:
        return await apply_net_requirement_to_lineup(
            db,
            period_start=body.period_start,
            period_label=body.period_label,
            distributor_id=body.distributor_id,
            horizon_weeks=body.horizon_weeks,
            target_cover_weeks=body.target_cover_weeks,
            replace_matching=body.replace_matching,
            limit=body.limit,
            apply_bias=body.apply_bias,
            write_commercial_case=body.write_commercial_case,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
