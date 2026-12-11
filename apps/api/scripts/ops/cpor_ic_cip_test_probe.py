"""Read-only probe of cip_test for the CPOR Import Centre proof (11 Dec 2026)."""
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

Q = {
    "cases_by_origin": "select origin, workflow_status, count(*) from cpor_case group by 1,2 order by 1,2",
    "recent_cases": "select id, case_code, origin, workflow_status, customer_id from cpor_case order by id desc limit 8",
    "customers": "select * from dim_customer order by id limit 4",
    "distributors": "select * from dim_distributor order by id limit 4",
    "case_lines": "select case_id, product_id, distributor_id from cpor_case_line order by id limit 6",
    "products": "select * from dim_product order by id limit 3",
    "product_lines": "select product_line, count(*), min(id), min(sku) from dim_product where tenant_id='default' group by 1",
    "cpor_templates": "select slug, hidden, admin_only from import_template where slug like 'cpor%'",
    "cpor_sources": "select id, code, template_slug from source_definition where template_slug like 'cpor%'",
    "cpor_profiles": "select id, code, template_slug from cpor_import_profile order by id",
}
with SessionLocal() as db:
    print("current_database", db.execute(text("select current_database()")).scalar())
    for k, q in Q.items():
        try:
            rows = db.execute(text(q)).all()
            print(f"## {k}")
            for r in rows:
                print("  ", tuple(r))
        except Exception as e:  # noqa: BLE001
            db.rollback()
            print(f"## {k} ERROR {str(e).splitlines()[0]}")
