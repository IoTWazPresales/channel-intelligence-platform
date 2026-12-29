"""B2 profit line with embedded reservation + two commercial treatments.

Q-002 interim: reservation is **derived** from SKU economics (`reserve_total_pct` ×
revenue), not an explicit workbook column. Hard enforcement deferred (domain §1.8).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.services.commercial_planner.lineup_pricing import (
    LineupPricingInputs,
    compute_lineup_pricing,
)

DEFAULT_NORMAL_PRICE_SHARE = 0.5  # domain §1.10 nominal 50/50 volume split


@dataclass(frozen=True)
class TreatmentSplit:
    normal_price_units: float
    discount_units: float
    normal_price_share: float


def split_volume_treatments(
    net_requirement_units: float,
    *,
    normal_price_share: float = DEFAULT_NORMAL_PRICE_SHARE,
) -> TreatmentSplit:
    """Volume split into normal-price vs discount stock (not a cost split)."""
    share = min(max(float(normal_price_share), 0.0), 1.0)
    units = max(0.0, float(net_requirement_units))
    normal = round(units * share, 4)
    discount = round(units - normal, 4)
    return TreatmentSplit(
        normal_price_units=normal,
        discount_units=discount,
        normal_price_share=share,
    )


def compute_profit_with_reservation(
    *,
    net_requirement_units: float,
    target_srp_local: float,
    promo_srp_local: float | None,
    controlled_cost_amount: float | None,
    reserve_total_pct: float,
    promo_reserve_split_pct: float | None,
    customer_margin_pct: float,
    customer_rebate_pct: float,
    distributor_margin_pct: float,
    vat_rate_pct: float,
    fx_plan_currency_per_cost_currency: float,
    import_tax_pct: float = 0.0,
    normal_price_share: float = DEFAULT_NORMAL_PRICE_SHARE,
) -> dict[str, Any]:
    """Profit + embedded reservation for a line-up quantity.

    Sell-in is the DAP of the line-up price chain (``lineup_pricing``): dealer margin, rebate and
    distributor margin are taken off one after the other, as the line-up workbook does. They are
    never added together (Warren 2026-12-26). The margins are the customer's and distributor's own
    terms; see ``reservation_terms``. When the chain cannot be calculated every amount is ``None``
    and ``flags`` says why. A zero is never returned in place of an unknown.

    The reservation does not need the cost: without one only the gross profit is ``None``. Without a
    promotion share the total is known and its two parts are ``None``.
    """
    from app.services import commercial_tenant_profile as tenant_profile

    units = float(net_requirement_units)
    treatments = split_volume_treatments(units, normal_price_share=normal_price_share)
    promo_srp = target_srp_local if promo_srp_local is None else promo_srp_local
    share = treatments.normal_price_share
    weighted_srp = share * float(target_srp_local) + (1.0 - share) * float(promo_srp)
    pricing = compute_lineup_pricing(
        LineupPricingInputs(
            srp_inc_vat_local=weighted_srp,
            vat_rate_pct=float(vat_rate_pct),
            dealer_margin_pct=float(customer_margin_pct),
            rebate_pct=float(customer_rebate_pct),
            distributor_margin_pct=float(distributor_margin_pct),
            import_tax_pct=float(import_tax_pct),
            roe_local_per_cost_currency=float(fx_plan_currency_per_cost_currency),
            controlled_cost_amount=controlled_cost_amount,
            quantity_units=units,
        )
    )
    sell_in = pricing.calc_dap_cost_currency if pricing.calc_dap_cost_currency > 0 else None
    campaign = non_campaign = total = gross_profit = support_pct = None
    if sell_in is not None:
        revenue = sell_in * units
        total = max(float(reserve_total_pct), 0.0) * revenue
        if promo_reserve_split_pct is not None:
            campaign = total * min(max(float(promo_reserve_split_pct), 0.0), 1.0)
            non_campaign = total - campaign
        if pricing.calc_profit_per_unit is not None:
            gross_profit = round(pricing.calc_profit_per_unit * units - total, 4)
        support_pct = total / revenue if revenue > 0 else None

    def _money(value: float | None) -> float | None:
        return None if value is None else round(value, 4)

    return {
        "net_requirement_units": units,
        "treatments": {
            "normal_price_units": treatments.normal_price_units,
            "discount_units": treatments.discount_units,
            "normal_price_share": share,
            "note": "Volume split; nominal 50/50 — actual follows profit expectation",
        },
        "pm_bottom": None if controlled_cost_amount is None else float(controlled_cost_amount),
        "planned_srp_local": float(target_srp_local),
        "promo_srp_local": float(promo_srp_local) if promo_srp_local is not None else None,
        "oem_sell_in_per_unit": sell_in,
        "internal_gp_amount": gross_profit,
        "reservation": {
            "source": tenant_profile.RESERVATION_SOURCE,
            "campaign_support": _money(campaign),
            "non_campaign": _money(non_campaign),
            "total": _money(total),
            "support_pct_of_sell_in": support_pct,
            "hard_enforce": bool(tenant_profile.HARD_ENFORCE_BUDGET),
        },
        "flags": pricing.flags,
        "explanation": pricing.explanation,
    }
