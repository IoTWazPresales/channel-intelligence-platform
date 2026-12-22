"""Learn must not treat a refused read as a negative match. Mocked persistence, no database."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from app.models.dimensions import DimProduct
from app.services.listing_capture.links import learn_link
from app.services.listing_capture.listing_transport import ListingTransport, site_http_get
from app.services.listing_capture.site_fetch import FetchPolicy
from app.services.listing_capture.site_pause import MemorySitePauseStore, paused_until
from tests.listing_site_fixtures import REST_API, REST_HOST, html_site, rest_site

HOST = "https://shop-a.example.test"
PUBLIC = "8.8.8.8"
HTML = replace(html_site("shop-a"), id=3, tenant_id="default")
REST = replace(rest_site(), id=4, tenant_id="default")


class FakeHop:
    def __init__(self, pages: dict[str, tuple]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    def __call__(self, url: str, headers=None):
        self.calls.append(url)
        value = self.pages.get(url, (404, "", None))
        if len(value) == 2:
            return value[0], value[1], None
        return value


def _product() -> DimProduct:
    product = DimProduct(
        sku="SKU-LEARN",
        name="Glide",
        tenant_id="default",
        ean="4711387767535",
        model_name="GLIDE14",
        is_active=True,
    )
    product.id = 9
    return product


def _listing(*, marketplace: str, url: str):
    return SimpleNamespace(
        id=11,
        customer_id=1,
        product_id=9,
        url=url,
        marketplace=marketplace,
        status="active",
        external_id="222547542",
        notes=None,
        meta_json=None,
        updated_at=None,
    )


def _session(product: DimProduct) -> MagicMock:
    session = MagicMock()
    session.get.return_value = product
    return session


def _patch_learn(monkeypatch, *, listing, queued: list, remembered: list) -> SimpleNamespace:
    from app.services.listing_capture import links

    row = SimpleNamespace(
        reason="ambiguous",
        candidates=[{"url": f"{HOST}/candidate", "title": "kept"}],
        evidence={"keep": True, "http_status": 200},
        customer_id=listing.customer_id,
        listing_id=listing.id,
    )
    monkeypatch.setattr(links, "require_product", lambda *_a, **_k: None)
    monkeypatch.setattr(links, "require_listing", lambda *_a, **_k: listing)
    monkeypatch.setattr(links, "confirmed_link", lambda *_a, **_k: None)
    monkeypatch.setattr(links, "_not_on_site", lambda *_a, **_k: False)
    monkeypatch.setattr(links, "_rejected_urls", lambda *_a, **_k: set())
    monkeypatch.setattr(links, "lock_product_decision", lambda *_a, **_k: None)
    monkeypatch.setattr(links, "_open_queue", lambda *_a, **_k: row)

    def queue_case(*_a, **kwargs):
        queued.append(kwargs)
        row.reason = kwargs.get("reason")
        row.candidates = kwargs.get("candidates")
        row.evidence = kwargs.get("evidence")
        return "saved"

    monkeypatch.setattr(links, "queue_case", queue_case)
    monkeypatch.setattr(links, "remember_link", lambda *_a, **_k: remembered.append(True))
    monkeypatch.setattr(links, "_close_open", lambda *_a, **_k: remembered.append(True))
    return row


@pytest.mark.parametrize("kind", ["html", "rest"])
@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("refusal", ["429", "robots"])
def test_learn_refusal_preserves_review_and_does_not_queue(monkeypatch, kind: str, existing: bool, refusal: str) -> None:
    queued: list = []
    remembered: list = []
    hop = None
    calls: list[str] = []
    details = f"{REST_API}/rest/details/ID222547542?platform=desktop"
    search = f"{REST_API}/rest/search?q=4711387767535"
    if kind == "html":
        listing = _listing(marketplace="shop-a", url=f"{HOST}/p/1")
        site = HTML
        if refusal == "429":
            def http_get(url: str, headers=None):
                calls.append(url)
                return 429, "slow down"
        else:
            hop = FakeHop(
                {
                    f"{HOST}/robots.txt": (200, "User-agent: *\nDisallow: /\n", None),
                    f"{HOST}/p/1": (200, "<html>barcode 4711387767535</html>", None),
                }
            )
            transport = ListingTransport(
                policy=FetchPolicy(store=MemorySitePauseStore(), sleep=lambda _s: None),
                raw_get=hop,
                resolve=lambda _host: [PUBLIC],
            )
            http_get = site_http_get(transport, site, listing_url=listing.url)
    else:
        listing = _listing(marketplace="market-b", url=f"{REST_HOST}/ID222547542")
        site = REST
        if refusal == "429":
            def http_get(url: str, headers=None):
                calls.append(url)
                return 429, "slow down"
        else:
            hop = FakeHop(
                {
                    f"{REST_HOST}/robots.txt": (200, "User-agent: *\nDisallow: /\n", None),
                    f"{REST_API}/robots.txt": (200, "User-agent: *\nDisallow: /\n", None),
                    details: (200, "{}", None),
                    search: (200, "{}", None),
                }
            )
            transport = ListingTransport(
                policy=FetchPolicy(store=MemorySitePauseStore(), sleep=lambda _s: None),
                raw_get=hop,
                resolve=lambda _host: [PUBLIC],
            )
            http_get = site_http_get(transport, site, listing_url=listing.url)

    row = _patch_learn(monkeypatch, listing=listing, queued=queued, remembered=remembered)
    if not existing:
        from app.services.listing_capture import links

        monkeypatch.setattr(links, "_open_queue", lambda *_a, **_k: None)
        row = None
    before = None if row is None else (row.reason, list(row.candidates), dict(row.evidence))
    result = learn_link(_session(_product()), listing, site, http_get=http_get)
    assert result["status"] == "refused"
    assert queued == []
    assert remembered == []
    if row is not None:
        assert (row.reason, row.candidates, row.evidence) == before
    if kind == "html" and refusal == "429":
        assert calls == [listing.url]
    if kind == "html" and refusal == "robots":
        assert hop is not None and listing.url not in hop.calls
    if kind == "rest" and refusal == "429":
        assert calls == [details]
        assert search not in calls
    if kind == "rest" and refusal == "robots":
        assert hop is not None
        assert details not in hop.calls
        assert search not in hop.calls


@pytest.mark.parametrize("kind", ["html", "rest"])
@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("status", [0, 503])
def test_learn_read_failure_preserves_review_and_does_not_queue(
    monkeypatch, kind: str, existing: bool, status: int
) -> None:
    queued: list = []
    remembered: list = []
    calls: list[str] = []
    details = f"{REST_API}/rest/details/ID222547542?platform=desktop"
    search = f"{REST_API}/rest/search?q=4711387767535"
    listing = (
        _listing(marketplace="shop-a", url=f"{HOST}/p/1")
        if kind == "html"
        else _listing(marketplace="market-b", url=f"{REST_HOST}/ID222547542")
    )
    site = HTML if kind == "html" else REST

    def http_get(url: str, headers=None):
        calls.append(url)
        return status, "unavailable"

    row = _patch_learn(monkeypatch, listing=listing, queued=queued, remembered=remembered)
    if not existing:
        from app.services.listing_capture import links

        monkeypatch.setattr(links, "_open_queue", lambda *_a, **_k: None)
        row = None
    before = None if row is None else (row.reason, list(row.candidates), dict(row.evidence))
    result = learn_link(_session(_product()), listing, site, http_get=http_get)
    assert result["status"] == "read_failed"
    assert result["reason"] == "read_failed"
    assert queued == []
    assert remembered == []
    if row is not None:
        assert (row.reason, row.candidates, row.evidence) == before
    if kind == "html":
        assert calls == [listing.url]
    else:
        assert calls == [details]
        assert search not in calls


def test_html_uncorroborated_page_still_queues(monkeypatch) -> None:
    queued: list = []
    remembered: list = []
    listing = _listing(marketplace="shop-a", url=f"{HOST}/p/1")
    _patch_learn(monkeypatch, listing=listing, queued=queued, remembered=remembered)

    def http_get(url: str, headers=None):
        return 200, "<html>no identity</html>"

    result = learn_link(_session(_product()), listing, HTML, http_get=http_get)
    assert result["status"] == "queued"
    assert queued and queued[0]["reason"] == "no_match"
    assert remembered == []


def test_learn_endpoint_returns_pause_expiry_on_refusal(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_capture as endpoint

    store = MemorySitePauseStore()
    listing = _listing(marketplace="shop-a", url=f"{HOST}/p/1")
    listing.updated_at = datetime.now(timezone.utc)
    commits = {"n": 0, "rollbacks": 0}

    class Session:
        def rollback(self) -> None:
            commits["rollbacks"] += 1

        def flush(self) -> None:
            raise AssertionError("refused Learn must not flush")

        def commit(self) -> None:
            commits["n"] += 1

        def close(self) -> None:
            return None

    @contextmanager
    def session_local():
        yield Session()

    monkeypatch.setenv("CIP_LISTING_LIVE_FETCH", "1")
    monkeypatch.setattr(endpoint, "SessionLocal", session_local)
    monkeypatch.setattr(endpoint, "require_listing", lambda *_a, **_k: listing)
    monkeypatch.setattr(endpoint.site_service, "site_for_listing", lambda *_a, **_k: HTML)
    monkeypatch.setattr(
        "app.services.listing_capture.site_pause.default_site_pause_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "app.services.listing_capture.listing_transport.ListingTransport",
        lambda **_k: SimpleNamespace(),
    )
    monkeypatch.setattr(
        "app.services.listing_capture.listing_transport.site_http_get",
        lambda *_a, **_k: (lambda *_a, **_k: (429, "")),
    )

    def fake_learn(*_a, **_k):
        from app.services.listing_capture.site_pause import pause_site

        pause_site(store, "shop-a", http_status=429, now=datetime.now(timezone.utc))
        return {"status": "refused", "reason": "site_paused", "http_status": 429}

    monkeypatch.setattr("app.services.listing_capture.links.learn_link", fake_learn)
    with pytest.raises(HTTPException) as raised:
        endpoint.post_learn_link(11, user={"role": "steward", "id": 1, "tenant_id": "default"})
    assert raised.value.status_code == 409
    assert raised.value.detail["code"] == "site_paused"
    assert raised.value.detail["paused_until"]
    assert paused_until(store, "shop-a", now=datetime.now(timezone.utc)) is not None
    assert commits["n"] == 0
    assert commits["rollbacks"] == 1
