"""cip_test only: insert the staged rows of one job four ways, each in a rolled-back transaction.

  bench_insert.py <cip_test job id> [<limit>]
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

common.pin("cip_test")
common.check()
from sqlalchemy import insert, select  # noqa: E402
from sqlalchemy.dialects.postgresql import insert as pg_insert  # noqa: E402

from app.db.session_sync import SessionLocal  # noqa: E402
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine as L  # noqa: E402

job_id = int(sys.argv[1])
limit = int(sys.argv[2]) if len(sys.argv) > 2 else None
t = L.__table__
cols = [c.name for c in t.columns if c.name not in ("id", "created_at", "updated_at")]
with SessionLocal() as db:
    q = select(*[t.c[c] for c in cols]).where(t.c.import_job_id == job_id).order_by(t.c.source_row_number)
    if limit:
        q = q.limit(limit)
    rows = [dict(r._mapping) for r in db.execute(q)]
    db.rollback()
for r in rows:
    r["source_row_number"] = int(r["source_row_number"]) + 50_000_000
print("rows", len(rows), "cols", len(cols), flush=True)


from sqlalchemy import text  # noqa: E402

REF = {}


def run(label, fn):
    with SessionLocal() as db:
        t0 = time.perf_counter()
        fn(db)
        db.flush()
        el = time.perf_counter() - t0
        got = dict(db.execute(text(
            "select source_row_number, md5((to_jsonb(s) - 'id' - 'created_at' - 'updated_at')::text) "
            "from import_customer_sellthrough_staging_line s where import_job_id=:j and source_row_number >= 50000000"),
            {"j": job_id}).all())
        db.rollback()
    if not REF:
        REF.update(got)
    diff = sum(1 for k in REF.keys() | got.keys() if REF.get(k) != got.get(k))
    print(f"  {label:42s} {el:7.2f} s  {len(rows) / el:8.0f} rows/s  rows={len(got)} differing_from_ORM={diff}", flush=True)


def orm(db):
    for r in rows:
        db.add(L(**r))
    db.flush()


def dsi_values(db, chunk=None):
    chunk = chunk or max(1, 65535 // len(cols) - 1)
    for i in range(0, len(rows), chunk):
        db.execute(pg_insert(t).values(rows[i:i + chunk]))


def core_many(db):
    for i in range(0, len(rows), 2000):
        db.execute(insert(t), rows[i:i + 2000])


def copy(db):
    import json

    from sqlalchemy.dialects.postgresql import JSONB

    jcols = {c.name for c in t.columns if isinstance(c.type, JSONB) or c.type.__class__.__name__ in ("JSON", "JSONB")}
    raw = db.connection().connection.dbapi_connection
    with raw.cursor() as cur:
        with cur.copy(f"COPY {t.name} ({', '.join(cols)}, created_at, updated_at) FROM STDIN") as cp:
            import datetime as _dt

            now = _dt.datetime.now(_dt.timezone.utc)
            for r in rows:
                cp.write_row([json.dumps(r[c]) if c in jcols and r[c] is not None else r[c] for c in cols] + [now, now])


run("ORM add + flush (today's CST)", orm)
run("pg_insert().values(chunk) (DSI flush)", dsi_values)
run("insert(), executemany 2000 (insertmanyvalues)", core_many)
run("COPY FROM STDIN", copy)
