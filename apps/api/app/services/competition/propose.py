"""Propose competitor mappings using the deterministic scorer."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dimensions import DimCompetitorProduct, DimProduct
from app.models.facts import FactCompetitorMapping
from app.services.competition.matching import (
    CompetitorCandidate,
    InternalProductProfile,
    score_competitor_candidate,
)


def _attribute_text(specs: dict | None) -> dict[str, str]:
    if not isinstance(specs, dict):
        return {}
    text: dict[str, str] = {}
    for key, value in specs.items():
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (str, int, float)) and str(value).strip():
            text[str(key)] = str(value)
    return text


def _spec_tokens(specs: dict | None) -> list[str]:
    if not specs:
        return []
    out: list[str] = []
    for key, val in specs.items():
        out.append(str(key))
        if isinstance(val, (list, tuple)):
            out.extend(str(v) for v in val)
        elif val is not None:
            out.append(str(val))
    return out


def _internal_profile(product: DimProduct) -> InternalProductProfile:
    return InternalProductProfile(
        title=product.name or product.sku,
        category=product.category,
        form_factor=product.form_factor,
        spec_tokens=_spec_tokens(product.specs_json),
        internal_price=None,
        attributes=_attribute_text(product.specs_json),
    )


def _candidate_profile(comp: DimCompetitorProduct) -> CompetitorCandidate:
    form = None
    if isinstance(comp.specs_json, dict):
        form = comp.specs_json.get("form_factor") or comp.specs_json.get("form")
        if form is not None:
            form = str(form)
    return CompetitorCandidate(
        title=comp.name or comp.sku,
        category=comp.category,
        form_factor=form,
        spec_tokens=_spec_tokens(comp.specs_json),
        competitor_price=None,
        attributes=_attribute_text(comp.specs_json),
    )


def products_for_tenant(tenant_id: str):
    return select(DimProduct).where(DimProduct.tenant_id == tenant_id)


def competitors_for_tenant(tenant_id: str):
    return select(DimCompetitorProduct).where(DimCompetitorProduct.tenant_id == tenant_id)


def mappings_for_tenant(tenant_id: str):
    return (
        select(FactCompetitorMapping)
        .join(DimProduct, DimProduct.id == FactCompetitorMapping.product_id)
        .where(DimProduct.tenant_id == tenant_id)
    )


async def propose_competitor_mappings(
    db: AsyncSession,
    *,
    min_score: float = 0.55,
    max_per_product: int = 3,
    config: dict | None = None,
    tenant_id: str | None = None,
) -> dict:
    """Score one tenant's products against that tenant's competitor products.

    Creates `fact_competitor_mapping` rows with approval_status=pending for
    pairs the saved config places in auto or review. An unset config, or a
    missing tenant, scores nothing and inserts nothing. ``min_score`` is not
    the threshold: the saved review minimum is. Never invents a second scorer.

    A concurrent insert of the same pair is counted as already present. It does
    not fail the request.
    """
    if not config or not tenant_id:
        return {
            "created": 0,
            "considered_products": 0,
            "considered_competitors": 0,
            "skipped_existing": 0,
            "state": "unset",
            "requested_min_score": min_score,
        }
    review_min = float(config["approval"]["review_min"])
    products = (await db.execute(products_for_tenant(tenant_id))).scalars().all()
    competitors = (await db.execute(competitors_for_tenant(tenant_id))).scalars().all()
    existing = (await db.execute(mappings_for_tenant(tenant_id))).scalars().all()
    existing_pairs = {(m.product_id, m.competitor_product_id) for m in existing}

    if not products or not competitors:
        return {
            "created": 0,
            "considered_products": len(products),
            "considered_competitors": len(competitors),
            "skipped_existing": 0,
            "min_score": review_min,
            "state": "scored",
            "requested_min_score": min_score,
        }

    created = 0
    skipped_existing = 0
    for product in products:
        scored: list[tuple[float, DimCompetitorProduct, object]] = []
        internal = _internal_profile(product)
        for comp in competitors:
            result = score_competitor_candidate(internal, _candidate_profile(comp), config)
            if result.score is None or result.decision not in {"auto", "review"}:
                continue
            scored.append((result.score, comp, result))
        scored.sort(key=lambda t: t[0], reverse=True)
        for score, comp, result in scored[:max_per_product]:
            pair = (product.id, comp.id)
            if pair in existing_pairs:
                skipped_existing += 1
                continue
            nested = await db.begin_nested()
            try:
                db.add(
                    FactCompetitorMapping(
                        product_id=product.id,
                        competitor_product_id=comp.id,
                        score=result.score,
                        explanation=result.explanation,
                        approval_status="pending",
                    )
                )
                await db.flush()
                await nested.commit()
            except IntegrityError:
                await nested.rollback()
                skipped_existing += 1
                continue
            existing_pairs.add(pair)
            created += 1

    if created:
        await db.commit()
    return {
        "created": created,
        "considered_products": len(products),
        "considered_competitors": len(competitors),
        "skipped_existing": skipped_existing,
        "min_score": review_min,
        "state": "scored",
        "requested_min_score": min_score,
    }
