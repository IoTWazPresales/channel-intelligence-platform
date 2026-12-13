"""Read-only look at cip_test: CST and CPOR jobs a timing run can reuse."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

common.pin("cip_test")
common.check()
from sqlalchemy import text  # noqa: E402

from app.db.session_sync import SessionLocal  # noqa: E402

Q = {
    "cst_jobs": """select j.id, j.status, j.stage, j.source_id, j.file_name, j.import_mode,
                          (select count(*) from import_customer_sellthrough_staging_line s where s.import_job_id=j.id) staged,
                          (select string_agg(storage_key, ';') from raw_file_metadata r where r.job_id=j.id) keys,
                          j.staged_metadata::jsonb->'customer_id', j.staged_metadata::jsonb ? 'cst_group_upload'
                   from import_job j where j.template_slug='customer_sell_through' order by j.id desc limit 15""",
    "cpor_jobs": "select id, status, stage, file_name from import_job where template_slug='cpor_historical_cases' order by id desc limit 5",
    "products": "select count(*) from dim_product",
    "customers": "select count(*) from dim_customer",
    "sources": "select id, code, template_slug from source_definition where template_slug='customer_sell_through' order by id desc limit 8",
}
with SessionLocal() as db:
    for k, q in Q.items():
        print(f"## {k}")
        for r in db.execute(text(q)).all():
            print("  ", tuple(r))
    db.rollback()
