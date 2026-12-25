from celery import Celery
from celery.schedules import crontab, schedule
from celery.signals import worker_ready
import logging
import os

from app.core.config import get_settings
from app.services.report_schedule_runner import report_schedule_poll_interval_seconds
from app.worker.celery_queues import build_task_routes, dev_beat_disabled
from app.worker.code_pin import describe_worker_code_pin
from app.worker.ledger_task import LedgerTask

logger = logging.getLogger(__name__)

settings = get_settings()

celery_app = Celery(
    "cip",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)

celery_app.Task = LedgerTask

celery_app.conf.task_track_started = True


def build_beat_schedule() -> dict:
    """Celery beat entries when beat is enabled (Docker/prod, or CIP_ENABLE_DEV_BEAT=1).

    Calendar report cadence still lives on ``report_schedule.next_run_at``. The reports
    task is an interval so a beat process that was down over Monday 07:00 UTC still
    notices overdue rows on the next tick — same catch-up contract as the API poller.
    """
    return {
        "imports-reap-stale-running-jobs": {
            "task": "imports.reap_stale_running_jobs",
            "schedule": schedule(
                run_every=float(os.environ.get("CIP_RUNNING_JOB_REAPER_INTERVAL_SECONDS", "120"))
            ),
        },
        # CST expected-report tracker (spec §10.4.4.5): due Mon / late Tue / missing thereafter.
        # Daily morning pass is enough; advance_cst_report_slots is idempotent.
        "cst-advance-report-slots": {
            "task": "imports.cst_advance_report_slots",
            "schedule": crontab(hour=6, minute=15),
        },
        # Daily at 05:20 UTC. The listing-capture poll runs every 30 minutes
        # (minute */30, all day), not only at 05:30. Also callable on demand (on_demand=True).
        "listing-capture-autoconfigure": {
            "task": "listing_capture.autoconfigure_sites",
            # 05:20 UTC wakes the process. The gap between a tenant's runs is
            # discovery.scheduled_run_debounce_hours, not this clock.
            "schedule": crontab(hour=5, minute=20),
        },
        # Listing Capture poller (LC-U1): gated no-op unless schedule enabled + listings exist.
        "listing-capture-poll": {
            "task": "listing_capture.poll_listings",
            "schedule": crontab(minute="*/30"),
        },
        # Continues matching runs that already started and then had to wait (a paused site) or lost
        # their worker. It never starts a run.
        "listing-capture-resume-matching": {
            "task": "listing_capture.resume_matching",
            "schedule": crontab(minute="*/10"),
        },
        # N-0101 snapshot retention (Warren 2026-10-08): clear raw page snapshots older than
        # 90 days; payload only, observation rows kept. Bounded batches + time limit.
        "listing-capture-snapshot-retention": {
            "task": "listing_capture.clear_expired_snapshots",
            "schedule": crontab(hour=3, minute=15),
        },
        # BACKLOG-098: deliver due calendar schedules (including catch-up).
        # Only delivers ReportSchedule rows with enabled=True (config/opt-in).
        "reports-run-due-schedules": {
            "task": "reports.run_due_schedules",
            "schedule": schedule(run_every=float(report_schedule_poll_interval_seconds())),
        },
        # Booked FX: ECB daily ZAR/USD via Frankfurter. API lifespan poller covers Windows-without-beat.
        "cpor-fetch-daily-fx-rate": {
            "task": "cpor.fetch_daily_fx_rate",
            "schedule": crontab(hour=6, minute=30),
        },
        # CPOR close for review (Warren 2026-11-27): active sell-through promotions whose window
        # ended are reconciled and moved to `ended`. Idempotent: only `active` cases close.
        "cpor-close-ended-windows-for-review": {
            "task": "cpor.close_ended_windows_for_review",
            "schedule": crontab(hour=6, minute=45),
        },
    }


# Periodic maintenance — local dev: `pnpm dev:worker` (Unix: worker --beat; Windows: sibling beat process).
# Docker/prod: separate `beat` service in docker-compose.
# Windows solo dev disables beat by default (BACKLOG-038); set CIP_ENABLE_DEV_BEAT=1 to re-enable.
# Daily Windows topology (`pnpm dev:api-web`) has no beat — API lifespan poller catch-up covers 098.
if dev_beat_disabled():
    celery_app.conf.beat_schedule = {}
else:
    celery_app.conf.beat_schedule = build_beat_schedule()

# Interactive steward tasks vs batch validate/apply (BACKLOG-039). Workers must subscribe with
# ``-Q interactive,batch,celery`` (interactive first) — see scripts/dev-worker.js and docker-compose.
celery_app.conf.task_routes = build_task_routes()

import app.worker.tasks  # noqa: E402, F401 — register tasks
import app.worker.job_log_signals  # noqa: E402, F401 — N-0089: tag import task log lines with the job id
import app.worker.liveness  # noqa: E402, F401 — N-0089: worker heartbeat in Redis for the stale-job reaper


@worker_ready.connect
def _log_worker_code_pin(**_kwargs) -> None:
    # BACKLOG-111: restart this process after lineup parser commits; pin is in worker logs.
    logger.info("%s", describe_worker_code_pin())


@worker_ready.connect
def _watch_for_matching(**_kwargs) -> None:
    # Imports confirm article codes in this process; the API installs the same watch for itself.
    from app.services.listing_capture.match_schedule import install_triggers

    install_triggers()


@worker_ready.connect
def _discover_when_worker_is_up(**_kwargs) -> None:
    # Step 3 (Warren, 25 Nov): discovery runs when the services are up, not only at the next 05:20 UTC
    # slot. Beat being off does not skip it. The tenant schedule, both timings and the debounce
    # still do. See app/services/listing_capture/autoconfig_schedule.py.
    from app.services.listing_capture.autoconfig_schedule import run_startup_autoconfigure

    run_startup_autoconfigure()
