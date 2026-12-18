"""Competitor scores from the saved comparability config.

An unset config is not scored. There is no stand-in weight for a missing setting.
``eligible`` is not a score.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from app.services.competition.comparability import normalise_class, parse_quantity


@dataclass(frozen=True)
class InternalProductProfile:
    title: str
    category: str | None
    form_factor: str | None
    spec_tokens: list[str]
    internal_price: float | None
    attributes: Mapping[str, str] = field(default_factory=dict)
    price_currency: str | None = None


@dataclass(frozen=True)
class CompetitorCandidate:
    title: str
    category: str | None
    form_factor: str | None
    spec_tokens: list[str]
    competitor_price: float | None
    attributes: Mapping[str, str] = field(default_factory=dict)
    price_currency: str | None = None


@dataclass(frozen=True)
class CompetitorMatchResult:
    score: float | None
    explanation: str
    factors: dict
    flags: tuple[str, ...] = ()
    decision: str | None = None


def score_competitor_candidate(
    internal: InternalProductProfile,
    candidate: CompetitorCandidate,
    config: Mapping[str, Any] | None = None,
) -> CompetitorMatchResult:
    """Score one pair from the saved config.

    ``config`` is None when the tenant has not saved comparability. That pair is
    not scored. A required attribute that cannot be compared leaves the score
    empty. Optional gaps are left out of the weight, and the compared weights
    are scaled to 1. The decision is auto, review, or drop from the saved
    thresholds. It is never copied from a boolean.
    """
    if not config:
        return CompetitorMatchResult(
            score=None,
            explanation="Comparability is not saved, so this pair is not scored.",
            factors={"state": "unset"},
            flags=("unscored",),
            decision=None,
        )
    corrections = config.get("class_corrections") or {}
    factors: dict[str, Any] = {}
    flags: list[str] = []
    weighted: list[tuple[float, float]] = []
    required_gap = False
    for attribute in config.get("attributes") or []:
        key = str(attribute.get("key") or "")
        factor, flag = _factor(attribute, internal, candidate, corrections)
        if factor is None:
            # An optional gap is left out of the score. Only a required gap is named.
            if attribute.get("required"):
                required_gap = True
                if flag:
                    flags.append(flag)
            continue
        factors[key] = factor
        weighted.append((float(attribute.get("weight") or 0), factor))
    if required_gap or not weighted:
        if "unscored" not in flags:
            flags.append("unscored")
        reason = ", ".join(dict.fromkeys(flags))
        return CompetitorMatchResult(
            score=None,
            explanation=f"Not scored: {reason}.",
            factors=factors,
            flags=tuple(dict.fromkeys(flags)),
            decision=None,
        )
    total = sum(weight for weight, _factor_value in weighted)
    if total <= 0:
        return CompetitorMatchResult(
            score=None,
            explanation="Not scored: the compared attributes have no weight.",
            factors=factors,
            flags=("unscored",),
            decision=None,
        )
    score = round(sum(weight * value for weight, value in weighted) / total, 4)
    approval = config.get("approval") or {}
    auto_min = float(approval.get("auto_min"))
    review_min = float(approval.get("review_min"))
    if score >= auto_min:
        decision = "auto"
    elif score >= review_min:
        decision = "review"
    else:
        decision = "drop"
    named = ", ".join(f"{key} {value:.2f}" for key, value in factors.items())
    return CompetitorMatchResult(
        score=score,
        explanation=f"Comparability {named} → score {score:.3f} ({decision}).",
        factors=factors,
        flags=tuple(dict.fromkeys(flags)),
        decision=decision,
    )


def _factor(
    attribute: Mapping[str, Any],
    internal: InternalProductProfile,
    candidate: CompetitorCandidate,
    corrections: Mapping[str, str],
) -> tuple[float | None, str | None]:
    key = str(attribute.get("key") or "")
    match = attribute.get("match")
    if match == "class":
        ours = normalise_class(internal.attributes.get(key), corrections)
        theirs = normalise_class(candidate.attributes.get(key), corrections)
        if ours is None or theirs is None:
            return None, "spec_missing"
        return (1.0 if ours == theirs else 0.0), None
    if match == "number_tolerance":
        ours = parse_quantity(internal.attributes.get(key))
        theirs = parse_quantity(candidate.attributes.get(key))
        if ours is None or theirs is None:
            return None, "spec_missing"
        tolerance = float(attribute.get("tolerance") or 0)
        return (1.0 if abs(ours - theirs) <= tolerance else 0.0), None
    if match == "band":
        return _price_band(attribute, internal, candidate)
    return None, "spec_missing"


def _price_band(
    attribute: Mapping[str, Any],
    internal: InternalProductProfile,
    candidate: CompetitorCandidate,
) -> tuple[float | None, str | None]:
    """Same-retailer shelf prices in the saved currency, within the saved percent."""
    ours = internal.internal_price
    theirs = candidate.competitor_price
    currency = str(attribute.get("currency") or "")
    if (
        ours is None
        or theirs is None
        or ours <= 0
        or theirs <= 0
        or (internal.price_currency or "") != currency
        or (candidate.price_currency or "") != currency
    ):
        return None, "price_uncompared"
    limit = float(attribute.get("tolerance_pct") or 0) / 100
    return (1.0 if abs(ours - theirs) / ours <= limit else 0.0), None
