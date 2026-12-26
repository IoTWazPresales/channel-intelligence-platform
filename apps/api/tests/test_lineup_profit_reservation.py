"""B2-02 profit/reservation + treatment split unit tests."""

from __future__ import annotations

from app.services.lineup.profit_reservation import (
    compute_profit_with_reservation,
    split_volume_treatments,
)


def test_treatment_split_5050():
    t = split_volume_treatments(100)
    assert t.normal_price_units == 50.0
    assert t.discount_units == 50.0


def test_profit_reservation_derived_q002():
    out = compute_profit_with_reservation(
        net_requirement_units=100,
        target_srp_local=1000,
        promo_srp_local=900,
        controlled_cost_amount=400,
        reserve_total_pct=0.10,
        promo_reserve_split_pct=0.5,
        # Warren 2026-11-27 decisions: margins come from the tenant profile, never a code default.
        customer_margin_pct=0.12,
        customer_rebate_pct=0.03,
        distributor_margin_pct=0.08,
        fx_plan_currency_per_cost_currency=1.0,
        # Explicit calculation input. The product no longer implies a VAT rate (R-05).
        vat_rate_pct=0.2,
    )
    assert out["reservation"]["source"] == "derived_from_profit"
    assert out["reservation"]["hard_enforce"] is True
    # (1000 + 900) / 2 = 950 incl VAT, x 0.88 x 0.97 x 0.92 one after the other, x 10% x 100 units.
    assert abs(out["reservation"]["total"] - 950 / 1.2 * 0.88 * 0.97 * 0.92 * 10) < 0.01
    assert out["treatments"]["normal_price_units"] == 50.0
    assert out["pm_bottom"] == 400.0


def test_inputs_that_cannot_be_calculated_give_no_amount_never_zero():
    out = compute_profit_with_reservation(
        net_requirement_units=100,
        target_srp_local=1000,
        promo_srp_local=None,
        controlled_cost_amount=400,
        reserve_total_pct=0.10,
        promo_reserve_split_pct=0.5,
        customer_margin_pct=0.12,
        customer_rebate_pct=0.03,
        distributor_margin_pct=0.08,
        fx_plan_currency_per_cost_currency=0,
        vat_rate_pct=0.2,
    )
    assert out["reservation"]["total"] is None and out["oem_sell_in_per_unit"] is None
    assert "invalid_roe" in out["flags"]
