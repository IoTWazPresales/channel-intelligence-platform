"""Saved-config competitor scores. No database."""

from __future__ import annotations

import pytest
from app.services.competition.matching import (
    CompetitorCandidate,
    InternalProductProfile,
    score_competitor_candidate,
)
from app.services.competition.propose import (
    _candidate_profile,
    _internal_profile,
    _spec_tokens,
    products_for_tenant,
    propose_competitor_mappings,
)


def _saved_config() -> dict:
    return {
        "attributes": [
            {"key": "cpu_class", "weight": 0.5, "required": True, "match": "class"},
            {"key": "gpu_class", "weight": 0.2, "required": True, "match": "class"},
            {"key": "ram_gb", "weight": 0.0, "required": False, "match": "number_tolerance", "tolerance": 0},
            {"key": "storage_gb", "weight": 0.0, "required": False, "match": "number_tolerance", "tolerance": 0},
            {"key": "screen_inches", "weight": 0.0, "required": False, "match": "number_tolerance", "tolerance": 0.1},
            {
                "key": "price_band",
                "weight": 0.3,
                "required": True,
                "match": "band",
                "tolerance_pct": 15,
                "currency": "ZAR",
                "basis": "same_retailer_shelf",
            },
        ],
        "approval": {"auto_min": 0.9, "review_min": 0.7},
        "class_corrections": {},
    }


def test_unset_config_is_not_a_score():
    internal = InternalProductProfile(
        title="Acme Notebook 14 Pro",
        category="notebook",
        form_factor="clamshell",
        spec_tokens=["14", "intel", "16gb"],
        internal_price=1200.0,
    )
    other = CompetitorCandidate(
        title="Acme Notebook 14 Pro Rival",
        category="notebook",
        form_factor="clamshell",
        spec_tokens=["14", "intel", "16gb"],
        competitor_price=1180.0,
    )
    result = score_competitor_candidate(internal, other)
    assert result.score is None and result.decision is None
    assert result.flags == ("unscored",)
    assert result.score is not True


def test_saved_config_scores_classes_and_the_price_band():
    config = _saved_config()
    internal = InternalProductProfile(
        title="Notebook",
        category=None,
        form_factor=None,
        spec_tokens=[],
        internal_price=10000.0,
        price_currency="ZAR",
        attributes={"cpu_class": "Intel Core i7-1355U", "gpu_class": "RTX 4060 8G"},
    )
    same = CompetitorCandidate(
        title="Other notebook",
        category=None,
        form_factor=None,
        spec_tokens=[],
        competitor_price=11000.0,
        price_currency="ZAR",
        attributes={"cpu_class": "Core i7-1355U", "gpu_class": "RTX 4060 GDDR6"},
    )
    other_gpu = CompetitorCandidate(
        title="Other notebook",
        category=None,
        form_factor=None,
        spec_tokens=[],
        competitor_price=11000.0,
        price_currency="ZAR",
        attributes={"cpu_class": "Core i7-1355U", "gpu_class": "RTX 4060 Ti"},
    )
    matched = score_competitor_candidate(internal, same, config)
    split = score_competitor_candidate(internal, other_gpu, config)
    assert matched.score == 1.0 and matched.decision == "auto"
    assert matched.score is not True
    assert split.score == 0.8 and split.decision == "review"
    assert split.factors["gpu_class"] == 0.0
    outside = CompetitorCandidate(
        title="Other notebook",
        category=None,
        form_factor=None,
        spec_tokens=[],
        competitor_price=20000.0,
        price_currency="ZAR",
        attributes={"cpu_class": "Core i7-1355U", "gpu_class": "RTX 4060 Ti"},
    )
    wide = score_competitor_candidate(internal, outside, config)
    assert wide.factors["price_band"] == 0.0 and wide.factors["gpu_class"] == 0.0
    assert wide.score == 0.5 and wide.decision == "drop"


def test_a_missing_required_class_is_not_scored():
    internal = InternalProductProfile(
        title="Notebook",
        category=None,
        form_factor=None,
        spec_tokens=[],
        internal_price=10000.0,
        price_currency="ZAR",
        attributes={"gpu_class": "RTX 4060"},
    )
    candidate = CompetitorCandidate(
        title="Other",
        category=None,
        form_factor=None,
        spec_tokens=[],
        competitor_price=10000.0,
        price_currency="ZAR",
        attributes={"cpu_class": "Core i7-1355U", "gpu_class": "RTX 4060"},
    )
    result = score_competitor_candidate(internal, candidate, _saved_config())
    assert result.score is None and result.decision is None
    assert "spec_missing" in result.flags
    assert "unscored" in result.flags


def test_an_optional_gap_is_left_out_of_the_score():
    config = _saved_config()
    config["attributes"][2]["weight"] = 0.0
    internal = InternalProductProfile(
        title="Notebook",
        category=None,
        form_factor=None,
        spec_tokens=[],
        internal_price=10000.0,
        price_currency="ZAR",
        attributes={"cpu_class": "Core i7-1355U", "gpu_class": "RTX 4060"},
    )
    candidate = CompetitorCandidate(
        title="Other",
        category=None,
        form_factor=None,
        spec_tokens=[],
        competitor_price=10000.0,
        price_currency="ZAR",
        attributes={"cpu_class": "Core i7-1355U", "gpu_class": "RTX 4060"},
    )
    result = score_competitor_candidate(internal, candidate, config)
    assert result.score == 1.0
    assert "spec_missing" not in result.flags


def test_spec_tokens_flatten_lists_and_scalars():
    tokens = _spec_tokens({"ram": ["16gb", "ddr5"], "cpu": "intel"})
    assert "ram" in tokens and "16gb" in tokens and "intel" in tokens
    assert _spec_tokens(None) == []


def test_profile_helpers_keep_attribute_text():
    class P:
        name = "Internal One"
        sku = "INT-1"
        category = "notebook"
        form_factor = "clamshell"
        specs_json = {"ram_gb": "16", "cpu_class": "Core i7-1355U", "flag": True}

    class C:
        name = "Comp One"
        sku = "CMP-1"
        category = "notebook"
        specs_json = {"form_factor": "clamshell", "gpu_class": "RTX 4060 8G"}

    internal = _internal_profile(P())
    candidate = _candidate_profile(C())
    assert internal.attributes == {"ram_gb": "16", "cpu_class": "Core i7-1355U"}
    assert candidate.attributes["gpu_class"] == "RTX 4060 8G"
    assert candidate.form_factor == "clamshell"


class _UnusedDb:
    async def execute(self, *_args, **_kwargs):
        raise AssertionError("unset config must not query")


@pytest.mark.anyio
async def test_retired_propose_does_not_query_or_insert():
    result = await propose_competitor_mappings(_UnusedDb(), min_score=0.4)
    assert result["created"] == 0 and result["state"] == "retired"
    assert result["requested_min_score"] == 0.4
    again = await propose_competitor_mappings(
        _UnusedDb(),
        config={"approval": {"review_min": 0.7, "auto_min": 0.9}},
        tenant_id="tenant-a",
    )
    assert again["created"] == 0 and again["state"] == "retired"


def test_propose_reads_only_the_callers_tenant():
    from sqlalchemy.dialects import postgresql

    sql = str(
        products_for_tenant("tenant-a").compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "tenant-a" in sql
