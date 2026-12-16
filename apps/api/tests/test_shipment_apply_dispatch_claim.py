"""Shipment apply reuses the pipeline dispatch claim. No live database."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import app.api.v1.endpoints.shipment_evidence as shipment_api
import app.services.imports.import_pipeline_dispatch_claim as claim_mod
from app.services.imports.background_tasks import shipment_completion_phase_label


def _job(**overrides: object) -> SimpleNamespace:
    base = dict(
        id=42,
        template_slug="inbound_shipments",
        status="completed",
        stage="validated",
        import_mode="validate",
        staged_metadata={},
        error_summary="old",
        completed_at="yesterday",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class _LockedSession:
    def __init__(self, job: SimpleNamespace) -> None:
        self.job = job
        self._lock = threading.RLock()
        self._holds: dict[int, int] = {}

    def __enter__(self) -> _LockedSession:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def execute(self, _stmt: object) -> SimpleNamespace:
        self._lock.acquire()
        ident = threading.get_ident()
        self._holds[ident] = self._holds.get(ident, 0) + 1
        job = self.job

        class _Result:
            def scalar_one_or_none(self) -> SimpleNamespace:
                return job

        return SimpleNamespace(scalar_one_or_none=_Result().scalar_one_or_none)

    def add(self, _job: object) -> None:
        return None

    def flush(self) -> None:
        return None

    def _release(self) -> None:
        ident = threading.get_ident()
        holds = self._holds.get(ident, 0)
        self._holds[ident] = 0
        for _ in range(holds):
            self._lock.release()

    def commit(self) -> None:
        self._release()

    def rollback(self) -> None:
        self._release()

    def refresh(self, _job: object) -> None:
        return None


def _bind(monkeypatch: pytest.MonkeyPatch, job: SimpleNamespace) -> _LockedSession:
    session = _LockedSession(job)
    monkeypatch.setattr(claim_mod, "read_main_celery_state", lambda *_a, **_k: None)
    return session


def test_concurrent_apply_claims_once(monkeypatch: pytest.MonkeyPatch) -> None:
    job = _job()
    session = _bind(monkeypatch, job)
    outcomes: list[str] = []

    def _attempt() -> None:
        try:
            outcomes.append(shipment_api.claim_shipment_apply_in_session(session, 42))
        except HTTPException as exc:
            outcomes.append(f"http-{exc.status_code}")

    first = threading.Thread(target=_attempt)
    second = threading.Thread(target=_attempt)
    first.start()
    second.start()
    first.join(timeout=5)
    second.join(timeout=5)

    assert outcomes.count("claimed") == 1
    assert outcomes.count("http-409") == 1
    assert job.status == "running"
    assert job.import_mode == "apply"
    assert job.staged_metadata.get("pipeline_queued_at")
    assert job.staged_metadata.get("pipeline_dispatch_claim")


def test_loaded_apply_does_not_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    job = _job(stage="loaded", status="completed", import_mode="apply")
    session = _bind(monkeypatch, job)
    assert shipment_api.claim_shipment_apply_in_session(session, 42) == "already_loaded"
    assert job.status == "completed"
    assert "pipeline_dispatch_claim" not in job.staged_metadata


def test_apply_rejects_a_job_that_is_not_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    job = _job(stage="shipment_mapping_ready", status="completed")
    session = _bind(monkeypatch, job)
    with pytest.raises(HTTPException) as exc:
        shipment_api.claim_shipment_apply_in_session(session, 42)
    assert exc.value.status_code == 400
    assert job.status == "completed"


def test_unknown_review_count_is_not_ready_to_apply() -> None:
    assert (
        shipment_completion_phase_label(stage="validated", status="completed", needs_review=None)
        == "Validation finished"
    )
    assert (
        shipment_completion_phase_label(stage="validated", status="completed", needs_review=0)
        == "Ready to apply"
    )
    assert (
        shipment_completion_phase_label(stage="validated", status="completed", needs_review=4)
        == "Review required"
    )
    assert shipment_completion_phase_label(stage="loaded", status="completed", needs_review=4) == "Applied"
    assert (
        shipment_completion_phase_label(
            stage="validated",
            status="completed",
            needs_review=0,
            error_summary="Cancelled by user",
        )
        == "Cancelled by user"
    )


def test_background_menu_keeps_a_finished_shipment_when_nothing_is_running(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.imports import background_tasks as tasks

    async def _none(**_kwargs: object) -> list[dict[str, object]]:
        return []

    finished = {
        "task_id": "shipment-done-9",
        "import_job_id": 9,
        "status": "succeeded",
        "phase_label": "Review required",
    }
    monkeypatch.setattr(tasks, "list_active_import_background_tasks", _none)
    monkeypatch.setattr(tasks, "list_recent_failed_import_background_tasks_sync", lambda **_k: [])
    monkeypatch.setattr(tasks, "list_recent_completed_shipment_background_tasks_sync", lambda **_k: [finished])

    payload = asyncio.run(tasks.list_import_background_tasks_for_ui())

    assert payload["active_count"] == 0
    assert payload["tasks"] == [finished]


def test_running_shipment_hides_its_finished_menu_row(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.imports import background_tasks as tasks

    async def _running(**_kwargs: object) -> list[dict[str, object]]:
        return [{"task_id": "live-9", "import_job_id": 9, "status": "running"}]

    monkeypatch.setattr(tasks, "list_active_import_background_tasks", _running)
    monkeypatch.setattr(tasks, "list_recent_failed_import_background_tasks_sync", lambda **_k: [])
    monkeypatch.setattr(
        tasks,
        "list_recent_completed_shipment_background_tasks_sync",
        lambda **_k: [{"task_id": "shipment-done-9", "import_job_id": 9, "status": "succeeded"}],
    )

    payload = asyncio.run(tasks.list_import_background_tasks_for_ui())

    assert [row["status"] for row in payload["tasks"]] == ["running"]


def test_recent_shipment_completions_use_completed_at() -> None:
    from datetime import datetime, timezone

    from sqlalchemy.dialects import postgresql

    from app.services.imports.background_tasks import recent_completed_shipment_jobs_select

    stmt = recent_completed_shipment_jobs_select(datetime(2026, 12, 16, tzinfo=timezone.utc))
    compiled = str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})).lower()
    assert "import_job.completed_at >=" in compiled
    assert "import_job.updated_at >=" not in compiled
    assert "import_job.completed_at desc" in compiled
    assert "cancelled by user" in compiled


def test_shipment_apply_retry_recovery_decisions() -> None:
    from app.services.imports.import_job_task_control import shipment_apply_retry_recovery

    args = dict(import_mode="apply", status="failed", fact_count=0, evidence_count=3)
    assert shipment_apply_retry_recovery(**args) == "reapply"
    assert shipment_apply_retry_recovery(**{**args, "import_mode": "validate"}) == "not_apply"
    assert shipment_apply_retry_recovery(**{**args, "fact_count": 2}) == "unsafe_facts"
    assert shipment_apply_retry_recovery(**{**args, "evidence_count": 0}) == "needs_validation"
    assert shipment_apply_retry_recovery(**{**args, "status": "running"}) == "not_failed"


class _CountSession(_LockedSession):
    def __init__(self, job: SimpleNamespace, *, facts: int, evidence: int) -> None:
        super().__init__(job)
        self.facts = facts
        self.evidence = evidence
        self.statements: list[str] = []

    def execute(self, stmt: object) -> SimpleNamespace:
        self.statements.append(str(stmt).lower())
        return super().execute(stmt)

    def scalar(self, stmt: object) -> int:
        sql = str(stmt).lower()
        self.statements.append(sql)
        if "fact_inbound_shipment" in sql:
            return self.facts
        if "shipment_evidence_line" in sql:
            return self.evidence
        raise AssertionError(sql)


def test_failed_apply_retry_reclaims_and_keeps_the_stage_for_apply(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.imports.import_job_task_control import prepare_failed_shipment_apply_retry_sync

    job = _job(status="failed", stage="failed", import_mode="apply", error_summary="fact write failed")
    session = _CountSession(job, facts=0, evidence=8)
    monkeypatch.setattr(claim_mod, "read_main_celery_state", lambda *_a, **_k: None)

    prepare_failed_shipment_apply_retry_sync(session, 42)

    assert job.stage == "validated"
    assert job.status == "running"
    assert job.import_mode == "apply"
    assert not any("delete" in sql for sql in session.statements)


def test_apply_retry_refuses_when_facts_already_exist(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.imports.import_job_task_control import (
        ShipmentApplyRetryBlocked,
        prepare_failed_shipment_apply_retry_sync,
    )

    job = _job(status="failed", stage="failed", import_mode="apply")
    session = _CountSession(job, facts=4, evidence=8)
    monkeypatch.setattr(claim_mod, "read_main_celery_state", lambda *_a, **_k: None)

    with pytest.raises(ShipmentApplyRetryBlocked) as exc:
        prepare_failed_shipment_apply_retry_sync(session, 42)

    assert exc.value.code == "unsafe_facts"
    assert job.stage == "failed"
    assert job.status == "failed"


def test_apply_retry_refuses_without_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.imports.import_job_task_control import (
        ShipmentApplyRetryBlocked,
        prepare_failed_shipment_apply_retry_sync,
    )

    job = _job(status="failed", stage="failed", import_mode="apply")
    session = _CountSession(job, facts=0, evidence=0)
    monkeypatch.setattr(claim_mod, "read_main_celery_state", lambda *_a, **_k: None)

    with pytest.raises(ShipmentApplyRetryBlocked) as exc:
        prepare_failed_shipment_apply_retry_sync(session, 42)

    assert exc.value.code == "needs_validation"
    assert job.stage == "failed"


def test_concurrent_apply_retry_claims_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.imports.import_job_task_control import prepare_failed_shipment_apply_retry_sync

    job = _job(status="failed", stage="failed", import_mode="apply")
    session = _CountSession(job, facts=0, evidence=2)
    monkeypatch.setattr(claim_mod, "read_main_celery_state", lambda *_a, **_k: None)
    outcomes: list[str] = []

    def _attempt() -> None:
        try:
            prepare_failed_shipment_apply_retry_sync(session, 42)
            outcomes.append("claimed")
        except ValueError as exc:
            outcomes.append(str(exc))

    first = threading.Thread(target=_attempt)
    second = threading.Thread(target=_attempt)
    first.start()
    second.start()
    first.join(timeout=5)
    second.join(timeout=5)

    assert outcomes.count("claimed") == 1
    assert outcomes.count("job_not_failed") == 1
    assert job.status == "running"
