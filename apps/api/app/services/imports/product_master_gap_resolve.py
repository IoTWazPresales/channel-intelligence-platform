"""BACKLOG-072 — catalogue-gap scan / preview / confirm-apply (no schema).

Matching: ``product_resolution_standard.resolve_product_by_identifiers`` (no fuzzy).
Repoint: shipment evidence (+ fact resolution FKs) + DSI staging + CPOR claims + CST staging.
A row is repointed only when all its own codes together still name the product (its barcode wins);
preview and apply take the same decision per row. An ignored distributor candidate stays ignored.
DSI facts: FLAG only — ``source_key`` includes product_id (STOP until designed).
Observations are append-only — never mutated here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date
from typing import Any, Callable

from sqlalchemy import bindparam, case, cast, false, func, null, select, true, update
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.orm import Session

from app.core.tenant_scope import request_tenant_id
from app.models.dimensions import DimProduct
from app.models.cpor import CporCase, CporClaimEvidenceLine
from app.models.import_distributor_si import ImportDistributorSiStagingLine, ImportEntityMappingCandidate
from app.models.ingestion import ImportJob
from app.models.mapping import ProductAlias
from app.models.shipment_evidence import ShipmentEvidenceLine
from app.services.imports.distributor_sales_inventory import ProductResolutionIndex, _product_token_key
from app.services.imports.dsi_product_running_change import STEWARD_IGNORED_LINE_DIAG_PREFIX
from app.services.imports.product_identifier_keys import is_restricted_circulation_barcode
from app.services.cpor.claim_evidence import claim_identifier_slots
from app.services.cpor.claim_evidence_apply import claim_row_identifiers
from app.services.imports.shipment_evidence_rows import (
    EvidenceRow,
    latest_observation_lateral,
    load_evidence_rows,
)
from app.services.imports.product_resolution_index_cache import (
    get_product_resolution_index,
    invalidate_product_resolution_index_cache,
)
from app.services.imports.product_resolution_standard import (
    DECIDED_SAVED_LINK,
    RESULT_UNMATCHED,
    SLOT_ANY,
    SLOT_BARCODE,
    SLOT_PART_NUMBER,
    SLOT_SALES_MODEL,
    match_note,
    resolve_product_by_identifiers,
)
from app.services.imports.tenant_mapping_scope import effective_tenant_id, tenant_scope_predicate
from app.utils.json_safe import to_jsonable

_SHIPMENT_UNRESOLVED = frozenset({"no_match", "inactive_only", "ambiguous", "no_identifier"})
ProgressCb = Callable[[dict[str, Any]], None] | None


def _norm_token(raw: str | None) -> str:
    """Worklist-aligned display/compare key (upper, collapsed whitespace)."""
    if not raw:
        return ""
    return re.sub(r"\s+", " ", str(raw).strip().upper())


def _tenant(tenant_id: str | None) -> str:
    """The tenant given, else the one of the request, else the default tenant."""
    return effective_tenant_id(tenant_id if tenant_id is not None else request_tenant_id.get())


def _own_job(column: Any, tenant_id: str | None) -> Any:
    return column.in_(select(ImportJob.id).where(ImportJob.tenant_id == _tenant(tenant_id)))


def _own_case(tenant_id: str | None) -> Any:
    return CporClaimEvidenceLine.case_id.in_(select(CporCase.id).where(CporCase.tenant_id == _tenant(tenant_id)))


def _row_names(
    idx: ProductResolutionIndex | None,
    codes: Iterable[tuple[str, str | None]],
    token: str,
    product_id: int | None,
    as_of: date | None,
) -> bool:
    """Whether the row's own codes together, each in its own column, name ``product_id`` on its date.

    The gap's code only found the row. It is read too when those codes name no product at all: added
    to codes that do, it could be read as a barcode and decide. A gap without a product, or a caller
    without a catalogue, leaves the question open: True.
    """
    if idx is None or product_id is None:
        return True
    own = [(slot, code) for slot, code in codes if _norm_token(code)]
    match = resolve_product_by_identifiers(idx, own, as_of=as_of)
    if not any(o.product_ids or o.apart for o in match.outcomes):
        match = resolve_product_by_identifiers(idx, [*own, (SLOT_ANY, token)], as_of=as_of)
    return match.product_id == product_id


def match_token_to_product(
    session: Session,
    token: str,
    *,
    tenant_id: str | None = None,
    idx: ProductResolutionIndex | None = None,
) -> dict[str, Any]:
    """The product a token names, from the one product matcher (D-068). Never auto-creates dim_product."""
    display = _norm_token(token)
    key = _product_token_key(token)
    if not key:
        return {"token": display or (token or ""), "matched": False, "reason": "blank_token"}

    if idx is None:
        idx = get_product_resolution_index(session, tenant_id=_tenant(tenant_id))

    match = resolve_product_by_identifiers(idx, [(SLOT_ANY, token)])
    if match.product_id is None:
        reason = "no_tier_match" if match.result == RESULT_UNMATCHED else "several_products"
        return {"token": display, "matched": False, "reason": reason, "note": match_note(match, idx)}
    return {
        "token": display,
        "matched": True,
        "product_id": int(match.product_id),
        "match_tier": "steward_alias" if match.decided_by == DECIDED_SAVED_LINK else "pm_tier",
        "note": match_note(match, idx),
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
    *,
    tenant_id: str | None = None,
    idx: ProductResolutionIndex | None = None,
) -> dict[str, Any]:
    """Read-only: match + affected counts by source. No writes.

    Each source is read once per call (not once per token) and tallied by key in Python. The
    item keeps the caller's token (including a scoped sell-through key). The catalogue match
    uses the readable token. Sell-through and DSI counts are lines the apply would update,
    not candidate rows. ``candidate_ids`` rechecks those rows and does not trust a preview body.
    """
    if idx is None and (candidate_ids or tokens):
        idx = get_product_resolution_index(session, tenant_id=_tenant(tenant_id))
    if candidate_ids:
        return _preview_candidate_ids(session, candidate_ids, idx=idx, tenant_id=tenant_id)
    matches: list[dict[str, Any]] = []
    keys: list[str] = []
    for raw in tokens:
        ident = _norm_token(raw)
        matched = match_token_to_product(session, _catalogue_match_token(raw) or raw, idx=idx)
        if ident:
            matched = {**matched, "token": ident}
        matches.append(matched)
        keys.append(str(matched.get("token") or ident))
    wanted: dict[str, int | None] = {k: m.get("product_id") for k, m in zip(keys, matches, strict=True)}
    ship: _Tally = {}
    dsi: _Tally = {}
    claims: _Tally = {}
    cst: _Tally = {}
    if wanted:
        ship = _shipment_counts_by_key(session, wanted, idx=idx, tenant_id=tenant_id)
        dsi = _dsi_staging_counts_by_key(session, wanted, tenant_id=tenant_id)
        claims = _cpor_claim_counts_by_key(session, wanted, idx=idx, tenant_id=tenant_id)
        cst = _cst_staging_counts_by_key(session, wanted, idx=idx, tenant_id=tenant_id)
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


def _preview_candidate_ids(
    session: Session, candidate_ids: list[int], *, idx: ProductResolutionIndex | None, tenant_id: str | None
) -> dict[str, Any]:
    """One item per candidate, matched from the current row, counted by the apply line test."""
    from app.services.imports.cst_mapping_candidates import CST_PRODUCT_ENTITY, cst_gap_actionable

    rows = session.scalars(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.id.in_(tuple(candidate_ids)),
            _own_job(ImportEntityMappingCandidate.import_job_id, tenant_id),
        )
    ).all()
    by_id = {int(c.id): c for c in rows}
    dsi_lines = _dsi_open_lines_by_job_token(session)
    links: dict[Any, Any] = {}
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
            else cand.status == "needs_review"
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
        matched = match_token_to_product(session, _catalogue_match_token(cand.normalized_key) or ident, idx=idx)
        matched = {**matched, "token": ident, "candidate_id": int(cand.id), "source": source}
        counts = _zero_counts()
        jobs: set[int] = set()
        if source == "cst":
            n = len(_cst_open_lines(session, cand, matched.get("product_id"), idx, links))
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


def _shipment_counts_by_key(
    session: Session,
    keys: dict[str, int | None],
    *,
    idx: ProductResolutionIndex | None = None,
    tenant_id: str | None = None,
) -> _Tally:
    """Open shipment lines per key: a line counts once for each key ANY of its fields normalizes to,
    when all codes of the line still name the key's product (``keys``: key -> product, if any).

    One grouped query over the same line set and fields as ``_unresolved_shipment_rows`` +
    ``_line_tokens``: lines sharing job, observation presence, date and all seven raw fields form one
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
        func.coalesce(*(getattr(obs, name) for name in _SHIPMENT_DATES)),
    )
    stmt = (
        select(*group, func.count())
        .select_from(ShipmentEvidenceLine)
        .outerjoin(lateral, true())
        .where(
            ShipmentEvidenceLine.product_id.is_(None),
            ShipmentEvidenceLine.product_resolution_status.in_(tuple(_SHIPMENT_UNRESOLVED)),
            _own_job(ShipmentEvidenceLine.import_job_id, tenant_id),
        )
        .group_by(*group)
    )
    tally: _Tally = {}
    for job_id, has_payload, line_token, *payload, day, n in session.execute(stmt).all():
        fields = (line_token, *payload) if has_payload else (line_token,)
        for key in {_norm_token(field) for field in fields} & keys.keys():
            if _row_names(idx, _shipment_codes(*payload[:4]), key, keys[key], day):
                _tally_add(tally, key, int(n), job_id)
    return tally


#: The date of a shipment line, first one filled in (``coalesce_shipment_evidence_date``).
_SHIPMENT_DATES = (
    "pod_date",
    "est_pod_date",
    "promise_date",
    "schedule_ship_date",
    "ship_confirm_date",
    "erd_date",
    "exwork_date",
)


def _shipment_codes(
    item_code: str | None, ean_code: str | None, upc_code: str | None, sales_model_name: str | None
) -> list[tuple[str, str | None]]:
    """A shipment line's codes as its import reads them (``resolve_product_for_evidence``)."""
    return [
        (SLOT_PART_NUMBER, item_code),
        (SLOT_BARCODE, ean_code),
        (SLOT_BARCODE, upc_code),
        (SLOT_SALES_MODEL, sales_model_name),
    ]


def _shipment_line_names(idx: ProductResolutionIndex | None, line: EvidenceRow, tok: str, product_id: int) -> bool:
    if not line.has_payload:
        return _row_names(idx, (), tok, product_id, None)
    day = next((d for d in (getattr(line, name) for name in _SHIPMENT_DATES) if d is not None), None)
    codes = _shipment_codes(line.item_code, line.ean_code, line.upc_code, line.sales_model_name)
    return _row_names(idx, codes, tok, product_id, day)


def _unresolved_shipment_rows(session: Session, *, tenant_id: str | None = None) -> list[EvidenceRow]:
    """Product-unresolved lines (state on the line) with their payload (observation) for token matching."""
    return load_evidence_rows(
        session,
        where=(
            ShipmentEvidenceLine.product_id.is_(None),
            ShipmentEvidenceLine.product_resolution_status.in_(tuple(_SHIPMENT_UNRESOLVED)),
            _own_job(ShipmentEvidenceLine.import_job_id, tenant_id),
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


#: Distributor lines that wait for a product: a line a person set aside is not one of them.
_DSI_OPEN = (
    ImportDistributorSiStagingLine.resolved_product_id.is_(None),
    func.coalesce(
        func.jsonb_path_exists(
            ImportDistributorSiStagingLine.diagnostic_codes,
            cast(f'$[*] ? (@ starts with "{STEWARD_IGNORED_LINE_DIAG_PREFIX}")', JSONPATH),
        ),
        false(),
    ).is_(False),
)


def _dsi_open_lines_by_job_token(session: Session) -> dict[tuple[int, str], int]:
    """Open DSI staging lines per (job, normalized token). One grouped read."""
    rows = session.execute(
        select(
            ImportDistributorSiStagingLine.import_job_id,
            ImportDistributorSiStagingLine.raw_product_token,
            func.count(),
        )
        .where(*_DSI_OPEN)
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


def _dsi_staging_counts_by_key(
    session: Session, keys: dict[str, int | None], *, tenant_id: str | None = None
) -> _Tally:
    """Lines apply would update. A candidate with no open line in its own job adds nothing.

    Only candidates that wait for a person: an ignored one stays ignored.
    The same job and token is counted once even when two candidates share it.
    """
    cands = session.scalars(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.entity_type == "product_identifier",
            ImportEntityMappingCandidate.status == "needs_review",
            _own_job(ImportEntityMappingCandidate.import_job_id, tenant_id),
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


def _claim_line_names(idx: ProductResolutionIndex | None, line: CporClaimEvidenceLine, tok: str, product_id: int | None) -> bool:
    """The claim line's codes as its upload read them, from the stored row."""
    raw = getattr(line, "raw_source_row", None)
    codes: list[tuple[str, str | None]] = []
    if isinstance(raw, dict):
        codes = claim_identifier_slots(**claim_row_identifiers(raw))
    return _row_names(idx, codes, tok, product_id, getattr(line, "sale_date", None))


def _cpor_claim_counts_by_key(
    session: Session,
    keys: dict[str, int | None],
    *,
    idx: ProductResolutionIndex | None = None,
    tenant_id: str | None = None,
) -> _Tally:
    rows = session.scalars(
        select(CporClaimEvidenceLine).where(CporClaimEvidenceLine.product_id.is_(None), _own_case(tenant_id))
    ).all()
    tally: _Tally = {}
    for r in rows:
        key = _norm_token(r.source_model_token)
        if key in keys and _claim_line_names(idx, r, key, keys[key]):
            _tally_add(tally, key, 1, r.import_job_id)
    return tally


def _cst_open_lines(
    session: Session,
    cand: ImportEntityMappingCandidate,
    product_id: int | None,
    idx: ProductResolutionIndex | None,
    links: dict[Any, Any],
) -> list[int]:
    """The open sell-through lines the candidate stands for, or none when the import would give one of
    them another product or none: the candidate is one decision, so it then stays with a person.

    The decision is the import's own, with the customer's confirmed articles (``links``: kept per
    customer for the calls of one step)."""
    from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine as Line
    from app.services.imports.cst_mapping_candidates import _open_line_ids_for_resolved_candidate
    from app.services.imports.customer_sell_through import resolve_line_product

    ids = _open_line_ids_for_resolved_candidate(session, cand)
    if not ids or product_id is None or idx is None:
        return ids
    for start in range(0, len(ids), 1000):
        for line in session.scalars(select(Line).where(Line.id.in_(ids[start : start + 1000]))).all():
            found, _tier, _check = resolve_line_product(
                idx, line, session=session, customer_id=line.resolved_customer_id, alias_cache=links
            )
            if found != product_id:
                return []
    return ids


def _cst_staging_counts_by_key(
    session: Session,
    keys: dict[str, int | None],
    *,
    idx: ProductResolutionIndex | None = None,
    tenant_id: str | None = None,
) -> _Tally:
    """Open sell-through lines for actionable candidates, same test as apply. Not row_count."""
    from app.services.imports.cst_mapping_candidates import CST_PRODUCT_ENTITY, cst_gap_actionable

    cands = session.scalars(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.entity_type == CST_PRODUCT_ENTITY,
            ImportEntityMappingCandidate.status.in_(("needs_review", "ignored")),
            _own_job(ImportEntityMappingCandidate.import_job_id, tenant_id),
        )
    ).all()
    tally: _Tally = {}
    links: dict[Any, Any] = {}
    for c in cands:
        if not cst_gap_actionable(c.status, c.context if isinstance(c.context, dict) else None):
            continue
        key = _norm_token(getattr(c, "normalized_key", None))
        if key not in keys:
            continue
        n = len(_cst_open_lines(session, c, keys[key], idx, links))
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
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Steward-confirmed set-based repoint. Idempotent for already-resolved rows.

    The preview payload from the client is not an input. Tokens and candidate ids are
    re-read and re-matched here. A candidate is resolved only when this transaction
    updates at least one of its lines. Sell-through never writes a global ProductAlias.
    """
    if not confirm:
        return {"ok": False, "error": "confirm_required", "applied": False}

    tenant_id = _tenant(tenant_id)
    idx = get_product_resolution_index(session, tenant_id=tenant_id) if tokens or candidate_ids else None
    scope: dict[str, Any] = {"idx": idx, "tenant_id": tenant_id}
    items: list[dict[str, Any]] = []
    if tokens:
        items.extend(preview_gap_resolve(session, tokens, **scope)["items"])
    if candidate_ids:
        items.extend(preview_gap_resolve(session, [], candidate_ids=list(candidate_ids), **scope)["items"])
    applied: list[dict[str, Any]] = []
    total = len(items)
    open_shipments: list[EvidenceRow] | None = None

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
            cst_u = _repoint_cst_staging(session, tok, pid, actor=actor, candidate_ids=only, **scope)
        elif source == "dsi":
            ship_u = claim_u = cst_u = 0
            dsi_u = _repoint_dsi_staging(session, tok, pid, candidate_ids=only, tenant_id=tenant_id)
        else:
            if open_shipments is None:
                open_shipments = _unresolved_shipment_rows(session, tenant_id=tenant_id)
            ship_u = _repoint_shipment(session, tok, pid, lines=open_shipments, **scope)
            dsi_u = _repoint_dsi_staging(session, tok, pid, tenant_id=tenant_id)
            claim_u = _repoint_cpor_claims(session, tok, pid, **scope)
            cst_u = _repoint_cst_staging(session, tok, pid, actor=actor, **scope)
        alias_written = False
        alias_skipped_conflict = False
        # Other sources may write the global alias only after a line actually changed.
        # The sell-through branch remembers a customer article alias inside its resolver.
        if write_alias and source != "cst" and (ship_u or dsi_u or claim_u):
            alias_written, alias_skipped_conflict = _ensure_product_alias(session, tok, pid, tenant_id=tenant_id)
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


def _repoint_shipment(
    session: Session,
    tok: str,
    product_id: int,
    *,
    idx: ProductResolutionIndex | None = None,
    tenant_id: str | None = None,
    lines: list[EvidenceRow] | None = None,
) -> int:
    """``lines``: the open lines, loaded once for several tokens. Lines matched here are taken out.

    A line that got its product from someone else after that load keeps it, and is not counted."""
    if lines is None:
        lines = _unresolved_shipment_rows(session, tenant_id=tenant_id)
    ids: list[int] = []
    for line in lines:
        if _line_token_match(line, tok) and _shipment_line_names(idx, line, tok, product_id):
            ids.append(int(line.id))
    if not ids:
        return 0
    matched = set(ids)
    lines[:] = [line for line in lines if int(line.id) not in matched]
    changed = session.execute(
        update(ShipmentEvidenceLine)
        .where(
            ShipmentEvidenceLine.id.in_(ids),
            ShipmentEvidenceLine.product_id.is_(None),
            ShipmentEvidenceLine.product_resolution_status.in_(tuple(_SHIPMENT_UNRESOLVED)),
        )
        .values(
            product_id=product_id,
            product_resolution_status="resolved",
            product_resolution_detail="catalogue_gap_bulk_resolve",
        )
        .returning(ShipmentEvidenceLine.id)
    ).all()
    ids = [int(row[0]) for row in changed]
    if not ids:
        return 0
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
    tenant_id: str | None = None,
) -> int:
    """Refresh staging resolved_product_id. Does NOT rewrite DSI facts.

    A candidate is marked resolved only when at least one still-open line in its own
    job was updated. The return value is that line count, not the candidate count.
    """
    cands = session.scalars(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.entity_type == "product_identifier",
            ImportEntityMappingCandidate.status == "needs_review",
            _own_job(ImportEntityMappingCandidate.import_job_id, tenant_id),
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
                *_DSI_OPEN,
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


def _repoint_cpor_claims(
    session: Session,
    tok: str,
    product_id: int,
    *,
    idx: ProductResolutionIndex | None = None,
    tenant_id: str | None = None,
) -> int:
    rows = session.scalars(
        select(CporClaimEvidenceLine).where(CporClaimEvidenceLine.product_id.is_(None), _own_case(tenant_id))
    ).all()
    n = 0
    for r in rows:
        if _norm_token(r.source_model_token) != tok or not _claim_line_names(idx, r, tok, product_id):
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
    idx: ProductResolutionIndex | None = None,
    tenant_id: str | None = None,
) -> int:
    """Resolve actionable CST candidates through the steward path. Returns lines updated.

    Each candidate is rechecked here. It is left unchanged when none of its own job and
    customer lines are still open, and it never writes a tenant-wide ProductAlias.
    ``resolve_cst_candidate_sync`` remembers the customer article alias and patches lines.
    """
    from app.services.imports.cst_mapping_candidates import (
        CST_PRODUCT_ENTITY,
        cst_gap_actionable,
        resolve_cst_candidate_sync,
    )

    cands = session.scalars(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.entity_type == CST_PRODUCT_ENTITY,
            ImportEntityMappingCandidate.status.in_(("needs_review", "ignored")),
            _own_job(ImportEntityMappingCandidate.import_job_id, tenant_id),
        )
    ).all()
    n = 0
    links: dict[Any, Any] = {}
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
        open_ids = _cst_open_lines(session, c, product_id, idx, links)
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
    # The session does not flush by itself: a later code of this apply must find this alias.
    session.flush()
    return True, False


# Every character ``str.isspace()`` accepts: what ``str.strip()`` and ``re``'s ``\s`` remove in
# ``_norm_token``. A field normalizes to "" iff it is NULL/empty or made only of these, so SQL can
# decide "first non-empty" exactly.
_PY_WHITESPACE = "\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f \x85\xa0" + "".join(
    map(chr, (0x1680, *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000))
)
# PostgreSQL regex: the value holds at least one character ``_norm_token`` keeps.
_HAS_TOKEN_CHAR_RE = f"[^{_PY_WHITESPACE}]"


def _distinct_open_shipment_tokens(session: Session, *, tenant_id: str | None = None) -> list[str]:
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
            _own_job(ShipmentEvidenceLine.import_job_id, tenant_id),
        )
        .distinct()
    )
    return [raw for raw in session.scalars(stmt).all() if raw is not None]


def _collect_open_gap_tokens(session: Session, *, tenant_id: str | None = None) -> set[str]:
    """Normalized open catalogue-gap tokens from every source.

    DSI scan stays needs_review only. Sell-through uses ``cst_gap_actionable``
    (needs_review, or ignored as ignore_no_catalogue).
    """
    from app.services.imports.cst_mapping_candidates import CST_PRODUCT_ENTITY, cst_gap_actionable

    raw_values: list[str | None] = list(_distinct_open_shipment_tokens(session, tenant_id=tenant_id))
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
            _own_job(ImportEntityMappingCandidate.import_job_id, tenant_id),
        )
    ).all():
        ctx = cand.context if isinstance(cand.context, dict) else None
        if cst_gap_actionable(cand.status, ctx):
            raw_values.append(cand.normalized_key)
    raw_values += session.scalars(
        select(CporClaimEvidenceLine.source_model_token)
        .where(CporClaimEvidenceLine.product_id.is_(None), _own_case(tenant_id))
        .distinct()
    ).all()
    return {t for t in (_norm_token(raw) for raw in raw_values) if t}


def scan_open_gaps_for_matches(
    session: Session,
    *,
    limit: int = 500,
    after_token: str | None = None,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """On-demand / post-PM: worklist unresolved tokens that now match PM.

    ``after_token`` is the previous page's last token. The sort is the normalized token,
    so each token is visited once. ``truncated`` means another page remains.
    """
    ordered = sorted(_collect_open_gap_tokens(session, tenant_id=tenant_id))
    total = len(ordered)
    cursor = _norm_token(after_token) if after_token else ""
    pending = [t for t in ordered if not cursor or t > cursor]
    page = pending[: max(limit, 0)]
    preview = preview_gap_resolve(session, page, tenant_id=tenant_id) if page else {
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
