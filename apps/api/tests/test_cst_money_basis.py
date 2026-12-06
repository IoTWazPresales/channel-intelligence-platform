"""Money with the VAT basis in the name, and promo, for customer sell-through (Warren 2026-12-04).

The mapping step offers each money figure ex VAT and incl VAT. A job's mapping is split into the
basis-less fields the parser reads plus the basis each is on; ``finalize_cst_money`` then stores one
basis per row, converts or checks with the tenant rate only, and works out promo from the data.
Pure: parser + measures, no database.
"""

from __future__ import annotations

import pytest

from app.services.imports.parsers.customer_sell_through_flat import EXPECTED_COLUMNS_META_KEY, parse_flat_report
from app.services.imports.parsers.customer_sell_through_measures import (
    FLAG_VAT_BASIS_MISMATCH,
    FLAG_VAT_RATE_NOT_CONFIGURED,
    MONEY_AUDIT_KEY,
    carry_over_money_targets,
    finalize_cst_money,
    split_money_mapping,
)

BASE = {"PN": "raw_part_number_token", "Units": "units_sold", "SOH": "reported_soh", "Date": "raw_period_ref"}
RATE = 0.15


def _csv(header: list[str], rows: list[list]) -> bytes:
    return ("\n".join(",".join("" if c is None else str(c) for c in r) for r in [header, *rows]) + "\n").encode()


def _load(header: list[str], rows: list[list], mapping: dict[str, str], *, customer_basis: str, rate: float | None):
    parse_mapping, spec = split_money_mapping({**BASE, **mapping}, customer_basis)
    res = parse_flat_report(_csv(header, rows), "w.csv", {**parse_mapping, EXPECTED_COLUMNS_META_KEY: {}}, 1)
    assert res.error is None, res.error
    return [finalize_cst_money(r, money_spec=spec, vat_rate=rate) for r in res.rows]


def _audit(row) -> dict:
    return row["raw_row_payload"][MONEY_AUDIT_KEY]


H = ["PN", "Units", "SOH", "Date"]


def test_both_bases_mapped_and_agreeing_stores_one_and_checks_the_other() -> None:
    (row,) = _load(
        [*H, "Price ex", "Price inc"],
        [["X515MA", 2, 5, "2026-03-02", "100.00", "115.00"]],
        {"Price ex": "unit_sell_price_ex_vat", "Price inc": "unit_sell_price_inc_vat"},
        customer_basis="ex_vat",
        rate=RATE,
    )
    assert row["vat_basis"] == "ex_vat"
    assert row["unit_sell_price"] == 100.0
    assert _audit(row)["checks"]["unit_sell_price"]["status"] == "agrees"
    assert FLAG_VAT_BASIS_MISMATCH not in (_audit(row).get("flags") or [])


def test_both_bases_mapped_and_differing_flags_the_row() -> None:
    (row,) = _load(
        [*H, "Price ex", "Price inc"],
        [["X515MA", 2, 5, "2026-03-02", "100.00", "120.00"]],
        {"Price ex": "unit_sell_price_ex_vat", "Price inc": "unit_sell_price_inc_vat"},
        customer_basis="ex_vat",
        rate=RATE,
    )
    assert row["unit_sell_price"] == 100.0
    assert _audit(row)["checks"]["unit_sell_price"]["status"] == "differs"
    assert FLAG_VAT_BASIS_MISMATCH in _audit(row)["flags"]


def test_rounding_at_the_tenant_rate_is_not_a_difference() -> None:
    # 86.96 ex VAT is 100.004 incl VAT; the file rounds it to 100.00.
    (row,) = _load(
        [*H, "Price ex", "Price inc"],
        [["X515MA", 2, 5, "2026-03-02", "86.96", "100.00"]],
        {"Price ex": "unit_sell_price_ex_vat", "Price inc": "unit_sell_price_inc_vat"},
        customer_basis="inc_vat",
        rate=RATE,
    )
    assert row["vat_basis"] == "inc_vat" and row["unit_sell_price"] == 100.0
    assert _audit(row)["checks"]["unit_sell_price"]["status"] == "agrees"


def test_only_incl_vat_mapped_with_the_rate_set_derives_ex_vat() -> None:
    (row,) = _load(
        [*H, "Selling Price Inc"],
        [["X515MA", 2, 5, "2026-03-02", "115.00"]],
        {"Selling Price Inc": "unit_sell_price_inc_vat"},
        customer_basis="ex_vat",
        rate=RATE,
    )
    # One basis in the file: the row is stored on it (the customer's feed basis does not override).
    assert row["vat_basis"] == "inc_vat" and row["unit_sell_price"] == 115.0
    other = _audit(row)["other_basis"]
    assert other["basis"] == "ex_vat" and other["values"]["unit_sell_price"] == pytest.approx(100.0)
    assert not _audit(row).get("flags")


def test_rate_unset_flags_the_missing_basis_and_converts_nothing() -> None:
    (row,) = _load(
        [*H, "Selling Price Inc"],
        [["X515MA", 2, 5, "2026-03-02", "115.00"]],
        {"Selling Price Inc": "unit_sell_price_inc_vat"},
        customer_basis="ex_vat",
        rate=None,
    )
    assert row["vat_basis"] == "inc_vat" and row["unit_sell_price"] == 115.0
    assert FLAG_VAT_RATE_NOT_CONFIGURED in _audit(row)["flags"]
    assert "other_basis" not in _audit(row)


def test_rate_unset_with_mixed_bases_keeps_the_other_basis_out_of_the_columns() -> None:
    (row,) = _load(
        [*H, "Cost", "Price inc"],
        [["X515MA", 2, 5, "2026-03-02", "80.00", "115.00"]],
        {"Cost": "unit_cost_ex_vat", "Price inc": "unit_sell_price_inc_vat"},
        customer_basis="ex_vat",
        rate=None,
    )
    assert row["vat_basis"] == "ex_vat" and row["unit_cost"] == 80.0
    assert row["unit_sell_price"] is None  # never converted with a guessed rate
    assert _audit(row)["not_loaded"]["unit_sell_price"] == {"value": 115.0, "basis": "inc_vat"}
    assert FLAG_VAT_RATE_NOT_CONFIGURED in _audit(row)["flags"]


def test_mixed_bases_with_the_rate_convert_to_the_customer_basis() -> None:
    (row,) = _load(
        [*H, "Cost", "Price inc"],
        [["X515MA", 2, 5, "2026-03-02", "80.00", "115.00"]],
        {"Cost": "unit_cost_ex_vat", "Price inc": "unit_sell_price_inc_vat"},
        customer_basis="ex_vat",
        rate=RATE,
    )
    assert row["vat_basis"] == "ex_vat"
    assert row["unit_cost"] == 80.0 and row["unit_sell_price"] == pytest.approx(100.0)
    assert _audit(row)["converted"]["unit_sell_price"] == {"from": "inc_vat", "value": 115.0}


def test_promo_weeks_with_revenue_use_the_realised_price() -> None:
    rows = _load(
        [*H, "Price", "Revenue"],
        [
            ["X515MA", 10, 5, "2026-03-02", "100.00", "1000.00"],  # sold at the regular price
            ["X515MA", 10, 5, "2026-03-09", "100.00", "800.00"],  # sold at 80: promo week
        ],
        {"Price": "unit_sell_price_inc_vat", "Revenue": "total_sell_amount_inc_vat"},
        customer_basis="inc_vat",
        rate=RATE,
    )
    regular, promo = rows
    assert (regular["realised_unit_price"], regular["on_promo"]) == (100.0, False)
    assert (promo["realised_unit_price"], promo["on_promo"]) == (80.0, True)
    assert promo["unit_sell_price"] == 100.0  # the regular price stays the regular price


def test_promo_weeks_without_revenue_use_the_promo_price() -> None:
    rows = _load(
        [*H, "Price", "Promo"],
        [
            ["X515MA", 3, 5, "2026-03-02", "100.00", ""],
            ["X515MA", 3, 5, "2026-03-09", "100.00", "79.99"],
            ["X515MA", 3, 5, "2026-03-16", "100.00", "100.00"],
        ],
        {"Price": "unit_sell_price_inc_vat", "Promo": "unit_promo_price_inc_vat"},
        customer_basis="inc_vat",
        rate=RATE,
    )
    none_given, promo, same = rows
    assert none_given["on_promo"] is None and none_given["realised_unit_price"] is None
    assert (promo["unit_promo_price"], promo["on_promo"]) == (79.99, True)
    assert same["on_promo"] is False


def test_revenue_alone_gives_a_realised_price_but_no_promo_call() -> None:
    (row,) = _load(
        [*H, "Sales R TY"],
        [["X515MA", 4, 5, "2026-03-02", "400"]],
        {"Sales R TY": "total_sell_amount_inc_vat"},
        customer_basis="inc_vat",
        rate=RATE,
    )
    # The unit price is revenue / units (as before) and so is the realised price: no regular price
    # to compare against, so the data cannot tell whether it was a promo week.
    assert row["unit_sell_price"] == 100.0 and row["realised_unit_price"] == 100.0
    assert row["on_promo"] is None


@pytest.mark.parametrize("basis", ["ex_vat", "inc_vat"])
def test_carry_over_of_an_existing_layout_keeps_todays_behaviour(basis: str) -> None:
    saved = {"Article": "raw_article_token", "Sales R TY": "total_sell_amount", "COST": "unit_cost"}
    carried = carry_over_money_targets(saved, basis)
    assert carried == {
        "Article": "raw_article_token",
        "Sales R TY": f"total_sell_amount_{basis}",
        "COST": f"unit_cost_{basis}",
    }
    header = [*H, "Article", "Sales R TY", "COST"]
    data = [["X515MA", 4, 5, "2026-03-02", "A1", "460", "80"]]
    before = _load(header, data, saved, customer_basis=basis, rate=RATE)[0]
    after = _load(header, data, carried, customer_basis=basis, rate=RATE)[0]
    for key in ("vat_basis", "unit_sell_price", "unit_cost", "realised_unit_price", "on_promo", "units_sold"):
        assert before[key] == after[key], key
    assert after["vat_basis"] == basis
