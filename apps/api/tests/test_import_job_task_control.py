"""Cancel/retry import job background tasks."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

import app.api.v1.endpoints.imports as imports_api
import app.api.v1.endpoints.shipment_evidence as shipment_api
import app.services.imports.import_pipeline_dispatch_claim as claim_mod
from app.services.imports.import_job_background_metadata import pipeline_dispatch_conflict_message
from app.services.imports.import_job_task_control import (
    cancel_import_job_sync,
    prepare_import_job_retry_sync,
)
from app.services.imports.import_pipeline_dispatch_claim import PipelineDispatchBusyError


def test_cancel_import_job_revokes_clears_and_marks_failed() -> None:
    mock_session = MagicMock()
    mock_job = MagicMock()
    mock_job.id = 7
    mock_job.status = "running"
    mock_job.staged_metadata = {"celery_task_id": "task-abc", "dsi_bulk_task": {"task_id": "bulk-1"}}
    mock_session.get.return_value = mock_job

    with patch("app.services.imports.import_job_task_control._revoke_celery_tasks") as mock_revoke:
        out = cancel_import_job_sync(mock_session, 7)

    mock_revoke.assert_called_once_with(["task-abc", "bulk-1"])
    assert mock_job.status == "failed"
    assert mock_job.error_summary == "Cancelled by user"
    assert mock_job.staged_metadata is None
    assert out == {"cancelled": True, "job_id": 7, "previous_status": "running"}
    mock_session.commit.assert_called_once()


def test_cancel_import_job_clears_all_registered_slots() -> None:
    """Regression: cancel must clear every background-task slot, not just main/dsi_bulk.

    Previously pm_commit_task / pm_validate_task / dsi_soh/velocity/forecasting and
    lineup_parse slots survived cancel/retry and kept showing in the activity feed.
    """
    mock_session = MagicMock()
    mock_job = MagicMock()
    mock_job.id = 21
    mock_job.status = "running"
    mock_job.staged_metadata = {
        "celery_task_id": "main-1",
        "pm_commit_task": {"task_id": "commit-1"},
        "dsi_soh_reconcile_task": {"task_id": "soh-1"},
        "dsi_velocity_compute_task": {"task_id": "vel-1"},
        "dsi_forecasting_task": {"task_id": "fc-1"},
        "lineup_parse_task": {"task_id": "lp-1"},
        "dsi_validate_total_rows": 5,
    }
    mock_session.get.return_value = mock_job

    with patch("app.services.imports.import_job_task_control._revoke_celery_tasks") as mock_revoke:
        cancel_import_job_sync(mock_session, 21)

    # Every slot's Celery task is revoked (registry order), not just main/dsi_bulk.
    mock_revoke.assert_called_once_with(["main-1", "soh-1", "vel-1", "fc-1", "commit-1", "lp-1"])
    # Only the non-task scalar survives; every slot is gone (no orphans).
    assert mock_job.staged_metadata == {"dsi_validate_total_rows": 5}


def test_cancel_import_job_stale_no_celery_ids() -> None:
    mock_session = MagicMock()
    mock_job = MagicMock()
    mock_job.id = 8
    mock_job.status = "pending"
    mock_job.staged_metadata = {"celery_task_id": "stale-id"}
    mock_session.get.return_value = mock_job

    with patch("app.services.imports.import_job_task_control._revoke_celery_tasks") as mock_revoke:
        out = cancel_import_job_sync(mock_session, 8)

    mock_revoke.assert_called_once_with(["stale-id"])
    assert out["cancelled"] is True
    assert mock_job.status == "failed"


def test_prepare_import_job_retry_requires_failed() -> None:
    mock_session = MagicMock()
    mock_job = MagicMock()
    mock_job.status = "running"
    mock_job.template_slug = "distributor_inventory"
    mock_session.get.return_value = mock_job

    try:
        prepare_import_job_retry_sync(mock_session, 1)
        assert False, "expected ValueError"
    except ValueError as exc:
        assert str(exc) == "job_not_failed"


def test_prepare_import_job_retry_resets_job() -> None:
    mock_session = MagicMock()
    mock_job = MagicMock()
    mock_job.id = 9
    mock_job.status = "failed"
    mock_job.error_summary = "Cancelled by user"
    mock_job.template_slug = "distributor_inventory"
    mock_job.staged_metadata = None
    mock_session.get.return_value = mock_job

    job = prepare_import_job_retry_sync(mock_session, 9)

    assert job.status == "pending"
    assert job.error_summary is None
    assert job.stage == "dsi_mapping_ready"
    mock_session.commit.assert_called_once()


def test_prepare_import_job_retry_resets_failed_shipment_validation() -> None:
    mock_session = MagicMock()
    mock_job = MagicMock()
    mock_job.id = 11
    mock_job.status = "failed"
    mock_job.error_summary = "parser blew up"
    mock_job.template_slug = "inbound_shipments"
    mock_job.import_mode = "validate"
    mock_job.staged_metadata = None
    mock_session.get.return_value = mock_job

    job = prepare_import_job_retry_sync(mock_session, 11)

    assert job.stage == "shipment_mapping_ready"
    assert job.status == "pending"
    assert job.import_mode == "validate"


def test_cancel_import_job_stamps_completed_at() -> None:
    mock_session = MagicMock()
    mock_job = MagicMock()
    mock_job.id = 7
    mock_job.status = "running"
    mock_job.staged_metadata = {}
    mock_session.get.return_value = mock_job

    cancel_import_job_sync(mock_session, 7)

    assert isinstance(mock_job.completed_at, datetime)
    assert mock_job.completed_at.tzinfo is timezone.utc
    assert mock_job.status == "failed"
    assert mock_job.error_summary == "Cancelled by user"
    assert mock_job.stage == "failed"


class _RetrySession:
    """Stand-in session. These tests never open a database connection."""

    def __init__(self, job: SimpleNamespace, *, facts: int = 0, evidence: int = 4) -> None:
        self.job = job
        self.facts = facts
        self.evidence = evidence
        self.rollbacks = 0
        self.commits = 0
        self._scalars = 0

    def __enter__(self) -> _RetrySession:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def execute(self, _stmt: object) -> SimpleNamespace:
        job = self.job
        return SimpleNamespace(scalar_one_or_none=lambda: job)

    def scalar(self, _stmt: object) -> int:
        self._scalars += 1
        return self.facts if self._scalars == 1 else self.evidence

    def add(self, _job: object) -> None:
        return None

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def refresh(self, _job: object) -> None:
        return None

    def get(self, *_args: object, **_kwargs: object) -> SimpleNamespace:
        return self.job


def _failed_apply_job(**overrides: object) -> SimpleNamespace:
    job = SimpleNamespace(
        id=42,
        status="failed",
        stage="failed",
        import_mode="apply",
        template_slug="inbound_shipments",
        error_summary="fact write failed",
        staged_metadata={},
    )
    for key, value in overrides.items():
        setattr(job, key, value)
    return job


def test_inline_shipment_apply_retry_returns_200_not_queued(monkeypatch) -> None:
    gate = _failed_apply_job()
    fresh = _failed_apply_job(status="completed", stage="loaded")
    session = _RetrySession(fresh)

    async def _get(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return gate

    monkeypatch.setattr(imports_api, "_open_import_job_session", lambda: session)
    monkeypatch.setattr(
        "app.services.imports.import_job_task_control.prepare_failed_shipment_apply_retry_sync",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(shipment_api, "_dispatch_shipment_apply", lambda _job_id: (False, None))

    result = asyncio.run(imports_api.post_retry_import_job(42, SimpleNamespace(get=_get), {"role": "admin"}))

    assert result == {
        "queued": False,
        "async": False,
        "job_id": 42,
        "kind": "shipment_import",
        "status": "completed",
        "stage": "loaded",
    }


def test_busy_shipment_apply_retry_returns_409_and_rolls_back(monkeypatch) -> None:
    job = _failed_apply_job()
    session = _RetrySession(job)

    async def _get(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return job

    def _busy(*_args: object, **_kwargs: object) -> None:
        raise PipelineDispatchBusyError(42)

    monkeypatch.setattr(imports_api, "_open_import_job_session", lambda: session)
    monkeypatch.setattr(claim_mod, "claim_import_pipeline_dispatch_sync", _busy)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(imports_api.post_retry_import_job(42, SimpleNamespace(get=_get), {"role": "admin"}))

    assert exc.value.status_code == 409
    assert exc.value.detail == {
        "error": "pipeline_busy",
        "message": pipeline_dispatch_conflict_message(42),
    }
    assert session.rollbacks == 1
    assert session.commits == 0
    assert job.status == "failed"
