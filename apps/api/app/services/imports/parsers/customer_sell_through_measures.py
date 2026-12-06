"""CST unit ↔ total measure derivation (generic — any customer / layout).

When a report exposes a *line total* (sell amount, cost amount, SOH value) but not
the per-unit figure — or the reverse — derive the missing side using the matching
quantity:

* sell: ``unit_sell_price`` ↔ ``total_sell_amount`` via ``units_sold``
* cost: ``unit_cost`` ↔ ``total_cost_amount`` via ``units_sold``
* SOH value: ``unit_mac`` (preferred) / ``unit_cost`` ↔ ``total_soh_value`` via ``reported_soh``

Totals are not persisted on staging columns; they are recorded under
``raw_row_payload['_cst_derived']`` for audit. Unit fields remain the stored grain.
"""

from __future__ import annotations

from typing import Any


def _safe_div(total: float, qty: float) -> float | None:
    if qty == 0:
        return None
    try:
        return float(total) / float(qty)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _safe_mul(unit: float, qty: float) -> float | None:
    try:
        return float(unit) * float(qty)
    except (TypeError, ValueError):
        return None


def apply_unit_total_derivation(row: dict[str, Any]) -> dict[str, Any]:
    """Mutate *and* return ``row`` filling missing unit/total sides both ways."""
    derived: dict[str, Any] = {}
    units = row.get("units_sold")
    soh = row.get("reported_soh")

    unit_sell = row.get("unit_sell_price")
    total_sell = row.get("total_sell_amount")
    if unit_sell is None and total_sell is not None and units is not None:
        got = _safe_div(float(total_sell), float(units))
        if got is not None:
            row["unit_sell_price"] = got
            derived["unit_sell_price_from_total"] = True
    elif total_sell is None and unit_sell is not None and units is not None:
        got = _safe_mul(float(unit_sell), float(units))
        if got is not None:
            row["total_sell_amount"] = got
            derived["total_sell_amount_from_unit"] = True

    unit_cost = row.get("unit_cost")
    total_cost = row.get("total_cost_amount")
    if unit_cost is None and total_cost is not None and units is not None:
        got = _safe_div(float(total_cost), float(units))
        if got is not None:
            row["unit_cost"] = got
            derived["unit_cost_from_total"] = True
    elif total_cost is None and unit_cost is not None and units is not None:
        got = _safe_mul(float(unit_cost), float(units))
        if got is not None:
            row["total_cost_amount"] = got
            derived["total_cost_amount_from_unit"] = True

    # SOH value uses stock qty, not sell units. Prefer unit_mac, else unit_cost.
    total_soh = row.get("total_soh_value")
    unit_mac = row.get("unit_mac")
    if total_soh is not None and soh is not None and unit_mac is None:
        got = _safe_div(float(total_soh), float(soh))
        if got is not None:
            row["unit_mac"] = got
            derived["unit_mac_from_total_soh"] = True
            if row.get("unit_cost") is None:
                row["unit_cost"] = got
                derived["unit_cost_from_total_soh"] = True
    if row.get("total_soh_value") is None and soh is not None:
        mac = row.get("unit_mac") if row.get("unit_mac") is not None else row.get("unit_cost")
        if mac is not None:
            got = _safe_mul(float(mac), float(soh))
            if got is not None:
                row["total_soh_value"] = got
                derived["total_soh_value_from_unit"] = True

    # A total the file gave is recorded even when nothing was derived from it: the realised unit
    # price (revenue / units) reads it after the totals leave the row.
    if derived or any(row.get(k) is not None for k in ("total_sell_amount", "total_cost_amount", "total_soh_value")):
        payload = row.get("raw_row_payload")
        if not isinstance(payload, dict):
            payload = {}
            row["raw_row_payload"] = payload
        audit = dict(payload.get("_cst_derived") or {})
        audit.update(derived)
        for key in ("total_sell_amount", "total_cost_amount", "total_soh_value"):
            if row.get(key) is not None:
                audit[key] = row.get(key)
        payload["_cst_derived"] = audit

    # Drop ephemeral total keys from the row dict before ORM insert (staging has no cols).
    row.pop("total_sell_amount", None)
    row.pop("total_cost_amount", None)
    row.pop("total_soh_value", None)
    return row


def apply_unit_total_derivation_many(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [apply_unit_total_derivation(r) for r in rows]


# ---------------------------------------------------------------- money with the VAT basis in the name
#
# Warren 2026-12-04: the column-mapping step offers every money figure as a pair, ex VAT and incl VAT.
# A layout maps what the file has; the system derives the rest. Storage keeps one basis per row
# (``vat_basis``) on the basis-less columns, so every reader that converts by ``vat_basis`` keeps
# working. The other basis comes only from the tenant VAT rate; with no rate nothing is converted and
# the row is flagged ``vat_rate_not_configured``.

VAT_BASES: tuple[str, str] = ("ex_vat", "inc_vat")
# The money figures, in the order the mapping step shows them.
MONEY_FIELDS: tuple[str, ...] = (
    "unit_cost",
    "unit_sell_price",
    "unit_promo_price",
    "total_cost_amount",
    "total_sell_amount",
    "total_soh_value",
    "unit_mac",
)
FLAG_VAT_RATE_NOT_CONFIGURED = "vat_rate_not_configured"
FLAG_VAT_BASIS_MISMATCH = "vat_basis_mismatch"
MONEY_AUDIT_KEY = "_cst_money"


def money_target(field: str, basis: str) -> str:
    """The mapping target for a money figure on one basis: ``unit_cost_ex_vat``, ``unit_cost_inc_vat``."""
    return f"{field}_{basis}"


PAIRED_MONEY_TARGETS: dict[str, tuple[str, str]] = {
    money_target(f, b): (f, b) for f in MONEY_FIELDS for b in VAT_BASES
}


def normalize_vat_basis(raw: Any) -> str | None:
    """``ex_vat`` / ``inc_vat`` from a stored basis, else None (the readers' own reading of it)."""
    text = str(raw or "").strip().lower()
    if text.startswith("inc"):
        return "inc_vat"
    if text.startswith("ex"):
        return "ex_vat"
    return None


def other_basis(basis: str) -> str:
    return "inc_vat" if basis == "ex_vat" else "ex_vat"


def convert_basis(value: float, *, from_basis: str, to_basis: str, vat_rate: float) -> float:
    if from_basis == to_basis:
        return float(value)
    if from_basis == "ex_vat":
        return float(value) * (1.0 + float(vat_rate))
    return float(value) / (1.0 + float(vat_rate))


def carry_over_money_targets(field_mapping: dict[str, str] | None, customer_basis: str) -> dict[str, str]:
    """A layout's mapping with each basis-less money target moved to its pair on ``customer_basis``.

    The basis a file's money was read on today is the customer's ``vat_basis``, so the carried-over
    mapping loads exactly as before until a steward reviews it.
    """
    basis = normalize_vat_basis(customer_basis) or "ex_vat"
    out: dict[str, str] = {}
    for header, target in (field_mapping or {}).items():
        out[header] = money_target(target, basis) if target in MONEY_FIELDS else target
    return out


def split_money_mapping(
    field_mapping: dict[str, Any] | None, customer_basis: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(parse mapping, money spec)`` for a job's mapping.

    The parse mapping names basis-less fields only (what every structure parser reads). The money
    spec records, per money field, the basis its column is on and, when the layout maps the same
    figure on both bases, the second column (read from the row's payload) as a cross-check::

        {"bases": {"unit_sell_price": "inc_vat", ...},
         "checks": {"unit_sell_price": {"column": "Price ex", "basis": "ex_vat"}}}

    A basis-less money target (an older layout) is on ``customer_basis``. Of two columns for one
    figure, the one on ``customer_basis`` is stored and the other checks it.
    """
    basis_default = normalize_vat_basis(customer_basis) or "ex_vat"
    by_field: dict[str, list[tuple[str, str]]] = {}
    parse_mapping: dict[str, Any] = {}
    for header, target in (field_mapping or {}).items():
        if isinstance(target, str) and target in PAIRED_MONEY_TARGETS:
            field, basis = PAIRED_MONEY_TARGETS[target]
            by_field.setdefault(field, []).append((str(header), basis))
        elif isinstance(target, str) and target in MONEY_FIELDS:
            by_field.setdefault(target, []).append((str(header), basis_default))
        else:
            parse_mapping[header] = target
    bases: dict[str, str] = {}
    checks: dict[str, dict[str, str]] = {}
    for field, cols in by_field.items():
        on_customer = [c for c in cols if c[1] == basis_default]
        stored = on_customer[0] if on_customer else cols[0]
        parse_mapping[stored[0]] = field
        bases[field] = stored[1]
        other = next((c for c in cols if c[1] != stored[1]), None)
        if other is not None:
            checks[field] = {"column": other[0], "basis": other[1]}
    return parse_mapping, {"bases": bases, "checks": checks, "customer_basis": basis_default}


def _decimals(value: float) -> int:
    text = repr(float(value))
    if "e" in text or "E" in text:
        return 4
    frac = text.split(".", 1)[1] if "." in text else ""
    frac = frac.rstrip("0")
    return min(len(frac), 4)


def _half_step(value: float) -> float:
    """Half of the last decimal place a figure was given to (its rounding)."""
    return 0.5 * 10 ** (-_decimals(value))


def _payload_number(payload: dict[str, Any], column: str) -> float | None:
    from app.services.imports.parsers.customer_sell_through_flat import _parse_decimal

    if column in payload:
        return _parse_decimal(payload.get(column))
    low = column.strip().lower()
    for key, val in payload.items():
        if str(key).strip().lower() == low:
            return _parse_decimal(val)
    return None


def finalize_cst_money(
    row: dict[str, Any],
    *,
    money_spec: dict[str, Any] | None,
    vat_rate: float | None,
) -> dict[str, Any]:
    """Settle a parsed row's money on one basis, check the other basis, and work out promo.

    Runs after the parser (which has already derived unit <-> total, recording mapped totals under
    ``raw_row_payload['_cst_derived']``). Sets ``vat_basis``, ``realised_unit_price``,
    ``unit_promo_price`` and ``on_promo``; records what it did under ``raw_row_payload['_cst_money']``.
    Never guesses a rate: with none, a figure on the other basis is not loaded and the row is
    flagged ``vat_rate_not_configured``.
    """
    spec = money_spec or {}
    field_bases: dict[str, str] = dict(spec.get("bases") or {})
    customer_basis = normalize_vat_basis(spec.get("customer_basis")) or "ex_vat"
    payload = row.get("raw_row_payload")
    if not isinstance(payload, dict):
        payload = {}
        row["raw_row_payload"] = payload
    derived = payload.get("_cst_derived") if isinstance(payload.get("_cst_derived"), dict) else {}

    def basis_of(field: str) -> str:
        return field_bases.get(field) or customer_basis

    # The basis each stored unit figure is on: its own column's, or the total it was derived from.
    stored_basis: dict[str, str] = {
        "unit_sell_price": basis_of("total_sell_amount") if derived.get("unit_sell_price_from_total") else basis_of("unit_sell_price"),
        "unit_cost": (
            basis_of("total_cost_amount")
            if derived.get("unit_cost_from_total")
            else basis_of("total_soh_value")
            if derived.get("unit_cost_from_total_soh")
            else basis_of("unit_cost")
        ),
        "unit_mac": basis_of("total_soh_value") if derived.get("unit_mac_from_total_soh") else basis_of("unit_mac"),
        "unit_promo_price": basis_of("unit_promo_price"),
    }
    present = {f: row.get(f) for f in stored_basis if row.get(f) is not None}
    bases_present = {stored_basis[f] for f in present}
    row_basis = next(iter(bases_present)) if len(bases_present) == 1 else customer_basis

    flags: list[str] = []
    audit: dict[str, Any] = {"vat_basis": row_basis}
    other_values: dict[str, float] = {}
    not_loaded: dict[str, dict[str, Any]] = {}
    for field, value in present.items():
        src = stored_basis[field]
        if src == row_basis:
            if vat_rate is not None:
                other_values[field] = round(
                    convert_basis(value, from_basis=src, to_basis=other_basis(src), vat_rate=vat_rate), 4
                )
            continue
        if vat_rate is None:
            not_loaded[field] = {"value": value, "basis": src}
            row[field] = None
            continue
        row[field] = round(convert_basis(value, from_basis=src, to_basis=row_basis, vat_rate=vat_rate), 4)
        other_values[field] = float(value)
        audit.setdefault("converted", {})[field] = {"from": src, "value": value}
    if any(row.get(f) is not None for f in stored_basis) and vat_rate is None:
        flags.append(FLAG_VAT_RATE_NOT_CONFIGURED)
    if other_values:
        audit["other_basis"] = {"basis": other_basis(row_basis), "values": other_values}
    if not_loaded:
        audit["not_loaded"] = not_loaded

    # Both bases mapped for one figure: the second column checks the stored one.
    checks: dict[str, Any] = {}
    for field, chk in (spec.get("checks") or {}).items():
        if not isinstance(chk, dict) or not chk.get("column"):
            continue
        other_val = _payload_number(payload, str(chk["column"]))
        mine = row.get(field) if field in stored_basis else None
        if mine is None and field in ("total_sell_amount", "total_cost_amount", "total_soh_value"):
            mine = derived.get(field) if not derived.get(f"{field}_from_unit") else None
            mine_basis = basis_of(field)
        else:
            mine_basis = row_basis
        if other_val is None or mine is None:
            continue
        if vat_rate is None:
            checks[field] = {"status": "not_checked", "reason": FLAG_VAT_RATE_NOT_CONFIGURED}
            continue
        expected = convert_basis(float(mine), from_basis=mine_basis, to_basis=str(chk.get("basis")), vat_rate=vat_rate)
        tolerance = _half_step(other_val) + _half_step(float(mine)) * (1.0 + float(vat_rate))
        ok = abs(expected - other_val) <= tolerance + 1e-9
        checks[field] = {"status": "agrees" if ok else "differs", "expected": round(expected, 4), "file": other_val}
        if not ok and FLAG_VAT_BASIS_MISMATCH not in flags:
            flags.append(FLAG_VAT_BASIS_MISMATCH)
    if checks:
        audit["checks"] = checks

    # Promo, from the data only. Realised price needs revenue the file gave (not one derived from
    # the unit price) and units; the regular price must be the file's own, not revenue / units.
    units = row.get("units_sold")
    revenue = derived.get("total_sell_amount") if not derived.get("total_sell_amount_from_unit") else None
    realised = None
    if revenue is not None and units not in (None, 0):
        try:
            realised = float(revenue) / float(units)
        except (TypeError, ValueError, ZeroDivisionError):
            realised = None
        if realised is not None and basis_of("total_sell_amount") != row_basis:
            realised = (
                convert_basis(realised, from_basis=basis_of("total_sell_amount"), to_basis=row_basis, vat_rate=vat_rate)
                if vat_rate is not None
                else None
            )
    row["realised_unit_price"] = round(realised, 4) if realised is not None else None
    regular = row.get("unit_sell_price") if not derived.get("unit_sell_price_from_total") else None
    promo = row.get("unit_promo_price")
    on_promo: bool | None = None
    if promo is not None and float(promo) <= 0:
        # A promo price of 0 (or less) is the file saying there is no promo, not a price.
        audit["promo_price_not_a_price"] = promo
        row["unit_promo_price"] = None
        promo = None
        on_promo = False
    if realised is not None and regular is not None:
        on_promo = realised < float(regular) - _half_step(float(regular))
        audit["promo_from"] = "realised_vs_regular"
    elif promo is not None and row.get("unit_sell_price") is not None:
        sell = float(row["unit_sell_price"])
        on_promo = float(promo) < sell - _half_step(sell)
        audit["promo_from"] = "promo_vs_selling"
    row["on_promo"] = on_promo
    row["vat_basis"] = row_basis
    if flags:
        audit["flags"] = flags
    payload[MONEY_AUDIT_KEY] = audit
    return row
