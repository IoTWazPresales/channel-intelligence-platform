"""Automatic listing matching: the shared rule, the run, what it writes, and what starts it.

Database tests run on cip_test inside a transaction that is always rolled back.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.customer_article_alias import CustomerArticleAlias
from app.models.customer_web_site import CustomerWebSite
from app.models.dimensions import DimCustomer, DimProduct
from app.models.iam import Tenant
from app.models.listing_capture import CustomerListing
from app.models.listing_link import (
    LINK_CONFIRMED,
    LINK_REJECTED,
    QUEUE_OPEN,
    ListingLink,
    ListingLinkQueue,
)
from app.services.listing_capture import discovery, match_run, match_schedule
from app.services.listing_capture.links import decide_queue, undo_auto_link
from app.services.listing_capture.match_apply import register_confirmed_page
from app.services.listing_capture.site_pause import MemorySitePauseStore
from app.services.listing_capture.sites import create_site
from app.services.listing_capture.web_discovery.linking import (
    AUTO_LINK,
    QUEUE,
    CatalogueIndex,
    decide,
)
from app.services.listing_capture.web_discovery.matching import (
    ArticleCodeIndex,
    article_key,
    match_page_or_url,
    url_code_keys,
)
from app.services.listing_capture.web_discovery.page_rank import rank_pages
from app.services.listing_capture.web_discovery.polite import Fetched
from tests.web_discovery_db import outer_tx_session  # noqa: F401

TODAY = date(2026, 12, 25)
GTIN_1, GTIN_2 = "4006381333931", "5901234123457"


# ---------------------------------------------------------------------- the shared rule


def _product(pid: int, **values):
    fields = ("ean", "upc", "part_number", "sales_model_name", "model_name")
    return SimpleNamespace(
        id=pid, tenant_id="unit", name=f"Item {pid}", **{name: values.get(name) for name in fields}
    )


INDEX = CatalogueIndex.from_products(
    [
        _product(1, ean=GTIN_1, sales_model_name="AX4200-ONE"),
        _product(2, ean=GTIN_2, sales_model_name="BX5300-TWO"),
    ],
    "unit",
)


def _alias(code, product_id, status="confirmed", valid_from=None, valid_to=None, customer_id=7):
    return SimpleNamespace(
        customer_id=customer_id, article_no_normalized=code, product_id=product_id, status=status,
        valid_from=valid_from, valid_to=valid_to,
    )


def _codes(*rows) -> ArticleCodeIndex:
    return ArticleCodeIndex.from_rows(rows, 7, today=TODAY)


def _match(codes, url=None, **facts):
    return match_page_or_url(facts, INDEX, codes=codes, url=url)


def test_leading_zeros_do_not_hide_a_code_and_letters_are_kept():
    assert article_key("000000000010320295") == article_key("10320295") == "10320295"
    assert article_key("0AB-12") != article_key("AB-12")
    result = _match(_codes(_alias("10320295", 1)), stock_codes=["000000000010320295"])
    assert (result.outcome, result.product_id, result.how) == (AUTO_LINK, 1, "article_code")
    assert result.evidence["article_code"]["codes"] == ["10320295"]


def test_a_code_in_the_url_decides_when_the_page_shows_none():
    url = "https://shop.example.test/some-item/p/B0TEST1234"
    assert "b0test1234" in [key.lower() for key in url_code_keys(url)]
    result = _match(_codes(_alias("B0TEST1234", 2)), url=url)
    assert (result.outcome, result.product_id, result.how) == (AUTO_LINK, 2, "article_code")


def test_barcode_beats_the_article_code():
    result = _match(_codes(_alias("10320295", 2)), barcodes=[GTIN_1], stock_codes=["10320295"])
    assert (result.outcome, result.product_id, result.how) == (AUTO_LINK, 1, "gtin")


def test_an_unknown_barcode_with_a_known_code_goes_to_review():
    result = _match(
        _codes(_alias("10320295", 1)), barcodes=["9780201379624"], stock_codes=["10320295"]
    )
    assert (result.outcome, result.reason, result.candidates) == (QUEUE, "barcode_conflict", [1])


@pytest.mark.parametrize(
    ("model", "likely"), [("BX5300-TWO", [1, 2]), ("ZZ9999-OTHER", [1])]
)
def test_a_conflicting_model_goes_to_review(model, likely):
    result = _match(_codes(_alias("10320295", 1)), models=[model], stock_codes=["10320295"])
    assert (result.outcome, result.reason, result.candidates) == (QUEUE, "model_conflict", likely)


@pytest.mark.parametrize(
    ("rows", "reason", "likely"),
    [
        ([_alias("10320295", 1, status="proposed")], "code_proposed", [1]),
        ([_alias("10320295", 1), _alias("10320295", 2)], "code_shared", [1, 2]),
        ([_alias("10320295", 1, valid_to=date(2026, 12, 1))], "code_expired", [1]),
        ([_alias("10320295", 1, valid_from=date(2027, 1, 1))], "code_expired", [1]),
        ([_alias("10320295", 1), _alias("10320295", 2, status="proposed")], "code_conflict", [1, 2]),
    ],
)
def test_a_code_that_may_not_decide_goes_to_review(rows, reason, likely):
    result = _match(_codes(*rows), stock_codes=["10320295"])
    assert (result.outcome, result.reason, result.candidates) == (QUEUE, reason, likely)


def test_a_rejected_code_and_another_customers_code_say_nothing():
    codes = _codes(_alias("10320295", 1, status="rejected"), _alias("10320296", 1, customer_id=8))
    result = _match(codes, stock_codes=["10320295", "10320296"])
    assert (result.outcome, result.reason) == (QUEUE, "no_identity_on_page")


def test_a_near_code_is_not_a_match():
    result = _match(_codes(_alias("10320295", 1)), stock_codes=["1032029", "103202951"])
    assert result.outcome == QUEUE


def test_decide_uses_the_same_rule():
    facts = {"barcodes": [], "models": [], "stock_codes": ["10320295"]}
    codes = _codes(_alias("10320295", 1))
    assert decide(facts, INDEX, codes=codes) == match_page_or_url(facts, INDEX, codes=codes)


# ---------------------------------------------------------------------- which pages first


def test_likely_pages_come_first_and_other_brands_are_left_out():
    base = "https://shop.example.test/"
    linked = [
        ("other-shop", f"https://other.example.test/zorblax-item-{word}")
        for word in ("alpha", "beta", "gamma", "delta", "omega")
    ]
    urls = [
        base + "kettle-steel",
        base + "rival-notebook",
        base + "zorblax-notebook-small",
        base + "zorblax-ax4200-notebook",
    ]
    ranked = rank_pages(urls, products=[_product(1, sales_model_name="AX4200-ONE")], links=linked)
    assert ranked.urls == [base + "zorblax-ax4200-notebook", base + "zorblax-notebook-small"]
    assert ranked.considered == 4


# ---------------------------------------------------------------------- the run


class Getter:
    """Pages by URL. ``budget`` requests, then the step's time is up."""

    def __init__(self, pages, *, budget=100, refuse=None):
        self.pages, self.budget, self.refuse = pages, budget, refuse
        self.calls: list[str] = []
        self.policy = SimpleNamespace(store=MemorySitePauseStore(), last_request_at={})

    def get(self, url, *, gate_key, spacing):
        if self.refuse:
            return Fetched(status=0, body="", final_url=url, refused=self.refuse)
        if self.budget <= 0:
            return Fetched(status=0, body="", final_url=url, refused="time_limit")
        self.budget -= 1
        self.calls.append(url)
        body = self.pages.get(url)
        return Fetched(status=200 if body else 404, body=body or "", final_url=url, refused=None)


def _page(**fields) -> str:
    import json

    return f'<title>Item</title><script type="application/ld+json">{json.dumps(fields)}</script>'


@pytest.fixture
def world(outer_tx_session: Session, monkeypatch):  # noqa: F811
    session = outer_tx_session
    tag = uuid.uuid4().hex[:10]
    tenant = f"match-{tag}"
    session.add(Tenant(id=tenant, name="Synthetic matching tenant"))
    customer = DimCustomer(
        tenant_id=tenant, code=f"MC-{tag}", name="Invented Retail", customer_status="active",
        is_key_account=False,
    )
    one = DimProduct(
        tenant_id=tenant, sku=f"M1-{tag}", name="Item one", ean=GTIN_1, sales_model_name="AX4200-ONE"
    )
    two = DimProduct(
        tenant_id=tenant, sku=f"M2-{tag}", name="Item two", ean=GTIN_2, sales_model_name="BX5300-TWO"
    )
    session.add_all([customer, one, two])
    session.flush()
    site = create_site(
        session, tenant_id=tenant, site_key=f"shop-{tag}", fields={"rate_limit_seconds": 0},
        actor="test",
    )
    session.flush()
    monkeypatch.setattr(
        discovery, "_catalogue_product_ids", lambda *_a, **_k: [int(one.id), int(two.id)]
    )
    return SimpleNamespace(
        session=session, tenant=tenant, customer=customer, one=one, two=two, site=site,
        store=MemorySitePauseStore(), sent=[], setups=[], host="shop.example.test",
    )


def _confirm_site(world):
    world.session.add(
        CustomerWebSite(
            tenant_id=world.tenant, customer_id=world.customer.id, domain=world.host,
            site_id=world.site.id, status="confirmed", source="steward", evidence={},
        )
    )
    world.session.flush()


def _listing(world, path="item/1", **fields):
    row = CustomerListing(
        customer_id=world.customer.id, product_id=None, marketplace=world.site.site_key,
        url=f"https://{world.host}/{path}", **fields,
    )
    world.session.add(row)
    world.session.flush()
    return row


def _code(world, code, product, status="confirmed"):
    row = CustomerArticleAlias(
        tenant_id=world.tenant, customer_id=world.customer.id, article_no_normalized=code,
        product_id=product.id, status=status,
    )
    world.session.add(row)
    world.session.flush()
    return row


def _request(world, trigger="daily_run"):
    return match_schedule.request_matching(
        world.tenant, int(world.customer.id), world.site.site_key, trigger=trigger,
        store=world.store, enqueue=lambda name, kwargs: world.sent.append((name, kwargs)),
    )


def _step(world, getter, message=None):
    _name, kwargs = message or world.sent[-1]
    return match_schedule.run_step(
        world.session, **kwargs, live=True, store=world.store,
        enqueue=lambda name, item: world.sent.append((name, item)),
        getter_factory=lambda **_k: getter, search=False,
        request_setup=lambda tenant, **fields: world.setups.append(fields),
    )


def _run(world, getter, trigger="daily_run"):
    _request(world, trigger)
    result = _step(world, getter)
    for _ in range(20):
        if result.get("status") != "queued":
            return result
        result = _step(world, getter)
    raise AssertionError("the run did not finish")


def _reviews(world):
    return world.session.scalars(
        select(ListingLinkQueue).where(
            ListingLinkQueue.tenant_id == world.tenant, ListingLinkQueue.status == QUEUE_OPEN
        )
    ).all()


def _links(world):
    return world.session.scalars(
        select(ListingLink).where(ListingLink.tenant_id == world.tenant)
    ).all()


def _undo(world, link):
    undo_auto_link(
        world.session, tenant_id=world.tenant, link_id=int(link.id),
        user={"tenant_id": world.tenant, "email": "steward@example.test"},
    )
    world.session.flush()
    world.session.refresh(link)


def test_a_stored_listing_links_by_code_with_evidence_and_can_be_undone(world):
    listing = _listing(world)
    _code(world, "10320295", world.one)
    result = _run(world, Getter({listing.url: _page(sku="000000000010320295")}))
    assert result["status"] == "done" and result["counts"]["linked"] == 1
    world.session.refresh(listing)
    assert listing.product_id == world.one.id
    (link,) = _links(world)
    assert link.status == LINK_CONFIRMED and link.evidence["how"] == "article_code"
    assert link.evidence["evidence"]["article_code"]["codes"] == ["10320295"]
    # Price reading is asked for once, for this listing.
    assert [item["activation_listing_ids"] for item in world.setups] == [[int(listing.id)]]
    assert not _reviews(world)

    _undo(world, link)
    world.session.refresh(listing)
    assert listing.product_id is None and link.status == LINK_REJECTED

    again = _run(world, Getter({listing.url: _page(sku="10320295")}))
    world.session.refresh(listing)
    assert listing.product_id is None and not again["counts"].get("linked")
    assert len(world.setups) == 1


def test_a_page_with_no_listing_is_registered_and_undo_takes_it_out(world):
    _confirm_site(world)
    url = f"https://{world.host}/ax4200-notebook"
    sitemap = f"<urlset><url><loc>{url}</loc></url></urlset>"
    pages = {f"https://{world.host}/sitemap.xml": sitemap, url: _page(gtin13=GTIN_1)}
    result = _run(world, Getter(pages), trigger="site_confirmed")
    assert result["counts"]["linked"] == 1
    listing = world.session.scalar(select(CustomerListing).where(CustomerListing.url == url))
    assert (listing.product_id, listing.source, listing.status) == (
        world.one.id, "discovery", "active",
    )
    (link,) = _links(world)
    _undo(world, link)
    world.session.refresh(listing)
    assert listing.product_id is None and listing.status == "delisted"
    _run(world, Getter(pages))
    world.session.refresh(listing)
    assert listing.product_id is None and _links(world)[0].status == LINK_REJECTED


def test_a_page_a_person_rejected_stays_rejected(world):
    _confirm_site(world)
    url = f"https://{world.host}/ax4200-notebook"
    world.session.add(
        ListingLink(
            tenant_id=world.tenant, site_id=world.site.id, product_id=world.one.id, url=url,
            status=LINK_REJECTED, evidence={}, decided_by="steward",
        )
    )
    world.session.flush()
    sitemap = f"<urlset><url><loc>{url}</loc></url></urlset>"
    result = _run(
        world,
        Getter({f"https://{world.host}/sitemap.xml": sitemap, url: _page(gtin13=GTIN_1)}),
    )
    assert result["counts"].get("rejected_before") == 1 and not result["counts"].get("linked")
    assert [link.status for link in _links(world)] == [LINK_REJECTED]
    assert world.session.scalar(select(CustomerListing.id).where(CustomerListing.url == url)) is None


def test_unclear_listings_wait_in_the_existing_queue_with_page_products_and_reason(world):
    listing = _listing(world)
    _code(world, "10320295", world.one, status="proposed")
    for _ in range(2):
        _run(world, Getter({listing.url: _page(sku="10320295")}))
    (row,) = _reviews(world)
    assert (row.reason, row.listing_id) == ("code_proposed", listing.id)
    assert [item["product_id"] for item in row.candidates] == [world.one.id]
    assert row.evidence["listing_url"] == listing.url
    world.session.refresh(listing)
    assert listing.product_id is None and not world.setups


def test_an_unclear_page_lets_a_person_pick_the_product_and_registers_it(world):
    _confirm_site(world)
    _code(world, "10320295", world.one)
    _code(world, "10320295", world.two, status="proposed")
    url = f"https://{world.host}/item-10320295"
    sitemap = f"<urlset><url><loc>{url}</loc></url></urlset>"
    _run(world, Getter({f"https://{world.host}/sitemap.xml": sitemap, url: _page(sku="10320295")}))
    (row,) = _reviews(world)
    assert row.reason == "code_conflict" and row.listing_id is None
    assert {item["product_id"] for item in row.candidates} == {world.one.id, world.two.id}
    row = decide_queue(
        world.session, row, action="confirm", url=url, product_id=int(world.two.id), actor="steward"
    )
    activations = register_confirmed_page(world.session, row, actor="steward")
    listing = world.session.scalar(select(CustomerListing).where(CustomerListing.url == url))
    assert listing.product_id == world.two.id
    assert [item["listing_id"] for item in activations] == [int(listing.id)]


def test_an_unfinished_run_continues_by_itself_and_reads_no_page_twice(world):
    listings = [_listing(world, f"item/{n}") for n in range(1, 5)]
    pages = {row.url: _page(name="Nothing known") for row in listings}
    _request(world)
    read: list[str] = []
    result = {"status": "queued"}
    while result["status"] == "queued":
        getter = Getter(pages, budget=2)
        result = _step(world, getter)
        read += getter.calls
    assert read == [row.url for row in listings]
    # Two pages a step: the request sent the first step, and the run queued the second itself.
    assert result["status"] == "done" and [kwargs["step"] for _name, kwargs in world.sent] == [0, 1]


def test_a_repeated_step_message_does_nothing(world):
    listing = _listing(world)
    _request(world)
    first = world.sent[0]
    getter = Getter({listing.url: _page(name="Nothing known")})
    _step(world, getter, first)
    assert _step(world, getter, first)["reason"] == "stale_or_duplicate_step"
    assert len(getter.calls) == 1


def test_a_paused_site_waits_and_is_resumed_later(world):
    _listing(world)
    _request(world)
    assert _step(world, Getter({}, refuse="site_paused"))["status"] == "waiting"
    sent = []

    def enqueue(name, kwargs):
        sent.append(name)

    assert match_schedule.resume_matching(store=world.store, enqueue=enqueue) == 0
    later = datetime.now(UTC) + timedelta(hours=2)
    assert match_schedule.resume_matching(store=world.store, enqueue=enqueue, now=later) == 1
    assert sent == [match_schedule.STEP_TASK]


def test_a_trigger_during_a_run_asks_for_one_more_round_not_a_second_run(world):
    _listing(world)
    assert _request(world)["queued"] is True
    assert _request(world, "codes_confirmed")["queued"] is False
    assert len(world.sent) == 1


# ---------------------------------------------------------------------- what starts it


@pytest.fixture
def started(monkeypatch):
    match_schedule.install_triggers()
    match_schedule.install_triggers()  # a second call must not double the messages
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(match_schedule, "_send", lambda name, kwargs: sent.append((name, kwargs)))
    return sent


def _expect_one_start(world, started, trigger):
    assert [(name, kwargs["trigger"], kwargs["customer_ids"]) for name, kwargs in started] == [
        (match_schedule.START_TASK, trigger, [int(world.customer.id)])
    ]
    runs: list[tuple[str, dict]] = []
    out = match_schedule.start_matching(
        world.session, customer_ids=started[0][1]["customer_ids"], trigger=trigger,
        store=world.store, enqueue=lambda name, kwargs: runs.append((name, kwargs)),
    )
    assert [item["site_key"] for item in out] == [world.site.site_key]
    assert [name for name, _kwargs in runs] == [match_schedule.STEP_TASK]


def test_confirming_a_site_starts_matching_once(world, started):
    row = CustomerWebSite(
        tenant_id=world.tenant, customer_id=world.customer.id, domain=world.host,
        site_id=world.site.id, status="proposed", source="auto", evidence={},
    )
    world.session.add(row)
    world.session.commit()
    assert started == []
    row.status = "confirmed"
    world.session.flush()
    assert started == []  # nothing before the commit
    world.session.commit()
    row.evidence = {"note": "later edit"}
    world.session.commit()
    _expect_one_start(world, started, "site_confirmed")


def test_adding_a_listing_without_a_product_starts_matching_once(world, started):
    listing = _listing(world)
    world.session.commit()
    listing.notes = "later edit"
    world.session.commit()
    _expect_one_start(world, started, "listing_added")


def test_adding_a_listing_with_a_product_starts_nothing(world, started):
    world.session.add(
        CustomerListing(
            customer_id=world.customer.id, product_id=world.one.id,
            marketplace=world.site.site_key, url=f"https://{world.host}/item/9",
        )
    )
    world.session.commit()
    assert started == []


def test_confirming_article_codes_starts_matching_once(world, started):
    _confirm_site(world)
    rows = [_code(world, f"1032029{n}", world.one, status="proposed") for n in range(3)]
    world.session.commit()
    started.clear()
    for row in rows:
        row.status = "confirmed"
        world.session.flush()
    world.session.commit()
    rows[0].evidence_json = {"note": "later edit"}
    world.session.commit()
    _expect_one_start(world, started, "codes_confirmed")


def test_the_daily_run_starts_each_site_once(world, monkeypatch):
    _confirm_site(world)
    _listing(world)  # the same site, for two reasons
    monkeypatch.setattr(
        discovery, "_reporting_customers", lambda _s, _t: [(None, world.customer)]
    )
    for _ in range(2):
        match_schedule.start_matching(
            world.session, tenant_ids=[world.tenant], trigger="daily_run", store=world.store,
            enqueue=lambda name, kwargs: world.sent.append((name, kwargs)),
        )
    assert [name for name, _kwargs in world.sent] == [match_schedule.STEP_TASK]


def test_a_rolled_back_change_starts_nothing(world, started):
    nested = world.session.begin_nested()
    _listing(world)
    nested.rollback()
    world.session.commit()
    # The listing was undone; at most one harmless start, which finds no site to match.
    out = match_schedule.start_matching(
        world.session, customer_ids=[int(world.customer.id)], trigger="listing_added",
        store=world.store, enqueue=lambda *_a: world.sent.append(1),
    )
    assert out == [] and world.sent == []


def test_the_dry_run_sink_writes_nothing(world):
    listing = _listing(world)
    _code(world, "10320295", world.one)
    world.session.commit()
    state = match_run.new_state()
    sink = match_run.DrySink(world.session)
    match_run.Matcher(
        session=world.session, state=state, facts={}, tenant_id=world.tenant,
        customer=world.customer, site=world.site,
        index=CatalogueIndex.load_for_apply(world.session, world.tenant),
        getter=Getter({listing.url: _page(sku="10320295")}), sink=sink, run_id="dry",
    ).step()
    assert [item["product_id"] for item in sink.links] == [world.one.id]
    assert not world.session.new and not world.session.dirty and not _links(world)


# ---------------------------------------------------------------------- Discover for all


def test_discover_for_all_skips_customers_with_a_confirmed_site(world):
    from app.services.listing_capture.web_discovery.preview import _without_confirmed_site

    other = DimCustomer(
        tenant_id=world.tenant, code=f"MD-{world.tenant}", name="Second Retail",
        customer_status="active", is_key_account=False,
    )
    world.session.add(other)
    _confirm_site(world)
    kept, skipped = _without_confirmed_site(
        world.session, world.tenant, [world.customer, other]
    )
    assert [row.name for row in kept] == ["Second Retail"]
    assert skipped == [
        {
            "customer_id": int(world.customer.id),
            "customer_name": "Invented Retail",
            "domains": [world.host],
        }
    ]


def test_a_queued_run_says_what_it_waits_for(monkeypatch):
    from app.api.v1.endpoints import listing_discovery
    from app.worker import liveness

    cases = [
        (None, ("worker_not_running", None)),
        ([], ("starting", None)),
        ([{"name": "imports.dsi_apply", "since": "x"}], ("worker_busy", "an import")),
        ([{"name": "listing_capture.poll_listings"}], ("worker_busy", "price checks")),
        ([{"name": "unknown.task"}], ("worker_busy", "other background work")),
    ]
    for running, expected in cases:
        monkeypatch.setattr(liveness, "running_tasks", lambda value=running: value)
        wait = listing_discovery.waiting_for()
        assert (wait["reason"], wait["label"]) == expected
    plan = {"status": "queued", "request": {"scope": "reporting"}}
    assert listing_discovery._run_summary(plan)["waiting_for"]["reason"] == "worker_busy"
    assert listing_discovery._run_summary({**plan, "status": "running"})["waiting_for"] is None
