"""Customer sell-through flat parser (synthetic fixtures, no DB)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from app.services.imports.parsers.customer_sell_through_flat import (
    EXPECTED_COLUMNS_META_KEY,
    normalize_cst_expected_columns,
    parse_flat_report,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "customer_reports"

DEFAULT_EXPECTED = {
    "units_sold": {
        "aliases": ["units_sold", "qty_sold", "quantity_sold", "tw_sales", "tw sales", "sales", "units", "qty"],
        "required": True,
    },
    "raw_product_token": {
        "aliases": [
            "product_code",
            "sku",
            "item_code",
            "itemno",
            "article",
            "barcode",
            "supplier_code",
        ],
        "required": True,
    },
    "raw_location_token": {
        "aliases": ["site_code", "site_name", "store_code", "store_name", "site"],
        "required": False,
    },
    "raw_period_ref": {
        "aliases": ["week", "transaction_week", "period", "report_week", "week_no"],
        "required": False,
    },
    "unit_sell_price": {
        "aliases": ["sell_price", "unit_price", "price", "selling_price", "retail_price"],
        "required": False,
    },
    "unit_cost": {
        "aliases": ["cost", "unit_cost", "mac", "moving_avg_cost", "cost_price"],
        "required": False,
    },
    "reported_soh": {
        "aliases": [
            "soh",
            "stock_on_hand",
            "in_stock",
            "qty_available",
            "current_stock",
            "on_hand",
            "total_soh",
            "total_sellable_soh",
        ],
        "required": False,
    },
}


def _mapping_for_standard() -> dict:
    return {
        "SKU": "raw_product_token",
        "Site Code": "raw_location_token",
        "TW Sales": "units_sold",
        "Sell Price": "unit_sell_price",
        "SOH": "reported_soh",
        "Week": "raw_period_ref",
        EXPECTED_COLUMNS_META_KEY: DEFAULT_EXPECTED,
    }


def test_header_detected_row_1_standard_file() -> None:
    data = (FIXTURES / "flat_standard.xlsx").read_bytes()
    result = parse_flat_report(data, "flat_standard.xlsx", _mapping_for_standard(), 1)
    assert result.error is None
    assert len(result.rows) == 5


def test_header_detected_when_offset_row_4() -> None:
    data = (FIXTURES / "flat_offset_header.xlsx").read_bytes()
    mapping = {
        "Item Code": "raw_product_token",
        "Store Code": "raw_location_token",
        "Qty Sold": "units_sold",
        "Cost": "unit_cost",
        "Report Week": "raw_period_ref",
        EXPECTED_COLUMNS_META_KEY: DEFAULT_EXPECTED,
    }
    result = parse_flat_report(data, "flat_offset_header.xlsx", mapping, 2)
    assert result.error is None
    assert len(result.rows) == 4
    assert result.rows[0]["source_row_number"] == 5


def test_units_sold_mapped_from_alias() -> None:
    data = (FIXTURES / "flat_standard.xlsx").read_bytes()
    result = parse_flat_report(data, "flat_standard.xlsx", _mapping_for_standard(), 1)
    assert result.rows[0]["units_sold"] == 10.0


def test_period_extracted_from_date_column() -> None:
    data = (FIXTURES / "flat_standard.xlsx").read_bytes()
    result = parse_flat_report(data, "flat_standard.xlsx", _mapping_for_standard(), 1)
    assert result.period_start_date == date(2026, 5, 11)


def test_period_extracted_from_filename_date_range() -> None:
    data = (FIXTURES / "flat_filename_period.xlsx").read_bytes()
    mapping = {
        "Product Code": "raw_product_token",
        "Units": "units_sold",
        "MAC": "unit_cost",
        EXPECTED_COLUMNS_META_KEY: DEFAULT_EXPECTED,
    }
    result = parse_flat_report(
        data,
        "sellthrough_20260501_20260514.xlsx",
        mapping,
        3,
    )
    assert result.period_start_date == date(2026, 5, 1)


def test_period_extracted_from_week_number_in_filename() -> None:
    data = (FIXTURES / "flat_filename_period.xlsx").read_bytes()
    mapping = {
        "Product Code": "raw_product_token",
        "Units": "units_sold",
        EXPECTED_COLUMNS_META_KEY: DEFAULT_EXPECTED,
    }
    result = parse_flat_report(data, "report_week_18_summary.xlsx", mapping, 4)
    assert result.period_start_date == date.fromisocalendar(date.today().year, 18, 1)


def test_period_none_and_warning_when_not_found() -> None:
    data = (FIXTURES / "flat_filename_period.xlsx").read_bytes()
    mapping = {
        "Product Code": "raw_product_token",
        "Units": "units_sold",
        EXPECTED_COLUMNS_META_KEY: DEFAULT_EXPECTED,
    }
    result = parse_flat_report(data, "no_period_hints.xlsx", mapping, 5)
    assert result.period_start_date is None
    assert any("Period could not be extracted" in w for w in result.warnings)


def test_formula_artifact_stripped_from_product_token() -> None:
    data = (FIXTURES / "flat_formula_artifacts.xlsx").read_bytes()
    mapping = {
        "Article": "raw_product_token",
        "Qty": "units_sold",
        EXPECTED_COLUMNS_META_KEY: DEFAULT_EXPECTED,
    }
    result = parse_flat_report(data, "flat_formula_artifacts.xlsx", mapping, 6)
    assert result.error is None
    tokens = [r["raw_product_token"] for r in result.rows]
    assert "PROD-FORMULA" in tokens
    assert "ABC" in tokens


def test_row_skipped_when_units_sold_missing() -> None:
    import io

    import pandas as pd

    bio = io.BytesIO()
    df = pd.DataFrame(
        [
            ["SKU", "Qty"],
            ["A", None],
            ["B", 5],
        ]
    )
    df.to_excel(bio, index=False, header=False)
    mapping = {"SKU": "raw_product_token", "Qty": "units_sold", EXPECTED_COLUMNS_META_KEY: DEFAULT_EXPECTED}
    result = parse_flat_report(bio.getvalue(), "t.xlsx", mapping, 7)
    assert len(result.rows) == 1
    assert result.rows[0]["raw_product_token"] == "B"


def test_row_skipped_when_product_token_missing() -> None:
    import io

    import pandas as pd

    bio = io.BytesIO()
    df = pd.DataFrame([["SKU", "Qty"], [None, 5], ["X", 3]])
    df.to_excel(bio, index=False, header=False)
    mapping = {"SKU": "raw_product_token", "Qty": "units_sold", EXPECTED_COLUMNS_META_KEY: DEFAULT_EXPECTED}
    result = parse_flat_report(bio.getvalue(), "t.xlsx", mapping, 8)
    assert len(result.rows) == 1
    assert result.rows[0]["raw_product_token"] == "X"


def test_missing_units_sold_column_returns_error_not_exception() -> None:
    import io

    import pandas as pd

    bio = io.BytesIO()
    # Two recognizable headers for detection; no column maps to units_sold.
    pd.DataFrame([["SKU", "Site"], ["A", "S1"]]).to_excel(bio, index=False, header=False)
    mapping = {"SKU": "raw_product_token", EXPECTED_COLUMNS_META_KEY: DEFAULT_EXPECTED}
    result = parse_flat_report(bio.getvalue(), "t.xlsx", mapping, 9)
    assert result.error is not None
    assert "units_sold" in result.error


def test_all_output_rows_contain_required_keys() -> None:
    data = (FIXTURES / "flat_standard.xlsx").read_bytes()
    result = parse_flat_report(data, "flat_standard.xlsx", _mapping_for_standard(), 10)
    required = {
        "import_job_id",
        "source_row_number",
        "raw_row_payload",
        "raw_customer_token",
        "raw_location_token",
        "site_label",
        "raw_product_token",
        "raw_period_ref",
        "period_start_date",
        "period_type",
        "units_sold",
        "raw_mtd_units",
        "is_mtd_estimate",
        "unit_sell_price",
        # Warren 2026-12-04: the promo price the file gave (None when not mapped).
        "unit_promo_price",
        "unit_cost",
        "unit_mac",
        "reported_soh",
        "raw_article_token",
        "listing_external_id",
        "listing_marketplace",
        "resolution_status",
        # N-0111 (2026-10-19): each product identifier is stored apart.
        "raw_part_number_token",
        "raw_barcode_token",
        "raw_sales_model_token",
        # N-0110: grain and stock-side pipeline columns.
        "period_grain",
        "period_week",
        "period_year",
        "week_start_date",
        "in_transit_units",
        "on_order_units",
    }
    for row in result.rows:
        assert set(row.keys()) == required


def test_raw_mtd_units_none_and_is_mtd_estimate_false() -> None:
    data = (FIXTURES / "flat_standard.xlsx").read_bytes()
    result = parse_flat_report(data, "flat_standard.xlsx", _mapping_for_standard(), 11)
    for row in result.rows:
        assert row["raw_mtd_units"] is None
        assert row["is_mtd_estimate"] is False


def test_normalize_template_synonym_keys_to_canonical() -> None:
    normalized = normalize_cst_expected_columns(
        {
            "product_identifier": {"aliases": ["barcode", "sku"], "required": True},
            "period_ref": {"aliases": ["transaction_week"], "required": False},
            "units_sold": {"aliases": ["sales"], "required": True},
        }
    )
    assert "raw_product_token" in normalized
    assert "product_identifier" not in normalized
    assert "raw_period_ref" in normalized
    assert "barcode" in normalized["raw_product_token"]["aliases"]


def test_template_synonym_keys_detect_takealot_like_headers() -> None:
    """Production templates historically used product_identifier/period_ref — must still parse."""
    import io

    import pandas as pd

    bio = io.BytesIO()
    with pd.ExcelWriter(bio, engine="openpyxl") as writer:
        pd.DataFrame(
            [
                ["Barcode", "Transaction Week", "sales"],
                ["4711387767535", "2026-07-27", 2],
                ["4711636154963", "2026-07-27", 1],
            ]
        ).to_excel(writer, sheet_name="sales", index=False, header=False)
        pd.DataFrame(
            [
                ["Barcode", "Cost Price", "Selling Price Inc", "Qty Sellable"],
                ["4711387767535", 100.0, 199.0, 5],
                ["4711636154963", 50.0, 89.0, 3],
            ]
        ).to_excel(writer, sheet_name="soh", index=False, header=False)

    template_shaped = {
        "units_sold": {"aliases": ["sales", "units"], "required": True},
        "product_identifier": {"aliases": ["barcode", "sku"], "required": True},
        "period_ref": {"aliases": ["transaction_week", "week"], "required": False},
        "unit_cost": {"aliases": ["cost_price"], "required": False},
        "unit_sell_price": {"aliases": ["selling_price"], "required": False},
        "reported_soh": {"aliases": ["qty sellable"], "required": False},
    }
    mapping = {EXPECTED_COLUMNS_META_KEY: template_shaped}
    feed_profile = {
        "soh_sheet_names": ["soh", "SOH"],
        "soh_cost_columns": ["Cost Price"],
        "soh_sell_price_columns": ["Selling Price Inc"],
        "soh_qty_columns": ["Qty Sellable"],
        "soh_join_columns": ["barcode"],
    }
    result = parse_flat_report(
        bio.getvalue(),
        "ASUS WEEK 31.xlsx",
        mapping,
        12,
        feed_profile=feed_profile,
    )
    assert result.error is None, result.error
    assert len(result.rows) == 2
    by_tok = {r["raw_product_token"]: r for r in result.rows}
    assert by_tok["4711387767535"]["units_sold"] == 2.0
    assert by_tok["4711387767535"]["unit_cost"] == 100.0
    assert by_tok["4711387767535"]["unit_sell_price"] == 199.0
    assert by_tok["4711387767535"]["reported_soh"] == 5.0
    assert any("Companion SOH enriched" in w for w in result.warnings)


def test_parse_decimal_za_currency_strings() -> None:
    from app.services.imports.parsers.customer_sell_through_flat import _parse_decimal

    assert _parse_decimal("R  1 486.00") == 1486.0
    assert _parse_decimal("R1,999.00") == 1999.0
    assert _parse_decimal(336) == 336.0
