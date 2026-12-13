"""Read-only: is the live stack running or queueing import work? Exit 0 = idle, 3 = busy.

cip (read-only session): import tasks started in the last 6 hours still marked running or
queued, and import jobs in a working status updated in the last 30 minutes. Live Celery broker
(the default redis://localhost:6379/1; read-only LLEN/HLEN): messages waiting per queue and
unacked deliveries. Older 'running' task rows are left by workers that died and are listed only.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

common.pin("cip_ro")
common.check()
import redis  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db.session_sync import SessionLocal  # noqa: E402

LIVE_BROKER = "redis://localhost:6379/1"

with SessionLocal() as db:
    tasks = db.execute(text(
        "select task_name, entity_id, state, started_at from task_run where state in ('queued','running')"
        " and started_at > now() - interval '6 hours' order by started_at desc"
    )).all()
    stale = db.scalar(text(
        "select count(*) from task_run where state in ('queued','running') and started_at <= now() - interval '6 hours'"
    ))
    jobs = db.execute(text(
        "select id, template_slug, status, stage, updated_at from import_job"
        " where status in ('queued','running','processing','validating','applying')"
        " or (status = 'pending' and updated_at > now() - interval '30 minutes') order by id desc"
    )).all()
    db.rollback()

r = redis.Redis.from_url(LIVE_BROKER)
queues = {q: r.llen(q) for q in ("interactive", "batch", "celery")}
unacked = r.hlen("unacked")
print("recent open tasks (6 h):", [tuple(map(str, t)) for t in tasks])
print("older 'running' task rows (dead workers, ignored):", stale)
print("working or recently touched import jobs:", [tuple(map(str, j)) for j in jobs])
print("live broker queues:", queues, "unacked:", unacked)
busy = bool(tasks or jobs or any(queues.values()) or unacked)
print("BUSY" if busy else "IDLE")
sys.exit(3 if busy else 0)
