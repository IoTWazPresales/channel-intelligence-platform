"""Proposal decision integrity against isolated PostgreSQL, using synthetic rows."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep

import pytest
from app.core.product_line_scope import request_editable_product_lines, request_product_lines
from app.db.session_sync import SessionLocal
from app.models.cst_listing_seed import CstListingSeed
from app.models.dimensions import DimCustomer, DimProduct
from app.models.listing_capture import CustomerListing
from app.models.listing_link import QUEUE_OPEN, ListingLink, ListingLinkQueue
from app.services.listing_capture.activation import pending_activations
from app.services.listing_capture.links import decide_queue, queue_case, queue_listing_case
from app.services.listing_capture.registry import (
    confirm_proposal,
    import_listings_csv,
    reject_proposal,
)
from app.services.listing_capture.sites import create_site, site_for_customer
from sqlalchemy import func, select, text

pytest_plugins = ("tests.web_discovery_db",)


def _seed(session, world, *, status="proposed", external_id="test-external", store_site=True):
    site_key = f"wd{world.tag}"[:32]
    if store_site:
        create_site(session, tenant_id=world.tenant, site_key=site_key, fields={}, actor="test")
    product = session.get(DimProduct, world.product_id)
    product.product_line = "TEST-LINE"
    seed = CstListingSeed(
        customer_id=world.alpha_id,
        marketplace=site_key,
        product_id=world.product_id,
        external_id=external_id,
        status=status,
    )
    session.add(seed)
    session.flush()
    return seed


def _fixture_site_lookup(monkeypatch, world):
    """Committed proposal writer proof needs no protected site-table rows."""
    from app.services.listing_capture.adapters import SiteConfig

    site = SiteConfig(site_key=f"wd{world.tag}"[:32], display_name="Synthetic site", tenant_id=world.tenant,
                      product_url_pattern="https://alphagadgets.zz/p/{page_id}")
    monkeypatch.setattr("app.services.listing_capture.registry.site_for_customer", lambda *_args: site)


def test_confirm_rechecks_seed_cached_by_concurrent_session(committed_world, monkeypatch):
    world = committed_world
    _fixture_site_lookup(monkeypatch, world)
    with SessionLocal() as session:
        seed_id = _seed(session, world, store_site=False).id
        session.commit()

    with SessionLocal() as first, SessionLocal() as second:
        cached = second.get(CstListingSeed, seed_id)
        assert cached.status == "proposed"
        confirm_proposal(
            first,
            seed_id=seed_id,
            tenant_id=world.tenant,
            url="https://alphagadgets.zz/p/a",
        )
        first.commit()
        with pytest.raises(ValueError, match="proposed"):
            confirm_proposal(
                second,
                seed_id=seed_id,
                tenant_id=world.tenant,
                url="https://alphagadgets.zz/p/b",
            )
        second.rollback()

    with SessionLocal() as verification:
        assert (
            verification.scalar(
                select(func.count(CustomerListing.id)).where(
                    CustomerListing.customer_id == world.alpha_id,
                    CustomerListing.external_id == "test-external",
                )
            )
            == 1
        )


def test_reject_cannot_reverse_confirmed_seed(outer_tx_session, world):
    seed = _seed(outer_tx_session, world, status="confirmed")
    with pytest.raises(ValueError, match="proposed"):
        reject_proposal(outer_tx_session, seed_id=seed.id, tenant_id=world.tenant)
    assert seed.status == "confirmed"


def test_read_only_product_line_cannot_confirm_seed(outer_tx_session, world):
    seed = _seed(outer_tx_session, world)
    read_token = request_product_lines.set(frozenset({"TEST-LINE"}))
    edit_token = request_editable_product_lines.set(frozenset())
    try:
        with pytest.raises(ValueError, match="edit"):
            confirm_proposal(
                outer_tx_session,
                seed_id=seed.id,
                tenant_id=world.tenant,
                url="https://alphagadgets.zz/p/read-only",
            )
        assert seed.status == "proposed"
    finally:
        request_editable_product_lines.reset(edit_token)
        request_product_lines.reset(read_token)


@pytest.mark.parametrize("second_action", ["confirm", "reject"])
def test_overlapping_seed_writers_wait_and_revalidate(committed_world, second_action, monkeypatch):
    world = committed_world
    _fixture_site_lookup(monkeypatch, world)
    with SessionLocal() as session:
        seed_id = _seed(session, world, store_site=False).id
        session.commit()
    pid_queue = Queue()

    def second_writer():
        with SessionLocal() as session:
            session.execute(text("SET LOCAL lock_timeout = '8s'"))
            pid_queue.put(session.scalar(text("select pg_backend_pid()")))
            try:
                if second_action == "confirm":
                    confirm_proposal(
                        session,
                        seed_id=seed_id,
                        tenant_id=world.tenant,
                        url="https://alphagadgets.zz/p/second",
                    )
                else:
                    reject_proposal(session, seed_id=seed_id, tenant_id=world.tenant)
                session.commit()
                return "incorrectly accepted"
            except ValueError as exc:
                session.rollback()
                return str(exc)

    with ThreadPoolExecutor(max_workers=1) as pool, SessionLocal() as first:
        confirm_proposal(
            first, seed_id=seed_id, tenant_id=world.tenant, url="https://alphagadgets.zz/p/first"
        )
        ready = pool.submit(second_writer)
        pid = pid_queue.get(timeout=5)
        waiting = False
        try:
            with SessionLocal() as observer:
                deadline = monotonic() + 3
                while monotonic() < deadline:
                    observer.execute(text("select pg_stat_clear_snapshot()"))
                    waiting = observer.scalar(
                        text(
                            "select wait_event_type = 'Lock' from pg_stat_activity where pid = :pid"
                        ),
                        {"pid": pid},
                    )
                    if waiting:
                        break
                    sleep(0.02)
            assert waiting, "second transaction never waited for the first writer"
        finally:
            first.commit()
        assert "expected proposed" in ready.result(timeout=8)
    with SessionLocal() as session:
        assert session.get(CstListingSeed, seed_id).status == "confirmed"
        assert (
            session.scalar(
                select(func.count(CustomerListing.id)).where(
                    CustomerListing.customer_id == world.alpha_id,
                    CustomerListing.external_id == "test-external",
                )
            )
            == 1
        )


def test_csv_conflict_does_not_rollback_other_rows_and_unlinked_stays_unlinked(
    outer_tx_session, world
):
    session = outer_tx_session
    seed = _seed(session, world)
    url = "https://alphagadgets.zz/p/first"
    text_csv = (
        "customer_id,url,marketplace,product_id,external_id\n"
        f"{world.alpha_id},{url},{seed.marketplace},{world.product_id},one\n"
        f"{world.alpha_id},{url},{seed.marketplace},{world.product_id},two\n"
        f"{world.alpha_id},https://alphagadgets.zz/p/third,{seed.marketplace},,three\n"
        f"{world.alpha_id},https://wrong.example.test/p/four,{seed.marketplace},{world.product_id},four\n"
    )
    result = import_listings_csv(
        session, csv_text=text_csv, tenant_id=world.tenant, registered_by="test"
    )
    assert result["created"] == 2
    assert [flag["row"] for flag in result["row_flags"]] == [2, 4]
    assert len(result["activations"]) == 1
    assert len(pending_activations(session, world.tenant)) == 1
    listing = session.scalar(
        select(CustomerListing).where(
            CustomerListing.external_id == "three", CustomerListing.customer_id == world.alpha_id
        )
    )
    assert listing.product_id is None


def test_site_product_queue_preserves_first_target_and_conflict_rolls_back(outer_tx_session, world):
    session = outer_tx_session
    seed = _seed(session, world)
    own = session.get(CustomerListing, world.listing_id)
    own.product_id = world.product_id
    other = CustomerListing(
        customer_id=world.beta_id,
        product_id=world.product_id,
        marketplace=seed.marketplace,
        url="https://alphagadgets.zz/p/other",
    )
    conflict = CustomerListing(
        customer_id=world.alpha_id,
        product_id=None,
        marketplace=seed.marketplace,
        url="https://alphagadgets.zz/p/conflict",
    )
    session.add_all([other, conflict])
    session.flush()
    site = site_for_customer(session, world.alpha_id, seed.marketplace)
    assert (
        queue_case(
            session,
            site=site,
            product_id=world.product_id,
            customer_id=world.alpha_id,
            listing_id=own.id,
            reason="first",
            candidates=[{"url": conflict.url}],
            evidence={"first": True},
        )
        == "saved"
    )
    assert (
        queue_case(
            session,
            site=site,
            product_id=world.product_id,
            customer_id=world.beta_id,
            listing_id=other.id,
            reason="second",
            candidates=[{"url": other.url}],
            evidence={"second": True},
        )
        == "shared_review_pending"
    )
    row = session.scalar(select(ListingLinkQueue).where(ListingLinkQueue.site_id == site.id))
    assert (row.customer_id, row.listing_id, row.reason) == (world.alpha_id, own.id, "first")
    assert row.evidence["first"] is True and row.candidates == [{"url": conflict.url}]
    with pytest.raises(ValueError, match="URL already registered"):
        with session.begin_nested():
            decide_queue(session, row, action="confirm", url=conflict.url, actor="test")
    assert row.status == QUEUE_OPEN and own.url != conflict.url
    assert (
        session.scalar(select(func.count(ListingLink.id)).where(ListingLink.site_id == site.id))
        == 0
    )


def test_listing_and_queue_payload_visibility_before_page_and_nested_redaction(
    outer_tx_session, world
):
    from app.api.v1.endpoints.listing_capture import _queue_payloads, listing_counts

    session = outer_tx_session
    seed = _seed(session, world)
    hidden = DimProduct(
        tenant_id=world.tenant, sku=f"hidden-{world.tag}", name="hidden", product_line="HIDDEN"
    )
    foreign_tenant = f"foreign-{world.tag}"
    foreign = DimCustomer(
        tenant_id=foreign_tenant,
        code=f"other-{world.tag}",
        name="foreign",
        customer_status="active",
    )
    session.add_all([hidden, foreign])
    session.flush()
    visible = CustomerListing(
        customer_id=world.alpha_id,
        product_id=world.product_id,
        marketplace=seed.marketplace,
        url="https://alphagadgets.zz/p/visible",
    )
    hidden_listing = CustomerListing(
        customer_id=world.alpha_id,
        product_id=hidden.id,
        marketplace=seed.marketplace,
        url="https://alphagadgets.zz/p/hidden",
    )
    foreign_listing = CustomerListing(
        customer_id=foreign.id,
        marketplace=seed.marketplace,
        url="https://alphagadgets.zz/p/foreign",
    )
    session.add_all([visible, hidden_listing, foreign_listing])
    session.flush()
    site = site_for_customer(session, world.alpha_id, seed.marketplace)
    queue_case(
        session,
        site=site,
        product_id=hidden.id,
        customer_id=world.alpha_id,
        listing_id=hidden_listing.id,
        reason="hidden",
        candidates=[],
        evidence={"matched_keys": {"hidden": [hidden.id]}},
    )
    unlinked = session.get(CustomerListing, world.listing_id)
    queue_listing_case(
        session,
        site=site,
        listing=unlinked,
        reason="ambiguous_identity",
        candidates=[{"product_id": world.product_id}, {"product_id": hidden.id}],
        evidence={
            "listing_url": unlinked.url,
            "matched_keys": {"model": [world.product_id, hidden.id]},
        },
    )
    rows = session.scalars(
        select(ListingLinkQueue).where(ListingLinkQueue.site_id == site.id)
    ).all()
    read_token = request_product_lines.set(frozenset({"TEST-LINE"}))
    edit_token = request_editable_product_lines.set(frozenset())
    try:
        assert listing_counts(
            session, customer_id=None, marketplace=None, status=None, tenant_id=world.tenant
        ) == (2, {"active": 2}, 1)
        payloads = _queue_payloads(session, rows, world.tenant)
        assert len(payloads) == 1 and payloads[0]["product_id"] is None
        assert [item["product_id"] for item in payloads[0]["candidates"]] == [world.product_id]
        assert payloads[0]["candidates"][0]["editable"] is False
        assert "matched_keys" not in payloads[0]["evidence"]
    finally:
        request_product_lines.reset(read_token)
        request_editable_product_lines.reset(edit_token)


def test_bulk_confirm_only_reviewed_suggestions_and_keeps_conflicts_pending(
    outer_tx_session, world
):
    from app.models.listing_link import LINK_CONFIRMED
    from app.services.listing_capture.links import remember_link
    from app.services.listing_capture.registry import confirm_suggested_proposals

    session = outer_tx_session
    first = _seed(session, world)
    second = CstListingSeed(
        customer_id=world.alpha_id,
        marketplace=first.marketplace,
        product_id=world.product_id,
        external_id="second",
        status="proposed",
    )
    new = CstListingSeed(
        customer_id=world.alpha_id,
        marketplace=first.marketplace,
        product_id=world.product_id,
        external_id="new",
        status="proposed",
    )
    session.add_all([second, new])
    session.flush()
    site = site_for_customer(session, world.alpha_id, first.marketplace)
    url = "https://alphagadgets.zz/p/suggested"
    remember_link(
        session,
        site=site,
        product_id=world.product_id,
        url=url,
        status=LINK_CONFIRMED,
        evidence={"steward": True},
        actor="test",
    )
    reviewed = {
        seed.id: {
            "product_id": seed.product_id,
            "external_id": seed.external_id,
            "suggested_url": url,
        }
        for seed in [first, second]
    }
    result = confirm_suggested_proposals(
        session,
        tenant_id=world.tenant,
        customer_id=world.alpha_id,
        site_key=first.marketplace,
        reviewed=reviewed,
        registered_by="test",
    )
    assert (
        result["confirmed"] == 1
        and len(result["skipped"]) == 1
        and result["proposed_remaining"] == 2
    )
    assert first.status == "confirmed" and second.status == new.status == "proposed"
    assert len(result["activations"]) == 1
    assert len(pending_activations(session, world.tenant)) == 1
    with pytest.raises(ValueError, match="changed since review"):
        confirm_proposal(
            session,
            tenant_id=world.tenant,
            seed_id=new.id,
            url=url,
            reviewed={
                "product_id": new.product_id,
                "external_id": new.external_id,
                "suggested_url": "https://alphagadgets.zz/p/old",
            },
        )


def test_first_product_queue_keeps_the_original_owner(outer_tx_session, world):
    session = outer_tx_session
    seed = _seed(session, world)
    site = site_for_customer(session, world.alpha_id, seed.marketplace)
    assert queue_case(
        session,
        site=site,
        product_id=world.product_id,
        customer_id=world.alpha_id,
        listing_id=None,
        reason="first",
        candidates=[{"url": "https://alphagadgets.zz/p/first"}],
        evidence={"first": True},
    )
    assert queue_case(
        session,
        site=site_for_customer(session, world.beta_id, seed.marketplace),
        product_id=world.product_id,
        customer_id=world.beta_id,
        listing_id=None,
        reason="second",
        candidates=[{"url": "https://alphagadgets.zz/p/other"}],
        evidence={"second": True},
    ) == "shared_review_pending"
    rows = session.scalars(
        select(ListingLinkQueue).where(ListingLinkQueue.site_id == site.id)
    ).all()
    assert len(rows) == 1 and rows[0].customer_id == world.alpha_id
    assert rows[0].reason == "first" and rows[0].evidence == {"first": True}


def test_product_decision_lock_waits_across_connections(outer_tx_session, world):
    from app.core.config import get_settings
    from sqlalchemy import create_engine

    get_settings.cache_clear()
    engine = create_engine(get_settings().database_url_sync.replace("postgresql://", "postgresql+psycopg://", 1))
    key = f"listing-link:1:{world.product_id}"
    first = engine.connect()
    second = engine.connect()
    observer = engine.connect()
    try:
        if first.execute(text("select current_database()")).scalar_one() != "cip_test":
            pytest.skip("lock proof runs on cip_test only")
        first.rollback()
        second.rollback()
        observer.rollback()
        tx1 = first.begin()
        first.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key})
        pid_queue = Queue()

        def waiter():
            tx2 = second.begin()
            second.execute(text("SET LOCAL lock_timeout = '8s'"))
            pid_queue.put(second.scalar(text("select pg_backend_pid()")))
            second.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key})
            tx2.rollback()
            return "released"

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(waiter)
            pid = pid_queue.get(timeout=5)
            waiting = False
            deadline = monotonic() + 3
            while monotonic() < deadline:
                observer.execute(text("select pg_stat_clear_snapshot()"))
                waiting = observer.scalar(
                    text("select wait_event_type = 'Lock' from pg_stat_activity where pid = :pid"),
                    {"pid": pid},
                )
                if waiting:
                    break
                sleep(0.02)
            assert waiting, "second connection never waited for the product decision lock"
            tx1.rollback()
            assert future.result(timeout=8) == "released"
    finally:
        first.close()
        second.close()
        observer.close()
        engine.dispose()


@pytest.mark.parametrize("action", ["queue", "learn"])
def test_changed_destination_never_credits_the_old_rest_page(outer_tx_session, world, action):
    import json

    from app.models.listing_site import ListingSite
    from app.models.listing_link import LINK_CONFIRMED
    from app.services.listing_capture.activation import activation_marker, stamp_activation
    from app.services.listing_capture.links import learn_link, remember_link
    from app.services.listing_capture.registry import record_observation
    from tests.listing_site_fixtures import REST_HOST, rest_site
    from tests.test_listing_rest_buybox_reader import _details, _details_url, CANON

    session = outer_tx_session
    seed = _seed(session, world)
    config = rest_site(seed.marketplace)
    stored = session.scalar(select(ListingSite).where(ListingSite.tenant_id == world.tenant))
    for name in ("adapter_key", "product_url_pattern", "page_id_pattern", "search_url_pattern", "details_url_pattern"):
        setattr(stored, name, getattr(config, name))
    listing = session.get(CustomerListing, world.listing_id)
    old_id = "11111111"
    listing.product_id = world.product_id
    listing.url = f"{REST_HOST}/x/ID{old_id}"
    listing.marketplace = seed.marketplace
    listing.meta_json = {"page_id": old_id, "page_id_destination": [listing.url, listing.product_id]}
    stamp_activation(listing, operation="old")
    session.flush()
    site = site_for_customer(session, world.alpha_id, seed.marketplace)
    if action == "queue":
        queue_case(session, site=site, customer_id=world.alpha_id, product_id=world.product_id,
                   listing_id=listing.id, reason="review", candidates=[{"url": CANON}], evidence={})
        row = session.scalar(select(ListingLinkQueue).where(ListingLinkQueue.site_id == site.id))
        decide_queue(session, row, action="confirm", url=CANON, actor="test")
    else:
        remember_link(session, site=site, product_id=world.product_id, url=CANON,
                      status=LINK_CONFIRMED, evidence={"steward": True}, actor="test")
        result = learn_link(session, listing, site, http_get=lambda *_a, **_k: pytest.fail("unexpected Learn request"))
        assert result["activation_changed"] is True
    stamp_activation(listing, operation=action)
    session.flush()
    marker = activation_marker(listing)
    assert listing.url == CANON and "page_id" not in listing.meta_json
    old_body = _details(price=111)
    old_body["buybox"]["plid"] = int(old_id)
    old_body["desktop_href"] = f"{REST_HOST}/x/ID{old_id}"
    calls = []

    def delayed(url, **_kwargs):
        calls.append(url)
        return 200, json.dumps(old_body)

    observation = record_observation(session, listing, http_get=delayed, site=site)
    assert observation.parse_flags["fetch_reason"] == "details_page_id_mismatch"
    assert observation.extracted_price is None and listing.url == CANON
    assert listing.meta_json["activation"].get("observed_marker") is None
    assert calls == [_details_url("98174082")]

    def current(url, **_kwargs):
        calls.append(url)
        return 200, json.dumps(_details(price=222, ean="4006381333931"))

    for _ in range(2):
        observation = record_observation(session, listing, http_get=current, site=site)
        assert float(observation.extracted_price) == 222
        assert observation.parse_flags["activation_marker"] == marker
        assert listing.url == CANON and listing.meta_json["activation"]["observed_marker"] == marker
        assert listing.meta_json["page_id_destination"] == [CANON, listing.product_id]
    assert calls == [_details_url("98174082")] * 3
