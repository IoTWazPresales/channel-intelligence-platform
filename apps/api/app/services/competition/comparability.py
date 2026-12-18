"""Comparability setting and generic class ids.

A tenant has no comparability config until a steward saves one. This module does not
store weights, brand lists, or a map of CPU or GPU tokens.
"""

from __future__ import annotations

import math
import re
from decimal import Decimal
from typing import Any, Mapping

# The six attributes a saved config must name. Weights and required flags are the steward's.
ATTRIBUTE_MATCH = {
    "cpu_class": "class",
    "gpu_class": "class",
    "ram_gb": "number_tolerance",
    "storage_gb": "number_tolerance",
    "screen_inches": "number_tolerance",
    "price_band": "band",
}

_CLASS_ID = re.compile(r"^[a-z0-9]+(?:[-:][a-z0-9]+)*$")
_TOKEN = re.compile(r"[a-z0-9]+")
# Joined size, including the GB abbreviation "g" that parse_quantity already accepts.
_SIZE = re.compile(r"^\d+(?:g|gb|mb|tb)$")
# "in" is not here: it is also the English word, and must not delete the model number.
_UNIT_WORD = re.compile(r"^(?:gb|mb|tb|inch|inches)$")
# Letters then a short generation: gddr6, ddr5, lpddr5x, hbm2e. Not a model number.
_MEMORY_TYPE = re.compile(r"^[a-z]{3,}\d{1,2}[a-z]*$")
_QUANTITY = re.compile(
    r"^(?P<num>\d+(?:\.\d+)?)(?:-|\s)*(?P<unit>gb|g|inch|inches|in|\")?$",
    re.IGNORECASE,
)
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_ALLOWED = {
    "attributes",
    "approval",
    "class_corrections",
    "excluded_brand_names",
    "competitor_brand_names",
    "sites",
    "category_labels",
}
_MAX_CORRECTIONS = 500
_MAX_EXCLUSIONS = 200


def normalise_class(raw: str | None, corrections: Mapping[str, str] | None = None) -> str | None:
    """Class id from the model span of a spec string.

    Spec noise is left out wherever it sits, by one rule and no name list. A memory
    size is joined ("8GB", "8G") or a number beside gb, mb, tb, inch, or inches.
    A bare memory amount is a power of two, or three times a power of two, from 4
    or 12 through 8192, so "RAM 16" is an amount and "4060" is not. A memory-type
    word is letters then a short generation number. The unit word "in" is removed
    and does not remove the number before it. A lone "g" removes only a memory
    amount or a one- or two-digit number. The span then starts at the first
    remaining token that contains a digit and keeps any tokens after it, so a
    letter suffix such as Ti stays and is a different id. Hyphens and spaces split
    the same way. A correction keyed by the case-folded text wins. A string with
    no model number, or only an amount, is not a class.
    """
    if raw is None:
        return None
    text = " ".join(str(raw).split())
    if not text:
        return None
    folded = text.casefold()
    if corrections and corrections.get(folded):
        return corrections[folded]
    # Hyphen and space are the same split, so "i5-1235U" and "i5 1235U" share an id.
    tokens = _without_memory_sizes(_TOKEN.findall(folded.replace("-", " ")))
    if not any(any(c.isdigit() for c in token) for token in tokens):
        return None
    start = next(i for i, token in enumerate(tokens) if any(c.isdigit() for c in token))
    span = tokens[start:]
    # "16" alone is an amount, not a class. "RTX 4060" stays a class: the model span
    # can be digits when the words in front of it name the part.
    if not any(any(c.isalpha() for c in token) for token in tokens):
        return None
    return "-".join(span)


def _memory_quantity(token: str) -> bool:
    """A bare memory amount: 2^n (n >= 2) or 3 * 2^n (n >= 2), from 4 through 8192.

    16, 24 and 128 are amounts. 3, 5, 7 and 9 are series numbers. 4060 is a model
    number. The test is the number, not a stored list of sizes.
    """
    if not token.isdigit() or len(token) > 4:
        return False
    value = int(token)
    if value < 4 or value > 8192:
        return False
    if value & (value - 1) == 0:
        return True
    if value % 3 != 0:
        return False
    third = value // 3
    return third >= 4 and third & (third - 1) == 0


def _g_takes_previous(token: str) -> bool:
    """A lone g means GB on a memory amount or a short number, not on a model number."""
    if _memory_quantity(token):
        return True
    if not token.isdigit() or len(token) > 2:
        return False
    return int(token) > 0


def _without_memory_sizes(tokens: list[str]) -> list[str]:
    """Drop spec noise wherever it sits, and leave the model span."""
    drop: set[int] = set()
    for index, token in enumerate(tokens):
        if _SIZE.fullmatch(token) or _MEMORY_TYPE.fullmatch(token) or _memory_quantity(token):
            drop.add(index)
        elif token == "in":
            drop.add(index)
        elif token == "g":
            drop.add(index)
            previous = index - 1
            if previous >= 0 and _g_takes_previous(tokens[previous]):
                drop.add(previous)
        elif _UNIT_WORD.fullmatch(token):
            drop.add(index)
            previous = index - 1
            if previous >= 0 and tokens[previous].isdigit():
                drop.add(previous)
    return [token for index, token in enumerate(tokens) if index not in drop]


def parse_quantity(raw: str | None) -> float | None:
    """A bare number, or that number with a GB or inch unit.

    TB, MB, and cm are not converted. The caller flags them instead of storing a guess.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    match = _QUANTITY.fullmatch(text)
    if match is None:
        return None
    return float(match.group("num"))


def validate_comparability(value: Any) -> Any:
    """Accept one complete config, or clear the key. Reject anything else before SQL."""
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    if not isinstance(value, dict):
        raise ValueError("competition.comparability must be an object")
    extra = sorted(set(value) - _ALLOWED)
    if extra:
        raise ValueError("unknown comparability fields: " + ", ".join(extra))
    if "attributes" not in value or "approval" not in value:
        raise ValueError("attributes and approval are required")
    return {
        "attributes": _attributes(value["attributes"]),
        "approval": _approval(value["approval"]),
        "class_corrections": _corrections(value.get("class_corrections")),
        "excluded_brand_names": _excluded(value.get("excluded_brand_names")),
        "competitor_brand_names": _name_list(
            value.get("competitor_brand_names"), "competitor_brand_names", "competitor brand name"
        ),
        "sites": _sites(value.get("sites")),
        "category_labels": _category_labels(value.get("category_labels")),
    }


def _finite_number(value: Any, label: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    return Decimal(str(value))


def _weight(value: Any, label: str) -> Decimal:
    try:
        weight = _finite_number(value, f"{label} weight")
    except ValueError as exc:
        raise ValueError(f"{label} weight must be a number") from exc
    if weight < 0 or weight > 1:
        raise ValueError(f"{label} weight must be from 0 to 1")
    return weight


def _attributes(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ValueError("attributes must be a list")
    by_key: dict[str, dict[str, Any]] = {}
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("each attribute must be an object")
        key = item.get("key")
        if key not in ATTRIBUTE_MATCH:
            raise ValueError(f"unknown attribute: {key}")
        if key in by_key:
            raise ValueError(f"duplicate attribute: {key}")
        expected = ATTRIBUTE_MATCH[key]
        if item.get("match") != expected:
            raise ValueError(f"{key} match must be {expected}")
        if not isinstance(item.get("required"), bool):
            raise ValueError(f"{key} required must be true or false")
        allowed = {"key", "weight", "required", "match"}
        if expected == "number_tolerance":
            allowed.add("tolerance")
        elif expected == "band":
            allowed.update({"tolerance_pct", "currency", "basis"})
        unknown = sorted(set(item) - allowed)
        if unknown:
            raise ValueError(f"{key} has unknown fields: " + ", ".join(unknown))
        clean: dict[str, Any] = {
            "key": key,
            "weight": _weight(item.get("weight"), key),
            "required": item["required"],
            "match": expected,
        }
        if expected == "number_tolerance":
            tolerance = item.get("tolerance")
            try:
                tolerance_number = _finite_number(tolerance, f"{key} tolerance")
            except ValueError as exc:
                raise ValueError(f"{key} tolerance must be a number that is zero or more") from exc
            if tolerance_number < 0:
                raise ValueError(f"{key} tolerance must be a number that is zero or more")
            clean["tolerance"] = float(tolerance_number)
        elif expected == "band":
            pct = item.get("tolerance_pct")
            try:
                pct_number = _finite_number(pct, f"{key} tolerance_pct")
            except ValueError as exc:
                raise ValueError(f"{key} tolerance_pct must be greater than 0 and at most 100") from exc
            if pct_number <= 0 or pct_number > 100:
                raise ValueError(f"{key} tolerance_pct must be greater than 0 and at most 100")
            currency = item.get("currency")
            if not isinstance(currency, str) or _CURRENCY.fullmatch(currency.strip().upper()) is None:
                raise ValueError(f"{key} currency must be a three-letter code")
            if item.get("basis") != "same_retailer_shelf":
                raise ValueError(f"{key} basis must be same_retailer_shelf")
            clean["tolerance_pct"] = float(pct_number)
            clean["currency"] = currency.strip().upper()
            clean["basis"] = "same_retailer_shelf"
        by_key[key] = clean
    missing = [key for key in ATTRIBUTE_MATCH if key not in by_key]
    if missing:
        raise ValueError("missing attributes: " + ", ".join(missing))
    total = sum((by_key[key]["weight"] for key in ATTRIBUTE_MATCH), Decimal(0))
    if total != 1:
        raise ValueError("attribute weights must sum to 1")
    ordered = [by_key[key] for key in ATTRIBUTE_MATCH]
    for item in ordered:
        item["weight"] = float(item["weight"])
    return ordered


def _approval(value: Any) -> dict[str, float]:
    if not isinstance(value, dict):
        raise ValueError("approval must be an object")
    extra = sorted(set(value) - {"auto_min", "review_min"})
    if extra:
        raise ValueError("unknown approval fields: " + ", ".join(extra))
    auto = _threshold(value.get("auto_min"), "auto_min")
    review = _threshold(value.get("review_min"), "review_min")
    if review > auto:
        raise ValueError("review_min cannot be above auto_min")
    return {"auto_min": float(auto), "review_min": float(review)}


def _threshold(value: Any, label: str) -> Decimal:
    try:
        number = _finite_number(value, label)
    except ValueError as exc:
        raise ValueError(f"{label} must be a number") from exc
    if number <= 0 or number > 1:
        raise ValueError(f"{label} must be greater than 0 and at most 1")
    return number


def _corrections(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("class_corrections must be an object")
    if len(value) > _MAX_CORRECTIONS:
        raise ValueError("class_corrections is too long")
    clean: dict[str, str] = {}
    for raw, class_id in value.items():
        if not isinstance(raw, str) or not isinstance(class_id, str):
            raise ValueError("class_corrections keys and values must be strings")
        key = " ".join(raw.split()).casefold()
        target = class_id.strip().casefold()
        if not key or _CLASS_ID.fullmatch(target) is None:
            raise ValueError("a class correction needs a spec string and a class id")
        clean[key] = target
    return clean


def _excluded(value: Any) -> list[str]:
    return _name_list(value, "excluded_brand_names", "excluded brand name")


def _name_list(value: Any, label: str, entry: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    if len(value) > _MAX_EXCLUSIONS:
        raise ValueError(f"{label} is too long")
    seen: set[str] = set()
    clean: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"an {entry} must be a non-empty string")
        name = " ".join(item.split())
        marker = name.casefold()
        if marker in seen:
            continue
        seen.add(marker)
        clean.append(name)
    return clean


def _sites(value: Any) -> list[str]:
    """Host names only. An empty list is saved, and preview then refuses to fetch."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("sites must be a list")
    if len(value) > _MAX_EXCLUSIONS:
        raise ValueError("sites is too long")
    seen: set[str] = set()
    clean: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("a site must be a host name")
        host = item.strip().casefold().rstrip(".")
        if (
            "://" in host
            or "/" in host
            or " " in host
            or "@" in host
            or host.startswith(".")
            or "." not in host
        ):
            raise ValueError("a site must be a host name")
        if host in seen:
            continue
        seen.add(host)
        clean.append(host)
    return clean


def _category_labels(value: Any) -> list[str]:
    """Exact catalogue category strings. Matching is not case-folded."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("category_labels must be a list")
    if len(value) > _MAX_EXCLUSIONS:
        raise ValueError("category_labels is too long")
    seen: set[str] = set()
    clean: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("a category label must be a non-empty string")
        label = " ".join(item.split())
        if label in seen:
            continue
        seen.add(label)
        clean.append(label)
    return clean
