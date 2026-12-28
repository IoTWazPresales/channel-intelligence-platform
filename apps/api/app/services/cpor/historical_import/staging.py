"""Upsert historical CPOR staging lines by source_key (H2)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.cpor_historical import (
    ImportCporHistoricalStagingLine,
    ImportCporHistoricalTokenSurrogate,
)
from app.models.ingestion import ImportJob
from app.services.cpor.historical_import.ignored_names import ignored_entities, with_ignores
from app.services.cpor.historical_import.product_versions import (
    BY_HISTORY,
    CHOICE_KEY,
    UNDONE_KEY,
    UNMATCHED_KEY,
)
from app.services.cpor.historical_import.resolve import CARRIED_FROM_JOBS_KEY
from app.services.cpor.historical_import.token_surrogate import surrogate_key
from app.utils.json_safe import to_jsonable

_STAGING_UPSERT_COLS = (
    "import_job_id",
    "source_row_number",
    "sheet_name",
    "channel",
    "case_code",
    "case_name",
    "promotion_type_raw",
    "promotion_type",
    "window_start",
    "window_end",
    "status_raw",
    "lifecycle_status",
    "pod_quarter",
    "product_line",
    "distributor_token",
    "customer_token",
    "sales_model_token",
    "resolved_customer_id",
    "resolved_distributor_id",
    "resolved_product_id",
    "soh_snapshot",
    "estimate_qty",
    "result_qty",
    "srp",
    "vat_rate",
    "dealer_margin_pct",
    "cost_basis",
    "dealer_price",
    "support_unit",
    "ttl_support",
    "roe_snapshot",
    "support_usd",
    "ttl_support_usd",
    "ttl_result",
    "ttl_result_usd",
    "remark",
    "skip_apply",
    "flags_json",
    "source_snapshot_json",
    "raw_source_row",
)


def _row_to_values(job_id: int, row: dict[str, Any]) -> dict[str, Any]:
    flags = row.get("flags_json")
    if isinstance(flags, list):
        flags = {"flags": flags}
    return {
        "import_job_id": job_id,
        "source_key": str(row["source_key"]),
        "source_row_number": int(row.get("source_row_number") or 0),
        "sheet_name": str(row.get("sheet_name") or ""),
        "channel": str(row.get("channel") or "reseller"),
        "case_code": str(row.get("case_code") or "").strip(),
        "case_name": row.get("case_name"),
        "promotion_type_raw": row.get("promotion_type_raw"),
        "promotion_type": row.get("promotion_type") or row.get("promotion_type_raw"),
        "window_start": row.get("window_start"),
        "window_end": row.get("window_end"),
        "status_raw": row.get("status_raw"),
        "lifecycle_status": row.get("lifecycle_status"),
        "pod_quarter": row.get("pod_quarter"),
        "product_line": row.get("product_line"),
        "distributor_token": row.get("distributor_token"),
        "customer_token": row.get("customer_token"),
        "sales_model_token": row.get("sales_model_token"),
        "resolved_customer_id": row.get("resolved_customer_id"),
        "resolved_distributor_id": row.get("resolved_distributor_id"),
        "resolved_product_id": row.get("resolved_product_id"),
        "soh_snapshot": row.get("soh_snapshot"),
        "estimate_qty": row.get("estimate_qty"),
        "result_qty": row.get("result_qty"),
        "srp": row.get("srp"),
        "vat_rate": row.get("vat_rate"),
        "dealer_margin_pct": row.get("dealer_margin_pct"),
        "cost_basis": row.get("cost_basis"),
        "dealer_price": row.get("dealer_price"),
        "support_unit": row.get("support_unit"),
        "ttl_support": row.get("ttl_support"),
        "roe_snapshot": row.get("roe_snapshot"),
        "support_usd": row.get("support_usd"),
        "ttl_support_usd": row.get("ttl_support_usd"),
        "ttl_result": row.get("ttl_result"),
        "ttl_result_usd": row.get("ttl_result_usd"),
        "remark": row.get("remark"),
        "skip_apply": bool(row.get("skip_apply") or False),
        "flags_json": to_jsonable(flags) if flags is not None else None,
        "source_snapshot_json": to_jsonable(row.get("source_snapshot_json")),
        "raw_source_row": to_jsonable(row.get("raw_source_row") or {}),
    }


_CHOICES = (
    ("customer", "customer_token", "resolved_customer_id"),
    ("distributor", "distributor_token", "resolved_distributor_id"),
    ("product", "sales_model_token", "resolved_product_id"),
)


def carry_person_choices(db: Session, job: ImportJob, rows: list[dict[str, Any]]) -> dict[str, int]:
    """Put the name choices a person made before onto the same rows of this validate.

    The upsert below replaces every column, so without this a second validate, or a new job with
    the same rows, forgets them. A token surrogate exists only for a name that was once listed as
    unmatched, so a surrogate together with a matched id means a person chose it. A row whose name
    text changed keeps nothing: it is matched again, or goes back to review.
    """
    line, surrogate = ImportCporHistoricalStagingLine, ImportCporHistoricalTokenSurrogate
    by_key = {str(r["source_key"]): r for r in rows if r.get("source_key")}
    keys = list(by_key)
    earlier: list[Any] = []
    for i in range(0, len(keys), 5000):
        earlier += db.execute(
            select(
                line.source_key,
                line.import_job_id,
                line.flags_json,
                line.window_start,
                line.window_end,
                *(getattr(line, name) for _, *names in _CHOICES for name in names),
            )
            .join(ImportJob, ImportJob.id == line.import_job_id)
            .where(line.source_key.in_(keys[i : i + 5000]), ImportJob.tenant_id == job.tenant_id)
        ).all()
    jobs = {int(e.import_job_id) for e in earlier}
    listed = {
        (int(jid), str(entity), str(token))
        for jid, entity, token in db.execute(
            select(surrogate.import_job_id, surrogate.entity, surrogate.token).where(
                surrogate.import_job_id.in_(jobs | {int(job.id)})
            )
        )
    }
    kept = {entity: 0 for entity, _, _ in _CHOICES}
    left_out = dict(kept)
    tokens: set[tuple[str, str]] = set()
    sources: set[int] = set()
    for old in earlier:
        row, jid = by_key[old.source_key], int(old.import_job_id)
        for entity, token_name, id_name in _CHOICES:
            token = getattr(old, token_name)
            if not token or row.get(token_name) != token:
                continue
            key = surrogate_key(entity, token)
            if (jid, *key) not in listed:
                continue
            flags = old.flags_json or {}
            if entity == "product":
                # An automatic choice holds only for the same parties and dates; a person's always.
                choice = flags.get(CHOICE_KEY) or {}
                same = all(
                    getattr(old, name) == row.get(name)
                    for name in ("customer_token", "distributor_token", "window_start", "window_end")
                )
                automatic = choice.get("by") == BY_HISTORY and choice.get("product_id") == old.resolved_product_id
                if automatic and not same:
                    continue
                notes = {k: flags[k] for k in (CHOICE_KEY, UNDONE_KEY) if flags.get(k)}
                if notes:
                    row["flags_json"] = {**(row.get("flags_json") or {}), **notes}
            elif entity in (flags.get(UNMATCHED_KEY) or {}):
                marks = (row.get("flags_json") or {}).get(UNMATCHED_KEY) or {}
                row["flags_json"] = {
                    **(row.get("flags_json") or {}),
                    UNMATCHED_KEY: {**marks, entity: flags[UNMATCHED_KEY][entity]},
                }
            ignored = ignored_entities(flags).get(entity)
            if ignored is not None:
                # A person left this name out. It stays out until a person brings it back.
                row["skip_apply"] = True
                row["flags_json"] = with_ignores(row.get("flags_json"), {entity: ignored})
                left_out[entity] += 1
            if getattr(old, id_name) is not None:
                row[id_name] = getattr(old, id_name)
                kept[entity] += 1
            elif ignored is None:
                continue
            tokens.add(key)
            sources.add(jid)
    own = int(job.id)
    new_tokens = [k for k in sorted(tokens) if (own, *k) not in listed]
    if new_tokens:
        db.execute(
            pg_insert(surrogate)
            .values([{"import_job_id": own, "entity": e, "token": t} for e, t in new_tokens])
            .on_conflict_do_nothing()
        )
    meta = dict(job.staged_metadata or {})
    chain = {int(j) for j in meta.get(CARRIED_FROM_JOBS_KEY) or []} | sources
    # A job that itself took rows over passes on where their approvals are.
    for other in db.scalars(select(ImportJob).where(ImportJob.id.in_(sources - {own}))):
        chain |= {int(j) for j in (other.staged_metadata or {}).get(CARRIED_FROM_JOBS_KEY) or []}
    chain.discard(own)
    if chain:
        meta[CARRIED_FROM_JOBS_KEY] = sorted(chain)
        job.staged_metadata = meta
    db.flush()
    return {**kept, **{f"ignored_{entity}": n for entity, n in left_out.items() if n}}


def upsert_historical_staging_lines(
    db: Session,
    *,
    job_id: int,
    rows: list[dict[str, Any]],
    chunk_size: int = 500,
) -> int:
    """Chunked INSERT … ON CONFLICT (source_key) DO UPDATE. Returns row count written."""
    if not rows:
        return 0
    written = 0
    # Dedup within chunk by source_key (Postgres rejects same key twice in one statement).
    by_key: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = str(row.get("source_key") or "").strip()
        if not key:
            continue
        by_key[key] = _row_to_values(job_id, row)

    values_list = list(by_key.values())
    for i in range(0, len(values_list), chunk_size):
        chunk = values_list[i : i + chunk_size]
        stmt = pg_insert(ImportCporHistoricalStagingLine).values(chunk)
        update_cols = {c: stmt.excluded[c] for c in _STAGING_UPSERT_COLS}
        db.execute(stmt.on_conflict_do_update(constraint="uq_import_cpor_historical_staging_source_key", set_=update_cols))
        written += len(chunk)
    db.flush()
    return written
