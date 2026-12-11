"""Read-only: list app users on cip_test (CPOR Import Centre browser proof, 11 Dec 2026)."""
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

with SessionLocal() as c:
    print("current_database", c.execute(text("select current_database()")).scalar())
    for r in c.execute(text("select id, email, role, is_active from app_user order by id")):
        print(tuple(r))
