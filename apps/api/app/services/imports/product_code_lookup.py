"""One typed or uploaded product code to one product, for entries that carry a SKU column only.

No rule of its own: the one product matcher decides (D-068). No product is ever created here.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.tenant_scope import request_tenant_id
from app.services.imports.distributor_sales_inventory import ProductResolutionIndex
from app.services.imports.product_resolution_index_cache import get_product_resolution_index
from app.services.imports.product_resolution_standard import (
    RESULT_UNMATCHED,
    SLOT_ANY,
    TieBreaker,
    match_note,
    resolve_product_by_identifiers,
)


def load_catalogue(session: Session, tenant_id: str | None = None) -> ProductResolutionIndex:
    """The tenant's catalogue as it is now: a product added a moment ago counts.

    ``tenant_id`` None means the request tenant, else the default tenant.
    """
    tid = tenant_id if tenant_id is not None else request_tenant_id.get()
    return get_product_resolution_index(session, tenant_id=tid, force_refresh=True)


async def load_catalogue_async(db: AsyncSession, tenant_id: str | None = None) -> ProductResolutionIndex:
    return await db.run_sync(lambda session: load_catalogue(session, tenant_id))


def product_id_for_code(
    index: ProductResolutionIndex, code: str, *, as_of: date | None = None, tie_break: TieBreaker | None = None
) -> tuple[int | None, str | None, str | None]:
    """(product id, None, what a person should know or None), or (None, why not, None), in plain words."""
    match = resolve_product_by_identifiers(index, [(SLOT_ANY, code)], as_of=as_of, tie_break=tie_break)
    if match.product_id is not None:
        return int(match.product_id), None, match_note(match, index)
    if match.result == RESULT_UNMATCHED or not match.outcomes:
        return None, f"No product in the catalogue has the code {code.strip()!r}. No product was created.", None
    return None, f"{code.strip()!r} is not one product. {match_note(match, index)} Use the SKU of one product.", None
