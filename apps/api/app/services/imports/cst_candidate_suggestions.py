"""Deterministic CST steward suggestions (product + location). No fuzzy engine.

Product order (Warren 2026-12-04):
1. exact Product Master tiers;
2. this customer's confirmed article aliases;
3. this customer's learned trailers: strip one; the rest must be an EXACT unique catalogue match;
4. the longest Product Master identifier that is a separator-aligned prefix of the token. A prefix
   is a suggestion only (score below the plan's ready threshold), with the leftover shown.
Twins (one key, several products) are ranked by ``cst_sku_twin_disambiguate`` (lifecycle + inbound
shipment windows, this customer's shipments first): ready only when exactly one wins.
Evaluated and reused: ``product_resolution_standard`` tiers / ``ProductResolutionIndex`` maps.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.dimensions import CustomerLocation
from app.services.imports.cst_d1 import resolve_customer_article_alias
from app.services.imports.cst_sku_twin_disambiguate import (
    SkuTwinPick,
    disambiguate_sales_model_sku_twins,
)
from app.services.imports.distributor_sales_inventory import (
    ProductResolutionIndex,
    ProductResolutionProductRow,
    _load_product_resolution_index,
    _product_token_key,
)

_MAX_SUGGESTIONS = 3
#: A prefix match is never ready on its own: below the plan's ready threshold (0.90).
PREFIX_SCORE = 0.6
REASON_PREFIX = "catalogue_prefix"
REASON_LEARNED_TRAILER = "learned_trailer"
CST_PRODUCT_ENTITY = "cst_product_token"
CST_LOCATION_ENTITY = "cst_location_token"


def _location_token_key(raw: str | None) -> str:
    if raw is None:
        return ""
    t = str(raw).strip().lower()
    return t if t and t != "nan" else ""


_CST_PRODUCT_TIERS: tuple[tuple[str, str], ...] = (
    ("item_code", "sku_to_id"),
    ("part_number", "part_number_to_ids"),
    ("ean", "ean_to_ids"),
    ("upc", "upc_to_ids"),
    ("sales_model_name", "sales_model_name_to_ids"),
)


def _suggestion(dim_id: int, label: str, score: float, reason: str, **extra: Any) -> dict[str, Any]:
    out = {
        "dim_id": int(dim_id),
        "label": label,
        "score": round(float(score), 4),
        "reason": reason,
    }
    out.update({k: v for k, v in extra.items() if v is not None})
    return out


TwinPicker = Callable[[list[int]], SkuTwinPick | None]

#: Product Master identifiers a token may start with (the brief's SKU / item code, part number,
#: sales model), each with the index map that holds it.
_PREFIX_FIELDS: tuple[tuple[str, str], ...] = (
    ("item_code", "sku_to_id"),
    ("part_number", "part_number_to_ids"),
    ("sales_model_name", "sales_model_name_to_ids"),
)


def separator_positions(token_key: str) -> list[int]:
    """Indexes in ``token_key`` that hold a separator (any character that is not a letter or digit),
    latest first. A prefix may end only just before one of them."""
    return sorted((i for i, ch in enumerate(token_key) if i > 0 and not ch.isalnum()), reverse=True)


def _prefix_ids(
    product_index: ProductResolutionIndex, prefix: str
) -> tuple[str, tuple[int, ...]] | None:
    for field_name, attr in _PREFIX_FIELDS:
        if field_name == "item_code":
            pid = product_index.sku_to_id.get(prefix)
            if pid is not None:
                return field_name, (int(pid),)
            continue
        ids = tuple(int(x) for x in (getattr(product_index, attr, {}).get(prefix) or ()))
        if ids:
            return field_name, ids
    return None


def longest_catalogue_prefix(
    token_key: str, product_index: ProductResolutionIndex
) -> tuple[str, str, str, tuple[int, ...]] | None:
    """``(prefix, leftover, field, product_ids)`` for the LONGEST Product Master identifier that is
    a separator-aligned prefix of ``token_key`` (tried only at the token's separator positions)."""
    for i in separator_positions(token_key):
        prefix = token_key[:i].rstrip()
        if not prefix:
            continue
        hit = _prefix_ids(product_index, prefix)
        if hit is not None:
            return prefix, token_key[i:], hit[0], hit[1]
    return None


def _exact_tier_ids(
    product_index: ProductResolutionIndex, token_key: str
) -> tuple[str, list[int]] | None:
    """The first CST tier with any match for ``token_key`` (exact keys only)."""
    for tier, attr in _CST_PRODUCT_TIERS:
        ids = _ids_for_cst_product_tier(product_index, token_key, tier, attr)
        if ids:
            return tier, ids
    return None


def _twin_suggestions(
    ids: list[int],
    *,
    labels: dict[int, str],
    reason: str,
    twin_picker: TwinPicker | None,
    ready_score: float,
    extra: dict[str, Any],
) -> list[dict[str, Any]]:
    """Several products share the key: rank them with the twin logic. One clear winner → one
    suggestion at ``ready_score``; otherwise every twin, with the evidence, never ready."""
    pick = twin_picker(ids) if twin_picker is not None else None
    evidence = pick.as_evidence() if pick is not None else None
    if pick is not None and not pick.flag:
        did = int(pick.product_id)
        return [
            _suggestion(
                did,
                labels.get(did, str(did)),
                ready_score,
                f"{reason}:twin_{pick.reason}",
                twin_evidence=evidence,
                **extra,
            )
        ]
    ordered = list(ids)
    if pick is not None and int(pick.product_id) in ordered:
        ordered.remove(int(pick.product_id))
        ordered.insert(0, int(pick.product_id))
    return [
        _suggestion(
            did,
            labels.get(did, str(did)),
            ready_score,  # the key matched exactly; several suggestions are never ready
            f"exact_key_collision:{reason}",
            twin_evidence=evidence,
            **extra,
        )
        for did in ordered[:_MAX_SUGGESTIONS]
    ]


def _product_label(row: ProductResolutionProductRow | None, dim_id: int) -> str:
    if row is None:
        return str(dim_id)
    return (
        (row.sales_model_name or "").strip()
        or (row.marketing_name or "").strip()
        or (row.model_name or "").strip()
        or (row.sku or "").strip()
        or str(dim_id)
    )


def _location_label(loc: CustomerLocation) -> str:
    return (
        (loc.location_name or "").strip()
        or (loc.location_code or "").strip()
        or str(loc.id)
    )


def _ids_for_cst_product_tier(
    product_index: ProductResolutionIndex, token_key: str, tier: str, attr: str
) -> list[int]:
    if tier == "item_code":
        pid = product_index.sku_to_id.get(token_key)
        return [int(pid)] if pid is not None else []
    raw = getattr(product_index, attr, {}).get(token_key) or ()
    return [int(x) for x in raw]


def suggest_cst_product_token(
    token_key: str,
    *,
    product_index: ProductResolutionIndex,
    session: Session | None = None,
    customer_id: int | None = None,
    article_token: str | None = None,
    learned_trailers: list[str] | None = None,
    twin_picker: TwinPicker | None = None,
) -> list[dict[str, Any]]:
    """Exact tiers (item_code→part→EAN→UPC→sales_model_name), then the customer's confirmed article
    alias, then the customer's learned trailers, then the longest catalogue prefix (a suggestion).

    ``learned_trailers``: this customer's trailers (``customer_learned_trailers``). ``twin_picker``
    ranks several products sharing one key (``cst_twin_picker``); without it twins stay unranked.
    """
    token_key = _product_token_key(token_key) or token_key
    labels = {pid: _product_label(row, pid) for pid, row in product_index.products_by_id.items()}

    exact = _exact_tier_ids(product_index, token_key)
    if exact is not None:
        tier, ids = exact
        if len(ids) == 1:
            did = ids[0]
            return [_suggestion(did, labels.get(did, str(did)), 1.0, tier)]
        return _twin_suggestions(
            ids, labels=labels, reason=tier, twin_picker=twin_picker, ready_score=1.0, extra={}
        )

    if session is not None and customer_id is not None:
        for candidate in (article_token, token_key):
            alias_pid = resolve_customer_article_alias(
                session, customer_id=customer_id, article_token=candidate
            )
            if alias_pid is not None:
                return [
                    _suggestion(
                        alias_pid,
                        labels.get(alias_pid, str(alias_pid)),
                        1.0,
                        "customer_article_alias",
                    )
                ]

    for trailer in learned_trailers or ():
        t = str(trailer or "").lower()
        if not t or len(token_key) <= len(t) or not token_key.endswith(t):
            continue
        stripped = token_key[: -len(t)].rstrip()
        hit = _exact_tier_ids(product_index, stripped) if stripped else None
        if hit is None:
            continue
        tier, ids = hit
        extra = {
            "matched_identifier": stripped,
            "matched_field": tier,
            "leftover": t,
            "learned_trailer": t,
        }
        if len(ids) == 1:
            did = ids[0]
            return [
                _suggestion(
                    did, labels.get(did, str(did)), 1.0, f"{REASON_LEARNED_TRAILER}:{tier}", **extra
                )
            ]
        return _twin_suggestions(
            ids,
            labels=labels,
            reason=f"{REASON_LEARNED_TRAILER}:{tier}",
            twin_picker=twin_picker,
            ready_score=1.0,
            extra=extra,
        )

    prefix = longest_catalogue_prefix(token_key, product_index)
    if prefix is not None:
        matched, leftover, field_name, ids = prefix
        extra = {"matched_identifier": matched, "matched_field": field_name, "leftover": leftover}
        if len(ids) == 1:
            did = ids[0]
            return [
                _suggestion(
                    did,
                    labels.get(did, str(did)),
                    PREFIX_SCORE,
                    f"{REASON_PREFIX}:{field_name}",
                    **extra,
                )
            ]
        return _twin_suggestions(
            list(ids),
            labels=labels,
            reason=f"{REASON_PREFIX}:{field_name}",
            twin_picker=twin_picker,
            ready_score=PREFIX_SCORE,
            extra=extra,
        )

    return []


def cst_twin_picker(session: Session, *, customer_id: int | None, as_of: date | None) -> TwinPicker:
    """Twin ranking for one candidate: ``disambiguate_sales_model_sku_twins`` scoped to this
    customer (its inbound shipments first, the existing global fallback otherwise), as of the
    rows' first period."""

    def pick(ids: list[int]) -> SkuTwinPick | None:
        return disambiguate_sales_model_sku_twins(
            session, product_ids=list(ids), customer_id=customer_id, as_of=as_of
        )

    return pick


def suggest_cst_location_token(
    token_key: str,
    *,
    locations: list[CustomerLocation],
) -> list[dict[str, Any]]:
    """Exact location_code or location_name match (case-insensitive normalized keys)."""
    code_matches: list[CustomerLocation] = []
    name_matches: list[CustomerLocation] = []
    for loc in locations:
        code_key = _location_token_key(loc.location_code)
        name_key = _location_token_key(loc.location_name)
        if code_key and code_key == token_key:
            code_matches.append(loc)
        elif name_key and name_key == token_key:
            name_matches.append(loc)

    if len(code_matches) == 1:
        loc = code_matches[0]
        return [_suggestion(int(loc.id), _location_label(loc), 1.0, "location_code_exact")]
    if len(code_matches) > 1:
        return [
            _suggestion(int(loc.id), _location_label(loc), 1.0, "exact_key_collision:location_code")
            for loc in code_matches[:_MAX_SUGGESTIONS]
        ]

    if len(name_matches) == 1:
        loc = name_matches[0]
        return [_suggestion(int(loc.id), _location_label(loc), 1.0, "location_name_exact")]
    if len(name_matches) > 1:
        return [
            _suggestion(int(loc.id), _location_label(loc), 1.0, "exact_key_collision:location_name")
            for loc in name_matches[:_MAX_SUGGESTIONS]
        ]

    return []


def load_customer_locations(session: Session, customer_id: int) -> list[CustomerLocation]:
    return list(
        session.scalars(
            select(CustomerLocation).where(CustomerLocation.customer_id == customer_id)
        ).all()
    )


#: One product the row's identifiers agree on, held only because the catalogue holds a different
#: barcode (D-068 step 5): ready for the steward, never applied without them.
IDENTIFIER_MATCH_SCORE = 0.95
REASON_BARCODE_DIFFERS = "identifier_match_barcode_differs"
REASON_SHORTLIST = "identifier_shortlist"


def suggest_from_identifier_evidence(
    context: dict[str, Any] | None,
    *,
    product_index: ProductResolutionIndex,
    twin_picker: TwinPicker | None = None,
) -> list[dict[str, Any]]:
    """Suggestions from what the matcher found across every identifier on the candidate's rows
    (``identifier_suggestions``, gathered by ``upsert_cst_mapping_candidates``)."""
    bucket = (context or {}).get("identifier_suggestions") or {}
    if not isinstance(bucket, dict) or not bucket:
        return []
    ranked = sorted(bucket.items(), key=lambda item: (-int(item[1].get("rows") or 0), int(item[0])))
    ids = [int(pid) for pid, _ in ranked]
    labels = {pid: _product_label(product_index.products_by_id.get(pid), pid) for pid in ids}
    if len(ids) == 1 and REASON_BARCODE_DIFFERS in (ranked[0][1].get("reasons") or ()):
        did = ids[0]
        entry = ranked[0][1]
        return [
            _suggestion(
                did,
                labels.get(did, str(did)),
                IDENTIFIER_MATCH_SCORE,
                REASON_BARCODE_DIFFERS,
                file_barcodes=entry.get("file_barcodes") or None,
                catalogue_barcodes=entry.get("catalogue_barcodes") or None,
            )
        ]
    return _twin_suggestions(
        ids, labels=labels, reason=REASON_SHORTLIST, twin_picker=twin_picker, ready_score=IDENTIFIER_MATCH_SCORE, extra={}
    )


def build_cst_suggestions_for_candidate(
    session: Session,
    *,
    entity_type: str,
    normalized_key: str,
    product_index: ProductResolutionIndex,
    customer_id: int | None,
    sample_raw_values: list[str] | None = None,
    learned_trailers: list[str] | None = None,
    as_of: date | None = None,
    context: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """A candidate's suggestions. Products: first what the matcher found across every identifier on
    the rows (D-068 step 8), then the candidate key, then the rows' other identifiers."""
    if entity_type == CST_PRODUCT_ENTITY:
        article_token = None
        if sample_raw_values:
            article_token = str(sample_raw_values[0]) if sample_raw_values[0] else None
        picker = cst_twin_picker(session, customer_id=customer_id, as_of=as_of)
        found = suggest_from_identifier_evidence(context, product_index=product_index, twin_picker=picker)
        if found:
            return found
        for key in (normalized_key, *((context or {}).get("identifier_tokens") or ())):
            found = suggest_cst_product_token(
                key,
                product_index=product_index,
                session=session,
                customer_id=customer_id,
                article_token=article_token,
                learned_trailers=learned_trailers,
                twin_picker=picker,
            )
            if found:
                return found
        return []
    if entity_type == CST_LOCATION_ENTITY:
        if customer_id is None:
            return []
        locations = load_customer_locations(session, customer_id)
        return suggest_cst_location_token(normalized_key, locations=locations)
    return []


def load_product_index(session: Session, *, tenant_id: str | None = None) -> ProductResolutionIndex:
    return _load_product_resolution_index(session, tenant_id=tenant_id)
