"""CPOR claim-evidence source_key + product resolution (U5)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.services.imports.distributor_sales_inventory import ProductResolutionIndex
from app.services.imports.product_resolution_standard import (
    RESULT_UNMATCHED,
    SLOT_ANY,
    SLOT_BARCODE,
    SLOT_PART_NUMBER,
    SLOT_SALES_MODEL,
    deciding_token,
    match_note,
    resolve_product_by_identifiers,
)


def claim_evidence_source_key(
    *,
    case_id: int,
    sale_date: date,
    source_model_token: str,
    units: float,
    unit_price: float | None = None,
    row_ordinal: int = 0,
) -> str:
    """Stable upsert key: case + date + token + units/price + ordinal (dedupe within file)."""
    tok = (source_model_token or "").strip().upper()[:120]
    price_part = "" if unit_price is None else f"|p={unit_price}"
    return f"cpor-claim|{case_id}|{sale_date.isoformat()}|{tok}|u={units}{price_part}|r={row_ordinal}"[:256]


def claim_identifier_slots(
    *,
    item_code: str | None = None,
    ean: str | None = None,
    sales_model: str | None = None,
    part_number: str | None = None,
    more: Iterable[tuple[str, str]] = (),
) -> list[tuple[str, str | None]]:
    """A claim row's codes (``claim_row_identifiers``) as the product matcher takes them."""
    return [
        (SLOT_PART_NUMBER, part_number),
        (SLOT_ANY, item_code),
        (SLOT_BARCODE, ean),
        (SLOT_SALES_MODEL, sales_model),
        *more,
    ]


def resolve_claim_product_id(
    index: ProductResolutionIndex,
    *,
    as_of: date | None = None,
    **identifiers: Any,
) -> tuple[int | None, str | None, str, str | None]:
    """The product of one claim row, from the one product matcher (D-068). Never auto-create.

    ``identifiers``: see ``claim_identifier_slots``. ``item_code`` is the file's own product column,
    which may hold a SKU, a part number or a model.
    Returns (product_id|None, matched_token, status, note) where status is
    resolved | unresolved | ambiguous and ``note`` is what a person should know, in plain words.
    """
    match = resolve_product_by_identifiers(index, claim_identifier_slots(**identifiers), as_of=as_of)
    note = match_note(match, index)
    if match.product_id is not None:
        return int(match.product_id), deciding_token(match), "resolved", note
    if match.result == RESULT_UNMATCHED:
        return None, next((o.token for o in match.outcomes), None), "unresolved", note
    return None, deciding_token(match), "ambiguous", note


def load_product_resolution_index(session: Session, *, tenant_id: str | None = None) -> ProductResolutionIndex:
    from app.services.imports.product_resolution_index_cache import get_product_resolution_index

    return get_product_resolution_index(session, tenant_id=tenant_id)
