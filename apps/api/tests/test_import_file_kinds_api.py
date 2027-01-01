"""Routes of the file kinds: who may call them, and what reaches the service. No DB writes."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api.v1.endpoints import import_file_kinds as routes
from app.core.security import Role, get_current_user
from app.main import app

client = TestClient(app)
ROOT = "/api/v1/imports/jobs/7"
BODY = {"kinds": [{"distributor_id": 3, "kind": "own"}]}


@pytest.fixture
def world(monkeypatch):
    out = SimpleNamespace(log=[], job=SimpleNamespace(
        id=7, template_slug="distributor_inventory", tenant_id="acme", stage="loaded", status="completed", staged_metadata={}, started_at=None,
    ))

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def get(self, _model, job_id):
            return out.job if job_id == 7 else None

        def commit(self):
            out.log.append("commit")

        def rollback(self):
            out.log.append("rollback")

    monkeypatch.setattr(routes, "SessionLocal", Session)
    monkeypatch.setattr(routes, "raise_if_import_pipeline_busy", lambda _job: None)
    monkeypatch.setattr(routes.rule, "job_file_kinds", lambda _db, job: {"job_id": job.id})
    monkeypatch.setattr(routes.rule, "preview_kinds", lambda _db, _job, kinds: [kinds and dict(kinds)])
    monkeypatch.setattr(routes.rule, "set_kinds", lambda _db, _job, kinds, user: out.log.append((dict(kinds), user)) or {3})
    monkeypatch.setattr(routes.follow_up, "enqueue_recompute", lambda *a, **k: out.log.append(("recompute", a, k)))
    monkeypatch.setattr(routes.follow_up, "enqueue_open_rows", lambda *a, **k: out.log.append(("open", a, k)) or "t1")
    yield out
    app.dependency_overrides.clear()


def _as(role: Role, tenant: str = "acme") -> None:
    async def user():
        return {"id": "u", "role": role, "tenant_id": tenant, "email": None, "display_name": "Someone"}

    app.dependency_overrides[get_current_user] = user


def test_a_viewer_may_look_but_not_change(world) -> None:
    _as(Role.VIEWER)
    assert client.get(f"{ROOT}/file-kinds").json() == {"job_id": 7}
    assert client.put(f"{ROOT}/file-kinds", json=BODY).status_code == 403
    assert client.post(f"{ROOT}/file-kinds/preview", json=BODY).status_code == 403
    assert client.post(f"{ROOT}/add-matched-rows").status_code == 403
    assert world.log == []


def test_another_tenant_does_not_find_the_file(world) -> None:
    _as(Role.STEWARD, tenant="other")
    assert client.get(f"{ROOT}/file-kinds").status_code == 404
    assert client.put(f"{ROOT}/file-kinds", json=BODY).status_code == 404
    assert world.log == []


def test_a_change_is_stored_first_and_then_worked_out_again(world) -> None:
    _as(Role.STEWARD)
    assert client.put(f"{ROOT}/file-kinds", json=BODY).status_code == 200
    assert world.log == [({3: "own"}, "Someone"), "commit", ("recompute", (7, {3}), {"tenant_id": "acme"})]


def test_an_unknown_kind_is_refused_and_the_preview_takes_no_kinds_too(world) -> None:
    _as(Role.STEWARD)
    assert client.put(f"{ROOT}/file-kinds", json={"kinds": [{"distributor_id": 3, "kind": "x"}]}).status_code == 422
    assert client.post(f"{ROOT}/file-kinds/preview", json={}).status_code == 200
    assert world.log == []


def test_part_of_the_product_lines_is_not_enough_for_a_loaded_file(world, monkeypatch) -> None:
    from fastapi import HTTPException

    token = routes.request_editable_product_lines.set(frozenset({"NB"}))
    try:
        user = {"id": "u", "role": Role.STEWARD, "tenant_id": "acme"}
        body = routes.FileKindsBody(**BODY)
        for call in (lambda: routes.put_file_kinds(7, body, user), lambda: routes.post_add_matched_rows(7, user)):
            with pytest.raises(HTTPException) as e:
                call()
            assert e.value.status_code == 403
        world.job.stage = "validated"
        assert routes.put_file_kinds(7, body, user) == {"job_id": 7}
    finally:
        routes.request_editable_product_lines.reset(token)


def test_matched_rows_are_added_only_to_a_loaded_file(world) -> None:
    _as(Role.STEWARD)
    assert client.post(f"{ROOT}/add-matched-rows").json() == {"task_id": "t1"}
    world.job.stage = "validated"
    assert client.post(f"{ROOT}/add-matched-rows").status_code == 409
    assert world.log == [("open", (7,), {"tenant_id": "acme", "every_file": False})]
