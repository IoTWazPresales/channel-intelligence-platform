"""Exact identifier keys for the product resolution standard (Warren 2026-12-07 / 2026-12-10).

One key shape on both sides, the row and the catalogue: lower-case, trimmed, Excel's ".0" stripped
(``_product_token_key``), then dashes, spaces, underscores and slashes removed. Matching on them
is still exact: no fuzzy or substring comparison anywhere.

Three fallbacks exist only for a key that missed:
- ``peeled_key``: one final segment after the last "-" or "_" taken off. No trailer vocabulary;
  the caller accepts the base only when it names exactly one product on a full-code field.
- ``embedded_codes``: catalogue codes written as a word of longer text, each word read by the same
  two rules. The catalogue says what a code is; there is no pattern of one brand's model names.
- ``peeled_name``: the same single ending off a name of several words.

``_product_token_key`` and the Product Master index maps are unchanged.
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

    One segment only, and only when both the base and the ending are non-empty. Only a single word:
    in longer text the last "-" may stand in the middle, with another code after it (``peeled_name``).
    """
    token = _product_token_key(raw)
    if len(token.split()) > 1:
        return None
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


#: Brackets, commas and the like around a word are not part of it.
_AROUND_A_WORD = re.compile(r"^[\W_]+|[\W_]+$")
#: A code inside text needs this many letters and digits, both kinds present: a short word or a
#: plain number in a description is no evidence of a product.
_MIN_EMBEDDED_LENGTH = 10


def _long_enough_for_a_code(key: str) -> bool:
    return len(key) >= _MIN_EMBEDDED_LENGTH and not key.isdigit() and not key.isalpha()


def peeled_name(raw: str | None, count: Callable[[str], int]) -> tuple[str, str, str] | None:
    """``(exact key, as written, ending)`` of a name of several words without its last "-" or "_" part.

    For names such as "KW100 KEYBOARD/GN/US/80-CM": all the words before the ending together must be
    one whole code of the catalogue. None when a word after the last "-" is a code itself: then it
    stood in the middle of the text. ``count`` as in ``embedded_codes``.
    """
    token = _product_token_key(raw)
    cut = max(token.rfind("-"), token.rfind("_"))
    if len(token.split()) < 2 or cut <= 0:
        return None
    written, ending = token[:cut].strip(), token[cut + 1 :].strip()
    key = exact_key(written)
    if not ending or not _long_enough_for_a_code(key) or not count(key):
        return None
    if any(count(exact_key(_AROUND_A_WORD.sub("", word))) for word in ending.split()):
        return None
    return key, written, ending


def embedded_codes(raw: str | None, count: Callable[[str], int]) -> tuple[tuple[str, str, str | None], ...]:
    """``(exact key, as written, ending taken off)`` of the codes inside longer text, in text order.

    Only text of several words counts as longer text. Each word is read as if it stood alone, so
    extra words give a code no more freedom: the whole word, or the word without one last part
    (``peeled_key``) when that names exactly one product. Never another part of a word.
    ``count`` says how many products the catalogue holds on a key as a whole code.
    """
    if raw is None or len(str(raw).split()) < 2:
        return ()
    out: dict[str, tuple[str, str | None]] = {}
    for part in str(raw).split():
        word = _product_token_key(_AROUND_A_WORD.sub("", part))
        key, written, ending = exact_key(word), word, None
        if not count(key):
            peeled = peeled_key(word)
            if peeled is None or count(peeled[0]) != 1:
                continue
            (key, ending), written = peeled, str(peeled_code(word))
        if not _long_enough_for_a_code(key):
            continue
        if key not in out or ending is None:
            out[key] = (written, ending)
    return tuple((key, written, ending) for key, (written, ending) in out.items())
