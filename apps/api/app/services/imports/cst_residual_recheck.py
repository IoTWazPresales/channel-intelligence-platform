"""Preview and confirm a re-check of held sell-through rows from one loaded job."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.customer_cst_report_slot import CustomerCstReportSlot
from app.models.customer_report_config import CustomerReportConfig
from app.models.fact_customer_sellthrough import FactCustomerSellthrough
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine
from app.models.import_distributor_si import ImportEntityMappingCandidate
from app.models.ingestion import ImportJob
from app.services.imports.cst_d1 import (
    load_customer_article_aliases,
    mark_cst_report_slot_received,
    monday_of_week,
)
from app.services.imports.cst_mapping_candidates import (
    CST_PRODUCT_ENTITY,
    upsert_cst_mapping_candidates,
)
from app.services.imports.customer_sell_through import (
    STRUCTURE_FLAT,
    _upsert_customer_report_config,
    job_year_pending,
    line_primary_token,
    resolve_customer_id_for_job,
    resolve_line_product,
)
from app.services.imports.customer_sell_through_apply import (
    ApplySummary,
    _chunks,
    apply_customer_sellthrough_staging,
    group_with_loaded_lines,
)
from app.services.imports.customer_sell_through_supersede import (
    FIGURES,
    carried_figures,
    figure_jobs,
    plan_restated_rows,
)
from app.services.imports.distributor_sales_inventory import _product_token_key
from app.services.imports.product_resolution_index_cache import (
    _load_product_resolution_index_narrow,
)
from app.services.imports.upload_date_rule import upload_day

_PREVIEW_FIELDS = (
    *FIGURES,
    "unit_sell_price",
    "unit_promo_price",
    "realised_unit_price",
    "unit_cost",
    "unit_mac",
)
_REQUEST_ERROR = (
    "The re-check changed after you reviewed it. Open a fresh preview before confirming."
)
_SINGLE_PERIOD_FLAGS = {"period_steward_missing", "period_conflict", "period_uncorroborated"}
Line = ImportCustomerSellthroughStagingLine
Fact = FactCustomerSellthrough


class CstRecheckError(ValueError):
    """The current job state cannot accept this re-check."""


@dataclass
class ResidualRecheck:
    preview: dict[str, Any]
    matches: dict[int, tuple[Line, int, str | None, dict | None]]
    customer_id: int
    receipt_weeks: list[date]
    last_report_received: date | None


def _canonical_preview_value(value: Any) -> Any:
    """Keep a preview stable across the API and worker's database sessions."""
    if isinstance(value, dict):
        return {key: _canonical_preview_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical_preview_value(item) for item in value]
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        # PostgreSQL returns Numeric columns as Decimal even if written as Python ints.
        return {"number": str(Decimal(str(value)).normalize())}
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(UTC).isoformat()
    return value


def _fact_changes(
    db: Session, job: ImportJob, tenant_id: str, groups: dict[str, dict[str, Any]], behind_newer: set[str],
    chosen: set[int],
) -> tuple[list[dict[str, Any]], dict[str, Fact], set[str]]:
    current = {
        f.source_key: f
        for chunk in _chunks(groups)
        for f in db.scalars(
            select(Fact).where(Fact.tenant_id == tenant_id, Fact.source_key.in_(chunk))
        )
    }
    # Held back: a row of which a newer load reports every figure, and a row this job wrote whose
    # loaded source lines are not known (its total may hold lines this re-check cannot see).
    blocked = {key for key, group in groups.items() if not carried_figures(group["values"])}
    for key, f in current.items():
        own = job.id in {f.import_job_id, *figure_jobs(f).values()}
        if own and all(line.id in chosen for line in (*groups[key]["lines"], *groups[key]["duplicates"])):
            blocked.add(key)
    changes: list[dict[str, Any]] = []
    incoming = {key: group["values"] for key, group in groups.items() if key not in blocked}
    for key, values in incoming.items():
        previous = current.get(key)
        before = {k: getattr(previous, k) for k in _PREVIEW_FIELDS} if previous else None
        # A stored row that holds a newer load's figure keeps its own prices.
        keep = before if before and key in behind_newer else {}
        after = {
            k: keep[k]
            if k not in FIGURES and keep.get(k) is not None
            else values[k]
            if values[k] is not None
            else before[k]
            if before
            else None
            for k in _PREVIEW_FIELDS
        }
        if after["units_sold"] is None:
            after["units_sold"] = 0
        changes.append(
            {
                "action": "update" if previous else "insert",
                "key": key,
                "fact_id": previous.id if previous else None,
                "fact_updated_at": previous.updated_at if previous else None,
                "product_id": values["product_id"],
                "site": values["site_label"],
                "week": values["period_start_date"],
                "previous_vat_basis": previous.vat_basis if previous else None,
                "vat_basis": previous.vat_basis if previous and key in behind_newer else values["vat_basis"],
                "before": before,
                "after": after,
            }
        )
    whole, partial = plan_restated_rows(
        db,
        job_id=job.id,
        tenant_id=tenant_id,
        written_keys=set(incoming),
        restated=list(incoming.values()),
    )
    for chunk in _chunks(whole.keys() | partial.keys()):
        for fact in db.scalars(select(Fact).where(Fact.id.in_(chunk), Fact.tenant_id == tenant_id)):
            before = {k: getattr(fact, k) for k in _PREVIEW_FIELDS}
            fields = whole[fact.id] if fact.id in whole else partial[fact.id][0]
            after = {**before, **{k: 0 if k == "units_sold" else None for k in fields}}
            changes.append(
                {
                    "action": "retire" if fact.id in whole else "clear_figures",
                    "key": fact.source_key,
                    "fact_id": fact.id,
                    "fact_updated_at": fact.updated_at,
                    "product_id": fact.product_id,
                    "site": fact.site_label,
                    "week": fact.period_start_date,
                    "previous_vat_basis": fact.vat_basis,
                    "vat_basis": fact.vat_basis,
                    "before": before,
                    "after": None if fact.id in whole else after,
                }
            )
    changes.sort(key=lambda row: (row["action"] == "insert", row["week"], row["key"]))
    return changes, current, blocked


def _plan_file_period_changes(
    job: ImportJob, weeks_by_file: dict[str, set[date]]
) -> list[dict[str, Any]]:
    files = (job.staged_metadata or {}).get("cst_file_periods") or []
    filenames = Counter(f.get("filename") for f in files if isinstance(f, dict))
    changes = []
    for f in files:
        if not isinstance(f, dict) or f.get("excluded"):
            continue
        filename = f.get("filename")
        weeks = weeks_by_file.get(filename, set())
        if len(weeks) < 2 or filenames[filename] != 1:
            continue
        latest = max(weeks).isoformat()
        flags = f.get("flags") or []
        if f.get("period_start_date") != latest or _SINGLE_PERIOD_FLAGS.intersection(flags):
            changes.append(
                {"filename": filename, "before": f.get("period_start_date"), "after": latest}
            )
    return changes


def _apply_file_period_changes(job: ImportJob, changes: list[dict[str, Any]]) -> None:
    if not changes:
        return
    by_name = {c["filename"]: c["after"] for c in changes}
    meta = dict(job.staged_metadata or {})
    files = []
    for f in meta.get("cst_file_periods") or []:
        if not isinstance(f, dict) or f.get("filename") not in by_name or f.get("excluded"):
            files.append(f)
            continue
        latest = by_name[f["filename"]]
        files.append(
            {
                **f,
                "period_start_date": latest,
                "file_inferred": latest,
                "source": "row_periods",
                "flags": [
                    flag for flag in f.get("flags") or [] if flag not in _SINGLE_PERIOD_FLAGS
                ],
            }
        )
    meta["cst_file_periods"] = files
    flat = meta.get("customer_sellthrough_flat")
    if isinstance(flat, dict):
        old_warnings = {f"{name}: {flag}" for name in by_name for flag in _SINGLE_PERIOD_FLAGS}
        dates = [
            f["period_start_date"]
            for f in files
            if isinstance(f, dict) and f.get("period_start_date")
        ]
        meta["customer_sellthrough_flat"] = {
            **flat,
            "period_start_date": max(dates),
            "warnings": [
                warn for warn in flat.get("warnings") or [] if str(warn) not in old_warnings
            ],
        }
    job.staged_metadata = meta


def build_cst_residual_preview(db: Session, job: ImportJob) -> ResidualRecheck:
    """Read staging, catalogue and fact evidence. Leave the session's objects unchanged."""
    if (
        job.template_slug != "customer_sell_through"
        or job.stage != "loaded"
        or job_year_pending(job)
    ):
        raise CstRecheckError("Re-check is available for a loaded customer sell-through job.")
    customer_id = resolve_customer_id_for_job(db, job)
    if customer_id is None:
        raise CstRecheckError("This job has no resolved reporting customer.")
    tid = job.tenant_id or "default"
    cutoff = upload_day(job)
    decided = set(
        db.scalars(
            select(ImportEntityMappingCandidate.normalized_key).where(
                ImportEntityMappingCandidate.import_job_id == job.id,
                ImportEntityMappingCandidate.entity_type == CST_PRODUCT_ENTITY,
                ImportEntityMappingCandidate.status.in_(("resolved", "ignored")),
            )
        )
    )
    lines = db.scalars(
        select(Line)
        .where(
            Line.import_job_id == job.id,
            Line.resolved_customer_id == customer_id,
            Line.resolved_product_id.is_(None),
            Line.apply_status.is_(None),
            Line.fact_sellthrough_row_id.is_(None),
            Line.resolution_status == "unresolved",
        )
        .order_by(Line.source_row_number, Line.id)
    ).all()
    catalogue = _load_product_resolution_index_narrow(db, tenant_id=tid)
    aliases = load_customer_article_aliases(db, customer_id=customer_id)
    alias_cache: dict[tuple[str, date | None], int | None] = {}
    matches = {}
    ignored_count = 0
    for line in lines:
        if _product_token_key(line_primary_token(line)) in decided:
            ignored_count += 1
            continue
        product, tier, evidence = resolve_line_product(
            catalogue,
            line,
            session=db,
            customer_id=customer_id,
            article_aliases=aliases,
            alias_cache=alias_cache,
        )
        if product is not None:
            matches[line.id] = (line, product, tier, evidence)
    groups, behind_newer = group_with_loaded_lines(
        db,
        [m[0] for m in matches.values()],
        job_id=job.id,
        tid=tid,
        uploaded_on=cutoff,
        summary=ApplySummary(),
        resolved_product_ids={key: m[1] for key, m in matches.items()},
    )
    changes, current, blocked = _fact_changes(db, job, tid, groups, behind_newer, set(matches))
    selected = {
        line.id
        for key, group in groups.items()
        if key not in blocked
        for line in (*group["lines"], *group["duplicates"])
        if line.id in matches
    }
    accepted = {key: match for key, match in matches.items() if key in selected}
    by_token = Counter(
        line_primary_token(line) or "Unknown product"
        for line in lines
        if line.id not in selected and _product_token_key(line_primary_token(line)) not in decided
    )
    staged_periods = db.execute(
        select(Line.raw_row_payload["_cst_source_file"].astext, Line.period_start_date)
        .where(
            Line.import_job_id == job.id,
            Line.resolved_customer_id == customer_id,
            Line.period_start_date.is_not(None),
            Line.period_grain.is_distinct_from("month"),
        )
        .distinct()
    )
    weeks_by_file: dict[str, set[date]] = defaultdict(set)
    for filename, day in staged_periods:
        if cutoff is None or day <= cutoff:
            weeks_by_file[filename or job.file_name].add(monday_of_week(day))
    weeks = set().union(*weeks_by_file.values())
    file_period_changes = _plan_file_period_changes(job, weeks_by_file)
    received = set(
        db.scalars(
            select(CustomerCstReportSlot.week_start_date).where(
                CustomerCstReportSlot.customer_id == customer_id,
                CustomerCstReportSlot.status == "received",
            )
        )
    )
    missing_receipts = sorted(weeks - received) if len(weeks) > 1 else []
    cfg = db.scalar(
        select(CustomerReportConfig).where(CustomerReportConfig.customer_id == customer_id)
    )
    previous_date = cfg.last_report_received if cfg else None
    receipt_date = max(weeks) if len(weeks) > 1 else None
    if previous_date is not None and receipt_date is not None and receipt_date <= previous_date:
        receipt_date = None
    counts = Counter(row["action"] for row in changes)
    fingerprint_data = [
        job.id,
        [(key, product, tier, check) for key, (_, product, tier, check) in accepted.items()],
        [
            {k: v for k, v in g["values"].items() if k != "updated_at"}
            for key, g in groups.items()
            if key not in blocked
        ],
        changes,
        sorted((key, current[key].updated_at if key in current else None) for key in blocked),
        sorted(by_token.items()),
        ignored_count,
        previous_date,
        receipt_date,
        missing_receipts,
        file_period_changes,
    ]
    token = hashlib.sha256(
        json.dumps(_canonical_preview_value(fingerprint_data), sort_keys=True, default=str).encode()
    ).hexdigest()
    for row in changes:
        product = catalogue.products_by_id.get(row["product_id"])
        row["product"] = getattr(product, "sales_model_name", None) or getattr(product, "sku", None)
        row.pop("fact_updated_at")
    return ResidualRecheck(
        preview={
            "job_id": job.id,
            "token": token,
            "rows_to_load": len(accepted),
            "rows_still_held": len(lines) - ignored_count - len(accepted),
            "rows_with_steward_decisions": ignored_count,
            "rows_matching_but_blocked": len(matches) - len(accepted),
            "fact_changes": changes,
            "facts_to_insert": counts["insert"],
            "facts_to_update": counts["update"],
            "older_facts_to_retire": counts["retire"],
            "older_facts_to_partly_replace": counts["clear_figures"],
            "previous_last_report_received": previous_date,
            "last_report_received": receipt_date or previous_date,
            "report_weeks_to_mark_received": missing_receipts,
            "file_period_changes": file_period_changes,
            "held_products": [{"token": k, "rows": n} for k, n in by_token.most_common()],
        },
        matches=accepted,
        customer_id=customer_id,
        receipt_weeks=missing_receipts,
        last_report_received=receipt_date,
    )


def apply_confirmed_cst_residual_preview(
    db: Session, job: ImportJob, token: str, *, on_progress=None
) -> ApplySummary:
    """Revalidate and apply the exact reviewed changes in the caller's transaction."""
    plan = build_cst_residual_preview(db, job)
    if token != plan.preview["token"]:
        raise CstRecheckError(_REQUEST_ERROR)
    for line, product, tier, evidence in plan.matches.values():
        line.resolution_status = "resolved"
        line.resolved_product_id = product
        line.product_match_tier = tier
        line.product_identifier_check = evidence
    db.flush()
    summary = (
        apply_customer_sellthrough_staging(
            db,
            job.id,
            on_progress=on_progress,
            only_line_ids=set(plan.matches),
        )
        if plan.matches
        else ApplySummary()
    )
    if summary.errors:
        raise CstRecheckError(" · ".join(summary.errors))
    if summary.applied + summary.duplicate_lines != len(plan.matches):
        raise CstRecheckError(_REQUEST_ERROR)
    if plan.matches:
        upsert_cst_mapping_candidates(db, job.id)
    if plan.receipt_weeks or plan.last_report_received is not None:
        _upsert_customer_report_config(
            db,
            customer_id=plan.customer_id,
            period_start_date=plan.last_report_received,
            report_structure_type=STRUCTURE_FLAT,
        )
        for week in plan.receipt_weeks:
            mark_cst_report_slot_received(
                db,
                customer_id=plan.customer_id,
                period_start_date=week,
                import_job_id=job.id,
            )
    _apply_file_period_changes(job, plan.preview["file_period_changes"])
    return summary
