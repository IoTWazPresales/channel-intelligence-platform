"""Commercial tenant profile — TENANT-VARIABLE commercial policy.

Some keys still have a module default until that key is saved on the tenant
profile. VAT (and VAT by country), the currency, the reporting timezone, the
profit-reservation margins, promotion types, channels and the stock-promote
type do not: unset means not configured. BACKLOG-096 (P6): per-tenant overrides persist as
JSON files under ``{local_storage_path}/tenant_profiles/{tenant_id}.json`` —
no migration, no new table. `profile_snapshot()` merges the file over the
module defaults for the keys that still have one.
"""

from __future__ import annotations

import functools
import json
import os
import re
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

# Q-001 — binding budget axis
ConstraintAxis = Literal["money", "support_pct", "dual", "none"]
OverBudgetAction = Literal["require_reapproval", "warn", "block"]

# Q-002 — where planned reservation comes from
ReservationSource = Literal["derived_from_profit", "explicit_column", "hybrid"]

# Q-009 — how PM attribution is resolved for volume bias
PmAttributionMode = Literal["business_line", "person_field", "none"]

# Which product identifier labels a line in reports and workspaces (display only).
# ``both`` renders SKU and sales model as two columns (N-0053); stored keys never change.
LineIdentifierPreference = Literal["sku", "sales_model", "both"]

# Current-tenant defaults (Warren 2026-08-01). Override later via onboarding.
CONSTRAINT_AXIS: ConstraintAxis = "money"
OVER_BUDGET_ACTION: OverBudgetAction = "require_reapproval"
RESERVATION_SOURCE: ReservationSource = "derived_from_profit"
PM_ATTRIBUTION_MODE: PmAttributionMode = "business_line"
LINE_IDENTIFIER_PREFERENCE: LineIdentifierPreference = "sku"


def _env_float(name: str) -> float | None:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        # Fall back to pydantic Settings (.env loaded there even when not in os.environ).
        try:
            from app.core.config import get_settings

            settings = get_settings()
            attr = name.lower()
            if hasattr(settings, attr):
                raw = getattr(settings, attr)
        except Exception:
            raw = None
    if raw is None or str(raw).strip() == "":
        return None
    try:
        val = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return val if val > 0 else None


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        try:
            from app.core.config import get_settings

            settings = get_settings()
            attr = name.lower()
            if hasattr(settings, attr):
                return bool(getattr(settings, attr))
        except Exception:
            return default
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


# Optional absolute money ceiling (USD). Env MONEY_CEILING_USD overrides.
# None = flag-only enforcement (needs_reapproval must already be True).
# Module-level values are initial; prefer profile_snapshot() / money_ceiling helpers for live env.
MONEY_CEILING_USD: float | None = _env_float("MONEY_CEILING_USD")

# Hard enforce on when reapproval gates ship (BACKLOG-095). Env HARD_ENFORCE_BUDGET.
HARD_ENFORCE_BUDGET: bool = _env_bool("HARD_ENFORCE_BUDGET", True)


def _env_int(name: str, default: int, *, lo: int = 1, hi: int = 16) -> int:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        try:
            from app.core.config import get_settings

            settings = get_settings()
            attr = name.lower()
            if hasattr(settings, attr):
                raw = getattr(settings, attr)
        except Exception:
            raw = None
    if raw is None or str(raw).strip() == "":
        return default
    try:
        val = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, val))


# A2-04 — trailing support-norms window (tenant config; default 4 quarters).
# Env SUPPORT_NORMS_TRAILING_QUARTERS overrides.
SUPPORT_NORMS_TRAILING_QUARTERS: int = _env_int("SUPPORT_NORMS_TRAILING_QUARTERS", 4)


def support_norms_trailing_quarters() -> int:
    """Live read of A2-04 window (env / settings may change after import)."""
    return _env_int("SUPPORT_NORMS_TRAILING_QUARTERS", SUPPORT_NORMS_TRAILING_QUARTERS)


def protected_lineup_case_ids() -> frozenset[int]:
    """Optional bulk-automation exception ids (env CIP_LINEUP_PROTECTED_CASE_IDS)."""
    from app.services.commercial_planner.lineup_case_bulk_protection import (
        protected_lineup_case_ids_from_config,
    )

    return protected_lineup_case_ids_from_config()


# BACKLOG-097 — WoC reconstruction cadence (file JSON; no extra migration).
ReportingCadence = Literal[
    "weekly_monday",
    "weekly_tuesday",
    "weekly_wednesday",
    "weekly_thursday",
    "weekly_friday",
    "weekly_saturday",
    "weekly_sunday",
    "daily",
]
DEFAULT_REPORTING_CADENCE: ReportingCadence = "weekly_monday"
DEFAULT_WOC_MIN_VELOCITY_DAYS = 90
WOC_MIN_VELOCITY_DAYS_LO = 28
WOC_MIN_VELOCITY_DAYS_HI = 90

# BACKLOG-096 (P6) — onboarding-editable subset. Everything else on this module
# (money ceiling, support-norms window, protected case ids) stays env-only.
# Lineup export sheet/column maps are also tenant-editable (Lane B) — never OEM-hardcoded law.
TENANT_PROFILE_OVERRIDE_KEYS: tuple[str, ...] = (
    "constraint_axis",
    "over_budget_action",
    "reservation_source",
    "pm_attribution_mode",
    "line_identifier_preference",
    "lineup_export_net_requirement_sheet",
    "lineup_export_draft_sheet",
    "lineup_export_columns",
    "semantic_overlay",
    "reporting_cadence",
    "woc_min_velocity_days",
    "stock_gap_highlight_units",
    "soh_tolerance_pct",
    "below_srp_tolerance",
    "planner_margin_floor_pct",
    "week_calendar",
    "business_calendar",
    "vat_rate_pct",
    # {"<ISO 3166 alpha-2>": rate}. A row that names its country takes that country's rate.
    "vat_rate_by_country",
    "sales_value_vat_basis",
    # ISO 4217 code of the tenant's local money (case amounts, settlement, payments).
    "currency_code",
    # IANA zone that dates "today", upload days and week starts.
    "reporting_timezone",
    # BCP 47 tag. Money grouping and currency symbols use this locale.
    "formatting_locale",
    # ISO 4217 codes kept beside the primary currency. Pricing still uses the primary.
    "monitored_currency_codes",
    # IANA zones kept beside the reporting time zone. Today still uses the reporting zone.
    "monitored_timezones",
    # {"customer_margin_pct", "customer_rebate_pct", "distributor_margin_pct"} for lineup profit.
    "profit_reservation_margins",
    # CPOR commercial names. Empty means not configured: no built-in list.
    "cpor_promotion_types",
    "cpor_channels",
    "cpor_stock_promote_type",
    # "on" when the company claims support below zero back. Unset or "off": it counts as zero.
    "claim_back_negative_support",
    "open_book",
    # On the water: reads forwarder and origin hub out of a shipment's Shipping Method (named groups
    # forwarder and, optionally, hub). Empty means the default in services/imports/shipment_voyage.py.
    "shipping_method_pattern",
    # On the water: {"hub_lane": {"ckg": "asia_durban"}, "stale_report_days": 7, "needs_look_days": 7}.
    "on_the_water",
)

# N-0111: every customer and distributor reports Monday-Sunday weeks (Warren 2026-10-16).
# The tenant default week calendar; a customer's feed profile ``week_calendar`` still overrides it.
# ``none`` means no calendar is known (a week keeps its number and year, no start date).
DEFAULT_WEEK_CALENDAR = "monday_sunday"

# Warren 2026-10-19: sales value on sell-through screens is units x the reported sell price,
# shown excluding or including VAT (screens can switch). Rows carry the basis the customer reports in.
# Opus R-05: the VAT rate has no built-in value. Unset is vat_rate_not_configured.
DEFAULT_SALES_VALUE_VAT_BASIS = "ex_vat"

# Bounds on a saved label list (promotion types, channels). A size cap, not a commercial rate.
_LABEL_LIST_MAX_ITEMS = 40
_LABEL_LIST_MAX_CHARS = 80

# N-0110: customer stock gap highlight, absolute units (Warren 2026-10-12). Editable.
DEFAULT_STOCK_GAP_HIGHLIGHT_UNITS = 1.0
STOCK_GAP_HIGHLIGHT_UNITS_MAX = 1_000_000.0

# D-0038: customer SOH cost-check tolerance as a fraction of derived MAC (0.10 = 10%).
DEFAULT_SOH_TOLERANCE_PCT = 0.10
SOH_TOLERANCE_PCT_MAX = 1.0  # exclusive upper bound in save/read (same shape as vat_rate_pct)

# Monitored-listings price matrix: a shelf price counts as below SRP only when it is more than the
# tenant's saved amount (currency units, absolute, not a percentage) under it. 0 means any amount.
# Unset means the comparison is not configured. There is no 1.0 fallback. Warren 27 Nov.
BELOW_SRP_TOLERANCE_MAX = 1_000_000.0

# Governed metric overlay (P3-1). Only label / hidden / allowed_grains persist;
# formula / source_facts / owner_surface / new metric ids are never stored.
# Composition (`compose`) is U2.
_SEMANTIC_OVERLAY_LABEL_MAX = 128
_COMPOSED_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_COMPOSED_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")

_TENANT_PROFILE_VALID_VALUES: dict[str, frozenset[str]] = {
    "constraint_axis": frozenset({"money", "support_pct", "dual", "none"}),
    "over_budget_action": frozenset({"require_reapproval", "warn", "block"}),
    "reservation_source": frozenset({"derived_from_profit", "explicit_column", "hybrid"}),
    "pm_attribution_mode": frozenset({"business_line", "person_field", "none"}),
    "line_identifier_preference": frozenset({"sku", "sales_model", "both"}),
    "week_calendar": frozenset({"monday_sunday", "none"}),
    "sales_value_vat_basis": frozenset({"ex_vat", "inc_vat"}),
    "claim_back_negative_support": frozenset({"on", "off"}),
    "reporting_cadence": frozenset(
        {
            "weekly_monday",
            "weekly_tuesday",
            "weekly_wednesday",
            "weekly_thursday",
            "weekly_friday",
            "weekly_saturday",
            "weekly_sunday",
            "daily",
        }
    ),
}

# Free-text export sheet names (validated as non-empty safe sheet titles).
_TENANT_PROFILE_FREE_TEXT_KEYS: frozenset[str] = frozenset(
    {
        "lineup_export_net_requirement_sheet",
        "lineup_export_draft_sheet",
    }
)

# Default on-ramp sheet titles (generic — not OEM-branded).
DEFAULT_LINEUP_EXPORT_NET_REQUIREMENT_SHEET = "NetRequirement"
DEFAULT_LINEUP_EXPORT_DRAFT_SHEET = "DraftLineup"

# Canonical draft-lineup export fields (D-056). Headers are tenant-remapable; field ids are CIP.
DEFAULT_LINEUP_EXPORT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("customer_code", "Customer Code"),
    ("customer_name", "Customer Name"),
    ("sku", "SKU"),
    ("product_name", "Product Name"),
    ("period_label", "Period Label"),
    ("period_start", "Period Start"),
    ("planned_qty", "Planned Qty"),
    ("distributor_id", "Distributor ID"),
    ("product_id", "Product ID"),
    ("business_unit", "Business Unit"),
    ("forecast_demand", "Forecast Demand"),
    ("bias_adjusted_forecast", "Bias Adjusted Forecast"),
    ("channel_stock", "Channel Stock"),
    ("in_transit", "In Transit"),
    ("target_cover", "Target Cover"),
    ("net_requirement", "Net Requirement"),
    ("notes", "Notes"),
)
LINEUP_EXPORT_CANONICAL_FIELDS: frozenset[str] = frozenset(f for f, _ in DEFAULT_LINEUP_EXPORT_COLUMNS)
DEFAULT_LINEUP_EXPORT_HEADER_BY_FIELD: dict[str, str] = {f: h for f, h in DEFAULT_LINEUP_EXPORT_COLUMNS}

# Incremental promo cost baseline knobs (BACKLOG-089) — tenant-overridable via env/profile later.
BaselineMethod = Literal[
    "prior_window_same_sku_customer",
    "comparable_median",
    "velocity_extrapolate",
]
DEFAULT_BASELINE_METHOD: BaselineMethod = "prior_window_same_sku_customer"
DEFAULT_BASELINE_LOOKBACK_DAYS = 84
DEFAULT_MIN_BASELINE_OBS = 3


def lineup_export_sheet_names(tenant_id: str = "default") -> dict[str, str]:
    """Tenant-configurable workbook sheet titles for lineup export on-ramp."""
    overrides = load_tenant_profile_overrides(tenant_id)
    return {
        "net_requirement": (
            overrides.get("lineup_export_net_requirement_sheet")
            or DEFAULT_LINEUP_EXPORT_NET_REQUIREMENT_SHEET
        ).strip()
        or DEFAULT_LINEUP_EXPORT_NET_REQUIREMENT_SHEET,
        "draft_lineup": (
            overrides.get("lineup_export_draft_sheet") or DEFAULT_LINEUP_EXPORT_DRAFT_SHEET
        ).strip()
        or DEFAULT_LINEUP_EXPORT_DRAFT_SHEET,
    }


def default_lineup_export_columns() -> list[dict[str, str]]:
    return [{"field": field, "header": header} for field, header in DEFAULT_LINEUP_EXPORT_COLUMNS]


def _normalize_lineup_export_columns(raw: object) -> list[dict[str, str]]:
    parsed: object = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("lineup_export_columns: invalid JSON") from exc
    if not isinstance(parsed, list) or not parsed:
        raise ValueError("lineup_export_columns: non-empty list required")
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for i, item in enumerate(parsed):
        if not isinstance(item, dict):
            raise ValueError(f"lineup_export_columns[{i}]: expected object {{field, header}}")
        field = str(item.get("field") or "").strip()
        header = str(item.get("header") or "").strip()
        if field not in LINEUP_EXPORT_CANONICAL_FIELDS:
            raise ValueError(f"lineup_export_columns[{i}].field: unknown {field!r}")
        if not header:
            raise ValueError(f"lineup_export_columns[{i}].header: required")
        if field in seen:
            raise ValueError(f"lineup_export_columns: duplicate field {field}")
        seen.add(field)
        safe_header = re.sub(r"[\r\n\t]", " ", header)[:128].strip()
        out.append({"field": field, "header": safe_header})
    return out


def _grain_frozenset(items: object) -> frozenset[str]:
    if not isinstance(items, (list, tuple, set, frozenset)):
        return frozenset()
    out: set[str] = set()
    for item in items:
        token = str(item).strip().lower().replace(" ", "_")
        if token:
            out.add(token)
    return frozenset(out)


def _platform_metric_grain_index() -> dict[str, tuple[frozenset[str], ...]]:
    """Platform catalog grains (YAML default, no tenant overlay) — avoids catalog recursion."""
    from app.semantics.registry import load_catalog

    cat = load_catalog()
    index: dict[str, tuple[frozenset[str], ...]] = {}
    for metric in cat.metrics:
        grains = metric.allowed_grains
        index[metric.id.lower()] = grains
        index[metric.key.lower()] = grains
    return index


def _normalize_metric_overlay_patch(
    ident: str,
    patch: dict[str, Any],
    *,
    grain_index: dict[str, tuple[frozenset[str], ...]] | None,
    strict: bool,
) -> dict[str, Any] | None:
    """Keep label / hidden / allowed_grains only. Unknown metrics and widened grains fail closed."""
    cleaned: dict[str, Any] = {}
    if "label" in patch:
        label = re.sub(r"[\r\n\t]", " ", str(patch.get("label") or "")).strip()[:_SEMANTIC_OVERLAY_LABEL_MAX]
        if label:
            cleaned["label"] = label
        elif strict:
            raise ValueError(f"semantic_overlay.metrics[{ident!r}].label: non-empty string required")
    if "hidden" in patch:
        hidden = patch.get("hidden")
        if isinstance(hidden, bool):
            cleaned["hidden"] = hidden
        elif isinstance(hidden, str) and hidden.strip().lower() in {"true", "false", "1", "0", "yes", "no"}:
            cleaned["hidden"] = hidden.strip().lower() in {"true", "1", "yes"}
        elif strict:
            raise ValueError(f"semantic_overlay.metrics[{ident!r}].hidden: boolean required")
        else:
            cleaned["hidden"] = bool(hidden)
    if "allowed_grains" in patch:
        raw_grains = patch.get("allowed_grains")
        if not isinstance(raw_grains, list) or not raw_grains:
            if strict:
                raise ValueError(
                    f"semantic_overlay.metrics[{ident!r}].allowed_grains: non-empty list of grain sets required"
                )
            return None
        requested: list[frozenset[str]] = []
        for i, grain_list in enumerate(raw_grains):
            grain_set = _grain_frozenset(grain_list)
            if not grain_set:
                if strict:
                    raise ValueError(
                        f"semantic_overlay.metrics[{ident!r}].allowed_grains[{i}]: non-empty grain set required"
                    )
                continue
            requested.append(grain_set)
        if not requested:
            if strict:
                raise ValueError(f"semantic_overlay.metrics[{ident!r}].allowed_grains: no valid grain sets")
            return None
        if grain_index is None:
            if strict:
                raise ValueError(f"semantic_overlay.metrics[{ident!r}].allowed_grains: catalog unavailable")
            return None
        base_grains = grain_index.get(ident.strip().lower())
        if base_grains is None:
            if strict:
                raise ValueError(
                    f"semantic_overlay.metrics[{ident!r}]: unknown metric (overlay cannot invent ids)"
                )
            return None
        base_set = set(base_grains)
        for grain_set in requested:
            if grain_set not in base_set:
                if strict:
                    pretty = "{" + ", ".join(sorted(grain_set)) + "}"
                    raise ValueError(
                        f"semantic_overlay.metrics[{ident!r}].allowed_grains: {pretty} is not an "
                        f"existing grain set for this metric (restrict only; never widen)"
                    )
                return None
        cleaned["allowed_grains"] = [sorted(g) for g in requested]
    if not cleaned:
        return None
    if grain_index is not None and ident.strip().lower() not in grain_index:
        if strict:
            raise ValueError(f"semantic_overlay.metrics[{ident!r}]: unknown metric (overlay cannot invent ids)")
        return None
    return cleaned


def _effective_input_grain_lookup(
    grain_index: dict[str, tuple[frozenset[str], ...]],
    platform_by_ident: dict[str, Any],
    patches: dict[str, dict[str, Any]],
) -> tuple[dict[str, tuple[frozenset[str], ...]], frozenset[str]]:
    """Platform grains after same-document restrict/hide patches (for compose validation)."""
    lookup = dict(grain_index)
    hidden: set[str] = set()
    for ident, patch in patches.items():
        rec = platform_by_ident.get(str(ident).strip().lower())
        if rec is None:
            continue
        keys = {str(rec.id).lower(), str(rec.key).lower()}
        if patch.get("hidden") is True:
            hidden.update(keys)
        if "allowed_grains" in patch:
            grains = tuple(_grain_frozenset(g) for g in (patch.get("allowed_grains") or []))
            grains = tuple(g for g in grains if g)
            if grains:
                for k in keys:
                    lookup[k] = grains
    return lookup, frozenset(hidden)


def _normalize_composed_entry(
    ident: str,
    body: dict[str, Any],
    *,
    grain_index: dict[str, tuple[frozenset[str], ...]],
    platform_by_ident: dict[str, Any],
    patches: dict[str, dict[str, Any]],
    strict: bool,
) -> dict[str, Any] | None:
    from app.query.compose import canonicalize_compose_block

    key = str(body.get("key") or ident).strip().lower()
    if not _COMPOSED_KEY_RE.match(key):
        if strict:
            raise ValueError(
                f"semantic_overlay.composed[{ident!r}].key: must be lowercase snake_case (got {key!r})"
            )
        return None
    if key in grain_index or ident.strip().lower() in grain_index:
        if strict:
            raise ValueError(
                f"semantic_overlay.composed[{ident!r}]: cannot shadow platform metric {key!r}"
            )
        return None
    mid = str(body.get("id") or f"T-{key.upper()}").strip()
    if not _COMPOSED_ID_RE.match(mid):
        if strict:
            raise ValueError(f"semantic_overlay.composed[{ident!r}].id: invalid {mid!r}")
        return None
    label = re.sub(r"[\r\n\t]", " ", str(body.get("label") or key)).strip()[:_SEMANTIC_OVERLAY_LABEL_MAX]
    if not label:
        if strict:
            raise ValueError(f"semantic_overlay.composed[{ident!r}].label: required")
        return None
    lookup, hidden = _effective_input_grain_lookup(grain_index, platform_by_ident, patches)
    try:
        compose = canonicalize_compose_block(
            body.get("compose"),
            input_grain_lookup=lookup,
            hidden_inputs=hidden,
        )
    except ValueError:
        if strict:
            raise
        return None
    out: dict[str, Any] = {
        "id": mid,
        "key": key,
        "label": label,
        "compose": compose,
    }
    if body.get("hidden") is True:
        out["hidden"] = True
    return out


def _platform_ident_index() -> dict[str, Any]:
    from app.semantics.registry import load_catalog

    cat = load_catalog()
    index: dict[str, Any] = {}
    for metric in cat.metrics:
        index[metric.id.lower()] = metric
        index[metric.key.lower()] = metric
    return index


def _normalize_semantic_overlay(raw: object, *, strict: bool = False) -> dict[str, Any]:
    """Shape: metrics patches + optional composed defs (ratio / alias only)."""
    parsed: object = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            if strict:
                raise ValueError("semantic_overlay: invalid JSON") from exc
            return {"metrics": {}}
    if not isinstance(parsed, dict):
        if strict:
            raise ValueError("semantic_overlay: object required")
        return {"metrics": {}}
    metrics_raw = parsed.get("metrics")
    if metrics_raw is None:
        metrics_raw = {}
    elif not isinstance(metrics_raw, dict):
        if strict:
            raise ValueError("semantic_overlay.metrics: object required")
        return {"metrics": {}}
    composed_raw = parsed.get("composed")
    if composed_raw is None:
        composed_raw = {}
    elif not isinstance(composed_raw, dict):
        if strict:
            raise ValueError("semantic_overlay.composed: object required")
        composed_raw = {}

    try:
        grain_index: dict[str, tuple[frozenset[str], ...]] | None = _platform_metric_grain_index()
        platform_by_ident = _platform_ident_index()
    except Exception:
        if strict:
            raise
        grain_index = None
        platform_by_ident = {}

    out_metrics: dict[str, Any] = {}
    pending_composed: list[tuple[str, dict[str, Any]]] = []
    for ident_raw, patch in metrics_raw.items():
        ident = str(ident_raw).strip()
        if not ident:
            if strict:
                raise ValueError("semantic_overlay.metrics: empty metric key")
            continue
        if not isinstance(patch, dict):
            if strict:
                raise ValueError(f"semantic_overlay.metrics[{ident!r}]: object required")
            continue
        if patch.get("compose") is not None:
            pending_composed.append((ident, patch))
            continue
        try:
            cleaned = _normalize_metric_overlay_patch(
                ident, patch, grain_index=grain_index, strict=strict
            )
        except ValueError:
            if strict:
                raise
            continue
        if cleaned:
            out_metrics[ident] = cleaned
    for ident_raw, body in composed_raw.items():
        ident = str(ident_raw).strip()
        if not ident:
            if strict:
                raise ValueError("semantic_overlay.composed: empty metric key")
            continue
        if not isinstance(body, dict):
            if strict:
                raise ValueError(f"semantic_overlay.composed[{ident!r}]: object required")
            continue
        pending_composed.append((ident, body))

    out_composed: dict[str, Any] = {}
    if pending_composed:
        if grain_index is None:
            if strict:
                raise ValueError("semantic_overlay.composed: catalog unavailable")
        else:
            seen: set[str] = set()
            for ident, body in pending_composed:
                try:
                    cleaned = _normalize_composed_entry(
                        ident,
                        body,
                        grain_index=grain_index,
                        platform_by_ident=platform_by_ident,
                        patches=out_metrics,
                        strict=strict,
                    )
                except ValueError:
                    if strict:
                        raise
                    continue
                if not cleaned:
                    continue
                ckey = str(cleaned["key"])
                if ckey in seen:
                    if strict:
                        raise ValueError(f"semantic_overlay.composed: duplicate key {ckey!r}")
                    continue
                seen.add(ckey)
                out_composed[ckey] = cleaned

    out: dict[str, Any] = {"metrics": out_metrics}
    if out_composed:
        out["composed"] = out_composed
    if isinstance(parsed, dict) and "spec_keys" in parsed:
        from app.query.model.tenant_restrictions import normalize_spec_keys

        out["spec_keys"] = normalize_spec_keys(parsed.get("spec_keys"), strict=strict)
    return out


def semantic_overlay_for_tenant(tenant_id: str = "default") -> dict[str, Any]:
    """Governed overlay document for ``tenant_id``. Missing/invalid → empty metrics (FLAG != BLOCK)."""
    raw = load_tenant_profile_overrides(tenant_id).get("semantic_overlay")
    if not isinstance(raw, dict):
        return {"metrics": {}}
    metrics = raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}
    out: dict[str, Any] = {"metrics": metrics}
    if isinstance(raw.get("composed"), dict) and raw["composed"]:
        out["composed"] = raw["composed"]
    if isinstance(raw.get("spec_keys"), list):
        out["spec_keys"] = raw["spec_keys"]
    return out


def lineup_export_columns(tenant_id: str = "default") -> list[dict[str, str]]:
    """Resolved draft-lineup column map (override or CIP default). Never OEM-branded."""
    overrides = load_tenant_profile_overrides(tenant_id)
    raw = overrides.get("lineup_export_columns")
    if raw:
        try:
            return _normalize_lineup_export_columns(raw)
        except ValueError:
            return default_lineup_export_columns()
    return default_lineup_export_columns()


def incremental_baseline_config(tenant_id: str = "default") -> dict[str, object]:
    """BACKLOG-089 baseline knobs — profile/env overrides; methods are implemented."""
    lookback = _env_int("CIP_INCREMENTAL_BASELINE_LOOKBACK_DAYS", DEFAULT_BASELINE_LOOKBACK_DAYS, lo=7, hi=730)
    min_obs = _env_int("CIP_INCREMENTAL_MIN_BASELINE_OBS", DEFAULT_MIN_BASELINE_OBS, lo=1, hi=100)
    overrides = load_tenant_profile_overrides(tenant_id)
    raw_method = str(overrides.get("incremental_baseline_method") or DEFAULT_BASELINE_METHOD).strip()
    method: BaselineMethod = (
        raw_method  # type: ignore[assignment]
        if raw_method in ("prior_window_same_sku_customer", "comparable_median", "velocity_extrapolate")
        else DEFAULT_BASELINE_METHOD
    )
    env_method = (os.environ.get("CIP_INCREMENTAL_BASELINE_METHOD") or "").strip()
    if env_method in ("prior_window_same_sku_customer", "comparable_median", "velocity_extrapolate"):
        method = env_method  # type: ignore[assignment]
    return {
        "tenant_id": tenant_id,
        "baseline_method": method,
        "baseline_lookback_days": lookback,
        "min_baseline_obs": min_obs,
    }

_TENANT_ID_SAFE_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _tenant_profiles_dir() -> Path:
    from app.core.config import get_settings

    settings = get_settings()
    d = Path(settings.local_storage_path) / "tenant_profiles"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _tenant_profile_override_path(tenant_id: str) -> Path:
    safe = _TENANT_ID_SAFE_RE.sub("", str(tenant_id or "").strip()) or "default"
    return _tenant_profiles_dir() / f"{safe}.json"


OPEN_BOOK_REPORT_DATE_FILENAME = "filename_yyyymmdd"
_OPEN_BOOK_TYPE_RE = re.compile(r"^[a-z0-9_]{1,64}$")


def default_open_book_report_types() -> tuple[str, ...]:
    """Report types that are one complete open book for the default tenant.

    A type that is not on the tenant's list never closes open orders.
    """
    from app.services.imports.shipment_evidence_report_detect import (
        REPORT_ACZA_BOM,
        REPORT_ACZA_SHIPPED,
        REPORT_ACZA_UNSHIP,
    )

    return (REPORT_ACZA_UNSHIP, REPORT_ACZA_SHIPPED, REPORT_ACZA_BOM)


def _normalize_open_book(value: object, *, strict: bool) -> dict[str, Any] | None:
    """Validate the open-book override. Loose load keeps the default book when the value is unusable."""
    if not isinstance(value, dict):
        if strict:
            raise ValueError("open_book: an object with complete_report_types and report_date_rule is required")
        return None
    raw_types = value.get("complete_report_types")
    if raw_types is None:
        types = list(default_open_book_report_types())
    elif not isinstance(raw_types, list):
        if strict:
            raise ValueError("open_book: complete_report_types must be a list of report types")
        types = list(default_open_book_report_types())
    else:
        types = []
        for item in raw_types:
            slug = str(item).strip().lower()
            if not _OPEN_BOOK_TYPE_RE.fullmatch(slug):
                if strict:
                    raise ValueError(f"open_book: invalid report type {item!r}")
                continue
            if slug not in types:
                types.append(slug)
        if not types:
            if strict:
                raise ValueError("open_book: complete_report_types must list at least one report type")
            types = list(default_open_book_report_types())
    rule_raw = value.get("report_date_rule")
    rule = str(rule_raw).strip() if rule_raw is not None else OPEN_BOOK_REPORT_DATE_FILENAME
    if rule != OPEN_BOOK_REPORT_DATE_FILENAME:
        if strict:
            raise ValueError(
                "open_book: report_date_rule must be filename_yyyymmdd "
                "(the single YYYYMMDD in the file name)"
            )
        rule = OPEN_BOOK_REPORT_DATE_FILENAME
    return {"complete_report_types": types, "report_date_rule": rule}


def complete_open_book_report_types(tenant_id: str = "default") -> tuple[str, ...]:
    """Report types whose file is the whole open book. Missing override → the default tenant list."""
    raw = load_tenant_profile_overrides(tenant_id).get("open_book")
    if not isinstance(raw, dict):
        return default_open_book_report_types()
    types = raw.get("complete_report_types")
    if not isinstance(types, list) or not types:
        return default_open_book_report_types()
    return tuple(str(item) for item in types)


def open_book_report_date_rule(tenant_id: str = "default") -> str:
    """How this tenant's report date is read. The default is one YYYYMMDD in the file name."""
    raw = load_tenant_profile_overrides(tenant_id).get("open_book")
    if not isinstance(raw, dict):
        return OPEN_BOOK_REPORT_DATE_FILENAME
    rule = str(raw.get("report_date_rule") or "").strip()
    if rule != OPEN_BOOK_REPORT_DATE_FILENAME:
        return OPEN_BOOK_REPORT_DATE_FILENAME
    return rule


def _normalize_on_the_water(value: object, *, strict: bool) -> dict[str, Any] | None:
    """Validate the On the water override. Loose load drops what is unusable; strict save refuses it."""
    from app.services.shipping.on_the_water import SEA_LANES

    if not isinstance(value, dict):
        if strict:
            raise ValueError("on_the_water: an object is required")
        return None
    out: dict[str, Any] = {}
    hub = value.get("hub_lane")
    if hub is not None:
        if not isinstance(hub, dict):
            if strict:
                raise ValueError("on_the_water: hub_lane must map a hub code to a sea lane")
        else:
            clean_hub: dict[str, str] = {}
            for code, lane in hub.items():
                if not isinstance(code, str) or not code.strip() or lane not in SEA_LANES:
                    if strict:
                        raise ValueError(f"on_the_water: hub {code!r} must map to one of {list(SEA_LANES)}")
                    continue
                clean_hub[code.strip().lower()] = lane
            if clean_hub:
                out["hub_lane"] = clean_hub
    for key in ("stale_report_days", "needs_look_days"):
        if key not in value or value[key] in (None, ""):
            continue
        raw = value[key]
        if isinstance(raw, bool) or not isinstance(raw, int) or not (0 < raw <= 365):
            if strict:
                raise ValueError(f"on_the_water: {key} must be a whole number of days from 1 to 365")
            continue
        out[key] = raw
    return out or None


def on_the_water_overrides(tenant_id: str = "default") -> dict[str, Any]:
    return load_tenant_profile_overrides(tenant_id).get("on_the_water") or {}


def _normalize_label_list(value: object, *, strict: bool, key: str) -> list[str] | None:
    """A saved list of commercial names. Loose load drops an unusable value; strict save refuses it."""
    if not isinstance(value, list):
        if strict:
            raise ValueError(f"{key}: a list of names is required")
        return None
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            if strict:
                raise ValueError(f"{key}: each name must be text")
            continue
        name = item.strip()
        if not name or len(name) > _LABEL_LIST_MAX_CHARS or any(ord(ch) < 32 for ch in name):
            if strict:
                raise ValueError(f"{key}: each name must be 1 to {_LABEL_LIST_MAX_CHARS} characters")
            continue
        if name not in out:
            out.append(name)
    if len(out) > _LABEL_LIST_MAX_ITEMS:
        if strict:
            raise ValueError(f"{key}: at most {_LABEL_LIST_MAX_ITEMS} names")
        out = out[:_LABEL_LIST_MAX_ITEMS]
    return out or None


PROFIT_RESERVATION_MARGIN_KEYS: tuple[str, ...] = (
    "customer_margin_pct",
    "customer_rebate_pct",
    "distributor_margin_pct",
)
_CURRENCY_CODE_RE = re.compile(r"^[A-Z]{3}$")
# Language, optional 4-letter script, then a region: 2 letters or 3 digits. Rejects en-12.
_LOCALE_TAG_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z]{4})?-(?:[A-Za-z]{2}|[0-9]{3})$")
_MONITORED_LIST_MAX = 40


def _rate_fraction(raw: object, *, key: str, strict: bool) -> float | None:
    """A rate saved as a fraction (0 <= rate < 1). A value above 1 is read as a percentage."""
    if raw is None or isinstance(raw, bool) or str(raw).strip() == "":
        if strict:
            raise ValueError(f"{key}: a rate is required")
        return None
    try:
        rate = float(str(raw).strip())
    except (TypeError, ValueError) as exc:
        if strict:
            raise ValueError(f"{key}: a rate is required") from exc
        return None
    if rate > 1:
        rate = rate / 100.0
    if not (0 <= rate < 1):
        if strict:
            raise ValueError(f"{key}: must be a fraction from 0 up to 1, or a percentage under 100")
        return None
    return rate


def _normalize_currency_code(value: object, *, strict: bool) -> str | None:
    code = str(value).strip().upper() if isinstance(value, str) else ""
    if not _CURRENCY_CODE_RE.match(code):
        if strict:
            raise ValueError("currency_code: a three-letter ISO 4217 code is required")
        return None
    return code


def _normalize_reporting_timezone(value: object, *, strict: bool) -> str | None:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    name = str(value).strip() if isinstance(value, str) else ""
    try:
        if not name:
            raise ValueError(name)
        ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        if strict:
            raise ValueError("reporting_timezone: an IANA timezone name is required") from exc
        return None
    return name


def _normalize_formatting_locale(value: object, *, strict: bool) -> str | None:
    tag = str(value).strip() if isinstance(value, str) else ""
    if not _LOCALE_TAG_RE.match(tag):
        if strict:
            raise ValueError("formatting_locale: a language tag such as en-ZA is required")
        return None
    return tag


def _normalize_monitored_list(
    value: object,
    *,
    key: str,
    strict: bool,
    one: object,
) -> list[str] | None:
    if not isinstance(value, list):
        if strict:
            raise ValueError(f"{key}: a list is required")
        return None
    if len(value) > _MONITORED_LIST_MAX:
        if strict:
            raise ValueError(f"{key}: at most {_MONITORED_LIST_MAX} entries")
        return None
    normalize = one if callable(one) else None
    if normalize is None:
        return None
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        try:
            code = normalize(item, strict=strict)
        except ValueError as exc:
            if strict:
                raise ValueError(f"{key}: {exc}") from exc
            continue
        if not code or code in seen:
            continue
        seen.add(code)
        out.append(code)
    return out or None


def _normalize_vat_rate_by_country(value: object, *, strict: bool) -> dict[str, float] | None:
    from app.reference.iso3166_countries import alpha2_name_index

    if not isinstance(value, dict):
        if strict:
            raise ValueError("vat_rate_by_country: an object of country code to rate is required")
        return None
    known = alpha2_name_index()
    out: dict[str, float] = {}
    for code, raw in value.items():
        country = str(code).strip().upper() if isinstance(code, str) else ""
        if country not in known:
            if strict:
                raise ValueError(f"vat_rate_by_country: {code!r} is not an ISO 3166 alpha-2 country code")
            continue
        rate = _rate_fraction(raw, key=f"vat_rate_by_country.{country}", strict=strict)
        if rate is not None:
            out[country] = rate
    return out or None


def _normalize_profit_reservation_margins(value: object, *, strict: bool) -> dict[str, float] | None:
    """All three margins or none: a partial set would price lineup profit on a guess."""
    if not isinstance(value, dict):
        if strict:
            raise ValueError("profit_reservation_margins: an object with the three margins is required")
        return None
    out: dict[str, float] = {}
    for key in PROFIT_RESERVATION_MARGIN_KEYS:
        rate = _rate_fraction(value.get(key), key=f"profit_reservation_margins.{key}", strict=strict)
        if rate is None:
            return None
        out[key] = rate
    return out


def load_tenant_profile_overrides(tenant_id: str = "default") -> dict[str, Any]:
    """Read persisted overrides for ``tenant_id``. Missing/unreadable file → ``{}`` (FLAG != BLOCK)."""
    path = _tenant_profile_override_path(tenant_id)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, Any] = {}
    for key, value in data.items():
        if key not in TENANT_PROFILE_OVERRIDE_KEYS or value is None:
            continue
        if key == "lineup_export_columns":
            try:
                out[key] = _normalize_lineup_export_columns(value)
            except ValueError:
                continue
            continue
        if key == "business_calendar":
            from app.services.business_calendar import normalize_calendar_config

            if isinstance(value, dict):
                out[key] = normalize_calendar_config(value, strict=False)
            continue
        if key == "semantic_overlay":
            try:
                normalized = _normalize_semantic_overlay(value, strict=False)
            except (TypeError, ValueError):
                continue
            if normalized.get("metrics") or normalized.get("composed") or normalized.get("spec_keys"):
                out[key] = normalized
            continue
        if key == "open_book":
            normalized_book = _normalize_open_book(value, strict=False)
            if normalized_book is not None:
                out[key] = normalized_book
            continue
        if key == "on_the_water":
            normalized_water = _normalize_on_the_water(value, strict=False)
            if normalized_water:
                out[key] = normalized_water
            continue
        if key == "shipping_method_pattern":
            from app.services.imports.shipment_voyage import compile_shipping_method_pattern

            try:
                compile_shipping_method_pattern(str(value))
            except ValueError:
                continue  # an unusable stored pattern reads as the default (FLAG != BLOCK)
            out[key] = str(value).strip()
            continue
        if key in ("cpor_promotion_types", "cpor_channels"):
            labels = _normalize_label_list(value, strict=False, key=key)
            if labels:
                out[key] = labels
            continue
        if key == "cpor_stock_promote_type":
            if isinstance(value, str) and value.strip():
                out[key] = value.strip()
            continue
        if key == "currency_code":
            code = _normalize_currency_code(value, strict=False)
            if code:
                out[key] = code
            continue
        if key == "reporting_timezone":
            zone = _normalize_reporting_timezone(value, strict=False)
            if zone:
                out[key] = zone
            continue
        if key == "formatting_locale":
            tag = _normalize_formatting_locale(value, strict=False)
            if tag:
                out[key] = tag
            continue
        if key == "monitored_currency_codes":
            codes = _normalize_monitored_list(
                value, key=key, strict=False, one=_normalize_currency_code
            )
            if codes:
                out[key] = codes
            continue
        if key == "monitored_timezones":
            zones = _normalize_monitored_list(
                value, key=key, strict=False, one=_normalize_reporting_timezone
            )
            if zones:
                out[key] = zones
            continue
        if key == "vat_rate_by_country":
            rates = _normalize_vat_rate_by_country(value, strict=False)
            if rates:
                out[key] = rates
            continue
        if key == "profit_reservation_margins":
            margins = _normalize_profit_reservation_margins(value, strict=False)
            if margins:
                out[key] = margins
            continue
        text = str(value).strip()
        if text:
            out[key] = text
    return out


#: The settings folder of a checkout. In the main folder it is live data: not in git, one file per tenant.
_CHECKOUT_SETTINGS = ("apps", "api", "storage", "uploads", "tenant_profiles")
#: How many earlier versions of a settings file stay beside it.
PREVIOUS_VERSIONS_KEPT = 20


def _refuse_foreign_settings(folder: Path) -> None:
    """A process on any other database than the app's own, or one that runs the code of another checkout, never changes the
    settings of a checkout. On 30 Dec 2026 a test copy replaced the live settings."""
    from sqlalchemy.engine import make_url

    from app.core.config import get_settings
    from app.services.imports.cip_db_identity import CIP_APPLICATION_DATABASE_NAMES

    folder = folder.resolve()
    if tuple(part.lower() for part in folder.parts[-5:]) != _CHECKOUT_SETTINGS:
        return
    settings = get_settings()
    for url in (settings.database_url, settings.database_url_sync):
        name = make_url(url).database
        if name not in CIP_APPLICATION_DATABASE_NAMES:
            raise ValueError(
                f"This server runs on the database {name}, not on the live one, and does not change the settings in {folder}. "
                "Set LOCAL_STORAGE_PATH to a folder of its own."
            )
    if folder.parents[2] != Path(__file__).resolve().parents[2]:
        raise ValueError(f"The settings in {folder} belong to another copy of the code and are not changed here.")


def _keep_previous_version(path: Path, new_text: str) -> None:
    """Copy the file beside itself before it is replaced."""
    if not path.exists():
        return
    old = path.read_bytes()
    if old == new_text.encode("utf-8"):
        return
    kept = _previous_versions(path)
    if kept and kept[-1].read_bytes() == old:  # a save that failed after this step
        return
    path.with_name(f"{path.name}.previous_{datetime.now():%Y%m%d_%H%M%S_%f}").write_bytes(old)


def _previous_versions(path: Path) -> list[Path]:
    """Oldest first. The names do not end in .json, so they are never read as a tenant."""
    return sorted(p for p in path.parent.iterdir() if p.name.startswith(f"{path.name}.previous_"))


def _one_save_at_a_time(save):
    """A save reads the file, merges and writes it. Two at once would lose what one of them changed."""

    @functools.wraps(save)
    def locked(*args, **kwargs):
        with _SAVE_LOCK:
            return save(*args, **kwargs)

    return locked


_SAVE_LOCK = threading.Lock()


def _replace_file(path: Path, text: str) -> None:
    """Write beside the file, then swap: a full disk or a stop halfway leaves the old settings whole."""
    new = path.with_name(f"{path.name}.{uuid4().hex}.new")
    try:
        with open(new, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        for wait in (0.05, 0.1, 0.2, 0.4, None):
            try:
                os.replace(new, path)
                return
            except PermissionError:  # Windows: another request reads the file at this moment
                if wait is None:
                    raise
                time.sleep(wait)
    except OSError:
        new.unlink(missing_ok=True)
        raise


@_one_save_at_a_time
def save_tenant_profile_overrides(tenant_id: str, overrides: dict[str, object]) -> dict[str, Any]:
    """Validate + persist overrides to ``{local_storage_path}/tenant_profiles/{tenant_id}.json``.

    Keys omitted from ``overrides`` are kept from the existing file (merge) so a
    semantic-overlay save cannot wipe commercial policy. Empty/None values clear
    that key. Unknown keys are dropped. Invalid values raise ``ValueError`` (400).
    The version before the save stays beside the file (the last ``PREVIOUS_VERSIONS_KEPT``).
    """
    existing = load_tenant_profile_overrides(tenant_id)
    clean: dict[str, Any] = {}
    for key in TENANT_PROFILE_OVERRIDE_KEYS:
        incoming = key in overrides
        if not incoming:
            if key in existing:
                clean[key] = existing[key]
            continue
        raw = overrides[key]
        if key == "semantic_overlay":
            if raw is None or raw == "" or raw == {}:
                continue
            normalized = _normalize_semantic_overlay(raw, strict=True)
            if isinstance(raw, dict) and "spec_keys" not in raw:
                previous = existing.get("semantic_overlay")
                if isinstance(previous, dict) and previous.get("spec_keys"):
                    normalized["spec_keys"] = previous["spec_keys"]
            if normalized.get("metrics") or normalized.get("composed") or normalized.get("spec_keys"):
                clean[key] = normalized
            continue
        if key == "lineup_export_columns":
            if raw is None or raw == "" or raw == []:
                continue
            clean[key] = _normalize_lineup_export_columns(raw)
            continue
        if key == "business_calendar":
            if raw is None or raw == "" or raw == {}:
                continue
            from app.services.business_calendar import normalize_calendar_config

            clean[key] = normalize_calendar_config(raw, strict=True)
            continue
        if key == "open_book":
            if raw is None or raw == "" or raw == {}:
                continue
            clean[key] = _normalize_open_book(raw, strict=True)
            continue
        if key == "on_the_water":
            if raw is None or raw == "" or raw == {}:
                continue
            clean[key] = _normalize_on_the_water(raw, strict=True)
            continue
        if key == "shipping_method_pattern":
            if raw is None or str(raw).strip() == "":
                continue
            from app.services.imports.shipment_voyage import compile_shipping_method_pattern

            compile_shipping_method_pattern(str(raw))  # ValueError (400) when it is not a usable pattern
            clean[key] = str(raw).strip()
            continue
        if key == "vat_rate_pct":
            if raw is None or str(raw).strip() == "":
                continue
            try:
                rate = float(str(raw).strip())
            except (TypeError, ValueError) as exc:
                raise ValueError("vat_rate_pct: a rate as a fraction of 1 is required") from exc
            if rate > 1:
                rate = rate / 100.0
            if not (0 <= rate < 1):
                raise ValueError("vat_rate_pct: must be at least 0 and below 1 (a fraction of 1)")
            clean[key] = rate
            continue
        if key in ("currency_code", "reporting_timezone"):
            if raw is None or str(raw).strip() == "":
                continue
            if key == "currency_code":
                clean[key] = _normalize_currency_code(raw, strict=True)
            else:
                clean[key] = _normalize_reporting_timezone(raw, strict=True)
            continue
        if key == "formatting_locale":
            if raw is None or str(raw).strip() == "":
                continue
            clean[key] = _normalize_formatting_locale(raw, strict=True)
            continue
        if key in ("monitored_currency_codes", "monitored_timezones"):
            if raw is None or raw == "" or raw == []:
                continue
            normalize_one = (
                _normalize_currency_code if key == "monitored_currency_codes" else _normalize_reporting_timezone
            )
            items = _normalize_monitored_list(raw, key=key, strict=True, one=normalize_one)
            if items:
                clean[key] = items
            continue
        if key == "vat_rate_by_country":
            if raw is None or raw == "" or raw == {}:
                continue
            rates = _normalize_vat_rate_by_country(raw, strict=True)
            if rates:
                clean[key] = rates
            continue
        if key == "profit_reservation_margins":
            if raw is None or raw == "" or raw == {}:
                continue
            clean[key] = _normalize_profit_reservation_margins(raw, strict=True)
            continue
        if key in ("cpor_promotion_types", "cpor_channels"):
            if raw is None or raw == "" or raw == []:
                continue
            labels = _normalize_label_list(raw, strict=True, key=key)
            if labels:
                clean[key] = labels
            continue
        if key == "cpor_stock_promote_type":
            if raw is None or str(raw).strip() == "":
                continue
            name = str(raw).strip()
            if len(name) > _LABEL_LIST_MAX_CHARS or any(ord(ch) < 32 for ch in name):
                raise ValueError(
                    "cpor_stock_promote_type: a name of 1 to "
                    f"{_LABEL_LIST_MAX_CHARS} characters is required"
                )
            types = clean.get("cpor_promotion_types")
            if not isinstance(types, list):
                types = existing.get("cpor_promotion_types")
            if isinstance(types, list) and types and name not in types:
                raise ValueError("cpor_stock_promote_type: must be one of cpor_promotion_types")
            clean[key] = name
            continue
        if key == "woc_min_velocity_days":
            if raw is None or str(raw).strip() == "":
                continue
            try:
                days = int(str(raw).strip())
            except (TypeError, ValueError) as exc:
                raise ValueError("woc_min_velocity_days: integer required") from exc
            clean[key] = max(WOC_MIN_VELOCITY_DAYS_LO, min(WOC_MIN_VELOCITY_DAYS_HI, days))
            continue
        if key == "stock_gap_highlight_units":
            if raw is None or str(raw).strip() == "":
                continue
            try:
                units = float(str(raw).strip())
            except (TypeError, ValueError) as exc:
                raise ValueError("stock_gap_highlight_units: a number of units is required") from exc
            if not (0 < units <= STOCK_GAP_HIGHLIGHT_UNITS_MAX):
                raise ValueError("stock_gap_highlight_units: must be more than 0 units")
            clean[key] = units
            continue
        if key == "below_srp_tolerance":
            if raw is None or str(raw).strip() == "":
                continue
            try:
                amount = float(str(raw).strip())
            except (TypeError, ValueError) as exc:
                raise ValueError("below_srp_tolerance: an amount in currency units is required") from exc
            if not (0 <= amount <= BELOW_SRP_TOLERANCE_MAX):
                raise ValueError("below_srp_tolerance: must be 0 or more currency units")
            clean[key] = amount
            continue
        if key == "planner_margin_floor_pct":
            if raw is None or str(raw).strip() == "":
                continue
            try:
                floor = float(str(raw).strip())
            except (TypeError, ValueError) as exc:
                raise ValueError("planner_margin_floor_pct: a fraction of 1 is required") from exc
            if not (0 < floor < 1):
                raise ValueError("planner_margin_floor_pct: must be more than 0 and less than 1")
            clean[key] = floor
            continue
        if key == "soh_tolerance_pct":
            if raw is None or str(raw).strip() == "":
                continue
            try:
                rate = float(str(raw).strip())
            except (TypeError, ValueError) as exc:
                raise ValueError("soh_tolerance_pct: a rate such as 0.10 is required") from exc
            if rate > 1:
                rate = rate / 100.0
            # Reject exactly 1.0 (ambiguous: 1% vs 100%). Use 0.01 for 1 percent.
            if not (0 <= rate < SOH_TOLERANCE_PCT_MAX):
                raise ValueError("soh_tolerance_pct: must be between 0 and 1 exclusive of 1 (0.10 for 10 percent; use 0.01 not 1 for 1 percent)")
            clean[key] = rate
            continue
        if raw is None or str(raw).strip() == "":
            continue
        val = str(raw).strip()
        if key in _TENANT_PROFILE_FREE_TEXT_KEYS:
            # Excel sheet title limit 31; keep alphanumeric + space/_/-
            safe = re.sub(r"[^\w\s\-]", "", val)[:31].strip()
            if not safe:
                raise ValueError(f"{key}: sheet name required")
            clean[key] = safe
            continue
        if val not in _TENANT_PROFILE_VALID_VALUES[key]:
            raise ValueError(
                f"{key}: invalid value {val!r}; expected one of "
                f"{sorted(_TENANT_PROFILE_VALID_VALUES[key])}"
            )
        clean[key] = val
    path = _tenant_profile_override_path(tenant_id)
    text = json.dumps(clean, indent=2, sort_keys=True)
    _refuse_foreign_settings(path.parent)
    _keep_previous_version(path, text)
    _replace_file(path, text)
    for extra in _previous_versions(path)[:-PREVIOUS_VERSIONS_KEPT]:
        extra.unlink()
    from app.query.cache import clear_query_cache
    from app.semantics.registry import clear_catalog_cache

    clear_catalog_cache()
    clear_query_cache()
    return clean


def profile_snapshot(tenant_id: str = "default") -> dict[str, object]:
    """Read-only dict for API payloads / explainability.

    Re-reads env each call; merges persisted ``tenant_id`` file overrides
    (BACKLOG-096) over the module defaults for the four onboarding-editable keys.
    """
    overrides = load_tenant_profile_overrides(tenant_id)
    sheets = lineup_export_sheet_names(tenant_id)
    today = reporting_today(tenant_id)
    return {
        "tenant_id": tenant_id,
        "constraint_axis": overrides.get("constraint_axis", CONSTRAINT_AXIS),
        "over_budget_action": overrides.get("over_budget_action", OVER_BUDGET_ACTION),
        "reservation_source": overrides.get("reservation_source", RESERVATION_SOURCE),
        "pm_attribution_mode": overrides.get("pm_attribution_mode", PM_ATTRIBUTION_MODE),
        "line_identifier_preference": line_identifier_preference(tenant_id),
        "lineup_export_sheets": sheets,
        "lineup_export_columns": lineup_export_columns(tenant_id),
        "incremental_baseline": incremental_baseline_config(tenant_id),
        "overrides_present": sorted(overrides.keys()),
        "hard_enforce_budget": _env_bool("HARD_ENFORCE_BUDGET", True),
        "money_ceiling_usd": _env_float("MONEY_CEILING_USD"),
        "support_norms_trailing_quarters": support_norms_trailing_quarters(),
        "protected_lineup_case_ids": sorted(protected_lineup_case_ids()),
        "reporting_cadence": reporting_cadence(tenant_id),
        "woc_min_velocity_days": woc_min_velocity_days(tenant_id),
        "stock_gap_highlight_units": stock_gap_highlight_units(tenant_id),
        "soh_tolerance_pct": soh_tolerance_pct(tenant_id),
        "below_srp_tolerance": below_srp_tolerance(tenant_id),
        "planner_margin_floor_pct": planner_margin_floor_pct(tenant_id),
        "week_calendar": week_calendar(tenant_id),
        "business_calendar": business_calendar_config(tenant_id),
        "vat_rate_pct": configured_vat_rate_pct(tenant_id),
        "vat_rate_not_configured": configured_vat_rate_pct(tenant_id) is None,
        "vat_rate_by_country": vat_rate_by_country(tenant_id),
        "cpor_promotion_types": list(cpor_promotion_types(tenant_id)),
        "cpor_channels": list(cpor_channels(tenant_id)),
        "cpor_stock_promote_type": cpor_stock_promote_type(tenant_id),
        "claim_back_negative_support": "on" if claims_back_negative_support(tenant_id) else "off",
        "sales_value_vat_basis": sales_value_vat_basis(tenant_id),
        "currency_code": tenant_currency_code(tenant_id),
        "currency_not_configured": tenant_currency_code(tenant_id) is None,
        "reporting_today": today.isoformat() if today else None,
        "reporting_timezone": reporting_timezone(tenant_id),
        "reporting_timezone_not_configured": reporting_timezone(tenant_id) is None,
        "formatting_locale": formatting_locale(tenant_id),
        "formatting_locale_not_configured": formatting_locale(tenant_id) is None,
        "monitored_currency_codes": monitored_currency_codes(tenant_id),
        "monitored_timezones": monitored_timezones(tenant_id),
        "profit_reservation_margins": profit_reservation_margins(tenant_id),
        "profit_reservation_margins_not_configured": profit_reservation_margins(tenant_id) is None,
        "open_book": {
            "complete_report_types": list(complete_open_book_report_types(tenant_id)),
            "report_date_rule": open_book_report_date_rule(tenant_id),
        },
    }


def stock_gap_highlight_units(tenant_id: str = "default") -> float:
    """Absolute units at which a customer stock gap row is highlighted (N-0110)."""
    overrides = load_tenant_profile_overrides(tenant_id)
    raw = overrides.get("stock_gap_highlight_units", DEFAULT_STOCK_GAP_HIGHLIGHT_UNITS)
    try:
        units = float(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_STOCK_GAP_HIGHLIGHT_UNITS
    if not (0 < units <= STOCK_GAP_HIGHLIGHT_UNITS_MAX):
        return DEFAULT_STOCK_GAP_HIGHLIGHT_UNITS
    return units


def below_srp_tolerance(tenant_id: str = "default") -> float | None:
    """Currency units a shelf price must be under its SRP to count as below it.

    Unset, blank, unreadable, or out of range means not configured. There is no 1.0 fallback.
    Warren 27 Nov: unset means not configured.
    """
    raw = load_tenant_profile_overrides(tenant_id).get("below_srp_tolerance")
    if raw is None or str(raw).strip() == "":
        return None
    try:
        amount = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if not (0 <= amount <= BELOW_SRP_TOLERANCE_MAX):
        return None
    return amount


def planner_margin_floor_pct(tenant_id: str = "default") -> float | None:
    """Dealer margin under which the planner shows a flag. Unset means the check is off."""
    raw = load_tenant_profile_overrides(tenant_id).get("planner_margin_floor_pct")
    try:
        floor = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return floor if 0 < floor < 1 else None


def soh_tolerance_pct(tenant_id: str = "default") -> float:
    """Customer SOH cost-check tolerance as a fraction of derived MAC (D-0038; default 10 percent)."""
    overrides = load_tenant_profile_overrides(tenant_id)
    raw = overrides.get("soh_tolerance_pct", DEFAULT_SOH_TOLERANCE_PCT)
    try:
        rate = float(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_SOH_TOLERANCE_PCT
    if rate > 1:
        rate = rate / 100.0
    if not (0 <= rate < SOH_TOLERANCE_PCT_MAX):
        return DEFAULT_SOH_TOLERANCE_PCT
    return rate


def business_calendar_config(tenant_id: str = "default") -> dict[str, Any]:
    """The tenant's business calendar setting (see ``app.services.business_calendar``)."""
    from app.services.business_calendar import normalize_calendar_config

    return normalize_calendar_config(load_tenant_profile_overrides(tenant_id).get("business_calendar"), strict=False)


def vat_rate_pct(tenant_id: str = "default") -> float | None:
    """The tenant's VAT rate, or None when it is not set. No implied rate.

    Same value as ``configured_vat_rate_pct``. Callers that need a number and find None
    use the existing ``vat_rate_not_configured`` flag instead of a guessed rate.
    """
    return configured_vat_rate_pct(tenant_id)


def configured_vat_rate_pct(tenant_id: str = "default") -> float | None:
    """The tenant's own VAT rate (0 <= rate < 1), or None when the tenant has not set one.

    Opus R-04/R-05: planner prices, case-line VAT and the SOH check use only this. No country
    rate is built in, so an unset rate means "not available", never a guessed 15%."""
    raw = load_tenant_profile_overrides(tenant_id).get("vat_rate_pct")
    if raw is None or str(raw).strip() == "":
        return None
    try:
        rate = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return rate if 0 <= rate < 1 else None


def vat_rate_by_country(tenant_id: str = "default") -> dict[str, float]:
    """Saved VAT rates by ISO 3166 alpha-2 country. Empty when none are saved."""
    raw = load_tenant_profile_overrides(tenant_id).get("vat_rate_by_country")
    return dict(raw) if isinstance(raw, dict) else {}


def vat_rate_for_data(tenant_id: str, country_code: str | None) -> float | None:
    """Country rate, else the tenant rate. The caller applies a rate on the row first.

    Warren, 27 Nov: VAT comes from the row, else the data's country, else the tenant rate.
    A saved rate for the named country is used. A named country with no saved rate falls
    through to the tenant rate. Another country's rate is never borrowed.
    None means not configured (``vat_rate_not_configured``).
    """
    country = (country_code or "").strip().upper()
    if country:
        country_rate = vat_rate_by_country(tenant_id).get(country)
        if country_rate is not None:
            return country_rate
    return configured_vat_rate_pct(tenant_id)


def tenant_currency_code(tenant_id: str = "default") -> str | None:
    """The tenant's local currency (ISO 4217), or None when it is not set (``currency_not_configured``)."""
    return load_tenant_profile_overrides(tenant_id).get("currency_code")


def require_tenant_currency_code(tenant_id: str = "default") -> str:
    code = tenant_currency_code(tenant_id)
    if code is None:
        raise ValueError("currency_not_configured")
    return code


def reporting_timezone(tenant_id: str = "default") -> str | None:
    """IANA zone for "today" and upload days, or None when it is not set (``reporting_timezone_not_configured``)."""
    return load_tenant_profile_overrides(tenant_id).get("reporting_timezone")


def formatting_locale(tenant_id: str = "default") -> str | None:
    """BCP 47 tag for amount grouping and currency symbols, or None when it is not set."""
    return load_tenant_profile_overrides(tenant_id).get("formatting_locale")


def monitored_currency_codes(tenant_id: str = "default") -> list[str]:
    """Currencies kept beside the primary. Empty when none are set. Does not price a case."""
    raw = load_tenant_profile_overrides(tenant_id).get("monitored_currency_codes")
    return list(raw) if isinstance(raw, list) else []


def monitored_timezones(tenant_id: str = "default") -> list[str]:
    """Time zones kept beside the reporting zone. Empty when none are set. Does not set today."""
    raw = load_tenant_profile_overrides(tenant_id).get("monitored_timezones")
    return list(raw) if isinstance(raw, list) else []


def require_reporting_timezone(tenant_id: str = "default") -> str:
    zone = reporting_timezone(tenant_id)
    if zone is None:
        raise ValueError("reporting_timezone_not_configured")
    return zone


def profit_reservation_margins(tenant_id: str = "default") -> dict[str, float] | None:
    """Customer margin, customer rebate and distributor margin for lineup profit, or None when not set."""
    raw = load_tenant_profile_overrides(tenant_id).get("profit_reservation_margins")
    return dict(raw) if isinstance(raw, dict) else None


def cpor_promotion_types(tenant_id: str = "default") -> tuple[str, ...]:
    """This tenant's CPOR promotion types, in saved order. Empty when not configured."""
    raw = load_tenant_profile_overrides(tenant_id).get("cpor_promotion_types")
    if not isinstance(raw, list):
        return ()
    return tuple(str(item) for item in raw)


def cpor_channels(tenant_id: str = "default") -> tuple[str, ...]:
    """This tenant's CPOR channels, in saved order. Empty when not configured."""
    raw = load_tenant_profile_overrides(tenant_id).get("cpor_channels")
    if not isinstance(raw, list):
        return ()
    return tuple(str(item) for item in raw)


def cpor_stock_promote_type(tenant_id: str = "default") -> str | None:
    """The promotion type a stock action writes, or None when the tenant has not set one.

    The name counts only when it is also one of the tenant's promotion types.
    """
    overrides = load_tenant_profile_overrides(tenant_id)
    name = overrides.get("cpor_stock_promote_type")
    if not isinstance(name, str) or not name.strip():
        return None
    types = overrides.get("cpor_promotion_types")
    if not isinstance(types, list) or name not in types:
        return None
    return name


def claims_back_negative_support(tenant_id: str | None = "default") -> bool:
    """True when this company claims support below zero back. Used by ``services/cpor/pivot.py`` only."""
    return load_tenant_profile_overrides(tenant_id or "default").get("claim_back_negative_support") == "on"


def tenants_claiming_back_negative_support() -> list[str]:
    """The same answer for SQL that reads several tenants: the profile file name of each such tenant
    (``stored_profile_name`` gives that name for a tenant id)."""
    return sorted(p.stem for p in _tenant_profiles_dir().glob("*.json") if claims_back_negative_support(p.stem))


def stored_profile_name(tenant_column: Any) -> Any:
    """``_tenant_profile_override_path``'s file name as SQL."""
    from sqlalchemy import func

    safe = func.regexp_replace(tenant_column, _TENANT_ID_SAFE_RE.pattern, "", "g")
    return func.coalesce(func.nullif(safe, ""), "default")


def sales_value_vat_basis(tenant_id: str = "default") -> str:
    raw = str(load_tenant_profile_overrides(tenant_id).get("sales_value_vat_basis") or DEFAULT_SALES_VALUE_VAT_BASIS).strip()
    return raw if raw in _TENANT_PROFILE_VALID_VALUES["sales_value_vat_basis"] else DEFAULT_SALES_VALUE_VAT_BASIS


def week_calendar(tenant_id: str = "default") -> str:
    """Tenant default week calendar (N-0111): ``monday_sunday`` unless set to ``none``."""
    overrides = load_tenant_profile_overrides(tenant_id)
    raw = str(overrides.get("week_calendar") or DEFAULT_WEEK_CALENDAR).strip()
    if raw not in _TENANT_PROFILE_VALID_VALUES["week_calendar"]:
        return DEFAULT_WEEK_CALENDAR
    return raw


def line_identifier_preference(tenant_id: str = "default") -> str:
    """Display identifier for a product line. Does not change stored keys or resolution."""
    overrides = load_tenant_profile_overrides(tenant_id)
    raw = str(overrides.get("line_identifier_preference") or LINE_IDENTIFIER_PREFERENCE).strip()
    if raw not in _TENANT_PROFILE_VALID_VALUES["line_identifier_preference"]:
        return LINE_IDENTIFIER_PREFERENCE
    return raw


def reporting_cadence(tenant_id: str = "default") -> str:
    overrides = load_tenant_profile_overrides(tenant_id)
    raw = str(overrides.get("reporting_cadence") or DEFAULT_REPORTING_CADENCE).strip()
    if raw not in _TENANT_PROFILE_VALID_VALUES["reporting_cadence"]:
        return DEFAULT_REPORTING_CADENCE
    return raw


def woc_min_velocity_days(tenant_id: str = "default") -> int:
    overrides = load_tenant_profile_overrides(tenant_id)
    raw = overrides.get("woc_min_velocity_days", DEFAULT_WOC_MIN_VELOCITY_DAYS)
    try:
        days = int(str(raw).strip())
    except (TypeError, ValueError):
        days = DEFAULT_WOC_MIN_VELOCITY_DAYS
    return max(WOC_MIN_VELOCITY_DAYS_LO, min(WOC_MIN_VELOCITY_DAYS_HI, days))


def reporting_today(tenant_id: str = "default") -> date | None:
    """Calendar date in the tenant reporting timezone, or None when no timezone is set."""
    from zoneinfo import ZoneInfo

    zone = reporting_timezone(tenant_id)
    if zone is None:
        return None
    return datetime.now(ZoneInfo(zone)).date()


def require_reporting_today(tenant_id: str = "default") -> date:
    """Today in the tenant reporting timezone; ``ValueError("reporting_timezone_not_configured")`` when unset."""
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo(require_reporting_timezone(tenant_id))).date()
