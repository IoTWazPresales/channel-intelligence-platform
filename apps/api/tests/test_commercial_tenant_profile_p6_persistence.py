"""BACKLOG-096 (P6) — tenant profile file-persistence overrides (no DB)."""

from __future__ import annotations

import pytest

from app.services import commercial_tenant_profile as profile


@pytest.fixture(autouse=True)
def _isolate_tenant_profiles_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(profile, "_tenant_profiles_dir", lambda: tmp_path)
    yield


def test_open_book_defaults_and_roundtrip() -> None:
    assert profile.complete_open_book_report_types("acme") == (
        "acza_workbook_unship",
        "acza_workbook_shipped",
        "acza_workbook_bom_not_ready",
    )
    assert profile.open_book_report_date_rule("acme") == profile.OPEN_BOOK_REPORT_DATE_FILENAME
    saved = profile.save_tenant_profile_overrides(
        "acme",
        {
            "open_book": {
                "complete_report_types": ["acza_workbook_unship"],
                "report_date_rule": "filename_yyyymmdd",
            }
        },
    )
    assert saved["open_book"]["complete_report_types"] == ["acza_workbook_unship"]
    assert profile.complete_open_book_report_types("acme") == ("acza_workbook_unship",)
    with pytest.raises(ValueError, match="report_date_rule"):
        profile.save_tenant_profile_overrides(
            "acme",
            {
                "open_book": {
                    "complete_report_types": ["acza_workbook_unship"],
                    "report_date_rule": "upload_time",
                }
            },
        )


def test_load_overrides_missing_file_returns_empty() -> None:
    assert profile.load_tenant_profile_overrides("acme") == {}


def test_save_then_load_roundtrip() -> None:
    saved = profile.save_tenant_profile_overrides(
        "acme", {"constraint_axis": "support_pct", "over_budget_action": "warn"}
    )
    assert saved == {"constraint_axis": "support_pct", "over_budget_action": "warn"}
    loaded = profile.load_tenant_profile_overrides("acme")
    assert loaded == saved


def test_save_rejects_invalid_value() -> None:
    with pytest.raises(ValueError, match="constraint_axis"):
        profile.save_tenant_profile_overrides("acme", {"constraint_axis": "not_a_real_axis"})


def test_save_drops_unknown_keys_and_empty_values() -> None:
    saved = profile.save_tenant_profile_overrides(
        "acme",
        {"constraint_axis": "money", "not_a_real_key": "x", "over_budget_action": ""},
    )
    assert saved == {"constraint_axis": "money"}


def test_profile_snapshot_merges_overrides_over_defaults() -> None:
    baseline = profile.profile_snapshot("no-override-tenant")
    assert baseline["constraint_axis"] == profile.CONSTRAINT_AXIS
    assert baseline["overrides_present"] == []

    profile.save_tenant_profile_overrides("acme", {"pm_attribution_mode": "none"})
    snap = profile.profile_snapshot("acme")
    assert snap["pm_attribution_mode"] == "none"
    assert snap["constraint_axis"] == profile.CONSTRAINT_AXIS  # unset key falls back to default
    assert snap["overrides_present"] == ["pm_attribution_mode"]
    assert snap["tenant_id"] == "acme"


def test_tenant_id_sanitized_for_filesystem_safety() -> None:
    path = profile._tenant_profile_override_path("../../etc/passwd")
    assert path.name == "etcpasswd.json"
    assert ".." not in str(path)


def test_default_tenant_profile_snapshot_backward_compatible() -> None:
    # Existing call sites call profile_snapshot() with no args.
    snap = profile.profile_snapshot()
    assert snap["tenant_id"] == "default"
    assert snap["constraint_axis"] == profile.CONSTRAINT_AXIS
    assert snap["lineup_export_columns"][0]["field"] == "customer_code"
    assert snap["lineup_export_columns"][0]["header"] == "Customer Code"


def test_lineup_export_columns_roundtrip_and_reject_unknown_field() -> None:
    saved = profile.save_tenant_profile_overrides(
        "acme",
        {
            "lineup_export_columns": [
                {"field": "sku", "header": "Part"},
                {"field": "planned_qty", "header": "Volume"},
            ]
        },
    )
    assert saved["lineup_export_columns"][0] == {"field": "sku", "header": "Part"}
    loaded = profile.load_tenant_profile_overrides("acme")
    assert loaded["lineup_export_columns"][1]["header"] == "Volume"
    snap = profile.profile_snapshot("acme")
    assert snap["lineup_export_columns"][0]["header"] == "Part"
    with pytest.raises(ValueError, match="unknown"):
        profile.save_tenant_profile_overrides(
            "acme",
            {"lineup_export_columns": [{"field": "not_a_field", "header": "X"}]},
        )


def test_stock_gap_highlight_units_default_save_and_reject() -> None:
    """N-0110: the highlight is an editable setting in absolute units."""
    assert profile.stock_gap_highlight_units("acme") == profile.DEFAULT_STOCK_GAP_HIGHLIGHT_UNITS
    saved = profile.save_tenant_profile_overrides("acme", {"stock_gap_highlight_units": "12"})
    assert saved["stock_gap_highlight_units"] == 12.0
    assert profile.stock_gap_highlight_units("acme") == 12.0
    assert profile.profile_snapshot("acme")["stock_gap_highlight_units"] == 12.0
    # Another policy save keeps the threshold.
    profile.save_tenant_profile_overrides("acme", {"constraint_axis": "money"})
    assert profile.stock_gap_highlight_units("acme") == 12.0
    with pytest.raises(ValueError, match="stock_gap_highlight_units"):
        profile.save_tenant_profile_overrides("acme", {"stock_gap_highlight_units": "0"})
    with pytest.raises(ValueError, match="stock_gap_highlight_units"):
        profile.save_tenant_profile_overrides("acme", {"stock_gap_highlight_units": "ten"})


def test_soh_tolerance_pct_default_save_and_reject() -> None:
    assert profile.soh_tolerance_pct("acme") == profile.DEFAULT_SOH_TOLERANCE_PCT
    saved = profile.save_tenant_profile_overrides("acme", {"soh_tolerance_pct": "0.15"})
    assert saved["soh_tolerance_pct"] == 0.15
    assert profile.soh_tolerance_pct("acme") == 0.15
    assert profile.profile_snapshot("acme")["soh_tolerance_pct"] == 0.15
    # Percent-style values above 1 are stored as a fraction.
    saved = profile.save_tenant_profile_overrides("acme", {"soh_tolerance_pct": "12"})
    assert saved["soh_tolerance_pct"] == 0.12
    assert profile.soh_tolerance_pct("acme") == 0.12
    with pytest.raises(ValueError, match="soh_tolerance_pct"):
        profile.save_tenant_profile_overrides("acme", {"soh_tolerance_pct": "-1"})
    with pytest.raises(ValueError, match="soh_tolerance_pct"):
        profile.save_tenant_profile_overrides("acme", {"soh_tolerance_pct": "1"})
    with pytest.raises(ValueError, match="soh_tolerance_pct"):
        profile.save_tenant_profile_overrides("acme", {"soh_tolerance_pct": "ten"})


def test_shipping_method_pattern_roundtrip_and_refusal() -> None:
    from app.services.imports.shipment_voyage import split_shipping_method, tenant_shipping_method_pattern

    # No override: the default pattern reads the forwarder and hub.
    assert split_shipping_method("COSCOckg-WWP--", tenant_shipping_method_pattern("acme")) == ("COSCO", "ckg")
    saved = profile.save_tenant_profile_overrides("acme", {"shipping_method_pattern": r"^(?P<forwarder>[A-Z]+)(?P<hub>[a-z]{2})"})
    assert saved["shipping_method_pattern"].startswith("^(?P<forwarder>")
    assert split_shipping_method("COSCOckg-WWP--", tenant_shipping_method_pattern("acme")) == ("COSCO", "ck")
    with pytest.raises(ValueError, match="forwarder"):
        profile.save_tenant_profile_overrides("acme", {"shipping_method_pattern": r"^(?P<hub>[a-z]+)"})
    with pytest.raises(ValueError, match="valid pattern"):
        profile.save_tenant_profile_overrides("acme", {"shipping_method_pattern": "("})
    # A refused save keeps the stored pattern; clearing it brings the default back.
    assert profile.load_tenant_profile_overrides("acme")["shipping_method_pattern"].startswith("^(?P<forwarder>")
    profile.save_tenant_profile_overrides("acme", {"shipping_method_pattern": ""})
    assert "shipping_method_pattern" not in profile.load_tenant_profile_overrides("acme")
    assert split_shipping_method("COSCOckg-WWP--", tenant_shipping_method_pattern("acme")) == ("COSCO", "ckg")


def test_below_srp_tolerance_default_save_and_reject() -> None:
    # Warren 27 Nov: unset means not configured. There is no 1.0 fallback.
    assert profile.below_srp_tolerance("acme") is None
    assert profile.profile_snapshot("acme")["below_srp_tolerance"] is None
    saved = profile.save_tenant_profile_overrides("acme", {"below_srp_tolerance": "2.5"})
    assert saved["below_srp_tolerance"] == 2.5
    assert profile.below_srp_tolerance("acme") == 2.5
    assert profile.profile_snapshot("acme")["below_srp_tolerance"] == 2.5
    # Another policy save keeps it; zero (any amount below) is allowed.
    profile.save_tenant_profile_overrides("acme", {"constraint_axis": "money"})
    assert profile.below_srp_tolerance("acme") == 2.5
    assert profile.save_tenant_profile_overrides("acme", {"below_srp_tolerance": "0"})["below_srp_tolerance"] == 0.0
    with pytest.raises(ValueError, match="below_srp_tolerance"):
        profile.save_tenant_profile_overrides("acme", {"below_srp_tolerance": "-1"})
    with pytest.raises(ValueError, match="below_srp_tolerance"):
        profile.save_tenant_profile_overrides("acme", {"below_srp_tolerance": "ten"})


def test_locale_lists_round_trip_and_do_not_wipe_currency() -> None:
    profile.save_tenant_profile_overrides("acme", {"currency_code": "ZAR", "vat_rate_pct": "0.15"})
    saved = profile.save_tenant_profile_overrides(
        "acme",
        {
            "formatting_locale": "en-ZA",
            "monitored_currency_codes": ["USD", "usd", "EUR"],
            "monitored_timezones": ["Africa/Johannesburg", "Europe/London"],
        },
    )
    assert saved["currency_code"] == "ZAR"
    # Load reads vat_rate_pct through the generic text path, so a later save echoes that text.
    assert float(saved["vat_rate_pct"]) == 0.15
    assert saved["formatting_locale"] == "en-ZA"
    assert saved["monitored_currency_codes"] == ["USD", "EUR"]
    assert profile.monitored_timezones("acme") == ["Africa/Johannesburg", "Europe/London"]
    assert profile.profile_snapshot("acme")["formatting_locale_not_configured"] is False
    from app.api.v1.endpoints.auth import TenantCommercialProfileUpdate

    body = TenantCommercialProfileUpdate.model_validate(
        {
            "formatting_locale": "en-ZA",
            "monitored_currency_codes": ["USD"],
            "monitored_timezones": ["Africa/Johannesburg"],
            "below_srp_tolerance": 1.5,
        }
    )
    dumped = body.model_dump(exclude_unset=True)
    assert dumped["formatting_locale"] == "en-ZA"
    assert dumped["monitored_currency_codes"] == ["USD"]
    assert dumped["monitored_timezones"] == ["Africa/Johannesburg"]
    assert dumped["below_srp_tolerance"] == 1.5
    with pytest.raises(ValueError, match="formatting_locale"):
        profile.save_tenant_profile_overrides("acme", {"formatting_locale": "not a locale"})
    with pytest.raises(ValueError, match="formatting_locale"):
        profile.save_tenant_profile_overrides("acme", {"formatting_locale": "en-12"})
    with pytest.raises(ValueError, match="monitored_timezones"):
        profile.save_tenant_profile_overrides("acme", {"monitored_timezones": ["Not/AZone"]})


def test_planner_margin_floor_is_off_until_saved_and_can_be_cleared() -> None:
    assert profile.planner_margin_floor_pct("acme") is None
    profile.save_tenant_profile_overrides("acme", {"planner_margin_floor_pct": "0.05"})
    assert profile.planner_margin_floor_pct("acme") == 0.05
    for bad in ("0", "1", "five"):
        with pytest.raises(ValueError, match="planner_margin_floor_pct"):
            profile.save_tenant_profile_overrides("acme", {"planner_margin_floor_pct": bad})
    profile.save_tenant_profile_overrides("acme", {"planner_margin_floor_pct": ""})
    assert profile.planner_margin_floor_pct("acme") is None
