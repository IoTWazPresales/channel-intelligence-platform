"""Routes of the stored-row fill (BACKLOG-347): who may call them, and what reaches the service. No DB writes."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.v1.endpoints import product_master_gaps as routes
from app.core.security import Role, get_current_user
from app.main import app
from app.services.imports.stored_row_fill import base

client = TestClient(app)
ROOT = "/api/v1/product-master-gaps/stored-rows"
PICKS = [{"key": "k", "stamp": "s"}]


class _Session:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def commit(self) -> None:
        self.log.append("commit")

    def rollback(self) -> None:
        self.log.append("rollback")


@pytest.fixture
def log(monkeypatch):
    out: list[str] = []
    monkeypatch.setattr(routes, "SessionLocal", lambda: _Session(out))
    yield out
    app.dependency_overrides.clear()


def _as(role: Role, tenant: str = "acme") -> None:
    async def user():
        return {"id": "u", "role": role, "tenant_id": tenant, "email": None, "display_name": "Someone"}

    app.dependency_overrides[get_current_user] = user


def test_the_list_uses_the_tenant_of_the_user(log, monkeypatch) -> None:
    _as(Role.STEWARD)
    monkeypatch.setattr(base, "preview", lambda _db, importer, tenant: {"seen": [importer, tenant]})
    r = client.get(f"{ROOT}/shipments")
    assert (r.status_code, r.json()) == (200, {"seen": ["shipments", "acme"]})
    assert log == []


def test_a_viewer_may_not_see_fill_or_undo(log) -> None:
    _as(Role.VIEWER)
    assert client.get(f"{ROOT}/shipments").status_code == 403
    assert client.get(f"{ROOT}/shipments/other-products").status_code == 403
    assert client.get(f"{ROOT}/shipments/steps").status_code == 403
    assert client.post(f"{ROOT}/shipments/fill", json={"picks": PICKS, "confirm": True}).status_code == 403
    assert client.post(f"{ROOT}/steps/1/undo").status_code == 403
    assert log == []


def test_filling_needs_a_confirmation_and_a_known_importer(log) -> None:
    _as(Role.ADMIN)
    assert client.post(f"{ROOT}/shipments/fill", json={"picks": PICKS}).status_code == 400
    assert client.post(f"{ROOT}/shipments/fill", json={"picks": [], "confirm": True}).status_code == 422
    assert client.get(f"{ROOT}/something").status_code == 422
    assert log == []


def test_filling_saves_once_and_a_refusal_saves_nothing(log, monkeypatch) -> None:
    _as(Role.STEWARD)
    monkeypatch.setattr(base, "fill", lambda _db, importer, picks, *, tenant_id, user: {"got": [importer, picks, tenant_id]})
    r = client.post(f"{ROOT}/line_ups/fill", json={"picks": PICKS, "confirm": True})
    assert r.json() == {"got": ["line_ups", PICKS, "acme"]} and log == ["commit"]

    def refuse(*_a, **_k):
        raise base.FillError("Open it again")

    log.clear()
    monkeypatch.setattr(base, "fill", refuse)
    r = client.post(f"{ROOT}/line_ups/fill", json={"picks": PICKS, "confirm": True})
    assert (r.status_code, r.json()["detail"], log) == (409, "Open it again", ["rollback"])
    log.clear()
    monkeypatch.setattr(base, "undo", refuse)
    r = client.post(f"{ROOT}/steps/7/undo")
    assert (r.status_code, r.json()["detail"], log) == (409, "Open it again", ["rollback"])
