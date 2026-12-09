"""CST multi-file batch: capability grouping and unified job creation (DSI parity)."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.models.ingestion import ImportJob, RawFileMetadata, SourceDefinition
from app.storage.local import get_storage_backend
from app.utils.json_safe import to_jsonable

CST_TEMPLATE_SLUG = "customer_sell_through"
CST_CAPABLE_GROUP_SIGNATURE = "cst_capable"
CST_UNMAPPABLE_GROUP_SIGNATURE = "unmappable"
GROUP_SOURCE_ROW_COLUMN = "_cip_cst_source_row"

# Header tokens that indicate a flat CST sales sheet (case-insensitive).
_CST_SIGNAL_TOKENS = (
    "transaction week",
    "transaction month",
    "supplier code",
    "barcode",
    "sales",
    "order quantity gross",
    "qty sellable",
    "tsin",
    "selling price",
)


@dataclass(frozen=True)
class CstFilePreview:
    filename: str
    signature: str
    column_count: int
    sheet_count: int
    unmappable: bool
    unmappable_reason: str | None = None


@dataclass(frozen=True)
class CstBatchGroupPreview:
    signature: str
    files: list[CstFilePreview]


def cst_layout_signature(headers: list[str]) -> str:
    norms = [str(h).strip().lower() for h in headers if str(h).strip()]
    norms.sort()
    return hashlib.sha256(",".join(norms).encode("utf-8")).hexdigest()[:16]


def _headers_look_cst(headers: list[str]) -> bool:
    lowered = {str(h).strip().lower() for h in headers if str(h).strip()}
    if not lowered:
        return False
    hits = 0
    for tok in _CST_SIGNAL_TOKENS:
        if any(tok in h or h == tok for h in lowered):
            hits += 1
    has_product = any(
        any(p in h for p in ("barcode", "supplier code", "tsin", "product")) for h in lowered
    )
    has_qty_or_period = any(
        any(p in h for p in ("sales", "quantity", "qty", "week", "month", "period")) for h in lowered
    )
    return hits >= 2 and has_product and has_qty_or_period


def normalized_cst_header_signature(
    filename: str, raw_bytes: bytes
) -> tuple[str, int, int, bool, str | None]:
    """Diagnose a file: header fingerprint + CST-mappable flag."""
    from app.services.imports.cst_layouts import SNIFF_MAX_ROWS
    from app.services.imports.parsers.customer_sell_through_flat import (
        _normalize_text,
        _read_workbook_sheets,
    )

    try:
        # Only the first row of each sheet and the sheet count are used: read the top of each sheet.
        sheets = _read_workbook_sheets(raw_bytes, filename, max_rows=SNIFF_MAX_ROWS)
    except Exception:
        return ("unmappable", 0, 0, True, "parse_error")

    sheet_count = len(sheets)
    if not sheets:
        return ("unmappable", 0, 0, True, "empty")

    best_headers: list[str] = []
    for _name, raw in sheets:
        if raw is None or raw.empty:
            continue
        headers = [str(_normalize_text(c) or "").strip() for c in raw.iloc[0].tolist()]
        if _headers_look_cst(headers):
            best_headers = headers
            break
        if len(headers) > len(best_headers):
            best_headers = headers

    if not best_headers:
        return ("unmappable", 0, sheet_count, True, "empty")
    if not _headers_look_cst(best_headers):
        return (
            cst_layout_signature(best_headers),
            len(best_headers),
            sheet_count,
            True,
            "no_cst_headers",
        )
    return (cst_layout_signature(best_headers), len(best_headers), sheet_count, False, None)


def propose_cst_batch_groups(
    files: list[tuple[str, bytes]],
    *,
    signatures: list[tuple[str, int, int, bool, str | None]] | None = None,
) -> list[CstBatchGroupPreview]:
    """Group uploaded files by CST capability (read-only, no DB).

    All CST-capable files join one ``cst_capable`` group so one steward session covers
    multi-week flat CST batches. Unmappable files are listed separately. ``signatures`` (one
    ``normalized_cst_header_signature`` result per file, in the order of ``files``, read
    elsewhere) skips reading here.
    """
    if signatures is not None and len(signatures) != len(files):
        raise ValueError(f"{len(signatures)} signatures for {len(files)} files")
    previews: list[CstFilePreview] = []
    for index, (filename, raw_bytes) in enumerate(files):
        if signatures is not None:
            sig, col_count, sheet_count, unmappable, reason = signatures[index]
        else:
            sig, col_count, sheet_count, unmappable, reason = normalized_cst_header_signature(
                filename, raw_bytes
            )
        previews.append(
            CstFilePreview(
                filename=filename,
                signature=sig,
                column_count=col_count,
                sheet_count=sheet_count,
                unmappable=unmappable,
                unmappable_reason=reason,
            )
        )

    capable = [p for p in previews if not p.unmappable]
    unmappable_files = [p for p in previews if p.unmappable]
    groups: list[CstBatchGroupPreview] = []
    if capable:
        groups.append(CstBatchGroupPreview(signature=CST_CAPABLE_GROUP_SIGNATURE, files=capable))
    if unmappable_files:
        groups.append(
            CstBatchGroupPreview(signature=CST_UNMAPPABLE_GROUP_SIGNATURE, files=unmappable_files)
        )
    return groups


def _batch_job_display_name(filenames: list[str]) -> str:
    if not filenames:
        return "batch"
    if len(filenames) == 1:
        return filenames[0]
    if len(filenames) <= 3:
        return " + ".join(filenames)
    return f"{filenames[0]} +{len(filenames) - 1} more"


def create_cst_batch_job_sync(
    db: Session,
    *,
    source_id: int | None = None,
    filenames_and_bytes: list[tuple[str, bytes]],
    import_mode: str = "validate",
    sales_only: bool = False,
    stock_only: bool = False,
    confirmed_year: int | None = None,
    customer_id: int | None = None,
    field_mapping: dict[str, str] | None = None,
    layout_ids: list[int] | None = None,
    report_structure_type: str | None = None,
    process: bool = True,
    tenant_id: str = "default",
    group: dict[str, Any] | None = None,
    file_period_stamps: dict[str, str] | None = None,
) -> ImportJob:
    """Create one CST import job with N raw files; run process sync.

    ``process=False`` stores the files and the job (status ``pending``, stage ``uploaded``) and
    returns without parsing: the upload endpoint then hands the job to the worker
    (``imports.process_job``), which runs the same ``process_import_job_sync`` off the API's event
    loop.
    ``sales_only`` (N-0110): the operator marked the upload as units without on-hand.
    ``stock_only`` (N-0111): on-hand without units sold; it never wipes sales.
    ``confirmed_year`` (N-0111): the year of week numbers that carry none.

    A customer upload (N-0111, Warren 2026-10-16) passes ``customer_id`` and no source: the job hangs
    on the one internal source, carries the customer, and uses the saved layout's ``field_mapping`` and
    ``report_structure_type``. ``source_id`` alone is the former path (tests, scripts).
    """
    if not filenames_and_bytes:
        raise ValueError("create_cst_batch_job_sync requires at least one file")

    if source_id is None:
        if customer_id is None:
            raise ValueError("create_cst_batch_job_sync needs a customer_id or a source_id")
        from app.services.imports.cst_layouts import get_or_create_anchor_source

        source_id = int(get_or_create_anchor_source(db, tenant_id).id)
    source = db.scalar(
        select(SourceDefinition)
        .options(joinedload(SourceDefinition.import_template))
        .where(SourceDefinition.id == source_id)
    )
    if not source or not source.is_active:
        raise ValueError("Unknown or inactive source_id")
    tpl = source.import_template
    if not tpl or tpl.slug != CST_TEMPLATE_SLUG:
        raise ValueError("CST batch jobs require customer_sell_through source")

    filenames = [fn for fn, _ in filenames_and_bytes]
    # file_name must keep a real extension — pipeline read_tabular sniffs job.file_name.
    job = ImportJob(
        tenant_id=source.tenant_id,
        source_id=source_id,
        template_slug=tpl.slug,
        import_mode=import_mode,
        status="pending",
        stage="uploaded",
        file_name=filenames[0],
        content_type=None,
        field_mapping=to_jsonable(dict(field_mapping)) if field_mapping else None,
    )
    db.add(job)
    db.flush()

    sm = dict(job.staged_metadata or {})
    sm["cst_multi_file"] = len(filenames_and_bytes) > 1
    sm["cst_batch_filenames"] = filenames
    sm["cst_batch_display_name"] = _batch_job_display_name(filenames)
    sm.setdefault("report_structure_type", report_structure_type or "flat")
    if customer_id is not None:
        sm["customer_id"] = int(customer_id)
    if layout_ids:
        sm["cst_layout_ids"] = [int(i) for i in layout_ids]
    if sales_only:
        sm["cst_sales_only"] = True
    if stock_only:
        sm["cst_stock_only"] = True
    if confirmed_year:
        sm["cst_confirmed_year"] = int(confirmed_year)
    if file_period_stamps:
        sm["cst_file_period_stamps"] = file_period_stamps
    if group is not None:
        sm["cst_group_upload"] = group
        sm["cst_batch_display_name"] = group["filename"]
    job.staged_metadata = to_jsonable(sm)
    db.add(job)

    storage = get_storage_backend()
    for filename, raw_bytes in filenames_and_bytes:
        key = f"imports/{uuid.uuid4().hex}/{filename}"
        storage.save(key, raw_bytes, None)
        db.add(
            RawFileMetadata(
                job_id=job.id,
                storage_key=key,
                byte_size=len(raw_bytes),
                checksum=None,
            )
        )
    if group is not None:
        db.add(RawFileMetadata(
            job_id=job.id, storage_key=group["original_storage_key"],
            byte_size=group["original_size"], checksum=group["digest"],
        ))
        db.flush()
        return job
    db.commit()
    db.refresh(job)
    if not process:
        return job

    from app.ingestion.pipeline import process_import_job_sync

    process_import_job_sync(db, job.id)
    refreshed = db.get(ImportJob, job.id)
    if refreshed is None:
        raise RuntimeError("CST batch job missing after process")
    return refreshed


def batch_groups_preview_to_dict(groups: list[CstBatchGroupPreview]) -> list[dict[str, Any]]:
    from app.services.imports.parsers.customer_sell_through_grain import suggest_year_from_names

    return [
        {
            "signature": g.signature,
            "files": [
                {
                    "filename": f.filename,
                    "signature": f.signature,
                    "column_count": f.column_count,
                    "sheet_count": f.sheet_count,
                    "unmappable": f.unmappable,
                    "unmappable_reason": f.unmappable_reason,
                    # N-0111: the year the file name states, to pre-fill the confirmed year.
                    "suggested_year": suggest_year_from_names(f.filename),
                }
                for f in g.files
            ],
        }
        for g in groups
    ]


def list_raw_files_for_job(db: Session, job_id: int) -> list[RawFileMetadata]:
    return list(
        db.scalars(
            select(RawFileMetadata)
            .where(RawFileMetadata.job_id == job_id)
            .order_by(RawFileMetadata.id.asc())
        ).all()
    )


def get_cst_excluded_filenames(job: ImportJob) -> set[str]:
    sm = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    raw = sm.get("cst_excluded_files")
    if not isinstance(raw, list):
        return set()
    return {str(x) for x in raw if str(x).strip()}


def get_cst_file_period_stamps(job: ImportJob) -> dict[str, str]:
    """filename → ISO date string steward override."""
    sm = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    raw = sm.get("cst_file_period_stamps")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        ks = str(k).strip()
        vs = str(v).strip() if v is not None else ""
        if ks and vs:
            out[ks] = vs[:10]
    return out
