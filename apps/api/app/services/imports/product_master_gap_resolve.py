"""BACKLOG-072 — catalogue-gap scan / preview / confirm-apply (no schema).

Tier matching: ``resolve_product_id_single_match`` + steward/exact alias only (no fuzzy).
Repoint: shipment evidence (+ fact resolution FKs) + DSI staging + CPOR claims + CST staging.
DSI facts: FLAG only — ``source_key`` includes product_id (STOP until designed).
Observations are append-only — never mutated here.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from sqlalchemy import bindparam, case, func, null, select, true, update
from sqlalchemy.orm import Session

from app.models.dimensions import DimProduct
from app.models.cpor import CporClaimEvidenceLine
from app.models.import_distributor_si import ImportDistributorSiStagingLine, ImportEntityMappingCandidate
from app.models.mapping import ProductAlias
from app.models.shipment_evidence import ShipmentEvidenceLine
from app.services.imports.distributor_sales_inventory import _product_token_key
from app.services.imports.product_identifier_keys import is_restricted_circulation_barcode
from app.services.imports.shipment_evidence_rows import (
    EvidenceRow,
    latest_observation_lateral,
    load_evidence_rows,
)
from app.services.imports.product_resolution_index_cache import (
    get_product_resolution_index,
    invalidate_product_resolution_index_cache,
)
from app.services.imports.product_resolution_standard import resolve_product_id_single_match
from app.services.imports.tenant_mapping_scope import effective_tenant_id, tenant_scope_predicate
from app.utils.json_safe import to_jsonable

_SHIPMENT_UNRESOLVED = frozenset({"no_match", "inactive_only", "ambiguous", "no_identifier"})
ProgressCb = Callable[[dict[str, Any]], None] | None


def _norm_token(raw: str | None) -> str:
    """Worklist-aligned display/compare key (upper, collapsed whitespace)."""
    if not raw:
        return ""
    return re.sub(r"\s+", " ", str(raw).strip().upper())


def match_token_to_product(
    session: Session,
    token: str,
    *,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Exact-tier match only. Never auto-creates dim_product."""
    display = _norm_token(token)
    key = _product_token_key(token)
    if not key:
        return {"token": display or (token or ""), "matched": False, "reason": "blank_token"}

    idx = get_product_resolution_index(session, tenant_id=tenant_id)

    steward = idx.steward_alias_by_key.get(key)
    if steward is not None:
        return {
            "token": display,
            "matched": True,
            "product_id": int(steward),
            "match_tier": "steward_alias",
        }

    alias_ids = idx.alias_value_to_ids.get(key) or ()
    if len(alias_ids) == 1:
        return {
            "token": display,
            "matched": True,
            "product_id": int(alias_ids[0]),
            "match_tier": "alias",
        }
    if len(alias_ids) > 1:
        return {"token": display, "matched": False, "reason": "ambiguous_alias"}

    pid = resolve_product_id_single_match(idx, token)
    if pid is None:
        return {"token": display, "matched": False, "reason": "no_tier_match"}
    return {
        "token": display,
        "matched": True,
        "product_id": int(pid),
        "match_tier": "pm_tier",
    }


def _catalogue_match_token(raw: str | None) -> str:
    """Token the catalogue matcher sees.

    A variable-customer sell-through key is ``sha256(customer):token``. The hash stays on the
    candidate; the product match uses the readable token after the colon.
    """
    norm = _norm_token(raw)
    head, sep, tail = norm.partition(":")
    if sep and len(head) == 64 and all(c in "0123456789ABCDEF" for c in head) and tail:
        return tail
    return norm


def _zero_counts() -> dict[str, int]:
    return {"shipment": 0, "dsi_staging": 0, "cpor_claim": 0, "cst_staging": 0, "dsi_facts": 0}


def preview_gap_resolve(
    session: Session,
    tokens: list[str],
    candidate_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Read-only: match + affected counts by source. No writes.

    Each source is read once per call (not once per token) and tallied by key in Python. The
    item keeps the caller's token (including a scoped sell-through key). The catalogue match
    uses the readable token. Sell-through and DSI counts are lines the apply would update,
    not candidate rows. ``candidate_ids`` rechecks those rows and does not trust a preview body.
    """
    if candidate_ids:
        return _preview_candidate_ids(session, candidate_ids)
    matches: list[dict[str, Any]] = []
    keys: list[str] = []
    for raw in tokens:
        ident = _norm_token(raw)
        matched = match_token_to_product(session, _catalogue_match_token(raw) or raw)
        if ident:
            matched = {**matched, "token": ident}
        matches.append(matched)
        keys.append(str(matched.get("token") or ident))
    wanted = set(keys)
    ship: _Tally = {}
    dsi: _Tally = {}
    claims: _Tally = {}
    cst: _Tally = {}
    if wanted:
        ship = _shipment_counts_by_key(session, wanted)
        dsi = _dsi_staging_counts_by_key(session, wanted)
        claims = _cpor_claim_counts_by_key(session, wanted)
        cst = _cst_staging_counts_by_key(session, wanted)
    items: list[dict[str, Any]] = []
    for m, tok in zip(matches, keys, strict=True):
        ship_n, ship_jobs = ship.get(tok, _NO_HITS)
        dsi_n, dsi_jobs = dsi.get(tok, _NO_HITS)
        claim_n, claim_jobs = claims.get(tok, _NO_HITS)
        cst_n, cst_jobs = cst.get(tok, _NO_HITS)
        flags: list[str] = []
        flag_detail: str | None = None
        if dsi_n > 0:
            flags.append("dsi_facts_repoint_deferred")
            flag_detail = (
                "DSI fact source_key includes product_id — staging-only repoint this unit; "
                "leftovers remain FLAG not BLOCK"
            )
        items.append(
            {
                **m,
                "counts": {
                    "shipment": ship_n,
                    "dsi_staging": dsi_n,
                    "cpor_claim": claim_n,
                    "cst_staging": cst_n,
                    "dsi_facts": 0,
                },
                "flags": flags,
                "flag_detail": flag_detail,
                "affected_job_ids": sorted(ship_jobs | dsi_jobs | claim_jobs | cst_jobs),
            }
        )
    return {
        "items": items,
        "matched_count": sum(1 for i in items if i.get("matched")),
        "unmatched_count": sum(1 for i in items if not i.get("matched")),
        "data_unavailable": False,
    }


def _preview_candidate_ids(session: Session, candidate_ids: list[int]) -> dict[str, Any]:
    """One item per candidate, matched from the current row, counted by the apply line test."""
    from app.services.imports.cst_mapping_candidates import CST_PRODUCT_ENTITY, cst_gap_actionable

    rows = session.scalars(
        select(ImportEntityMappingCandidate).where(ImportEntityMappingCandidate.id.in_(tuple(candidate_ids)))
    ).all()
    by_id = {int(c.id): c for c in rows}
    dsi_lines = _dsi_open_lines_by_job_token(session)
    items: list[dict[str, Any]] = []
    for raw_id in candidate_ids:
        cand = by_id.get(int(raw_id))
        if cand is None:
            items.append({
                "token": "",
                "candidate_id": int(raw_id),
                "matched": False,
                "reason": "candidate_not_found",
                "counts": _zero_counts(),
                "flags": [],
                "flag_detail": None,
                "affected_job_ids": [],
            })
            continue
        source = (
            "cst" if cand.entity_type == CST_PRODUCT_ENTITY
            else "dsi" if cand.entity_type == "product_identifier"
            else "other"
        )
        ident = _norm_token(cand.normalized_key)
        actionable = (
            cst_gap_actionable(cand.status, cand.context if isinstance(cand.context, dict) else None)
            if source == "cst"
            else cand.status in ("needs_review", "ignored")
        )
        if source == "other" or not actionable:
            items.append({
                "token": ident,
                "candidate_id": int(cand.id),
                "source": source,
                "matched": False,
                "reason": "not_actionable",
                "counts": _zero_counts(),
                "flags": [],
                "flag_detail": None,
                "affected_job_ids": [],
            })
            continue
        matched = match_token_to_product(session, _catalogue_match_token(cand.normalized_key) or ident)
        matched = {**matched, "token": ident, "candidate_id": int(cand.id), "source": source}
        counts = _zero_counts()
        jobs: set[int] = set()
        if source == "cst":
            from app.services.imports.cst_mapping_candidates import _open_line_ids_for_resolved_candidate

            n = len(_open_line_ids_for_resolved_candidate(session, cand))
            counts["cst_staging"] = n
        else:
            job_id = int(cand.import_job_id) if cand.import_job_id is not None else None
            n = dsi_lines.get((job_id, ident), 0) if job_id is not None else 0
            counts["dsi_staging"] = n
        if n and cand.import_job_id is not None:
            jobs.add(int(cand.import_job_id))
        flags: list[str] = []
        flag_detail = None
        if counts["dsi_staging"] > 0:
            flags.append("dsi_facts_repoint_deferred")
            flag_detail = (
                "DSI fact source_key includes product_id — staging-only repoint this unit; "
                "leftovers remain FLAG not BLOCK"
            )
        items.append({
            **matched,
            "counts": counts,
            "flags": flags,
            "flag_detail": flag_detail,
            "affected_job_ids": sorted(jobs),
        })
    return {
        "items": items,
        "matched_count": sum(1 for i in items if i.get("matched")),
        "unmatched_count": sum(1 for i in items if not i.get("matched")),
        "data_unavailable": False,
    }


# key -> (affected row count, affected import job ids)
_Tally = dict[str, tuple[int, set[int]]]
_NO_HITS: tuple[int, frozenset[int]] = (0, frozenset())


def _tally_add(tally: _Tally, key: str, n: int, job_id: Any) -> None:
    count, jobs = tally.get(key, (0, set()))
    if job_id is not None:
        jobs.add(int(job_id))
    tally[key] = (count + n, jobs)


def _shipment_counts_by_key(session: Session, keys: set[str]) -> _Tally:
    """Open shipment lines per key: a line counts once for each key ANY of its fields normalizes to.

    One grouped query over the same line set and fields as ``_unresolved_shipment_rows`` +
    ``_line_tokens``: lines sharing job, observation presence and all seven raw fields form one
    group, normalized once. Payload fields count only when the line has an observation.
    """
    lateral, obs = latest_observation_lateral()
    group = (
        ShipmentEvidenceLine.import_job_id,
        obs.id.is_not(None),
        ShipmentEvidenceLine.product_resolution_token,
        obs.item_code,
        obs.ean_code,
        obs.upc_code,
        obs.sales_model_name,
        obs.customer_item,
        obs.mpor_item_no,
    )
    stmt = (
        select(*group, func.count())
        .select_from(ShipmentEvidenceLine)
        .outerjoin(lateral, true())
        .where(
            ShipmentEvidenceLine.product_id.is_(None),
            ShipmentEvidenceLine.product_resolution_status.in_(tuple(_SHIPMENT_UNRESOLVED)),
        )
        .group_by(*group)
    )
    tally: _Tally = {}
    for job_id, has_payload, line_token, *payload, n in session.execute(stmt).all():
        fields = (line_token, *payload) if has_payload else (line_token,)
        for key in {_norm_token(field) for field in fields} & keys:
            _tally_add(tally, key, int(n), job_id)
    return tally


def _unresolved_shipment_rows(session: Session) -> list[EvidenceRow]:
    """Product-unresolved lines (state on the line) with their payload (observation) for token matching."""
    return load_evidence_rows(
        session,
        where=(
            ShipmentEvidenceLine.product_id.is_(None),
            ShipmentEvidenceLine.product_resolution_status.in_(tuple(_SHIPMENT_UNRESOLVED)),
        ),
        order_by_id=False,
    )


def _line_tokens(line: EvidenceRow) -> tuple[Any, ...]:
    payload = (
        (line.item_code, line.ean_code, line.upc_code, line.sales_model_name, line.customer_item, line.mpor_item_no)
        if line.has_payload
        else ()
    )
    return (line.product_resolution_token, *payload)


def _line_token_match(line: EvidenceRow, tok: str) -> bool:
    return any(_norm_token(field) == tok for field in _line_tokens(line))


def _dsi_open_lines_by_job_token(session: Session) -> dict[tuple[int, str], int]:
    """Unresolved DSI staging lines per (job, normalized token). One grouped read."""
    rows = session.execute(
        select(
            ImportDistributorSiStagingLine.import_job_id,
            ImportDistributorSiStagingLine.raw_product_token,
            func.count(),
        )
        .where(ImportDistributorSiStagingLine.resolved_product_id.is_(None))
        .group_by(
            ImportDistributorSiStagingLine.import_job_id,
            ImportDistributorSiStagingLine.raw_product_token,
        )
    ).all()
    out: dict[tuple[int, str], int] = {}
    for job_id, raw, n in rows:
        key = _norm_token(raw)
        if not key or job_id is None:
            continue
        pair = (int(job_id), key)
        out[pair] = out.get(pair, 0) + int(n)
    return out


def _dsi_staging_counts_by_key(session: Session, keys: set[str]) -> _Tally:
    """Lines apply would update. A candidate with no open line in its own job adds nothing.

    DSI eligibility stays needs_review plus ignored (fail-closed is the only DSI rule).
    The same job and token is counted once even when two candidates share it.
    """
    cands = session.scalars(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.entity_type == "product_identifier",
            ImportEntityMappingCandidate.status.in_(("needs_review", "ignored")),
        )
    ).all()
    lines = _dsi_open_lines_by_job_token(session)
    tally: _Tally = {}
    seen: set[tuple[int, str]] = set()
    for c in cands:
        key = _norm_token(getattr(c, "normalized_key", None))
        if key not in keys or c.import_job_id is None:
            continue
        pair = (int(c.import_job_id), key)
        if pair in seen:
            continue
        seen.add(pair)
        n = lines.get(pair, 0)
        if n:
            _tally_add(tally, key, n, c.import_job_id)
    return tally


def _cpor_claim_counts_by_key(session: Session, keys: set[str]) -> _Tally:
    rows = session.scalars(
        select(CporClaimEvidenceLine).where(CporClaimEvidenceLine.product_id.is_(None))
    ).all()
    tally: _Tally = {}
    for r in rows:
        key = _norm_token(r.source_model_token)
        if key in keys:
            _tally_add(tally, key, 1, r.import_job_id)
    return tally


def _cst_staging_counts_by_key(session: Session, keys: set[str]) -> _Tally:
    """Open sell-through lines for actionable candidates, same test as apply. Not row_count."""
    from app.services.imports.cst_mapping_candidates import (
        CST_PRODUCT_ENTITY,
        _open_line_ids_for_resolved_candidate,
        cst_gap_actionable,
    )

    cands = session.scalars(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.entity_type == CST_PRODUCT_ENTITY,
            ImportEntityMappingCandidate.status.in_(("needs_review", "ignored")),
        )
    ).all()
    tally: _Tally = {}
    for c in cands:
        if not cst_gap_actionable(c.status, c.context if isinstance(c.context, dict) else None):
            continue
        key = _norm_token(getattr(c, "normalized_key", None))
        if key not in keys:
            continue
        n = len(_open_line_ids_for_resolved_candidate(session, c))
        if n:
            _tally_add(tally, key, n, c.import_job_id)
    return tally


def apply_gap_resolve(
    session: Session,
    *,
    tokens: list[str],
    confirm: bool,
    write_alias: bool = True,
    actor: str | None = None,
    on_progress: ProgressCb = None,
    candidate_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Steward-confirmed set-based repoint. Idempotent for already-resolved rows.

    The preview payload from the client is not an input. Tokens and candidate ids are
    re-read and re-matched here. A candidate is resolved only when this transaction
    updates at least one of its lines. Sell-through never writes a global ProductAlias.
    """
    if not confirm:
        return {"ok": False, "error": "confirm_required", "applied": False}

    items: list[dict[str, Any]] = []
    if tokens:
        items.extend(preview_gap_resolve(session, tokens)["items"])
    if candidate_ids:
        items.extend(preview_gap_resolve(session, [], candidate_ids=list(candidate_ids))["items"])
    applied: list[dict[str, Any]] = []
    total = len(items)

    for i, item in enumerate(items):
        if on_progress:
            on_progress({"phase": "apply", "index": i, "total": total, "token": item.get("token")})
        if not item.get("matched"):
            applied.append({**item, "action": "skipped_unmatched"})
            continue
        pid = int(item["product_id"])
        tok = str(item["token"])
        source = item.get("source")
        cid = item.get("candidate_id")
        only = {int(cid)} if cid is not None else None
        if source == "cst":
            ship_u = dsi_u = claim_u = 0
            cst_u = _repoint_cst_staging(session, tok, pid, actor=actor, candidate_ids=only)
        elif source == "dsi":
            ship_u = claim_u = cst_u = 0
            dsi_u = _repoint_dsi_staging(session, tok, pid, candidate_ids=only)
        else:
            ship_u = _repoint_shipment(session, tok, pid)
            dsi_u = _repoint_dsi_staging(session, tok, pid)
            claim_u = _repoint_cpor_claims(session, tok, pid)
            cst_u = _repoint_cst_staging(session, tok, pid, actor=actor)
        alias_written = False
        alias_skipped_conflict = False
        # Other sources may write the global alias only after a line actually changed.
        # The sell-through branch remembers a customer article alias inside its resolver.
        if write_alias and source != "cst" and (ship_u or dsi_u or claim_u):
            alias_written, alias_skipped_conflict = _ensure_product_alias(session, tok, pid)
        updated_any = bool(ship_u or dsi_u or claim_u or cst_u)
        action = "repointed" if updated_any else "skipped_no_lines"
        row: dict[str, Any] = {
            "token": tok,
            "product_id": pid,
            "match_tier": item.get("match_tier"),
            "action": action,
            "updated": {
                "shipment_lines": ship_u,
                "dsi_staging_candidates": dsi_u,
                "cpor_claim_lines": claim_u,
                "cst_staging_candidates": cst_u,
                "dsi_facts": 0,
            },
            "flags": item.get("flags") or [],
            "flag_detail": item.get("flag_detail"),
            "alias_written": alias_written,
            "alias_skipped_conflict": alias_skipped_conflict,
            "actor": actor,
        }
        if cid is not None:
            row["candidate_id"] = int(cid)
        if source:
            row["source"] = source
        if action == "skipped_no_lines":
            row["reason"] = "no intended line in this candidate's job and customer scope"
        applied.append(row)

    session.flush()
    invalidate_product_resolution_index_cache()
    return {
        "ok": True,
        "applied": True,
        "items": applied,
        "summary": {
            "tokens": total,
            "repointed": sum(1 for a in applied if a.get("action") == "repointed"),
            "skipped": sum(1 for a in applied if a.get("action") != "repointed"),
        },
    }


def _repoint_shipment(session: Session, tok: str, product_id: int) -> int:
    lines = _unresolved_shipment_rows(session)
    ids: list[int] = []
    for line in lines:
        if _line_token_match(line, tok):
            ids.append(int(line.id))
    if not ids:
        return 0
    session.execute(
        update(ShipmentEvidenceLine)
        .where(ShipmentEvidenceLine.id.in_(ids))
        .values(
            product_id=product_id,
            product_resolution_status="resolved",
            product_resolution_detail="catalogue_gap_bulk_resolve",
        )
    )
    # fact_inbound_shipment: resolution FKs only where still null (latest-job-wins grain unchanged)
    try:
        from app.models.facts import FactInboundShipment

        session.execute(
            update(FactInboundShipment)
            .where(
                FactInboundShipment.product_id.is_(None),
                FactInboundShipment.shipment_evidence_line_id.in_(ids),
            )
            .values(
                product_id=product_id,
                product_resolution_status="resolved",
                product_resolution_detail="catalogue_gap_bulk_resolve",
            )
        )
    except Exception:
        pass
    return len(ids)


def _repoint_dsi_staging(
    session: Session,
    tok: str,
    product_id: int,
    *,
    candidate_ids: set[int] | None = None,
) -> int:
    """Refresh staging resolved_product_id. Does NOT rewrite DSI facts.

    A candidate is marked resolved only when at least one still-open line in its own
    job was updated. The return value is that line count, not the candidate count.
    """
    cands = session.scalars(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.entity_type == "product_identifier",
            ImportEntityMappingCandidate.status.in_(("needs_review", "ignored")),
        )
    ).all()
    n = 0
    for c in cands:
        if candidate_ids is not None and int(c.id) not in candidate_ids:
            continue
        if _norm_token(getattr(c, "normalized_key", None)) != tok or c.import_job_id is None:
            continue
        staging = session.scalars(
            select(ImportDistributorSiStagingLine).where(
                ImportDistributorSiStagingLine.import_job_id == int(c.import_job_id),
                ImportDistributorSiStagingLine.resolved_product_id.is_(None),
            )
        ).all()
        rows = [row for row in staging if _norm_token(row.raw_product_token) == tok]
        if not rows:
            continue
        for row in rows:
            row.resolved_product_id = int(product_id)
            session.add(row)
        c.status = "resolved"
        c.suggested_entity_id = int(product_id)
        c.match_reason = "catalogue_gap_bulk_resolve"
        ctx = dict(c.context) if isinstance(c.context, dict) else {}
        ctx["catalogue_gap_bulk_resolve"] = True
        c.context = to_jsonable(ctx)
        session.add(c)
        n += len(rows)
    return n


def _repoint_cpor_claims(session: Session, tok: str, product_id: int) -> int:
    rows = session.scalars(
        select(CporClaimEvidenceLine).where(CporClaimEvidenceLine.product_id.is_(None))
    ).all()
    n = 0
    for r in rows:
        if _norm_token(r.source_model_token) != tok:
            continue
        r.product_id = int(product_id)
        session.add(r)
        n += 1
    return n


def _repoint_cst_staging(
    session: Session,
    tok: str,
    product_id: int,
    *,
    actor: str | None = None,
    candidate_ids: set[int] | None = None,
) -> int:
    """Resolve actionable CST candidates through the steward path. Returns lines updated.

    Each candidate is rechecked here. It is left unchanged when none of its own job and
    customer lines are still open, and it never writes a tenant-wide ProductAlias.
    ``resolve_cst_candidate_sync`` remembers the customer article alias and patches lines.
    """
    from app.services.imports.cst_mapping_candidates import (
        CST_PRODUCT_ENTITY,
        _open_line_ids_for_resolved_candidate,
        cst_gap_actionable,
        resolve_cst_candidate_sync,
    )

    cands = session.scalars(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.entity_type == CST_PRODUCT_ENTITY,
            ImportEntityMappingCandidate.status.in_(("needs_review", "ignored")),
        )
    ).all()
    n = 0
    for c in cands:
        if candidate_ids is not None and int(c.id) not in candidate_ids:
            continue
        if _norm_token(getattr(c, "normalized_key", None)) != tok:
            continue
        ctx = c.context if isinstance(c.context, dict) else None
        if not cst_gap_actionable(c.status, ctx):
            continue
        if c.import_job_id is None:
            continue
        open_ids = _open_line_ids_for_resolved_candidate(session, c)
        if not open_ids:
            continue
        resolve_cst_candidate_sync(
            session, int(c.import_job_id), int(c.id), int(product_id), actor=actor,
        )
        n += len(open_ids)
    return n


def _ensure_product_alias(
    session: Session, tok: str, product_id: int, *, tenant_id: str | None = None
) -> tuple[bool, bool]:
    """Return (written, skipped_conflict). Never auto-creates dim_product.

    A restricted-circulation number (a retailer's in-store code) is never stored as an alias
    (Warren 2026-12-11, D-068 addendum): the rows are repointed, no alias is written.
    """
    if is_restricted_circulation_barcode(tok):
        return False, False
    alias_val = tok[:256]
    key = _product_token_key(alias_val)
    prod = session.get(DimProduct, int(product_id))
    tid = effective_tenant_id(tenant_id or (getattr(prod, "tenant_id", None) if prod else None))
    existing = session.scalar(
        select(ProductAlias).where(
            func.lower(ProductAlias.alias_value) == key,
            tenant_scope_predicate(ProductAlias, tid),
        )
    )
    if existing is not None:
        if int(existing.product_id) == int(product_id):
            return False, False
        return False, True
    session.add(
        ProductAlias(
            tenant_id=tid,
            product_id=int(product_id),
            alias_value=alias_val,
            alias_kind="source_import_token",
            confidence="steward_approved",
        )
    )
    return True, False


# Every character ``str.isspace()`` accepts: what ``str.strip()`` and ``re``'s ``\s`` remove in
# ``_norm_token``. A field normalizes to "" iff it is NULL/empty or made only of these, so SQL can
# decide "first non-empty" exactly.
_PY_WHITESPACE = "\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f \x85\xa0" + "".join(
    map(chr, (0x1680, *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000))
)
# PostgreSQL regex: the value holds at least one character ``_norm_token`` keeps.
_HAS_TOKEN_CHAR_RE = f"[^{_PY_WHITESPACE}]"


def _distinct_open_shipment_tokens(session: Session) -> list[str]:
    """Raw value of each product-unresolved line's first non-empty token field, DISTINCT in SQL.

    Same line set and field order as ``_unresolved_shipment_rows`` + ``_line_tokens``: the line's
    ``product_resolution_token``, then the payload fields of its newest observation (all NULL when
    the line has no observation).
    """
    lateral, obs = latest_observation_lateral()
    fields = (
        ShipmentEvidenceLine.product_resolution_token,
        obs.item_code,
        obs.ean_code,
        obs.upc_code,
        obs.sales_model_name,
        obs.customer_item,
        obs.mpor_item_no,
    )
    pattern = bindparam("has_token_char", _HAS_TOKEN_CHAR_RE)
    first_field = case(*((field.op("~")(pattern), field) for field in fields), else_=null())
    stmt = (
        select(first_field)
        .select_from(ShipmentEvidenceLine)
        .outerjoin(lateral, true())
        .where(
            ShipmentEvidenceLine.product_id.is_(None),
            ShipmentEvidenceLine.product_resolution_status.in_(tuple(_SHIPMENT_UNRESOLVED)),
        )
        .distinct()
    )
    return [raw for raw in session.scalars(stmt).all() if raw is not None]


def _collect_open_gap_tokens(session: Session) -> set[str]:
    """Normalized open catalogue-gap tokens from every source.

    DSI scan stays needs_review only. Sell-through uses ``cst_gap_actionable``
    (needs_review, or ignored as ignore_no_catalogue).
    """
    from app.services.imports.cst_mapping_candidates import CST_PRODUCT_ENTITY, cst_gap_actionable

    raw_values: list[str | None] = list(_distinct_open_shipment_tokens(session))
    raw_values += session.scalars(
        select(ImportEntityMappingCandidate.normalized_key)
        .where(
            ImportEntityMappingCandidate.entity_type == "product_identifier",
            ImportEntityMappingCandidate.status == "needs_review",
        )
        .distinct()
    ).all()
    for cand in session.scalars(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.entity_type == CST_PRODUCT_ENTITY,
            ImportEntityMappingCandidate.status.in_(("needs_review", "ignored")),
        )
    ).all():
        ctx = cand.context if isinstance(cand.context, dict) else None
        if cst_gap_actionable(cand.status, ctx):
            raw_values.append(cand.normalized_key)
    raw_values += session.scalars(
        select(CporClaimEvidenceLine.source_model_token)
        .where(CporClaimEvidenceLine.product_id.is_(None))
        .distinct()
    ).all()
    return {t for t in (_norm_token(raw) for raw in raw_values) if t}


def scan_open_gaps_for_matches(
    session: Session,
    *,
    limit: int = 500,
    after_token: str | None = None,
) -> dict[str, Any]:
    """On-demand / post-PM: worklist unresolved tokens that now match PM.

    ``after_token`` is the previous page's last token. The sort is the normalized token,
    so each token is visited once. ``truncated`` means another page remains.
    """
    ordered = sorted(_collect_open_gap_tokens(session))
    total = len(ordered)
    cursor = _norm_token(after_token) if after_token else ""
    pending = [t for t in ordered if not cursor or t > cursor]
    page = pending[: max(limit, 0)]
    preview = preview_gap_resolve(session, page) if page else {
        "items": [],
        "matched_count": 0,
        "unmatched_count": 0,
        "data_unavailable": False,
    }
    matched = [i for i in preview["items"] if i.get("matched")]
    more = len(pending) > len(page)
    scanned_through = ordered.index(page[-1]) + 1 if page else 0
    return {
        "scanned_tokens": len(page),
        "total_tokens": total,
        "scanned_through": scanned_through,
        "page_tokens": page,
        "next_cursor": page[-1] if more else None,
        "matched": matched,
        "matched_count": len(matched),
        "truncated": more,
    }
