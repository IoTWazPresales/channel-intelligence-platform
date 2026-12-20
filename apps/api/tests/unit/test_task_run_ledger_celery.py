"""Ledger entity mapping for every registered Celery task. No database."""

from __future__ import annotations

import inspect
from types import UnionType
from typing import Union, get_args, get_origin
from unittest.mock import patch

import app.worker.tasks  # noqa: F401
from app.services.task_run_ledger import (
    ENTITY_COMPETITION_PREVIEW,
    ENTITY_IMPORT_JOB,
    entity_from_task_args,
)
from app.worker.celery_app import celery_app


def _first_parameter(task) -> inspect.Parameter | None:
    signature = inspect.signature(task.run)
    parameters = [item for item in signature.parameters.values() if item.name != "self"]
    if not parameters:
        return None
    return parameters[0]


def _annotation_is_int(annotation: object) -> bool:
    if annotation is int:
        return True
    origin = get_origin(annotation)
    if origin in (Union, UnionType):
        return all(arg is type(None) or arg is int for arg in get_args(annotation))
    return False


def _sample_non_int(annotation: object) -> object:
    origin = get_origin(annotation)
    if annotation is str or origin in (Union, UnionType) and str in get_args(annotation):
        return "default"
    if origin in (list, tuple) or annotation in (list, tuple):
        return [7]
    if origin is dict or annotation is dict:
        return {"survivor_id": 3}
    return "default"


def test_every_registered_task_has_a_branch_or_an_int_first_parameter() -> None:
    names = sorted(name for name in celery_app.tasks if not name.startswith("celery."))
    assert "listing_capture.competition_preview" in names
    assert len(names) >= 40
    for name in names:
        task = celery_app.tasks[name]
        first = _first_parameter(task)
        if first is None:
            entity_type, entity_id = entity_from_task_args(name, ())
        elif _annotation_is_int(first.annotation):
            entity_type, entity_id = entity_from_task_args(name, (1,))
            if name.startswith("imports.") or name == "commercial_planner.parse_lineup_case":
                assert entity_type == ENTITY_IMPORT_JOB
                assert entity_id == 1
        else:
            sample = _sample_non_int(first.annotation)
            entity_type, entity_id = entity_from_task_args(name, (sample,))
        assert isinstance(entity_type, str) and entity_type
        assert isinstance(entity_id, int)


def test_competition_preview_ledger_accepts_a_text_tenant() -> None:
    assert entity_from_task_args(
        "listing_capture.competition_preview",
        ("default", "prev-1"),
    ) == (ENTITY_COMPETITION_PREVIEW, 0)


def test_competition_preview_runs_through_the_ledger_wrapper() -> None:
    from app.worker.tasks import listing_capture_competition_preview_task

    task = listing_capture_competition_preview_task
    seen: dict[str, object] = {}

    def _running(task_run_id: str, **kwargs: object) -> None:
        seen["id"] = task_run_id
        seen.update(kwargs)

    task.push_request(id="task-competition-1")
    try:
        with (
            patch("app.worker.ledger_task.ensure_task_run_running", side_effect=_running),
            patch("app.worker.ledger_task.mark_task_run_succeeded") as succeeded,
            patch.object(task, "run", return_value={"status": "failed", "error": "live_fetch_off"}),
        ):
            result = task("default", "prev-1")
    finally:
        task.pop_request()

    assert result == {"status": "failed", "error": "live_fetch_off"}
    assert seen["id"] == "task-competition-1"
    assert seen["task_name"] == "listing_capture.competition_preview"
    assert seen["entity_type"] == ENTITY_COMPETITION_PREVIEW
    assert seen["entity_id"] == 0
    succeeded.assert_called_once_with("task-competition-1")
