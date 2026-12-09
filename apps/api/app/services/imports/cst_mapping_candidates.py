"""CST import mapping candidate management.

Aggregates unresolved product/location tokens from CST staging lines into
``ImportEntityMappingCandidate`` rows so the shared steward UI can surface and
resolve them before the apply pass.

Entity types:
  ``cst_product_token``   — raw product token that didn't resolve against DimProduct
  ``cst_location_token``  — raw location token that didn't resolve against CustomerLocation
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.dimensions import CustomerLocation, DimCustomer
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine
from app.models.import_distributor_si import ImportEntityMappingCandidate
from app.models.ingestion import ImportJob
from app.services.imports.cst_candidate_suggestions import (
    REASON_PREFIX,
    build_cst_suggestions_for_candidate,
    load_product_index,
)
from app.services.imports.cst_d1 import (
    customer_learned_trailers,
    record_learned_trailer,
    remember_cst_product_mapping,
)
from app.services.imports.cst_group_upload import CST_CUSTOMER_ENTITY, GROUP_INTAKE
from app.services.imports.customer_sell_through import (
    line_identifier_tokens,
    line_primary_token,
    resolve_customer_id_for_job,
)
from app.services.imports.distributor_sales_inventory import _product_token_key
from app.utils.json_safe import to_jsonable

logger = logging.getLogger(__name__)

CST_PRODUCT_ENTITY = "cst_product_token"
CST_LOCATION_ENTITY = "cst_location_token"
_CST_ENTITY_TYPES = (CST_PRODUCT_ENTITY, CST_LOCATION_ENTITY, CST_CUSTOMER_ENTITY)
_CST_TERMINAL_STATUSES = frozenset({"resolved", "ignored"})
# Staging-line statuses a steward mapping turns into "resolved" (the same ones a re-process would).
_STEWARD_RESOLVABLE_STATUSES = frozenset({"pending", "unresolved", "ai_suggested", "ai_auto_resolved"})
_CST_READY_SCORE_THRESHOLD = 0.90


def classify_cst_candidate_plan_class(cand: dict[str, Any]) -> tuple[str, bool]:
    """Return (plan_class, ready) for a serialized CST candidate (S4 / S9).

    Ready rule (D-019): open status, exactly one suggestion with score ≥ 0.90.
    """
    status = str(cand.get("status") or "")
    if status in _CST_TERMINAL_STATUSES:
        return "needs_review", False
    context = cand.get("context")
    if isinstance(context, dict) and context.get("identifier_conflict_rows"):
        return "needs_review", False

    suggestions = cand.get("suggestions") or []
    if not suggestions:
        return "no_match", False
    if len(suggestions) != 1:
        return "needs_review", False

    top = suggestions[0]
    score = float(top.get("score") or 0)
    if score < _CST_READY_SCORE_THRESHOLD:
        return "needs_review", False

    dim_id = top.get("dim_id")
    if dim_id is None:
        return "needs_review", False

    return "ready_to_map", True


class CstCandidateOpError(Exception):
    """HTTP-mappable steward operation error."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _location_token_key(raw: str | None) -> str:
    if raw is None:
        return ""
    t = str(raw).strip().lower()
    return t if t and t != "nan" else ""


def _apply_suggestions_to_candidate(
    cand: ImportEntityMappingCandidate, suggestions: list[dict[str, Any]]
) -> None:
    ctx = dict(cand.context) if isinstance(cand.context, dict) else {}
    if suggestions:
        top = suggestions[0]
        cand.suggested_entity_id = int(top["dim_id"])
        cand.match_reason = str(top["reason"])
        cand.confidence_score = float(top["score"])
        ctx["suggestions"] = to_jsonable(suggestions)
    else:
        cand.suggested_entity_id = None
        cand.match_reason = None
        cand.confidence_score = None
        ctx.pop("suggestions", None)
    cand.context = to_jsonable(ctx)


def open_cst_candidate_suggestions(
    db: Session, job_id: int
) -> list[tuple[ImportEntityMappingCandidate, list[dict[str, Any]]]]:
    """Each open CST candidate of a job with the suggestions it gets now. Reads only."""
    job = db.get(ImportJob, job_id)
    if job is None:
        return []
    open_candidates = list(
        db.scalars(
            select(ImportEntityMappingCandidate).where(
                ImportEntityMappingCandidate.import_job_id == job_id,
                ImportEntityMappingCandidate.entity_type.in_(_CST_ENTITY_TYPES),
                ImportEntityMappingCandidate.status.notin_(tuple(_CST_TERMINAL_STATUSES)),
            )
        ).all()
    )
    if not open_candidates:
        return []
    if GROUP_INTAKE in (job.staged_metadata or {}):
        return [(cand, _suggestions_from_candidate(cand)) for cand in open_candidates]

    customer_id = resolve_customer_id_for_job(db, job)
    product_index = load_product_index(db, tenant_id=job.tenant_id)
    trailers = customer_learned_trailers(db, customer_id)
    out: list[tuple[ImportEntityMappingCandidate, list[dict[str, Any]]]] = []
    for cand in open_candidates:
        samples = cand.sample_raw_values if isinstance(cand.sample_raw_values, list) else None
        suggestions = build_cst_suggestions_for_candidate(
            db,
            entity_type=str(cand.entity_type),
            normalized_key=str(cand.normalized_key),
            product_index=product_index,
            customer_id=customer_id,
            sample_raw_values=samples,
            learned_trailers=trailers,
            as_of=_context_date(cand.context, "period_from"),
        )
        out.append((cand, suggestions))
    return out


def enrich_cst_open_candidates(db: Session, job_id: int) -> None:
    """Enrich open CST candidates with deterministic product/location suggestions."""
    for cand, suggestions in open_cst_candidate_suggestions(db, job_id):
        _apply_suggestions_to_candidate(cand, suggestions)
    db.flush()


def _context_date(context: Any, key: str) -> date | None:
    raw = context.get(key) if isinstance(context, dict) else None
    try:
        return date.fromisoformat(str(raw)[:10]) if raw else None
    except ValueError:
        return None


def _identifier_context(context: Any, data: dict[str, Any]) -> dict[str, Any]:
    """The candidate's context with the identifiers its rows carried (N-0111) and the first and last
    period of those rows (twin ranking, evidence card); other keys kept."""
    ctx = dict(context) if isinstance(context, dict) else {}
    for key in ("period_from", "period_to"):
        if data.get(key) is not None:
            ctx[key] = data[key].isoformat()
        else:
            ctx.pop(key, None)
    if data.get("identifier_rows"):
        ctx["identifier_rows"] = data["identifier_rows"]
    else:
        ctx.pop("identifier_rows", None)
    if data.get("conflict_rows"):
        ctx["identifier_conflict_rows"] = int(data["conflict_rows"])
    else:
        ctx.pop("identifier_conflict_rows", None)
    return ctx


def upsert_cst_mapping_candidates(db: Session, job_id: int) -> None:
    """Aggregate unresolved staging tokens into ImportEntityMappingCandidate rows.

    Preserves terminal-status candidates (resolved/ignored) so steward resolutions
    survive pipeline re-runs.  Updates aggregate counts for open candidates.
    Cleans up stale needs_review candidates for tokens now resolved deterministically.
    """
    lines = db.scalars(
        select(ImportCustomerSellthroughStagingLine).where(
            ImportCustomerSellthroughStagingLine.import_job_id == job_id
        )
    ).all()

    product_agg: dict[str, dict[str, Any]] = {}
    location_agg: dict[str, dict[str, Any]] = {}

    for line in lines:
        primary = line_primary_token(line)
        if line.resolved_product_id is None and primary:
            key = _product_token_key(primary)
            if key:
                agg = product_agg.setdefault(
                    key,
                    {
                        "row_count": 0,
                        "total_units": None,
                        "samples": [],
                        "identifier_rows": [],
                        "conflict_rows": 0,
                        "period_from": None,
                        "period_to": None,
                    },
                )
                agg["row_count"] += 1
                period = getattr(line, "period_start_date", None)
                if period is not None:
                    agg["period_from"] = (
                        period if agg["period_from"] is None else min(agg["period_from"], period)
                    )
                    agg["period_to"] = (
                        period if agg["period_to"] is None else max(agg["period_to"], period)
                    )
                if line.units_sold is not None:
                    agg["total_units"] = (agg["total_units"] or 0.0) + float(line.units_sold)
                if len(agg["samples"]) < 5 and primary not in agg["samples"]:
                    agg["samples"].append(primary)
                # N-0111: show the steward every identifier the row carried, and what each matched.
                is_conflict = getattr(line, "product_match_tier", None) == "identifier_conflict"
                if is_conflict:
                    agg["conflict_rows"] += 1
                ids = line_identifier_tokens(line)
                shown = {"identifiers": ids, "tier": getattr(line, "product_match_tier", None)}
                check = getattr(line, "product_identifier_check", None)
                check = check if isinstance(check, dict) else None
                if check:
                    shown["matched"] = [
                        {"slot": o.get("slot"), "token": o.get("token"), "status": o.get("status"),
                         "tier": o.get("tier"), "product_ids": o.get("product_ids")}
                        for o in (check.get("outcomes") or [])
                    ]
                if len(ids) > 1 or is_conflict:
                    if len(agg["identifier_rows"]) < 5 and shown not in agg["identifier_rows"]:
                        agg["identifier_rows"].append(shown)

        if line.resolved_location_id is None and line.raw_location_token:
            key = _location_token_key(line.raw_location_token)
            if key:
                agg = location_agg.setdefault(key, {"row_count": 0, "samples": []})
                agg["row_count"] += 1
                if len(agg["samples"]) < 5 and line.raw_location_token not in agg["samples"]:
                    agg["samples"].append(line.raw_location_token)

    existing = {
        (r.entity_type, r.normalized_key): r
        for r in db.scalars(
            select(ImportEntityMappingCandidate).where(
                ImportEntityMappingCandidate.import_job_id == job_id,
                ImportEntityMappingCandidate.entity_type.in_(_CST_ENTITY_TYPES),
            )
        ).all()
    }

    for key, data in product_agg.items():
        ex = existing.get((CST_PRODUCT_ENTITY, key))
        if ex is None:
            db.add(
                ImportEntityMappingCandidate(
                    import_job_id=job_id,
                    entity_type=CST_PRODUCT_ENTITY,
                    normalized_key=key[:512],
                    row_count=data["row_count"],
                    total_units=data["total_units"],
                    sample_raw_values=to_jsonable(data["samples"]),
                    status="needs_review",
                    context=to_jsonable(_identifier_context({}, data)),
                )
            )
        elif ex.status not in _CST_TERMINAL_STATUSES:
            ex.row_count = data["row_count"]
            ex.total_units = data["total_units"]
            ex.sample_raw_values = to_jsonable(data["samples"])
            ex.context = to_jsonable(_identifier_context(getattr(ex, "context", None), data))

    for (etype, key), ex in list(existing.items()):
        if etype == CST_PRODUCT_ENTITY and key not in product_agg and ex.status not in _CST_TERMINAL_STATUSES:
            db.delete(ex)

    for key, data in location_agg.items():
        ex = existing.get((CST_LOCATION_ENTITY, key))
        if ex is None:
            db.add(
                ImportEntityMappingCandidate(
                    import_job_id=job_id,
                    entity_type=CST_LOCATION_ENTITY,
                    normalized_key=key[:512],
                    row_count=data["row_count"],
                    sample_raw_values=to_jsonable(data["samples"]),
                    status="needs_review",
                )
            )
        elif ex.status not in _CST_TERMINAL_STATUSES:
            ex.row_count = data["row_count"]
            ex.sample_raw_values = to_jsonable(data["samples"])

    for (etype, key), ex in list(existing.items()):
        if etype == CST_LOCATION_ENTITY and key not in location_agg and ex.status not in _CST_TERMINAL_STATUSES:
            db.delete(ex)

    db.flush()
    enrich_cst_open_candidates(db, job_id)


def load_resolved_cst_candidates(
    db: Session, job_id: int
) -> tuple[dict[str, int], dict[str, int]]:
    """Return (product_map, location_map) of steward-resolved candidates.

    Keys are normalized_key strings; values are suggested_entity_id integers.
    Only includes candidates where status='resolved' and suggested_entity_id is set.
    """
    resolved = db.scalars(
        select(ImportEntityMappingCandidate).where(
            ImportEntityMappingCandidate.import_job_id == job_id,
            ImportEntityMappingCandidate.entity_type.in_(_CST_ENTITY_TYPES),
            ImportEntityMappingCandidate.status == "resolved",
            ImportEntityMappingCandidate.suggested_entity_id.isnot(None),
        )
    ).all()

    product_map: dict[str, int] = {}
    location_map: dict[str, int] = {}
    for cand in resolved:
        if cand.entity_type == CST_PRODUCT_ENTITY:
            product_map[cand.normalized_key] = int(cand.suggested_entity_id)
        else:
            location_map[cand.normalized_key] = int(cand.suggested_entity_id)

    return product_map, location_map


def cst_mapping_state_dict(job: ImportJob) -> dict[str, Any]:
    """Return CST mapping wizard state for the steward endpoint."""
    meta = dict(job.staged_metadata or {}) if isinstance(job.staged_metadata, dict) else {}
    parse_error = meta.get("customer_sellthrough_error")
    blocking_errors: list[str] = []
    if parse_error and isinstance(parse_error, dict) and parse_error.get("message"):
        blocking_errors.append(str(parse_error["message"])[:500])

    customer_id: int | None = None
    raw_cid = meta.get("customer_id")
    if raw_cid is not None:
        try:
            customer_id = int(raw_cid)
        except (TypeError, ValueError):
            customer_id = None
    if customer_id is None:
        source = getattr(job, "source", None)
        if source is not None:
            expected = getattr(source, "expected_template", None)
            if isinstance(expected, dict) and expected.get("customer_id") is not None:
                try:
                    customer_id = int(expected["customer_id"])
                except (TypeError, ValueError):
                    customer_id = None

    return {
        "job_id": job.id,
        "status": job.status,
        "stage": job.stage,
        "import_mode": job.import_mode,
        "customer_id": customer_id,
        "blocking_errors": blocking_errors,
        "staged_metadata": meta,
    }


def _suggestions_from_candidate(r: ImportEntityMappingCandidate) -> list[dict[str, Any]]:
    ctx = r.context if isinstance(r.context, dict) else {}
    stored = ctx.get("suggestions")
    if isinstance(stored, list):
        return list(stored)
    if r.suggested_entity_id is not None:
        return [
            {
                "dim_id": int(r.suggested_entity_id),
                "label": str(r.suggested_entity_id),
                "score": float(r.confidence_score) if r.confidence_score is not None else 1.0,
                "reason": str(r.match_reason or "steward"),
            }
        ]
    return []


def serialize_cst_candidate(r: ImportEntityMappingCandidate) -> dict[str, Any]:
    """Public serializer for API responses."""
    return _serialize_cst_candidate(r)


def _serialize_cst_candidate(r: ImportEntityMappingCandidate) -> dict[str, Any]:
    suggestions = _suggestions_from_candidate(r)
    payload: dict[str, Any] = {
        "id": r.id,
        "import_job_id": r.import_job_id,
        "entity_type": r.entity_type,
        "normalized_key": r.normalized_key,
        "row_count": r.row_count,
        "total_units": float(r.total_units) if r.total_units is not None else None,
        "sample_raw_values": r.sample_raw_values,
        "suggested_entity_id": r.suggested_entity_id,
        "match_reason": r.match_reason,
        "confidence_score": float(r.confidence_score) if r.confidence_score is not None else None,
        "status": r.status,
        "context": r.context,
        "suggestions": suggestions,
        "created_at": r.created_at.isoformat() if r.created_at is not None else None,
        "updated_at": r.updated_at.isoformat() if r.updated_at is not None else None,
    }
    plan_class, ready = classify_cst_candidate_plan_class(payload)
    payload["plan_class"] = plan_class
    payload["ready"] = ready
    return payload


def _get_cst_candidate_or_raise(
    session: Session, job_id: int, candidate_id: int, *, write: bool = True,
) -> ImportEntityMappingCandidate:
    cand = session.get(ImportEntityMappingCandidate, candidate_id)
    if cand is None or int(cand.import_job_id) not in cst_candidate_job_ids(session, job_id):
        raise CstCandidateOpError(404, "CST mapping candidate not found for this job")
    if cand.entity_type not in _CST_ENTITY_TYPES:
        raise CstCandidateOpError(400, f"Unsupported entity_type: {cand.entity_type}")
    if write and (
        cand.entity_type == CST_CUSTOMER_ENTITY or int(cand.import_job_id) != int(job_id)
    ):
        _editable_group_job(session, job_id, customers=cand.entity_type == CST_CUSTOMER_ENTITY)
    return cand


def cst_candidate_job_ids(session: Session, job_id: int) -> tuple[int, ...]:
    job = session.get(ImportJob, job_id)
    group = (job.staged_metadata or {}).get(GROUP_INTAKE, {}) if job else {}
    return (job_id, *(child["id"] for child in group.get("children", [])))


def _editable_group_job(session: Session, job_id: int, *, customers: bool) -> ImportJob:
    job = session.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update())
    group = (job.staged_metadata or {}).get(GROUP_INTAKE) if job else None
    if not group or job.status == "running" or (customers and group.get("children")):
        raise CstCandidateOpError(409, "These assignments are locked for this job.")
    return job


def _patch_staging_for_resolved_candidate(
    session: Session, cand: ImportEntityMappingCandidate
) -> None:
    entity_id = cand.suggested_entity_id
    if entity_id is None:
        return

    lines = session.scalars(
        select(ImportCustomerSellthroughStagingLine).where(
            ImportCustomerSellthroughStagingLine.import_job_id == cand.import_job_id
        )
    ).all()

    if cand.entity_type == CST_PRODUCT_ENTITY:
        for line in lines:
            if line.resolved_product_id is not None:
                continue
            if _product_token_key(line_primary_token(line)) == cand.normalized_key:
                line.resolved_product_id = int(entity_id)
                line.product_match_tier = "steward"
                # The load step takes only rows marked resolved; a steward-mapped row is one (as a
                # re-process would mark it). Without this, mapped rows never reached the facts.
                if line.resolution_status in _STEWARD_RESOLVABLE_STATUSES:
                    line.resolution_status = "resolved"
    elif cand.entity_type == CST_LOCATION_ENTITY:
        for line in lines:
            if line.resolved_location_id is not None:
                continue
            if _location_token_key(line.raw_location_token) == cand.normalized_key:
                line.resolved_location_id = int(entity_id)


def _job_first_period(session: Session, job_id: int) -> date | None:
    return session.scalar(
        select(func.min(ImportCustomerSellthroughStagingLine.period_start_date)).where(
            ImportCustomerSellthroughStagingLine.import_job_id == job_id
        )
    )


def _confirmed_prefix(cand: ImportEntityMappingCandidate, entity_id: int) -> dict[str, Any] | None:
    """The catalogue-prefix suggestion the steward just confirmed (same product), if any."""
    ctx = cand.context if isinstance(cand.context, dict) else {}
    for sug in ctx.get("suggestions") or []:
        if (
            isinstance(sug, dict)
            and str(sug.get("reason") or "").startswith(REASON_PREFIX)
            and int(sug.get("dim_id") or 0) == int(entity_id)
            and sug.get("leftover")
        ):
            return sug
    return None


def _remember_product_mapping(
    session: Session, cand: ImportEntityMappingCandidate, entity_id: int, actor: str | None
) -> dict[str, Any]:
    """Steward memory (Warren 2026-12-04): the mapping becomes this customer's CONFIRMED article
    alias from the job's first period, and a confirmed catalogue prefix teaches the customer its trailer."""
    job = session.get(ImportJob, int(cand.import_job_id))
    customer_id = resolve_customer_id_for_job(session, job) if job is not None else None
    if customer_id is None:
        return {"alias": {"outcome": "no_customer"}}
    memory: dict[str, Any] = {
        "alias": remember_cst_product_mapping(
            session,
            customer_id=int(customer_id),
            token=str(cand.normalized_key),
            product_id=int(entity_id),
            valid_from=_job_first_period(session, int(cand.import_job_id)),
            actor=actor,
            import_job_id=int(cand.import_job_id),
        )
    }
    prefix = _confirmed_prefix(cand, entity_id)
    if prefix is not None:
        memory["learned_trailer"] = record_learned_trailer(
            session,
            customer_id=int(customer_id),
            trailer=str(prefix["leftover"]),
            actor=actor,
            product_id=int(entity_id),
            token=str(cand.normalized_key),
            import_job_id=int(cand.import_job_id),
        )
    return memory


def resolve_cst_candidate_sync(
    session: Session,
    job_id: int,
    candidate_id: int,
    entity_id: int,
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    """Map a candidate (steward). A product mapping is also remembered for the customer: a CONFIRMED
    article alias and, when the steward confirmed a catalogue prefix, a learned trailer."""
    cand = _get_cst_candidate_or_raise(session, job_id, candidate_id)
    if cand.entity_type == CST_LOCATION_ENTITY and cand.import_job_id != job_id:
        owner = session.get(ImportJob, cand.import_job_id)
        location = session.get(CustomerLocation, entity_id)
        if location is None or location.customer_id != resolve_customer_id_for_job(session, owner):
            raise CstCandidateOpError(400, "Choose a location for this candidate's customer.")
    if cand.entity_type == CST_CUSTOMER_ENTITY:
        from app.services.imports.cst_layouts import upload_customer

        job = session.get(ImportJob, job_id)
        if not cand.normalized_key:
            raise CstCandidateOpError(400, "Ignore blank customer rows.")
        try:
            entity_id = upload_customer(session, entity_id, job.tenant_id).id
        except ValueError as exc:
            raise CstCandidateOpError(400, str(exc)) from exc
    memory = (
        _remember_product_mapping(session, cand, int(entity_id), actor)
        if cand.entity_type == CST_PRODUCT_ENTITY
        else None
    )
    cand.status = "resolved"
    cand.suggested_entity_id = int(entity_id)
    cand.match_reason = "steward_resolve"
    cand.confidence_score = 1.0
    ctx = dict(cand.context) if isinstance(cand.context, dict) else {}
    ctx["steward_resolved_entity_id"] = int(entity_id)
    if actor:
        ctx["steward_resolved_by"] = actor
    if memory is not None:
        ctx["steward_memory"] = memory
    cand.context = to_jsonable(ctx)
    if cand.entity_type != CST_CUSTOMER_ENTITY:
        _patch_staging_for_resolved_candidate(session, cand)
    session.flush()
    return serialize_cst_candidate(cand)


def ignore_cst_candidate_sync(
    session: Session,
    job_id: int,
    candidate_id: int,
    *,
    reason_code: str = "ignore_no_catalogue",
) -> dict[str, Any]:
    """Ignore a CST product/location candidate.

    Product ignores default to ``ignore_no_catalogue`` so tokens land on the
    Product catalogue gaps worklist (BACKLOG-129) — never auto-create PM.
    """
    cand = _get_cst_candidate_or_raise(session, job_id, candidate_id)
    if cand.status != "ignored":
        cand.status = "ignored"
    ctx = dict(cand.context) if isinstance(cand.context, dict) else {}
    code = (reason_code or "ignore_no_catalogue").strip() or "ignore_no_catalogue"
    if cand.entity_type == CST_PRODUCT_ENTITY:
        ctx["steward_ignore_reason_code"] = code
        ctx["catalogue_gap"] = True
    elif "steward_ignore_reason_code" not in ctx:
        ctx["steward_ignore_reason_code"] = code
    cand.context = to_jsonable(ctx)
    session.add(cand)
    session.flush()
    return serialize_cst_candidate(cand)


def list_cst_mapping_candidates_sync(
    session: Session,
    job_id: int,
    *,
    skip: int = 0,
    limit: int = 200,
    entity: str = "all",
    status: str = "all",
) -> dict[str, Any]:
    """Paginated CST candidate listing, filtered by entity type and status."""
    base = select(ImportEntityMappingCandidate).where(
        ImportEntityMappingCandidate.import_job_id.in_(cst_candidate_job_ids(session, job_id)),
        ImportEntityMappingCandidate.entity_type.in_(_CST_ENTITY_TYPES),
    )

    if entity == "product":
        base = base.where(ImportEntityMappingCandidate.entity_type == CST_PRODUCT_ENTITY)
    elif entity == "location":
        base = base.where(ImportEntityMappingCandidate.entity_type == CST_LOCATION_ENTITY)
    elif entity == "customer":
        base = base.where(ImportEntityMappingCandidate.entity_type == CST_CUSTOMER_ENTITY)

    if status == "open":
        base = base.where(ImportEntityMappingCandidate.status.notin_(tuple(_CST_TERMINAL_STATUSES)))
    elif status == "needs_review":
        base = base.where(ImportEntityMappingCandidate.status == "needs_review")
    elif status == "terminal":
        base = base.where(ImportEntityMappingCandidate.status.in_(tuple(_CST_TERMINAL_STATUSES)))

    total = int(session.scalar(select(func.count()).select_from(base.subquery())) or 0)
    rows = list(
        session.scalars(
            base.order_by(
                ImportEntityMappingCandidate.entity_type,
                ImportEntityMappingCandidate.normalized_key,
                ImportEntityMappingCandidate.id,
            )
            .offset(skip)
            .limit(limit)
        ).all()
    )

    child_ids = {row.import_job_id for row in rows if row.import_job_id != job_id}
    owners: dict[int, dict[str, Any]] = {}
    if child_ids:
        customer_id = ImportJob.staged_metadata["customer_id"].as_integer()
        owners = {
            child_id: {"customer_id": cid, "customer_name": name}
            for child_id, cid, name in session.execute(
                select(ImportJob.id, DimCustomer.id, DimCustomer.name)
                .join(DimCustomer, DimCustomer.id == customer_id)
                .where(ImportJob.id.in_(child_ids))
            )
        }
    return {
        "items": [
            {**_serialize_cst_candidate(row), **owners.get(row.import_job_id, {})}
            for row in rows
        ],
        "total": total,
        "skip": skip,
        "limit": limit,
    }


def mark_steward_mapped_cst_lines_resolved(session: Session, job_id: int) -> int:
    """Rows that carry a product but were never marked resolved (steward-mapped before the fix above).

    Earlier steward mappings set the product without the status, so those rows could not load. The
    Apply step calls this first and marks them resolved, as a re-process would; returns how many.
    """
    from sqlalchemy import update

    res = session.execute(
        update(ImportCustomerSellthroughStagingLine)
        .where(
            ImportCustomerSellthroughStagingLine.import_job_id == int(job_id),
            ImportCustomerSellthroughStagingLine.resolved_product_id.is_not(None),
            ImportCustomerSellthroughStagingLine.resolved_customer_id.is_not(None),
            ImportCustomerSellthroughStagingLine.resolution_status.in_(tuple(_STEWARD_RESOLVABLE_STATUSES)),
        )
        .values(resolution_status="resolved")
        .execution_options(synchronize_session="fetch")
    )
    session.flush()
    return int(res.rowcount or 0)


# ---------------------------------------------------------- map drawer evidence (Warren 2026-12-04)

_EVIDENCE_MAX_PRODUCTS = 10


def _evidence_product_ids(cand: ImportEntityMappingCandidate) -> list[int]:
    """Products the drawer shows: the suggestions, every twin they were ranked against, and the
    products the rows' identifiers matched (ambiguous ones included), in that order."""
    ctx = cand.context if isinstance(cand.context, dict) else {}
    ids: list[int] = []

    def add(raw: Any) -> None:
        try:
            pid = int(raw)
        except (TypeError, ValueError):
            return
        if pid > 0 and pid not in ids:
            ids.append(pid)

    for sug in ctx.get("suggestions") or []:
        if isinstance(sug, dict):
            add(sug.get("dim_id"))
            twin = sug.get("twin_evidence") if isinstance(sug.get("twin_evidence"), dict) else {}
            for c in twin.get("sku_twin_candidates") or []:
                if isinstance(c, dict):
                    add(c.get("product_id"))
    for row in ctx.get("identifier_rows") or []:
        for m in (row.get("matched") or []) if isinstance(row, dict) else []:
            for pid in (m.get("product_ids") or []) if isinstance(m, dict) else []:
                add(pid)
    return ids[:_EVIDENCE_MAX_PRODUCTS]


def _current_in_period(
    p: Any, period_from: date | None, period_to: date | None
) -> tuple[bool | None, str]:
    """Was the product current in the rows' periods, by its Product Master launch and retire dates?
    None when Product Master has neither date (unknown, not "no")."""
    launch, retired = getattr(p, "launch_date", None), getattr(p, "retired_date", None)
    if launch is None and retired is None:
        return None, "no launch or retire date in Product Master"
    if period_from is None or period_to is None:
        return None, "the rows have no period"
    if launch is not None and launch > period_to:
        return False, f"launched {launch.isoformat()}, after the rows"
    if retired is not None and retired < period_from:
        return False, f"retired {retired.isoformat()}, before the rows"
    return True, "launched before and not retired before the rows"


def _customer_shipments(
    session: Session, customer_id: int, product_ids: list[int]
) -> dict[int, dict[str, Any]]:
    """Live inbound shipments resolved to this customer, per product: units by month, first and last
    date (POD date, else ship-confirm date, as the twin ranking reads them)."""
    from sqlalchemy import text

    from app.services.shipment_live_line import live_line_sql

    if not product_ids:
        return {}
    day = "coalesce(pod_date, ship_confirm_date)"
    sql = f"""
        SELECT product_id,
               to_char(date_trunc('month', {day}), 'YYYY-MM') AS month,
               coalesce(sum(quantity), 0) AS qty,
               min({day}) AS first_date,
               max({day}) AS last_date
        FROM fact_inbound_shipment
        WHERE product_id = ANY(:ids)
          AND resolved_customer_id = :cid
          AND {day} IS NOT NULL
          AND {live_line_sql()}
        GROUP BY product_id, 2
        ORDER BY product_id, 2
    """
    out: dict[int, dict[str, Any]] = {}
    params = {"ids": list(product_ids), "cid": int(customer_id)}
    for row in session.execute(text(sql), params).mappings():
        pid = int(row["product_id"])
        entry = out.setdefault(
            pid, {"by_month": {}, "first": None, "last": None, "total_units": 0.0}
        )
        qty = float(row["qty"] or 0)
        entry["by_month"][str(row["month"])] = qty
        entry["total_units"] += qty
        first, last = row["first_date"], row["last_date"]
        if entry["first"] is None or (first and first < entry["first"]):
            entry["first"] = first
        if entry["last"] is None or (last and last > entry["last"]):
            entry["last"] = last
    return out


def cst_candidate_evidence_sync(
    session: Session, job_id: int, candidate_id: int
) -> dict[str, Any]:
    """What the map drawer shows for one product candidate: the match (reason, matched
    identifier, leftover) and, per candidate product, its identifiers and lifecycle, this
    customer's shipments by month with the first and last, and whether it was current in the
    rows' periods. Read only."""
    from app.models.dimensions import DimCustomer, DimProduct

    cand = _get_cst_candidate_or_raise(session, job_id, candidate_id, write=False)
    if cand.entity_type != CST_PRODUCT_ENTITY:
        raise CstCandidateOpError(400, "Evidence is for product candidates")
    job = session.get(ImportJob, int(cand.import_job_id))
    customer_id = resolve_customer_id_for_job(session, job) if job is not None else None
    customer = None if customer_id is None else session.get(DimCustomer, int(customer_id))
    ctx = cand.context if isinstance(cand.context, dict) else {}
    period_from, period_to = _context_date(ctx, "period_from"), _context_date(ctx, "period_to")
    suggestions = [s for s in ctx.get("suggestions") or [] if isinstance(s, dict)]
    by_sug = {int(s["dim_id"]): s for s in suggestions if s.get("dim_id") is not None}
    top = suggestions[0] if suggestions else {}

    ids = _evidence_product_ids(cand)
    found = session.scalars(select(DimProduct).where(DimProduct.id.in_(ids or [-1])))
    products = {int(p.id): p for p in found}
    shipments = {} if customer_id is None else _customer_shipments(session, int(customer_id), ids)
    rows: list[dict[str, Any]] = []
    for pid in ids:
        p = products.get(pid)
        if p is None:
            continue
        current, why = _current_in_period(p, period_from, period_to)
        ship = shipments.get(pid)
        sug = by_sug.get(pid)
        rows.append(
            {
                "product_id": pid,
                "sku": p.sku,
                "part_number": p.part_number,
                "sales_model_name": p.sales_model_name,
                "ean": p.ean,
                "upc": p.upc,
                "lifecycle_status": p.lifecycle_status,
                "is_active": bool(p.is_active),
                "launch_date": p.launch_date.isoformat() if p.launch_date else None,
                "retired_date": p.retired_date.isoformat() if p.retired_date else None,
                "suggested": sug is not None,
                "suggestion_reason": sug.get("reason") if sug else None,
                "shipments": {
                    "by_month": ship["by_month"],
                    "first": ship["first"].isoformat() if ship["first"] else None,
                    "last": ship["last"].isoformat() if ship["last"] else None,
                    "total_units": round(ship["total_units"], 4),
                }
                if ship
                else {"by_month": {}, "first": None, "last": None, "total_units": 0.0},
                "current_in_period": current,
                "current_reason": why,
            }
        )
    return {
        "candidate_id": int(cand.id),
        "token": cand.normalized_key,
        "customer_id": customer_id,
        "customer_name": customer.name if customer is not None else None,
        "period_from": period_from.isoformat() if period_from else None,
        "period_to": period_to.isoformat() if period_to else None,
        "match": {
            "reason": top.get("reason"),
            "matched_identifier": top.get("matched_identifier"),
            "matched_field": top.get("matched_field"),
            "leftover": top.get("leftover"),
            "learned_trailer": top.get("learned_trailer"),
            "score": top.get("score"),
        }
        if top
        else None,
        "products": rows,
    }
