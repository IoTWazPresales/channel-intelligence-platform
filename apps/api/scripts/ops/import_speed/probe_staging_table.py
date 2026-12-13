"""Read-only: indexes, triggers and size of the CST staging table (cip_test)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

common.pin(sys.argv[1] if len(sys.argv) > 1 else "cip_test")
common.check()
from sqlalchemy import text  # noqa: E402

from app.db.session_sync import SessionLocal  # noqa: E402

T = "import_customer_sellthrough_staging_line"
with SessionLocal() as db:
    for q in (
        f"select indexname, indexdef from pg_indexes where tablename='{T}' order by 1",
        f"select tgname, pg_get_triggerdef(t.oid) from pg_trigger t where tgrelid='{T}'::regclass and not tgisinternal",
        f"select conname, contype, pg_get_constraintdef(c.oid) from pg_constraint c where conrelid='{T}'::regclass",
        f"select pg_size_pretty(pg_total_relation_size('{T}')), (select count(*) from {T})",
        f"select avg(pg_column_size(s.*))::int, avg(pg_column_size(raw_row_payload))::int, avg(pg_column_size(product_identifier_check))::int from (select * from {T} order by id desc limit 2000) s",
        "show synchronous_commit", "show shared_buffers", "show wal_level",
    ):
        print("##", q[:90])
        for r in db.execute(text(q)).all():
            print("  ", tuple(str(x)[:160] for x in r))
    db.rollback()
