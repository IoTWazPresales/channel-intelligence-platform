"""Sell-through validate timing + parity run on cip_test (consolidation step 1, D-069).

Clones a cip_test sell-through job (validate only) onto a workbook copied from live storage
(read-only file read), then runs the worker's entry point ``process_import_job_sync`` with
per-phase timers, SQL statement counts per phase, and a check that no DB connection is checked
out while a workbook is read. Writes per-row and per-candidate hashes for parity.

  run_cst_timing.py --code-root <apps/api of the code to run> --template-job 27507 \
      --live-key imports/<id>/Pepkor_Compiled.xlsx --label base_1712

Refuses any database but cip_test.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--code-root", required=True)
ap.add_argument("--template-job", type=int, required=True)
ap.add_argument("--live-key", required=True)
ap.add_argument("--label", required=True)
args = ap.parse_args()

common.pin("cip_test")
code_root = Path(args.code_root).resolve()
sys.path.insert(0, str(code_root))
pylib = common.OUT / "pylib"
if pylib.is_dir():
    sys.path.append(str(pylib))
common.check()

import pandas as pd  # noqa: E402
from sqlalchemy import event, select, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

import app  # noqa: E402

print("code:", Path(app.__file__).resolve().parent, flush=True)
assert Path(app.__file__).resolve().is_relative_to(code_root), "wrong code root on sys.path"

from app.db.session_sync import SessionLocal, sync_engine  # noqa: E402
from app.ingestion import pipeline  # noqa: E402
from app.models.ingestion import ImportJob, RawFileMetadata  # noqa: E402
from app.services.imports import cst_mapping_candidates, customer_sell_through  # noqa: E402
from app.storage import local as storage_local  # noqa: E402

# ---------------------------------------------------------------- phase clock and SQL counting
PHASE = ["setup"]
T: dict[str, float] = defaultdict(float)
N: dict[str, int] = defaultdict(int)
SQL: dict[str, Counter] = defaultdict(Counter)
SQL_S: dict[str, float] = defaultdict(float)
READ_WITH_CONN: list[int] = []


def _kind(stmt: str) -> str:
    s = " ".join(stmt.split()).lower()
    verb = s.split(" ", 1)[0] if s else "?"
    for kw in (" into ", " from ", "update "):
        if kw in f" {s}":
            rest = f" {s}".split(kw, 1)[1].strip()
            return f"{verb} {rest.split(' ', 1)[0].strip('(')}"
    return verb


@event.listens_for(sync_engine, "before_cursor_execute")
def _before(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
    conn.info["_t0"] = time.perf_counter()


@event.listens_for(sync_engine, "after_cursor_execute")
def _after(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
    k = _kind(statement)
    SQL[PHASE[0]][k] += 1
    SQL_S[k] += time.perf_counter() - conn.info.pop("_t0", time.perf_counter())


def timed(name: str, fn, *, phase: str | None = None, check_conn: bool = False):
    def wrapper(*a, **k):
        prev = PHASE[0]
        if phase:
            PHASE[0] = phase
        if check_conn and sync_engine.pool.checkedout():
            READ_WITH_CONN.append(sync_engine.pool.checkedout())
        t0 = time.perf_counter()
        try:
            return fn(*a, **k)
        finally:
            T[name] += time.perf_counter() - t0
            N[name] += 1
            PHASE[0] = prev

    return wrapper


pd.read_excel = timed("read.read_excel", pd.read_excel, check_conn=True)
_xf_init = pd.ExcelFile.__init__
pd.ExcelFile.__init__ = timed("read.open_workbook", _xf_init, check_conn=True)
pd.read_csv = timed("read.read_csv", pd.read_csv, check_conn=True)
storage_local.LocalStorageBackend.read = timed("read.storage", storage_local.LocalStorageBackend.read)
customer_sell_through.parse_flat_report = timed("parse_flat_report (incl. read)", customer_sell_through.parse_flat_report, phase="parse")
customer_sell_through._sniff_file_headers = timed("sniff_headers (incl. read)", customer_sell_through._sniff_file_headers, phase="parse")
customer_sell_through.resolve_line_product = timed("resolve_line_product", customer_sell_through.resolve_line_product)
cst_mapping_candidates.upsert_cst_mapping_candidates = timed(
    "candidates", cst_mapping_candidates.upsert_cst_mapping_candidates, phase="candidates"
)
_flush = Session.flush
Session.flush = timed("session.flush", _flush)
try:  # the shared staging primitive, when the code has it
    from app.services.imports import row_batch_writer as _rbw

    _rbw.RowBatchWriter.flush = timed("staging_writer.flush", _rbw.RowBatchWriter.flush)
except ImportError:
    pass


# ---------------------------------------------------------------- clone the job
def clone_job(template_id: int, live_key: str, label: str) -> int:
    src = common.LIVE_STORAGE / live_key
    key = f"import_speed/{label}/{Path(live_key).name}"
    dst = common.OUT / "storage" / key
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    with SessionLocal() as db:
        t = db.get(ImportJob, template_id)
        assert t is not None and t.template_slug == "customer_sell_through", "template job"
        meta = dict(t.staged_metadata or {})
        for k in list(meta):
            if k.startswith(("customer_sellthrough_", "cst_load_parse", "cst_file_periods", "cst_product_flags",
                             "pipeline_", "cst_background", "background")):
                meta.pop(k)
        job = ImportJob(
            tenant_id=t.tenant_id, source_id=t.source_id, template_slug=t.template_slug,
            import_mode="validate", status="pending", stage="fields_mapped", file_name=t.file_name,
            content_type=t.content_type, inferred_schema=t.inferred_schema, field_mapping=t.field_mapping,
            file_headers=t.file_headers, mapping_decisions=t.mapping_decisions, staged_metadata=meta,
        )
        db.add(job)
        db.flush()
        db.add(RawFileMetadata(job_id=job.id, storage_key=key, byte_size=dst.stat().st_size))
        db.commit()
        return int(job.id)


def hashes(job_id: int) -> dict:
    with SessionLocal() as db:
        rows = db.execute(text(
            "select source_row_number, md5((to_jsonb(s) - 'id' - 'import_job_id' - 'created_at' - 'updated_at')::text) "
            "from import_customer_sellthrough_staging_line s where import_job_id=:j order by source_row_number"), {"j": job_id}).all()
        cands = db.execute(text(
            "select entity_type, normalized_key, coalesce(dealer_group_token,''), "
            "md5((to_jsonb(c) - 'id' - 'import_job_id' - 'created_at' - 'updated_at')::text), "
            "(to_jsonb(c) - 'id' - 'import_job_id' - 'created_at' - 'updated_at')::text "
            "from import_entity_mapping_candidate c where import_job_id=:j order by 1,2,3"), {"j": job_id}).all()
        status = db.execute(text("select resolution_status, count(*) from import_customer_sellthrough_staging_line where import_job_id=:j group by 1 order by 1"), {"j": job_id}).all()
        db.rollback()
    dup = [k for k, n in Counter(r[0] for r in rows).items() if n > 1]
    return {
        "rows": {str(r[0]): r[1] for r in rows},
        "duplicate_row_numbers": len(dup),
        "candidates": {f"{c[0]}|{c[1]}|{c[2]}": c[3] for c in cands},
        "candidate_json": {f"{c[0]}|{c[1]}|{c[2]}": c[4] for c in cands},
        "status": [tuple(s) for s in status],
    }


def main() -> None:
    job_id = clone_job(args.template_job, args.live_key, args.label)
    print(f"cloned cip_test job {args.template_job} -> {job_id} ({args.label})", flush=True)
    PHASE[0] = "loop"
    t0 = time.perf_counter()
    with SessionLocal() as db:
        job = pipeline.process_import_job_sync(db, job_id, on_progress=lambda *a, **k: None)
        final = (job.status, job.stage, (job.error_summary or "")[:300])
    total = time.perf_counter() - t0
    PHASE[0] = "after"
    h = hashes(job_id)
    read_s = sum(v for k, v in T.items() if k.startswith("read.") and k != "read.storage")
    report = {
        "label": args.label, "job_id": job_id, "final": final, "total_s": round(total, 2),
        "timers_s": {k: round(v, 2) for k, v in sorted(T.items())}, "calls": dict(N),
        "phases_s": {
            "read (workbook open + sheet reads)": round(read_s, 2),
            "parse (parse_flat_report + header sniff, minus read)": round(T["parse_flat_report (incl. read)"] + T["sniff_headers (incl. read)"] - read_s, 2),
            "resolve (resolve_line_product)": round(T["resolve_line_product"], 2),
            "staging write (ORM flush or writer)": round(T.get("staging_writer.flush", 0.0) + T["session.flush"], 2),
            "candidates (upsert_cst_mapping_candidates)": round(T["candidates"], 2),
        },
        "sql_by_phase": {p: dict(c.most_common()) for p, c in SQL.items()},
        "sql_seconds_by_kind": {k: round(v, 2) for k, v in sorted(SQL_S.items(), key=lambda x: -x[1])[:12]},
        "reads_with_db_connection_checked_out": READ_WITH_CONN,
        "staged_rows": len(h["rows"]), "candidates": len(h["candidates"]), "status": h["status"],
        "duplicate_row_numbers": h["duplicate_row_numbers"],
    }
    (common.OUT / f"cst_{args.label}.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    (common.OUT / f"cst_{args.label}_hashes.json").write_text(json.dumps(h), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "sql_by_phase"}, indent=1, default=str))
    print("sql_by_phase", json.dumps(report["sql_by_phase"], indent=1))


if __name__ == "__main__":
    main()
