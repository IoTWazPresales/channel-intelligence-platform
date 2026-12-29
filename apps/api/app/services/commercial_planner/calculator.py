from __future__ import annotations

from dataclasses import dataclass

from app.services.profit_definition import compute_profit


@dataclass(frozen=True)
class CommercialCalcInputs:
    """A None rate, cost, reserve or split is unknown. Amounts that need it are then None too."""

    target_units: float
    target_srp_local: float
    promo_srp_local: float | None
    promo_mix_pct: float
    fx_plan_currency_per_cost_currency: float | None
    vat_rate_pct: float | None
    controlled_cost_amount: float | None
    customer_margin_pct: float
    customer_rebate_pct: float
    distributor_margin_pct: float
    reserve_total_pct: float | None
    promo_reserve_split_pct: float | None


@dataclass(frozen=True)
class CommercialCalcResult:
    calc_oem_sell_in_amount: float | None
    calc_distributor_net_amount: float | None
    calc_campaign_support_reserve_amount: float | None
    calc_non_campaign_reserve_amount: float | None
    calc_internal_gp_amount: float | None
    calc_customer_margin_input_pct: float
    calc_distributor_margin_input_pct: float
    flags: list[str]
    explanation: str


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 4)


def _shown(value: float | None) -> str:
    return "unknown" if value is None else f"{value:.2f}"


def compute_line_economics(inputs: CommercialCalcInputs) -> CommercialCalcResult:
    flags: list[str] = []
    promo_mix = min(max(inputs.promo_mix_pct, 0.0), 1.0)

    if inputs.target_units <= 0:
        flags.append("non_positive_target_units")
    if inputs.target_srp_local <= 0:
        flags.append("non_positive_target_srp")
    fx, vat, cost = inputs.fx_plan_currency_per_cost_currency, inputs.vat_rate_pct, inputs.controlled_cost_amount
    if fx is None:
        flags.append("missing_exchange_rate")
    elif fx <= 0:
        flags.append("invalid_fx_plan_currency_per_cost_currency")
    if vat is None:
        flags.append("vat_rate_not_configured")
    if cost is None or cost <= 0:
        flags.append("missing_or_invalid_controlled_cost")
    if inputs.customer_margin_pct + inputs.customer_rebate_pct + inputs.distributor_margin_pct >= 0.95:
        flags.append("impossible_margin_stack")
    if inputs.reserve_total_pct is None:
        flags.append("missing_reserve")
    elif inputs.promo_reserve_split_pct is None:
        flags.append("missing_promotion_share")
    if fx is None or vat is None:
        unknown = " and ".join(n for n, v in (("exchange rate", fx), ("VAT rate", vat)) if v is None)
        return CommercialCalcResult(
            calc_oem_sell_in_amount=None,
            calc_distributor_net_amount=None,
            calc_campaign_support_reserve_amount=None,
            calc_non_campaign_reserve_amount=None,
            calc_internal_gp_amount=None,
            calc_customer_margin_input_pct=round(inputs.customer_margin_pct, 4),
            calc_distributor_margin_input_pct=round(inputs.distributor_margin_pct, 4),
            flags=flags,
            explanation=f"Not priced: no {unknown}.",
        )

    promo_srp_local = inputs.promo_srp_local if inputs.promo_srp_local is not None else inputs.target_srp_local
    weighted_srp_local = (1.0 - promo_mix) * inputs.target_srp_local + promo_mix * promo_srp_local
    net_ex_vat_local = weighted_srp_local / (1.0 + max(vat, 0.0))

    channel_take_pct = inputs.customer_margin_pct + inputs.customer_rebate_pct + inputs.distributor_margin_pct
    sell_in_local = net_ex_vat_local * max(1.0 - channel_take_pct, 0.0)
    sell_in_econ = sell_in_local / max(fx, 1e-9)

    buy_price_econ = sell_in_econ * max(1.0 - inputs.distributor_margin_pct, 0.0)
    revenue_econ = sell_in_econ * inputs.target_units
    reserve_pool = promo_reserve = non_promo_reserve = None
    if inputs.reserve_total_pct is not None:
        reserve_pool = max(inputs.reserve_total_pct, 0.0) * revenue_econ
        if inputs.promo_reserve_split_pct is not None:
            promo_reserve = reserve_pool * min(max(inputs.promo_reserve_split_pct, 0.0), 1.0)
            non_promo_reserve = reserve_pool - promo_reserve

    # N-0080: one profit definition. Margin is OEM sell-in (the DAP the company invoices) minus
    # PM controlled cost. Distributor net already carries the distributor margin a second time,
    # so it is reported, not used as the margin base.
    internal_gp = None
    if cost is not None:
        internal_gp_per_unit = sell_in_econ - cost
        if sell_in_econ > 0 and cost > 0:
            margin = compute_profit(dap_per_unit=sell_in_econ, pm_controlled_cost=cost)
            internal_gp_per_unit = margin.margin_per_unit if margin.margin_per_unit is not None else internal_gp_per_unit
        if reserve_pool is not None:
            internal_gp = internal_gp_per_unit * inputs.target_units - reserve_pool
        if internal_gp_per_unit < 0:
            flags.append("margin_floor_breach")
    if reserve_pool is not None and reserve_pool > revenue_econ * 0.8:
        flags.append("reserve_breach")
    if sell_in_econ <= 0:
        flags.append("impossible_economics")

    explanation = (
        f"Weighted list/campaign price local {weighted_srp_local:.2f} -> ex-VAT {net_ex_vat_local:.2f}; "
        f"sell-in (economics currency) {sell_in_econ:.2f} after customer+rebate+distributor stack {channel_take_pct:.2%}. "
        f"Reserve split campaign-support / non-campaign {_shown(promo_reserve)}/{_shown(non_promo_reserve)}. "
        f"Margin vs PM controlled cost: sell-in (DAP) {sell_in_econ:.2f} - PM controlled cost "
        f"{_shown(cost)} per unit, less reserves."
    )
    return CommercialCalcResult(
        calc_oem_sell_in_amount=round(sell_in_econ, 4),
        calc_distributor_net_amount=round(buy_price_econ, 4),
        calc_campaign_support_reserve_amount=_rounded(promo_reserve),
        calc_non_campaign_reserve_amount=_rounded(non_promo_reserve),
        calc_internal_gp_amount=_rounded(internal_gp),
        calc_customer_margin_input_pct=round(inputs.customer_margin_pct, 4),
        calc_distributor_margin_input_pct=round(inputs.distributor_margin_pct, 4),
        flags=flags,
        explanation=explanation,
    )
