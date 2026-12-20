"""Competitor preview with an injected getter. No network and no database writes."""

from __future__ import annotations

import inspect
from datetime import UTC, datetime

from app.services.competition.comparability import validate_comparability
from app.services.listing_capture.web_discovery.competition_preview import (
    BRANDS_MISSING,
    CATEGORIES_MISSING,
    SEARCH_UNAVAILABLE,
    SETTINGS_MISSING,
    SITES_MISSING,
    CompetitionPlanStore,
    OwnProduct,
    run_competition_preview,
    run_for_session,
    shelf_from_html,
)
from app.services.listing_capture.web_discovery.polite import REFUSED_PRIVATE, REFUSED_ROBOTS
from app.worker.celery_app import build_beat_schedule
from app.worker.celery_queues import (
    BATCH_TASK_NAMES,
    CELERY_QUEUE_DEFAULT,
    INTERACTIVE_TASK_NAMES,
    queue_for_task,
)
from tests.web_discovery_support import FakeGetter, FakeWeb, Fetched, fixture_text, make_getter

TASK_NAME = "listing_capture.competition_preview"
HOST = "shop.example.test"
PAGE = f"https://{HOST}/p/notebook-14"


class Hit:
    def __init__(self, url: str, host: str) -> None:
        self.url = url
        self.host = host


class Outcome:
    def __init__(self, results: list[Hit]) -> None:
        self.results = results


class Search:
    def __init__(self, results: list[Hit] | None = None) -> None:
        self.results = list(results or [])
        self.queries: list[str] = []

    def __call__(self, query: str) -> Outcome:
        self.queries.append(query)
        return Outcome(self.results)


def _product(**over: object) -> OwnProduct:
    values: dict[str, object] = {
        "product_id": 7,
        "sku": "SKU-KEEP",
        "name": "Notebook 14 long description",
        "part_number": "PN-14",
        "sales_model_name": "MODEL-14",
        "category": "Notebook",
        "ean": None,
        "upc": None,
    }
    values.update(over)
    return OwnProduct(**values)  # type: ignore[arg-type]


def _config(
    *,
    ram_required: bool = False,
    cpu_required: bool = False,
    price_required: bool = False,
    **over: object,
) -> dict:
    # Numbers belong to this test. They are not a saved product default.
    body: dict = {
        "attributes": [
            {"key": "cpu_class", "weight": 0.5, "required": cpu_required, "match": "class"},
            {"key": "gpu_class", "weight": 0.1, "required": False, "match": "class"},
            {
                "key": "ram_gb",
                "weight": 0.1,
                "required": ram_required,
                "match": "number_tolerance",
                "tolerance": 0,
            },
            {"key": "storage_gb", "weight": 0.1, "required": False, "match": "number_tolerance", "tolerance": 0},
            {"key": "screen_inches", "weight": 0.1, "required": False, "match": "number_tolerance", "tolerance": 0.1},
            {
                "key": "price_band",
                "weight": 0.1,
                "required": price_required,
                "match": "band",
                "tolerance_pct": 10,
                "currency": "usd",
                "basis": "same_retailer_shelf",
            },
        ],
        "approval": {"auto_min": 0.8, "review_min": 0.4},
        "competitor_brand_names": ["Example Brand"],
        "sites": [HOST],
        "category_labels": ["Notebook"],
    }
    body.update(over)
    return validate_comparability(body)


def _page(*, gtin: str = "036000291452", ram: str | None = "16", currency: str | None = "USD") -> str:
    props = ""
    if ram is not None:
        props = f'{{"@type": "PropertyValue", "name": "ram_gb", "value": "{ram}"}}'
    money = f', "priceCurrency": "{currency}"' if currency else ""
    return f"""<!doctype html><html><head>
    <script type="application/ld+json">{{
      "@context": "https://schema.org", "@type": "Product",
      "name": "Notebook 14", "gtin13": "{gtin}",
      "brand": {{"@type": "Brand", "name": "Example Brand"}},
      "offers": {{"@type": "Offer", "price": "1499.00"{money}}},
      "additionalProperty": [{props}]
    }}</script></head><body>Notebook</body></html>"""


def test_preview_scores_from_the_saved_config() -> None:
    import app.services.listing_capture.web_discovery.competition_preview as preview

    source = inspect.getsource(preview)
    assert "score_competitor_candidate(" in source


def test_missing_settings_do_not_search_or_fetch() -> None:
    search = Search()
    getter = FakeGetter()
    plan = run_competition_preview(
        config=None, products=(_product(),), search=search, getter=getter
    )
    assert plan["status"] == SETTINGS_MISSING
    assert plan["candidates"] == [] and plan["mapping_rows"] == 0 and plan["price_rows"] == 0
    assert search.queries == [] and getter.calls == []


def test_empty_brand_site_and_category_lists_refuse_in_that_order() -> None:
    search = Search()
    getter = FakeGetter()
    brands = run_competition_preview(
        config=_config(competitor_brand_names=[]),
        products=(_product(),),
        search=search,
        getter=getter,
    )
    sites = run_competition_preview(
        config=_config(sites=[]),
        products=(_product(),),
        search=search,
        getter=getter,
    )
    categories = run_competition_preview(
        config=_config(category_labels=[]),
        products=(_product(),),
        search=search,
        getter=getter,
    )
    assert brands["status"] == BRANDS_MISSING
    assert sites["status"] == SITES_MISSING
    assert categories["status"] == CATEGORIES_MISSING
    assert search.queries == [] and getter.calls == []


def test_search_uses_model_and_part_never_the_description() -> None:
    search = Search()
    run_competition_preview(
        config=_config(),
        products=(
            _product(
                name="AS E1504G N100 long description",
                sales_model_name="E1504GA-N82B0W",
                model_name="E1504GA",
                part_number="90NB0ZT2-M026A0",
            ),
        ),
        search=search,
        getter=FakeGetter(),
    )
    assert search.queries == [
        "Example Brand E1504GA-N82B0W",
        "Example Brand E1504GA",
        "Example Brand 90NB0ZT2-M026A0",
    ]
    assert all("long description" not in query for query in search.queries)


def test_search_skips_a_product_that_has_only_a_description() -> None:
    search = Search([Hit(PAGE, HOST)])
    plan = run_competition_preview(
        config=_config(),
        products=(_product(sales_model_name=None, model_name=None, part_number=None),),
        search=search,
        getter=FakeGetter(),
    )
    assert search.queries == []
    assert plan["candidates"] == []


def test_search_off_returns_no_candidates() -> None:
    getter = FakeGetter()
    plan = run_competition_preview(
        config=_config(), products=(_product(),), search=None, getter=getter
    )
    assert plan["status"] == SEARCH_UNAVAILABLE and plan["candidates"] == []
    assert getter.calls == []


def test_a_product_outside_the_category_list_is_not_searched() -> None:
    search = Search([Hit(PAGE, HOST)])
    run_competition_preview(
        config=_config(),
        products=(_product(category="Other"),),
        search=search,
        getter=FakeGetter(),
    )
    assert search.queries == []


def test_search_keeps_only_an_allowed_host_and_drops_an_excluded_one() -> None:
    allowed = PAGE
    other = "https://other.example.test/p"
    blocked = "https://blocked.example.test/p"
    search = Search(
        [Hit(allowed, HOST), Hit(other, "other.example.test"), Hit(blocked, "blocked.example.test")]
    )
    getter = FakeGetter({allowed: Fetched(200, _page(), allowed)})
    plan = run_competition_preview(
        config=_config(sites=[HOST, "blocked.example.test"]),
        products=(_product(),),
        search=search,
        getter=getter,
        excluded_domains=["blocked.example.test"],
    )
    assert [call[0] for call in getter.calls] == [allowed]
    assert plan["status"] == "done"
    assert [row["url"] for row in plan["candidates"]] == [allowed]
    assert plan["mapping_rows"] == 0 and plan["price_rows"] == 0


def test_robots_disallow_does_not_parse_or_score() -> None:
    web = FakeWeb({f"https://{HOST}/robots.txt": "User-agent: *\nDisallow: /\n", PAGE: _page()})
    parsed: list[str] = []

    def parse(_html: str, url: str = "", **_kwargs: object) -> None:
        parsed.append(url)
        raise AssertionError("parsed a robots refusal")

    plan = run_competition_preview(
        config=_config(),
        products=(_product(),),
        search=Search([Hit(PAGE, HOST)]),
        getter=make_getter(web),
        parse_html=parse,  # type: ignore[arg-type]
    )
    assert plan["status"] == "done" and plan["candidates"] == []
    assert plan["refusals"] == [{"url": PAGE, "reason": REFUSED_ROBOTS}]
    assert parsed == [] and PAGE not in web.calls


def test_a_private_address_sends_no_request() -> None:
    web = FakeWeb({PAGE: _page()})
    plan = run_competition_preview(
        config=_config(),
        products=(_product(),),
        search=Search([Hit(PAGE, HOST)]),
        getter=make_getter(web, resolve=lambda _host: ["10.0.0.5"]),
    )
    assert plan["refusals"] == [{"url": PAGE, "reason": REFUSED_PRIVATE}]
    assert web.calls == [] and plan["candidates"] == []


def test_own_gtin_is_excluded_and_the_sku_is_unchanged() -> None:
    product = _product(ean="4006381333931")
    getter = FakeGetter({PAGE: Fetched(200, fixture_text("product_additional_property.html"), PAGE)})
    plan = run_competition_preview(
        config=_config(),
        products=(product,),
        search=Search([Hit(PAGE, HOST)]),
        getter=getter,
    )
    assert plan["candidates"] == []
    assert plan["excluded"] == [
        {"url": PAGE, "product_id": 7, "sku": "SKU-KEEP", "reason": "own_gtin"}
    ]
    assert product.sku == "SKU-KEEP"
    assert plan["mapping_rows"] == 0 and plan["price_rows"] == 0


def test_a_missing_required_attribute_does_not_stop_the_complete_page() -> None:
    complete = f"https://{HOST}/p/complete"
    incomplete = f"https://{HOST}/p/incomplete"
    getter = FakeGetter(
        {
            complete: Fetched(200, _page(ram="16"), complete),
            incomplete: Fetched(200, _page(ram=None), incomplete),
        }
    )
    plan = run_competition_preview(
        config=_config(ram_required=True),
        products=(_product(attributes={"ram_gb": "16"}),),
        search=Search([Hit(complete, HOST), Hit(incomplete, HOST)]),
        getter=getter,
    )
    by_url = {row["url"]: row for row in plan["candidates"]}
    assert plan["status"] == "done"
    assert set(by_url) == {complete, incomplete}
    assert by_url[incomplete]["eligible"] is False
    assert by_url[incomplete]["score"] is None
    assert "spec_missing" in by_url[incomplete]["flags"]
    assert "spec_missing" not in by_url[complete]["flags"]
    assert by_url[complete]["score"] == 1.0
    assert by_url[complete]["decision"] == "auto"
    assert by_url[complete]["eligible"] is True
    assert by_url[complete]["score"] is not by_url[complete]["eligible"]
    assert plan["mapping_rows"] == 0 and plan["price_rows"] == 0


def test_a_redirect_off_the_site_list_is_not_fetched() -> None:
    other = "https://other.example.test/p"
    web = FakeWeb({PAGE: (301, "", other), other: _page()})
    plan = run_competition_preview(
        config=_config(),
        products=(_product(),),
        search=Search([Hit(PAGE, HOST)]),
        getter=make_getter(web),
    )
    assert other not in web.calls
    assert plan["candidates"] == []
    assert plan["refusals"] == [{"url": PAGE, "reason": "host_not_allowed"}]


def test_the_same_retailer_shelf_price_scores_a_required_price_band() -> None:
    html = """<!doctype html><html><head>
    <script type="application/ld+json">{
      "@context": "https://schema.org", "@type": "Product",
      "name": "Notebook 14",
      "brand": {"@type": "Brand", "name": "Example Brand"},
      "offers": {
        "@type": "Offer", "price": "1499.00", "priceCurrency": "USD",
        "priceSpecification": {
          "@type": "UnitPriceSpecification", "price": "1699.00",
          "priceCurrency": "USD", "priceType": "https://schema.org/ListPrice"
        }
      }
    }</script></head><body>Notebook</body></html>"""
    seen: list[tuple[int, str]] = []

    def shelf_for(product_id: int, host: str) -> tuple[float, str]:
        seen.append((product_id, host))
        return (1400.0, "USD")

    plan = run_competition_preview(
        config=_config(price_required=True),
        products=(_product(),),
        search=Search([Hit(PAGE, HOST)]),
        getter=FakeGetter({PAGE: Fetched(200, html, PAGE)}),
        shelf_for=shelf_for,
    )
    row = plan["candidates"][0]
    assert seen == [(7, HOST)]
    assert shelf_from_html(html) == (1499.0, "USD")
    assert row["price"] == "1499.00" and row["list_price"] == "1699.00" and row["on_promo"] is True
    assert row["score"] == 1.0 and row["decision"] == "auto" and row["eligible"] is True
    refused = run_competition_preview(
        config=_config(price_required=True),
        products=(_product(),),
        search=Search([Hit(PAGE, HOST)]),
        getter=FakeGetter({PAGE: Fetched(200, html, PAGE)}),
        shelf_for=lambda _product_id, _host: None,
    )
    assert refused["candidates"][0]["score"] is None
    assert "price_uncompared" in refused["candidates"][0]["flags"]


def test_each_preview_row_keeps_the_page_read_time() -> None:
    when = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    calls = {"n": 0}

    def clock() -> datetime:
        calls["n"] += 1
        return when

    getter = FakeGetter({PAGE: Fetched(200, _page(), PAGE)})
    plan = run_competition_preview(
        config=_config(),
        products=(
            _product(),
            _product(product_id=8, sku="SKU-OTHER", name="Other notebook"),
        ),
        search=Search([Hit(PAGE, HOST)]),
        getter=getter,
        clock=clock,
    )
    stamps = [row["observed_at"] for row in plan["candidates"]]
    assert stamps == [when.isoformat(), when.isoformat()]
    assert calls["n"] == 1 and len(getter.calls) == 1


def test_a_required_class_or_price_band_stays_ineligible() -> None:
    getter = FakeGetter(
        {PAGE: Fetched(200, fixture_text("product_additional_property.html"), PAGE)}
    )
    plan = run_competition_preview(
        config=_config(cpu_required=True, price_required=True),
        products=(_product(),),
        search=Search([Hit(PAGE, HOST)]),
        getter=getter,
    )
    row = plan["candidates"][0]
    assert plan["status"] == "done" and row["eligible"] is False and row["score"] is None
    assert "spec_missing" in row["flags"] and "price_uncompared" in row["flags"]
    assert row["score"] is not row["eligible"]


def test_a_cached_page_outside_the_allow_list_is_not_returned() -> None:
    web = FakeWeb({PAGE: _page()})
    getter = make_getter(web)
    first = getter.get(PAGE, gate_key="competition", allowed_hosts=frozenset({HOST}))
    assert first.status == 200 and first.from_cache is False
    refused = getter.get(PAGE, gate_key="competition", allowed_hosts=frozenset({"other.example.test"}))
    assert refused.refused == "host_not_allowed" and refused.from_cache is False
    assert web.page_calls() == [PAGE]


def test_a_redirect_onto_a_listed_but_excluded_host_is_not_fetched() -> None:
    other = "https://other.example.test/p"
    web = FakeWeb({PAGE: (301, "", other), other: _page()})
    plan = run_competition_preview(
        config=_config(sites=[HOST, "other.example.test"]),
        products=(_product(),),
        search=Search([Hit(PAGE, HOST)]),
        getter=make_getter(web),
        excluded_domains=["other.example.test"],
    )
    assert other not in web.calls
    assert plan["candidates"] == []
    assert plan["refusals"] == [{"url": PAGE, "reason": "host_not_allowed"}]


def test_a_price_without_currency_is_not_stored() -> None:
    getter = FakeGetter({PAGE: Fetched(200, _page(currency=None), PAGE)})
    plan = run_competition_preview(
        config=_config(),
        products=(_product(),),
        search=Search([Hit(PAGE, HOST)]),
        getter=getter,
    )
    row = plan["candidates"][0]
    assert row["currency"] is None and "currency_unknown" in row["flags"]
    assert row["price"] == "1499.00"
    assert plan["price_rows"] == 0


def test_a_session_without_the_key_does_not_read_products() -> None:
    class Session:
        def __init__(self) -> None:
            self.calls = 0

        def execute(self, _statement, params):
            self.calls += 1
            self.params = params
            return self

        def first(self):
            return None

        def all(self):
            raise AssertionError("products were queried")

    session = Session()
    plan = run_for_session(session, tenant_id="tenant-a", search=Search(), getter=FakeGetter())
    assert plan["status"] == SETTINGS_MISSING
    assert session.calls == 1
    assert session.params["k"] == "competition.comparability"


def test_competition_plans_use_their_own_key_and_the_default_queue() -> None:
    class Client:
        def __init__(self) -> None:
            self.values: dict[str, str] = {}

        def set(self, key: str, value: str, ex: int | None = None) -> None:
            self.values[key] = value

        def get(self, key: str) -> str | None:
            return self.values.get(key)

    client = Client()
    store = CompetitionPlanStore(client, "cip:web_discovery:cip_test:")
    store.save("tenant-a", "prev-1", {"status": "done"})
    assert list(client.values) == ["cip:web_discovery:cip_test:wd:competition:tenant-a:prev-1"]
    assert store.load("tenant-a", "prev-1") == {"status": "done"}
    assert TASK_NAME not in INTERACTIVE_TASK_NAMES
    assert TASK_NAME not in BATCH_TASK_NAMES
    assert queue_for_task(TASK_NAME) == CELERY_QUEUE_DEFAULT
    assert all(item["task"] != TASK_NAME for item in build_beat_schedule().values())
