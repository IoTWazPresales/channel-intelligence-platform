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
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import String, cast, func, or_, select, update
from sqlalchemy.orm import Session

from app.models.dimensions import CustomerLocation, DimCustomer
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine
from app.models.import_distributor_si import ImportEntityMappingCandidate
from app.models.ingestion import ImportJob
from app.services.imports.cst_candidate_suggestions import (
    REASON_BARCODE_DIFFERS,
    REASON_PREFIX,
    REASON_SHORTLIST,
    build_cst_suggestions_for_candidate,
    load_product_index,
)
from app.services.imports.cst_d1 import (
    customer_learned_trailers,
    record_learned_trailer,
    remember_cst_product_mapping,
)
from app.services.imports.cst_feed_customers import (
    CST_CUSTOMER_ENTITY,
    customer_token,
    remember_customer,
    scoped_key,
    shares_article_numbers,
)
from app.services.imports.customer_sell_through import (
    line_identifier_tokens,
    line_primary_token,
    resolve_customer_id_for_job,
)
from app.services.imports.distributor_sales_inventory import _product_token_key
from app.services.imports.product_identifier_keys import is_restricted_circulation_barcode
from app.services.imports.product_resolution_standard import (
    FLAG_BARCODE_MISSING,
    RESULT_CONFLICT,
    SUGGEST_CATALOGUE_BARCODE_DIFFERS,
)
from app.utils.json_safe import to_jsonable

logger = logging.getLogger(__name__)

CST_PRODUCT_ENTITY = "cst_product_token"
CST_LOCATION_ENTITY = "cst_location_token"
_CST_ENTITY_TYPES = (CST_PRODUCT_ENTITY, CST_LOCATION_ENTITY, CST_CUSTOMER_ENTITY)
_CST_TERMINAL_STATUSES = frozenset({"resolved", "ignored"})
# Staging-line statuses a steward mapping turns into "resolved" (the same ones a re-process would).
_STEWARD_RESOLVABLE_STATUSES = frozenset({"pending", "unresolved", "ai_suggested", "ai_auto_resolved"})
_CST_READY_SCORE_THRESHOLD = 0.90
#: Ignore reason when an identifier on the rows matched a catalogue product: not a catalogue gap.
IGNORE_CATALOGUE_HAS_PRODUCT = "ignore_catalogue_has_product"
IGNORE_NO_CATALOGUE = "ignore_no_catalogue"


def cst_gap_actionable(status: str | None, context: dict | None) -> bool:
    """Who is a catalogue gap: needs_review, or ignored as ignore_no_catalogue.

    List, scan, preview and apply share this. An ignore because the catalogue
    already has the product is not a gap. A legacy ignored row with no reason
    counts only when it was explicitly marked catalogue_gap. Identifier-conflict
    warnings are a separate list, not this predicate.
    """
    state = str(status or "")
    ctx = context if isinstance(context, dict) else {}
    if state == "needs_review":
        return True
    if state != "ignored":
        return False
    code = str(ctx.get("steward_ignore_reason_code") or "").strip()
    if code == IGNORE_NO_CATALOGUE:
        return True
    if code:
        return False
    return ctx.get("catalogue_gap") is True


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
    fixed_id = resolve_customer_id_for_job(db, job)
    product_index = load_product_index(db, tenant_id=job.tenant_id)
    trailers = {}
    out = []
    for cand in open_candidates:
        ctx = cand.context or {}
        if cand.entity_type == CST_CUSTOMER_ENTITY:
            out.append((cand, ctx.get("suggestions", [])))
            continue
        customer_id = ctx.get("customer_id", fixed_id)
        if customer_id not in trailers:
            trailers[customer_id] = customer_learned_trailers(db, customer_id) if customer_id else []
        samples = cand.sample_raw_values or []
        suggestions = build_cst_suggestions_for_candidate(
            db, entity_type=cand.entity_type, normalized_key=ctx.get("token", cand.normalized_key),
            product_index=product_index, customer_id=customer_id, sample_raw_values=samples,
            learned_trailers=trailers[customer_id], as_of=_context_date(ctx, "period_from"),
            context=ctx,
        )
        if cand.entity_type == CST_PRODUCT_ENTITY and shares_article_numbers(job):
            shared = _shared_article_suggestion(db, job, ctx)
            if shared:
                suggestions = [shared]
        out.append((cand, suggestions))
    return out


def _shared_article_suggestion(db, job, ctx):
    """An exact article era covering all candidate rows is eligible only for steward approval."""
    from app.models.customer_article_alias import CustomerArticleAlias
    from app.models.dimensions import DimProduct
    from app.services.imports.cst_d1 import CONFIRMED_ALIAS_STATUSES, normalize_article_token
    from app.services.imports.cst_feed_customers import approved_customer_ids

    articles = ctx.get("articles", [])
    if len(articles) != 1 or ctx.get("incomplete_article") or ctx.get("has_barcode") or ctx.get("identifier_conflict_rows"):
        return None
    start, end = _context_date(ctx, "period_from"), _context_date(ctx, "period_to")
    if start is None or end is None or not ctx.get("customer_id"):
        return None
    members = set(approved_customer_ids(db, job).values()) - {ctx["customer_id"]}
    alias = CustomerArticleAlias
    eras = list(db.scalars(select(alias).where(
        alias.tenant_id == job.tenant_id, alias.customer_id.in_(members),
        alias.status.in_(CONFIRMED_ALIAS_STATUSES),
        alias.article_no_normalized == normalize_article_token(articles[0]),
        or_(alias.valid_from.is_(None), alias.valid_from <= end),
        or_(alias.valid_to.is_(None), alias.valid_to > start),
    )))
    ids = {era.product_id for era in eras}
    if len(ids) != 1 or not any((e.valid_from is None or e.valid_from <= start) and
                                 (e.valid_to is None or e.valid_to > end) for e in eras):
        return None
    product = db.get(DimProduct, ids.pop())
    return {"dim_id": product.id, "label": product.sku, "score": 1.0, "reason": "shared_feed_article"} if product else None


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


_MAX_EVIDENCE_IDS = 10
_MAX_IDENTIFIER_TOKENS = 5


def _collect_identifier_evidence(
    ctx: dict[str, Any], check: dict[str, Any] | None, identifiers: dict[str, str], candidate_key: str
) -> None:
    """Add one row's matcher evidence to its candidate (D-068 step 8).

    ``identifier_suggestions``: products the matcher suggested from every identifier on the rows
    (a single product whose catalogue barcode differs, or a shortlist), with row counts and barcodes.
    ``catalogue_product_ids``: products any identifier on the rows matched, so an ignore can tell a
    catalogue gap from a product the catalogue has. ``identifier_tokens``: the rows' other identifiers.
    """
    check = check if isinstance(check, dict) else {}
    suggested = [int(p) for p in check.get("suggested_product_ids") or ()]
    # A row whose identifiers, or whose customer aliases, name different products puts all of them
    # before the steward, so the group's suggestions are never a single product that row contradicts.
    contradicting: set[int] = set()
    if check.get("result") == RESULT_CONFLICT:
        contradicting |= {int(p) for o in check.get("outcomes") or () for p in o.get("product_ids") or ()}
    contradicting |= {int(e["product_id"]) for e in check.get("customer_alias_disagrees") or ()}
    suggested = suggested[:_MAX_EVIDENCE_IDS]
    extra = sorted(contradicting - set(suggested))
    if suggested or extra:
        bucket = ctx.setdefault("identifier_suggestions", {})
        row_reason = (
            REASON_BARCODE_DIFFERS
            if check.get("suggestion_reason") == SUGGEST_CATALOGUE_BARCODE_DIFFERS
            else REASON_SHORTLIST
        )
        # A capped shortlist never drops a product the row's own evidence contradicts it with.
        for pid in suggested + extra:
            reason = row_reason if pid in suggested else REASON_SHORTLIST
            entry = bucket.setdefault(str(int(pid)), {"rows": 0, "reasons": []})
            entry["rows"] += 1
            if reason not in entry["reasons"]:
                entry["reasons"].append(reason)
            if reason != REASON_BARCODE_DIFFERS:
                continue
            for flag in check.get("flags") or ():
                if flag.get("code") != FLAG_BARCODE_MISSING or flag.get("product_id") != pid:
                    continue
                files = entry.setdefault("file_barcodes", [])
                if flag.get("barcode") and flag["barcode"] not in files and len(files) < 3:
                    files.append(flag["barcode"])
                entry["catalogue_barcodes"] = list(flag.get("catalogue_barcodes") or [])
    known = ctx.setdefault("catalogue_product_ids", [])
    for outcome in check.get("outcomes") or ():
        for pid in outcome.get("product_ids") or ():
            if pid not in known and len(known) < _MAX_EVIDENCE_IDS:
                known.append(int(pid))
    if not known:
        ctx.pop("catalogue_product_ids", None)
    tokens = ctx.setdefault("identifier_tokens", [])
    for value in identifiers.values():
        key = _product_token_key(value)
        if key and key != candidate_key and key not in tokens and len(tokens) < _MAX_IDENTIFIER_TOKENS:
            tokens.append(key)
    if not tokens:
        ctx.pop("identifier_tokens", None)


def upsert_cst_mapping_candidates(db: Session, job_id: int) -> None:
    """Aggregate unresolved staging tokens into ImportEntityMappingCandidate rows.

    Preserves terminal-status candidates (resolved/ignored) so steward resolutions
    survive pipeline re-runs.  Updates aggregate counts for open candidates.
    Cleans up stale needs_review candidates for tokens now resolved deterministically.
    """
    # Insertion (source) order: the context's sample lists keep the first rows seen, and physical
    # order is not insertion order once staging is written by COPY (D-069 staging write).
    lines = db.scalars(
        select(ImportCustomerSellthroughStagingLine)
        .where(ImportCustomerSellthroughStagingLine.import_job_id == job_id)
        .order_by(ImportCustomerSellthroughStagingLine.id)
    ).all()

    job = db.get(ImportJob, job_id)
    variable = "raw_customer_token" in (job.field_mapping or {}).values()
    aggregates = {}
    customer_suggestions = {}
    if variable:
        from app.services.imports.cst_layouts import upload_customer_query

        for customer in db.scalars(upload_customer_query(job.tenant_id)):
            for token in {customer_token(customer.code), customer_token(customer.name)} - {""}:
                customer_suggestions.setdefault(token, []).append({
                    "dim_id": customer.id, "label": customer.name, "score": 1.0, "reason": "exact_customer",
                })

    for line in lines:
        entries = []
        if variable:
            entries.append((CST_CUSTOMER_ENTITY, customer_token(line.raw_customer_token), line.raw_customer_token))
        primary = line_primary_token(line)
        if primary and line.resolved_product_id is None:
            entries.append((CST_PRODUCT_ENTITY, _product_token_key(primary), primary))
        if line.raw_location_token and line.resolved_location_id is None:
            entries.append((CST_LOCATION_ENTITY, _location_token_key(line.raw_location_token), line.raw_location_token))
        for entity, token, sample in entries:
            key = scoped_key(line.raw_customer_token, token) if variable and entity != CST_CUSTOMER_ENTITY else token
            agg = aggregates.setdefault((entity, key), {
                "row_count": 0, "samples": [], "total_units": None, "total_value": None, "ctx": {},
            })
            ctx = agg["ctx"]
            if variable:
                ctx.update(customer_id=line.resolved_customer_id, customer_token=customer_token(line.raw_customer_token), token=token)
            if entity == CST_CUSTOMER_ENTITY:
                ctx["suggestions"] = customer_suggestions.get(token, [])
            agg["row_count"] += 1
            if sample is not None and len(agg["samples"]) < 5 and sample not in agg["samples"]:
                agg["samples"].append(sample)
            if line.units_sold is not None:
                agg["total_units"] = (agg["total_units"] or 0) + float(line.units_sold)
                price = line.realised_unit_price if line.realised_unit_price is not None else line.unit_sell_price
                if price is not None:
                    agg["total_value"] = (agg["total_value"] or 0) + float(line.units_sold) * float(price)
            if line.period_start_date:
                day = line.period_start_date.isoformat()
                ctx["period_from"] = min(ctx.get("period_from", day), day)
                ctx["period_to"] = max(ctx.get("period_to", day), day)
            if entity == CST_PRODUCT_ENTITY:
                if line.raw_article_token:
                    articles = ctx.setdefault("articles", [])
                    if len(articles) < 2 and line.raw_article_token not in articles:
                        articles.append(line.raw_article_token)
                elif variable:
                    ctx["incomplete_article"] = True
                if line.raw_barcode_token and not is_restricted_circulation_barcode(line.raw_barcode_token):
                    ctx["has_barcode"] = True
                conflict = line.product_match_tier == "identifier_conflict"
                if conflict:
                    ctx["identifier_conflict_rows"] = ctx.get("identifier_conflict_rows", 0) + 1
                ids = line_identifier_tokens(line)
                _collect_identifier_evidence(ctx, line.product_identifier_check, ids, token)
                if len(ids) > 1 or conflict:
                    shown = {"identifiers": ids, "tier": line.product_match_tier}
                    if line.product_identifier_check:
                        shown["matched"] = line.product_identifier_check.get("outcomes", [])
                    rows = ctx.setdefault("identifier_rows", [])
                    if len(rows) < 5 and shown not in rows:
                        rows.append(shown)

    existing = {
        (r.entity_type, r.normalized_key): r
        for r in db.scalars(
            select(ImportEntityMappingCandidate).where(
                ImportEntityMappingCandidate.import_job_id == job_id,
                ImportEntityMappingCandidate.entity_type.in_(_CST_ENTITY_TYPES),
            )
        ).all()
    }

    for (entity, key), agg in aggregates.items():
        cand = existing.get((entity, key))
        if cand is None:
            cand = ImportEntityMappingCandidate(import_job_id=job_id, entity_type=entity, normalized_key=key,
                                                source_definition_id=job.source_id, status="needs_review")
            db.add(cand)
        cand.row_count = agg["row_count"]
        cand.total_units = agg["total_units"]
        cand.total_reported_value = agg["total_value"]
        cand.sample_raw_values = agg["samples"]
        if cand.status in _CST_TERMINAL_STATUSES:
            cand.context = {**(cand.context or {}), **agg["ctx"]}
        else:
            restored = {k: v for k, v in (cand.context or {}).items() if k.startswith("steward_restored_")}
            cand.context = {**agg["ctx"], **restored}
        if entity == CST_CUSTOMER_ENTITY and agg["ctx"].get("customer_id") is not None and cand.status != "ignored":
            cand.suggested_entity_id = agg["ctx"]["customer_id"]
            cand.match_reason = "approved_alias"
            cand.confidence_score = 1
            cand.status = "resolved"
    for key, cand in existing.items():
        if key not in aggregates and cand.status not in _CST_TERMINAL_STATUSES:
            db.delete(cand)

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
        elif cand.entity_type == CST_LOCATION_ENTITY:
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
        "variable_customer_feed": "raw_customer_token" in (job.field_mapping or {}).values(),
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
        "normalized_key": (r.context or {}).get("token", r.normalized_key),
        "total_reported_value": float(r.total_reported_value) if r.total_reported_value is not None else None,
        "customer_id": (r.context or {}).get("customer_id"),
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
    if write:
        job = session.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update())
        if job.status == "running":
            raise CstCandidateOpError(409, "Wait for this job to finish before editing its mappings.")
    return cand


def cst_candidate_job_ids(session: Session, job_id: int) -> tuple[int, ...]:
    return (job_id,)


def _staging_scope_where(session: Session, cand: ImportEntityMappingCandidate) -> list | None:
    """SQL scope for this candidate: its job, and its customer when the key is scoped.

    None means the customer token is on the candidate and no staged row carries it, so the
    patch must not widen to other customers.
    """
    Line = ImportCustomerSellthroughStagingLine
    where: list = [Line.import_job_id == cand.import_job_id]
    ctx = cand.context or {}
    if "customer_token" in ctx:
        raws = session.scalars(select(Line.raw_customer_token).where(*where).distinct()).all()
        mine = [r for r in raws if customer_token(r) == ctx["customer_token"]]
        if not mine:
            return None
        clauses = [Line.raw_customer_token.in_([r for r in mine if r is not None])]
        if None in mine:
            clauses.append(Line.raw_customer_token.is_(None))
        where.append(or_(*clauses))
    return where


def _open_line_ids_for_resolved_candidate(
    session: Session, cand: ImportEntityMappingCandidate
) -> list[int]:
    """Line ids the steward patch would update. No writes.

    A customer decision updates nothing here: Validate assigned rows does that work.
    """
    return _candidate_line_ids(session, cand, ImportCustomerSellthroughStagingLine.resolved_product_id.is_(None))


def _candidate_line_ids(session: Session, cand: ImportEntityMappingCandidate, *product_where) -> list[int]:
    """The lines of a product code that also meet ``product_where``, or of a location code without a location."""
    if cand.entity_type == CST_CUSTOMER_ENTITY:
        return []
    where = _staging_scope_where(session, cand)
    if where is None:
        return []
    Line = ImportCustomerSellthroughStagingLine
    ctx = cand.context or {}
    token = ctx.get("token", cand.normalized_key)
    if cand.entity_type == CST_PRODUCT_ENTITY:
        token_cols = (
            Line.raw_product_token, Line.raw_part_number_token, Line.raw_barcode_token,
            Line.raw_sales_model_token, Line.raw_article_token,
        )
        rows = session.execute(
            select(Line.id, *token_cols).where(*where, *product_where)
        ).all()
        names = (
            "raw_product_token", "raw_part_number_token", "raw_barcode_token",
            "raw_sales_model_token", "raw_article_token",
        )
        return [
            r.id for r in rows
            if _product_token_key(line_primary_token(dict(zip(names, r[1:])))) == token
        ]
    if cand.entity_type == CST_LOCATION_ENTITY:
        rows = session.execute(
            select(Line.id, Line.raw_location_token).where(*where, Line.resolved_location_id.is_(None))
        ).all()
        return [r.id for r in rows if _location_token_key(r.raw_location_token) == token]
    return []


def _patch_staging_for_resolved_candidate(
    session: Session, cand: ImportEntityMappingCandidate
) -> int:
    """Write the steward's product or location onto the open lines. Returns how many lines changed."""
    entity_id = cand.suggested_entity_id
    if entity_id is None:
        return 0
    ids = _open_line_ids_for_resolved_candidate(session, cand)
    if not ids:
        return 0
    Line = ImportCustomerSellthroughStagingLine
    if cand.entity_type == CST_PRODUCT_ENTITY:
        for chunk in _chunks(ids):
            session.execute(
                update(Line).where(Line.id.in_(chunk))
                .values(resolved_product_id=int(entity_id), product_match_tier="steward")
                .execution_options(synchronize_session=False)
            )
            # The load step takes only rows marked resolved; a steward-mapped row is one (as a
            # re-process would mark it). Without this, mapped rows never reached the facts.
            session.execute(
                update(Line).where(
                    Line.id.in_(chunk),
                    Line.resolved_customer_id.is_not(None),
                    Line.resolution_status.in_(tuple(_STEWARD_RESOLVABLE_STATUSES)),
                )
                .values(resolution_status="resolved")
                .execution_options(synchronize_session=False)
            )
        _expire_lines(session, ids)
        return len(ids)
    if cand.entity_type == CST_LOCATION_ENTITY:
        for chunk in _chunks(ids):
            session.execute(
                update(Line).where(Line.id.in_(chunk))
                .values(resolved_location_id=int(entity_id))
                .execution_options(synchronize_session=False)
            )
        _expire_lines(session, ids)
        return len(ids)
    return 0


def _chunks(ids: list[int], size: int = 5000):
    for i in range(0, len(ids), size):
        yield ids[i:i + size]


def _expire_lines(session: Session, ids: list[int]) -> None:
    """Lines already loaded in this session must not keep the values the bulk update replaced."""
    wanted = set(ids)
    for obj in list(session.identity_map.values()):
        if isinstance(obj, ImportCustomerSellthroughStagingLine) and obj.id in wanted:
            session.expire(obj)


CUSTOMER_DECISIONS_PENDING = "cst_customer_decisions_pending"


def mark_customer_decisions_pending(session: Session, job_id: int) -> None:
    """A customer was mapped, re-mapped or ignored: the rows wait for Validate assigned rows."""
    job = session.get(ImportJob, job_id)
    job.staged_metadata = {**(job.staged_metadata or {}), CUSTOMER_DECISIONS_PENDING: True}


def job_customer_decisions(session: Session, job_id: int) -> dict[str, int | None]:
    """This job's steward customer decisions by token: a customer id, or None when ignored.

    They override the feed's approved aliases for this job only, so an ignored token is held even
    when an earlier file approved it (D2), and a re-mapped token takes its new customer.
    """
    rows = session.execute(select(
        ImportEntityMappingCandidate.normalized_key, ImportEntityMappingCandidate.status,
        ImportEntityMappingCandidate.suggested_entity_id, ImportEntityMappingCandidate.match_reason,
    ).where(
        ImportEntityMappingCandidate.import_job_id == job_id,
        ImportEntityMappingCandidate.entity_type == CST_CUSTOMER_ENTITY,
    )).all()
    out: dict[str, int | None] = {}
    for key, status, entity_id, reason in rows:
        if status == "ignored":
            out[key] = None
        elif status == "resolved" and reason == "steward_resolve" and entity_id is not None:
            out[key] = int(entity_id)
    return out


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
    customer_id = (cand.context or {}).get("customer_id") or (resolve_customer_id_for_job(session, job) if job else None)
    if customer_id is None:
        return {"alias": {"outcome": "no_customer"}}
    memory: dict[str, Any] = {
        "alias": remember_cst_product_mapping(
            session,
            customer_id=int(customer_id),
            token=str((cand.context or {}).get("token", cand.normalized_key)),
            product_id=int(entity_id),
            valid_from=_job_first_period(session, int(cand.import_job_id)),
            actor=actor,
            import_job_id=int(cand.import_job_id),
        )
    }
    if shares_article_numbers(job):
        ctx = cand.context or {}
        for article in ctx.get("articles", []):
            if article != ctx.get("token") and not ctx.get("identifier_conflict_rows"):
                remember_cst_product_mapping(
                    session, customer_id=customer_id, token=article, product_id=entity_id,
                    valid_from=_context_date(ctx, "period_from"), actor=actor, import_job_id=job.id,
                )
    prefix = _confirmed_prefix(cand, entity_id)
    if prefix is not None:
        memory["learned_trailer"] = record_learned_trailer(
            session,
            customer_id=int(customer_id),
            trailer=str(prefix["leftover"]),
            actor=actor,
            product_id=int(entity_id),
            token=str((cand.context or {}).get("token", cand.normalized_key)),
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
    if cand.entity_type == CST_LOCATION_ENTITY:
        owner = session.get(ImportJob, cand.import_job_id)
        location = session.get(CustomerLocation, entity_id)
        if location is None or location.customer_id != ((cand.context or {}).get("customer_id") or resolve_customer_id_for_job(session, owner)):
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
    _patch_staging_for_resolved_candidate(session, cand)
    if cand.entity_type == CST_PRODUCT_ENTITY and shares_article_numbers(session.get(ImportJob, job_id)):
        enrich_cst_open_candidates(session, job_id)
    if cand.entity_type == CST_CUSTOMER_ENTITY:
        remember_customer(session, job, cand, entity_id)
        mark_customer_decisions_pending(session, job_id)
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
    if cand.status == "resolved" and cand.entity_type == CST_PRODUCT_ENTITY:
        _release_waiting_lines(session, cand)
    if cand.status != "ignored":
        cand.status = "ignored"
    ctx = dict(cand.context) if isinstance(cand.context, dict) else {}
    code = (reason_code or "ignore_no_catalogue").strip() or "ignore_no_catalogue"
    if cand.entity_type == CST_PRODUCT_ENTITY:
        # Not a catalogue gap when an identifier on the rows matched a catalogue product (D-068).
        in_catalogue = bool(ctx.get("catalogue_product_ids") or ctx.get("identifier_suggestions"))
        if in_catalogue and code == "ignore_no_catalogue":
            code = IGNORE_CATALOGUE_HAS_PRODUCT
        ctx["steward_ignore_reason_code"] = code
        ctx["catalogue_gap"] = not in_catalogue
    elif "steward_ignore_reason_code" not in ctx:
        ctx["steward_ignore_reason_code"] = code
    cand.context = to_jsonable(ctx)
    session.add(cand)
    if cand.entity_type == CST_CUSTOMER_ENTITY:
        mark_customer_decisions_pending(session, cand.import_job_id)
    session.flush()
    return serialize_cst_candidate(cand)


def _release_waiting_lines(session: Session, cand: ImportEntityMappingCandidate) -> None:
    """Take a person's match off the rows of a code that have not loaded yet, so an ignored code never loads."""
    Line = ImportCustomerSellthroughStagingLine
    ids = _candidate_line_ids(
        session, cand, Line.product_match_tier == "steward", Line.apply_status.is_(None), Line.fact_sellthrough_row_id.is_(None),
    )
    for chunk in _chunks(ids):
        session.execute(
            update(Line).where(Line.id.in_(chunk))
            .values(resolved_product_id=None, product_match_tier=None, resolution_status="unresolved")
            .execution_options(synchronize_session=False)
        )
    _expire_lines(session, ids)


def restore_cst_candidate_sync(
    session: Session, job_id: int, candidate_id: int, *, actor: str | None = None, suggest: bool = True,
) -> dict[str, Any]:
    """Bring an ignored code back: it needs a match again. No row is matched and nothing loads.

    ``suggest``: work the suggestions out again; a caller with many codes does that once at the end.
    """
    cand = _get_cst_candidate_or_raise(session, job_id, candidate_id)
    if cand.status != "ignored":
        raise CstCandidateOpError(409, "Only an ignored code can be brought back.")
    ctx = dict(cand.context) if isinstance(cand.context, dict) else {}
    for key in ("steward_ignore_reason_code", "catalogue_gap"):
        ctx.pop(key, None)
    ctx["steward_restored_by"] = actor
    ctx["steward_restored_at"] = datetime.now(timezone.utc).isoformat()
    cand.context = to_jsonable(ctx)
    cand.status = "needs_review"
    cand.suggested_entity_id = None
    cand.match_reason = None
    cand.confidence_score = None
    session.flush()
    if suggest:
        enrich_cst_open_candidates(session, job_id)
    return serialize_cst_candidate(cand)


def list_cst_mapping_candidates_sync(
    session: Session,
    job_id: int,
    *,
    skip: int = 0,
    limit: int = 200,
    entity: str = "all",
    status: str = "all",
    search: str | None = None,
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
    elif status == "ignored":
        base = base.where(ImportEntityMappingCandidate.status == "ignored")
    elif status == "terminal":
        base = base.where(ImportEntityMappingCandidate.status.in_(tuple(_CST_TERMINAL_STATUSES)))

    if search and search.strip():
        term = search.strip()
        base = base.where(or_(
            ImportEntityMappingCandidate.normalized_key.icontains(term, autoescape=True),
            cast(ImportEntityMappingCandidate.sample_raw_values, String).icontains(term, autoescape=True),
            cast(ImportEntityMappingCandidate.context, String).icontains(term, autoescape=True),
        ))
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

    ids = {(r.context or {}).get("customer_id") for r in rows} - {None}
    names = dict(session.execute(select(DimCustomer.id, DimCustomer.name).where(DimCustomer.id.in_(ids))).all()) if ids else {}
    return {
        "items": [{**_serialize_cst_candidate(r), "customer_name": names.get((r.context or {}).get("customer_id"))} for r in rows],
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
    customer_id = (cand.context or {}).get("customer_id") or (resolve_customer_id_for_job(session, job) if job else None)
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
