"""Isolated cip_test proof for tenant-scoped Apply recovery and endpoint replay."""

from __future__ import annotations

from app.models.iam import Tenant
from app.models.steward_audit import StewardAuditEvent
from app.services.listing_capture.web_discovery import apply as web_apply
from app.services.listing_capture.web_discovery import preview, scoring
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from tests.test_web_discovery_apply import ALPHA_HOST, PID, _entry, _store_plan
from tests.web_discovery_db import World

pytest_plugins = ("tests.web_discovery_db",)

OTHER_PREVIEW = "22222222-2222-4222-8222-222222222222"


def _ensure_tenant(session: Session, tenant: str) -> None:
    if session.get(Tenant, tenant) is None:
        session.add(Tenant(id=tenant, name=f"Synthetic {tenant}"))
        session.flush()


def test_apply_lookup_is_tenant_scoped_behind_newer_audit_events(
    outer_tx_session: Session, world: World, monkeypatch
) -> None:
    from app.api.v1.endpoints.listing_discovery import load_committed_apply

    db = outer_tx_session.execute(text("select current_database()")).scalar_one()
    print("current_database()", db)
    assert db == "cip_test"
    _ensure_tenant(outer_tx_session, world.tenant)
    other_tenant = f"{world.tenant}-b"
    _ensure_tenant(outer_tx_session, other_tenant)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.save_apply_intent",
        lambda *_a, **_k: None,
    )
    store = _store_plan(
        outer_tx_session,
        world,
        [_entry("c1", ALPHA_HOST, "user_confirmed", sources={scoring.SOURCE_USER})],
    )
    applied = web_apply.apply_plan(
        outer_tx_session,
        store,
        tenant_id=world.tenant,
        preview_id=PID,
        user={"email": "steward@example.test", "id": "steward-1"},
    )
    assert applied["sites_confirmed"] == 1
    outer_tx_session.add(
        StewardAuditEvent(
            tenant_id=other_tenant,
            actor="other-steward",
            action="discovery_apply",
            importer="listing_discovery",
            payload_json={
                "preview_id": PID,
                "tenant_id": other_tenant,
                "counts": {"sites_confirmed": 9},
                "confirmed_pairs": [{"customer_id": 99, "site_key": "other-site"}],
            },
        )
    )
    outer_tx_session.add(
        StewardAuditEvent(
            tenant_id=world.tenant,
            actor="conflict",
            action="discovery_apply",
            importer="listing_discovery",
            payload_json={
                "preview_id": PID,
                "tenant_id": other_tenant,
                "counts": {"sites_confirmed": 3},
                "confirmed_pairs": [{"customer_id": 77, "site_key": "conflict-site"}],
            },
        )
    )
    for index in range(200):
        outer_tx_session.add(
            StewardAuditEvent(
                tenant_id=world.tenant,
                actor="noise",
                action="discovery_apply",
                importer="listing_discovery",
                payload_json={
                    "preview_id": f"noise-{index}",
                    "tenant_id": world.tenant,
                    "counts": {"sites_confirmed": 0},
                },
            )
        )
    outer_tx_session.flush()
    recovered = load_committed_apply(outer_tx_session, world.tenant, PID)
    other = load_committed_apply(outer_tx_session, other_tenant, PID)
    assert recovered is not None
    assert recovered["sites_confirmed"] == 1
    assert recovered["confirmed_pairs"][0]["site_key"] != "other-site"
    assert other is not None
    assert other["sites_confirmed"] == 9
    conflict = outer_tx_session.scalar(
        select(StewardAuditEvent).where(StewardAuditEvent.actor == "conflict")
    )
    assert conflict is not None
    assert load_committed_apply(outer_tx_session, other_tenant, "missing-preview") is None


def test_post_apply_replay_after_lost_intent_and_plan(
    committed_world: World, monkeypatch
) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint
    from app.db.session_sync import SessionLocal
    from app.services.listing_capture.site_pause import MemorySitePauseStore

    dispatched: list[tuple[int, str]] = []
    with SessionLocal() as session:
        db = session.execute(text("select current_database()")).scalar_one()
        print("current_database()", db)
        assert db == "cip_test"
        _ensure_tenant(session, committed_world.tenant)
        session.commit()
        store = _store_plan(
            session,
            committed_world,
            [_entry("c1", ALPHA_HOST, "user_confirmed", sources={scoring.SOURCE_USER})],
        )
        monkeypatch.setattr(
            "app.services.listing_capture.autoconfig_schedule.save_apply_intent",
            lambda *_a, **_k: None,
        )
        monkeypatch.setattr(
            "app.services.listing_capture.autoconfig_schedule.read_apply_intent",
            lambda *_a, **_k: None,
        )
        applied = web_apply.apply_plan(
            session,
            store,
            tenant_id=committed_world.tenant,
            preview_id=PID,
            user={
                "email": "steward@example.test",
                "id": "steward-1",
                "tenant_id": committed_world.tenant,
            },
        )
        assert applied["sites_confirmed"] == 1
        plan = store.load(committed_world.tenant, PID) or {}
        plan["applied"] = {
            **(plan.get("applied") or applied),
            "setup_dispatches": [
                {
                    "customer_id": committed_world.alpha_id,
                    "site_key": plan["applied"]["confirmed_pairs"][0]["site_key"]
                    if plan.get("applied")
                    else applied["confirmed_pairs"][0]["site_key"],
                    "queued": True,
                    "status": "queued",
                }
            ],
        }
        store.save(committed_world.tenant, PID, plan)

    monkeypatch.setattr(endpoint, "get_plan_store", lambda: store)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: MemorySitePauseStore(),
    )
    monkeypatch.setattr(
        endpoint,
        "dispatch_autoconfigure",
        lambda tenant_id, customer_id=None, site_key=None, **_kwargs: dispatched.append(
            (int(customer_id), str(site_key))
        )
        or {"queued": True, "status": "queued"},
    )
    user = {"role": "steward", "tenant_id": committed_world.tenant}
    first = endpoint.post_apply(PID, user=user)
    second = endpoint.post_apply(PID, user=user)
    assert dispatched == []
    assert first["setup_dispatches"][0]["queued"] is True
    assert second["setup_dispatches"][0]["queued"] is True

    lost = preview.MemoryPlanStore()
    monkeypatch.setattr(endpoint, "get_plan_store", lambda: lost)
    unknown = endpoint.post_apply(PID, user=user)
    assert dispatched == []
    assert unknown.get("dispatch_unknown") is True

    with SessionLocal() as session:
        new_store = _store_plan(
            session,
            committed_world,
            [_entry("c1", ALPHA_HOST, "user_confirmed", sources={scoring.SOURCE_USER})],
            preview_id=OTHER_PREVIEW,
        )
    monkeypatch.setattr(endpoint, "get_plan_store", lambda: new_store)
    monkeypatch.setattr(endpoint, "load_committed_apply", lambda *_a, **_k: None)
    monkeypatch.setattr(
        endpoint.web_apply,
        "apply_plan",
        lambda *_a, **_k: {
            "sites_confirmed": 1,
            "confirmed_pairs": list(applied["confirmed_pairs"]),
            "skipped": [],
        },
    )
    fresh = endpoint.post_apply(OTHER_PREVIEW, user=user)
    pair = applied["confirmed_pairs"][0]
    assert dispatched == [(int(pair["customer_id"]), str(pair["site_key"]))]
    assert fresh["setup_dispatches"][0]["queued"] is True

    with SessionLocal() as session:
        session.execute(
            text("DELETE FROM steward_audit_event WHERE tenant_id = :t"),
            {"t": committed_world.tenant},
        )
        session.execute(text("DELETE FROM tenant WHERE id = :t"), {"t": committed_world.tenant})
        session.commit()
