"""Read-only cip_test snapshot of one case and the import rows that name it (latest-report safety proof).

Usage: python scripts/ops/cpor_ic_cip_test_case_snapshot.py C26C00003
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "..")))
sys.path.insert(0, HERE)
from session_d_run_api import apply_mode  # noqa: E402

apply_mode("cip_test")
os.environ.pop("ALLOW_TESTS_ON_DEV_DB", None)
from sqlalchemy import text  # noqa: E402

from app.db.session_sync import SessionLocal  # noqa: E402

code = sys.argv[1]
Q = [
    ("case", "select id, case_code, origin, workflow_status, status, updated_at from cpor_case where case_code=:c"),
    ("case_lines", "select count(*), sum(estimate_qty) from cpor_case_line l join cpor_case c on c.id=l.case_id where c.case_code=:c"),
    ("case_events", "select count(*), max(event_type) from cpor_case_event e join cpor_case c on c.id=e.case_id where c.case_code=:c"),
    ("payment_evidence", "select id, external_case_code, case_id, payment_status, amount, import_job_id from cpor_payment_evidence where external_case_code=:c"),
    ("hist_staging", "select import_job_id, case_code, flags_json->'flags' from import_cpor_historical_staging_line where case_code=:c"),
    ("pay_staging", "select import_job_id, external_case_code, linked_case_id, case_status_raw from import_cpor_payment_staging_line where external_case_code=:c"),
]
with SessionLocal() as s:
    print("current_database", s.execute(text("select current_database()")).scalar())
    for k, q in Q:
        try:
            print(f"## {k}")
            for r in s.execute(text(q), {"c": code}).all():
                print("  ", tuple(r))
        except Exception as e:  # noqa: BLE001
            s.rollback()
            print("  ERROR", str(e).splitlines()[0])
