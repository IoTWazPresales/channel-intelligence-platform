"""CPOR server-side recompute path (spec §3 — never trust client math).

Writes dealer_price / support_unit / ttl_support / support_usd / ttl_support_usd
(and ttl_result / ttl_result_usd when result_qty present) onto cpor_case_line.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.cpor import CporCase, CporCaseEvent, CporCaseLine
from app.services.cpor.config import STORAGE_QUANTIZE
from app.services.cpor.line_file_values import line_rate, not_in_file_flags
from app.services.cpor.waterfall import (
    compute_dealer_price,
    compute_line_waterfall,
    compute_support_usd,
    compute_ttl_result,
    compute_ttl_support,
    compute_ttl_usd,
    quantize_money,
)


def _q(value) -> float | None:
    if value is None:
        return None
    return float(quantize_money(Decimal(str(value)), STORAGE_QUANTIZE))  # a kept figure can be a float


# What a caller can change on a line. ``RATE`` is the exchange rate of the case.
RATE = "rate"
PRICE_INPUTS = frozenset({"srp", "vat_rate", "dealer_margin_pct", "cost_basis"})
LINE_INPUTS = PRICE_INPUTS | {"estimate_qty", "result_qty"}
_FIGURES = (
    "dealer_price",
    "support_unit",
    "ttl_support",
    "support_usd",
    "ttl_result",
    "ttl_support_usd",
    "ttl_result_usd",
)
_TOTALS = (("ttl_support_usd", "ttl_support", "estimate_qty"), ("ttl_result_usd", "ttl_result", "result_qty"))


def changed_inputs(line: CporCaseLine, new: dict[str, Any]) -> frozenset[str]:
    """Which of these new values differ from the line. Ask before they are set on it."""

    def differs(name: str) -> bool:
        old, value = getattr(line, name), new[name]
        return (old is None) != (value is None) or (old is not None and float(old) != float(value))

    return frozenset(name for name in LINE_INPUTS & set(new) if differs(name))


def _calculated_below_zero(line: CporCaseLine, channel: str) -> tuple[Decimal, Decimal] | None:
    """New inputs on a line with support below zero: the new dealer price and support per unit, not
    rounded, when the cost is still lower. None: support is due now, use the waterfall."""
    if line.cost_basis is None:
        return None
    price = compute_dealer_price(line.srp, line.vat_rate, line.dealer_margin_pct, channel=channel)
    raw = Decimal(str(line.cost_basis)) - price
    return (price, raw) if raw < 0 else None


def _from_file_support(line: CporCaseLine, rate: Any, flags: list[str]) -> dict[str, Any]:
    """An imported line whose file gave no SRP or margin has no waterfall. The file's dealer price
    and support per unit stay; only the totals follow the quantities. Without a support per unit
    every stored figure stays."""
    out = {name: getattr(line, name) for name in _FIGURES}
    if line.support_unit is not None:
        support_usd, rate_flags = compute_support_usd(line.support_unit, rate)
        ttl_support = compute_ttl_support(line.support_unit, line.estimate_qty)
        ttl_result = compute_ttl_result(line.support_unit, line.result_qty)
        out.update(
            ttl_support=ttl_support,
            ttl_result=ttl_result,
            support_usd=support_usd,
            ttl_support_usd=compute_ttl_usd(ttl_support, rate),
            ttl_result_usd=compute_ttl_usd(ttl_result, rate),
        )
        flags = [*flags, *rate_flags]
    return {**out, "flags": flags}


def _below_zero_figures(
    line: CporCaseLine,
    rate: Any,
    flags: list[str],
    changed: frozenset[str],
    calculated: tuple[Decimal, Decimal] | None = None,
) -> dict[str, Any]:
    """The stored figures of a line below zero, as they are. A file's totals are more exact than its
    support per unit, so working one out again would change it. Only a figure whose own input changed
    follows. A USD figure that is empty is filled when there is a rate. ``calculated``: a new dealer
    price and support per unit; like the waterfall, only the stored figures are rounded."""
    out: dict[str, Any] = {name: getattr(line, name) for name in _FIGURES}
    if calculated:
        out["dealer_price"], out["support_unit"] = calculated
    unit = out["support_unit"]
    if unit is None:  # the file gave USD only: the USD total follows its quantity, a local total follows that
        for usd, local, quantity in _TOTALS:
            if quantity in changed and out["support_usd"] is not None:
                value = getattr(line, quantity)
                out[usd] = None if value is None else Decimal(str(out["support_usd"])) * Decimal(str(value))
                if out[local] is not None and rate:
                    out[local] = None if value is None else out[usd] * Decimal(str(rate))
        return {**out, "flags": flags}
    support_usd, rate_flags = compute_support_usd(unit, rate)
    if RATE in changed or out["support_usd"] is None:
        out["support_usd"] = support_usd
    if "estimate_qty" in changed:
        out["ttl_support"] = compute_ttl_support(unit, line.estimate_qty)
    if "result_qty" in changed:
        out["ttl_result"] = compute_ttl_result(unit, line.result_qty)
    for usd, local, quantity in _TOTALS:
        if RATE in changed or quantity in changed or out[usd] is None:
            out[usd] = compute_ttl_usd(out[local], rate)
    return {**out, "flags": [*flags, *rate_flags]}


def recompute_case_line(
    session: Session,
    line: CporCaseLine,
    *,
    case: CporCase | None = None,
    actor: str | None = None,
    write_event: bool = False,
    changed_input: Iterable[str] = (),
) -> dict[str, Any]:
    """Recompute one line from stored inputs. Returns values + flags (FLAG ≠ BLOCK).

    ``changed_input``: what the caller changed, from ``LINE_INPUTS`` and ``RATE``. It matters for a
    line with stored support below zero, which counts as zero where it is used (``pivot.py``): its
    stored figures stay, and only the ones with a changed input follow. With a new price, margin, VAT
    or cost the support is calculated again and stays visible when it is still below zero.
    """
    case = case or session.get(CporCase, line.case_id)
    if case is None:
        raise ValueError(f"cpor_case id={line.case_id} not found for line id={line.id}")

    rate = line_rate(line, case.roe_snapshot)
    missing = not_in_file_flags(line)
    inputs = frozenset(changed_input)
    unit = line.support_unit if line.support_unit is not None else line.support_usd
    below_zero = unit is not None and float(unit) < 0
    calculated = None
    if below_zero and inputs & PRICE_INPUTS and not missing:
        calculated = _calculated_below_zero(line, case.channel or "reseller")
        below_zero = calculated is not None
        inputs = LINE_INPUTS | {RATE}  # another support per unit: every figure follows
    keep = bool(missing) or below_zero
    if below_zero:
        result = _below_zero_figures(line, rate, missing, inputs, calculated)
    elif keep:
        result = _from_file_support(line, rate, missing)
    else:
        result = compute_line_waterfall(
            srp=line.srp,
            vat_rate=line.vat_rate,
            dealer_margin_pct=line.dealer_margin_pct,
            cost_basis=line.cost_basis,
            estimate_qty=line.estimate_qty,
            result_qty=line.result_qty,
            case_roe=rate,
            channel=case.channel or "reseller",
        )

    changed: dict[str, Any] = {}
    line.dealer_price = _q(result["dealer_price"])
    changed["dealer_price"] = line.dealer_price

    if result["support_unit"] is None and not keep:
        line.support_unit = None
        line.ttl_support = None
        line.support_usd = None
        line.ttl_result = None
        line.ttl_support_usd = None
        line.ttl_result_usd = None
    else:
        line.support_unit = _q(result["support_unit"])
        line.ttl_support = _q(result["ttl_support"])
        line.support_usd = _q(result["support_usd"])
        line.ttl_result = _q(result["ttl_result"]) if result["ttl_result"] is not None else None
        line.ttl_support_usd = (
            _q(result["ttl_support_usd"]) if result.get("ttl_support_usd") is not None else None
        )
        line.ttl_result_usd = (
            _q(result["ttl_result_usd"]) if result.get("ttl_result_usd") is not None else None
        )
        changed.update(
            {
                "support_unit": line.support_unit,
                "ttl_support": line.ttl_support,
                "support_usd": line.support_usd,
                "ttl_result": line.ttl_result,
                "ttl_support_usd": line.ttl_support_usd,
                "ttl_result_usd": line.ttl_result_usd,
            }
        )

    session.add(line)

    if write_event:
        session.add(
            CporCaseEvent(
                case_id=case.id,
                event_type="recomputed",
                actor=actor,
                payload_json={"line_id": line.id, "changed": changed, "flags": result["flags"]},
            )
        )

    return {
        "line_id": line.id,
        "case_id": case.id,
        "values": {
            "dealer_price": line.dealer_price,
            "support_unit": line.support_unit,
            "ttl_support": line.ttl_support,
            "support_usd": line.support_usd,
            "ttl_result": line.ttl_result,
            "ttl_support_usd": line.ttl_support_usd,
            "ttl_result_usd": line.ttl_result_usd,
        },
        "full_precision": {
            "dealer_price": str(result["dealer_price"]) if result["dealer_price"] is not None else None,
            "support_unit": str(result["support_unit"]) if result["support_unit"] is not None else None,
            "ttl_support": str(result["ttl_support"]) if result["ttl_support"] is not None else None,
            "ttl_result": str(result["ttl_result"]) if result["ttl_result"] is not None else None,
            "support_usd": str(result["support_usd"]) if result["support_usd"] is not None else None,
            "ttl_support_usd": (
                str(result["ttl_support_usd"]) if result.get("ttl_support_usd") is not None else None
            ),
            "ttl_result_usd": (
                str(result["ttl_result_usd"]) if result.get("ttl_result_usd") is not None else None
            ),
        },
        "flags": list(result["flags"]),
    }


def recompute_case(
    session: Session,
    case: CporCase,
    *,
    actor: str | None = None,
    changed_input: Iterable[str] = (),
) -> dict[str, Any]:
    """Recompute all lines on a case; one recomputed event for the whole call."""
    lines = list(
        session.scalars(select(CporCaseLine).where(CporCaseLine.case_id == case.id)).all()
    )
    reports: list[dict[str, Any]] = []
    all_flags: list[str] = []
    for line in lines:
        rep = recompute_case_line(session, line, case=case, write_event=False, changed_input=changed_input)
        reports.append(rep)
        all_flags.extend(rep["flags"])

    session.add(
        CporCaseEvent(
            case_id=case.id,
            event_type="recomputed",
            actor=actor,
            payload_json={
                "line_count": len(reports),
                "line_ids": [r["line_id"] for r in reports],
                "flags": sorted(set(all_flags)),
            },
        )
    )
    return {"case_id": case.id, "lines": reports, "flags": sorted(set(all_flags))}
