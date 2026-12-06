"""Catalogue-led CST matching, learned per customer (Warren 2026-12-04). No DB.

- the LONGEST separator-aligned Product Master identifier wins ("X515MA-C42G0W-3YR-SN" →
  "X515MA-C42G0W", not "X515MA"), the leftover is shown, and a prefix is never ready;
- a learned trailer makes a later token of the SAME customer ready only when stripping it leaves an
  exact unique catalogue match; another customer's identical token is not ready (not learned);
- twins: ranked by the existing twin logic with shipment windows; ready only when exactly one wins.
"""

from __future__ import annotations

from datetime import date

from app.services.imports.cst_candidate_suggestions import (
    PREFIX_SCORE,
    longest_catalogue_prefix,
    separator_positions,
    suggest_cst_product_token,
)
from app.services.imports.cst_mapping_candidates import classify_cst_candidate_plan_class
from app.services.imports.cst_sku_twin_disambiguate import InboundWindow, ProductLite, pick_sku_twin
from app.services.imports.distributor_sales_inventory import (
    ProductResolutionIndex,
    ProductResolutionProductRow,
)


def _row(
    pid: int,
    sku: str,
    *,
    part: str | None = None,
    model: str | None = None,
    lifecycle: str = "published",
) -> ProductResolutionProductRow:
    return ProductResolutionProductRow(
        id=pid,
        sku=sku,
        part_number=part,
        sales_model_name=model,
        model_name=None,
        marketing_name=None,
        ean=None,
        upc=None,
        is_active=True,
        lifecycle_status=lifecycle,
        launch_date=None,
        retired_date=None,
    )


def _index(rows: list[ProductResolutionProductRow]) -> ProductResolutionIndex:
    def multi(attr: str) -> dict[str, tuple[int, ...]]:
        out: dict[str, list[int]] = {}
        for r in rows:
            v = getattr(r, attr)
            if v:
                out.setdefault(v.lower(), []).append(r.id)
        return {k: tuple(v) for k, v in out.items()}

    return ProductResolutionIndex(
        sku_to_id={r.sku.lower(): r.id for r in rows},
        part_number_to_ids=multi("part_number"),
        sales_model_name_to_ids=multi("sales_model_name"),
        model_name_to_ids={},
        marketing_name_to_ids={},
        ean_to_ids={},
        upc_to_ids={},
        alias_value_to_ids={},
        products_by_id={r.id: r for r in rows},
        steward_alias_by_key={},
    )


# Real shapes: an ASUS sales model and a longer sales model that extends it.
CATALOGUE = _index(
    [
        _row(1, "90NB0TY1-M00010", part="90NB0TY1-M00010", model="X515MA"),
        _row(2, "90NB0TY1-M00020", part="90NB0TY1-M00020", model="X515MA-C42G0W"),
        _row(3, "90NX0601-M00340", part="90NX0601-M00340", model="BR1100CKA-GJ0380"),
    ]
)


def _plan(suggestions: list[dict]) -> tuple[str, bool]:
    return classify_cst_candidate_plan_class({"status": "needs_review", "suggestions": suggestions})


def test_separator_positions_are_only_non_alphanumeric_characters() -> None:
    assert separator_positions("x515ma-c42g0w-3yr-sn") == [17, 13, 6]
    assert separator_positions("4711081234567") == []


def test_longest_prefix_wins_and_leftover_is_kept() -> None:
    hit = longest_catalogue_prefix("x515ma-c42g0w-3yr-sn", CATALOGUE)
    assert hit is not None
    prefix, leftover, field_name, ids = hit
    assert (prefix, leftover, field_name, ids) == (
        "x515ma-c42g0w",
        "-3yr-sn",
        "sales_model_name",
        (2,),
    )


def test_prefix_is_a_suggestion_only_never_ready() -> None:
    out = suggest_cst_product_token("X515MA-C42G0W-3YR-SN", product_index=CATALOGUE)
    assert [s["dim_id"] for s in out] == [2]
    assert out[0]["reason"] == "catalogue_prefix:sales_model_name"
    assert out[0]["leftover"] == "-3yr-sn"
    assert out[0]["matched_identifier"] == "x515ma-c42g0w"
    assert out[0]["score"] == PREFIX_SCORE
    assert _plan(out) == ("needs_review", False)


def test_prefix_on_a_part_number_with_a_trailer() -> None:
    out = suggest_cst_product_token("90NX0601-M00340-DEMO", product_index=CATALOGUE)
    assert (
        out[0]["dim_id"] == 3
        and out[0]["leftover"] == "-demo"
        and out[0]["matched_field"] == "item_code"
    )


def test_a_prefix_must_end_at_a_separator() -> None:
    # "x515mab" starts with "x515ma" but not at a separator: no suggestion.
    assert suggest_cst_product_token("X515MAB-1", product_index=CATALOGUE) == []


def test_exact_tiers_still_come_first() -> None:
    out = suggest_cst_product_token("X515MA-C42G0W", product_index=CATALOGUE)
    assert out[0]["reason"] == "sales_model_name" and out[0]["dim_id"] == 2
    assert _plan(out) == ("ready_to_map", True)


def test_learned_trailer_makes_the_same_customers_token_ready() -> None:
    out = suggest_cst_product_token(
        "BR1100CKA-GJ0380-3YR-SN", product_index=CATALOGUE, learned_trailers=["-3yr-sn"]
    )
    assert [s["dim_id"] for s in out] == [3]
    assert out[0]["reason"] == "learned_trailer:sales_model_name"
    assert out[0]["leftover"] == "-3yr-sn"
    assert _plan(out) == ("ready_to_map", True)


def test_another_customers_identical_token_is_not_ready() -> None:
    # Customer B has learned nothing: the same token is only a prefix suggestion.
    out = suggest_cst_product_token(
        "BR1100CKA-GJ0380-3YR-SN", product_index=CATALOGUE, learned_trailers=[]
    )
    assert out[0]["reason"].startswith("catalogue_prefix")
    assert _plan(out) == ("needs_review", False)


def test_learned_trailer_needs_an_exact_match_after_stripping() -> None:
    # Stripping "-3yr-sn" leaves "x515ma-c42g0w-x", not in the catalogue: back to the prefix.
    out = suggest_cst_product_token(
        "X515MA-C42G0W-X-3YR-SN", product_index=CATALOGUE, learned_trailers=["-3yr-sn"]
    )
    assert out[0]["reason"].startswith("catalogue_prefix") and _plan(out)[1] is False


# ------------------------------------------------------------ twins separated by shipment dates

TWINS = _index(
    [
        _row(10, "90NB0XX1-M00110", model="UX3402ZA-KM020W", lifecycle="published"),
        _row(11, "90NB0XX1-M00111", model="UX3402ZA-KM020W", lifecycle="published"),
    ]
)
SURVIVORS = [
    ProductLite(10, "90NB0XX1-M00110", "published", True),
    ProductLite(11, "90NB0XX1-M00111", "published", True),
]


def _picker(windows: dict[int, InboundWindow], as_of: date):
    def pick(ids: list[int]):
        return pick_sku_twin(
            [s for s in SURVIVORS if s.product_id in ids],
            windows,
            as_of=as_of,
            shipping_scope="customer",
        )

    return pick


def test_twin_pair_separated_by_shipment_dates_is_ready() -> None:
    # 10 shipped to this customer from 2025-01; 11 first shipped 2026-06.
    # Rows from 2025-09: only 10 was in channel.
    windows = {
        10: InboundWindow(10, date(2025, 1, 10), date(2025, 12, 1), 40.0, "customer"),
        11: InboundWindow(11, date(2026, 6, 2), date(2026, 9, 1), 25.0, "customer"),
    }
    out = suggest_cst_product_token(
        "UX3402ZA-KM020W", product_index=TWINS, twin_picker=_picker(windows, date(2025, 9, 1))
    )
    assert [s["dim_id"] for s in out] == [10]
    assert out[0]["reason"] == "sales_model_name:twin_shipping_as_of"
    assert out[0]["twin_evidence"]["sku_twin_windows"]
    assert _plan(out) == ("ready_to_map", True)


def test_twins_the_shipments_cannot_separate_stay_suggestions_with_evidence() -> None:
    windows = {
        10: InboundWindow(10, date(2025, 1, 10), date(2025, 12, 1), 40.0, "customer"),
        11: InboundWindow(11, date(2025, 2, 2), date(2026, 1, 1), 25.0, "customer"),
    }
    out = suggest_cst_product_token(
        "UX3402ZA-KM020W", product_index=TWINS, twin_picker=_picker(windows, date(2025, 9, 1))
    )
    assert sorted(s["dim_id"] for s in out) == [10, 11]
    assert all(s["twin_evidence"]["sku_twin_flag"] for s in out)
    assert _plan(out) == ("needs_review", False)


def test_twin_prefix_is_never_ready_even_with_one_winner() -> None:
    windows = {
        10: InboundWindow(10, date(2025, 1, 10), date(2025, 12, 1), 40.0, "customer"),
        11: InboundWindow(11, date(2026, 6, 2), date(2026, 9, 1), 25.0, "customer"),
    }
    out = suggest_cst_product_token(
        "UX3402ZA-KM020W-3YR", product_index=TWINS, twin_picker=_picker(windows, date(2025, 9, 1))
    )
    assert [s["dim_id"] for s in out] == [10] and out[0]["leftover"] == "-3yr"
    assert _plan(out)[1] is False
