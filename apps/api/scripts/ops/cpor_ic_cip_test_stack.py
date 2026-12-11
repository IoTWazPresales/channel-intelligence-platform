"""cip_test-only API (:8011) or worker for the CPOR Import Centre browser proof (11 Dec 2026).

Broker-isolated: Celery broker, result backend and Redis cache use their own Redis DBs (9/10/11),
so no task from this stack can reach the live worker (DB 1), and the live API cannot reach this
worker. All DATABASE_* URLs are rewritten to cip_test; ALLOW_TESTS_ON_DEV_DB is removed.

  python scripts/ops/cpor_ic_cip_test_stack.py api
  python scripts/ops/cpor_ic_cip_test_stack.py worker
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
API_ROOT = HERE.parents[1]
sys.path.insert(0, str(API_ROOT))
sys.path.insert(0, str(HERE))
os.chdir(API_ROOT)

from session_d_run_api import apply_mode  # noqa: E402


def _isolate() -> None:
    apply_mode("cip_test")
    os.environ.pop("ALLOW_TESTS_ON_DEV_DB", None)
    os.environ["CELERY_BROKER_URL"] = "redis://localhost:6379/9"
    os.environ["CELERY_RESULT_BACKEND"] = "redis://localhost:6379/10"
    os.environ["REDIS_URL"] = "redis://localhost:6379/11"
    os.environ.pop("CIP_DEV_CELERY_DISPATCH", None)
    # Own storage: uploads and tenant profile overrides stay out of the live folder. The profile is
    # a copy of the live one plus test-only profit reservation margins (planner cases need them).
    import json

    store = API_ROOT / "storage" / "cip_test_cpor_ic"
    (store / "tenant_profiles").mkdir(parents=True, exist_ok=True)
    live_profile = API_ROOT / "storage" / "uploads" / "tenant_profiles" / "default.json"
    test_profile = store / "tenant_profiles" / "default.json"
    if not test_profile.exists():
        data = json.loads(live_profile.read_text(encoding="utf-8")) if live_profile.exists() else {}
        data["profit_reservation_margins"] = {
            "customer_margin_pct": 10.0,
            "customer_rebate_pct": 2.0,
            "distributor_margin_pct": 5.0,
        }
        test_profile.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.environ["LOCAL_STORAGE_PATH"] = str(store)
    from sqlalchemy import text

    from app.db.session_sync import SessionLocal

    with SessionLocal() as db:
        name = db.execute(text("select current_database()")).scalar()
    print("current_database", name, flush=True)
    if name != "cip_test":
        raise SystemExit("STOP: not cip_test")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "api"
    _isolate()
    if mode == "api":
        import uvicorn

        uvicorn.run("app.main:app", host="127.0.0.1", port=8011, reload=False)
    elif mode == "worker":
        from celery.__main__ import main as celery_main

        sys.argv = [
            "celery",
            "-A",
            "app.worker.celery_app",
            "worker",
            "-l",
            "info",
            "-n",
            "cpor-ic-cip-test@%h",
            "-Q",
            "interactive,batch,celery",
            "--pool=solo",
        ]
        celery_main()
    else:
        raise SystemExit("mode: api | worker")
