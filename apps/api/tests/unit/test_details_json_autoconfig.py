"""Autoconfigure learns a details JSON pattern after a raw HTML page has no identity."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from app.models.dimensions import DimProduct
from app.models.listing_capture import CustomerListing
from app.models.listing_site import ListingSite
from app.services.listing_capture import autoconfig, details_json, discovery
from app.services.listing_capture.web_discovery.crawl import PageResult

TENANT = "unit-tenant"
EAN = "4006381333931"
EAN_B = "5012345678900"
LISTING_A = "https://shop.example.test/item/sku/111"
LISTING_B = "https://shop.example.test/item/sku/222"
DETAILS_A = "https://api.example.test/details/111?view=full"
DETAILS_B = "https://api.example.test/details/222?view=full"
PATTERN = "https://api.example.test/details/{page_id}?view=full"
EMPTY_HTML = "<html><title>no identity</title></html>"
IDENTITY_HTML = '{"gtin13":"4006381333931"}\n"priceCurrency": "ZAR", "price": 199.00'


def _product(pid: int, ean: str) -> DimProduct:
    return DimProduct(id=pid, tenant_id=TENANT, sku=f"sku-{pid}", name="Item", ean=ean)


def _listing(lid: int, url: str, product_id: int) -> CustomerListing:
    return CustomerListing(
        id=lid,
        customer_id=11,
        product_id=product_id,
        url=url,
        marketplace="shop-example",
        status="active",
        source="manual",
    )


def _site() -> ListingSite:
    return ListingSite(
        id=7,
        tenant_id=TENANT,
        site_key="shop-example",
        display_name="Shop",
        adapter_key=None,
        is_active=True,
        sellers=[],
    )


def _details(page_id: str, ean: str, price: float = 199.0) -> dict:
    return {
        "buybox": {"plid": int(page_id), "items": [{"price": price, "is_selected": True}]},
        "product_information": {
            "items": [{"item_type": "barcode", "displayable_text": ean}]
        },
    }


def _session(products: dict[int, DimProduct]) -> MagicMock:
    session = MagicMock()
    session.scalar.side_effect = lambda stmt: _product_from_stmt(stmt, products)
    return session


def _product_from_stmt(stmt, products: dict[int, DimProduct]) -> DimProduct | None:
    compiled = stmt.compile(compile_kwargs={"literal_binds": True})
    text = str(compiled)
    for pid, product in products.items():
        if f"= {pid}" in text:
            return product
    return None


def _http(pages: dict[str, tuple[int, str]], robots: dict[str, str] | None = None):
    discovery._ROBOTS.set({})
    rules = robots or {}

    def http_get(url, headers=None):
        del headers
        if url.endswith("/robots.txt"):
            host = url.split("/")[2]
            return 200, rules.get(host, "User-agent: *\nDisallow:\n")
        if url in pages:
            return pages[url]
        return 404, ""

    return http_get


def test_learn_pattern_replaces_the_page_id_once() -> None:
    product = _product(1, EAN)
    captures = (
        ("https://api.example.test/ads/111", {"ok": True}),
        (DETAILS_A, _details("111", EAN)),
    )
    learned = details_json.learn_details_pattern(captures, page_id="111", product=product)
    assert learned == {"pattern": PATTERN, "reason": None}


def test_learn_pattern_refuses_when_the_reader_cannot_parse_a_matching_document() -> None:
    product = _product(1, EAN)
    payload = {
        "product_information": {
            "items": [{"item_type": "barcode", "displayable_text": EAN}]
        }
    }
    learned = details_json.learn_details_pattern(
        ((DETAILS_A, payload),), page_id="111", product=product
    )
    assert learned["pattern"] is None
    assert learned["reason"] == details_json.REASON_UNREADABLE


def test_html_match_does_not_render(monkeypatch) -> None:
    monkeypatch.setenv("CIP_LISTING_LIVE_FETCH", "1")
    called = {"n": 0}

    def boom(*_args, **_kwargs):
        called["n"] += 1
        raise AssertionError("render must not run after an HTML match")

    monkeypatch.setattr(autoconfig, "render_listing_page", boom)
    product = _product(1, EAN)
    session = MagicMock()
    session.scalar.return_value = product
    probe = autoconfig._gated_probe(
        session,
        tenant_id=TENANT,
        site_key="shop-example",
        row=_site(),
        listings=[_listing(1, LISTING_A, 1), _listing(2, LISTING_B, 1)],
        http_get=_http({LISTING_A: (200, IDENTITY_HTML), LISTING_B: (200, IDENTITY_HTML)}),
        policy=None,
    )
    assert probe["reason"] == autoconfig.PROBE_CORROBORATED
    assert called["n"] == 0


def test_two_listings_learn_rest_buybox_after_empty_html(monkeypatch) -> None:
    monkeypatch.setenv("CIP_LISTING_LIVE_FETCH", "1")
    products = {1: _product(1, EAN), 2: _product(2, EAN_B)}
    session = _session(products)
    rendered = {"n": 0}

    def render(url, http_get):
        del http_get
        rendered["n"] += 1
        assert url == LISTING_A
        return PageResult(
            url=url,
            status=200,
            body=EMPTY_HTML,
            final_url=url,
            rendered=True,
            json_captures=((DETAILS_A, _details("111", EAN)),),
        )

    monkeypatch.setattr(autoconfig, "render_listing_page", render)
    pages = {
        LISTING_A: (200, EMPTY_HTML),
        LISTING_B: (200, EMPTY_HTML),
        DETAILS_A: (200, json.dumps(_details("111", EAN))),
        DETAILS_B: (200, json.dumps(_details("222", EAN_B))),
    }
    probe = autoconfig._gated_probe(
        session,
        tenant_id=TENANT,
        site_key="shop-example",
        row=_site(),
        listings=[_listing(1, LISTING_A, 1), _listing(2, LISTING_B, 2)],
        http_get=_http(pages),
        policy=None,
    )
    assert rendered["n"] == 1
    assert probe["corroborated"] is True
    assert probe["adapter_key"] == "rest_buybox_json"
    assert probe["details_url_pattern"] == PATTERN

    row = _site()
    derived = details_json.derived_pattern(
        [_listing(1, LISTING_A, 1), _listing(2, LISTING_B, 2)]
    )
    fill = autoconfig._fill_fields(
        row, seed={}, derived=derived, probe_ok=True, probe=probe
    )
    assert fill["adapter_key"] == "rest_buybox_json"
    assert fill["details_url_pattern"] == PATTERN
    assert fill["product_url_pattern"] == "https://shop.example.test/item/sku/{page_id}"
    assert "{page_id}" not in fill["page_id_pattern"]


def test_one_listing_does_not_set_the_json_reader(monkeypatch) -> None:
    monkeypatch.setenv("CIP_LISTING_LIVE_FETCH", "1")
    monkeypatch.setattr(
        autoconfig,
        "render_listing_page",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("need two listings")),
    )
    session = MagicMock()
    session.scalar.return_value = _product(1, EAN)
    probe = autoconfig._gated_probe(
        session,
        tenant_id=TENANT,
        site_key="shop-example",
        row=_site(),
        listings=[_listing(1, LISTING_A, 1)],
        http_get=_http({LISTING_A: (200, EMPTY_HTML)}),
        policy=None,
    )
    assert probe["reason"] == autoconfig.PROBE_NO_MATCH
    assert probe["corroborated"] is False


def test_rendered_html_identity_without_json_stops(monkeypatch) -> None:
    monkeypatch.setenv("CIP_LISTING_LIVE_FETCH", "1")
    session = MagicMock()
    session.scalar.return_value = _product(1, EAN)
    monkeypatch.setattr(
        autoconfig,
        "render_listing_page",
        lambda url, http_get: PageResult(
            url=url, status=200, body=IDENTITY_HTML, final_url=url, rendered=True
        ),
    )
    probe = autoconfig._gated_probe(
        session,
        tenant_id=TENANT,
        site_key="shop-example",
        row=_site(),
        listings=[_listing(1, LISTING_A, 1), _listing(2, LISTING_B, 1)],
        http_get=_http({LISTING_A: (200, EMPTY_HTML), LISTING_B: (200, EMPTY_HTML)}),
        policy=None,
    )
    assert probe["reason"] == autoconfig.PROBE_RENDERED_ONLY
    assert probe["corroborated"] is False


def test_robots_on_the_json_host_refuses_the_pattern(monkeypatch) -> None:
    monkeypatch.setenv("CIP_LISTING_LIVE_FETCH", "1")
    products = {1: _product(1, EAN), 2: _product(2, EAN_B)}
    session = _session(products)
    monkeypatch.setattr(
        autoconfig,
        "render_listing_page",
        lambda url, http_get: PageResult(
            url=url,
            status=200,
            body=EMPTY_HTML,
            final_url=url,
            rendered=True,
            json_captures=((DETAILS_A, _details("111", EAN)),),
        ),
    )
    pages = {
        LISTING_A: (200, EMPTY_HTML),
        LISTING_B: (200, EMPTY_HTML),
        DETAILS_A: (200, json.dumps(_details("111", EAN))),
        DETAILS_B: (200, json.dumps(_details("222", EAN_B))),
    }
    probe = autoconfig._gated_probe(
        session,
        tenant_id=TENANT,
        site_key="shop-example",
        row=_site(),
        listings=[_listing(1, LISTING_A, 1), _listing(2, LISTING_B, 2)],
        http_get=_http(
            pages,
            robots={"api.example.test": "User-agent: *\nDisallow: /details\n"},
        ),
        policy=None,
    )
    assert probe["reason"] == autoconfig.PROBE_ROBOTS
    assert probe["corroborated"] is False


def test_second_listing_mismatch_does_not_configure(monkeypatch) -> None:
    monkeypatch.setenv("CIP_LISTING_LIVE_FETCH", "1")
    products = {1: _product(1, EAN), 2: _product(2, EAN_B)}
    session = _session(products)
    monkeypatch.setattr(
        autoconfig,
        "render_listing_page",
        lambda url, http_get: PageResult(
            url=url,
            status=200,
            body=EMPTY_HTML,
            final_url=url,
            rendered=True,
            json_captures=((DETAILS_A, _details("111", EAN)),),
        ),
    )
    pages = {
        LISTING_A: (200, EMPTY_HTML),
        LISTING_B: (200, EMPTY_HTML),
        DETAILS_A: (200, json.dumps(_details("111", EAN))),
        DETAILS_B: (200, json.dumps(_details("222", EAN))),  # wrong product barcode
    }
    probe = autoconfig._gated_probe(
        session,
        tenant_id=TENANT,
        site_key="shop-example",
        row=_site(),
        listings=[_listing(1, LISTING_A, 1), _listing(2, LISTING_B, 2)],
        http_get=_http(pages),
        policy=None,
    )
    assert probe["reason"] == autoconfig.PROBE_JSON_NOT_TWO
    assert probe.get("adapter_key") is None


def test_unreadable_matching_json_stops_the_probe(monkeypatch) -> None:
    monkeypatch.setenv("CIP_LISTING_LIVE_FETCH", "1")
    session = MagicMock()
    session.scalar.return_value = _product(1, EAN)
    payload = {
        "product_information": {
            "items": [{"item_type": "barcode", "displayable_text": EAN}]
        }
    }
    monkeypatch.setattr(
        autoconfig,
        "render_listing_page",
        lambda url, http_get: PageResult(
            url=url,
            status=200,
            body=EMPTY_HTML,
            final_url=url,
            rendered=True,
            json_captures=((DETAILS_A, payload),),
        ),
    )
    probe = autoconfig._gated_probe(
        session,
        tenant_id=TENANT,
        site_key="shop-example",
        row=_site(),
        listings=[_listing(1, LISTING_A, 1), _listing(2, LISTING_B, 1)],
        http_get=_http({LISTING_A: (200, EMPTY_HTML), LISTING_B: (200, EMPTY_HTML)}),
        policy=None,
    )
    assert probe["reason"] == autoconfig.PROBE_JSON_UNREADABLE
    assert probe["corroborated"] is False


def test_seed_details_pattern_that_differs_from_the_learned_one_does_not_set_the_reader() -> None:
    row = _site()
    derived = details_json.derived_pattern(
        [_listing(1, LISTING_A, 1), _listing(2, LISTING_B, 2)]
    )
    probe = {
        "corroborated": True,
        "adapter_key": "rest_buybox_json",
        "details_url_pattern": PATTERN,
    }
    fill = autoconfig._fill_fields(
        row,
        seed={"site": {"details_url_pattern": "https://api.example.test/other/{page_id}"}},
        derived=derived,
        probe_ok=True,
        probe=probe,
    )
    assert fill["details_url_pattern"] == "https://api.example.test/other/{page_id}"
    assert fill.get("adapter_key") != "rest_buybox_json"


def test_same_page_id_on_two_listings_does_not_learn(monkeypatch) -> None:
    monkeypatch.setenv("CIP_LISTING_LIVE_FETCH", "1")
    monkeypatch.setattr(
        autoconfig,
        "render_listing_page",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("same page id")),
    )
    session = MagicMock()
    session.scalar.return_value = _product(1, EAN)
    listing_c = "https://shop.example.test/item/sku/333"
    probe = autoconfig._gated_probe(
        session,
        tenant_id=TENANT,
        site_key="shop-example",
        row=_site(),
        listings=[
            _listing(1, LISTING_A, 1),
            _listing(2, LISTING_A, 1),
        ],
        http_get=_http({LISTING_A: (200, EMPTY_HTML)}),
        policy=None,
    )
    assert probe["reason"] == autoconfig.PROBE_NO_MATCH
    assert probe["corroborated"] is False


def test_stored_details_pattern_that_differs_from_the_learned_one_does_not_set_the_reader() -> None:
    row = _site()
    row.details_url_pattern = "https://api.example.test/kept/{page_id}"
    derived = details_json.derived_pattern(
        [_listing(1, LISTING_A, 1), _listing(2, LISTING_B, 2)]
    )
    probe = {
        "corroborated": True,
        "adapter_key": "rest_buybox_json",
        "details_url_pattern": PATTERN,
    }
    fill = autoconfig._fill_fields(
        row, seed={}, derived=derived, probe_ok=True, probe=probe
    )
    assert "details_url_pattern" not in fill
    assert fill.get("adapter_key") != "rest_buybox_json"


def test_mixed_listing_shapes_still_learn_from_the_stored_page_id_pattern(monkeypatch) -> None:
    monkeypatch.setenv("CIP_LISTING_LIVE_FETCH", "1")
    products = {1: _product(1, EAN), 2: _product(2, EAN_B)}
    session = _session(products)
    rendered = {"n": 0}

    def render(url, http_get):
        del http_get
        rendered["n"] += 1
        assert url == LISTING_A
        return PageResult(
            url=url,
            status=200,
            body=EMPTY_HTML,
            final_url=url,
            rendered=True,
            json_captures=((DETAILS_A, _details("111", EAN)),),
        )

    monkeypatch.setattr(autoconfig, "render_listing_page", render)
    row = _site()
    row.page_id_pattern = r"^https://shop\.example\.test/item/sku/(\d+)$"
    row.product_url_pattern = "https://shop.example.test/item/sku/{page_id}"
    mixed = "https://shop.example.test/sku/333"
    pages = {
        LISTING_A: (200, EMPTY_HTML),
        LISTING_B: (200, EMPTY_HTML),
        mixed: (200, EMPTY_HTML),
        DETAILS_A: (200, json.dumps(_details("111", EAN))),
        DETAILS_B: (200, json.dumps(_details("222", EAN_B))),
    }
    probe = autoconfig._gated_probe(
        session,
        tenant_id=TENANT,
        site_key="shop-example",
        row=row,
        listings=[
            _listing(1, LISTING_A, 1),
            _listing(2, mixed, 2),
            _listing(3, LISTING_B, 2),
        ],
        http_get=_http(pages),
        policy=None,
    )
    assert rendered["n"] == 1
    assert probe["corroborated"] is True
    assert probe["adapter_key"] == "rest_buybox_json"
    assert probe["details_url_pattern"] == PATTERN


def test_duplicate_page_id_uses_a_later_listing_with_a_different_id(monkeypatch) -> None:
    monkeypatch.setenv("CIP_LISTING_LIVE_FETCH", "1")
    products = {1: _product(1, EAN), 2: _product(2, EAN_B)}
    session = _session(products)
    listing_c = "https://shop.example.test/item/sku/333"
    details_c = "https://api.example.test/details/333?view=full"
    rendered = {"url": None}

    def render(url, http_get):
        del http_get
        rendered["url"] = url
        return PageResult(
            url=url,
            status=200,
            body=EMPTY_HTML,
            final_url=url,
            rendered=True,
            json_captures=((DETAILS_A, _details("111", EAN)),),
        )

    monkeypatch.setattr(autoconfig, "render_listing_page", render)
    pages = {
        LISTING_A: (200, EMPTY_HTML),
        listing_c: (200, EMPTY_HTML),
        DETAILS_A: (200, json.dumps(_details("111", EAN))),
        details_c: (200, json.dumps(_details("333", EAN_B))),
    }
    probe = autoconfig._gated_probe(
        session,
        tenant_id=TENANT,
        site_key="shop-example",
        row=_site(),
        listings=[
            _listing(1, LISTING_A, 1),
            _listing(2, LISTING_A, 1),
            _listing(3, listing_c, 2),
        ],
        http_get=_http(pages),
        policy=None,
    )
    assert rendered["url"] == LISTING_A
    assert probe["corroborated"] is True
    assert probe["listing_id"] == 1
    assert probe["details_url_pattern"] == PATTERN


def test_mixed_shapes_without_a_stored_pattern_use_the_largest_group(monkeypatch) -> None:
    monkeypatch.setenv("CIP_LISTING_LIVE_FETCH", "1")
    products = {1: _product(1, EAN), 2: _product(2, EAN_B)}
    session = _session(products)
    listing_c = "https://shop.example.test/item/sku/333"
    details_c = "https://api.example.test/details/333?view=full"
    mixed = "https://shop.example.test/sku/444"
    rendered = {"n": 0}

    def render(url, http_get):
        del http_get
        rendered["n"] += 1
        assert url == LISTING_A
        return PageResult(
            url=url,
            status=200,
            body=EMPTY_HTML,
            final_url=url,
            rendered=True,
            json_captures=((DETAILS_A, _details("111", EAN)),),
        )

    monkeypatch.setattr(autoconfig, "render_listing_page", render)
    pages = {
        LISTING_A: (200, EMPTY_HTML),
        LISTING_B: (200, EMPTY_HTML),
        listing_c: (200, EMPTY_HTML),
        mixed: (200, EMPTY_HTML),
        DETAILS_A: (200, json.dumps(_details("111", EAN))),
        DETAILS_B: (200, json.dumps(_details("222", EAN_B))),
        details_c: (200, json.dumps(_details("333", EAN_B))),
    }
    probe = autoconfig._gated_probe(
        session,
        tenant_id=TENANT,
        site_key="shop-example",
        row=_site(),
        listings=[
            _listing(1, LISTING_A, 1),
            _listing(2, mixed, 2),
            _listing(3, LISTING_B, 2),
            _listing(4, listing_c, 2),
        ],
        http_get=_http(pages),
        policy=None,
    )
    assert rendered["n"] == 1
    assert probe["corroborated"] is True
    assert probe["listing_id"] == 1
    assert probe["details_url_pattern"] == PATTERN


def test_probe_records_the_listing_that_was_rendered(monkeypatch) -> None:
    monkeypatch.setenv("CIP_LISTING_LIVE_FETCH", "1")
    products = {1: _product(1, EAN), 2: _product(2, EAN_B)}
    session = _session(products)
    mixed = "https://shop.example.test/sku/444"
    rendered = {"url": None}

    def render(url, http_get):
        del http_get
        rendered["url"] = url
        return PageResult(
            url=url,
            status=200,
            body=EMPTY_HTML,
            final_url=url,
            rendered=True,
            json_captures=((DETAILS_A, _details("111", EAN)),),
        )

    monkeypatch.setattr(autoconfig, "render_listing_page", render)
    row = _site()
    row.page_id_pattern = r"^https://shop\.example\.test/item/sku/(\d+)$"
    pages = {
        mixed: (200, EMPTY_HTML),
        LISTING_A: (200, EMPTY_HTML),
        LISTING_B: (200, EMPTY_HTML),
        DETAILS_A: (200, json.dumps(_details("111", EAN))),
        DETAILS_B: (200, json.dumps(_details("222", EAN_B))),
    }
    probe = autoconfig._gated_probe(
        session,
        tenant_id=TENANT,
        site_key="shop-example",
        row=row,
        listings=[
            _listing(9, mixed, 2),
            _listing(1, LISTING_A, 1),
            _listing(3, LISTING_B, 2),
        ],
        http_get=_http(pages),
        policy=None,
    )
    assert rendered["url"] == LISTING_A
    assert probe["listing_id"] == 1
    assert probe["corroborated"] is True


def test_learner_module_names_no_site() -> None:
    from pathlib import Path

    text = Path(details_json.__file__).read_text(encoding="utf-8").lower()
    for banned in ("takealot", "flixmedia", "plid", "product-details"):
        assert banned not in text
