"""cip_test only: diagnose / create a promotion-planner case (origin proposed_by_cip) via the planner service.

Usage: python scripts/ops/cpor_ic_cip_test_planner_case.py [diagnose|create]
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
API = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, API)
sys.path.insert(0, HERE)
from session_d_run_api import apply_mode  # noqa: E402

apply_mode("cip_test")
os.environ.pop("ALLOW_TESTS_ON_DEV_DB", None)
os.environ["LOCAL_STORAGE_PATH"] = os.path.join(API, "storage", "cip_test_cpor_ic")
from sqlalchemy import text  # noqa: E402

from app.db.session_sync import SessionLocal  # noqa: E402
from app.models.dimensions import DimProduct  # noqa: E402

mode = sys.argv[1] if len(sys.argv) > 1 else "diagnose"
with SessionLocal() as s:
    name = s.execute(text("select current_database()")).scalar()
    print("current_database", name)
    if name != "cip_test":
        raise SystemExit("STOP")
    print("get(DimProduct,6)", s.get(DimProduct, 6))
    print("raw", s.execute(text("select id, tenant_id from dim_product where id=6")).all())
    if mode == "create":
        from app.services.cpor.promo_plan_builder import create_case_from_promo_draft

        out = create_case_from_promo_draft(
            s,
            seed_case_id=2,
            customer_id=1,
            promotion_type=None,
            tenant_id="default",
            product_id=None,
            period_label="2026Q2",
            planned_support_usd=None,
            planned_revenue_usd=None,
            horizon_weeks=13,
            confirm_over_budget=False,
            line_specs=[{"product_id": 6, "distributor_id": 1, "srp": 1000, "estimate_qty": 20}],
            actor="cpor.planner@local",
        )
        print(out)
