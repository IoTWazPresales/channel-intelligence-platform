"""Own-site discovery first, blocked and lookalike sites, and other retailers kept apart.

Pure: the session, settings, customers and context are fakes. Synthetic names and ``.test`` / ``.zz``
hosts. Nothing reaches the network or a database.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.services.listing_capture.web_discovery import candidates as cand
from app.services.listing_capture.web_discovery import preview
from app.services.listing_capture.web_discovery.polite import REFUSED_ROBOTS_REDIRECT, Fetched
from app.services.listing_capture.web_discovery.scoring import (
    OUTCOME_OTHER_SELLER,
    OUTCOME_QUEUE,
    REASON_BLOCKED,
    SOURCE_NAME_SEARCH,
    SOURCE_PRODUCT_SEARCH,
)
from tests.web_discovery_support import FakeGetter, FakeSearch, home_page, make_settings

PRODUCT_PAGE = (
    '<html><script type="application/ld+json">'
    '{"@type":"Product","offers":{"@type":"Offer","price":"10.00","priceCurrency":"XXX"}}'
    "</script></html>"
)


class _Session:
    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class _Policy:
    def __init__(self, expired) -> None:
        self._expired = expired

    def time_left(self) -> float:
        return 0.0 if self._expired() else 100.0


def _customer(cid: int, name: str) -> Any:
    return SimpleNamespace(id=cid, name=name, tenant_id="t")


def _product(pid: int, sales: str) -> cand.ProductInfo:
    return cand.ProductInfo(id=pid, sales_model_name=sales, name="Internal description")


@pytest.fixture
def two_customers(monkeypatch):
    customers = [_customer(1, "Alpha Gadgets (Pty) Ltd"), _customer(2, "Beta Stores")]
    contexts = {
        1: cand.CustomerContext(customer_id=1, name=customers[0].name, products=[_product(10, "Model A")]),
        2: cand.CustomerContext(customer_id=2, name=customers[1].name, products=[_product(20, "Model B")]),
    }
    monkeypatch.setattr(preview, "load_discovery_settings", lambda _s, _t: make_settings())
    monkeypatch.setattr(preview, "_load_customers", lambda _s, _t, _r: list(customers))
    monkeypatch.setattr(preview, "_without_confirmed_site", lambda _s, _t, rows: (rows, []))
    monkeypatch.setattr(cand, "read_context", lambda _s, customer: contexts[int(customer.id)])
    return customers


def _run(getter: Any, search: Any) -> dict[str, Any]:
    return preview.run_preview(
        _Session(),
        tenant_id="t",
        preview_id=str(uuid.uuid4()),
        request={"scope": "reporting"},
        getter=getter,
        resolve=lambda _h: [],
        plan_store=preview.MemoryPlanStore(),
        search=search,
        engine_hosts=frozenset(),
    )


def _is_product_query(query: str) -> bool:
    return query.startswith('"Model ')


def test_every_customers_own_site_search_runs_before_any_product_search(two_customers) -> None:
    search = FakeSearch()
    plan = _run(FakeGetter(), search)
    assert plan["status"] == "done"
    product_at = [i for i, q in enumerate(search.queries) if _is_product_query(q)]
    name_at = [i for i, q in enumerate(search.queries) if not _is_product_query(q)]
    assert product_at and name_at and max(name_at) < min(product_at)
    # Both customers' name searches are in the name block.
    names = [search.queries[i] for i in name_at]
    assert any("Alpha" in q for q in names) and any("Beta" in q for q in names)
    # The description query is never sent.
    assert not any("Internal description" in q for q in search.queries)


def test_the_time_limit_cuts_product_search_not_a_later_customers_own_site_search(two_customers) -> None:
    search = FakeSearch()
    name_total = len(cand.name_queries("Alpha Gadgets (Pty) Ltd", [], "Testland")) + len(
        cand.name_queries("Beta Stores", [], "Testland")
    )
    getter = FakeGetter()
    getter.policy = _Policy(lambda: len(search.queries) >= name_total)
    plan = _run(getter, search)
    result = plan["result"]
    assert result["stopped"] == "time_limit"
    assert len(search.queries) == name_total
    assert not any(_is_product_query(q) for q in search.queries)
    assert [b["customer_id"] for b in result["customers"]] == [1, 2]
    assert all(preview.NOTE_NO_PRODUCT_SEARCH in b["notes"] for b in result["customers"])


def test_blocked_own_site_lookalike_and_other_retailer() -> None:
    ctx = cand.CustomerContext(customer_id=1, name="Gamma Stores (Pty) Ltd")
    getter = FakeGetter(
        {
            "https://gammastores.zz/": Fetched(
                0, "", "https://www.gammastores.zz/blocked", refused=REFUSED_ROBOTS_REDIRECT
            ),
            "https://zz-gammastores.example.test/": Fetched(
                200, home_page("Gamma Stores | Official"), "https://zz-gammastores.example.test/"
            ),
            "https://othershop.example.test/": Fetched(
                200, home_page("Other Shop"), "https://othershop.example.test/"
            ),
            "https://othershop.example.test/p": Fetched(
                200, PRODUCT_PAGE, "https://othershop.example.test/p"
            ),
        }
    )
    items = cand.load_homepages(
        [
            cand.Candidate(host="gammastores.zz", sources={SOURCE_NAME_SEARCH}),
            cand.Candidate(host="zz-gammastores.example.test", sources={SOURCE_NAME_SEARCH}),
            cand.Candidate(
                host="othershop.example.test",
                sources={SOURCE_PRODUCT_SEARCH},
                product_hits=[{"product_id": 5, "url": "https://othershop.example.test/p", "rank": 1}],
            ),
        ],
        getter,
    )
    run = preview.CustomerRun(customer=_customer(1, ctx.name), ctx=ctx, items=items)
    block = preview.finish_customer(None, run, make_settings(), getter=getter, counter=[0])

    own = block["candidates"]
    assert [c["domain"] for c in own] == ["gammastores.zz", "zz-gammastores.example.test"]
    blocked, lookalike = own
    # The name and country ending match, but the site refused the check: review, labelled.
    assert blocked["outcome"] == OUTCOME_QUEUE and blocked["reason"] == REASON_BLOCKED
    assert "possible_lookalike" not in blocked["evidence"]
    # The weaker claimant is flagged below the stronger one.
    assert lookalike["outcome"] == OUTCOME_QUEUE
    assert lookalike["evidence"]["possible_lookalike"] == {"stronger": "gammastores.zz"}
    assert lookalike["reason"] == "Possible lookalike of gammastores.zz"
    # The unrelated seller is not the customer's candidate; it is listed apart and never applied.
    assert "othershop.example.test" not in {c["domain"] for c in own}
    assert [(r["domain"], r["outcome"]) for r in block["other_retailers"]] == [
        ("othershop.example.test", OUTCOME_OTHER_SELLER)
    ]
    assert block["sites"] == []


def test_a_product_search_host_whose_home_page_names_the_customer_stays_with_the_customer() -> None:
    ctx = cand.CustomerContext(customer_id=1, name="Gamma Stores (Pty) Ltd")
    getter = FakeGetter(
        {
            "https://shop-zz.example.test/": Fetched(
                200, home_page("Gamma Stores"), "https://shop-zz.example.test/"
            ),
        }
    )
    items = cand.load_homepages(
        [
            cand.Candidate(
                host="shop-zz.example.test",
                sources={SOURCE_PRODUCT_SEARCH},
                product_hits=[{"product_id": 5, "url": "https://shop-zz.example.test/p", "rank": 1}],
            )
        ],
        getter,
    )
    run = preview.CustomerRun(customer=_customer(1, ctx.name), ctx=ctx, items=items)
    block = preview.finish_customer(None, run, make_settings(), getter=getter, counter=[0])
    assert [c["domain"] for c in block["candidates"]] == ["shop-zz.example.test"]
    assert block["other_retailers"] == []


def test_an_email_domain_does_not_make_the_customers_shop_a_lookalike() -> None:
    ctx = cand.CustomerContext(customer_id=1, name="Gamma Stores (Pty) Ltd")
    getter = FakeGetter(
        {
            "https://group-office.example.test/": Fetched(
                200, home_page("Group office"), "https://group-office.example.test/"
            ),
            "https://gammastores.zz/": Fetched(200, home_page("Gamma Stores"), "https://gammastores.zz/"),
        }
    )
    items = cand.load_homepages(
        [
            cand.Candidate(host="group-office.example.test", sources={"email"}),
            cand.Candidate(
                host="gammastores.zz",
                sources={SOURCE_NAME_SEARCH, SOURCE_PRODUCT_SEARCH},
                product_hits=[{"product_id": 5, "url": "https://gammastores.zz/p", "rank": 1}],
            ),
        ],
        getter,
    )
    run = preview.CustomerRun(customer=_customer(1, ctx.name), ctx=ctx, items=items)
    block = preview.finish_customer(None, run, make_settings(), getter=getter, counter=[0])
    by_domain = {c["domain"]: c for c in block["candidates"]}
    assert by_domain["gammastores.zz"]["outcome"] == "auto_accept"
    assert all("possible_lookalike" not in c["evidence"] for c in block["candidates"])


def test_a_product_search_host_that_is_not_a_shop_is_not_listed_as_a_retailer() -> None:
    ctx = cand.CustomerContext(customer_id=1, name="Gamma Stores (Pty) Ltd")
    getter = FakeGetter({"https://gone.example.test/": Fetched(404, "", "https://gone.example.test/")})
    items = cand.load_homepages(
        [cand.Candidate(host="gone.example.test", sources={SOURCE_PRODUCT_SEARCH})], getter
    )
    run = preview.CustomerRun(customer=_customer(1, ctx.name), ctx=ctx, items=items)
    block = preview.finish_customer(None, run, make_settings(), getter=getter, counter=[0])
    assert block["other_retailers"] == []
    assert [(c["domain"], c["outcome"]) for c in block["candidates"]] == [("gone.example.test", "dropped")]


def test_product_hits_on_an_own_site_candidate_are_merged_not_duplicated() -> None:
    held = cand.Candidate(host="gammastores.zz", sources={SOURCE_NAME_SEARCH}, redirected_from="gamma.zz")
    found = [
        cand.Candidate(host="gamma.zz", sources={SOURCE_PRODUCT_SEARCH}, product_hits=[{"product_id": 1}]),
        cand.Candidate(host="new.example.test", sources={SOURCE_PRODUCT_SEARCH}),
    ]
    new = cand.merge_product_candidates([held], found)
    assert [c.host for c in new] == ["new.example.test"]
    assert held.sources == {SOURCE_NAME_SEARCH, SOURCE_PRODUCT_SEARCH}
    assert held.product_hits == [{"product_id": 1}]
