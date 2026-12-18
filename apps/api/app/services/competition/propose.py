"""Retired catalogue propose. It does not insert mappings.

The market Propose button starts a competition preview and applies that plan
with ``apply_competition_plan``. That is the only mapping writer.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dimensions import DimCompetitorProduct, DimProduct
from app.models.facts import FactCompetitorMapping
from app.services.competition.matching import CompetitorCandidate, InternalProductProfile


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
    """Retired. Does not query and does not insert.

    A saved config used to insert pending mappings with no prices. That writer
    is gone. The preview plan is applied by ``apply_competition_plan``.
    """
    del db, max_per_product, config, tenant_id
    return {
        "created": 0,
        "state": "retired",
        "writer": "listing-capture/competition/previews",
        "requested_min_score": min_score,
    }
