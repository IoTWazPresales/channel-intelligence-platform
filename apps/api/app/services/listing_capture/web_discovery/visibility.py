"""Caller-visible projections of tenant-wide discovery plans and receipts."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.product_line_scope import (
    ALL_PRODUCT_LINES,
    request_editable_product_lines,
    request_product_lines,
)
from app.models.dimensions import DimProduct
from app.services.listing_capture.access import product_scope_conditions


def restricted_scope() -> bool:
    read = request_product_lines.get()
    edit = request_editable_product_lines.get()
    return (read is not None and read != ALL_PRODUCT_LINES) or (
        edit is not None and edit != ALL_PRODUCT_LINES
    )


def visible_ids(session: Session, tenant_id: str, *, editable: bool = False) -> set[int]:
    return set(
        session.scalars(
            select(DimProduct.id).where(*product_scope_conditions(tenant_id, editable=editable))
        ).all()
    )


def site_evidence(evidence: dict[str, Any], allowed: set[int]) -> dict[str, Any]:
    result = deepcopy(evidence)
    if "product_search_hits" in result:
        result["product_search_hits"] = [
            hit
            for hit in result["product_search_hits"] or []
            if isinstance(hit, dict) and hit.get("product_id") in allowed
        ]
    return result


def link_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    # Internal identity comparisons, feed keys, and undo records may contain
    # products from outside the caller's lines. The page observations remain useful.
    projected = {
        key: deepcopy(evidence[key])
        for key in (
            "source",
            "http_status",
            "refused",
            "title",
            "final_url",
            "listing_url",
            "fetch_reason",
            "corroboration",
            "facts",
            "page_facts",
        )
        if key in evidence
    }
    for key in ("facts", "page_facts"):
        if key in projected:
            facts = projected[key] if isinstance(projected[key], dict) else {}
            projected[key] = {
                name: [item for item in facts.get(name) or [] if isinstance(item, str)]
                for name in ("barcodes", "models", "stock_codes")
            }
    code = evidence.get("article_code")
    if isinstance(code, dict):
        projected["article_code"] = {
            "reason": code.get("reason"),
            "codes": [item for item in code.get("codes") or [] if isinstance(item, str)],
        }
    return projected


def _project_link(
    entry: dict[str, Any], allowed: set[int], editable: set[int], *, listing: bool
) -> dict[str, Any] | None:
    item = deepcopy(entry)
    product_id = item.get("product_id")
    if product_id is not None and product_id not in allowed:
        if not listing:
            return None
        item.update(
            product_id=None,
            product_label=None,
            outcome="none",
            reason="product_outside_scope",
            how=None,
        )
    elif (
        product_id is not None
        and product_id not in editable
        and item.get("outcome") in {"auto_link", "steward_queue"}
    ):
        item.update(outcome="none", reason="product_read_only")
    item["candidates"] = [
        candidate
        for candidate in item.get("candidates") or []
        if isinstance(candidate, dict) and candidate.get("product_id") in allowed
    ]
    item["evidence"] = link_evidence(item.get("evidence") or {})
    item.pop("listing_state", None)
    return item


def project_result(
    result: dict[str, Any] | None, allowed: set[int], editable: set[int]
) -> dict[str, Any] | None:
    if result is None:
        return None
    from app.services.listing_capture.web_discovery.preview import _totals
    from app.services.listing_capture.web_discovery.scoring import (
        OUTCOME_MONITORED,
        OUTCOME_REJECTED,
        SOURCE_USER,
        explain,
    )

    projected = deepcopy(result)
    for block in projected.get("customers") or []:
        for key in ("candidates", "other_retailers"):
            for item in block.get(key) or []:
                original = item.get("evidence") or {}
                item["evidence"] = site_evidence(item.get("evidence") or {}, allowed)
                if original.get("product_search_hits") != item["evidence"].get(
                    "product_search_hits"
                ):
                    outcome, _ = explain(
                        item["evidence"],
                        user_entered=SOURCE_USER in (item["evidence"].get("sources") or []),
                        already_monitored=item.get("outcome") == OUTCOME_MONITORED,
                        rejected=item.get("outcome") == OUTCOME_REJECTED,
                    )
                    if outcome != item.get("outcome"):
                        item.update(outcome="dropped", reason="product_outside_scope")
        for site in block.get("sites") or []:
            site["pages"] = [
                item
                for entry in site.get("pages") or []
                if (item := _project_link(entry, allowed, editable, listing=False)) is not None
            ]
    projected["listings"] = [
        item
        for entry in projected.get("listings") or []
        if (item := _project_link(entry, allowed, editable, listing=True)) is not None
    ]
    projected["totals"] = _totals(projected.get("customers") or [], projected["listings"])
    return projected


LINK_COUNT_FIELDS = (
    "pages_linked",
    "proposals_created",
    "pages_queued",
    "listings_linked",
    "listings_queued",
)


def project_receipt(
    receipt: dict[str, Any] | None, allowed: set[int] | None = None
) -> dict[str, Any] | None:
    if receipt is None:
        return None
    result = deepcopy(receipt)
    result.pop("activations", None)
    effects = result.pop("link_effects", None)
    explicit = result.pop("setup_only_pairs", [])
    if allowed is None:
        return result
    if effects is None:
        if any(result.get(key) for key in LINK_COUNT_FIELDS):
            result["counts_unavailable"] = True
        effects = []
    visible = [
        effect
        for effect in effects
        if effect.get("product_id") is None or effect["product_id"] in allowed
    ]
    for key in LINK_COUNT_FIELDS:
        result[key] = sum(effect.get(key, 0) for effect in visible)
    result["auto_links"] = [
        row for row in result.get("auto_links") or [] if row.get("product_id") in allowed
    ]
    visible_items = {effect.get("item_id") for effect in visible}
    result["skipped"] = [
        row
        for row in result.get("skipped") or []
        if row.get("item_id") in visible_items or str(row.get("item_id", "")).startswith("c-")
    ]
    pairs = {
        (row["customer_id"], row["site_key"])
        for row in [*(result.get("confirmed_pairs") or []), *explicit]
    }
    pairs.update(
        (effect["customer_id"], effect["site_key"])
        for effect in visible
        if effect.get("listings_linked")
    )
    for key in ("affected_pairs", "setup_dispatches"):
        result[key] = [
            row for row in result.get(key) or [] if (row["customer_id"], row["site_key"]) in pairs
        ]
    return result


def caller_editable_ids(session: Session, tenant_id: str, allowed: set[int]) -> set[int]:
    edit = request_editable_product_lines.get()
    return (
        allowed
        if edit is None or edit == ALL_PRODUCT_LINES
        else visible_ids(session, tenant_id, editable=True)
    )
