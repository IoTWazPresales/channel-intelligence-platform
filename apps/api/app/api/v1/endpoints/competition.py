from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.core.security import get_current_user
from app.core.tenant_scope import tenant_id_from_user
from app.models.dimensions import DimCompetitorBrand, DimCompetitorProduct, DimProduct
from app.models.facts import FactCompetitorMapping, FactCompetitorPrice
from app.services.competition.prices import iso_currency, price_upsert_stmt
from app.services.competition.propose import propose_competitor_mappings
from app.services.tenant_settings import KEY_COMPETITION_COMPARABILITY, get_setting

router = APIRouter()


class ClearConfirmBody(BaseModel):
    confirm: bool = False


class ProposeBody(BaseModel):
    min_score: float = Field(default=0.55, ge=0, le=1)
    max_per_product: int = Field(default=3, ge=1, le=20)


class PriceImportRow(BaseModel):
    competitor_sku: str
    price: float = Field(gt=0)
    observed_at: datetime | None = None
    channel: str | None = None
    currency: str | None = None
    on_promo: bool | None = None


class PriceImportBody(BaseModel):
    rows: list[PriceImportRow]


@router.get("/mappings")
async def list_mappings(
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    tenant_id = tenant_id_from_user(user)
    res = await db.execute(
        select(FactCompetitorMapping)
        .join(DimProduct, DimProduct.id == FactCompetitorMapping.product_id)
        .where(DimProduct.tenant_id == tenant_id)
    )
    rows = res.scalars().all()
    out = []
    for m in rows:
        prod = await db.get(DimProduct, m.product_id)
        comp = await db.get(DimCompetitorProduct, m.competitor_product_id)
        brand = await db.get(DimCompetitorBrand, comp.brand_id) if comp else None
        out.append(
            {
                "id": m.id,
                "product_id": m.product_id,
                "internal_sku": prod.sku if prod else None,
                "product_name": prod.name if prod else None,
                "competitor_sku": comp.sku if comp else None,
                "competitor_name": comp.name if comp else None,
                "competitor_brand": brand.name if brand else None,
                "score": float(m.score),
                "explanation": m.explanation,
                "approval_status": m.approval_status,
            }
        )
    return out


@router.get("/prices")
async def list_comp_prices(
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    tenant_id = tenant_id_from_user(user)
    res = await db.execute(
        select(FactCompetitorPrice)
        .join(DimCompetitorProduct, DimCompetitorProduct.id == FactCompetitorPrice.competitor_product_id)
        .where(DimCompetitorProduct.tenant_id == tenant_id)
        .order_by(FactCompetitorPrice.observed_at.desc())
    )
    rows = res.scalars().all()
    out = []
    for p in rows:
        comp = await db.get(DimCompetitorProduct, p.competitor_product_id)
        out.append(
            {
                "id": p.id,
                "competitor_sku": comp.sku if comp else None,
                "observed_at": p.observed_at.isoformat(),
                "price": float(p.price),
                "currency": p.currency,
                "on_promo": p.on_promo,
                "channel": p.channel,
            }
        )
    return out


@router.post("/mappings/{mapping_id}/approve")
async def approve_mapping(mapping_id: int, db: AsyncSession = Depends(get_db)):
    m = await db.get(FactCompetitorMapping, mapping_id)
    if not m:
        return {"ok": False}
    m.approval_status = "approved"
    await db.commit()
    return {"ok": True, "id": mapping_id, "approval_status": m.approval_status}


@router.post("/mappings/{mapping_id}/reject")
async def reject_mapping(mapping_id: int, db: AsyncSession = Depends(get_db)):
    m = await db.get(FactCompetitorMapping, mapping_id)
    if not m:
        return {"ok": False}
    m.approval_status = "rejected"
    await db.commit()
    return {"ok": True, "id": mapping_id, "approval_status": m.approval_status}


@router.delete("/mappings/{mapping_id}", status_code=204)
async def delete_mapping(mapping_id: int, db: AsyncSession = Depends(get_db)):
    row = await db.get(FactCompetitorMapping, mapping_id)
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    try:
        await db.delete(row)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Row is still referenced by other tables")
    return Response(status_code=204)


@router.post("/mappings/clear-all", status_code=200)
async def clear_mappings(body: ClearConfirmBody, db: AsyncSession = Depends(get_db)):
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Set confirm to true")
    try:
        res = await db.execute(delete(FactCompetitorMapping))
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Cannot clear: rows are still referenced by other tables. Delete dependent rows first.")
    return {"deleted": res.rowcount or 0}


@router.delete("/prices/{price_id}", status_code=204)
async def delete_comp_price(price_id: int, db: AsyncSession = Depends(get_db)):
    row = await db.get(FactCompetitorPrice, price_id)
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    try:
        await db.delete(row)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Row is still referenced by other tables")
    return Response(status_code=204)


@router.post("/prices/clear-all", status_code=200)
async def clear_comp_prices(body: ClearConfirmBody, db: AsyncSession = Depends(get_db)):
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Set confirm to true")
    try:
        res = await db.execute(delete(FactCompetitorPrice))
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Cannot clear: rows are still referenced by other tables. Delete dependent rows first.")
    return {"deleted": res.rowcount or 0}


@router.post("/mappings/propose")
async def propose_mappings(
    body: ProposeBody | None = None,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    """Create pending mappings from this tenant's saved comparability config.

    The market screen calls this route. An unset config inserts nothing.
    ``min_score`` is recorded and is not the threshold.
    """
    payload = body or ProposeBody()
    tenant_id = tenant_id_from_user(user)

    def _saved(sync_session):
        return get_setting(sync_session, tenant_id, KEY_COMPETITION_COMPARABILITY)

    saved = await db.run_sync(_saved)
    config = saved if isinstance(saved, dict) else None
    return await propose_competitor_mappings(
        db,
        min_score=payload.min_score,
        max_per_product=payload.max_per_product,
        config=config,
        tenant_id=tenant_id,
    )


@router.post("/prices/import")
async def import_comp_prices(
    body: PriceImportBody,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    """Import competitor price observations against this tenant's competitor SKUs.

    Does not create competitor products. Unknown SKUs are reported and skipped.
    The same product, channel, and time updates the existing observation.
    """
    if not body.rows:
        raise HTTPException(status_code=400, detail="rows must not be empty")
    if len(body.rows) > 500:
        raise HTTPException(status_code=400, detail="at most 500 rows per import")
    tenant_id = tenant_id_from_user(user)
    created = 0
    skipped_unknown: list[str] = []
    for row in body.rows:
        sku = (row.competitor_sku or "").strip()
        if not sku:
            skipped_unknown.append("")
            continue
        res = await db.execute(
            select(DimCompetitorProduct).where(
                DimCompetitorProduct.sku == sku,
                DimCompetitorProduct.tenant_id == tenant_id,
            )
        )
        comp = res.scalars().first()
        if not comp:
            skipped_unknown.append(sku)
            continue
        observed = row.observed_at or datetime.now(UTC)
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=UTC)
        channel = (row.channel or "").strip()[:128] or None
        await db.execute(
            price_upsert_stmt(
                competitor_product_id=comp.id,
                observed_at=observed,
                price=row.price,
                currency=iso_currency(row.currency),
                channel=channel,
                on_promo=row.on_promo,
            )
        )
        created += 1
    if created:
        await db.commit()
    return {"created": created, "skipped_unknown_skus": skipped_unknown}
