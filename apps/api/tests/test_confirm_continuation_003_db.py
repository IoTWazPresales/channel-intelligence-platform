"""Isolated cip_test proof for Apply recovery and pair-scoped fetch selection."""

from __future__ import annotations

from app.models.dimensions import DimCustomer
from app.models.iam import Tenant
from app.models.listing_capture import CustomerListing
from app.models.steward_audit import StewardAuditEvent
from app.services.listing_capture.web_discovery import apply as web_apply
from app.services.listing_capture.web_discovery import preview, scoring
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from tests.test_web_discovery_apply import ALPHA_HOST, PID, _entry, _store_plan
from tests.web_discovery_db import World

pytest_plugins = ("tests.web_discovery_db",)


def test_apply_recovers_from_audit_when_intent_and_plan_save_fail(
    outer_tx_session: Session, world: World, monkeypatch
) -> None:
    db = outer_tx_session.execute(text("select current_database()")).scalar_one()
    print("current_database()", db)
    assert db == "cip_test"
    if outer_tx_session.get(Tenant, world.tenant) is None:
        outer_tx_session.add(Tenant(id=world.tenant, name="Synthetic apply tenant"))
        outer_tx_session.flush()
    store = _store_plan(
        outer_tx_session,
        world,
        [_entry("c1", ALPHA_HOST, "user_confirmed", sources={scoring.SOURCE_USER})],
    )
    user = {"email": "steward@example.test", "id": "steward-1"}
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.save_apply_intent",
        lambda *_a, **_k: None,
    )
    original_save = store.save

    def fail_save(*_a, **_k):
        raise preview.StoreUnavailable("plan save failed")

    store.save = fail_save  # type: ignore[method-assign]
    applied = web_apply.apply_plan(
        outer_tx_session, store, tenant_id=world.tenant, preview_id=PID, user=user
    )
    store.save = original_save  # type: ignore[method-assign]
    assert applied["sites_confirmed"] == 1
    audit = outer_tx_session.scalar(
        select(StewardAuditEvent)
        .where(
            StewardAuditEvent.action == "discovery_apply",
            StewardAuditEvent.payload_json["preview_id"].astext == PID,
        )
        .order_by(StewardAuditEvent.id.desc())
    )
    assert audit is not None
    from app.api.v1.endpoints.listing_discovery import load_committed_apply

    recovered = load_committed_apply(outer_tx_session, world.tenant, PID)
    assert recovered is not None
    assert recovered["sites_confirmed"] == 1
    assert recovered["confirmed_pairs"]
    replay_calls = {"n": 0}
    original_apply = web_apply.apply_plan

    def wrapped(*args, **kwargs):
        replay_calls["n"] += 1
        return original_apply(*args, **kwargs)

    monkeypatch.setattr(web_apply, "apply_plan", wrapped)
    again = load_committed_apply(outer_tx_session, world.tenant, PID)
    assert again is not None
    assert replay_calls["n"] == 0


def test_scoped_poll_selection_ignores_a_listing_reassigned_after_eligibility(
    outer_tx_session: Session, world: World
) -> None:
    from app.services.listing_capture.registry import poll_active_listings
    from app.services.listing_capture.site_pause import MemorySitePauseStore

    db = outer_tx_session.execute(text("select current_database()")).scalar_one()
    print("current_database()", db)
    assert db == "cip_test"
    listing = outer_tx_session.get(CustomerListing, world.listing_id)
    assert listing is not None
    listing.product_id = world.product_id
    listing.status = "active"
    listing.marketplace = "shop-a"
    outer_tx_session.flush()
    requested: list[str] = []

    def getter(url: str, headers=None):
        requested.append(url)
        return 200, "<html></html>"

    other = DimCustomer(
        code=f"WD-X-{world.tag}",
        name="Other Customer",
        customer_status="active",
        is_key_account=False,
        tenant_id=world.tenant,
    )
    outer_tx_session.add(other)
    outer_tx_session.flush()
    listing.customer_id = int(other.id)
    outer_tx_session.flush()
    result = poll_active_listings(
        outer_tx_session,
        http_get=getter,
        listing_ids=[world.listing_id],
        tenant_id=world.tenant,
        customer_id=world.alpha_id,
        site_key="shop-a",
        log_result=False,
        pause_store=MemorySitePauseStore(),
    )
    assert requested == []
    assert result["considered_ids"] == []
    assert result["polled"] == 0
    assert result["outcomes"] == {str(world.listing_id): "ineligible"}


def test_pair_continuation_records_real_observations_and_retries_only_unread_listing(
    outer_tx_session: Session, world: World, monkeypatch,
) -> None:
    from app.models.listing_capture import ListingObservation
    from app.models.listing_site import ListingSite
    from app.services.listing_capture import autoconfig, site_pause
    from app.services.listing_capture import autoconfig_schedule as schedule
    from app.worker import tasks

    db = outer_tx_session.execute(text("select current_database()")).scalar_one()
    assert db == "cip_test"
    pair = (world.tenant, world.alpha_id, "shop-a")
    first = outer_tx_session.get(CustomerListing, world.listing_id)
    first.product_id = world.product_id
    first.marketplace = pair[2]
    second = CustomerListing(
        customer_id=world.alpha_id, product_id=world.product_id, marketplace=pair[2],
        url="https://example.test/p/2", status="active",
    )
    # Synthetic configured reader; only the fake getter below can supply a page.
    outer_tx_session.add_all([second, ListingSite(
        tenant_id=world.tenant, site_key=pair[2], display_name="Test shop",
        adapter_key="html_page", rate_limit_seconds=0,
    )])
    outer_tx_session.flush()
    first_id, second_id = first.id, second.id
    connection = outer_tx_session.connection()
    store = site_pause.MemorySitePauseStore()
    monkeypatch.setattr(schedule, "default_continuation_store", lambda: store)
    monkeypatch.setattr(site_pause, "default_site_pause_store", site_pause.MemorySitePauseStore)
    # Real SQL sessions commit savepoints. The enclosing isolated fixture rolls back all rows.
    monkeypatch.setattr(
        "app.db.session_sync.SessionLocal",
        lambda: Session(bind=connection, join_transaction_mode="create_savepoint"),
    )
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr(autoconfig, "autoconfigure_sites", lambda *_a, **_k: {
        "configured": [{"site_key": pair[2]}], "excluded": [], "needs_pattern": [],
    })
    failed = True
    fetched = []

    def get_page(url, **_kwargs):
        fetched.append(url)
        if failed and url.endswith("/2"):
            return 200, "<html>temporarily missing price</html>"
        return 200, '{"price": 999.0, "availability": "in_stock"}'

    monkeypatch.setattr("app.services.listing_capture.observation.default_http_get", get_page)

    def send(name, *, args, kwargs, **_options):
        assert name == schedule.FETCH_NOW_TASK_NAME
        return tasks.listing_capture_fetch_now_task.run(*args, **kwargs)

    monkeypatch.setattr(tasks.celery_app, "send_task", send)

    def run():
        submitted = []
        request = schedule.request_autoconfigure_after_confirm(
            pair[0], customer_id=pair[1], site_key=pair[2], store=store, coalesce_seconds=0,
            enqueue=lambda **kw: submitted.append(kw["kwargs"]),
        )
        assert request["queued"] and len(submitted) == 1
        tasks.listing_capture_autoconfigure_sites_task.run(**submitted[0])
        health = autoconfig.capture_health(outer_tx_session, tenant_id=pair[0], run_store=store)
        row = next(row for row in health["pair_setup"] if row["customer_id"] == pair[1])
        stored = schedule.read_pair_continuation(pair[0], pair[1], pair[2], store=store) or {}
        return row, row["continuation"]["poll"], stored.get("poll") or {}

    row, poll, stored = run()
    assert stored["listing_ids"] == [first_id, second_id]
    assert stored["observed_ids"] == [first_id]
    assert stored["failed_ids"] == [second_id]
    assert stored["remaining_ids"] == [second_id]
    assert poll["intended_count"] == 2
    assert poll["observed_count"] == 1
    assert poll["outstanding_count"] == 1
    assert "listing_ids" not in poll and "observed_markers" not in poll
    assert row["poll_status"] == "partial"
    assert row["next_action"]
    failed = False
    row, poll, stored = run()
    assert stored["status"] == "complete"
    assert stored["observed_ids"] == [first_id, second_id]
    assert poll["status"] == "complete"
    assert poll["observed_count"] == 2
    assert "listing_ids" not in poll
    assert row["next_action"] is None
    assert fetched == [first.url, second.url, second.url]
    observations = outer_tx_session.scalars(
        select(ListingObservation).where(ListingObservation.listing_id.in_([first_id, second_id]))
        .order_by(ListingObservation.id)
    ).all()
    assert [row.listing_id for row in observations] == [first_id, second_id, second_id]
    prices = [float(row.extracted_price) if row.extracted_price is not None else None
              for row in observations]
    assert prices == [999.0, None, 999.0]
