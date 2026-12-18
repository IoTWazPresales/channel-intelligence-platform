"""Competition page facts: structured Product fields and a bad GTIN. No network or database."""

import json
import socket
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services.listing_capture.identity import corroboration
from app.services.listing_capture.identity import page_facts_from_html as identity_facts
from app.services.listing_capture.web_discovery.gtin import normalize_gtin
from app.services.listing_capture.web_discovery.page_facts import page_facts_from_html
from tests.web_discovery_support import fixture_text

URL = "https://shop.example.test/p/notebook-14"
BAD_GTIN = "4006381333932"


def _ld(data: dict) -> str:
    return '<script type="application/ld+json">' + json.dumps(data) + "</script>"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("Page fact extraction must not use the network")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


def test_structured_product_returns_offer_and_additional_properties():
    facts = page_facts_from_html(fixture_text("product_additional_property.html"), URL)
    assert facts.name == "Notebook 14"
    assert facts.brand == "Example Brand"
    assert facts.gtin == ("4006381333931",)
    assert normalize_gtin(facts.gtin[0]) == "04006381333931"
    assert facts.barcode_gtins == ("4006381333931",)
    assert facts.flags == ()
    assert facts.price_amount == Decimal("1499.00")
    assert facts.price_currency == "ZAR"
    assert facts.additional_properties == (
        ("cpu_class", "Intel Core i7-1355U"),
        ("ram_gb", "16"),
        ("screen_inches", "15.6"),
        ("finish", "silver"),
    )


def test_bad_check_digit_is_flagged_and_is_not_a_barcode():
    html = _ld({"@type": "Product", "name": "Notebook 14", "gtin13": BAD_GTIN})
    facts = page_facts_from_html(html, URL)
    assert facts.gtin == (BAD_GTIN,)
    assert normalize_gtin(facts.gtin[0]) is None
    assert facts.barcode_gtins == ()
    assert facts.flags == ("invalid_gtin",)
    product = SimpleNamespace(
        ean=BAD_GTIN,
        upc=None,
        part_number=None,
        model_name=None,
        sales_model_name=None,
    )
    assert corroboration(identity_facts(html), product) is None


def test_a_short_upc_is_still_a_barcode_and_a_bad_digit_is_not():
    short = "36000291452"
    html = _ld({"@type": "Product", "gtin": short})
    facts = page_facts_from_html(html, URL)
    assert facts.barcode_gtins == ()
    assert facts.flags == ()
    product = SimpleNamespace(
        ean="036000291452",
        upc=None,
        part_number=None,
        model_name=None,
        sales_model_name=None,
    )
    assert corroboration(identity_facts(html), product) == "barcode"


def test_embedded_copy_of_a_bad_gtin_is_not_a_barcode():
    html = _ld({"@type": "Product", "gtin13": BAD_GTIN}) + (
        '<script type="application/json">' + json.dumps({"gtin13": BAD_GTIN}) + "</script>"
    )
    assert identity_facts(html)["barcodes"] == []
    product = SimpleNamespace(
        ean=BAD_GTIN,
        upc=None,
        part_number=None,
        model_name=None,
        sales_model_name=None,
    )
    assert corroboration(identity_facts(html), product) is None


def test_one_bad_gtin_does_not_drop_a_valid_one():
    html = _ld(
        [
            {"@type": "Product", "gtin13": "4006381333931"},
            {"@type": "Product", "gtin13": BAD_GTIN},
        ]
    )
    facts = page_facts_from_html(html, URL)
    assert facts.barcode_gtins == ("4006381333931",)
    assert facts.flags == ("invalid_gtin",)
