"""The product of one distributor code, without a database.

Distributor sales left its own matcher on 30 Dec 2026 (D-068, BACKLOG-302). The cases are the ones of
the old matcher; where the one matcher has another rule the expected result changed, with the reason.
"""

from __future__ import annotations

from datetime import date

from app.services.imports.distributor_sales_inventory import (
    ProductResolutionIndex,
    ProductResolutionProductRow,
    _load_product_resolution_index,
    _product_eligible_for_dsi_auto,
)
from app.services.imports.dsi_product_match import product_for_code


def _match(raw, idx, day=None):
    found = product_for_code(idx, raw, day)
    return found.product_id, found.error, found.tag, found.evidence


def _p(
    id_: int,
    *,
    sku: str = "SKU",
    part_number: str | None = None,
    sales_model_name: str | None = None,
    is_active: bool = True,
    lifecycle_status: str | None = None,
    launch_date: date | None = None,
    retired_date: date | None = None,
) -> ProductResolutionProductRow:
    return ProductResolutionProductRow(
        id=id_,
        sku=sku,
        part_number=part_number,
        sales_model_name=sales_model_name,
        model_name=None,
        marketing_name=None,
        ean=None,
        upc=None,
        is_active=is_active,
        lifecycle_status=lifecycle_status,
        launch_date=launch_date,
        retired_date=retired_date,
    )


def _idx(
    *,
    sku_to_id: dict[str, int] | None = None,
    part_number_to_ids: dict[str, tuple[int, ...]] | None = None,
    sales_model_name_to_ids: dict[str, tuple[int, ...]] | None = None,
    model_name_to_ids: dict[str, tuple[int, ...]] | None = None,
    marketing_name_to_ids: dict[str, tuple[int, ...]] | None = None,
    ean_to_ids: dict[str, tuple[int, ...]] | None = None,
    upc_to_ids: dict[str, tuple[int, ...]] | None = None,
    alias_value_to_ids: dict[str, tuple[int, ...]] | None = None,
    steward_alias_by_key: dict[str, int] | None = None,
    products_by_id: dict[int, ProductResolutionProductRow] | None = None,
) -> ProductResolutionIndex:
    sku_to_id = sku_to_id or {}
    part_number_to_ids = part_number_to_ids or {}
    sales_model_name_to_ids = sales_model_name_to_ids or {}
    model_name_to_ids = model_name_to_ids or {}
    marketing_name_to_ids = marketing_name_to_ids or {}
    ean_to_ids = ean_to_ids or {}
    upc_to_ids = upc_to_ids or {}
    alias_value_to_ids = alias_value_to_ids or {}
    steward_alias_by_key = dict(steward_alias_by_key or {})
    if products_by_id is None:
        ids: set[int] = set()
        for v in sku_to_id.values():
            ids.add(int(v))
        for m in (
            part_number_to_ids,
            sales_model_name_to_ids,
            model_name_to_ids,
            marketing_name_to_ids,
            ean_to_ids,
            upc_to_ids,
            alias_value_to_ids,
        ):
            for t in m.values():
                ids.update(int(x) for x in t)
        ids.update(int(x) for x in steward_alias_by_key.values())
        products_by_id = {i: _p(i, sku=f"SKU-{i}") for i in ids}
    return ProductResolutionIndex(
        sku_to_id=sku_to_id,
        part_number_to_ids=part_number_to_ids,
        sales_model_name_to_ids=sales_model_name_to_ids,
        model_name_to_ids=model_name_to_ids,
        marketing_name_to_ids=marketing_name_to_ids,
        ean_to_ids=ean_to_ids,
        upc_to_ids=upc_to_ids,
        alias_value_to_ids=alias_value_to_ids,
        products_by_id=products_by_id,
        steward_alias_by_key=steward_alias_by_key,
    )


def test_a_code_that_is_the_sku_of_one_product_and_the_model_of_another_is_open() -> None:
    """D-068 step 2: a code is unique only when one product holds it across all fields. Before, the SKU won."""
    idx = _idx(
        sku_to_id={"x-1": 10},
        sales_model_name_to_ids={"x-1": (99,)},
        products_by_id={10: _p(10, sku="X-1"), 99: _p(99, sku="OTHER", sales_model_name="X-1")},
    )
    pid, err, tag, ev = _match("X-1", idx, None)
    assert (pid, err, tag) == (None, "ambiguous_product_match", None)
    assert set(ev.ambiguous_eligible["product_ids"]) == {10, 99}


def test_resolve_by_sales_model_when_no_sku_match() -> None:
    token = "e510ka-c42b1w"
    idx = _idx(
        sku_to_id={"other-sku": 1},
        sales_model_name_to_ids={token: (42,)},
        products_by_id={1: _p(1, sku="other-sku"), 42: _p(42, sku="INT-SKU", sales_model_name="E510KA-C42B1W")},
    )
    pid, err, tag, ev = _match("E510KA-C42B1W", idx, None)
    assert ev is None
    assert err is None and pid == 42 and tag == "product_resolved_sales_model_name"


def test_a_code_that_is_a_part_number_and_the_model_of_another_product_is_open() -> None:
    """As above: the part number wins over a model name in its own column, not over the same code."""
    key = "pn-777"
    idx = _idx(
        part_number_to_ids={key: (5,)},
        sales_model_name_to_ids={key: (6,)},
        products_by_id={
            5: _p(5, sku="A", part_number="PN-777"),
            6: _p(6, sku="B", sales_model_name="PN-777"),
        },
    )
    pid, err, tag, ev = _match("PN-777", idx, None)
    assert (pid, err, tag) == (None, "ambiguous_product_match", None)
    assert set(ev.ambiguous_eligible["product_ids"]) == {5, 6}


def test_ambiguous_two_active_same_tier() -> None:
    idx = _idx(
        sales_model_name_to_ids={"dup": (1, 2)},
        products_by_id={1: _p(1, sku="S1", sales_model_name="dup"), 2: _p(2, sku="S2", sales_model_name="dup")},
    )
    pid, err, tag, ev = _match("dup", idx, None)
    assert pid is None and err == "ambiguous_product_match" and tag is None
    assert ev is not None and ev.ambiguous_eligible is not None
    assert set(ev.ambiguous_eligible.get("product_ids", [])) == {1, 2}


def test_an_unapproved_alias_never_decides() -> None:
    """D-068 step 7: only a link a person approved binds. Before, any stored alias could."""
    idx = _idx(
        sku_to_id={"tok": 1},
        alias_value_to_ids={"tok": (10,), "other": (10,)},
        products_by_id={1: _p(1, sku="tok", is_active=False), 10: _p(10, sku="ALIAS-SKU", is_active=True)},
    )
    assert _match("tok", idx, None)[0] == 1  # its own SKU; retired is said, not refused
    assert _match("other", idx, None)[:2] == (None, "unresolved_product")


def test_an_unapproved_alias_does_not_choose_between_two_versions() -> None:
    idx = _idx(
        sales_model_name_to_ids={"tok": (1, 2)},
        alias_value_to_ids={"tok": (10,)},
        products_by_id={
            1: _p(1, sku="S1", sales_model_name="tok"),
            2: _p(2, sku="S2", sales_model_name="tok"),
            10: _p(10, sku="ALIAS", is_active=True),
        },
    )
    pid, err, _tag, ev = _match("tok", idx, None)
    assert (pid, err) == (None, "ambiguous_product_match")
    assert set(ev.ambiguous_eligible["product_ids"]) == {1, 2}


def test_steward_alias_resolves_inactive_target_and_wins_over_inactive_sku() -> None:
    idx = _idx(
        sku_to_id={"tok": 1},
        steward_alias_by_key={"tok": 99},
        products_by_id={
            1: _p(1, sku="tok", is_active=False),
            99: _p(99, sku="HIST", is_active=False),
        },
    )
    pid, err, tag, ev = _match("tok", idx, None)
    assert ev is None and err is None and pid == 99 and tag == "product_resolved_steward_alias"


def test_steward_alias_wins_over_ambiguous_sales_model() -> None:
    idx = _idx(
        sales_model_name_to_ids={"tok": (1, 2)},
        steward_alias_by_key={"tok": 10},
        products_by_id={
            1: _p(1, sku="S1", sales_model_name="tok"),
            2: _p(2, sku="S2", sales_model_name="tok"),
            10: _p(10, sku="PICKED", is_active=True),
        },
    )
    pid, err, tag, ev = _match("tok", idx, None)
    assert pid == 10 and tag == "product_resolved_steward_alias" and err is None


def test_active_wins_when_duplicate_sales_model_one_inactive() -> None:
    idx = _idx(
        sales_model_name_to_ids={"smx": (1, 2)},
        products_by_id={
            1: _p(1, sku="ACTIVE-SKU", sales_model_name="smx", is_active=True),
            2: _p(2, sku="OLD-SKU", sales_model_name="smx", is_active=False),
        },
    )
    pid, err, tag, ev = _match("smx", idx, None)
    assert ev is None and err is None and pid == 1 and tag == "product_resolved_catalogue_dates"


def test_two_retired_versions_stay_open_and_one_retired_product_matches() -> None:
    """D-068 step 6: the dates never reject a single match (it is said on the row). Before, retired gave nothing."""
    idx = _idx(
        sales_model_name_to_ids={"smx": (1, 2), "one": (3,)},
        products_by_id={
            1: _p(1, sku="A", sales_model_name="smx", is_active=False),
            2: _p(2, sku="B", sales_model_name="smx", lifecycle_status="retired"),
            3: _p(3, sku="C", sales_model_name="one", lifecycle_status="retired"),
        },
    )
    pid, err, tag, ev = _match("smx", idx, None)
    assert (pid, err, tag) == (None, "ambiguous_product_match", None)
    assert set(ev.ambiguous_eligible["product_ids"]) == {1, 2}
    assert product_for_code(idx, "one").product_id == 3
    assert product_for_code(idx, "one").outside_dates is True


def test_an_unapproved_alias_does_not_replace_two_retired_versions() -> None:
    idx = _idx(
        sales_model_name_to_ids={"tok": (1, 2)},
        alias_value_to_ids={"tok": (10,)},
        products_by_id={
            1: _p(1, sku="A", sales_model_name="tok", is_active=False),
            2: _p(2, sku="B", sales_model_name="tok", is_active=False),
            10: _p(10, sku="ALIAS-SKU", is_active=True),
        },
    )
    pid, err, _tag, ev = _match("tok", idx, None)
    assert (pid, err) == (None, "ambiguous_product_match")
    assert set(ev.ambiguous_eligible["product_ids"]) == {1, 2}


def test_two_unapproved_aliases_name_nothing() -> None:
    idx = _idx(
        alias_value_to_ids={"alias-dup": (7, 8)},
        products_by_id={7: _p(7, sku="S7"), 8: _p(8, sku="S8")},
    )
    assert _match("ALIAS-DUP", idx, None) == (None, "unresolved_product", None, None)


def test_unresolved_when_no_match() -> None:
    pid, err, tag, ev = _match("nope", _idx())
    assert pid is None and err == "unresolved_product" and tag is None
    assert ev is None


def test_missing_token() -> None:
    pid, err, tag, ev = _match("   ", _idx(sku_to_id={"a": 1}))
    assert pid is None and err == "missing_product_token"
    assert ev is None


def test_retired_before_evidence_date_ineligible() -> None:
    p = _p(1, sku="S", sales_model_name="smz", retired_date=date(2020, 1, 1))
    assert _product_eligible_for_dsi_auto(p, date(2021, 6, 1)) is False
    assert _product_eligible_for_dsi_auto(p, date(2019, 6, 1)) is True


def test_load_product_resolution_index_builds_maps() -> None:
    """Smoke: index builder maps ORM rows into lookup structures (session mocked)."""
    from app.services.imports import product_resolution_index_cache as cache_mod

    cache_mod.invalidate_product_resolution_index_cache()

    class _P:
        def __init__(self, id_: int, sku: str, sales_model_name: str | None = None):
            self.id = id_
            self.sku = sku
            self.part_number = None
            self.sales_model_name = sales_model_name
            self.model_name = None
            self.marketing_name = None
            self.ean = None
            self.upc = None
            self.is_active = True
            self.lifecycle_status = None
            self.launch_date = None
            self.retired_date = None

    class _A:
        def __init__(self, product_id: int, alias_value: str, confidence: str | None = None, alias_kind: str = "distributor_code"):
            self.product_id = product_id
            self.alias_value = alias_value
            self.confidence = confidence
            self.alias_kind = alias_kind

    class _Q:
        def __init__(self, items):
            self._items = items

        def all(self):
            return list(self._items)

    class _S:
        def __init__(self, products, aliases):
            self._products = products
            self._aliases = aliases
            self._call = 0

        def scalars(self, _stmt):
            self._call += 1
            if self._call == 1:
                return _Q(self._products)
            return _Q(self._aliases)

    products = [_P(1, "SKU-MAIN", sales_model_name="MODEL-X")]
    aliases = [_A(1, "DISTRO-CODE-Z"), _A(1, "STEWARD-TOK", confidence="steward_approved")]
    idx = _load_product_resolution_index(_S(products, aliases))  # type: ignore[arg-type]
    assert idx.sku_to_id["sku-main"] == 1
    assert idx.sales_model_name_to_ids["model-x"] == (1,)
    assert idx.alias_value_to_ids["distro-code-z"] == (1,)
    assert idx.steward_alias_by_key.get("steward-tok") == 1
    assert isinstance(idx.products_by_id[1], ProductResolutionProductRow)
    assert idx.products_by_id[1].sku == "SKU-MAIN"
