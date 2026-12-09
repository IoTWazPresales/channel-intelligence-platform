"""Allocate one confirmed detail sheet to the existing customer sell-through jobs."""

from __future__ import annotations

import hashlib
import io
import uuid
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models.import_distributor_si import CustomerSourceTokenAlias
from app.models.ingestion import ImportTemplate, SourceDefinition
from app.services.imports.cst_batch import (
    CST_TEMPLATE_SLUG,
    GROUP_SOURCE_ROW_COLUMN,
    create_cst_batch_job_sync,
)
from app.services.imports.cst_layouts import (
    _fallback_header_row,
    _first_samples,
    detect_mapping,
    layout_signature,
    normalize_header,
    upload_customer,
    upload_customer_query,
    validate_field_mapping,
)
from app.services.imports.parsers.customer_sell_through_flat import (
    _build_alias_index,
    _detect_header_row,
    _excel_engine_for_filename,
    _normalize_text,
)
from app.storage.local import get_storage_backend


class GroupReportError(ValueError):
    """A worksheet or allocation needs to be checked before creating jobs."""


def inspect_group_file(path: str, filename: str, options: dict[str, Any]) -> dict[str, Any]:
    try:
        return read_group_sheet(path, filename, options)
    except GroupReportError as exc:
        return {"error": str(exc)}


def customer_token(value: Any) -> str:
    return " ".join((_normalize_text(value) or "").split()).casefold()


def read_group_sheet(path: str, filename: str, options: dict[str, Any]) -> dict[str, Any]:
    """Read the selected sheet once, including the operator's row allocation."""
    raw = Path(path).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if options.get("digest") and options["digest"] != digest:
        raise GroupReportError("The file changed. Check the customer allocation again.")
    sheet = options.get("sheet")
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
        if sheet:
            raise GroupReportError("The selected worksheet is missing.")
        return {"sheets": sheets}
    if grid.empty:
        raise GroupReportError("The selected worksheet is empty.")

    expected = options.get("expected", {})
    header = options.get("header_row")
    if header is None:
        index = _detect_header_row(grid, _build_alias_index({}, expected))
        if index is None:
            index = _fallback_header_row(grid)
    else:
        index = int(header) - 1
    if index is None or not 0 <= index < len(grid):
        raise GroupReportError("Choose the row containing the column headings.")
    columns = [
        _normalize_text(value) or f"col_{pos}" for pos, value in enumerate(grid.iloc[index])
    ]
    if (
        len({name.casefold() for name in columns}) != len(columns)
        or GROUP_SOURCE_ROW_COLUMN in columns
    ):
        raise GroupReportError("The worksheet must have distinct column headings.")
    body = grid.iloc[index + 1 :].dropna(how="all").copy()
    body.columns = columns
    result: dict[str, Any] = {
        "sheets": sheets, "sheet": sheet, "digest": digest,
        "header_row": index + 1, "columns": columns, "samples": _first_samples(body, columns),
        "detected_mapping": {
            col: target for col, target in detect_mapping(columns, expected).items()
            if not target.endswith(("_ex_vat", "_inc_vat"))
        },
    }
    column = options.get("customer_column")
    if not column:
        return result
    if column not in columns:
        raise GroupReportError("Choose a customer column from this worksheet.")
    result["customer_column"] = column

    keys = body[column].map(customer_token)
    counts = Counter(keys)
    samples: dict[str, str] = {}
    for key, value in zip(keys, body[column], strict=True):
        samples.setdefault(key, _normalize_text(value) or "")
    result["groups"] = [
        {"token": key, "name": samples[key], "rows": count}
        for key, count in sorted(counts.items())
    ]
    if "allocations" in options:
        allocations = options["allocations"]
        if (
            not allocations
            or set(allocations) - (set(counts) - {""})
            or any(len(key) > 512 for key in allocations)
        ):
            raise GroupReportError("Review the customer names before submitting this file.")
        # Every original row goes to at most one partition. The CSV is an internal
        # input for the standard flat importer. Preserve physical source row numbers.
        body[GROUP_SOURCE_ROW_COLUMN] = body.index + 1
        picked = keys.map(allocations).dropna()
        result["partitions"] = {
            int(customer): part.to_csv(index=False, lineterminator="\n").encode("utf-8")
            for customer, part in body.loc[picked.index].groupby(picked, sort=False)
        }
    return result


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


def preview_allocations(
    db: Session, tenant_id: str, feed_name: str, report: dict[str, Any],
) -> None:
    source = _source(db, tenant_id, feed_name)
    memory = (source.column_mapping_memory or {}) if source else {}
    columns = report.get("columns")
    if columns:
        mapping = (memory.get("cst_group_layouts") or {}).get(layout_signature(columns))
        if mapping is not None:
            report["detected_mapping"] = {
                name: mapping[normalize_header(name)]
                for name in columns if normalize_header(name) in mapping
            }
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
        group["customer_id"] = candidate if candidate in customers else None


def create_group_jobs(
    db: Session, *, tenant_id: str, feed_name: str, filename: str, original: bytes,
    report: dict[str, Any], allocations: dict[str, int], field_mapping: dict[str, str],
    import_mode: str, sales_only: bool, stock_only: bool, confirmed_year: int | None,
    report_week: date | None = None,
) -> dict[str, Any]:
    if not feed_name.strip():
        raise ValueError("Name the report feed to reuse its customer mappings.")
    mapping = validate_field_mapping(report["columns"], field_mapping)
    if report["customer_column"] in mapping:
        raise ValueError("Use the customer column only for customer allocation.")
    has_period_column = "raw_period_ref" in mapping.values()
    if not has_period_column and report_week is None:
        raise ValueError("Map a Period column or enter the start date of the report week.")
    if report_week is not None and (has_period_column or report_week.weekday() != 0):
        raise ValueError("Choose one Monday for a file without a Period column.")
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
        normalize_header(name): target for name, target in mapping.items()
    }
    source.column_mapping_memory = {**memory, "cst_group_layouts": layouts}

    archive = get_storage_backend().save(f"imports/{uuid.uuid4().hex}/{filename}", original)
    groups = {group["token"]: group for group in report["groups"]}
    held = [group for token, group in groups.items() if token not in allocations]
    meta = {
        "filename": filename, "original_storage_key": archive, "original_size": len(original),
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
            field_mapping=mapping, import_mode=import_mode, sales_only=sales_only,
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
    db.commit()
    return {"jobs": outcomes, "group_count": len(outcomes), "held_rows": meta["held_rows"]}
