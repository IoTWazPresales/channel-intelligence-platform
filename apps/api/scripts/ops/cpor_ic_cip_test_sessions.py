"""cip_test only: ensure a planner test user and issue browser sessions (CPOR Import Centre proof).

Writes app_user / auth_session rows on cip_test only (asserts current_database). Prints the
session tokens for the isolated browser; they are valid on cip_test alone.
"""
import os
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "..")))
sys.path.insert(0, HERE)
from session_d_run_api import apply_mode  # noqa: E402

apply_mode("cip_test")
os.environ.pop("ALLOW_TESTS_ON_DEV_DB", None)
from sqlalchemy import select, text  # noqa: E402

from app.core.password import hash_password, hash_session_token, new_session_token  # noqa: E402
from app.db.session_sync import SessionLocal  # noqa: E402
from app.models.iam import AppUser, AuthSession  # noqa: E402

with SessionLocal() as db:
    name = db.execute(text("select current_database()")).scalar()
    print("current_database", name)
    if name != "cip_test":
        raise SystemExit("STOP: not cip_test")
    planner = db.scalar(select(AppUser).where(AppUser.email == "cpor.planner@local"))
    if planner is None:
        planner = AppUser(
            email="cpor.planner@local",
            display_name="CPOR planner (test)",
            role="planner",
            tenant_id="default",
            is_active=True,
            password_hash=hash_password(new_session_token()),
        )
        db.add(planner)
        db.flush()
    # A planner works within assigned product lines (D-0056); give the test planner the 'Audio' line.
    from app.models.product_line_access import UserProductLineAccess

    if db.scalar(
        select(UserProductLineAccess).where(
            UserProductLineAccess.user_id == planner.id, UserProductLineAccess.product_line == "Audio"
        )
    ) is None:
        db.add(UserProductLineAccess(tenant_id="default", user_id=planner.id, product_line="Audio", can_edit=True))
    # cip_test products carry no line; put test product 6 (SKU-ALPHA-01) on 'Audio' so the planner sees it.
    db.execute(text("update dim_product set product_line='Audio' where id=6 and product_line is null"))
    admin = db.scalar(select(AppUser).where(AppUser.email == "admin@local"))
    for user in (admin, planner):
        token = new_session_token()
        db.add(
            AuthSession(
                user_id=user.id,
                token_hash=hash_session_token(token),
                expires_at=datetime.now(timezone.utc) + timedelta(days=1),
            )
        )
        print(user.role, user.email, token)
    db.commit()
