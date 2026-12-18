"""Structured page evidence, extracted locally with extruct and price-parser.

JSON-LD, microdata and OpenGraph are considered in that order. Identifier tuples
retain raw evidence, including invalid GTIN claims. ``barcode_gtins`` is the
subset that passes ``normalize_gtin``. A wrong check digit sets ``invalid_gtin``
and is not a barcode. A claim that is not a complete GTIN stays raw evidence only.
SKU is always separate from manufacturer model/part evidence.

No context URL, page URL or other remote resource is fetched. Only extruct's
non-network syntaxes are enabled. Missing or malformed markup yields empty facts.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import urljoin, urlsplit

import extruct
from extruct.utils import parse_html
from price_parser import Price

from app.services.listing_capture.web_discovery.gtin import gtin_check_failure, normalize_gtin

_GTIN_KEYS = ("gtin", "gtin8", "gtin12", "gtin13", "gtin14")
_IDENTITY_KEYS = (*_GTIN_KEYS, "sku", "mpn", "model")
# schema.org price: digits with "." as the decimal point and no grouping, in any locale.
_MACHINE_DECIMAL = re.compile(r"\d+(?:\.\d+)?")


@dataclass(frozen=True)
class PageFacts:
    gtin: tuple[str, ...] = ()
    sku: tuple[str, ...] = ()
    mpn: tuple[str, ...] = ()
    model: tuple[str, ...] = ()
    brand: str | None = None
    name: str | None = None
    price_amount: Decimal | None = None
    price_currency: str | None = None
    # The higher price when the offer has both a list price and a current price.
    list_price: Decimal | None = None
    # True when the current price is below that list price. A single price is not a promo.
    on_promo: bool = False
    availability: str | None = None
    url: str = ""
    # Claims that pass normalize_gtin. Invalid check digits stay on ``gtin`` and are not barcodes.
    barcode_gtins: tuple[str, ...] = ()
    # ``invalid_gtin`` when a complete GTIN has a wrong check digit. The raw claim stays on ``gtin``.
    # A short or malformed claim does not set this.
    flags: tuple[str, ...] = ()
    # schema.org additionalProperty name/value pairs from the first product, in page order.
    additional_properties: tuple[tuple[str, str], ...] = ()


def _nodes(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for key, child in value.items():
            if key != "@context":
                yield from _nodes(child)
    elif isinstance(value, list):
        for child in value:
            yield from _nodes(child)


def _texts(value: Any) -> Iterator[str]:
    if isinstance(value, list):
        for item in value:
            yield from _texts(item)
    elif isinstance(value, dict):
        props = _properties(value)
        for key in ("@value", "value", "name", "@id"):
            if key in props:
                yield from _texts(props[key])
                break
    elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
        text = str(value).strip()
        if text:
            yield text


def _properties(node: dict[str, Any]) -> dict[str, Any]:
    props = node.get("properties")
    return props if isinstance(props, dict) else node


def _values(nodes: list[dict[str, Any]], *keys: str) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(text for node in nodes for key in keys for text in _texts(node.get(key)))
    )


def _first(node: dict[str, Any], *keys: str) -> str | None:
    return next(iter(_values([node], *keys)), None)


def _products(data: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    seen: set[int] = set()
    for node in _nodes(data):
        types = tuple(_texts(node.get("@type", node.get("type"))))
        product = any(
            kind.rstrip("/").rsplit("/", 1)[-1].rsplit("#", 1)[-1] == "Product" for kind in types
        )
        props = _properties(node)
        # Untyped identity documents are supported by the existing HTML reader.
        untyped = not types and any(key in props for key in _IDENTITY_KEYS)
        if (product or untyped) and id(props) not in seen:
            seen.add(id(props))
            found.append(props)
    return found


def _legacy_document(html: str) -> str:
    """Adapt the HTML reader's historical raw-JSON probe input, without regex extraction."""
    text = html.lstrip()
    if text.startswith("{"):
        try:
            value, _end = json.JSONDecoder().raw_decode(text)
        except ValueError:
            return html
        if isinstance(value, dict) and any(key in value for key in _IDENTITY_KEYS):
            payload = json.dumps(value).replace("<", r"\u003c")
            return f'<script type="application/ld+json">{payload}</script>'
    return html


def _document(html: str) -> Any:
    """Prepare legacy JSON-only scripts using extruct's own HTML parser."""
    source = _legacy_document(html)
    if not source.strip():
        return source
    try:
        tree = parse_html(source, encoding="UTF-8")
    except Exception:
        # Let extruct's errors="ignore" handle unparseable markup.
        return source
    for script in tree.xpath("//script[not(@type)]"):
        try:
            value = json.loads(script.text or "")
        except ValueError:
            continue
        if isinstance(value, dict) and any(key in value for key in _IDENTITY_KEYS):
            script.set("type", "application/ld+json")
    return tree


def _opengraph(data: Any) -> dict[str, Any]:
    props: dict[str, list[str]] = {}
    for item in data or []:
        for key, value in item.get("properties", []):
            props.setdefault(key, []).append(value)
    # Keep the metadata vocabulary explicit; no site-specific selectors.
    mapping = {
        "gtin": (
            "product:gtin",
            "product:gtin8",
            "product:gtin12",
            "product:gtin13",
            "product:gtin14",
        ),
        "sku": ("product:sku", "product:retailer_item_id"),
        "mpn": ("product:mpn",),
        "model": ("product:model",),
        "brand": ("product:brand",),
        "name": ("og:title",),
        "price": ("product:price:amount", "og:price:amount"),
        "priceCurrency": ("product:price:currency", "og:price:currency"),
        "availability": ("product:availability",),
        "url": ("og:url",),
    }
    return {
        field: [value for key in keys for value in props.get(key, [])]
        for field, keys in mapping.items()
    }


def _offer(product: dict[str, Any]) -> dict[str, Any]:
    offers = product.get("offers")
    for offer in offers if isinstance(offers, list) else [offers]:
        if isinstance(offer, dict):
            return _properties(offer)
    return product


_LIST_PRICE = frozenset({"listprice", "regularprice", "srp", "strikethroughprice"})
_SALE_PRICE = frozenset({"saleprice", "invoiceprice"})


def _money(raw: Any, currency: Any, locale: str | None) -> tuple[Decimal | None, str | None]:
    amount, parsed_currency = _price({"price": raw, "priceCurrency": currency}, locale)
    code = parsed_currency or (
        currency.strip().upper() if isinstance(currency, str) and currency.strip() else None
    )
    if isinstance(code, str) and not (len(code) == 3 and code.isalpha()):
        code = None
    return amount, code


def _price_type(node: dict[str, Any]) -> str:
    raw = node.get("priceType", node.get("price_type"))
    text = ""
    if isinstance(raw, str):
        text = raw
    elif isinstance(raw, dict):
        text = str(raw.get("@id") or raw.get("name") or "")
    return text.rstrip("/").rsplit("/", 1)[-1].rsplit("#", 1)[-1].casefold()


def _spec_nodes(value: Any) -> list[dict[str, Any]]:
    nodes = value if isinstance(value, list) else [value]
    return [_properties(node) for node in nodes if isinstance(node, dict)]


def _shelf_from_offers(product: dict[str, Any], locale: str | None) -> tuple[Decimal | None, str | None, Decimal | None, bool]:
    """Current shelf price, its currency, the list price, and whether the current price is a promo.

    A sale price and a higher list price in the same currency are was/now. One price is the
    shelf price and is not a promo. Prices in different currencies are not compared.
    """
    current: tuple[Decimal, str | None] | None = None
    sale: tuple[Decimal, str | None] | None = None
    listed: tuple[Decimal, str | None] | None = None
    offers = product.get("offers")
    offer_nodes = offers if isinstance(offers, list) else [offers]
    for offer in offer_nodes:
        if not isinstance(offer, dict):
            continue
        props = _properties(offer)
        amount, currency = _money(props.get("price"), props.get("priceCurrency"), locale)
        if amount is not None and amount > 0:
            kind = _price_type(props)
            if kind in _SALE_PRICE and sale is None:
                sale = (amount, currency)
            elif kind in _LIST_PRICE and listed is None:
                listed = (amount, currency)
            elif current is None:
                current = (amount, currency)
        for spec in _spec_nodes(props.get("priceSpecification")):
            spec_amount, spec_currency = _money(spec.get("price"), spec.get("priceCurrency") or currency, locale)
            if spec_amount is None or spec_amount <= 0:
                continue
            kind = _price_type(spec)
            if kind in _SALE_PRICE and sale is None:
                sale = (spec_amount, spec_currency)
            elif kind in _LIST_PRICE and listed is None:
                listed = (spec_amount, spec_currency)
    now = sale or current
    if now is None and listed is not None:
        now = listed
        listed = None
    if now is None:
        return None, None, None, False
    was: Decimal | None = None
    promo = False
    if listed is not None and (listed[1] or "") == (now[1] or "") and listed[0] > now[0]:
        was = listed[0]
        promo = True
    return now[0], now[1], was, promo


def _price(offer: dict[str, Any], locale: str | None = None) -> tuple[Decimal | None, str | None]:
    raw = _first(offer, "price")
    currency = _first(offer, "priceCurrency")
    text = str(raw).strip() if raw is not None else ""
    if locale and _MACHINE_DECIMAL.fullmatch(text):
        return Decimal(text), currency.upper() if isinstance(currency, str) and currency else None
    if locale:
        # The tenant saved this tag for written prices. A parse failure is no price.
        from babel.core import UnknownLocaleError
        from babel.numbers import NumberFormatError, parse_decimal

        try:
            amount = parse_decimal(str(raw or ""), locale=locale)
        except (NumberFormatError, UnknownLocaleError, ValueError):
            amount = None
        if amount is not None and (not amount.is_finite() or amount < 0):
            amount = None
        return amount, currency.upper() if isinstance(currency, str) and currency else None
    parsed = Price.fromstring(raw or "")
    amount = parsed.amount
    if amount is not None and (not amount.is_finite() or amount < 0):
        amount = None
    # A symbol remains a symbol; never infer a tenant country or ISO currency.
    return amount, currency.upper() if currency else parsed.currency


def _additional_properties(product: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """PropertyValue pairs already on the product node. Names are not filtered or rewritten."""
    raw = product.get("additionalProperty")
    nodes = raw if isinstance(raw, list) else [raw]
    pairs: list[tuple[str, str]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        props = _properties(node)
        name = _first(props, "name")
        value = _first(props, "value")
        if name and value:
            pairs.append((name, value))
    return tuple(dict.fromkeys(pairs))


def _barcode_claims(raw: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    valid: list[str] = []
    invalid: list[str] = []
    for claim in raw:
        if normalize_gtin(claim) is not None:
            valid.append(claim)
        elif gtin_check_failure(claim):
            invalid.append(claim)
    return tuple(dict.fromkeys(valid)), tuple(dict.fromkeys(invalid))


def _url(value: str | None, fallback: str) -> str:
    try:
        target = urljoin(fallback, value) if value else fallback
        return target if urlsplit(target).scheme in {"http", "https"} else fallback
    except ValueError:
        return fallback


def page_facts_from_html(html: str, url: str = "", *, locale: str | None = None) -> PageFacts:
    """Return structured evidence from HTML and its fetched URL; no I/O or writes.

    Identity claims from multiple Product nodes are retained as evidence, never
    a catalogue decision. Descriptive/offer fields come from the first product;
    lower-priority syntaxes are used only when no product was found.
    """
    extracted = extruct.extract(
        _document(html or ""),
        base_url=url or None,
        syntaxes=["json-ld", "microdata", "opengraph"],
        errors="ignore",
    )
    products = _products(extracted.get("json-ld", []))
    if not products:
        products = _products(extracted.get("microdata", []))
    if not products:
        products = [_opengraph(extracted.get("opengraph", []))]
    product = products[0]
    offer = _offer(product)
    amount, currency, list_price, on_promo = _shelf_from_offers(product, locale)
    if amount is None:
        amount, currency = _price(offer, locale)
        list_price, on_promo = None, False
    raw_gtins = _values(products, *_GTIN_KEYS)
    barcode_gtins, invalid_gtins = _barcode_claims(raw_gtins)
    return PageFacts(
        gtin=raw_gtins,
        sku=_values(products, "sku"),
        mpn=_values(products, "mpn"),
        model=_values(products, "model"),
        brand=_first(product, "brand"),
        name=_first(product, "name"),
        price_amount=amount,
        price_currency=currency,
        list_price=list_price,
        on_promo=on_promo,
        availability=_first(offer, "availability"),
        url=_url(_first(product, "url"), url),
        barcode_gtins=barcode_gtins,
        flags=("invalid_gtin",) if invalid_gtins else (),
        additional_properties=_additional_properties(product),
    )


_SHOP_TYPES = frozenset({"Product", "Offer"})


def _type_leaf(kind: str) -> str:
    return kind.rstrip("/").rsplit("/", 1)[-1].rsplit("#", 1)[-1]


def shop_evidence_from_html(html: str, url: str = "", *, locale: str | None = None) -> dict[str, bool]:
    """Whether a fetched page is a shop page. Uses the same extruct parse as ``page_facts_from_html``.

    A schema.org Product or Offer counts. A price counts when that parse yields one. Untyped
    identity keys do not count as a Product.
    """
    extracted = extruct.extract(
        _document(html or ""),
        base_url=url or None,
        syntaxes=["json-ld", "microdata", "opengraph"],
        errors="ignore",
    )
    has_product_or_offer = False
    for syntax in ("json-ld", "microdata"):
        for node in _nodes(extracted.get(syntax) or []):
            types = tuple(_texts(node.get("@type", node.get("type"))))
            if any(_type_leaf(kind) in _SHOP_TYPES for kind in types):
                has_product_or_offer = True
                break
        if has_product_or_offer:
            break
    facts = page_facts_from_html(html, url, locale=locale)
    return {
        "checked": True,
        "has_product_or_offer": has_product_or_offer,
        "has_price": facts.price_amount is not None,
    }


_EMBEDDED_SCRIPT = re.compile(
    r"<script\b[^>]*\btype\s*=\s*[\"']application/json[\"'][^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_EMBEDDED_KEYS = {
    "gtin": "gtin",
    "gtin8": "gtin",
    "gtin12": "gtin",
    "gtin13": "gtin",
    "gtin14": "gtin",
    "ean": "gtin",
    "mpn": "mpn",
    "manufacturerpartnumber": "mpn",
    "model": "model",
}
MAX_EMBEDDED_BYTES = 2 * 1024 * 1024


def embedded_identity(html: str) -> dict[str, tuple[str, ...]]:
    """Identity keys in JSON data embedded in the page (script-built sites).

    Walks every ``<script type="application/json">`` block (this includes framework page
    data such as ``__NEXT_DATA__``) for the keys ``gtin*``, ``ean``, ``mpn``,
    ``manufacturerPartNumber`` and ``model``. Values are evidence only; several products'
    keys on one page make the linking decision ambiguous, never a guess.
    """
    found: dict[str, list[str]] = {"gtin": [], "mpn": [], "model": []}

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                kind = _EMBEDDED_KEYS.get(str(key).replace("_", "").lower())
                if kind and isinstance(child, (str, int)) and not isinstance(child, bool):
                    text = str(child).strip()
                    if text and len(text) <= 64:
                        found[kind].append(text)
                else:
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    for raw in _EMBEDDED_SCRIPT.findall(html or ""):
        if len(raw) > MAX_EMBEDDED_BYTES:
            continue
        try:
            walk(json.loads(raw))
        except ValueError:
            continue
    return {kind: tuple(dict.fromkeys(values)) for kind, values in found.items()}
