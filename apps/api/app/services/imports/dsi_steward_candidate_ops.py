"""Shared DSI import candidate steward operations for single-row routes and bulk workflows."""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dimensions import DimChannel, DimCustomer, DimDistributor, DimProduct, DimRegion
from app.models.ingestion import ImportJob
from app.models.import_distributor_si import (
    CustomerSourceTokenAlias,
    DistributorSourceTokenAlias,
    ImportEntityMappingCandidate,
)
from app.models.mapping import ProductAlias
from app.services.imports.distributor_sales_inventory import _norm_key
from app.services.imports.dsi_product_steward import raw_product_token_for_dsi_candidate, validate_dsi_product_resolve
from app.services.imports.tenant_mapping_scope import effective_tenant_id, tenant_scope_predicate
from app.services.imports.provisional_entity_identity import (
    find_existing_provisional_customer_by_canonical_name_async,
    find_existing_provisional_distributor_by_canonical_name_async,
    is_non_entity_customer_provisional_token,
)

# Normalized distributor tokens that look like placeholders (single-row + bulk use the same rule).
DISTRIBUTOR_PROVISIONAL_SUSPICIOUS = frozenset(
    {
        "open channel",
        "open_channel",
        "cash sale",
        "internal",
        "n/a",
        "na",
        "tbd",
        "unknown",
        "misc",
        "blank",
        "",
    }
)


class StewardOpError(Exception):
    """Validation / conflict failure surfaced as HTTP error by routes."""

    def __init__(self, detail: str, status_code: int = 400) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


_DSI_STEWARD_TERMINAL_STATUSES = frozenset({"resolved", "ignored", "waived_open_channel"})


def _is_dsi_steward_terminal_status(status: str | None) -> bool:
    return (status or "").strip() in _DSI_STEWARD_TERMINAL_STATUSES


def _merge_duplicate_review_context(cand: ImportEntityMappingCandidate, review: dict[str, Any]) -> None:
    ctx = dict(cand.context) if isinstance(cand.context, dict) else {}
    ctx["duplicate_review"] = review
    cand.context = ctx


def _first_sample_raw(candidate: ImportEntityMappingCandidate) -> str:
    samples = candidate.sample_raw_values or []
    for s in samples:
        if isinstance(s, str) and s.strip():
            return s.strip()[:512]
    if candidate.normalized_key and candidate.normalized_key != "__blank__":
        return candidate.normalized_key[:512]
    return ""


def default_display_name_provisional_customer(cand: ImportEntityMappingCandidate) -> str:
    """Account label for new dim_customer — mirrors single-row steward default (Dealer Name Group path)."""
    ctx = cand.context if isinstance(cand.context, dict) else {}
    raw = ctx.get("dealer_group_account_raw")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()[:256]
    if cand.dealer_group_token and str(cand.dealer_group_token).strip():
        return str(cand.dealer_group_token).strip()[:256]
    if cand.normalized_key and str(cand.normalized_key).strip() and cand.normalized_key != "__blank__":
        return str(cand.normalized_key).strip()[:256]
    fs = _first_sample_raw(cand)
    return (fs[:256] if fs else "Unknown customer")[:256]


def default_display_name_provisional_distributor(cand: ImportEntityMappingCandidate) -> str:
    """Display name for provisional distributor — same default as steward panel (token / sample)."""
    fs = _first_sample_raw(cand)
    if fs.strip():
        return fs.strip()[:256]
    if cand.normalized_key and cand.normalized_key != "__blank__":
        return str(cand.normalized_key).strip()[:256]
    return "Unknown distributor"


def _resolved_provisional_distributor_display_name(
    display_name_override: str | None, cand: ImportEntityMappingCandidate
) -> str:
    d = (display_name_override or "").strip()
    return d if d else default_display_name_provisional_distributor(cand)


def _source_customer_alias_raw_for_dsi_candidate(candidate: ImportEntityMappingCandidate) -> str:
    ctx = candidate.context if isinstance(candidate.context, dict) else {}
    samples = ctx.get("source_customer_name_raw_samples")
    if isinstance(samples, list):
        for s in samples:
            if isinstance(s, str) and s.strip():
                return s.strip()[:512]
    return _first_sample_raw(candidate)


def dsi_customer_alias_normalized_token(candidate: ImportEntityMappingCandidate) -> str:
    """Approved-alias lookup key for a DSI customer candidate.

    This MUST equal the candidate's resolution identity. DSI staging resolves a customer
    on the Dealer Name Group when present, falling back to the customer/dealer name column
    only when the group is blank (``effective_dsi_customer_primary_for_resolution``). The
    candidate ``normalized_key`` is built with the exact same dealer-group-primary rule
    (``_customer_candidate_identity_norm``), so it is the single source of truth for the
    alias key.

    Historically the alias was keyed on the customer-name evidence
    (``_source_customer_alias_raw_for_dsi_candidate``). When a row carried a dealer group
    that differed from the customer-name column, the resolver looked up the dealer-group
    token while the approved alias was stored under the customer-name token — so the alias
    was never found and the row stayed ``customer_unresolved`` forever, even though the
    candidate was marked ``resolved``. Keying on ``normalized_key`` fixes that at source.
    """
    nk = (candidate.normalized_key or "").strip()
    if nk and nk != "__blank__":
        return nk[:512]
    # No usable dealer-group/customer identity key — fall back to the customer-name evidence.
    return _norm_key(_source_customer_alias_raw_for_dsi_candidate(candidate))[:512]


async def preview_resolve_dsi_product(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    product_id: int,
    raw_token: str | None,
    confirm_ineligible_product: bool,
    audit_note: str | None,
) -> dict[str, Any]:
    if cand.entity_type != "product_identifier":
        return {
            "ok": False,
            "skip_reason": "wrong_entity_type",
            "detail": "Candidate is not product_identifier",
        }
    if _is_dsi_steward_terminal_status(cand.status):
        return {
            "ok": False,
            "skip_reason": "terminal_status",
            "detail": "Candidate already terminal",
        }
    prod = await db.get(DimProduct, product_id)
    if not prod:
        return {"ok": False, "skip_reason": "product_not_found", "detail": "product_id not found"}
    ctx = cand.context if isinstance(cand.context, dict) else {}
    raw = raw_product_token_for_dsi_candidate(
        sample_raw_values=cand.sample_raw_values if isinstance(cand.sample_raw_values, list) else None,
        normalized_key=cand.normalized_key or "",
        raw_override=raw_token,
    )
    if not raw.strip():
        return {"ok": False, "skip_reason": "missing_token", "detail": "Could not determine raw product token"}
    nt = _norm_key(raw)
    if not nt:
        return {"ok": False, "skip_reason": "empty_norm", "detail": "Token empty after normalization"}
    raw_val = raw.strip()[:256]
    try:
        validate_dsi_product_resolve(
            context=ctx,
            selected_product_id=product_id,
            selected_product=prod,
            confirm_ineligible_product=confirm_ineligible_product,
            audit_note=audit_note,
        )
    except ValueError as exc:
        return {"ok": False, "skip_reason": "validation", "detail": str(exc)}
    alias_tid = effective_tenant_id(getattr(prod, "tenant_id", None))
    existing = (
        await db.execute(
            select(ProductAlias).where(
                func.lower(ProductAlias.alias_value) == raw_val.lower(),
                tenant_scope_predicate(ProductAlias, alias_tid),
            )
        )
    ).scalars().first()
    would_create_alias = existing is None
    conflict = False
    if existing is not None and int(existing.product_id) != int(product_id):
        conflict = True
    return {
        "ok": not conflict,
        "skip_reason": "alias_conflict" if conflict else None,
        "detail": (
            "Token already aliased to a different product"
            if conflict
            else "Would approve ProductAlias for this token"
        ),
        "would_create_product_alias": would_create_alias,
        "raw_token_used": raw_val,
        "normalized_token": nt[:512],
        "product_id": int(product_id),
        "sku": (prod.sku or "")[:128],
    }


async def execute_resolve_dsi_product(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    product_id: int,
    raw_token: str | None,
    confirm_ineligible_product: bool,
    audit_note: str | None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    pv = await preview_resolve_dsi_product(
        db,
        cand,
        product_id=product_id,
        raw_token=raw_token,
        confirm_ineligible_product=confirm_ineligible_product,
        audit_note=audit_note,
    )
    if not pv.get("ok"):
        sr = pv.get("skip_reason")
        code = 409 if sr == "alias_conflict" else 400
        raise StewardOpError(pv.get("detail") or "preview failed", status_code=code)
    prod = await db.get(DimProduct, product_id)
    assert prod is not None
    ctx = cand.context if isinstance(cand.context, dict) else {}
    raw = raw_product_token_for_dsi_candidate(
        sample_raw_values=cand.sample_raw_values if isinstance(cand.sample_raw_values, list) else None,
        normalized_key=cand.normalized_key or "",
        raw_override=raw_token,
    )
    raw_val = raw.strip()[:256]
    nt = _norm_key(raw)
    alias_tid = effective_tenant_id(getattr(prod, "tenant_id", None))
    existing = (
        await db.execute(
            select(ProductAlias).where(
                func.lower(ProductAlias.alias_value) == raw_val.lower(),
                tenant_scope_predicate(ProductAlias, alias_tid),
            )
        )
    ).scalars().first()
    alias_row: ProductAlias
    if existing is not None:
        if int(existing.product_id) != int(product_id):
            raise StewardOpError(
                "This source token is already aliased to a different product; resolve the conflict in Product Master first.",
                status_code=409,
            )
        alias_row = existing
        # Only an approved link is a person's choice for the matcher, and a person approves it here.
        alias_row.confidence = "steward_approved"
    else:
        alias_row = ProductAlias(
            tenant_id=alias_tid,
            product_id=int(product_id),
            alias_value=raw_val,
            alias_kind="source_import_token",
            confidence="steward_approved",
        )
        db.add(alias_row)
    try:
        await db.flush()
        from app.services.imports.product_resolution_index_cache import invalidate_product_resolution_index_cache

        invalidate_product_resolution_index_cache()
        cand.status = "resolved"
        cand.suggested_entity_id = int(product_id)
        cand.match_reason = "steward_resolve_product_alias"
        ctx2 = dict(ctx)
        ctx2["steward_product_resolution"] = {
            "product_id": int(product_id),
            "product_alias_id": int(alias_row.id),
            "raw_token_used": raw_val,
            "normalized_token": nt[:512],
            "import_job_id": int(cand.import_job_id),
            "import_entity_mapping_candidate_id": int(cand.id),
            "confirm_ineligible_product": bool(confirm_ineligible_product),
            "audit_note": (audit_note or "").strip()[:2000] if confirm_ineligible_product else None,
            "idempotency_key": (idempotency_key or "").strip()[:128] or None,
        }
        cand.context = ctx2
        await db.commit()
        await db.refresh(alias_row)
    except IntegrityError:
        await db.rollback()
        raise StewardOpError(
            "Could not create product alias (duplicate or constraint violation)",
            status_code=409,
        ) from None
    return {
        "ok": True,
        "candidate_id": cand.id,
        "product_id": int(product_id),
        "product_alias_id": int(alias_row.id),
    }


async def preview_map_dsi_customer(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    customer_id: int,
    raw_token: str | None,
) -> dict[str, Any]:
    if cand.entity_type != "customer_dealer_token":
        return {"ok": False, "skip_reason": "wrong_entity_type", "detail": "Not customer_dealer_token"}
    if _is_dsi_steward_terminal_status(cand.status):
        return {"ok": False, "skip_reason": "terminal_status", "detail": "Candidate already terminal"}
    from app.services.merge_redirect import follow_customer_merge_redirect_async

    living = await follow_customer_merge_redirect_async(db, int(customer_id))
    if living is not None:
        customer_id = int(living)
    cust = await db.get(DimCustomer, customer_id)
    if not cust:
        return {"ok": False, "skip_reason": "customer_not_found", "detail": "customer_id not found"}
    raw = (raw_token or _source_customer_alias_raw_for_dsi_candidate(cand)).strip()
    if not raw:
        return {"ok": False, "skip_reason": "missing_token", "detail": "raw_token required"}
    nt = dsi_customer_alias_normalized_token(cand)
    if not nt:
        return {"ok": False, "skip_reason": "empty_norm", "detail": "raw_token empty after normalization"}
    return {
        "ok": True,
        "detail": "Would create CustomerSourceTokenAlias",
        "customer_id": customer_id,
        "customer_code": cust.code,
        "customer_name": cust.name,
        "alias_raw_preview": raw[:160],
        "alias_normalized_token": nt[:160],
    }


async def _apply_map_dsi_customer_without_commit(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    customer_id: int,
    raw_token: str | None,
) -> dict[str, Any]:
    """Map candidate to customer in the current session; caller must commit."""
    from app.services.imports.dsi_customer_alias_scope import apply_map_dsi_customer_scoped_async

    pv = await preview_map_dsi_customer(db, cand, customer_id=customer_id, raw_token=raw_token)
    if not pv.get("ok"):
        raise StewardOpError(pv.get("detail") or "preview failed", status_code=400)
    return await apply_map_dsi_customer_scoped_async(
        db,
        cand,
        customer_id=int(pv["customer_id"]),
        raw_token=raw_token,
    )


async def execute_map_dsi_customer(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    customer_id: int,
    raw_token: str | None,
) -> dict[str, Any]:
    out = await _apply_map_dsi_customer_without_commit(
        db, cand, customer_id=customer_id, raw_token=raw_token
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise StewardOpError("Could not create alias (duplicate or invalid reference)", status_code=409) from None
    return out


async def preview_map_dsi_distributor(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    distributor_id: int,
    raw_token: str | None,
) -> dict[str, Any]:
    if cand.entity_type != "distributor_token":
        return {"ok": False, "skip_reason": "wrong_entity_type", "detail": "Not distributor_token"}
    if _is_dsi_steward_terminal_status(cand.status):
        return {"ok": False, "skip_reason": "terminal_status", "detail": "Candidate already terminal"}
    from app.services.merge_redirect import follow_distributor_merge_redirect_async

    living = await follow_distributor_merge_redirect_async(db, int(distributor_id))
    if living is not None:
        distributor_id = int(living)
    dist = await db.get(DimDistributor, distributor_id)
    if not dist:
        return {"ok": False, "skip_reason": "distributor_not_found", "detail": "distributor_id not found"}
    raw = (raw_token or _first_sample_raw(cand)).strip()
    if not raw:
        return {"ok": False, "skip_reason": "missing_token", "detail": "raw_token required"}
    nt = _norm_key(raw)
    if not nt:
        return {"ok": False, "skip_reason": "empty_norm", "detail": "raw_token empty after normalization"}
    return {
        "ok": True,
        "detail": "Would create DistributorSourceTokenAlias",
        "distributor_id": distributor_id,
        "distributor_code": dist.code,
        "alias_raw_preview": raw[:160],
    }


async def execute_map_dsi_distributor(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    distributor_id: int,
    raw_token: str | None,
) -> dict[str, Any]:
    pv = await preview_map_dsi_distributor(db, cand, distributor_id=distributor_id, raw_token=raw_token)
    if not pv.get("ok"):
        raise StewardOpError(pv.get("detail") or "preview failed", status_code=400)
    raw = (raw_token or _first_sample_raw(cand)).strip()
    nt = _norm_key(raw)
    alias = DistributorSourceTokenAlias(
        distributor_id=int(pv["distributor_id"]),
        raw_token=raw[:512],
        normalized_token=nt[:512],
        source_definition_id=cand.source_definition_id,
        status="approved",
        notes=f"Mapped from import candidate {cand.id} (job {cand.import_job_id})",
        created_from_import_job_id=cand.import_job_id,
    )
    db.add(alias)
    try:
        cand.status = "resolved"
        cand.suggested_entity_id = distributor_id
        cand.match_reason = "steward_map_existing_distributor"
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise StewardOpError("Could not create distributor alias", status_code=409) from None
    return {"ok": True, "alias_id": alias.id, "distributor_id": distributor_id, "candidate_id": cand.id}


async def preview_ignore_dsi_candidate(
    cand: ImportEntityMappingCandidate,
    *,
    notes: str | None,
    reason_code: str | None = None,
) -> dict[str, Any]:
    if cand.entity_type not in {"customer_dealer_token", "distributor_token", "product_identifier"}:
        return {"ok": False, "skip_reason": "wrong_entity_type", "detail": "Unsupported entity_type for ignore"}
    if _is_dsi_steward_terminal_status(cand.status):
        return {"ok": False, "skip_reason": "terminal_status", "detail": "Candidate already terminal"}
    from app.services.imports.dsi_product_running_change import (
        DSI_IGNORE_REASON_CODES,
        build_steward_ignore_remap_context,
        infer_dsi_customer_ignore_reason_code,
        infer_dsi_ignore_reason_code,
    )

    ctx = cand.context if isinstance(cand.context, dict) else {}
    inferred = None
    if cand.entity_type == "product_identifier":
        inferred = infer_dsi_ignore_reason_code(ctx)
    elif cand.entity_type == "customer_dealer_token":
        inferred = infer_dsi_customer_ignore_reason_code(cand.normalized_key, ctx)
    rc = (reason_code or inferred or "").strip() or None
    if rc is not None and rc not in DSI_IGNORE_REASON_CODES:
        return {
            "ok": False,
            "skip_reason": "invalid_reason_code",
            "detail": f"Unsupported ignore reason_code {rc!r}",
        }
    out: dict[str, Any] = {"ok": True, "detail": "Would set status ignored", "notes": notes}
    if rc:
        out["reason_code"] = rc
        out["remap_context_keys"] = list(build_steward_ignore_remap_context(ctx).keys())
    return out


async def execute_ignore_dsi_candidate(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    notes: str | None,
    reason_code: str | None = None,
) -> dict[str, Any]:
    pv = await preview_ignore_dsi_candidate(cand, notes=notes, reason_code=reason_code)
    if not pv.get("ok"):
        raise StewardOpError(pv.get("detail") or "preview failed", status_code=400)
    from app.services.imports.dsi_product_running_change import (
        build_product_resolution_quality,
        build_steward_ignore_remap_context,
        infer_dsi_customer_ignore_reason_code,
        infer_dsi_ignore_reason_code,
    )

    cand.status = "ignored"
    ctx = dict(cand.context) if isinstance(cand.context, dict) else {}
    if notes:
        ctx["steward_ignore_notes"] = notes[:2000]
    rc = (reason_code or pv.get("reason_code") or infer_dsi_ignore_reason_code(ctx) or "").strip() or None
    if rc is None and cand.entity_type == "customer_dealer_token":
        rc = infer_dsi_customer_ignore_reason_code(cand.normalized_key, ctx)
    if rc:
        ctx["steward_ignore_reason_code"] = rc
    remap = build_steward_ignore_remap_context(ctx)
    if remap:
        ctx["steward_ignore_remap_context"] = remap
    quality = ctx.get("product_resolution_quality")
    if isinstance(quality, dict) and cand.entity_type == "product_identifier":
        ignored_rows = int(cand.row_count or 0)
        updated = build_product_resolution_quality(
            {
                "total_rows": int(quality.get("total_rows") or 0),
                "resolved_receipt_temporal": int(quality.get("resolved_receipt_temporal") or 0),
                "resolved_other": int(quality.get("resolved_other") or 0),
                "unresolved_rows": int(quality.get("unresolved_rows") or 0),
            },
            ignored_rows=ignored_rows,
        )
        ctx["product_resolution_quality"] = updated
    cand.context = ctx
    await db.commit()
    if cand.entity_type == "product_identifier" and rc:
        from app.db.session_sync import SessionLocal
        from app.services.imports.dsi_product_running_change import (
            demote_product_staging_lines_for_ignored_candidate,
        )

        with SessionLocal() as sync_db:
            demote_product_staging_lines_for_ignored_candidate(
                sync_db,
                int(cand.import_job_id),
                cand.normalized_key or "",
                rc,
            )
            sync_db.commit()
    if cand.entity_type == "customer_dealer_token" and rc:
        from app.db.session_sync import SessionLocal
        from app.services.imports.dsi_product_running_change import (
            batch_demote_steward_ignored_customer_staging_lines,
        )

        nk = str(cand.normalized_key or "").strip().lower()
        if nk:
            with SessionLocal() as sync_db:
                batch_demote_steward_ignored_customer_staging_lines(sync_db, int(cand.import_job_id), {nk: rc})
                sync_db.commit()
    return {
        "ok": True,
        "candidate_id": cand.id,
        "status": cand.status,
        "reason_code": rc,
    }


def _resolved_provisional_display_name(display_name_override: str | None, cand: ImportEntityMappingCandidate) -> str:
    d = (display_name_override or "").strip()
    return d if d else default_display_name_provisional_customer(cand)


async def generate_tmp_customer_code(db: AsyncSession) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    for _ in range(8):
        code_candidate = f"TMP-CUST-{stamp}-{secrets.token_hex(2).upper()}"
        exists = await db.execute(select(DimCustomer.id).where(DimCustomer.code == code_candidate))
        if exists.scalar_one_or_none() is None:
            return code_candidate
    raise StewardOpError(
        "Unable to generate a temporary customer code; retry.",
        status_code=503,
    )


async def generate_tmp_distributor_code(db: AsyncSession) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    for _ in range(8):
        code_candidate = f"TMP-DIST-{stamp}-{secrets.token_hex(2).upper()}"
        exists = await db.execute(select(DimDistributor.id).where(DimDistributor.code == code_candidate))
        if exists.scalar_one_or_none() is None:
            return code_candidate
    raise StewardOpError(
        "Unable to generate a temporary distributor code; retry.",
        status_code=503,
    )


async def preview_create_provisional_dsi_customer(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    display_name_override: str | None,
    region_id: int | None,
    channel_id: int | None,
    preferred_distributor_id: int | None,
    partner_tier: str | None,
    notes_summary: str | None,
) -> dict[str, Any]:
    if cand.entity_type != "customer_dealer_token":
        return {"ok": False, "skip_reason": "wrong_entity_type", "detail": "Not customer_dealer_token"}

    if cand.status == "resolved" and cand.match_reason == "steward_created_provisional_customer" and cand.suggested_entity_id:
        from app.services.merge_redirect import follow_customer_merge_redirect_async

        living = await follow_customer_merge_redirect_async(db, int(cand.suggested_entity_id))
        cust = await db.get(DimCustomer, int(living or cand.suggested_entity_id))
        if cust:
            ar = (
                await db.execute(
                    select(CustomerSourceTokenAlias).where(
                        CustomerSourceTokenAlias.import_entity_mapping_candidate_id == cand.id
                    )
                )
            ).scalars().first()
            return {
                "ok": True,
                "idempotent_noop": True,
                "detail": "Already resolved with provisional customer",
                "proposed_display_name": cust.name[:256],
                "customer_id": cust.id,
                "customer_code": cust.code,
                "source_customer_alias_raw_preview": ((ar.raw_token if ar else "")[:160]),
                "source_customer_alias_evidence": _source_customer_alias_raw_for_dsi_candidate(cand)[:512],
                "dealer_group_token": cand.dealer_group_token,
                "partner_tier": (cust.partner_tier or "")[:32],
                "region_id": cust.region_id,
                "channel_id": cust.channel_id,
            }

    if _is_dsi_steward_terminal_status(cand.status):
        return {"ok": False, "skip_reason": "terminal_status", "detail": "Candidate already terminal"}

    proposal = _resolved_provisional_display_name(display_name_override, cand)
    raw_preview = _source_customer_alias_raw_for_dsi_candidate(cand)
    if is_non_entity_customer_provisional_token(raw_token=raw_preview, display_name=proposal):
        return {
            "ok": False,
            "skip_reason": "non_entity_customer_token",
            "detail": (
                "Token or display name looks like policy/note text (not a dealer/customer entity); "
                "ignore or map to an existing customer instead of creating a provisional."
            ),
        }

    region: DimRegion | None = None
    channel: DimChannel | None = None
    if region_id is not None:
        region = await db.get(DimRegion, region_id)
        if not region:
            return {"ok": False, "skip_reason": "invalid_region", "detail": "Invalid region_id"}
    if channel_id is not None:
        channel = await db.get(DimChannel, channel_id)
        if not channel:
            return {"ok": False, "skip_reason": "invalid_channel", "detail": "Invalid channel_id"}
    if preferred_distributor_id is not None:
        pref = await db.get(DimDistributor, preferred_distributor_id)
        if not pref:
            return {"ok": False, "skip_reason": "invalid_preferred_distributor", "detail": "Invalid preferred_distributor_id"}

    tier = (partner_tier or "unmanaged").strip().lower()
    if tier not in {"strategic", "tier_1", "tier_2", "tier_3", "core", "long_tail", "unmanaged"}:
        return {"ok": False, "skip_reason": "invalid_tier", "detail": "Invalid partner_tier"}

    proposal = _resolved_provisional_display_name(display_name_override, cand)
    raw_evidence = _source_customer_alias_raw_for_dsi_candidate(cand)
    if not raw_evidence.strip():
        return {"ok": False, "skip_reason": "missing_alias_evidence", "detail": "Candidate has no usable source customer alias evidence"}

    return {
        "ok": True,
        "detail": "Would create unverified dim_customer and CustomerSourceTokenAlias",
        "proposed_display_name": proposal[:256],
        "source_customer_alias_raw_preview": raw_evidence[:160],
        "source_customer_alias_evidence": raw_evidence[:512],
        "dealer_group_token": cand.dealer_group_token,
        "region_id": region_id,
        "region_code": (region.code or "")[:64] if region else None,
        "channel_id": channel_id,
        "channel_code": (channel.code or "")[:64] if channel else None,
        "preferred_distributor_id": preferred_distributor_id,
        "partner_tier": tier,
        "notes_summary_preview": ((notes_summary or "").strip()[:512]) if notes_summary else None,
    }


async def execute_create_provisional_dsi_customer(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    display_name_override: str | None,
    region_id: int | None,
    channel_id: int | None,
    preferred_distributor_id: int | None,
    partner_tier: str | None,
    notes_summary: str | None,
) -> dict[str, Any]:
    if cand.status == "resolved" and cand.match_reason == "steward_created_provisional_customer" and cand.suggested_entity_id:
        from app.services.merge_redirect import follow_customer_merge_redirect_async

        living = await follow_customer_merge_redirect_async(db, int(cand.suggested_entity_id))
        cust = await db.get(DimCustomer, int(living or cand.suggested_entity_id))
        if cust:
            alias_row = (
                await db.execute(
                    select(CustomerSourceTokenAlias).where(
                        CustomerSourceTokenAlias.import_entity_mapping_candidate_id == cand.id
                    )
                )
            ).scalars().first()
            return {
                "ok": True,
                "idempotent": True,
                "candidate_id": cand.id,
                "customer_id": cust.id,
                "customer_code": cust.code,
                "alias_id": int(alias_row.id) if alias_row else None,
            }

    pv = await preview_create_provisional_dsi_customer(
        db,
        cand,
        display_name_override=display_name_override,
        region_id=region_id,
        channel_id=channel_id,
        preferred_distributor_id=preferred_distributor_id,
        partner_tier=partner_tier,
        notes_summary=notes_summary,
    )
    if not pv.get("ok"):
        raise StewardOpError(pv.get("detail") or "preview failed", status_code=400)

    if region_id is not None:
        region = await db.get(DimRegion, region_id)
        if not region:
            raise StewardOpError("Invalid region_id", status_code=400)
    if channel_id is not None:
        channel = await db.get(DimChannel, channel_id)
        if not channel:
            raise StewardOpError("Invalid channel_id", status_code=400)
    if preferred_distributor_id is not None:
        pref = await db.get(DimDistributor, preferred_distributor_id)
        if not pref:
            raise StewardOpError("Invalid preferred_distributor_id", status_code=400)

    tier = (partner_tier or "unmanaged").strip().lower()
    proposal = _resolved_provisional_display_name(display_name_override, cand)
    notes = (notes_summary or "").strip() or None
    base_note = f"Provisional customer created from DSI import candidate {cand.id} (job {cand.import_job_id})."
    merged_notes = f"{base_note} {notes}" if notes else base_note

    existing = await find_existing_provisional_customer_by_canonical_name_async(db, proposal)
    if existing is not None:
        row = existing
        reused_provisional = True
    else:
        code = await generate_tmp_customer_code(db)
        row = DimCustomer(
            code=code,
            name=proposal.strip()[:256],
            customer_status="unverified",
            partner_tier=tier,
            notes_summary=merged_notes[:512],
            region_id=region_id,
            channel_id=channel_id,
            preferred_distributor_id=preferred_distributor_id,
        )
        db.add(row)
        await db.flush()
        reused_provisional = False
    raw = _source_customer_alias_raw_for_dsi_candidate(cand)
    nt = dsi_customer_alias_normalized_token(cand)
    alias = CustomerSourceTokenAlias(
        customer_id=row.id,
        raw_token=raw[:512],
        normalized_token=nt[:512],
        source_definition_id=cand.source_definition_id,
        distributor_id=None,
        dealer_group_token=cand.dealer_group_token,
        status="approved",
        notes=f"Alias from provisional customer create (candidate {cand.id})",
        created_from_import_job_id=cand.import_job_id,
        import_entity_mapping_candidate_id=cand.id,
    )
    db.add(alias)
    try:
        cand.status = "resolved"
        cand.suggested_entity_id = row.id
        cand.match_reason = "steward_created_provisional_customer"
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise StewardOpError("Could not create customer or alias", status_code=409) from None

    return {
        "ok": True,
        "customer_id": row.id,
        "customer_code": row.code,
        "alias_id": alias.id,
        "candidate_id": cand.id,
        "reused_provisional": reused_provisional,
    }


async def preview_create_provisional_dsi_distributor(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    display_name_override: str | None,
    distributor_code_override: str | None,
    confirm_for_suspicious_token: bool,
) -> dict[str, Any]:
    if cand.entity_type != "distributor_token":
        return {"ok": False, "skip_reason": "wrong_entity_type", "detail": "Not distributor_token"}

    if cand.status == "resolved" and cand.match_reason == "steward_created_provisional_distributor" and cand.suggested_entity_id:
        dist = await db.get(DimDistributor, int(cand.suggested_entity_id))
        if dist:
            ar = (
                await db.execute(
                    select(DistributorSourceTokenAlias)
                    .where(
                        DistributorSourceTokenAlias.distributor_id == dist.id,
                        DistributorSourceTokenAlias.created_from_import_job_id == cand.import_job_id,
                    )
                    .order_by(DistributorSourceTokenAlias.id)
                )
            ).scalars().first()
            # Fallback: any alias for this job tied to candidate via notes is brittle; prefer distributor match.
            return {
                "ok": True,
                "idempotent_noop": True,
                "detail": "Already resolved with provisional distributor",
                "proposed_display_name": dist.name[:256],
                "distributor_id": dist.id,
                "distributor_code": dist.code,
                "alias_raw_preview": ((ar.raw_token if ar else "")[:160]),
            }

    if _is_dsi_steward_terminal_status(cand.status):
        return {"ok": False, "skip_reason": "terminal_status", "detail": "Candidate already terminal"}

    nt_check = _norm_key(_first_sample_raw(cand) or cand.normalized_key or "")
    suspicious = nt_check in DISTRIBUTOR_PROVISIONAL_SUSPICIOUS
    if suspicious and not confirm_for_suspicious_token:
        return {
            "ok": False,
            "skip_reason": "suspicious_token_requires_confirm",
            "detail": "Token looks like a placeholder or internal label; confirm_for_suspicious_token=true to create",
            "suspicious_token": True,
            "proposed_display_name": _resolved_provisional_distributor_display_name(display_name_override, cand),
        }

    raw = _first_sample_raw(cand)
    if not raw.strip():
        return {"ok": False, "skip_reason": "missing_token", "detail": "Candidate has no usable raw token sample"}

    proposal = _resolved_provisional_distributor_display_name(display_name_override, cand)
    code_preview = (distributor_code_override or "").strip()[:32] or "(auto-generated TMP-DIST-…)"

    return {
        "ok": True,
        "detail": "Would create dim_distributor and DistributorSourceTokenAlias",
        "proposed_display_name": proposal[:256],
        "distributor_code_preview": code_preview,
        "alias_raw_preview": raw[:160],
        "normalized_token_preview": _norm_key(raw)[:512],
        "suspicious_token": suspicious,
    }


async def execute_create_provisional_dsi_distributor(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    display_name_override: str | None,
    distributor_code_override: str | None,
    confirm_for_suspicious_token: bool,
) -> dict[str, Any]:
    if cand.status == "resolved" and cand.match_reason == "steward_created_provisional_distributor" and cand.suggested_entity_id:
        dist = await db.get(DimDistributor, int(cand.suggested_entity_id))
        if dist:
            alias_row = (
                await db.execute(
                    select(DistributorSourceTokenAlias)
                    .where(
                        DistributorSourceTokenAlias.distributor_id == dist.id,
                        DistributorSourceTokenAlias.created_from_import_job_id == cand.import_job_id,
                    )
                    .order_by(DistributorSourceTokenAlias.id)
                )
            ).scalars().first()
            return {
                "ok": True,
                "idempotent": True,
                "candidate_id": cand.id,
                "distributor_id": dist.id,
                "distributor_code": dist.code,
                "alias_id": int(alias_row.id) if alias_row else None,
            }

    pv = await preview_create_provisional_dsi_distributor(
        db,
        cand,
        display_name_override=display_name_override,
        distributor_code_override=distributor_code_override,
        confirm_for_suspicious_token=confirm_for_suspicious_token,
    )
    if not pv.get("ok"):
        raise StewardOpError(pv.get("detail") or "preview failed", status_code=400)

    nt_check = _norm_key(_first_sample_raw(cand) or cand.normalized_key or "")
    if nt_check in DISTRIBUTOR_PROVISIONAL_SUSPICIOUS and not confirm_for_suspicious_token:
        raise StewardOpError(
            "Token looks like a placeholder or internal label; set confirm_for_suspicious_token=true to create a provisional distributor anyway.",
            status_code=400,
        )

    proposal = _resolved_provisional_distributor_display_name(display_name_override, cand)
    existing_dist = await find_existing_provisional_distributor_by_canonical_name_async(db, proposal)
    if existing_dist is not None:
        row = existing_dist
        reused_provisional = True
    else:
        code = (distributor_code_override or "").strip() or await generate_tmp_distributor_code(db)
        dup_code = await db.execute(select(DimDistributor.id).where(DimDistributor.code == code))
        if dup_code.scalar_one_or_none() is not None:
            raise StewardOpError(
                "distributor_code already exists; omit distributor_code to auto-generate",
                status_code=409,
            )
        row = DimDistributor(code=code[:32], name=proposal.strip()[:256])
        db.add(row)
        await db.flush()
        reused_provisional = False
    raw = _first_sample_raw(cand)
    nt = _norm_key(raw)
    alias = DistributorSourceTokenAlias(
        distributor_id=row.id,
        raw_token=raw[:512],
        normalized_token=nt[:512],
        source_definition_id=cand.source_definition_id,
        status="approved",
        notes=f"Provisional distributor from candidate {cand.id} (job {cand.import_job_id})",
        created_from_import_job_id=cand.import_job_id,
    )
    db.add(alias)
    try:
        cand.status = "resolved"
        cand.suggested_entity_id = row.id
        cand.match_reason = "steward_created_provisional_distributor"
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise StewardOpError("Could not create distributor or alias", status_code=409) from None

    return {
        "ok": True,
        "distributor_id": row.id,
        "distributor_code": row.code,
        "alias_id": alias.id,
        "candidate_id": cand.id,
        "reused_provisional": reused_provisional,
    }


async def _get_dsi_customer_peer_candidate(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    peer_normalized_key: str,
) -> ImportEntityMappingCandidate | None:
    nk = (peer_normalized_key or "").strip()[:512]
    if not nk:
        return None
    return await db.scalar(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.import_job_id == cand.import_job_id,
            ImportEntityMappingCandidate.entity_type == "customer_dealer_token",
            ImportEntityMappingCandidate.normalized_key == nk,
        )
    )


async def execute_acknowledge_dsi_duplicate_different_entity(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    peer_normalized_key: str,
    audit_note: str | None,
) -> dict[str, Any]:
    if cand.entity_type != "customer_dealer_token":
        raise StewardOpError("Not customer_dealer_token", status_code=400)
    if _is_dsi_steward_terminal_status(cand.status):
        raise StewardOpError("Candidate already terminal", status_code=400)
    from app.services.imports.dsi_customer_intelligence import (
        build_duplicate_review_record,
        dsi_candidate_duplicate_review_unresolved,
        similarity_score_for_duplicate_peer,
    )

    if not dsi_candidate_duplicate_review_unresolved(cand):
        raise StewardOpError("Duplicate review already recorded for this candidate", status_code=400)
    peer = await _get_dsi_customer_peer_candidate(db, cand, peer_normalized_key)
    if peer is None:
        raise StewardOpError("Peer candidate not found for this import job", status_code=404)
    ctx = cand.context if isinstance(cand.context, dict) else {}
    score = similarity_score_for_duplicate_peer(ctx, peer_normalized_key)
    review = build_duplicate_review_record(
        decision="different_entity",
        paired_normalized_key=peer.normalized_key,
        similarity_score=score,
        audit_note=audit_note,
        hints_snapshot=ctx.get("possible_duplicate_of") if isinstance(ctx.get("possible_duplicate_of"), list) else [],
    )
    _merge_duplicate_review_context(cand, review)
    cand.status = "acknowledged_unique"
    cand.match_reason = "steward_acknowledged_unique_duplicate"
    await db.commit()
    return {
        "ok": True,
        "candidate_id": cand.id,
        "status": "acknowledged_unique",
        "peer_candidate_id": peer.id,
        "duplicate_review": review,
    }


def _optional_suggested_entity_id(value: int | None) -> int | None:
    if value is None:
        return None
    try:
        iv = int(value)
    except (TypeError, ValueError):
        return None
    return iv if iv >= 1 else None


def resolve_duplicate_same_entity_customer_id(
    *,
    customer_id: int | None,
    primary_suggested_entity_id: int | None,
    peer_suggested_entity_id: int | None,
    plan_suggested_target_id: int | None = None,
) -> tuple[int, bool]:
    """
    Resolve target dim_customer for same-entity duplicate review.

    Returns (customer_id, needs_provisional_create).
    Raises StewardOpError 409 when both suggestions differ.
    """
    explicit = _optional_suggested_entity_id(customer_id)
    if explicit is not None:
        return explicit, False

    primary_sug = _optional_suggested_entity_id(primary_suggested_entity_id)
    peer_sug = _optional_suggested_entity_id(peer_suggested_entity_id)

    if primary_sug is not None and peer_sug is not None and primary_sug != peer_sug:
        raise StewardOpError(
            "Conflicting customer suggestions on primary and peer candidates — resolve each separately.",
            status_code=409,
        )
    if primary_sug is not None:
        return primary_sug, False
    if peer_sug is not None:
        return peer_sug, False
    plan_sug = _optional_suggested_entity_id(plan_suggested_target_id)
    if plan_sug is not None:
        return plan_sug, False
    return 0, True


async def _derive_provisional_geo_for_same_entity(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
) -> tuple[int | None, int | None]:
    from app.services.imports.dsi_resolution_plan import derive_effective_provisional_customer_geo_sync

    def _geo(sess: Any) -> dict[str, Any]:
        jid = cand.import_job_id
        job = sess.get(ImportJob, int(jid)) if jid is not None else None
        return derive_effective_provisional_customer_geo_sync(
            sess,
            cand,
            default_region_id=None,
            default_channel_id=None,
            import_job=job,
        )

    g = await db.run_sync(_geo)
    if bool(g.get("provisional_region_conflict")):
        raise StewardOpError(
            str(g.get("source_region_resolution_message") or "Conflicting region evidence on primary token."),
            status_code=400,
        )
    if bool(g.get("provisional_channel_conflict")):
        raise StewardOpError(
            str(g.get("source_channel_resolution_message") or "Conflicting channel evidence on primary token."),
            status_code=400,
        )
    er = g.get("effective_region_id")
    ec = g.get("effective_channel_id")
    region_id = int(er) if er is not None else None
    channel_id = int(ec) if ec is not None else None
    return region_id, channel_id


async def _create_provisional_dim_customer_for_same_entity(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    display_name_override: str | None = None,
) -> int:
    """Create unverified dim_customer from primary token evidence; does not resolve the candidate."""
    pv = await preview_create_provisional_dsi_customer(
        db,
        cand,
        display_name_override=display_name_override,
        region_id=None,
        channel_id=None,
        preferred_distributor_id=None,
        partner_tier=None,
        notes_summary=None,
    )
    if not pv.get("ok"):
        raise StewardOpError(pv.get("detail") or "preview failed", status_code=400)

    region_id, channel_id = await _derive_provisional_geo_for_same_entity(db, cand)
    tier = "unmanaged"
    proposal = _resolved_provisional_display_name(display_name_override, cand)
    base_note = (
        f"Provisional customer created for same-entity duplicate review "
        f"(candidate {cand.id}, job {cand.import_job_id})."
    )
    code = await generate_tmp_customer_code(db)
    row = DimCustomer(
        code=code,
        name=proposal.strip()[:256],
        customer_status="unverified",
        partner_tier=tier,
        notes_summary=base_note[:512],
        region_id=region_id,
        channel_id=channel_id,
        preferred_distributor_id=None,
    )
    db.add(row)
    await db.flush()
    return int(row.id)


async def execute_dsi_duplicate_same_entity(
    db: AsyncSession,
    cand: ImportEntityMappingCandidate,
    *,
    peer_normalized_key: str,
    customer_id: int | None,
    display_name: str | None = None,
    plan_suggested_target_id: int | None = None,
    raw_token: str | None,
    audit_note: str | None,
) -> dict[str, Any]:
    if cand.entity_type != "customer_dealer_token":
        raise StewardOpError("Not customer_dealer_token", status_code=400)
    if _is_dsi_steward_terminal_status(cand.status):
        raise StewardOpError("Candidate already terminal", status_code=400)
    from app.services.imports.dsi_customer_intelligence import (
        build_duplicate_review_record,
        dsi_candidate_duplicate_review_unresolved,
        duplicate_review_decision,
        similarity_score_for_duplicate_peer,
    )

    if duplicate_review_decision(cand.context if isinstance(cand.context, dict) else {}):
        raise StewardOpError("Duplicate review already recorded for this candidate", status_code=400)
    if not dsi_candidate_duplicate_review_unresolved(cand):
        raise StewardOpError("No unresolved duplicate hints on this candidate", status_code=400)
    peer = await _get_dsi_customer_peer_candidate(db, cand, peer_normalized_key)
    if peer is None:
        raise StewardOpError("Peer candidate not found for this import job", status_code=404)
    if peer.id == cand.id:
        raise StewardOpError(
            "peer_normalized_key must differ from this candidate",
            status_code=400,
        )

    display_override = (display_name or "").strip() or None
    explicit_customer = _optional_suggested_entity_id(customer_id)

    if explicit_customer is not None:
        target_id, needs_provisional = explicit_customer, False
    elif display_override is not None:
        target_id, needs_provisional = 0, True
    else:
        target_id, needs_provisional = resolve_duplicate_same_entity_customer_id(
            customer_id=None,
            primary_suggested_entity_id=cand.suggested_entity_id,
            peer_suggested_entity_id=peer.suggested_entity_id,
            plan_suggested_target_id=plan_suggested_target_id,
        )
    created_provisional: dict[str, Any] | None = None

    try:
        if needs_provisional:
            new_cid = await _create_provisional_dim_customer_for_same_entity(
                db, cand, display_name_override=display_override
            )
            target_id = new_cid
            created_provisional = {"customer_id": new_cid}
            if display_override is not None:
                created_provisional["display_name"] = display_override

        primary_out = await _apply_map_dsi_customer_without_commit(
            db, cand, customer_id=target_id, raw_token=raw_token
        )
        peer_out: dict[str, Any] | None = None
        if not _is_dsi_steward_terminal_status(peer.status):
            peer_out = await _apply_map_dsi_customer_without_commit(
                db, peer, customer_id=target_id, raw_token=None
            )

        ctx_p = cand.context if isinstance(cand.context, dict) else {}
        peer_nk = (peer.normalized_key or "").strip()
        primary_nk = (cand.normalized_key or "").strip()
        score = similarity_score_for_duplicate_peer(ctx_p, peer_nk)
        hints = ctx_p.get("possible_duplicate_of") if isinstance(ctx_p.get("possible_duplicate_of"), list) else []
        review_primary = build_duplicate_review_record(
            decision="same_entity",
            paired_normalized_key=peer_nk,
            similarity_score=score,
            customer_id=target_id,
            audit_note=audit_note,
            hints_snapshot=hints,
        )
        peer_ctx = peer.context if isinstance(peer.context, dict) else {}
        review_peer = build_duplicate_review_record(
            decision="same_entity",
            paired_normalized_key=primary_nk,
            similarity_score=score,
            customer_id=target_id,
            audit_note=audit_note,
            hints_snapshot=peer_ctx.get("possible_duplicate_of")
            if isinstance(peer_ctx.get("possible_duplicate_of"), list)
            else [],
        )
        _merge_duplicate_review_context(cand, review_primary)
        _merge_duplicate_review_context(peer, review_peer)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise StewardOpError("Could not complete same-entity mapping (duplicate or invalid reference)", status_code=409) from None
    except Exception:
        await db.rollback()
        raise

    return {
        "ok": True,
        "candidate_id": cand.id,
        "peer_candidate_id": peer.id,
        "customer_id": target_id,
        "created_provisional": created_provisional,
        "primary_map": primary_out,
        "peer_map": peer_out,
        "duplicate_review": review_primary,
    }


async def execute_dsi_duplicate_cluster_same_entity(
    db: AsyncSession,
    import_job_id: int,
    *,
    normalized_keys: list[str],
    customer_id: int | None,
    display_name: str | None,
    plan_suggested_target_id: int | None,
    audit_note: str | None,
) -> dict[str, Any]:
    """Map every token in a steward-confirmed cluster to one ``dim_customer`` in one transaction."""
    keys = sorted({(k or "").strip() for k in normalized_keys if (k or "").strip()})
    if len(keys) < 2:
        raise StewardOpError("At least two normalized_keys required for cluster same-entity", status_code=400)

    cands = list(
        await db.scalars(
            select(ImportEntityMappingCandidate).where(
                ImportEntityMappingCandidate.import_job_id == int(import_job_id),
                ImportEntityMappingCandidate.entity_type == "customer_dealer_token",
                ImportEntityMappingCandidate.normalized_key.in_(keys),
            )
        )
    )
    found = {(c.normalized_key or "").strip() for c in cands}
    missing = [k for k in keys if k not in found]
    if missing:
        raise StewardOpError(
            f"Token(s) not found on import job: {', '.join(missing[:8])}",
            status_code=404,
        )

    active = [c for c in cands if not _is_dsi_steward_terminal_status(c.status)]
    if not active:
        raise StewardOpError("All cluster tokens are already in a terminal steward state", status_code=400)

    leader = min(active, key=lambda c: (c.normalized_key or "").strip())
    leader_nk = (leader.normalized_key or "").strip()

    display_override = (display_name or "").strip() or None
    explicit_customer = _optional_suggested_entity_id(customer_id)

    suggestions: list[int] = []
    for c in active:
        sid = _optional_suggested_entity_id(c.suggested_entity_id)
        if sid is not None:
            suggestions.append(sid)
    unique_sug = list(dict.fromkeys(suggestions))
    if len(unique_sug) > 1:
        raise StewardOpError(
            "Conflicting customer suggestions across cluster tokens — resolve individually first.",
            status_code=409,
        )

    if explicit_customer is not None:
        target_id, needs_provisional = explicit_customer, False
    elif display_override is not None:
        target_id, needs_provisional = 0, True
    else:
        target_id, needs_provisional = resolve_duplicate_same_entity_customer_id(
            customer_id=None,
            primary_suggested_entity_id=leader.suggested_entity_id,
            peer_suggested_entity_id=unique_sug[0] if unique_sug else None,
            plan_suggested_target_id=plan_suggested_target_id,
        )

    from app.services.imports.dsi_customer_intelligence import build_duplicate_review_record

    created_provisional: dict[str, Any] | None = None
    maps: list[dict[str, Any]] = []
    try:
        if needs_provisional:
            new_cid = await _create_provisional_dim_customer_for_same_entity(
                db, leader, display_name_override=display_override
            )
            target_id = new_cid
            created_provisional = {"customer_id": new_cid}
            if display_override is not None:
                created_provisional["display_name"] = display_override

        for cand in active:
            raw = None
            if cand.id == leader.id:
                raw = None
            out = await _apply_map_dsi_customer_without_commit(
                db, cand, customer_id=target_id, raw_token=raw
            )
            maps.append({"candidate_id": cand.id, "normalized_key": cand.normalized_key, "map": out})

        for cand in active:
            ctx = cand.context if isinstance(cand.context, dict) else {}
            hints = ctx.get("possible_duplicate_of") if isinstance(ctx.get("possible_duplicate_of"), list) else []
            review = build_duplicate_review_record(
                decision="same_entity",
                paired_normalized_key=leader_nk,
                similarity_score=None,
                customer_id=target_id,
                audit_note=audit_note,
                hints_snapshot=hints,
            )
            _merge_duplicate_review_context(cand, review)

        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise StewardOpError(
            "Could not complete cluster same-entity mapping (duplicate or invalid reference)",
            status_code=409,
        ) from None
    except Exception:
        await db.rollback()
        raise

    return {
        "ok": True,
        "import_job_id": int(import_job_id),
        "leader_normalized_key": leader_nk,
        "customer_id": target_id,
        "mapped_count": len(active),
        "normalized_keys": keys,
        "created_provisional": created_provisional,
        "maps": maps,
    }

