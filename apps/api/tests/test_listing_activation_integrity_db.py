"""Effective row security and mounted listing decisions on isolated PostgreSQL."""

from datetime import UTC, datetime, timedelta

import pytest
from app.core.password import hash_session_token
from app.core.product_line_scope import request_editable_product_lines, request_product_lines
from app.db.session_sync import SessionLocal
from app.models.dimensions import DimCustomer, DimProduct
from app.models.iam import AppUser, AuthSession, Tenant
from app.models.listing_capture import CustomerListing
from app.models.product_line_access import UserProductLineAccess
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from tests._rls_role import engage_nonsuperuser_role, release_nonsuperuser_role
from tests.test_listing_proposal_integrity_db import _seed

pytest_plugins = ("tests.web_discovery_db",)


def test_saved_activation_is_recoverable_after_cache_loss_and_needs_real_observation(
    outer_tx_session, world, monkeypatch
):
    from sqlalchemy.orm import Session
    from types import SimpleNamespace
    from app.api.v1.endpoints import listing_capture as endpoint
    from app.models.listing_capture import ListingObservation
    from app.models.listing_site import ListingSite
    from app.services.listing_capture import autoconfig, autoconfig_schedule as schedule, site_pause
    from app.services.listing_capture.activation import pending_activations
    from app.services.listing_capture.registry import create_listing
    from app.worker import tasks

    session = outer_tx_session
    seed = _seed(session, world)
    site = session.scalar(select(ListingSite).where(ListingSite.tenant_id == world.tenant))
    site.adapter_key = "html_page"
    site.rate_limit_seconds = 0
    listing = create_listing(
        session,
        tenant_id=world.tenant,
        customer_id=world.alpha_id,
        product_id=world.product_id,
        marketplace=seed.marketplace,
        url="https://alphagadgets.zz/p/activated",
        registered_by="test",
    )
    session.flush()
    listing_id, site_key = listing.id, seed.marketplace
    pending = pending_activations(session, world.tenant)
    assert len(pending) == 1 and pending[0]["listing_id"] == listing_id
    marker = pending[0]["marker"]
    connection = session.connection()
    store = site_pause.MemorySitePauseStore()
    monkeypatch.setattr(schedule, "default_continuation_store", lambda: store)
    monkeypatch.setattr(schedule, "coalesce_seconds_for", lambda *_: 0)
    monkeypatch.setattr(site_pause, "default_run_state_store", lambda: store)
    monkeypatch.setattr(site_pause, "default_site_pause_store", site_pause.MemorySitePauseStore)

    def local_session():
        return Session(bind=connection, join_transaction_mode="create_savepoint")

    monkeypatch.setattr("app.db.session_sync.SessionLocal", local_session)
    monkeypatch.setattr(endpoint, "SessionLocal", local_session)
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr(
        autoconfig,
        "autoconfigure_sites",
        lambda *_a, **_k: {
            "configured": [{"site_key": site_key}],
            "excluded": [],
            "needs_pattern": [],
        },
    )
    monkeypatch.setenv("CIP_LISTING_CAPTURE_SCHEDULE", "0")
    sent, urls = [], []
    fail = True

    def getter(url, **_kwargs):
        urls.append(url)
        if fail:
            return 200, "<html>missing price</html>"
        return 200, '{"price":123.45,"availability":"in_stock"}'

    def broker(name, args=(), kwargs=None, **_options):
        if name == schedule.AUTOCONFIGURE_TASK_NAME:
            sent.append(dict(kwargs))
        else:
            assert name == schedule.FETCH_NOW_TASK_NAME
            tasks.listing_capture_fetch_now_task.run(*args, **kwargs)
        return SimpleNamespace(id="fixture-task")

    monkeypatch.setattr("app.services.listing_capture.observation.default_http_get", getter)
    monkeypatch.setattr(tasks.celery_app, "send_task", broker)
    health = autoconfig.capture_health(session, tenant_id=world.tenant, run_store=store)
    pair = next(
        item
        for item in health["pair_setup"]
        if item["customer_id"] == world.alpha_id and item["site_key"] == site_key
    )
    assert pair["pending_activation_count"] == 1
    body = endpoint.SiteSetupBody(customer_id=world.alpha_id, site_key=site_key)
    user = {"tenant_id": world.tenant, "role": "steward", "email": "test@example.test"}
    assert endpoint.post_setup_site(body, user=user)["queued"]
    tasks.listing_capture_autoconfigure_sites_task.run(**sent.pop(0))
    session.expire_all()
    assert pending_activations(session, world.tenant)[0]["marker"] == marker
    assert schedule.read_pair_continuation(world.tenant, world.alpha_id, site_key, store=store)[
        "poll"
    ]["failed_ids"] == [listing_id]
    fail = False
    assert endpoint.post_setup_site(body, user=user)["queued"]
    tasks.listing_capture_autoconfigure_sites_task.run(**sent.pop(0))
    session.expire_all()
    assert pending_activations(session, world.tenant) == []
    observations = session.scalars(
        select(ListingObservation)
        .where(ListingObservation.listing_id == listing_id)
        .order_by(ListingObservation.id)
    ).all()
    assert len(observations) == 2 and observations[0].extracted_price is None
    assert float(observations[1].extracted_price) == 123.45
    assert observations[1].parse_flags["activation_marker"] == marker
    assert urls == [listing.url, listing.url]


def test_full_identity_comparison_under_effective_rls_restores_scope(
    outer_tx_session, world, monkeypatch
):
    from app.services.listing_capture.web_discovery.linking import QUEUE, CatalogueIndex, decide

    session = outer_tx_session
    _seed(session, world)
    hidden = DimProduct(
        tenant_id=world.tenant,
        sku=f"dup-{world.tag}",
        name="hidden duplicate",
        product_line="HIDDEN",
        ean="4006381333931",
        sales_model_name=f"WD-PN-{world.tag}",
    )
    session.add(hidden)
    session.flush()
    hidden_id = hidden.id
    conn = session.connection()
    engaged = engage_nonsuperuser_role(conn)
    read = request_product_lines.set(frozenset({"TEST-LINE"}))
    edit = request_editable_product_lines.set(frozenset({"TEST-LINE"}))
    try:
        session.execute(
            text(
                "select set_config('cip.product_lines','TEST-LINE',true), set_config('cip.editable_product_lines','TEST-LINE',true)"
            )
        )
        assert session.scalars(
            select(DimProduct.id).where(DimProduct.tenant_id == world.tenant)
        ).all() == [world.product_id]
        index = CatalogueIndex.load_for_apply(session, world.tenant)
        for facts in ({"barcodes": ["4006381333931"]}, {"models": [f"WD-PN-{world.tag}"]}):
            decision = decide(facts, index)
            assert decision.outcome == QUEUE and decision.candidates == sorted(
                [world.product_id, hidden_id]
            )
        assert not isinstance(index.products[hidden_id], DimProduct)
        scope_sql = text(
            "select current_setting('cip.product_lines'), current_setting('cip.editable_product_lines')"
        )
        assert tuple(session.execute(scope_sql).one()) == ("TEST-LINE", "TEST-LINE")
        original = session.execute

        def fail_identity_read(stmt, *args, **kwargs):
            if "FROM dim_product" in str(stmt) and "dim_product.ean" in str(stmt):
                raise RuntimeError("injected identity read fault")
            return original(stmt, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(session, "execute", fail_identity_read)
            with pytest.raises(RuntimeError, match="injected"):
                CatalogueIndex.load_for_apply(session, world.tenant)
        assert tuple(session.execute(scope_sql).one()) == ("TEST-LINE", "TEST-LINE")
        assert session.scalars(
            select(DimProduct.id).where(DimProduct.tenant_id == world.tenant)
        ).all() == [world.product_id]
    finally:
        request_editable_product_lines.reset(edit)
        request_product_lines.reset(read)
        release_nonsuperuser_role(conn, engaged)


def test_mounted_routes_enforce_roles_actor_scope_and_dispatch_after_commit(
    outer_tx_session, world, monkeypatch
):
    from app.db import session_sync
    from app.main import app
    from app.services.listing_capture import autoconfig_schedule
    from app.services.listing_capture.links import queue_listing_case
    from app.services.listing_capture.sites import site_for_customer
    from tests.web_discovery_db import bind_savepoint_sessions

    actors = {}
    real_session = session_sync.SessionLocal
    with real_session() as auth:
        if auth.get(Tenant, world.tenant) is None:
            auth.add(Tenant(id=world.tenant, name="Synthetic proposal tenant"))
            auth.commit()
    session = outer_tx_session
    seed = _seed(session, world)
    site_key, seed_id = seed.marketplace, seed.id
    hidden = DimProduct(
        tenant_id=world.tenant, sku=f"hidden-{world.tag}", name="hidden", product_line="HIDDEN"
    )
    session.add(hidden)
    session.flush()
    hidden_listing = CustomerListing(
        customer_id=world.alpha_id,
        product_id=hidden.id,
        marketplace=site_key,
        url="https://alphagadgets.zz/p/hidden",
    )
    session.add(hidden_listing)
    session.flush()
    hidden_listing_id = hidden_listing.id
    unlinked = session.get(CustomerListing, world.listing_id)
    queue_id = queue_listing_case(
        session,
        site=site_for_customer(session, world.alpha_id, site_key),
        listing=unlinked,
        reason="ambiguous_identity",
        candidates=[{"product_id": world.product_id}, {"product_id": hidden.id}],
        evidence={
            "listing_url": unlinked.url,
            "matched_keys": {"model": [world.product_id, hidden.id]},
        },
    ).id
    hidden_product_id = hidden.id
    foreign = DimCustomer(
        tenant_id=f"{world.tenant}-foreign",
        code=f"foreign-{world.tag}",
        name="Foreign fixture",
        customer_status="active",
    )
    session.add(foreign)
    session.flush()
    foreign_id = foreign.id
    foreign_listing = CustomerListing(
        customer_id=foreign_id, url="https://alphagadgets.zz/p/foreign", marketplace=site_key
    )
    session.add(foreign_listing)
    session.flush()
    foreign_listing_id = foreign_listing.id
    with real_session() as auth:
        for name, role, editable in (
            ("viewer", "viewer", False),
            ("reader", "steward", False),
            ("writer", "steward", True),
        ):
            user = AppUser(
                tenant_id=world.tenant,
                email=f"{name}-{world.tag}@example.invalid",
                password_hash="unused",
                display_name=name,
                role=role,
            )
            auth.add(user)
            auth.flush()
            token = f"isolated-{world.tag}-{name}"
            auth.add(
                AuthSession(
                    user_id=user.id,
                    token_hash=hash_session_token(token),
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
            )
            auth.add(
                UserProductLineAccess(
                    tenant_id=world.tenant,
                    user_id=user.id,
                    product_line="TEST-LINE",
                    can_edit=editable,
                )
            )
            actors[name] = (
                {
                    "Authorization": f"Bearer {token}",
                    "X-User-Role": "admin",
                    "X-User-Id": "spoofed",
                },
                user.email,
            )
        auth.commit()
    bind_savepoint_sessions(monkeypatch, session)
    dispatched = []

    def dispatch(tenant_id, **kwargs):
        assert tenant_id == world.tenant
        with session_sync.SessionLocal() as verification:
            for listing_id in kwargs["activation_listing_ids"]:
                row = verification.get(CustomerListing, listing_id)
                assert row is not None and row.product_id == world.product_id
                if listing_id != world.listing_id:
                    assert row.registered_by == actors["writer"][1]
        dispatched.append(kwargs)
        return {"queued": True, "status": "queued"}

    monkeypatch.setattr(autoconfig_schedule, "request_autoconfigure_after_confirm", dispatch)
    try:
        client = TestClient(app)
        base = "/api/v1/listing-capture"
        body = {
            "url": "https://alphagadgets.zz/p/new",
            "reviewed": {
                "id": seed_id,
                "product_id": world.product_id,
                "external_id": "test-external",
                "suggested_url": None,
            },
        }
        route = (
            f"{base}/proposals/{seed_id}/confirm?customer_id={world.alpha_id}&site_key={site_key}"
        )
        assert client.post(route, json=body, headers=actors["viewer"][0]).status_code == 403
        assert client.post(route, json=body, headers=actors["reader"][0]).status_code == 422
        assert (
            client.post(
                f"{base}/listings",
                json={
                    "customer_id": world.alpha_id,
                    "marketplace": site_key,
                    "url": body["url"],
                    "product_id": world.product_id,
                },
                headers=actors["viewer"][0],
            ).status_code
            == 403
        )
        assert (
            client.patch(
                f"{base}/listings/{world.listing_id}/status",
                json={"status": "delisted"},
                headers=actors["viewer"][0],
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"{base}/listings/import-csv",
                files={"file": ("test.csv", "customer_id,url,marketplace\n")},
                headers=actors["viewer"][0],
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"{base}/listings/{world.listing_id}/learn", headers=actors["viewer"][0]
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"{base}/link-queue/1", json={"action": "not_on_site"}, headers=actors["viewer"][0]
            ).status_code
            == 403
        )
        assert dispatched == []
        response = client.post(route, json=body, headers=actors["writer"][0])
        assert response.status_code == 200, response.text
        assert response.json()["setup_dispatches"][0]["queued"] is True
        assert (
            len(dispatched) == 1
            and dispatched[0]["customer_id"] == world.alpha_id
            and dispatched[0]["site_key"] == site_key
        )
        assert client.post(route, json=body, headers=actors["writer"][0]).status_code == 422
        assert len(dispatched) == 1
        assert (
            client.post(
                f"{base}/listings",
                json={
                    "customer_id": foreign_id,
                    "marketplace": site_key,
                    "url": "https://alphagadgets.zz/p/tampered",
                    "product_id": world.product_id,
                },
                headers=actors["writer"][0],
            ).status_code
            == 422
        )
        assert (
            client.patch(
                f"{base}/listings/{foreign_listing_id}/status",
                json={"status": "delisted"},
                headers=actors["writer"][0],
            ).status_code
            == 404
        )
        page = client.get(f"{base}/listings?page=1&page_size=1", headers=actors["reader"][0])
        assert page.status_code == 200, page.text
        assert (
            page.json()["total"] == 2
            and page.json()["unlinked"] == 1
            and len(page.json()["items"]) == 1
        )
        intelligence = client.get(f"{base}/intelligence", headers=actors["reader"][0]).json()
        assert intelligence["listings"] == 2
        quality = client.get(f"{base}/quality", headers=actors["reader"][0]).json()
        assert hidden_listing_id not in {item["listing_id"] for item in quality["items"]}
        assert (
            client.get(
                f"{base}/listings/{hidden_listing_id}/offers", headers=actors["reader"][0]
            ).status_code
            == 404
        )
        queue = client.get(f"{base}/link-queue", headers=actors["reader"][0]).json()["items"]
        assert len(queue) == 1 and queue[0]["id"] == queue_id
        assert [item["product_id"] for item in queue[0]["candidates"]] == [world.product_id]
        assert "matched_keys" not in queue[0]["evidence"]
        decision = f"{base}/link-queue/{queue_id}"
        assert (
            client.post(
                decision,
                headers=actors["reader"][0],
                json={"action": "link_product", "product_id": world.product_id},
            ).status_code
            == 422
        )
        assert client.post(
            decision,
            headers=actors["writer"][0],
            json={"action": "link_product", "product_id": hidden_product_id},
        ).status_code in {404, 422}
        linked = client.post(
            decision,
            headers=actors["writer"][0],
            json={"action": "link_product", "product_id": world.product_id},
        )
        assert linked.status_code == 200, linked.text
        assert (
            linked.json()["status"] == "confirmed"
            and "matched_keys" not in linked.json()["evidence"]
        )
        assert len(dispatched) == 2 and dispatched[-1]["activation_listing_ids"] == [
            world.listing_id
        ]
    finally:
        with real_session() as auth:
            auth.execute(
                text("delete from auth_session where user_id in (select id from app_user where tenant_id = :tenant)"),
                {"tenant": world.tenant},
            )
            auth.execute(
                text("delete from user_product_line_access where tenant_id = :tenant"),
                {"tenant": world.tenant},
            )
            auth.execute(
                text("delete from app_user where tenant_id = :tenant"), {"tenant": world.tenant}
            )
            auth.execute(text("delete from tenant where id = :tenant"), {"tenant": world.tenant})
            auth.commit()
