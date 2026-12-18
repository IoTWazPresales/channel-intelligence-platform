"""Competition preview start. No database and no retailer fetch."""

from __future__ import annotations

import json

from app.api.v1.endpoints import competition_discovery as endpoint


class _Store:
    def __init__(self) -> None:
        self.saved: list[tuple[str, str, dict]] = []
        self.remembered: list[tuple[str, str]] = []

    def save(self, tenant_id: str, preview_id: str, plan: dict) -> None:
        self.saved.append((tenant_id, preview_id, plan))

    def remember(self, tenant_id: str, preview_id: str) -> None:
        self.remembered.append((tenant_id, preview_id))

    def load(self, tenant_id: str, preview_id: str) -> dict | None:
        for saved_tenant, saved_id, plan in reversed(self.saved):
            if saved_tenant == tenant_id and saved_id == preview_id:
                return plan
        return None


def test_live_fetch_off_does_not_queue_or_insert(monkeypatch) -> None:
    monkeypatch.setattr(endpoint, "listing_live_fetch_enabled", lambda: False)

    def refuse(*_args, **_kwargs):
        raise AssertionError("store")

    monkeypatch.setattr(endpoint, "default_plan_store", refuse)
    monkeypatch.setattr(endpoint, "dispatch_competition_preview", refuse)
    response = endpoint.post_preview({"tenant_id": "tenant-a", "role": "steward"})
    assert response.status_code == 409
    assert json.loads(response.body)["code"] == "live_fetch_off"


def test_start_queues_the_existing_task_and_does_not_apply(monkeypatch) -> None:
    store = _Store()
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(endpoint, "listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr(endpoint, "default_plan_store", lambda: store)

    def send(tenant_id: str, preview_id: str) -> None:
        sent.append((tenant_id, preview_id))

    monkeypatch.setattr(endpoint, "dispatch_competition_preview", send)

    def refuse_apply(*_args, **_kwargs):
        raise AssertionError("apply")

    monkeypatch.setattr(
        "app.services.listing_capture.web_discovery.competition_apply.apply_competition_plan",
        refuse_apply,
    )
    response = endpoint.post_preview({"tenant_id": "tenant-a", "id": "1", "role": "steward"})
    body = json.loads(response.body)
    assert response.status_code == 202
    assert body["status"] == "queued"
    assert sent == [("tenant-a", body["preview_id"])]
    assert store.saved[0][2]["status"] == "queued"
    assert store.saved[0][2]["candidates"] == []
    assert store.remembered == [("tenant-a", body["preview_id"])]


def test_dispatch_names_the_existing_preview_task(monkeypatch) -> None:
    sent: dict = {}

    class _App:
        def send_task(self, name, args, ignore_result):
            sent["name"] = name
            sent["args"] = args
            sent["ignore_result"] = ignore_result

    monkeypatch.setattr("app.worker.celery_app.celery_app", _App())
    endpoint.dispatch_competition_preview("tenant-a", "preview-1")
    assert sent == {
        "name": "listing_capture.competition_preview",
        "args": ["tenant-a", "preview-1"],
        "ignore_result": True,
    }
