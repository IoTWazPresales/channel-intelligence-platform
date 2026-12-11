"""Exact identifier keys for the product resolution standard (Warren 2026-12-07 / 2026-12-10).

One key shape on both sides, the row and the catalogue: lower-case, trimmed, Excel's ".0" stripped
(``_product_token_key``), then dashes, spaces, underscores and slashes removed. Matching on them
is still exact: no fuzzy or substring comparison anywhere.

Two fallbacks exist only for a key that missed:
- ``peeled_key``: one final segment after the last "-" or "_" taken off. No trailer vocabulary;
  the caller accepts the base only when it names exactly one product on a full-code field.
- ``embedded_model_keys``: model codes found inside longer text (DSI extractor, hyphen optional).

``_product_token_key`` and the Product Master index maps are unchanged; DSI and shipments keep them.
"""

from __future__ import annotations

import re

from app.services.imports.distributor_sales_inventory import _product_token_key
from app.services.imports.dsi_product_token_identity import extract_derived_sales_model_codes

_SEPARATORS = re.compile(r"[-\s_/]+")

# GS1 restricted-circulation numbers (Warren 2026-12-11, D-068 addendum): a retailer's in-store or
# variable-measure code, not a product barcode. EAN-13 prefixes 020-029, 040-049 and 200-299, and
# the 12-digit UPC-A equivalents (number system 2 and 4).
_RESTRICTED_EAN13 = re.compile(r"^(?:0[24]\d|2\d\d)\d{10}$")
_RESTRICTED_UPC12 = re.compile(r"^[24]\d{11}$")


def is_restricted_circulation_barcode(raw: str | None) -> bool:
    """True for a GS1 restricted-circulation number: it counts as no barcode.

    Such a code abstains from matching, is never stored as an alias, and does not set off the
    barcode-missing-from-catalogue rule.
    """
    if raw is None:
        return False
    text = str(raw).strip()
    if text.endswith(".0"):
        text = text[:-2]
    digits = _SEPARATORS.sub("", text)
    return bool(_RESTRICTED_EAN13.match(digits) or _RESTRICTED_UPC12.match(digits))


def exact_key(raw: str | None) -> str:
    """The identifier with case, outer space, Excel ".0" and separators normalised away."""
    return _SEPARATORS.sub("", _product_token_key(raw))


def peeled_key(raw: str | None) -> tuple[str, str] | None:
    """``(base key, ending)`` with the final "-" or "_" segment taken off, or None.

    One segment only, and only when both the base and the ending are non-empty.
    """
    token = _product_token_key(raw)
    cut = max(token.rfind("-"), token.rfind("_"))
    if cut <= 0:
        return None
    base, ending = exact_key(token[:cut]), token[cut + 1 :].strip()
    if not base or not ending:
        return None
    return base, ending


def embedded_model_keys(raw: str | None) -> tuple[str, ...]:
    """Exact keys of model codes written inside longer text, hyphen optional (in text order).

    Only text of several words counts as longer text. A single token is matched whole or peeled
    once (``peeled_key``); extracting from it would peel more than one segment.
    """
    if raw is None or len(str(raw).split()) < 2:
        return ()
    seen: set[str] = set()
    out: list[str] = []
    for code in extract_derived_sales_model_codes(raw, dash_optional=True):
        key = exact_key(code)
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return tuple(out)
