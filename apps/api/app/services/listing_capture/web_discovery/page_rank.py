"""Which sitemap pages to open first when their links carry no code.

This only decides the ORDER pages are opened in, never what a page is: every opened page is matched
exactly (``matching``). Nothing here names a brand or a site. The words that mark a tenant's own
products come from the data:

- *own words*: words found in almost every product link already confirmed for this tenant on other
  sites, plus the brand printed on pages already matched on this site;
- *product words*: the model names and part numbers of the products the customer stocks.

A word is worth more when it is rare in this sitemap, so "laptop" weighs little and a model a lot.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urlsplit

from app.services.listing_capture.web_discovery.matching import ArticleCodeIndex, url_code_keys

_WORD = re.compile(r"[a-z0-9]+")
_MODEL_STEM = re.compile(r"^[a-z]{1,5}\d{3,}")
_MODEL_FIELDS = ("sales_model_name", "model_name", "part_number")
_NAME_FIELDS = ("marketing_name", "series_name")
# A word is the tenant's own when it is in at least this share of its known product links.
_OWN_SHARE = 0.6
_OWN_SHARE_ONE_SITE = 0.8
_OWN_MIN_LINKS = 5
# An "own" word that marks more than this share of a site's pages separates nothing there.
_MAX_OWN_SITE_SHARE = 0.5
_OWN_WEIGHT = 3.0
_CODE_SCORE = 1000.0


def url_words(url: str) -> set[str]:
    try:
        path = unquote(urlsplit(url).path or "")
    except ValueError:
        return set()
    return {word for word in _WORD.findall(path.lower()) if len(word) >= 2}


def own_words(links: Iterable[tuple[str, str]], brands: Iterable[str] = ()) -> set[str]:
    """Words marking the tenant's products. ``links`` is ``(site, url)`` of confirmed pages."""
    by_site: dict[str, list[set[str]]] = {}
    for site, url in links:
        words = {word for word in url_words(url) if word.isalpha() and len(word) >= 3}
        if len(words) >= 2:  # a link that is only a number describes nothing
            by_site.setdefault(site, []).append(words)
    groups = [pages for pages in by_site.values() if len(pages) >= _OWN_MIN_LINKS]
    shares: Counter[str] = Counter()
    for pages in groups:
        counts = Counter(word for words in pages for word in words)
        for word, count in counts.items():
            shares[word] += count / len(pages) / len(groups)
    needed = _OWN_SHARE if len(groups) > 1 else _OWN_SHARE_ONE_SITE
    found = {word for word, share in shares.items() if share >= needed}
    for brand in brands:
        found.update(word for word in _WORD.findall(str(brand).lower()) if len(word) >= 3)
    return found


def product_words(products: Iterable[Any]) -> set[str]:
    words: set[str] = set()
    for product in products:
        for name in _MODEL_FIELDS:
            for word in _WORD.findall(str(getattr(product, name, None) or "").lower()):
                if len(word) >= 4 and any(ch.isdigit() for ch in word):
                    words.add(word)
                    stem = _MODEL_STEM.match(word)
                    if stem:
                        words.add(stem.group(0))
        for name in _NAME_FIELDS:
            words.update(
                word
                for word in _WORD.findall(str(getattr(product, name, None) or "").lower())
                if len(word) >= 4
            )
    return words


@dataclass
class RankedPages:
    urls: list[str] = field(default_factory=list)
    own_words: list[str] = field(default_factory=list)
    considered: int = 0


def rank_pages(
    urls: Iterable[str],
    *,
    products: Iterable[Any],
    links: Iterable[tuple[str, str]] = (),
    brands: Iterable[str] = (),
    codes: ArticleCodeIndex | None = None,
) -> RankedPages:
    """Pages worth opening, best first. A page with no own word, model word or code is left out."""
    pages = list(dict.fromkeys(urls))
    if not pages:
        return RankedPages()
    words_of = {url: url_words(url) for url in pages}
    frequency = Counter(word for words in words_of.values() for word in words)
    total = len(pages)
    own = {
        word
        for word in own_words(links, brands)
        if frequency.get(word) and (total < 20 or frequency[word] / total <= _MAX_OWN_SITE_SHARE)
    }
    models = {word for word in product_words(products) if frequency.get(word)}

    def weight(word: str) -> float:
        return math.log((total + 1) / frequency[word]) + 0.1

    scored: list[tuple[float, int, str]] = []
    for position, url in enumerate(pages):
        words = words_of[url]
        has_code = codes is not None and any(codes.knows(key) for key in url_code_keys(url))
        # A range name alone ("gaming") is a category word. It ranks a page, it never adds one.
        if not has_code and not words & own and not any(
            ch.isdigit() for word in words & models for ch in word
        ):
            continue
        score = sum(weight(word) for word in words & models)
        score += _OWN_WEIGHT * max((weight(word) for word in words & own), default=0.0)
        score += _CODE_SCORE if has_code else 0.0
        scored.append((-score, position, url))
    scored.sort()
    return RankedPages(
        urls=[url for _score, _position, url in scored],
        own_words=sorted(own),
        considered=total,
    )
