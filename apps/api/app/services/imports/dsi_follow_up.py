"""What follows a change in which distributor sales count: recompute, and rows whose customer is known now.

Two background tasks:

- ``imports.dsi_recompute_distributors`` works out again what is derived from a distributor's sales:
  speed of sale, forecasts, stock reconciliation and weeks of cover.
- ``imports.dsi_open_rows`` loads the rows of loaded files that waited for their customer, once a
  person has matched it (Warren, 31 Dec 2026: an unknown customer does not hold up a file).
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db.session_sync import SessionLocal
from app.models.import_distributor_si import ImportDistributorSiStagingLine as Line
from app.models.ingestion import ImportJob
from app.services.imports.dsi_line_supersede import RETURNS, SELLOUT
from app.services.imports.dsi_own_file_rule import OPEN_CUSTOMER_SQL, lock_distributors, ranks_of_jobs
from app.services.task_run_ledger import (
    ENTITY_IMPORT_JOB,
    TRANSPORT_BROKER,
    TRANSPORT_IN_PROCESS_THREAD,
    create_queued_task_run,
    spawn_in_process_thread_with_ledger,
)
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)

RECOMPUTE_TASK = "imports.dsi_recompute_distributors"
OPEN_ROWS_TASK = "imports.dsi_open_rows"
CUSTOMER_ENTITY = "customer_dealer_token"


# ---------------------------------------------------------------------- recompute


def _table_exists(db: Session, name: str) -> bool:
    return bool(db.scalar(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": f"public.{name}"}))


def recompute_distributor(
    db: Session, distributor_id: int, *, tenant_id: str, every_period: bool, job_id: int | None = None
) -> Counter:
    """Work out again what is derived from one distributor's facts, in the caller's transaction.

    ``every_period``: also the stock reconciliation of the earlier stock days, for when sales of
    those days changed. Otherwise only the newest stock day. ``job_id``: a file that was just loaded; its
    newest stock day is worked out too.
    """
    from app.services.demand_forecast.velocity_compute import generate_velocity_demand_forecasts
    from app.services.imports.dsi_forecasting import generate_distributor_forecasts
    from app.services.imports.dsi_soh_reconciliation import reconcile_distributor_soh
    from app.services.imports.dsi_velocity_intelligence import compute_distributor_velocity
    from app.services.imports.woc_observation import reconstruct_woc_observations

    done: Counter = Counter()
    dist = int(distributor_id)
    stamp = db.scalar(
        text(
            """
            SELECT max(j) FROM (
                SELECT max(source_import_job_id) AS j FROM fact_sales_sellout WHERE distributor_id = :dist
                UNION ALL SELECT max(source_import_job_id) FROM fact_inventory_distributor WHERE distributor_id = :dist
                UNION ALL SELECT max(import_job_id) FROM fact_returns WHERE distributor_id = :dist
            ) s
            """
        ),
        {"dist": dist},
    )
    if stamp is None:
        # Nothing left to derive from: what was derived for this distributor goes too.
        for table in ("fact_customer_velocity", "fact_dsi_forecast", "fact_inventory_reconciliation"):
            if _table_exists(db, table):
                n = int(db.execute(text(f"DELETE FROM {table} WHERE distributor_id = :dist"), {"dist": dist}).rowcount or 0)
                done[f"{table}_rows_removed"] += n
        done["distributors_recomputed"] += 1
        return done
    if _table_exists(db, "fact_customer_velocity"):
        db.execute(
            text(
                """
                DELETE FROM fact_customer_velocity v WHERE v.distributor_id = :dist AND NOT EXISTS (
                    SELECT 1 FROM fact_sales_sellout s WHERE s.distributor_id = v.distributor_id
                      AND s.product_id = v.product_id AND s.customer_id = v.customer_id)
                """
            ),
            {"dist": dist},
        )
    compute_distributor_velocity(db, dist, int(stamp))
    generate_distributor_forecasts(db, dist, int(stamp))
    generate_velocity_demand_forecasts(db, distributor_id=dist)
    newest = db.scalar(text("SELECT max(as_of_date) FROM fact_inventory_distributor WHERE distributor_id = :dist"), {"dist": dist})
    if _table_exists(db, "fact_inventory_reconciliation"):
        periods = {newest: int(stamp)} if newest is not None else {}
        loaded_day = job_id and db.scalar(
            text("SELECT max(as_of_date) FROM fact_inventory_distributor WHERE distributor_id = :dist AND source_import_job_id = :job"),
            {"dist": dist, "job": int(job_id)},
        )
        if loaded_day:
            periods[loaded_day] = int(job_id or stamp)
        if every_period:
            for period, job in db.execute(
                text("SELECT period_end_date, max(import_job_id) FROM fact_inventory_reconciliation WHERE distributor_id = :dist GROUP BY 1"),
                {"dist": dist},
            ).all():
                periods[period] = int(job or stamp)
            # Each period is worked out whole, so a customer without sales left does not keep old rows.
            db.execute(text("DELETE FROM fact_inventory_reconciliation WHERE distributor_id = :dist"), {"dist": dist})
            db.expire_all()
        for period, job in sorted(periods.items()):
            reconcile_distributor_soh(db, distributor_id=dist, period_end_date=period, import_job_id=job)
    # The reconstruct sets a statement timeout for the rest of the transaction; put ours back.
    timeout = db.scalar(text("SHOW statement_timeout"))
    reconstruct_woc_observations(db, tenant_id=tenant_id, distributor_id=dist)
    db.execute(text("SELECT set_config('statement_timeout', :t, true)"), {"t": str(timeout)})
    done["distributors_recomputed"] += 1
    return done


def run_recompute_sync(job_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """One transaction per distributor; one that fails does not stop the others."""
    failed: list[int] = []
    for dist in payload["distributor_ids"]:
        with SessionLocal() as db:
            try:
                recompute_distributor(db, int(dist), tenant_id=str(payload.get("tenant_id") or "default"), every_period=True, job_id=int(job_id))
                db.commit()
            except Exception:
                db.rollback()
                logger.exception("dsi recompute failed job_id=%s distributor_id=%s", job_id, dist)
                failed.append(int(dist))
    if failed:
        raise RuntimeError(f"Figures worked out from sales are not up to date for distributors {failed}")
    return {"distributor_ids": list(payload["distributor_ids"])}


def enqueue_recompute(job_id: int, distributor_ids: Iterable[int], *, tenant_id: str) -> str | None:
    dists = sorted({int(d) for d in distributor_ids})
    if not dists:
        return None
    return _enqueue(RECOMPUTE_TASK, job_id, {"distributor_ids": dists, "tenant_id": tenant_id}, run_recompute_sync)


def recompute_after_change(distributor_ids: Iterable[int], *, tenant_id: str) -> None:
    """After a committed change that is not a load (a merge, filled rows). Never fails that change."""
    try:
        with SessionLocal() as db:
            jobs = dict(
                db.execute(
                    text("SELECT distributor_id, max(source_import_job_id) FROM fact_sales_sellout WHERE distributor_id = ANY(:d) GROUP BY 1"),
                    {"d": sorted({int(d) for d in distributor_ids})},
                ).all()
            )
        for dist, job_id in jobs.items():
            if job_id is not None:
                enqueue_recompute(int(job_id), [int(dist)], tenant_id=tenant_id)
    except Exception:
        logger.exception("recompute not started for distributors %s", sorted(distributor_ids))


def _enqueue(task: str, job_id: int, payload: dict[str, Any], run: Callable[[int, dict[str, Any]], Any]) -> str:
    """To the worker; when the queue cannot be reached, in a thread of this process."""
    try:
        task_id = str(celery_app.send_task(task, args=[int(job_id), payload]).id)
        transport = TRANSPORT_BROKER
    except Exception:
        logger.exception("%s: enqueue failed job_id=%s", task, job_id)
        task_id = f"dev-{task.rsplit('.', 1)[-1]}-{uuid.uuid4().hex}"
        transport = TRANSPORT_IN_PROCESS_THREAD
    create_queued_task_run(
        task_run_id=task_id, task_name=task, entity_type=ENTITY_IMPORT_JOB, entity_id=int(job_id), transport=transport
    )
    if transport == TRANSPORT_IN_PROCESS_THREAD:
        spawn_in_process_thread_with_ledger(
            task_run_id=task_id, thread_name=f"{task}-{job_id}", target=lambda: run(int(job_id), payload)
        )
    return task_id


# ---------------------------------------------------------------------- rows that waited for their customer


def waits_for_customer(line: Any) -> bool:
    """The Python twin of ``OPEN_CUSTOMER_SQL``: everything on the row is known but its customer."""
    return (
        (line.resolution_status or "") != "staged_only"
        and "sellout_blocked_missing_customer" in (line.diagnostic_codes or [])
        and line.resolved_customer_id is None
        and line.resolved_product_id is not None
        and line.resolved_distributor_id is not None
        and line.transaction_date is not None
    )


def jobs_with_open_rows(db: Session, tenant_id: str, job_id: int | None = None) -> list[int]:
    """Loaded distributor files, oldest first, with rows that wait for a customer."""
    return [
        int(i)
        for i in db.scalars(
            text(
                f"""
                SELECT j.id FROM import_job j
                WHERE j.tenant_id = :tenant AND j.template_slug = 'distributor_inventory' AND j.stage = 'loaded'
                  AND j.status <> 'running' AND (CAST(:job AS int) IS NULL OR j.id = :job)
                  AND EXISTS (SELECT 1 FROM import_distributor_si_staging_line l WHERE l.import_job_id = j.id AND {OPEN_CUSTOMER_SQL})
                ORDER BY j.created_at, j.id
                """
            ),
            {"tenant": tenant_id, "job": job_id},
        )
    ]


def load_matched_rows(db: Session, job: ImportJob) -> dict[str, Any]:
    """Load the rows of a loaded file whose customer is known now. The caller commits.

    Only these rows are checked again, with the import's own re-check and load step. A figure a newer
    file of the same kind stored stays.
    """
    from app.services.imports.distributor_sales_inventory import (
        _customer_candidate_identity_norm,
        _dsi_sale_target,
        _load_product_resolution_index,
        build_refresh_context,
        refresh_dsi_staging_line_resolution,
        upsert_dsi_facts_for_staging_job,
    )
    from app.services.imports.stored_row_fill.base import close_candidates
    from app.services.imports.upload_date_rule import dated_after, upload_day

    job_id = int(job.id)
    open_rows = text(f"SELECT l.id, l.resolved_distributor_id FROM import_distributor_si_staging_line l WHERE l.import_job_id = :job AND {OPEN_CUSTOMER_SQL}")
    lock_distributors(db, {int(d) for _i, d in db.execute(open_rows, {"job": job_id}).all() if d is not None})
    ids = [int(i) for i, _d in db.execute(open_rows, {"job": job_id}).all()]
    out: dict[str, Any] = {"job_id": job_id, "rows": 0, "units": 0.0, "return_units": 0.0, "rows_open": len(ids), "distributor_ids": []}
    if not ids:
        return out
    lines = list(db.scalars(select(Line).where(Line.id.in_(ids)).order_by(Line.source_row_number, Line.id).with_for_update()))
    index = _load_product_resolution_index(db, tenant_id=job.tenant_id)
    context = build_refresh_context(db, job, lines, index)
    uploaded_on = upload_day(job)
    found: dict[int, tuple[Line, tuple[str, str, dict[str, Any]]]] = {}
    for line in lines:
        refresh_dsi_staging_line_resolution(db, job, line, index, **context)
        late = dated_after(line.transaction_date, uploaded_on) or dated_after(line.snapshot_date, uploaded_on)
        target = None if late or line.resolution_status == "blocked" else _dsi_sale_target(line)
        if target is not None:
            found[int(line.id)] = (line, target)
    db.flush()
    out["rows_open"] = sum(1 for ln in lines if waits_for_customer(ln))
    if not found:
        return out

    newer = _stored_by_newer_file(db, job, found)
    for i, fact_id in newer.items():
        # As if the row had been loaded with its file and the newer file had replaced it since.
        line, target = found[i]
        kind = "sellout" if target[0] == SELLOUT else "return"
        line.apply_status = kind if (line.apply_status or "pending") == "pending" else f"{kind}+{line.apply_status}"
        if target[0] == SELLOUT:
            line.fact_sellout_row_id = fact_id
    add = set(found) - set(newer)
    if add:
        *_counts, errors = upsert_dsi_facts_for_staging_job(db, job, only_line_ids=add)
        if errors:
            raise RuntimeError("The rows could not be stored: " + " · ".join(errors)[:400])
    closed: dict[tuple[int, str], list[Any]] = defaultdict(list)
    for line, _target in found.values():
        key = _customer_candidate_identity_norm(line.raw_customer_dealer_token, line.raw_dealer_group_token)
        closed[(job_id, key[:512])].append(abs(line.quantity_sold or 0))
    close_candidates(db, CUSTOMER_ENTITY, closed)
    sold = [float(found[i][0].quantity_sold or 0) for i in add]
    out.update(
        rows=len(add), units=sum(q for q in sold if q > 0), return_units=-sum(q for q in sold if q < 0),
        distributor_ids=sorted({int(found[i][0].resolved_distributor_id) for i in add}),
    )
    return out


def _stored_by_newer_file(db: Session, job: ImportJob, found: dict[int, tuple[Line, tuple[str, str, dict[str, Any]]]]) -> dict[int, int]:
    """Rows whose figure a newer file of the same kind stored, or stored and then gave way: line -> stored row."""
    held: dict[tuple[str, str], list[tuple[int, int]]] = defaultdict(list)
    for table, column in ((SELLOUT, "source_import_job_id"), (RETURNS, "import_job_id")):
        keys = sorted({t[1] for _ln, t in found.values() if t[0] == table})
        for start in range(0, len(keys), 5000):
            for key, by, fact in db.execute(
                text(
                    f"""
                    SELECT source_key, {column}, id FROM {table} WHERE source_key = ANY(:keys)
                    UNION ALL
                    SELECT source_key, previous_import_job_id, fact_id FROM fact_distributor_line_superseded
                    WHERE fact_table = '{table}' AND source_key = ANY(:keys) AND jsonb_exists(figures, 'reason')
                    """
                ),
                {"keys": keys[start : start + 5000]},
            ).all():
                if by is not None and int(by) != int(job.id):
                    held[(table, key)].append((int(by), int(fact)))
    others = {by for rows in held.values() for by, _f in rows}
    if not others:
        return {}
    newer = {
        int(i) for i in db.scalars(
            text("SELECT id FROM import_job WHERE id = ANY(:ids) AND (created_at, id) > (:created, :job)"),
            {"ids": sorted(others), "created": job.created_at, "job": int(job.id)},
        )
    }
    ranks = ranks_of_jobs(db, {*newer, int(job.id)})
    out: dict[int, int] = {}
    for i, (line, target) in found.items():
        dist = int(line.resolved_distributor_id)
        mine = ranks.get((int(job.id), dist))
        for by, fact in held.get(target[:2], ()):
            if by in newer and (mine is None or ranks.get((by, dist), mine) == mine):
                out[i] = fact
    return out


def run_open_rows_sync(job_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """``job_id``: the file a person worked on. With ``every_file`` the matches serve all loaded files."""
    tenant = str(payload.get("tenant_id") or "default")
    with SessionLocal() as db:
        jobs = jobs_with_open_rows(db, tenant, None if payload.get("every_file") else int(job_id))
    done = []
    for jid in jobs:
        with SessionLocal() as db:
            job = db.get(ImportJob, jid)
            if job is None or job.stage != "loaded":
                continue
            try:
                out = load_matched_rows(db, job)
                db.commit()
            except Exception:
                db.rollback()
                logger.exception("dsi open rows failed job_id=%s", jid)
                if jid == int(job_id):
                    raise
                continue
        if out["rows"]:
            done.append(out)
            enqueue_recompute(jid, out["distributor_ids"], tenant_id=tenant)
    return {"jobs": done}


def enqueue_open_rows(job_id: int, *, tenant_id: str, every_file: bool = True) -> str:
    return _enqueue(OPEN_ROWS_TASK, job_id, {"tenant_id": tenant_id, "every_file": every_file}, run_open_rows_sync)


def after_customer_match(job_id: int | None) -> None:
    """A person matched customers of this file: rows of loaded files that waited for them are added.

    Never fails the match itself; the button on the import does the same later.
    """
    if job_id is None:
        return
    try:
        with SessionLocal() as db:
            job = db.get(ImportJob, int(job_id))
            tenant = str(getattr(job, "tenant_id", None) or "default") if job is not None else None
            waiting = bool(tenant and jobs_with_open_rows(db, tenant))
        if waiting:
            enqueue_open_rows(int(job_id), tenant_id=str(tenant))
    except Exception:
        logger.exception("open rows after a match: not started job_id=%s", job_id)


__all__ = [
    "OPEN_ROWS_TASK", "RECOMPUTE_TASK", "after_customer_match", "enqueue_open_rows", "enqueue_recompute",
    "jobs_with_open_rows", "load_matched_rows", "recompute_distributor", "run_open_rows_sync",
    "run_recompute_sync", "waits_for_customer",
]
