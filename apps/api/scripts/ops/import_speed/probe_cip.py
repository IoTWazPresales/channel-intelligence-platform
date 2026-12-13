"""Read-only probe of cip for the import speed proofs: jobs 1712 and 1714, Makro jobs, task ledger."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

common.pin("cip_ro")
common.check()
from sqlalchemy import text  # noqa: E402

from app.db.session_sync import SessionLocal  # noqa: E402

Q = {
    "jobs": """select j.id, j.template_slug, j.status, j.stage, j.source_id, j.import_mode,
                      j.started_at, j.completed_at, j.file_name, j.field_mapping
               from import_job j where j.id in (1712, 1714) order by j.id""",
    "raw_files": "select id, job_id, storage_key, byte_size from raw_file_metadata where job_id in (1712,1714)",
    "ledger": """select entity_id, task_name, state, count(*),
                        round(min(extract(epoch from finished_at-started_at))::numeric,3),
                        round(percentile_cont(0.5) within group (order by extract(epoch from finished_at-started_at))::numeric,3),
                        round(max(extract(epoch from finished_at-started_at))::numeric,3)
                 from task_run where entity_type='import_job' and entity_id in (1712,1714)
                 group by 1,2,3 order by 1,2,3""",
    "meta1712": "select jsonb_object_keys(staged_metadata::jsonb) from import_job where id=1712",
    "group1712": "select staged_metadata::jsonb->'cst_group_upload', staged_metadata::jsonb->'cst_worksheet', staged_metadata::jsonb->'customer_sellthrough_flat'->'total_rows' from import_job where id=1712",
    "staged1712": "select resolution_status, count(*) from import_customer_sellthrough_staging_line where import_job_id=1712 group by 1",
    "cpor1714": "select count(*), count(*) filter (where resolved_product_id is null and sales_model_token is not null), count(*) filter (where resolved_customer_id is null and customer_token is not null), count(*) filter (where resolved_distributor_id is null and distributor_token is not null) from import_cpor_historical_staging_line where import_job_id=1714 and skip_apply is false",
    "surr1714": "select entity, count(*) from import_cpor_historical_token_surrogate where import_job_id=1714 group by 1",
    "makro": """select j.id, j.status, j.template_slug, j.source_id, j.started_at, j.completed_at,
                       (select count(*) from import_customer_sellthrough_staging_line s where s.import_job_id=j.id) staged,
                       j.file_name, (select string_agg(coalesce(byte_size,0)::text, '; ') from raw_file_metadata r where r.job_id=j.id) files, j.staged_metadata::jsonb->'customer_id'
                from import_job j where j.template_slug like '%sell%' and (j.file_name ilike '%makro%' or j.id between 1690 and 1720) order by j.id""",
    "running": "select id, template_slug, status, stage from import_job where status in ('queued','running','processing','pending','validating','applying') order by id desc limit 20",
    "tasks_open": "select task_name, entity_id, state, started_at from task_run where state in ('queued','running') order by started_at desc nulls last limit 20",
}
with SessionLocal() as db:
    for k, q in Q.items():
        print(f"## {k}")
        try:
            for r in db.execute(text(q)).all():
                print("  ", tuple(r))
        except Exception as e:  # noqa: BLE001
            db.rollback()
            print("  ERROR", str(e).splitlines()[0])
    db.rollback()
