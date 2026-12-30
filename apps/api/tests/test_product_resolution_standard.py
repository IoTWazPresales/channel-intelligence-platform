"""Tests for shared single-match product resolution tiers (INT-04, non-DSI)."""

from __future__ import annotations

from app.services.imports.distributor_sales_inventory import ProductResolutionIndex
from app.services.imports.product_resolution_standard import resolve_product_by_identifiers


def _idx(**kwargs) -> ProductResolutionIndex:
    base = dict(
        sku_to_id={},
        part_number_to_ids={},
        sales_model_name_to_ids={},
        model_name_to_ids={},
        marketing_name_to_ids={},
        ean_to_ids={},
        upc_to_ids={},
        alias_value_to_ids={},
        steward_alias_by_key={},
        products_by_id={},
    )
    base.update(kwargs)
    return ProductResolutionIndex(**base)


def _one(idx: ProductResolutionIndex, token: str) -> int | None:
    """The product of one code from a column that may hold any code."""
    return resolve_product_by_identifiers(idx, {"any_identifier": token}).product_id


def test_standard_order_sku_before_ean() -> None:
    """A code from a SKU or part number column is a SKU first, also when it is some barcode as well."""
    idx = _idx(sku_to_id={"abc": 1}, ean_to_ids={"abc": (2, 3)})
    assert resolve_product_by_identifiers(idx, {"part_number": "abc"}).product_id == 1


def test_standard_order_ean_before_sales_model() -> None:
    idx = _idx(ean_to_ids={"abc": (5,)}, sales_model_name_to_ids={"abc": (9, 10)})
    assert _one(idx, "abc") == 5


def test_standard_ambiguous_tier_returns_none() -> None:
    idx = _idx(ean_to_ids={"abc": (5, 6)})
    assert _one(idx, "abc") is None


def test_ean_excel_float_suffix_matches_clean_index_key() -> None:
    """PM often stores EAN as '4711….0'; importer tokens are clean digits."""
    from app.services.imports.distributor_sales_inventory import _product_token_key

    assert _product_token_key("4711636287296.0") == "4711636287296"
    assert _product_token_key("4711636287296") == "4711636287296"
    idx = _idx(ean_to_ids={_product_token_key("4711636287296.0"): (2972,)})
    assert _one(idx, "4711636287296") == 2972
    assert _one(idx, "4711636287296.0") == 2972


def test_unique_barcode_wins_with_a_disagreeing_model() -> None:
    idx = _idx(ean_to_ids={"barcode": (1,)}, sales_model_name_to_ids={"model": (2,)})
    match = resolve_product_by_identifiers(idx, {"barcode": "barcode", "sales_model": "model"})
    assert (match.product_id, match.tier) == (1, "barcode_override")
    assert [(o.slot, o.product_ids) for o in match.overridden_slots] == [("sales_model", (2,))]


def test_ambiguous_barcode_lets_the_other_identifiers_pick_among_its_products() -> None:
    """D-068 step 4: a running change. Identifiers outside the barcode's products are flagged."""
    idx = _idx(ean_to_ids={"barcode": (1,)}, upc_to_ids={"barcode": (2,)},
               sales_model_name_to_ids={"model": (2,), "unrelated": (3,)})
    for model, result, product_id in [(None, "resolved", 1), ("model", "conflict", None),
                                      ("unrelated", "resolved", 1)]:
        match = resolve_product_by_identifiers(
            idx, {"barcode": "barcode", "sales_model": model, "customer_code": "article"},
            customer_code_alias=lambda _: 1,
        )
        assert (match.result, match.product_id) == (result, product_id), model
    unrelated = resolve_product_by_identifiers(
        idx, {"barcode": "barcode", "sales_model": "unrelated", "customer_code": "article"},
        customer_code_alias=lambda _: 1,
    )
    assert [f["code"] for f in unrelated.flags] == ["identifier_disagrees_with_barcode"]


def test_unmatched_barcode_lets_agreeing_identifiers_resolve_a_product_without_a_barcode() -> None:
    """D-068 step 5: the barcode names nothing; model and article agree on a product that has no
    catalogue barcode, so it resolves and the barcode is flagged as missing in the catalogue."""
    idx = _idx(sales_model_name_to_ids={"model": (1,)})
    match = resolve_product_by_identifiers(
        idx, {"barcode": "unmatched", "sales_model": "model", "customer_code": "article"},
        customer_code_alias=lambda _: 1,
    )
    assert (match.product_id, match.result) == (1, "resolved")
    assert match.flags[0]["code"] == "barcode_missing_in_catalogue"
