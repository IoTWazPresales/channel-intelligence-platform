"""Set-based staging upsert for payment-evidence import."""

from __future__ import annotations

from collections import Counter
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.cpor_historical import ImportCporHistoricalTokenSurrogate
from app.models.cpor_payment import ImportCporPaymentStagingLine
from app.models.ingestion import ImportJob
from app.services.cpor.historical_import.ignored_names import (
    NEW_CASE_KEY,
    PAYMENTS,
    ignored_entities,
    with_ignores,
)
from app.services.cpor.historical_import.product_versions import UNMATCHED_KEY
from app.services.cpor.historical_import.resolve import CARRIED_FROM_JOBS_KEY
from app.services.cpor.historical_import.token_surrogate import surrogate_key

_UPSERT_COLS = (
    "import_job_id",
    "source_row_number",
    "sheet_name",
    "external_case_code",
    "credit_note_id",
    "case_status_raw",
    "payment_status_raw",
    "payment_status",
    "payment_date",
    "amount",
    "currency_code",
    "customer_token",
    "distributor_token",
    "description",
    "window_start",
    "window_end",
    "promotion_type_raw",
    "flags_json",
    "raw_source_row",
    "skip_apply",
    "create_shell_case",
    "resolved_customer_id",
    "resolved_distributor_id",
    "linked_case_id",
)


def carry_person_choices(db: Session, job: ImportJob, rows: list[dict[str, Any]]) -> dict[str, int]:
    """Put what a person decided before onto the same payments of this validate: matches, new cases,
    ignored names and matches taken back. As for historical cases (``staging.carry_person_choices``),
    but a payment keeps its matches also when they came from an exact name.

    A name or code whose text changed keeps nothing.
    """
    line, surrogate = ImportCporPaymentStagingLine, ImportCporHistoricalTokenSurrogate
    by_key = {str(r["source_key"]): r for r in rows}
    keys = list(by_key)
    kept: Counter[str] = Counter()
    names: set[tuple[str, str]] = set()
    sources: set[int] = set()
    for i in range(0, len(keys), 5000):
        for old in db.execute(
            select(
                line.source_key, line.import_job_id, line.flags_json, line.create_shell_case,
                *(getattr(line, c) for pair in PAYMENTS.fields.values() for c in pair),
            )
            .join(ImportJob, ImportJob.id == line.import_job_id)
            .where(line.source_key.in_(keys[i : i + 5000]), ImportJob.tenant_id == job.tenant_id)
        ):
            row = by_key[old.source_key]
            flags = dict(row.get("flags_json") or {})
            for entity, (token_name, id_name) in PAYMENTS.fields.items():
                token = getattr(old, token_name)
                if not token or row.get(token_name) != token:
                    continue
                if mark := ((old.flags_json or {}).get(UNMATCHED_KEY) or {}).get(entity):
                    flags[UNMATCHED_KEY] = {**(flags.get(UNMATCHED_KEY) or {}), entity: mark}
                    row[id_name] = None
                if (ignored := ignored_entities(old.flags_json).get(entity)) is not None:
                    row["skip_apply"] = True
                    flags = with_ignores(flags, {entity: ignored})
                    kept["ignored"] += 1
                if getattr(old, id_name) is not None:
                    row[id_name] = getattr(old, id_name)
                    kept[entity] += 1
                if entity == "case" and old.create_shell_case:
                    row["create_shell_case"] = True
                    flags[NEW_CASE_KEY] = (old.flags_json or {}).get(NEW_CASE_KEY) or {}
                names.add(surrogate_key(entity, token))
            row["flags_json"] = flags
            sources.add(int(old.import_job_id))
    if names:
        new = [{"import_job_id": int(job.id), "entity": e, "token": t} for e, t in sorted(names)]
        for i in range(0, len(new), 5000):
            db.execute(insert(surrogate).values(new[i : i + 5000]).on_conflict_do_nothing())
    # Where the approvals of these rows are recorded, so they can still be taken back here.
    meta = dict(job.staged_metadata or {})
    chain = {int(j) for j in meta.get(CARRIED_FROM_JOBS_KEY) or []} | sources
    for other in db.scalars(select(ImportJob).where(ImportJob.id.in_(sources - {int(job.id)}))):
        chain |= {int(j) for j in (other.staged_metadata or {}).get(CARRIED_FROM_JOBS_KEY) or []}
    chain.discard(int(job.id))
    if chain:
        meta[CARRIED_FROM_JOBS_KEY] = sorted(chain)
        job.staged_metadata = meta
    db.flush()
    return dict(kept)


def upsert_payment_staging_lines(
    db: Session, *, import_job_id: int, rows: list[dict[str, Any]]
) -> int:
    if not rows:
        return 0
    # De-dupe by source_key within chunk (Postgres rejects same key twice in one INSERT)
    by_key: dict[str, dict[str, Any]] = {}
    for r in rows:
        by_key[str(r["source_key"])] = r
    payloads = []
    for key, r in by_key.items():
        payloads.append(
            {
                "source_key": key,
                "import_job_id": import_job_id,
                "source_row_number": int(r["source_row_number"]),
                "sheet_name": r["sheet_name"],
                "external_case_code": r["external_case_code"],
                "credit_note_id": r.get("credit_note_id"),
                "case_status_raw": r.get("case_status_raw"),
                "payment_status_raw": r.get("payment_status_raw"),
                "payment_status": r.get("payment_status"),
                "payment_date": r.get("payment_date"),
                "amount": r.get("amount"),
                "currency_code": r.get("currency_code"),
                "customer_token": r.get("customer_token"),
                "distributor_token": r.get("distributor_token"),
                "description": r.get("description"),
                "window_start": r.get("window_start"),
                "window_end": r.get("window_end"),
                "promotion_type_raw": r.get("promotion_type_raw"),
                "flags_json": r.get("flags_json") or {},
                "raw_source_row": r.get("raw_source_row") or {},
                "skip_apply": bool(r.get("skip_apply")),
                "create_shell_case": bool(r.get("create_shell_case")),
                "resolved_customer_id": r.get("resolved_customer_id"),
                "resolved_distributor_id": r.get("resolved_distributor_id"),
                "linked_case_id": r.get("linked_case_id"),
            }
        )

    chunk = 500
    total = 0
    for i in range(0, len(payloads), chunk):
        batch = payloads[i : i + chunk]
        stmt = insert(ImportCporPaymentStagingLine).values(batch)
        update = {c: getattr(stmt.excluded, c) for c in _UPSERT_COLS}
        db.execute(stmt.on_conflict_do_update(index_elements=["source_key"], set_=update))
        total += len(batch)
    db.flush()
    return total


def drop_other_lines(db: Session, import_job_id: int, source_keys: list[str]) -> int:
    """Staged rows of this job that its file does not have."""
    line = ImportCporPaymentStagingLine
    known = {
        str(key): int(i)
        for i, key in db.execute(select(line.id, line.source_key).where(line.import_job_id == import_job_id))
    }
    in_file = set(source_keys)
    gone = [i for key, i in known.items() if key not in in_file]
    if gone:
        db.execute(delete(line).where(line.id.in_(gone)))
    return len(gone)
