"""Apply a competition preview plan. One writer. No second path and no lock.

An unset plan writes nothing. A row is written only when its score is a number.
``eligible`` is not read. At or above the auto threshold the mapping is approved
and labelled ``auto``. Between review and auto the row stays on the queue until
confirm. Below review it is dropped. Undo removes mappings that are still ``auto``.
Competitor products stay: they are the page evidence.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.dimensions import DimCompetitorBrand, DimCompetitorProduct, DimProduct
from app.models.facts import FactCompetitorMapping
from app.services.competition.prices import (
    as_observed_at,
    channel_host,
    iso_currency,
    upsert_competitor_price,
)
from app.services.steward_audit import record_steward_audit_sync

AUTO = "auto"
APPROVED = "approved"


def review_rows(plan: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Review-tier candidates from one plan. Nothing is written."""
    if not isinstance(plan, dict) or not isinstance(plan.get("approval"), dict):
        return []
    confirmed = plan.get("confirmed")
    done = (
        {str(item) for item in confirmed.get("candidate_ids") or []}
        if isinstance(confirmed, dict)
        else set()
    )
    kept: list[dict[str, Any]] = []
    for row in plan.get("candidates") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("id")) in done:
            continue
        if decision_for(row.get("score"), plan["approval"]) != "review":
            continue
        kept.append(
            {
                "id": row.get("id"),
                "product_id": row.get("product_id"),
                "sku": row.get("sku"),
                "name": row.get("name"),
                "url": row.get("url"),
                "brand": row.get("brand"),
                "price": row.get("price"),
                "currency": row.get("currency"),
                "on_promo": row.get("on_promo"),
                "score": row.get("score"),
                "observed_at": row.get("observed_at"),
            }
        )
    return kept


def store_confirm_result(plan: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Remember every confirmed candidate. A later confirm must not bring an earlier one back."""
    previous = plan.get("confirmed")
    if not isinstance(previous, dict):
        previous = {}
    stored = dict(result)
    stored["candidate_ids"] = list(
        dict.fromkeys(
            [
                *[str(item) for item in previous.get("candidate_ids") or []],
                *[str(item) for item in result.get("candidate_ids") or []],
            ]
        )
    )
    mapping_ids: list[int] = []
    for item in [*(previous.get("mapping_ids") or []), *(result.get("mapping_ids") or [])]:
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number not in mapping_ids:
            mapping_ids.append(number)
    stored["mapping_ids"] = mapping_ids
    plan["confirmed"] = stored
    return stored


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
    price_count = 0
    skipped: list[dict[str, Any]] = []
    observed_at = datetime.now(UTC)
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
        written, priced = _write_row(
            session, row, tenant_id=tenant_id, status=AUTO, observed_at=observed_at
        )
        price_count += priced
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
        "prices": price_count,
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
        return {"state": "unset", "confirmed": 0, "mapping_ids": [], "candidate_ids": [], "skipped": []}
    confirmed: list[int] = []
    confirmed_ids: list[str] = []
    skipped: list[dict[str, Any]] = []
    wanted = {str(item) for item in candidate_ids}
    for row in plan.get("candidates") or []:
        if not isinstance(row, dict) or str(row.get("id")) not in wanted:
            continue
        if decision_for(row.get("score"), plan["approval"]) != "review":
            skipped.append({"id": row.get("id"), "reason": "not_review"})
            continue
        written, _priced = _write_row(
            session,
            row,
            tenant_id=tenant_id,
            status=APPROVED,
            observed_at=datetime.now(UTC),
        )
        if isinstance(written, int):
            confirmed.append(written)
            confirmed_ids.append(str(row.get("id")))
        elif written == "existing":
            confirmed_ids.append(str(row.get("id")))
            skipped.append({"id": row.get("id"), "reason": written})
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
        "candidate_ids": confirmed_ids,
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
        "prices": 0,
        "skipped": [],
    }


def _queue_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "product_id": row.get("product_id"),
        "url": row.get("url"),
        "score": row.get("score"),
    }


def _write_row(
    session: Session,
    row: dict[str, Any],
    *,
    tenant_id: str,
    status: str,
    observed_at: datetime,
) -> tuple[int | str, int]:
    product_id = row.get("product_id")
    url = str(row.get("url") or "").strip()
    brand_name = str(row.get("brand") or "").strip()[:256]
    if not isinstance(product_id, int) or not url or not brand_name:
        return "incomplete", 0
    own = session.get(DimProduct, product_id)
    if own is None or str(own.tenant_id) != tenant_id:
        return "product", 0
    nested = session.begin_nested()
    try:
        brand_id = upsert_brand(session, tenant_id, brand_name)
        competitor_id = upsert_product(
            session,
            tenant_id=tenant_id,
            brand_id=brand_id,
            sku=_page_sku(url),
            name=str(row.get("name") or url)[:512],
            page_url=url,
        )
        nested.commit()
    except IntegrityError:
        nested.rollback()
        return "existing", 0
    priced = _record_price(session, row, competitor_id, observed_at)
    if _existing_mapping(session, product_id, competitor_id) is not None:
        return "existing", priced
    nested = session.begin_nested()
    try:
        mapping = FactCompetitorMapping(
            product_id=product_id,
            competitor_product_id=competitor_id,
            score=float(row["score"]),
            explanation=str(row.get("explanation") or f"Comparability score {row['score']} ({status})."),
            approval_status=status,
        )
        session.add(mapping)
        session.flush()
        nested.commit()
        return int(mapping.id), priced
    except IntegrityError:
        nested.rollback()
        return "existing", priced


def upsert_brand(session: Session, tenant_id: str, name: str) -> int:
    """Insert the brand or return the row this tenant already has under that name."""
    stmt = pg_insert(DimCompetitorBrand).values(tenant_id=tenant_id, name=name)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_dim_competitor_brand_tenant_name",
        set_={"name": stmt.excluded.name},
    ).returning(DimCompetitorBrand.id)
    return int(session.execute(stmt).scalar_one())


def product_upsert_stmt(*, tenant_id: str, brand_id: int, sku: str, name: str, page_url: str):
    stmt = pg_insert(DimCompetitorProduct).values(
        tenant_id=tenant_id,
        brand_id=brand_id,
        sku=sku,
        name=name,
        page_url=page_url,
    )
    return stmt.on_conflict_do_update(
        index_elements=["tenant_id", "page_url"],
        index_where=DimCompetitorProduct.page_url.is_not(None),
        set_={"name": stmt.excluded.name, "brand_id": stmt.excluded.brand_id},
    ).returning(DimCompetitorProduct.id)


def upsert_product(
    session: Session,
    *,
    tenant_id: str,
    brand_id: int,
    sku: str,
    name: str,
    page_url: str,
) -> int:
    """Insert the page or return the product this tenant already has at that address."""
    stmt = product_upsert_stmt(
        tenant_id=tenant_id, brand_id=brand_id, sku=sku, name=name, page_url=page_url
    )
    return int(session.execute(stmt).scalar_one())


def _record_price(
    session: Session,
    row: dict[str, Any],
    competitor_product_id: int,
    observed_at: datetime,
) -> int:
    currency = iso_currency(row.get("currency"))
    if currency is None:
        return 0
    raw = row.get("price")
    try:
        price = float(raw)
    except (TypeError, ValueError):
        return 0
    if isinstance(raw, bool) or price <= 0:
        return 0
    when = as_observed_at(row.get("observed_at"), observed_at)
    host = channel_host(str(row.get("url") or ""))
    upsert_competitor_price(
        session,
        competitor_product_id=competitor_product_id,
        observed_at=when,
        price=price,
        currency=currency,
        channel=host,
        on_promo=bool(row.get("on_promo")) if row.get("on_promo") is not None else False,
    )
    return 1


def _existing_mapping(session: Session, product_id: int, competitor_product_id: int) -> FactCompetitorMapping | None:
    return session.scalar(
        select(FactCompetitorMapping).where(
            FactCompetitorMapping.product_id == product_id,
            FactCompetitorMapping.competitor_product_id == competitor_product_id,
        )
    )


def _page_sku(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]
