"""Database pinning for the import speed proofs (consolidation step 1, D-069, 13 Dec 2026).

Import this module FIRST, before anything from ``app``: it sets the environment the app's settings
read at import time.

* ``pin("cip_ro")``: every DB URL is the .env URL (cip) and every connection opens with
  ``default_transaction_read_only=on`` (PGOPTIONS), so Postgres itself refuses any write.
* ``pin("cip_test")``: every DB URL is rewritten to cip_test; ALLOW_TESTS_ON_DEV_DB is removed;
  Celery/Redis point at their own Redis DBs (12-14) so no task reaches the live worker; uploads
  go to their own storage folder.

``check()`` prints ``current_database()`` and ``transaction_read_only`` and stops on a mismatch.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse, urlunparse

API_ROOT = Path(__file__).resolve().parents[3]
LIVE_ROOT = Path(os.environ.get("CIP_LIVE_API_ROOT", r"C:\Users\warren_eliason\channel-intelligence-platform\apps\api"))
LIVE_STORAGE = LIVE_ROOT / "storage" / "uploads"
OUT = API_ROOT / ".tmp" / "import_speed"
DB_KEYS = (
    "DATABASE_URL",
    "DATABASE_URL_SYNC",
    "DATABASE_URL_SYNC_MIGRATE",
    "DATABASE_URL_SYNC_WRITABLE",
    "DATABASE_URL_LOCAL",
    "DATABASE_URL_LOCAL_SYNC",
)
_MODE: str | None = None


def _env_file() -> dict[str, str]:
    out: dict[str, str] = {}
    for f in (API_ROOT / ".env", LIVE_ROOT / ".env"):
        if f.is_file():
            for line in f.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                out.setdefault(k.strip(), v.strip().strip('"').strip("'"))
            break
    return out


def _rename(url: str, db: str) -> str:
    p = urlparse(url)
    return urlunparse(p._replace(path=f"/{db}"))


def pin(mode: str) -> None:
    global _MODE
    if "app" in sys.modules or any(m.startswith("app.") for m in sys.modules):
        raise SystemExit("STOP: pin() must run before app is imported")
    sys.path.insert(0, str(API_ROOT))
    os.chdir(API_ROOT)
    os.environ.pop("ALLOW_TESTS_ON_DEV_DB", None)
    vals = _env_file()
    for k, v in vals.items():
        if k in DB_KEYS or k not in os.environ:
            os.environ[k] = v
    for k in DB_KEYS:
        if k not in vals:
            os.environ.pop(k, None)
    os.environ["CELERY_BROKER_URL"] = "redis://localhost:6379/12"
    os.environ["CELERY_RESULT_BACKEND"] = "redis://localhost:6379/13"
    os.environ["REDIS_URL"] = "redis://localhost:6379/14"
    os.environ.pop("CIP_DEV_CELERY_DISPATCH", None)
    if mode == "cip_ro":
        # Every connection of every engine: read-only session characteristics, set on connect,
        # before SQLAlchemy can use it. Postgres then refuses any write.
        from sqlalchemy import event
        from sqlalchemy.engine import Engine

        @event.listens_for(Engine, "connect")
        def _read_only(dbapi_conn, _record):  # noqa: ANN001
            autocommit = getattr(dbapi_conn, "autocommit", None)
            cur = dbapi_conn.cursor()
            cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
            cur.execute("SET default_transaction_read_only = on")
            cur.close()
            if autocommit is False:
                dbapi_conn.commit()

        os.environ["LOCAL_STORAGE_PATH"] = str(LIVE_STORAGE)  # read only: storage.read
    elif mode == "cip_test":
        for k in DB_KEYS:
            if os.environ.get(k):
                os.environ[k] = _rename(os.environ[k], "cip_test")
        os.environ.pop("PGOPTIONS", None)
        store = OUT / "storage"
        store.mkdir(parents=True, exist_ok=True)
        os.environ["LOCAL_STORAGE_PATH"] = str(store)
    else:
        raise SystemExit(f"unknown mode {mode}")
    _MODE = mode
    OUT.mkdir(parents=True, exist_ok=True)


def check() -> None:
    from sqlalchemy import text

    from app.db.session_sync import SessionLocal

    with SessionLocal() as db:
        name = db.execute(text("select current_database()")).scalar()
        ro = db.execute(text("show transaction_read_only")).scalar()
        if _MODE == "cip_ro":
            try:
                db.execute(text("create temporary table _ro_probe(x int)"))
                raise SystemExit("STOP: a write succeeded on cip")
            except SystemExit:
                raise
            except Exception:  # noqa: BLE001 - the refusal is the proof
                db.rollback()
                print("write refused by Postgres (read-only transaction): ok", flush=True)
    print(f"current_database()={name} transaction_read_only={ro} mode={_MODE}", flush=True)
    if _MODE == "cip_ro" and (name != "cip" or ro != "on"):
        raise SystemExit("STOP: expected cip with read-only transactions")
    if _MODE == "cip_test" and name != "cip_test":
        raise SystemExit("STOP: expected cip_test")
