"""Exact identifier keys for the product resolution standard (Warren 2026-12-07 / 2026-12-10).

One key shape on both sides, the row and the catalogue: lower-case, trimmed, Excel's ".0" stripped
(``_product_token_key``), then dashes, spaces, underscores and slashes removed. Matching on them
is still exact: no fuzzy or substring comparison anywhere.

Two fallbacks exist only for a key that missed:
- ``peeled_key``: one final segment after the last "-" or "_" taken off. No trailer vocabulary;
  the caller accepts the base only when it names exactly one product on a full-code field.
- ``embedded_codes``: whole catalogue codes written inside longer text. The catalogue says what a
  code is; there is no pattern of one brand's model names.

``_product_token_key`` and the Product Master index maps are unchanged; the distributor sales
matcher still reads them directly.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from app.services.imports.distributor_sales_inventory import _product_token_key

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


def peeled_code(raw: str | None) -> str | None:
    """The code of ``peeled_key`` as written (lower-case, separators kept), or None."""
    if peeled_key(raw) is None:
        return None
    token = _product_token_key(raw)
    return token[: max(token.rfind("-"), token.rfind("_"))]


_NOT_IN_A_CODE = re.compile(r"[^0-9a-z\-_/]+")
#: A code inside text needs this many letters and digits, both kinds present: a short word or a
#: plain number in a description is no evidence of a product.
_MIN_EMBEDDED_LENGTH = 10


def embedded_codes(raw: str | None, held: Callable[[str], bool]) -> tuple[tuple[str, str], ...]:
    """``(exact key, as written)`` of the whole codes inside longer text, in text order.

    Only text of several words counts as longer text. A single token is matched whole or peeled
    once (``peeled_key``); reading codes from it would peel more than one segment. ``held`` says
    whether the catalogue holds a key as a whole code. In each word the longest held run of
    segments wins, and a run inside it is not read again.
    """
    if raw is None or len(str(raw).split()) < 2:
        return ()
    out: dict[str, str] = {}
    for word in _NOT_IN_A_CODE.split(str(raw).lower()):
        if len(word) < _MIN_EMBEDDED_LENGTH:
            continue
        parts = [m.span() for m in re.finditer(r"[0-9a-z]+", word)]
        runs = [(parts[i][0], parts[j][1]) for i in range(len(parts)) for j in range(i, len(parts))]
        taken: list[tuple[int, int]] = []
        for start, end in sorted(runs, key=lambda r: r[0] - r[1]):
            code = word[start:end]
            key = exact_key(code)
            if len(key) < _MIN_EMBEDDED_LENGTH or key.isdigit() or key.isalpha():
                continue
            if any(start < b and a < end for a, b in taken) or not held(key):
                continue
            taken.append((start, end))
            out.setdefault(key, code)
    return tuple(out.items())
