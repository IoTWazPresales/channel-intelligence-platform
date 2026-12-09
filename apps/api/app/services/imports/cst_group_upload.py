"""Stage and allocate a group workbook through the existing sell-through jobs."""

from __future__ import annotations

import hashlib
import io
import uuid
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models.import_distributor_si import CustomerSourceTokenAlias, ImportEntityMappingCandidate
from app.models.ingestion import ImportJob, ImportTemplate, RawFileMetadata, SourceDefinition
from app.services.imports.cst_batch import (
    CST_TEMPLATE_SLUG,
    GROUP_SOURCE_ROW_COLUMN,
    create_cst_batch_job_sync,
)
from app.services.imports.cst_layouts import (
    _first_samples,
    detect_mapping,
    layout_signature,
    normalize_header,
    upload_customer,
    upload_customer_query,
    validate_field_mapping,
)
from app.services.imports.parsers.customer_sell_through_flat import (
    _excel_engine_for_filename,
    _normalize_text,
)
from app.storage.local import get_storage_backend

GROUP_INTAKE = "cst_group_intake"
CST_CUSTOMER_ENTITY = "cst_customer_token"
_CUSTOMER_HEADERS = {
    "customer",
    "customer name",
    "customer code",
    "retailer",
    "retailer name",
    "chain",
    "chain name",
}
_SAMPLE_ROWS = 30


class GroupReportError(ValueError):
    """A worksheet or allocation needs to be checked before creating jobs."""


def customer_token(value: Any) -> str:
    token = " ".join((_normalize_text(value) or "").split()).casefold()
    return token if len(token) <= 512 else f"long:{hashlib.sha256(token.encode()).hexdigest()}"


def _read_group_bytes(
    raw: bytes, filename: str, sheet: str, header_row: int, customer_column: str,
) -> dict[str, Any]:
    digest = hashlib.sha256(raw).hexdigest()
    if filename.lower().endswith(".csv"):
        sheets = ["Sheet1"]
        grid = (
            pd.read_csv(io.BytesIO(raw), header=None, dtype=object)
            if sheet == "Sheet1" else None
        )
    else:
        engine = _excel_engine_for_filename(filename)
        if engine is None:
            raise GroupReportError("Use a CSV or Excel workbook.")
        with pd.ExcelFile(io.BytesIO(raw), engine=engine) as book:
            sheets = book.sheet_names
            grid = book.parse(sheet, header=None, dtype=object) if sheet in sheets else None
    if grid is None:
        raise GroupReportError("The selected worksheet is missing.")
    if grid.empty:
        raise GroupReportError("The selected worksheet is empty.")

    index = header_row - 1
    if not 0 <= index < len(grid):
        raise GroupReportError("Choose the row containing the column headings.")
    columns = _column_names(grid.iloc[index])
    body = grid.iloc[index + 1 :].dropna(how="all").copy()
    body.columns = columns
    result: dict[str, Any] = {
        "sheets": sheets, "sheet": sheet, "digest": digest,
        "header_row": header_row, "columns": columns, "customer_column": customer_column,
    }
    if customer_column not in columns:
        raise GroupReportError("Choose a customer column from this worksheet.")

    keys = body[customer_column].map(customer_token)
    counts = Counter(keys)
    samples: dict[str, str] = {}
    for key, value in zip(keys, body[customer_column], strict=True):
        samples.setdefault(key, _normalize_text(value) or "")
    result["groups"] = [
        {"token": key, "name": samples[key], "rows": count}
        for key, count in sorted(counts.items())
    ]
    # Preserve the original row number across staging and child allocations.
    body[GROUP_SOURCE_ROW_COLUMN] = body.index + 1
    result["staged_csv"] = body.to_csv(index=False, lineterminator="\n").encode("utf-8")
    return result


def _partition(body, keys, allocations):
    picked = keys.map(allocations).dropna()
    return {
        int(customer): part.to_csv(index=False, lineterminator="\n").encode("utf-8")
        for customer, part in body.loc[picked.index].groupby(picked, sort=False)
    }


def _column_names(row) -> list[str]:
    columns = [_normalize_text(value) or f"col_{pos}" for pos, value in enumerate(row)]
    if (
        len({name.casefold() for name in columns}) != len(columns)
        or GROUP_SOURCE_ROW_COLUMN in columns
    ):
        raise GroupReportError("The worksheet must have distinct column headings.")
    return columns


def _feed_code(feed_name: str) -> str:
    key = hashlib.sha256(customer_token(feed_name).encode()).hexdigest()[:32]
    return f"cst_group_{key}"


def _source(db: Session, tenant_id: str, feed_name: str) -> SourceDefinition | None:
    return db.scalar(select(SourceDefinition).where(
        SourceDefinition.tenant_id == tenant_id,
        SourceDefinition.code == _feed_code(feed_name),
    ))


def _aliases(db: Session, tenant_id: str, source: SourceDefinition | None):
    if source is None:
        return {}
    return {row.normalized_token: row for row in db.scalars(select(CustomerSourceTokenAlias).where(
        CustomerSourceTokenAlias.tenant_id == tenant_id,
        CustomerSourceTokenAlias.source_definition_id == source.id,
        CustomerSourceTokenAlias.distributor_id.is_(None),
        CustomerSourceTokenAlias.status == "approved",
    ))}


def _suggest_allocations(
    db: Session, tenant_id: str, feed_name: str, report: dict[str, Any],
) -> None:
    source = _source(db, tenant_id, feed_name)
    if not report.get("groups"):
        return
    aliases = _aliases(db, tenant_id, source)
    customers: dict[int, str] = {}
    exact: dict[str, set[int]] = defaultdict(set)
    for customer in db.scalars(upload_customer_query(tenant_id)):
        customers[customer.id] = customer.name
        for value in (customer.code, customer.name):
            exact[customer_token(value)].add(customer.id)
    for group in report.get("groups", []):
        token = group["token"]
        alias = aliases.get(token)
        hits = exact.get(token, set())
        candidate = alias.customer_id if alias else next(iter(hits)) if len(hits) == 1 else None
        group["customer_id"] = candidate if candidate in customers and token else None
        group["remembered"] = alias is not None and group["customer_id"] is not None
        group["suggestions"] = [
            {"dim_id": cid, "label": customers[cid], "score": 1.0, "reason": "exact_customer"}
            for cid in sorted(hits) if token
        ]


def _create_group_jobs(
    db: Session, *, parent: ImportJob, feed_name: str,
    report: dict[str, Any], allocations: dict[str, int], field_mapping: dict[str, str],
    sales_only: bool, stock_only: bool, confirmed_year: int | None,
    report_week: date | None = None,
) -> dict[str, Any]:
    tenant_id, filename = parent.tenant_id, parent.file_name
    customers = {cid: upload_customer(db, cid, tenant_id) for cid in report["partitions"]}
    if any(customer.id != cid for cid, customer in customers.items()):
        raise ValueError("A customer changed. Check the allocation again.")

    # Serialize feed creation and updates to its approved customer aliases.
    lock = f"{tenant_id}:{_feed_code(feed_name)}"
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:feed))"), {"feed": lock})
    source = _source(db, tenant_id, feed_name)
    if source is None:
        template = db.scalar(select(ImportTemplate).where(ImportTemplate.slug == CST_TEMPLATE_SLUG))
        if template is None:
            raise ValueError("The customer sell-through import template is missing.")
        source = SourceDefinition(
            tenant_id=tenant_id, import_template_id=template.id, code=_feed_code(feed_name),
            name=feed_name.strip(), source_kind="file", is_active=True, is_hidden=True,
        )
        db.add(source)
        db.flush()
    memory = dict(source.column_mapping_memory or {})
    layouts = dict(memory.get("cst_group_layouts") or {})
    layouts[layout_signature(report["columns"])] = {
        normalize_header(name): target for name, target in field_mapping.items()
    }
    source.column_mapping_memory = {
        **memory, "cst_group_layouts": layouts,
        GROUP_INTAKE: {key: report[key] for key in ("sheet", "header_row", "customer_column")},
    }
    groups = {group["token"]: group for group in report["groups"]}
    held = [group for token, group in groups.items() if token not in allocations]
    meta = {
        "filename": filename,
        "original_storage_key": report["original_key"],
        "original_size": report["original_size"],
        "digest": report["digest"], "sheet": report["sheet"], "header_row": report["header_row"],
        "held_rows": sum(group["rows"] for group in held), "held_customers": held,
    }
    aliases = _aliases(db, tenant_id, source)
    outcomes = []
    for cid, partition in report["partitions"].items():
        tokens = [token for token, target in allocations.items() if target == cid]
        job = create_cst_batch_job_sync(
            db, source_id=source.id, customer_id=cid,
            filenames_and_bytes=[(f"{Path(filename).stem}.csv", partition)],
            field_mapping=field_mapping, import_mode="validate", sales_only=sales_only,
            stock_only=stock_only, confirmed_year=confirmed_year, process=False,
            group={**meta, "customer_column": report["customer_column"], "customer_tokens": tokens},
            file_period_stamps={filename: report_week.isoformat()} if report_week else None,
        )
        for token in tokens:
            alias = aliases.get(token)
            if alias is None:
                alias = CustomerSourceTokenAlias(
                    tenant_id=tenant_id, source_definition_id=source.id, normalized_token=token,
                    raw_token=groups[token]["name"][:512], status="approved",
                )
            alias.customer_id = cid
            alias.created_from_import_job_id = job.id
            db.add(alias)
        outcomes.append({
            "outcome": "created", "import_job_id": job.id, "status": job.status, "stage": job.stage,
            "filenames": [f"{filename} ({customers[cid].name})"],
        })
    return {"jobs": outcomes, "group_count": len(outcomes), "held_rows": meta["held_rows"]}


def create_group_intake(
    db: Session, tenant_id: str, feed_name: str, filename: str, raw: bytes, *,
    sales_only: bool, stock_only: bool, confirmed_year: int | None,
) -> ImportJob:
    from app.services.imports.cst_layouts import get_or_create_anchor_source

    anchor = get_or_create_anchor_source(db, tenant_id)
    original_key = get_storage_backend().save(f"imports/{uuid.uuid4().hex}/{filename}", raw)
    job = ImportJob(
        source_id=anchor.id, tenant_id=tenant_id, file_name=filename,
        template_slug=CST_TEMPLATE_SLUG, import_mode="validate",
        staged_metadata={GROUP_INTAKE: {
            "feed_name": feed_name, "original_key": original_key, "original_size": len(raw),
            "sales_only": sales_only, "stock_only": stock_only, "confirmed_year": confirmed_year,
        }},
    )
    db.add(job)
    db.flush()
    db.add(RawFileMetadata(job_id=job.id, storage_key=original_key, byte_size=len(raw)))
    db.commit()
    return job


def _group_sheets(raw: bytes, filename: str) -> list[str]:
    if filename.lower().endswith(".csv"):
        return ["Sheet1"]
    engine = _excel_engine_for_filename(filename)
    if engine is None:
        raise GroupReportError("Use a CSV or Excel workbook.")
    with pd.ExcelFile(io.BytesIO(raw), engine=engine) as book:
        return book.sheet_names


def preview_group_columns(
    storage_key: str, filename: str, sheet: str, header_row: int | None,
    expected: dict, memory: dict,
) -> dict:
    """Read bounded examples from the chosen worksheet of the stored workbook."""
    raw = get_storage_backend().read(storage_key)
    limit = (header_row or _SAMPLE_ROWS) + _SAMPLE_ROWS
    if filename.lower().endswith(".csv") and sheet == "Sheet1":
        sample = pd.read_csv(io.BytesIO(raw), header=None, dtype=object, nrows=limit)
    else:
        engine = _excel_engine_for_filename(filename)
        if engine is None:
            raise GroupReportError("Choose a worksheet from the uploaded file.")
        with pd.ExcelFile(io.BytesIO(raw), engine=engine) as book:
            sample = book.parse(sheet, header=None, dtype=object, nrows=limit)
    if sample.empty:
        raise GroupReportError("The selected worksheet is empty.")

    saved = memory.get(GROUP_INTAKE) or {}
    if header_row is None:
        options = []
        for pos, row in enumerate(sample.head(_SAMPLE_ROWS).itertuples(index=False, name=None)):
            columns = [_normalize_text(value) or f"col_{i}" for i, value in enumerate(row)]
            customer = any(normalize_header(col) in _CUSTOMER_HEADERS for col in columns)
            options.append((len(detect_mapping(columns, expected)) + 3 * customer, pos))
        header_row = max(options, key=lambda item: item[0])[1] + 1
        saved_header = saved.get("header_row") if saved.get("sheet") == sheet else None
        if saved_header and 1 <= saved_header <= len(sample):
            candidates = sample.iloc[saved_header - 1].values
            if saved.get("customer_column") in candidates:
                header_row = saved_header
    if not 1 <= header_row <= len(sample):
        raise GroupReportError("Choose the row containing the column headings.")
    columns = _column_names(sample.iloc[header_row - 1])
    body = sample.iloc[header_row:].copy()
    body.columns = columns
    choices = [col for col in columns if normalize_header(col) in _CUSTOMER_HEADERS]
    customer_column = choices[0] if len(choices) == 1 else None
    if saved.get("sheet") == sheet and saved.get("customer_column") in columns:
        customer_column = saved["customer_column"]
    saved_fields = (memory.get("cst_group_layouts") or {}).get(layout_signature(columns))
    if saved_fields is not None:
        mapping = {
            col: saved_fields[normalize_header(col)] for col in columns
            if normalize_header(col) in saved_fields
        }
    else:
        mapping = {
            col: target for col, target in detect_mapping(columns, expected).items()
            if not target.endswith(("_ex_vat", "_inc_vat"))
        }
    return {
        "sheet": sheet, "header_row": header_row, "columns": columns,
        "samples": _first_samples(body, columns), "customer_column": customer_column,
        "field_mapping": mapping, "saved_layout": saved_fields is not None,
    }


def group_sheet_memory(db: Session, job: ImportJob) -> dict:
    state = job.staged_metadata[GROUP_INTAKE]
    source = _source(db, job.tenant_id, state["feed_name"])
    return (source.column_mapping_memory or {}) if source else {}


def save_group_state(job: ImportJob, state: dict) -> None:
    job.staged_metadata = {**(job.staged_metadata or {}), GROUP_INTAKE: state}


def stage_group_intake(db: Session, job: ImportJob, raw: bytes, on_progress=None) -> bool:
    state = dict(job.staged_metadata[GROUP_INTAKE])
    if state.get("staged_key"):
        return True
    layout = state.get("layout_override")
    if not layout or not state.get("layout_confirmed"):
        if on_progress:
            on_progress("processing_rows", "Listing worksheets", 0, 0)
        sheets = _group_sheets(raw, job.file_name)
        saved = group_sheet_memory(db, job).get(GROUP_INTAKE) or {}
        save_group_state(job, {
            **state, "sheets": sheets, "preferred_sheet": saved.get("sheet"), "needs_layout": True,
        })
        return False

    if on_progress:
        on_progress("processing_rows", "Reading customer rows", 0, 0)
    report = _read_group_bytes(raw, job.file_name, **layout)
    validate_group_columns({**state, **report})
    _suggest_allocations(db, job.tenant_id, state["feed_name"], report)
    payload = report.pop("staged_csv")
    key = get_storage_backend().save(f"imports/{uuid.uuid4().hex}/group-detail.csv", payload)
    db.add(RawFileMetadata(job_id=job.id, storage_key=key, byte_size=len(payload)))
    for group in report.pop("groups"):
        suggestions = group["suggestions"]
        remembered = group["remembered"]
        candidate = ImportEntityMappingCandidate(
            import_job_id=job.id,
            source_definition_id=job.source_id,
            entity_type=CST_CUSTOMER_ENTITY,
            normalized_key=group["token"], row_count=group["rows"],
            sample_raw_values=[group["name"]] if group["name"] else [],
            status="resolved" if remembered else "needs_review",
            suggested_entity_id=group["customer_id"],
            match_reason=(
                "approved_alias" if remembered else "exact_customer" if suggestions else None
            ),
            confidence_score=1 if remembered or len(suggestions) == 1 else None,
            context={"suggestions": suggestions},
        )
        db.add(candidate)
    save_group_state(job, {
        **state, **report, "needs_layout": False, "staged_key": key,
    })
    return True


def group_customers(db: Session, job_id: int) -> list[ImportEntityMappingCandidate]:
    return list(db.scalars(select(ImportEntityMappingCandidate).where(
        ImportEntityMappingCandidate.import_job_id == job_id,
        ImportEntityMappingCandidate.entity_type == CST_CUSTOMER_ENTITY,
    ).order_by(ImportEntityMappingCandidate.id)))


def validate_group_review(state: dict) -> tuple[dict, date | None]:
    if not state.get("staged_key"):
        raise GroupReportError("Choose the workbook layout before creating customer jobs.")
    return validate_group_columns(state)


def validate_group_columns(state: dict) -> tuple[dict, date | None]:
    mapping = validate_field_mapping(state["columns"], state.get("field_mapping") or {})
    if state.get("customer_column") in mapping:
        raise GroupReportError("Use the customer column only for customer allocation.")
    week = date.fromisoformat(state["report_week"]) if state.get("report_week") else None
    if "raw_period_ref" not in mapping.values() and week is None:
        raise GroupReportError("Map a Period column or enter the start date of the report week.")
    if week is not None and ("raw_period_ref" in mapping.values() or week.weekday() != 0):
        raise GroupReportError("Choose one Monday for a file without a Period column.")
    return mapping, week


def prepare_group_children(db: Session, job: ImportJob) -> list[dict]:
    """Create the existing customer-scoped validation jobs in one transaction."""
    state = job.staged_metadata[GROUP_INTAKE]
    if state.get("children"):
        return state["children"]
    mapping, week = validate_group_review(state)
    candidates = group_customers(db, job.id)
    if any(c.status not in {"resolved", "ignored"} for c in candidates):
        raise GroupReportError("Map or ignore the remaining customers in the steward first.")
    allocations = {
        c.normalized_key: c.suggested_entity_id
        for c in candidates if c.status == "resolved" and c.suggested_entity_id is not None
    }
    if not allocations:
        raise GroupReportError("Map at least one customer before creating customer jobs.")
    data = get_storage_backend().read(state["staged_key"])
    frame = pd.read_csv(io.BytesIO(data), dtype=object)
    keys = frame[state["customer_column"]].map(customer_token)
    report = {
        **state,
        "groups": [
            {
                "token": c.normalized_key,
                "name": (c.sample_raw_values or [""])[0],
                "rows": c.row_count,
            }
            for c in candidates
        ],
        "partitions": _partition(frame, keys, allocations),
    }
    outcome = _create_group_jobs(
        db, parent=job, feed_name=state["feed_name"],
        report=report, allocations=allocations, field_mapping=mapping,
        sales_only=state["sales_only"], stock_only=state["stock_only"],
        confirmed_year=state["confirmed_year"], report_week=week,
    )
    children = [
        {"id": item["import_job_id"], "label": item["filenames"][0]} for item in outcome["jobs"]
    ]
    save_group_state(job, {**state, "children": children, "held_rows": outcome["held_rows"]})
    db.commit()
    return children


def finish_group_apply(db: Session, job: ImportJob, on_progress) -> dict:
    from app.ingestion.pipeline import process_import_job_sync
    from app.services.imports.cst_apply_sync import run_cst_apply_sync
    from app.services.imports.import_job_background_metadata import (
        persist_clear_background_task_metadata,
    )

    apply_rows = bool(job.staged_metadata[GROUP_INTAKE].get("apply_requested"))
    children = prepare_group_children(db, job)
    failures = []
    loaded = 0
    for index, child in enumerate(children, start=1):
        label = "Applying sell-through" if apply_rows else "Validating customer rows"
        on_progress("processing_rows", label, index - 1, len(children))
        existing = db.get(ImportJob, child["id"])
        if existing is None or existing.status == "running":
            failures.append(child["label"])
        elif apply_rows:
            result = run_cst_apply_sync(db, child["id"])
            if result["outcome"] != "loaded":
                failures.append(f"{child['label']}: {result.get('error') or 'apply failed'}")
            loaded += result.get("applied", 0)
        else:
            if existing.stage not in {"validated", "loaded"}:
                existing = process_import_job_sync(db, child["id"])
            if existing.stage not in {"validated", "loaded"}:
                reason = existing.error_summary or "validation failed"
                failures.append(f"{child['label']}: {reason}")
    state = job.staged_metadata[GROUP_INTAKE]
    save_group_state(job, {
        **state, "children_validated": (not failures) if not apply_rows else True,
        "apply_requested": False, "applied": apply_rows and not failures,
        "rows_applied": state.get("rows_applied", 0) + loaded,
    })
    job.status = "completed_with_errors" if failures else "completed"
    job.stage = "loaded" if apply_rows and not failures else "validated"
    job.completed_at = datetime.now(UTC)
    job.error_summary = f"Could not process: {', '.join(failures)}" if failures else None
    persist_clear_background_task_metadata(db, job)
    db.commit()
    on_progress("done", "Done", len(children), len(children))
    return {
        "id": job.id, "outcome": "failed" if failures else job.stage,
        "customer_jobs": children, "applied": loaded,
    }
