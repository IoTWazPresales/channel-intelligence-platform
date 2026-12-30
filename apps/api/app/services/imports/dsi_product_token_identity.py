"""Lookup keys of a distributor's product text for shipment evidence.

The product itself is decided by ``product_resolution_standard``; these keys only find the shipment
lines that carry the same code. ``ImportEntityMappingCandidate.normalized_key`` is unchanged.
"""

from __future__ import annotations

from app.services.imports.distributor_sales_inventory import _product_token_key
from app.services.imports.product_identifier_keys import (
    _long_enough_for_a_code,
    embedded_codes,
    exact_key,
    peeled_code,
)


def trailing_separator_bases(key: str) -> tuple[str, ...]:
    """One-level base after the final ``-`` or ``_`` trailer (tenant-agnostic).

    Evidence-gated callers try the full key first; these bases are only meaningful when
    the full key misses PM exact lookup. No recursion, no ASUS trailer vocabulary —
    catalogue presence of the base is what gates acceptance.
    """
    k = (key or "").strip().lower()
    if not k:
        return ()
    cut = max(k.rfind("-"), k.rfind("_"))
    if cut <= 0:
        return ()
    base = k[:cut]
    trailer = k[cut + 1 :]
    if not base or not trailer:
        return ()
    return (base,)


def product_identity_lookup_keys(raw: str | None) -> tuple[str, ...]:
    """Ordered unique keys: the whole text, the text without its last ``-``/``_`` part, and in longer
    text each word long enough to be a code, whole and without its last part.

    No list of endings and no pattern of a brand: a key means something only when a shipment line
    carries exactly that code.
    """
    full = _product_token_key(raw)
    if not full:
        return ()
    keys = [full, *trailing_separator_bases(full)]
    for _key, word, _ending in embedded_codes(raw, lambda _code: 1):
        keys.append(word)
        base = peeled_code(word)
        if base and _long_enough_for_a_code(exact_key(base)):
            keys.append(base)
    return tuple(dict.fromkeys(keys))
