"""cip_test only: call one API route in-process as a signed-in user and print the traceback on failure.

Usage: python scripts/ops/cpor_ic_cip_test_call.py <email> <METHOD> <path> [json-body]
A fresh one-day session is issued on cip_test for <email>.
"""
import json
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
API = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, API)
sys.path.insert(0, HERE)
os.chdir(API)
from session_d_run_api import apply_mode  # noqa: E402

apply_mode("cip_test")
os.environ.pop("ALLOW_TESTS_ON_DEV_DB", None)
os.environ["LOCAL_STORAGE_PATH"] = os.path.join(API, "storage", "cip_test_cpor_ic")
os.environ["CELERY_BROKER_URL"] = "redis://localhost:6379/9"
os.environ["CELERY_RESULT_BACKEND"] = "redis://localhost:6379/10"
os.environ["REDIS_URL"] = "redis://localhost:6379/11"
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select, text  # noqa: E402

from app.core.password import hash_session_token, new_session_token  # noqa: E402
from app.db.session_sync import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models.iam import AppUser, AuthSession  # noqa: E402

email, method, path = sys.argv[1], sys.argv[2].upper(), sys.argv[3]
body = json.loads(sys.argv[4]) if len(sys.argv) > 4 else None
with SessionLocal() as db:
    if db.execute(text("select current_database()")).scalar() != "cip_test":
        raise SystemExit("STOP: not cip_test")
    user = db.scalar(select(AppUser).where(AppUser.email == email))
    token = new_session_token()
    db.add(AuthSession(user_id=user.id, token_hash=hash_session_token(token),
                       expires_at=datetime.now(timezone.utc) + timedelta(days=1)))
    db.commit()
print("current_database cip_test")
client = TestClient(app, raise_server_exceptions=True)
try:
    r = client.request(method, path, json=body, headers={"Authorization": f"Bearer {token}"})
    print(r.status_code, r.text[:1500])
except Exception:  # noqa: BLE001
    traceback.print_exc()
