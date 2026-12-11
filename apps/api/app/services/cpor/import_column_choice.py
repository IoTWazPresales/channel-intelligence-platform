"""Column mapping step for the two CPOR Import Centre types (historical cases, payment evidence).

The stored mapping profile still names each field's header aliases. In the Import Centre the steward
sees the file's headers, confirms or changes which header feeds each field, and that choice is saved
on the job (``staged_metadata["cpor_column_choice"]``, header -> field). On validate the existing
parser reads the profile with the job's choice in place of the aliases. The profile itself is not
written (sheet roles and remembered aliases stay the profile's).

Not a parser: header reading lives in each importer's own parser module.
"""

from __future__ import annotations

from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ingestion import ImportJob, RawFileMetadata
from app.services.imports.template_definitions import IMPORT_TEMPLATE_ROWS

COLUMN_CHOICE_KEY = "cpor_column_choice"

HeaderNormalizer = Callable[[str | None], str]


def job_column_choice(job: ImportJob) -> dict[str, str] | None:
    """The job's saved header -> field choice, or None when the steward has not saved one."""
    raw = (job.staged_metadata or {}).get(COLUMN_CHOICE_KEY)
    if not isinstance(raw, dict):
        return None
    return {str(h): str(c) for h, c in raw.items() if str(h).strip() and str(c).strip()}


def profile_with_column_choice(profile: dict[str, Any], choice: dict[str, str] | None) -> dict[str, Any]:
    """Profile whose column map uses exactly the chosen headers (each field: the headers mapped to it)."""
    if choice is None:
        return profile
    fields = list((profile.get("column_map_json") or {}).keys())
    column_map = {field: [h for h, c in choice.items() if c == field] for field in fields}
    return {**profile, "column_map_json": column_map}


def required_fields(template_slug: str) -> list[str]:
    """Fields the import type marks required (``IMPORT_TEMPLATE_ROWS`` expected_columns)."""
    row = next((r for r in IMPORT_TEMPLATE_ROWS if r["slug"] == template_slug), None)
    expected = (row or {}).get("expected_columns") or {}
    return [k for k, meta in expected.items() if isinstance(meta, dict) and meta.get("required")]


def draft_from_profile(
    headers: list[str], column_map: dict[str, list[str]], normalize: HeaderNormalizer
) -> dict[str, str]:
    """Header -> field as the profile's aliases would read the file.

    Every alias found is kept, in alias order: sheets of one workbook name a field differently
    (Disti "Disti System Cost", Reseller "Dealer System Cost"), and the parser picks per sheet the first
    of a field's headers that the sheet has, exactly as it does with the profile's alias list.
    """
    norm = {h: normalize(h) for h in headers}
    out: dict[str, str] = {}
    for field, aliases in column_map.items():
        for alias in aliases or []:
            want = normalize(alias)
            for h in headers:
                if norm[h] == want and h not in out:
                    out[h] = field
    return out


def column_choice_errors(
    choice: dict[str, str], *, headers: list[str], fields: list[str], required: list[str]
) -> list[dict[str, str]]:
    """Problems that stop the choice being saved (same codes the parsers block on)."""
    errors: list[dict[str, str]] = []
    header_set = set(headers)
    field_set = set(fields)
    for h, c in choice.items():
        if h not in header_set:
            errors.append({"code": "unknown_header", "message": f"{h!r} is not a column in this file"})
        if c not in field_set:
            errors.append({"code": "unknown_field", "message": f"{c!r} is not a field of this import type"})
    # Several headers may feed one field: they are alternatives (per sheet the first one present is read),
    # the same as the profile's alias list. The panel warns "also mapped from" without blocking.
    seen = set(choice.values())
    for field in required:
        if field not in seen:
            errors.append({"code": f"missing_{field}", "message": f"Map a column to {field}"})
    return errors


def column_choice_editable(job: ImportJob) -> bool:
    """Editable before the first validate, or after a validate that failed before staging rows."""
    stage = (job.stage or "").strip().lower()
    status = (job.status or "").strip().lower()
    # A queued or running validate writes staged_metadata; saving a mapping then would race it.
    if status in ("running", "queued") or (status == "pending" and stage != "uploaded"):
        return False
    return stage == "uploaded" or (stage == "failed" and status == "failed")


def load_job_file_bytes(db: Session, job_id: int) -> bytes | None:
    """Bytes of the job's first stored file (same read as ``process_import_job_sync``)."""
    from app.storage.local import get_storage_backend

    raw = db.scalar(
        select(RawFileMetadata).where(RawFileMetadata.job_id == job_id).order_by(RawFileMetadata.id.asc())
    )
    if raw is None:
        return None
    return get_storage_backend().read(raw.storage_key)


def mapping_state_payload(
    job: ImportJob,
    *,
    sheets: list[dict[str, Any]],
    profile: dict[str, Any],
    field_labels: dict[str, str],
    normalize: HeaderNormalizer,
) -> dict[str, Any]:
    """Response for ``GET …/mapping-state``: headers, samples, draft and the fields to map to."""
    headers: list[str] = []
    samples: dict[str, list[str]] = {}
    for sheet in sheets:
        for h in sheet.get("headers") or []:
            if h not in samples:
                headers.append(h)
                samples[h] = []
            for v in (sheet.get("samples") or {}).get(h) or []:
                if len(samples[h]) < 5 and v not in samples[h]:
                    samples[h].append(v)
    column_map: dict[str, list[str]] = dict(profile.get("column_map_json") or {})
    saved = job_column_choice(job)
    draft = (
        {h: c for h, c in saved.items() if h in samples}
        if saved is not None
        else draft_from_profile(headers, column_map, normalize)
    )
    required = required_fields(job.template_slug or "")
    fields = list(column_map.keys())
    return {
        "job_id": int(job.id),
        "template_slug": job.template_slug,
        "stage": job.stage,
        "status": job.status,
        "editable": column_choice_editable(job),
        "saved": saved is not None,
        "profile_code": profile.get("profile_code"),
        "profile_name": profile.get("display_name"),
        "sheets": [
            {"sheet": s.get("sheet"), "role": s.get("role"), "header_count": len(s.get("headers") or [])}
            for s in sheets
        ],
        "file_headers": headers,
        "column_samples": samples,
        "draft": draft,
        "targets": [
            {"value": f, "label": field_labels.get(f, f.replace("_", " ")), "required": f in required}
            for f in fields
        ],
        "required_fields": required,
        "blocking_errors": column_choice_errors(draft, headers=headers, fields=fields, required=required),
    }
