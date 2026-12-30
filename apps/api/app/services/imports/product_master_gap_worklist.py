"""Cross-import unresolved product token worklist (derived-on-read).

Aggregates shipment evidence, DSI mapping candidates, other product-resolving
importers, and price entries whose SKU is not in the product master.
No auto-create of dim_product.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.cpor import CporClaimEvidenceLine
from app.models.import_distributor_si import ImportEntityMappingCandidate
from app.models.pricing_unknown_sku import PricingUnknownSku
from app.models.shipment_evidence_current import ShipmentEvidenceCurrent
from app.services.imports.dsi_product_running_change import (
    STEWARD_IGNORED_LINE_DIAG_PREFIX,
    infer_dsi_ignore_reason_code,
)

SourceKind = Literal["shipment", "dsi", "cpor_claim", "cst", "pricing"]
#: ``matched``: the row has its product and waits for nothing; shown so a person can see why.
WorklistStatus = Literal["unresolved", "ignored", "matched"]

_SHIPMENT_UNRESOLVED_STATUSES = frozenset({"no_match", "inactive_only", "ambiguous", "no_identifier"})


def _norm_token(raw: str | None) -> str:
    if not raw:
        return ""
    return re.sub(r"\s+", " ", str(raw).strip().upper())


def _readable_token(normalized_key: str | None, context: dict | None) -> str:
    """Display token. A scoped key stays internal; the grid shows context['token'] or the suffix."""
    ctx = context if isinstance(context, dict) else {}
    raw = ctx.get("token")
    if raw:
        shown = _norm_token(str(raw))
        if shown:
            return shown
    norm = _norm_token(normalized_key)
    head, sep, tail = norm.partition(":")
    if sep and len(head) == 64 and all(c in "0123456789ABCDEF" for c in head) and tail:
        return tail
    return norm


_IDENTIFIER_LABELS = {
    "part_number": "part number",
    "barcode": "barcode",
    "sales_model": "sales model",
    "any_identifier": "article",
    "customer_code": "article",
}


def _identifier_type(context: dict | None) -> str | None:
    from app.services.imports.product_resolution_standard import SLOT_ORDER

    ctx = context if isinstance(context, dict) else {}
    slots: list[str] = []
    for row in ctx.get("identifier_rows") or []:
        if isinstance(row, dict) and isinstance(row.get("identifiers"), dict):
            slots.extend(str(slot) for slot in row["identifiers"])
    for slot in SLOT_ORDER:
        if slot in slots and slot in _IDENTIFIER_LABELS:
            return _IDENTIFIER_LABELS[slot]
    if ctx.get("articles"):
        return "article"
    if ctx.get("has_barcode"):
        return "barcode"
    return None


def _staging_basis(job: Any) -> str:
    if job is None:
        return "staging"
    return f"staging · {job.import_mode}/{job.stage}"


def _shipment_display_token(row: ShipmentEvidenceCurrent) -> str:
    for field in (
        row.product_resolution_token,
        row.item_code,
        row.ean_code,
        row.upc_code,
        row.sales_model_name,
        row.customer_item,
        row.mpor_item_no,
    ):
        t = _norm_token(field)
        if t:
            return t
    return ""


async def product_master_gap_worklist(
    db: AsyncSession,
    *,
    source: SourceKind | None = None,
    status: WorklistStatus | None = None,
    search: str | None = None,
    limit: int = 2000,
) -> dict[str, Any]:
    """Return unresolved/ignored product tokens grouped by normalized token."""
    rows_by_token: dict[str, dict[str, Any]] = {}

    if source in (None, "shipment"):
        await _merge_shipment_tokens(db, rows_by_token)
    if source in (None, "dsi"):
        await _merge_dsi_tokens(db, rows_by_token)
    if source in (None, "cpor_claim"):
        await _merge_cpor_claim_tokens(db, rows_by_token)
    if source in (None, "cst"):
        await _merge_cst_tokens(db, rows_by_token)
        await _merge_cst_product_flags(db, rows_by_token)
    if source in (None, "pricing"):
        await _merge_pricing_tokens(db, rows_by_token)

    out = sorted(rows_by_token.values(), key=lambda r: (-int(r["occurrence_count"]), r["token"]))
    if status:
        out = [r for r in out if r["status"] == status]
    if search:
        q = search.strip().upper()
        out = [
            r for r in out
            if q in r["token"]
            or q in (r.get("sample_identifiers") or "").upper()
            or q in (r.get("customer_label") or "").upper()
            or q in (r.get("scope_key") or "").upper()
        ]

    truncated = len(out) > limit
    out = out[:limit]

    return {
        "rows": out,
        "total": len(out),
        "truncated": truncated,
        "status_vocabulary": {
            "shipment": sorted(_SHIPMENT_UNRESOLVED_STATUSES),
            "dsi": ["needs_review", "ignored", "resolved"],
            "cpor_claim": ["unresolved", "ambiguous"],
            "cst": [
                "needs_review", "ignored", "resolved",
                "barcode_missing_in_catalogue", "identifier_disagrees_with_barcode",
            ],
            "pricing": ["unresolved"],
            "worklist": ["unresolved", "ignored", "matched"],
        },
        "data_unavailable": False,
    }


async def _merge_shipment_tokens(db: AsyncSession, rows_by_token: dict[str, dict[str, Any]]) -> None:
    agg = (
        await db.execute(
            select(
                ShipmentEvidenceCurrent.product_resolution_token,
                ShipmentEvidenceCurrent.product_resolution_status,
                ShipmentEvidenceCurrent.item_code,
                ShipmentEvidenceCurrent.ean_code,
                ShipmentEvidenceCurrent.upc_code,
                ShipmentEvidenceCurrent.sales_model_name,
                func.count().label("n"),
                func.coalesce(func.sum(ShipmentEvidenceCurrent.quantity), 0).label("qty"),
                func.min(ShipmentEvidenceCurrent.import_job_id).label("first_job"),
                func.max(ShipmentEvidenceCurrent.import_job_id).label("last_job"),
                func.min(ShipmentEvidenceCurrent.observed_at).label("first_seen"),
                func.max(ShipmentEvidenceCurrent.observed_at).label("last_seen"),
            )
            .where(
                ShipmentEvidenceCurrent.product_id.is_(None),
                ShipmentEvidenceCurrent.product_resolution_status.in_(tuple(_SHIPMENT_UNRESOLVED_STATUSES)),
            )
            .group_by(
                ShipmentEvidenceCurrent.product_resolution_token,
                ShipmentEvidenceCurrent.product_resolution_status,
                ShipmentEvidenceCurrent.item_code,
                ShipmentEvidenceCurrent.ean_code,
                ShipmentEvidenceCurrent.upc_code,
                ShipmentEvidenceCurrent.sales_model_name,
            )
        )
    ).all()

    for row in agg:
        # Build a synthetic row for token extraction
        class _R:
            pass

        r = _R()
        r.product_resolution_token = row.product_resolution_token
        r.item_code = row.item_code
        r.ean_code = row.ean_code
        r.upc_code = row.upc_code
        r.sales_model_name = row.sales_model_name
        r.customer_item = None
        r.mpor_item_no = None
        token = _shipment_display_token(r)
        if not token:
            token = _norm_token(row.product_resolution_token) or "UNKNOWN"
        _upsert_token_row(
            rows_by_token,
            token=token,
            source="shipment",
            status="unresolved",
            resolution_status=str(row.product_resolution_status),
            occurrence_count=int(row.n),
            quantity_impact=float(row.qty or 0),
            sample_identifiers=_sample_ids(row.item_code, row.ean_code, row.sales_model_name),
            job_ids={int(row.first_job), int(row.last_job)},
            first_seen=row.first_seen,
            last_seen=row.last_seen,
        )


async def _merge_dsi_tokens(db: AsyncSession, rows_by_token: dict[str, dict[str, Any]]) -> None:
    candidates = (
        await db.execute(
            select(ImportEntityMappingCandidate).where(
                ImportEntityMappingCandidate.entity_type == "product_identifier",
                ImportEntityMappingCandidate.status.in_(("needs_review", "ignored")),
            )
        )
    ).scalars().all()

    for cand in candidates:
        token = _norm_token(cand.normalized_key)
        if not token:
            continue
        ctx = cand.context if isinstance(cand.context, dict) else {}
        ignored_reason = None
        if cand.status == "ignored":
            ignored_reason = str(ctx.get("steward_ignore_reason_code") or infer_dsi_ignore_reason_code(ctx) or "ignored")
        for code in ctx.get("diagnostic_codes") or []:
            if isinstance(code, str) and code.startswith(STEWARD_IGNORED_LINE_DIAG_PREFIX):
                ignored_reason = code[len(STEWARD_IGNORED_LINE_DIAG_PREFIX) :].strip() or ignored_reason

        wl_status: WorklistStatus = "ignored" if cand.status == "ignored" or ignored_reason else "unresolved"
        pstatus = str(ctx.get("product_match_status") or cand.match_reason or "needs_review")
        sample = cand.sample_raw_values[0] if isinstance(cand.sample_raw_values, list) and cand.sample_raw_values else None
        shown = _readable_token(cand.normalized_key, ctx)
        customer_id = ctx.get("customer_id")
        _upsert_token_row(
            rows_by_token,
            token=shown,
            source="dsi",
            status=wl_status,
            resolution_status=pstatus if wl_status == "unresolved" else (ignored_reason or "ignored"),
            occurrence_count=int(cand.row_count or 0),
            quantity_impact=float(cand.total_units or 0),
            sample_identifiers=str(sample) if sample else shown,
            job_ids={int(cand.import_job_id)} if cand.import_job_id is not None else set(),
            first_seen=cand.created_at,
            last_seen=cand.updated_at or cand.created_at,
            row_key=f"dsi:{cand.import_job_id}:{cand.id}",
            extra={
                "scope_key": token,
                "candidate_id": int(cand.id),
                "actionable": True,
                "category": "gap",
                "identifier_type": _identifier_type(ctx),
                "customer_id": int(customer_id) if customer_id is not None else None,
                "fact_units": 0,
                "count_basis": "staging",
                "counts_as_facts": False,
            },
        )


async def _merge_cpor_claim_tokens(db: AsyncSession, rows_by_token: dict[str, dict[str, Any]]) -> None:
    """Unresolved/ambiguous claim tokens (product_id IS NULL). FLAG≠BLOCK; no auto-create."""
    agg = (
        await db.execute(
            select(
                CporClaimEvidenceLine.source_model_token,
                CporClaimEvidenceLine.case_id,
                func.count().label("n"),
                func.coalesce(func.sum(CporClaimEvidenceLine.units), 0).label("qty"),
                func.min(CporClaimEvidenceLine.import_job_id).label("first_job"),
                func.max(CporClaimEvidenceLine.import_job_id).label("last_job"),
                func.min(CporClaimEvidenceLine.created_at).label("first_seen"),
                func.max(CporClaimEvidenceLine.updated_at).label("last_seen"),
            )
            .where(CporClaimEvidenceLine.product_id.is_(None))
            .group_by(CporClaimEvidenceLine.source_model_token, CporClaimEvidenceLine.case_id)
        )
    ).all()

    for row in agg:
        token = _norm_token(row.source_model_token) or "UNKNOWN"
        job_ids = {int(j) for j in (row.first_job, row.last_job) if j is not None}
        _upsert_token_row(
            rows_by_token,
            token=token,
            source="cpor_claim",
            status="unresolved",
            resolution_status="unresolved",
            occurrence_count=int(row.n),
            quantity_impact=float(row.qty or 0),
            sample_identifiers=f"case:{row.case_id}",
            job_ids=job_ids,
            first_seen=row.first_seen,
            last_seen=row.last_seen or row.first_seen,
        )


async def _merge_cst_tokens(db: AsyncSession, rows_by_token: dict[str, dict[str, Any]]) -> None:
    """One row per CST product candidate. Scoped keys stay internal; the token shown is readable.

    Actionable rows are needs_review or ignored as ignore_no_catalogue. Catalogue-has-product
    ignores stay on the list as their own non-actionable rows and are not added into a gap.
    Counts are that candidate's recorded staging lines and units, not facts and not a sum across jobs.
    """
    from app.models.dimensions import DimCustomer
    from app.models.ingestion import ImportJob
    from app.services.imports.cst_mapping_candidates import CST_PRODUCT_ENTITY, cst_gap_actionable

    candidates = (
        await db.execute(
            select(ImportEntityMappingCandidate).where(
                ImportEntityMappingCandidate.entity_type == CST_PRODUCT_ENTITY,
                ImportEntityMappingCandidate.status.in_(("needs_review", "ignored")),
            )
        )
    ).scalars().all()
    job_ids = {int(c.import_job_id) for c in candidates if c.import_job_id is not None}
    jobs = {
        int(job.id): job
        for job in (
            await db.execute(select(ImportJob).where(ImportJob.id.in_(job_ids)))
        ).scalars().all()
    } if job_ids else {}
    customer_ids = {
        int(c.context["customer_id"])
        for c in candidates
        if isinstance(c.context, dict) and c.context.get("customer_id") is not None
    }
    customers = {
        int(row.id): row.name
        for row in (
            await db.execute(
                select(DimCustomer.id, DimCustomer.name).where(DimCustomer.id.in_(customer_ids))
            )
        ).all()
    } if customer_ids else {}

    for cand in candidates:
        scope = _norm_token(cand.normalized_key)
        if not scope:
            continue
        ctx = cand.context if isinstance(cand.context, dict) else {}
        actionable = cst_gap_actionable(cand.status, ctx)
        shown = _readable_token(cand.normalized_key, ctx)
        ignored_reason = None
        if cand.status == "ignored":
            ignored_reason = str(ctx.get("steward_ignore_reason_code") or "ignored")
        wl_status: WorklistStatus = "ignored" if cand.status == "ignored" else "unresolved"
        pstatus = str(ctx.get("product_match_status") or cand.match_reason or "needs_review")
        sample = (
            cand.sample_raw_values[0]
            if isinstance(cand.sample_raw_values, list) and cand.sample_raw_values
            else None
        )
        job = jobs.get(int(cand.import_job_id)) if cand.import_job_id is not None else None
        customer_id = ctx.get("customer_id")
        tenant = getattr(job, "tenant_id", None) or "default"
        _upsert_token_row(
            rows_by_token,
            token=shown,
            source="cst",
            status=wl_status,
            resolution_status=pstatus if wl_status == "unresolved" else (ignored_reason or "ignored"),
            occurrence_count=int(cand.row_count or 0),
            quantity_impact=float(cand.total_units or 0),
            sample_identifiers=str(sample) if sample else shown,
            job_ids={int(cand.import_job_id)} if cand.import_job_id is not None else set(),
            first_seen=cand.created_at,
            last_seen=cand.updated_at or cand.created_at,
            row_key=f"cst:{tenant}:{customer_id or 0}:{cand.import_job_id}:{cand.id}",
            extra={
                "scope_key": scope,
                "candidate_id": int(cand.id),
                "actionable": actionable,
                "category": "gap" if actionable else "not_a_gap",
                "identifier_type": _identifier_type(ctx),
                "customer_id": int(customer_id) if customer_id is not None else None,
                "customer_label": customers.get(int(customer_id)) if customer_id is not None else None,
                "fact_units": 0,
                "count_basis": _staging_basis(job),
                "counts_as_facts": False,
                "job_import_mode": getattr(job, "import_mode", None),
                "job_stage": getattr(job, "stage", None),
            },
        )


async def _merge_cst_product_flags(db: AsyncSession, rows_by_token: dict[str, dict[str, Any]]) -> None:
    """Product Master flags from sell-through matching (D-068), as the latest job holding each saw them.

    ``barcode_missing_in_catalogue``: the file's barcode is not in the catalogue for a product the
    other identifiers named. ``identifier_disagrees_with_barcode``: an identifier names another
    product than the row's barcode (a Product Master quality item; the row still resolved).
    ``part_number_over_model``: the row was matched on its part number, its model name names another product.
    """
    from app.models.ingestion import ImportJob
    from app.services.imports.customer_sell_through import CST_PRODUCT_FLAGS_KEY
    from app.services.imports.product_resolution_standard import FLAG_BARCODE_MISSING, FLAG_PART_NUMBER_OVER_MODEL

    jobs = (
        await db.execute(
            select(ImportJob.id, ImportJob.staged_metadata[CST_PRODUCT_FLAGS_KEY], ImportJob.created_at, ImportJob.updated_at)
            .where(ImportJob.staged_metadata.has_key(CST_PRODUCT_FLAGS_KEY))
            .where(ImportJob.status.notin_(("failed", "cancelled")))
            .order_by(ImportJob.id.desc())
        )
    ).all()
    seen: set[tuple] = set()
    for job_id, summary, created_at, updated_at in jobs:
        for entry in (*((summary or {}).get("entries") or ()), *((summary or {}).get("notes") or ())):
            code = entry.get("code")
            pid = entry.get("product_id")
            if pid is None and code != FLAG_BARCODE_MISSING:
                continue  # the row did not resolve: its token is already an unresolved candidate
            # A barcode missing from the catalogue is its own work item, keyed by the barcode, even
            # when the row's other identifiers named no single product.
            token = _norm_token(entry.get("barcode") if code == FLAG_BARCODE_MISSING else entry.get("token"))
            key = (code, token, pid)
            if not token or key in seen:
                continue
            seen.add(key)
            if code == FLAG_BARCODE_MISSING and pid is None:
                sample = "no single product named by the row's other identifiers"
            elif code == FLAG_BARCODE_MISSING:
                sample = f"product {pid} · catalogue barcode {', '.join(entry.get('catalogue_barcodes') or []) or 'none'}"
            elif code == FLAG_PART_NUMBER_OVER_MODEL:
                sample = (
                    f"Matched on the part number {entry.get('part_number')}. "
                    f"The model name {entry.get('token')} points to another product."
                )
            else:
                sample = f"barcode {entry.get('barcode')} → product {pid}; {entry.get('slot')} names {entry.get('identifier_product_ids')}"
            _upsert_token_row(
                rows_by_token,
                token=token,
                source="cst",
                status="matched" if code == FLAG_PART_NUMBER_OVER_MODEL else "unresolved",
                resolution_status=str(code),
                occurrence_count=int(entry.get("rows") or 0),
                quantity_impact=0.0,
                sample_identifiers=sample,
                job_ids={int(job_id)},
                first_seen=created_at,
                last_seen=updated_at or created_at,
                row_key=f"cst-flag:{job_id}:{code}:{token}:{pid if pid is not None else 'none'}",
                extra={
                    "actionable": False,
                    "category": "warning",
                    "candidate_id": None,
                    "identifier_type": "barcode" if code == FLAG_BARCODE_MISSING else None,
                    "fact_units": 0,
                    "count_basis": "warning",
                    "counts_as_facts": False,
                    "scope_key": token,
                },
            )


async def _merge_pricing_tokens(db: AsyncSession, rows_by_token: dict[str, dict[str, Any]]) -> None:
    try:
        queued = (await db.execute(select(PricingUnknownSku).order_by(PricingUnknownSku.sku))).scalars().all()
    except ProgrammingError:
        await db.rollback()
        return
    for row in queued:
        token = _norm_token(row.sku)
        if not token:
            continue
        sample = f"list {row.list_price} net {row.net_price} {row.currency}"
        _upsert_token_row(
            rows_by_token,
            token=token,
            source="pricing",
            status="unresolved",
            resolution_status="unknown_sku",
            occurrence_count=int(row.attempt_count or 1),
            quantity_impact=0,
            sample_identifiers=sample,
            job_ids=set(),
            first_seen=row.created_at,
            last_seen=row.updated_at or row.created_at,
        )


def _sample_ids(item: str | None, ean: str | None, model: str | None) -> str:
    parts = [p for p in (item, ean, model) if p and str(p).strip()]
    return " · ".join(parts[:3])


def _upsert_token_row(
    rows_by_token: dict[str, dict[str, Any]],
    *,
    token: str,
    source: str,
    status: WorklistStatus,
    resolution_status: str,
    occurrence_count: int,
    quantity_impact: float,
    sample_identifiers: str,
    job_ids: set[int],
    first_seen: datetime | None,
    last_seen: datetime | None,
    row_key: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    key = row_key or token
    existing = rows_by_token.get(key)
    if existing is None:
        row = {
            "token": token,
            "sources": [source],
            "status": status,
            "resolution_statuses": [resolution_status],
            "occurrence_count": occurrence_count,
            "quantity_impact": quantity_impact,
            "sample_identifiers": sample_identifiers,
            "first_seen": first_seen.isoformat() if first_seen else None,
            "last_seen": last_seen.isoformat() if last_seen else None,
            "affected_job_ids": sorted(job_ids),
            "deep_link": _deep_link(source, job_ids),
            "row_id": key,
            "scope_key": token,
            "staging_line_count": occurrence_count,
            "staging_units": quantity_impact,
            "fact_units": 0,
            "count_basis": "staging",
            "counts_as_facts": False,
            "actionable": True,
            "category": "gap",
            "candidate_id": None,
            "identifier_type": None,
            "customer_label": None,
        }
        if extra:
            row.update(extra)
        rows_by_token[key] = row
        return

    if source not in existing["sources"]:
        existing["sources"].append(source)
    if resolution_status not in existing["resolution_statuses"]:
        existing["resolution_statuses"].append(resolution_status)
    # ignored wins visibility when either source is ignored
    if status == "ignored":
        existing["status"] = "ignored"
    existing["occurrence_count"] += occurrence_count
    existing["quantity_impact"] += quantity_impact
    existing["staging_line_count"] = existing["occurrence_count"]
    existing["staging_units"] = existing["quantity_impact"]
    merged_jobs = set(existing["affected_job_ids"]) | job_ids
    existing["affected_job_ids"] = sorted(merged_jobs)
    existing["deep_link"] = _deep_link(existing["sources"][0], merged_jobs)
    if first_seen and (not existing["first_seen"] or first_seen.isoformat() < existing["first_seen"]):
        existing["first_seen"] = first_seen.isoformat()
    if last_seen and (not existing["last_seen"] or last_seen.isoformat() > existing["last_seen"]):
        existing["last_seen"] = last_seen.isoformat()


def _deep_link(source: str, job_ids: set[int]) -> dict[str, str]:
    jid = max(job_ids) if job_ids else None
    if source == "dsi" and jid is not None:
        return {
            "href": f"/admin/imports?job={jid}&entity=product",
            "label": "DSI steward",
        }
    if source == "shipment" and jid is not None:
        return {
            "href": f"/admin/shipment-evidence?job_id={jid}&entity=product",
            "label": "Shipment steward",
        }
    if source == "cpor_claim":
        return {
            "href": "/commercial-planner/cpor-cases",
            "label": "CPOR cases",
        }
    if source == "cst" and jid is not None:
        return {
            "href": f"/admin/imports?job={jid}",
            "label": "CST steward",
        }
    if source == "pricing":
        return {
            "href": "/admin/product-master-gaps",
            "label": "Product catalogue gaps",
        }
    return {"href": "/admin/imports", "label": "Import center"}
