"""Apply a competition preview plan. One writer. No second path and no lock.

An unset plan writes nothing. A row is written only when its score is a number.
``eligible`` is not read. At or above the auto threshold the mapping is approved
and labelled ``auto``. Between review and auto the row stays on the queue until
confirm. Below review it is dropped. Undo removes mappings that are still ``auto``.
Competitor products stay: they are the page evidence.
"""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.dimensions import DimCompetitorBrand, DimCompetitorProduct, DimProduct
from app.models.facts import FactCompetitorMapping
from app.services.steward_audit import record_steward_audit_sync

AUTO = "auto"
APPROVED = "approved"


def decision_for(score: Any, approval: dict[str, Any] | None) -> str | None:
    """Return auto, review, or drop from the saved thresholds.

    A missing threshold, a boolean, or anything that is not a number is not a
    decision. ``eligible`` is not an argument.
    """
    if not approval or isinstance(score, bool) or not isinstance(score, (int, float)):
        return None
    try:
        auto_min = float(approval["auto_min"])
        review_min = float(approval["review_min"])
    except (KeyError, TypeError, ValueError):
        return None
    if score >= auto_min:
        return "auto"
    if score >= review_min:
        return "review"
    return "drop"


def apply_competition_plan(
    session: Session,
    plan: dict[str, Any] | None,
    *,
    tenant_id: str,
    user: dict | None,
) -> dict[str, Any]:
    """Write auto rows from one plan. Review rows are listed and not written."""
    if not plan or not isinstance(plan.get("approval"), dict):
        return _empty_result("unset")
    approval = plan["approval"]
    auto_ids: list[int] = []
    queued: list[dict[str, Any]] = []
    dropped = 0
    skipped: list[dict[str, Any]] = []
    for row in plan.get("candidates") or []:
        if not isinstance(row, dict):
            continue
        kind = decision_for(row.get("score"), approval)
        if kind is None:
            skipped.append({"id": row.get("id"), "reason": "unscored"})
            continue
        if kind == "drop":
            dropped += 1
            continue
        if kind == "review":
            queued.append(_queue_row(row))
            continue
        written = _write_row(session, row, tenant_id=tenant_id, status=AUTO)
        if isinstance(written, int):
            auto_ids.append(written)
        else:
            skipped.append({"id": row.get("id"), "reason": written})
    if auto_ids:
        record_steward_audit_sync(
            user,
            action="competition_mapping_auto",
            importer="competition",
            entity_type="fact_competitor_mapping",
            payload={"label": AUTO, "mapping_ids": auto_ids, "tenant_id": tenant_id},
            db=session,
        )
    return {
        "state": "applied",
        "auto": len(auto_ids),
        "mapping_ids": auto_ids,
        "queued": queued,
        "dropped": dropped,
        "skipped": skipped,
    }


def confirm_competition_rows(
    session: Session,
    plan: dict[str, Any] | None,
    *,
    tenant_id: str,
    user: dict | None,
    candidate_ids: set[str],
) -> dict[str, Any]:
    """Confirm selected review rows. An id that is not in review is not written."""
    if not plan or not isinstance(plan.get("approval"), dict):
        return {"state": "unset", "confirmed": 0, "mapping_ids": [], "skipped": []}
    confirmed: list[int] = []
    skipped: list[dict[str, Any]] = []
    wanted = {str(item) for item in candidate_ids}
    for row in plan.get("candidates") or []:
        if not isinstance(row, dict) or str(row.get("id")) not in wanted:
            continue
        if decision_for(row.get("score"), plan["approval"]) != "review":
            skipped.append({"id": row.get("id"), "reason": "not_review"})
            continue
        written = _write_row(session, row, tenant_id=tenant_id, status=APPROVED)
        if isinstance(written, int):
            confirmed.append(written)
        else:
            skipped.append({"id": row.get("id"), "reason": written})
    if confirmed:
        record_steward_audit_sync(
            user,
            action="competition_mapping_confirm",
            importer="competition",
            entity_type="fact_competitor_mapping",
            payload={"label": "confirmed", "mapping_ids": confirmed, "tenant_id": tenant_id},
            db=session,
        )
    return {
        "state": "confirmed",
        "confirmed": len(confirmed),
        "mapping_ids": confirmed,
        "skipped": skipped,
    }


def undo_auto_mappings(
    session: Session,
    *,
    tenant_id: str,
    mapping_ids: list[int],
    user: dict | None,
) -> dict[str, Any]:
    """Delete mappings that are still labelled auto and belong to this tenant."""
    removed: list[int] = []
    skipped: list[dict[str, Any]] = []
    for mapping_id in mapping_ids:
        mapping = session.get(FactCompetitorMapping, int(mapping_id))
        if mapping is None or mapping.approval_status != AUTO:
            skipped.append({"id": mapping_id, "reason": "not_auto"})
            continue
        product = session.get(DimCompetitorProduct, mapping.competitor_product_id)
        if product is None or str(product.tenant_id) != tenant_id:
            skipped.append({"id": mapping_id, "reason": "tenant"})
            continue
        session.delete(mapping)
        removed.append(int(mapping_id))
    if removed:
        record_steward_audit_sync(
            user,
            action="competition_mapping_undo",
            importer="competition",
            entity_type="fact_competitor_mapping",
            payload={"label": AUTO, "mapping_ids": removed, "tenant_id": tenant_id},
            db=session,
        )
    return {"removed": len(removed), "mapping_ids": removed, "skipped": skipped}


def _empty_result(state: str) -> dict[str, Any]:
    return {
        "state": state,
        "auto": 0,
        "mapping_ids": [],
        "queued": [],
        "dropped": 0,
        "skipped": [],
    }


def _queue_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "product_id": row.get("product_id"),
        "url": row.get("url"),
        "score": row.get("score"),
    }


def _write_row(session: Session, row: dict[str, Any], *, tenant_id: str, status: str) -> int | str:
    product_id = row.get("product_id")
    url = str(row.get("url") or "").strip()
    brand_name = str(row.get("brand") or "").strip()
    if not isinstance(product_id, int) or not url or not brand_name:
        return "incomplete"
    own = session.get(DimProduct, product_id)
    if own is None or str(own.tenant_id) != tenant_id:
        return "product"
    nested = session.begin_nested()
    try:
        brand = _existing_brand(session, tenant_id, brand_name)
        if brand is None:
            brand = DimCompetitorBrand(tenant_id=tenant_id, name=brand_name[:256])
            session.add(brand)
            session.flush()
        product = _existing_product(session, tenant_id, url)
        if product is None:
            product = DimCompetitorProduct(
                tenant_id=tenant_id,
                brand_id=brand.id,
                sku=_page_sku(url),
                name=str(row.get("name") or url)[:512],
                page_url=url,
            )
            session.add(product)
            session.flush()
        if _existing_mapping(session, product_id, product.id) is not None:
            nested.rollback()
            return "existing"
        mapping = FactCompetitorMapping(
            product_id=product_id,
            competitor_product_id=product.id,
            score=float(row["score"]),
            explanation=str(row.get("explanation") or f"Comparability score {row['score']} ({status})."),
            approval_status=status,
        )
        session.add(mapping)
        session.flush()
        nested.commit()
        return int(mapping.id)
    except IntegrityError:
        nested.rollback()
        return "existing"


def _existing_brand(session: Session, tenant_id: str, name: str) -> DimCompetitorBrand | None:
    return session.scalar(
        select(DimCompetitorBrand).where(
            DimCompetitorBrand.tenant_id == tenant_id,
            DimCompetitorBrand.name == name,
        )
    )


def _existing_product(session: Session, tenant_id: str, page_url: str) -> DimCompetitorProduct | None:
    return session.scalar(
        select(DimCompetitorProduct).where(
            DimCompetitorProduct.tenant_id == tenant_id,
            DimCompetitorProduct.page_url == page_url,
        )
    )


def _existing_mapping(session: Session, product_id: int, competitor_product_id: int) -> FactCompetitorMapping | None:
    return session.scalar(
        select(FactCompetitorMapping).where(
            FactCompetitorMapping.product_id == product_id,
            FactCompetitorMapping.competitor_product_id == competitor_product_id,
        )
    )


def _page_sku(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]
