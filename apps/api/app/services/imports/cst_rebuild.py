"""Rebuild loaded customer sell-through rows from staging, never purge (Warren 2026-12-04, Unit 5).

Each staging line is re-derived from its ``raw_row_payload`` with the layout its file matches
now (after the money-column review), through the steps an upload takes: column resolution,
unit <-> total derivation and ``finalize_cst_money``. The lines behind the rows a job still owns
are then re-applied through ``apply_customer_sellthrough_staging`` on the same ``source_key``, so
the fact rows update in place. Nothing is deleted.

Rules:
- A file whose payload lacks a column its layout now maps "needs re-upload"; its job is left as it
  is. A job whose files match no saved layout is kept as loaded.
- A money figure the layout does not map (a companion stock sheet filled it, which the payload
  does not hold) keeps its stored value on its stored basis.
- Only lines on rows the job owns (``fact.import_job_id``) are re-applied: a row a newer load
  wrote is not written again by an older one. A job with nothing changed is not re-applied.
- Re-applying a job also loads its resolved lines that were never loaded (the apply step takes
  every resolved line not yet applied); the plan counts them.

Evaluated and reused: ``split_money_mapping``, ``_resolve_source_columns``,
``apply_unit_total_derivation``, ``finalize_cst_money``, ``layout_signature`` and
``apply_customer_sellthrough_staging``.
"""

from __future__ import annotations

import copy
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.models.customer_report_config import CustomerReportConfig
from app.models.customer_sellthrough_layout import CustomerSellthroughLayout
from app.models.fact_customer_sellthrough import FactCustomerSellthrough
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine
from app.models.ingestion import ImportJob
from app.services.imports.cst_d1 import feed_profile_vat_basis
from app.services.imports.cst_layouts import (
    cst_template_expected_columns,
    customer_feed_layouts,
    layout_signature,
    normalize_header,
)
from app.services.imports.customer_sell_through import (
    cst_vat_rate_for_customer,
    resolve_customer_id_for_job,
)
from app.services.imports.parsers.customer_sell_through_flat import (
    EXPECTED_COLUMNS_META_KEY,
    _parse_decimal,
    _resolve_source_columns,
    normalize_cst_expected_columns,
)
from app.services.imports.parsers.customer_sell_through_measures import (
    MONEY_AUDIT_KEY,
    apply_unit_total_derivation,
    finalize_cst_money,
    split_money_mapping,
)

CST_TEMPLATE_SLUG = "customer_sell_through"
SOURCE_FILE_KEY = "_cst_source_file"
DERIVED_KEY = "_cst_derived"
# What the rebuild sets on a staging line, and compares to tell a change.
REBUILT_FIELDS = (
    "unit_sell_price",
    "unit_cost",
    "unit_mac",
    "unit_promo_price",
    "realised_unit_price",
    "on_promo",
    "vat_basis",
)
_READ_FIELDS = (
    "unit_sell_price",
    "unit_cost",
    "unit_mac",
    "unit_promo_price",
    "total_sell_amount",
    "total_cost_amount",
    "total_soh_value",
)
# A unit figure, and the total it can be derived from.
_UNIT_FROM_TOTAL = {
    "unit_sell_price": "total_sell_amount",
    "unit_cost": "total_cost_amount",
    "unit_mac": "total_soh_value",
    "unit_promo_price": None,
}
STATUS_REBUILD = "rebuild"
STATUS_NEEDS_REUPLOAD = "needs_re_upload"
STATUS_NO_LAYOUT = "no_layout"
STATUS_UNCHANGED = "unchanged"
STATUS_NO_OWNED_CHANGE = "no_owned_change"
STATUS_VALIDATE_PENDING = "validate_job_with_unloaded_lines"
_BLANK_RE = re.compile(r"^(?:unnamed:\s*|col_)(\d+)$")


@dataclass
class LineChange:
    line_id: int
    fact_id: int | None
    owned: bool
    old: dict[str, Any]
    new: dict[str, Any]


@dataclass
class JobPlan:
    job_id: int
    customer_id: int | None
    status: str
    files: list[str] = field(default_factory=list)
    layouts: dict[str, int | None] = field(default_factory=dict)
    missing_columns: dict[str, list[str]] = field(default_factory=dict)
    lines: int = 0
    owned_facts: int = 0
    owned_lines: int = 0
    changed_lines: int = 0
    changed_owned_lines: int = 0
    basis_moves: dict[str, int] = field(default_factory=dict)
    on_promo_owned: int = 0
    pending_resolved_lines: int = 0
    pending_resolved_units: float = 0.0
    changes: list[LineChange] = field(default_factory=list)
    vat_rate: float | None = None


def _payload(line: ImportCustomerSellthroughStagingLine) -> dict[str, Any]:
    return line.raw_row_payload if isinstance(line.raw_row_payload, dict) else {}


def payload_columns(payload: dict[str, Any]) -> list[str]:
    """The file's own columns in a stored row (audit keys left out)."""
    return [str(k) for k in payload if not str(k).startswith("_cst_")]


def _file_of(line: ImportCustomerSellthroughStagingLine, job: ImportJob) -> str:
    name = _payload(line).get(SOURCE_FILE_KEY)
    return str(name) if name else str(job.file_name or f"job {job.id}")


def _num(value: Any) -> float | None:
    return None if value is None else float(value)


def _line_values(line: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in REBUILT_FIELDS:
        v = line.get(f) if isinstance(line, dict) else getattr(line, f, None)
        out[f] = v if f in ("on_promo", "vat_basis") else _num(v)
    return out


def _differs(old: dict[str, Any], new: dict[str, Any]) -> bool:
    for f in REBUILT_FIELDS:
        a, b = old.get(f), new.get(f)
        if f in ("on_promo", "vat_basis"):
            if a != b:
                return True
        elif (a is None) != (b is None) or (a is not None and abs(float(a) - float(b)) > 5e-5):
            return True
    return False


def _origin_payload_signatures(
    db: Session, layouts: list[CustomerSellthroughLayout]
) -> dict[str, CustomerSellthroughLayout]:
    """Stored-row signature -> layout, for layouts made from a job (``origin_import_job_id``).

    A file read with a multi-row header stores composed column names in its rows (``Sales R TY``)
    while its layout keeps the first header row (``zar``), so the two signatures differ. The
    layout's own origin job ties them: a file whose stored rows have exactly the columns of that
    job's rows is the same layout. Exact signature equality, never a closest match.
    """
    out: dict[str, CustomerSellthroughLayout] = {}
    stg = ImportCustomerSellthroughStagingLine
    for lay in layouts:
        if lay.origin_import_job_id is None:
            continue
        origin = db.get(ImportJob, int(lay.origin_import_job_id))
        if origin is None:
            continue
        seen: set[str] = set()
        for line in db.scalars(
            select(stg).where(stg.import_job_id == origin.id).order_by(stg.id)
        ).all():
            fname = _file_of(line, origin)
            if fname in seen:
                continue
            seen.add(fname)
            out.setdefault(layout_signature(payload_columns(_payload(line))), lay)
    return out


def _layouts_for_job(
    db: Session, job: ImportJob, customer_id: int, columns_by_file: dict[str, list[str]]
) -> dict[str, CustomerSellthroughLayout | None]:
    """Per file, the layout its headers match exactly: by header signature (the job's own layouts
    first, then the customer's, hidden ones too: a hidden layout is still the layout of its old
    files), else by the stored-row columns of the job a layout was made from."""
    meta = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    job_ids = [int(i) for i in meta.get("cst_layout_ids") or [] if str(i).isdigit()]
    # D3: the feed owns the layouts. A job made through a feed reads that feed's layouts; a job
    # from before feeds (anchor or former per-customer source) reads its customer's fixed feed.
    owner = customer_feed_layouts(int(customer_id))
    if job.source_id is not None:
        owner = or_(owner, CustomerSellthroughLayout.source_id == int(job.source_id))
    customer_layouts = list(
        db.scalars(
            select(CustomerSellthroughLayout).where(owner).order_by(CustomerSellthroughLayout.id)
        ).all()
    )
    by_sig: dict[str, list[CustomerSellthroughLayout]] = defaultdict(list)
    for lay in customer_layouts:
        by_sig[str(lay.header_signature)].append(lay)
    by_origin: dict[str, CustomerSellthroughLayout] | None = None
    out: dict[str, CustomerSellthroughLayout | None] = {}
    for fname, cols in columns_by_file.items():
        sig = layout_signature(cols)
        matches = by_sig.get(sig, [])
        mine = [lay for lay in matches if int(lay.id) in job_ids]
        visible = [lay for lay in matches if not lay.is_hidden]
        pick = (mine or visible or matches or [None])[0]
        if pick is None:
            if by_origin is None:
                by_origin = _origin_payload_signatures(db, customer_layouts)
            pick = by_origin.get(sig)
        out[fname] = pick
    return out


def _column_key(header: Any) -> str:
    """A header as the stored rows key it. A blank header is positional: the reader names it
    ``Unnamed: 3`` and the parser ``col_3`` (both are ``cst_layouts``' blank-column names)."""
    h = normalize_header(header)
    m = _BLANK_RE.match(h)
    return f"col_{m.group(1)}" if m else h


def _missing_columns(layout: CustomerSellthroughLayout, columns: list[str]) -> list[str]:
    have = {_column_key(c) for c in columns}
    return sorted(str(h) for h in (layout.field_mapping or {}) if _column_key(h) not in have)


def rederive_line(
    line: ImportCustomerSellthroughStagingLine,
    *,
    parse_mapping: dict[str, Any],
    money_spec: dict[str, Any],
    expected: dict[str, Any],
    vat_rate: float | None,
    col_cache: dict[tuple[str, ...], dict[str, str | None]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(values, payload)``: the line's money as an upload with this layout would store it."""
    payload = {k: v for k, v in _payload(line).items() if k not in (DERIVED_KEY, MONEY_AUDIT_KEY)}
    cols = tuple(payload_columns(payload))
    if cols not in col_cache:
        col_cache[cols] = _resolve_source_columns(list(cols), parse_mapping, expected)
    col_map = col_cache[cols]
    row: dict[str, Any] = {
        "units_sold": _num(line.units_sold),
        "reported_soh": _num(line.reported_soh),
        "raw_row_payload": payload,
    }
    for f in _READ_FIELDS:
        column = col_map.get(f)
        row[f] = _parse_decimal(payload.get(column)) if column else None
    if row["reported_soh"] is None:
        # A stock value belongs to the row that carries the on-hand (the pivoted parser's rule).
        row["total_soh_value"] = None
    apply_unit_total_derivation(row)

    spec = copy.deepcopy(money_spec)
    kept: dict[str, Any] = {}
    for f, total in _UNIT_FROM_TOTAL.items():
        mapped = bool(col_map.get(f)) or bool(total and col_map.get(total))
        stored = getattr(line, f, None)
        if not mapped and row.get(f) is None and stored is not None:
            # Not from this file's columns (a companion sheet filled it): keep it on its basis.
            row[f] = float(stored)
            spec.setdefault("bases", {})[f] = line.vat_basis or spec.get("customer_basis")
            kept[f] = float(stored)
    finalize_cst_money(row, money_spec=spec, vat_rate=vat_rate)
    if kept:
        row["raw_row_payload"].setdefault(MONEY_AUDIT_KEY, {})["kept_from_staging"] = kept
    values = {f: row.get(f) for f in REBUILT_FIELDS}
    for f in REBUILT_FIELDS:
        if f not in ("on_promo", "vat_basis"):
            values[f] = None if values[f] is None else round(float(values[f]), 4)
    return values, row["raw_row_payload"]


def plan_job(db: Session, job: ImportJob, *, keep_changes: bool = True) -> JobPlan:
    """What rebuilding this job would change. Reads only."""
    customer_id = resolve_customer_id_for_job(db, job)
    plan = JobPlan(job_id=int(job.id), customer_id=customer_id, status=STATUS_UNCHANGED)
    lines = list(
        db.scalars(
            select(ImportCustomerSellthroughStagingLine)
            .where(ImportCustomerSellthroughStagingLine.import_job_id == job.id)
            .order_by(ImportCustomerSellthroughStagingLine.id)
        ).all()
    )
    plan.lines = len(lines)
    owned = set(
        db.scalars(
            select(FactCustomerSellthrough.id).where(
                FactCustomerSellthrough.import_job_id == job.id
            )
        ).all()
    )
    plan.owned_facts = len(owned)
    if customer_id is None or not lines:
        plan.status = STATUS_NO_LAYOUT
        return plan

    columns_by_file: dict[str, list[str]] = {}
    lines_by_file: dict[str, list[ImportCustomerSellthroughStagingLine]] = defaultdict(list)
    for line in lines:
        fname = _file_of(line, job)
        lines_by_file[fname].append(line)
        if fname not in columns_by_file:
            columns_by_file[fname] = payload_columns(_payload(line))
    plan.files = sorted(columns_by_file)
    layouts = _layouts_for_job(db, job, int(customer_id), columns_by_file)
    plan.layouts = {f: (int(lay.id) if lay is not None else None) for f, lay in layouts.items()}
    if any(lay is None for lay in layouts.values()):
        plan.status = STATUS_NO_LAYOUT
        return plan
    for fname, lay in layouts.items():
        missing = _missing_columns(lay, columns_by_file[fname])
        if missing:
            plan.missing_columns[fname] = missing
    if plan.missing_columns:
        plan.status = STATUS_NEEDS_REUPLOAD
        return plan

    cfg = db.scalar(
        select(CustomerReportConfig).where(CustomerReportConfig.customer_id == int(customer_id))
    )
    customer_basis = feed_profile_vat_basis(cfg)
    vat_rate = cst_vat_rate_for_customer(db, int(customer_id), job)
    plan.vat_rate = vat_rate
    expected = normalize_cst_expected_columns(cst_template_expected_columns(db))

    for fname, file_lines in lines_by_file.items():
        parse_mapping, money_spec = split_money_mapping(
            dict(layouts[fname].field_mapping or {}), customer_basis
        )
        parse_mapping.pop(EXPECTED_COLUMNS_META_KEY, None)
        col_cache: dict[tuple[str, ...], dict[str, str | None]] = {}
        for line in file_lines:
            is_owned = (
                line.fact_sellthrough_row_id is not None
                and int(line.fact_sellthrough_row_id) in owned
            )
            if line.resolution_status == "resolved" and line.apply_status is None:
                plan.pending_resolved_lines += 1
                plan.pending_resolved_units += float(line.units_sold or 0)
            old = _line_values(line)
            new, _payload_new = rederive_line(
                line,
                parse_mapping=parse_mapping,
                money_spec=money_spec,
                expected=expected,
                vat_rate=vat_rate,
                col_cache=col_cache,
            )
            if is_owned:
                plan.owned_lines += 1
                if new.get("on_promo") is True:
                    plan.on_promo_owned += 1
                move = f"{old.get('vat_basis')}->{new.get('vat_basis')}"
                plan.basis_moves[move] = plan.basis_moves.get(move, 0) + 1
            if _differs(old, new):
                plan.changed_lines += 1
                if is_owned:
                    plan.changed_owned_lines += 1
                if keep_changes:
                    plan.changes.append(
                        LineChange(
                            line_id=int(line.id),
                            fact_id=(
                                int(line.fact_sellthrough_row_id)
                                if line.fact_sellthrough_row_id is not None
                                else None
                            ),
                            owned=is_owned,
                            old=old,
                            new=new,
                        )
                    )
    plan.status = STATUS_REBUILD if plan.changed_lines else STATUS_UNCHANGED
    return plan


def rebuild_job(db: Session, job: ImportJob) -> dict[str, Any]:
    """Write the re-derived money on the job's staging lines and re-apply the rows it owns.

    Through the normal apply (same ``source_key``, updated in place). The caller commits.
    """
    from app.services.imports.customer_sell_through_apply import apply_customer_sellthrough_staging

    plan = plan_job(db, job, keep_changes=False)
    result: dict[str, Any] = {"job_id": int(job.id), "status": plan.status, "changed_lines": 0}
    if plan.status != STATUS_REBUILD:
        return result
    if not plan.changed_owned_lines:
        # No row this job owns changes: its lines are not loaded rows, and re-applying would load
        # resolved lines that were never loaded (or take rows over from the job that owns them).
        result["status"] = STATUS_NO_OWNED_CHANGE
        return result
    if (job.import_mode or "") != "apply" and plan.pending_resolved_lines:
        # A validate-only job's unloaded lines are never loaded by a rebuild.
        result["status"] = STATUS_VALIDATE_PENDING
        return result
    customer_id = int(plan.customer_id) if plan.customer_id is not None else None
    cfg = db.scalar(
        select(CustomerReportConfig).where(CustomerReportConfig.customer_id == customer_id)
    )
    customer_basis = feed_profile_vat_basis(cfg)
    expected = normalize_cst_expected_columns(cst_template_expected_columns(db))
    owned = set(
        db.scalars(
            select(FactCustomerSellthrough.id).where(
                FactCustomerSellthrough.import_job_id == job.id
            )
        ).all()
    )
    layouts = {
        f: db.get(CustomerSellthroughLayout, int(lid))
        for f, lid in plan.layouts.items()
        if lid is not None
    }
    lines = list(
        db.scalars(
            select(ImportCustomerSellthroughStagingLine)
            .where(ImportCustomerSellthroughStagingLine.import_job_id == job.id)
            .order_by(ImportCustomerSellthroughStagingLine.id)
        ).all()
    )
    specs: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    caches: dict[str, dict[tuple[str, ...], dict[str, str | None]]] = defaultdict(dict)
    reapply = 0
    for line in lines:
        fname = _file_of(line, job)
        if fname not in specs:
            pm, spec = split_money_mapping(dict(layouts[fname].field_mapping or {}), customer_basis)
            pm.pop(EXPECTED_COLUMNS_META_KEY, None)
            specs[fname] = (pm, spec)
        pm, spec = specs[fname]
        old = _line_values(line)
        new, payload = rederive_line(
            line,
            parse_mapping=pm,
            money_spec=spec,
            expected=expected,
            vat_rate=plan.vat_rate,
            col_cache=caches[fname],
        )
        if not _differs(old, new):
            continue
        result["changed_lines"] += 1
        for f, v in new.items():
            setattr(line, f, v)
        line.raw_row_payload = payload
        flag_modified(line, "raw_row_payload")
    for line in lines:
        is_owned = (
            line.fact_sellthrough_row_id is not None and int(line.fact_sellthrough_row_id) in owned
        )
        if is_owned and line.apply_status in ("applied", "duplicate"):
            line.apply_status = None
            reapply += 1
    db.flush()
    result["reapplied_lines"] = reapply
    if not reapply:
        return result
    summary = apply_customer_sellthrough_staging(db, int(job.id))
    result.update(
        {
            "reapplied_lines": reapply,
            "applied": summary.applied,
            "duplicate_lines": summary.duplicate_lines,
            "skipped_unresolved": summary.skipped_unresolved,
            "superseded_rows": summary.superseded_rows,
            "errors": list(summary.errors),
        }
    )
    return result


def cst_jobs_with_staging(db: Session) -> list[ImportJob]:
    """Every customer sell-through job that has staging lines, oldest first."""
    stg = ImportCustomerSellthroughStagingLine
    return list(
        db.scalars(
            select(ImportJob)
            .where(ImportJob.template_slug == CST_TEMPLATE_SLUG)
            .where(select(stg.id).where(stg.import_job_id == ImportJob.id).exists())
            .order_by(ImportJob.created_at, ImportJob.id)
        ).all()
    )


# ---------------------------------------------------------- re-score open candidates (Unit 5)


def _jobs_with_open_candidates(db: Session) -> list[int]:
    from app.models.import_distributor_si import ImportEntityMappingCandidate
    from app.services.imports.cst_mapping_candidates import (
        _CST_ENTITY_TYPES,
        _CST_TERMINAL_STATUSES,
    )

    c = ImportEntityMappingCandidate
    return [
        int(j)
        for j in db.scalars(
            select(c.import_job_id)
            .where(c.entity_type.in_(_CST_ENTITY_TYPES))
            .where(c.status.notin_(tuple(_CST_TERMINAL_STATUSES)))
            .distinct()
            .order_by(c.import_job_id)
        ).all()
    ]


def rescore_plan(db: Session) -> dict[str, Any]:
    """What re-scoring every open CST candidate would change. Reads only."""
    from app.services.imports.cst_mapping_candidates import (
        classify_cst_candidate_plan_class,
        open_cst_candidate_suggestions,
        serialize_cst_candidate,
    )

    total = gained = became_ready = lost_ready = 0
    examples: list[dict[str, Any]] = []
    by_reason: dict[str, int] = defaultdict(int)
    for job_id in _jobs_with_open_candidates(db):
        for cand, suggestions in open_cst_candidate_suggestions(db, job_id):
            total += 1
            before = serialize_cst_candidate(cand)
            after = dict(before)
            after["suggestions"] = suggestions
            _cls, ready_after = classify_cst_candidate_plan_class(after)
            had = bool(before.get("suggestions"))
            if suggestions and not had:
                gained += 1
            if ready_after and not before.get("ready"):
                became_ready += 1
            if before.get("ready") and not ready_after:
                lost_ready += 1
            if suggestions and (not had or (ready_after and not before.get("ready"))):
                top = suggestions[0]
                by_reason[str(top.get("reason", "")).split(":")[0]] += 1
                examples.append(
                    {
                        "job_id": int(job_id),
                        "entity": str(cand.entity_type),
                        "token": str(cand.normalized_key),
                        "rows": int(cand.row_count or 0),
                        "product_id": top.get("dim_id"),
                        "label": top.get("label"),
                        "leftover": top.get("leftover"),
                        "reason": top.get("reason"),
                        "score": top.get("score"),
                        "suggestions": len(suggestions),
                        "ready": ready_after,
                    }
                )
    examples.sort(key=lambda e: (not e["ready"], -e["rows"], e["token"]))
    return {
        "open_candidates": total,
        "gain_a_suggestion": gained,
        "become_ready": became_ready,
        "lose_ready": lost_ready,
        "by_reason": dict(by_reason),
        "examples": examples,
    }


def rescore_open_candidates(db: Session) -> dict[str, Any]:
    """Re-score every open CST candidate through the normal enrich step. The caller commits."""
    from app.services.imports.cst_mapping_candidates import enrich_cst_open_candidates

    jobs = _jobs_with_open_candidates(db)
    for job_id in jobs:
        enrich_cst_open_candidates(db, job_id)
    return {"jobs": len(jobs)}
