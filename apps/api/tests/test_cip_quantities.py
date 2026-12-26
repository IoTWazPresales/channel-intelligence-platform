"""Filling the case estimate from the suggestion. The rule itself: unit/test_planner_signals.py.

A quantity somebody typed is never overwritten. Retired lines stay retired.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from app.db.session_sync import SessionLocal
from app.services.cpor.promo_plan_builder import SUGGESTED_QTY_KEY, _quantity_was_typed
from sqlalchemy import text


@pytest.mark.parametrize(
    "estimate,applied,typed",
    [(0, None, False), (12, None, True), (12, 12, False), (15, 12, True)],
)
def test_a_quantity_is_typed_unless_the_planner_put_it_there(estimate, applied, typed):
    evidence = None if applied is None else {"planner": {SUGGESTED_QTY_KEY: applied}}
    line = SimpleNamespace(estimate_qty=estimate, cost_evidence_json=evidence)
    assert _quantity_was_typed(line) is typed


def test_apply_skips_voided_and_split_lines_before_preview_and_write(monkeypatch):
    """A retired line keeps estimate 0 even when the suggestion for it would be positive."""
    import uuid
    from datetime import date

    import app.services.cpor.promo_plan_builder as builder
    import app.services.cpor.recompute as recompute
    from app.models.cpor import CporCase, CporCaseLine
    from app.models.dimensions import DimCustomer, DimProduct
    from sqlalchemy import select

    seen: list[date | None] = []

    def fake_draft(session, **kwargs):
        seen.append(kwargs["as_of"])
        return {
            "lines": [
                {
                    "seed_line_id": spec["seed_line_id"],
                    "product_id": spec["product_id"],
                    "suggested_estimate_qty": 40,
                    "quantity_evidence": {"blocks": False},
                    "flags": [],
                }
                for spec in (kwargs.get("line_specs") or [])
            ]
        }

    monkeypatch.setattr(builder, "build_promo_plan_draft", fake_draft)
    monkeypatch.setattr(recompute, "recompute_case_line", lambda *args, **kwargs: None)

    with SessionLocal() as session:
        name = session.execute(text("SELECT current_database()")).scalar()
        print("SELECT current_database()", name)
        assert name == "cip_test"
        customer_id = session.scalar(select(DimCustomer.id).limit(1))
        if customer_id is None:
            customer = DimCustomer(tenant_id="cip-qty", code=f"Q{uuid.uuid4().hex[:8]}", name="qty")
            session.add(customer)
            session.flush()
            customer_id = customer.id
        product_ids = list(session.scalars(select(DimProduct.id).limit(4)))
        while len(product_ids) < 4:
            product = DimProduct(
                tenant_id="cip-qty",
                sku=f"Q{uuid.uuid4().hex[:8]}",
                name="qty",
                is_active=True,
            )
            session.add(product)
            session.flush()
            product_ids.append(product.id)
        case = CporCase(
            currency_code="ZAR",
            case_code=f"W1C-VOID-{uuid.uuid4().hex[:8]}",
            customer_id=int(customer_id),
            promotion_type="Sell out PP",
            window_start=date(2026, 10, 5),
            window_end=date(2026, 10, 11),
            status="draft",
            channel="reseller",
        )
        session.add(case)
        session.flush()

        def make_line(product_id: int, qty: float, remark: str | None) -> CporCaseLine:
            return CporCaseLine(
                case_id=case.id,
                product_id=int(product_id),
                window_start=case.window_start,
                window_end=case.window_end,
                srp=100,
                vat_rate=0.15,
                dealer_margin_pct=0.1,
                estimate_qty=qty,
                remark=remark,
            )

        live = make_line(product_ids[0], 0, None)
        typed = make_line(product_ids[3], 4, None)
        voided = make_line(product_ids[1], 0, "[voided] retired")
        split = make_line(product_ids[2], 0, "[split into layers]")
        session.add_all([live, typed, voided, split])
        session.flush()
        preview = builder.preview_cip_quantities(session, case_id=int(case.id))
        preview_ids = {int(row["line_id"]) for row in preview["lines"]}
        assert int(live.id) in preview_ids
        assert int(voided.id) not in preview_ids
        assert int(split.id) not in preview_ids
        # A case that has started is judged on what was known before it.
        case.window_start = date(2020, 1, 6)
        builder.preview_cip_quantities(session, case_id=int(case.id))
        case.window_start = date(2999, 1, 1)
        builder.preview_cip_quantities(session, case_id=int(case.id))
        assert seen[-2:] == [date(2020, 1, 6), None]
        written = builder.apply_cip_quantities(session, case)
        written_ids = {int(row["line_id"]) for row in written["lines"]}
        assert float(voided.estimate_qty or 0) == 0.0
        assert float(split.estimate_qty or 0) == 0.0
        assert float(live.estimate_qty or 0) == 40.0
        assert float(typed.estimate_qty) == 4.0
        assert written["kept"] == [{"line_id": int(typed.id), "estimate_qty": 4.0}]
        # A second run may refresh its own figure, and still leaves the typed one.
        again = builder.apply_cip_quantities(session, case)
        assert [row["line_id"] for row in again["lines"]] == [int(live.id)]
        assert int(voided.id) not in written_ids
        assert int(split.id) not in written_ids
        session.rollback()


def test_apply_leaves_a_line_estimate_alone_when_sellthrough_gives_no_units(monkeypatch):
    """No sell-through units: the stored estimate stays and the response says why."""
    import uuid
    from datetime import date

    import app.services.cpor.promo_plan_builder as builder
    import app.services.cpor.recompute as recompute
    from app.models.cpor import CporCase, CporCaseLine
    from app.models.dimensions import DimCustomer, DimProduct
    from sqlalchemy import select

    def fake_draft(session, **kwargs):
        return {
            "lines": [
                {
                    "seed_line_id": spec["seed_line_id"],
                    "product_id": spec["product_id"],
                    "suggested_estimate_qty": None,
                    "quantity_evidence": {
                        "blocks": False,
                        "unavailable_reason": "no_sellthrough_units",
                    },
                    "flags": [],
                }
                for spec in (kwargs.get("line_specs") or [])
            ]
        }

    monkeypatch.setattr(builder, "build_promo_plan_draft", fake_draft)
    monkeypatch.setattr(recompute, "recompute_case_line", lambda *args, **kwargs: None)

    with SessionLocal() as session:
        name = session.execute(text("SELECT current_database()")).scalar()
        assert name == "cip_test"
        customer_id = session.scalar(select(DimCustomer.id).limit(1))
        if customer_id is None:
            customer = DimCustomer(tenant_id="cip-qty", code=f"Q{uuid.uuid4().hex[:8]}", name="qty")
            session.add(customer)
            session.flush()
            customer_id = customer.id
        product_id = session.scalar(select(DimProduct.id).limit(1))
        if product_id is None:
            product = DimProduct(
                tenant_id="cip-qty",
                sku=f"Q{uuid.uuid4().hex[:8]}",
                name="qty",
                is_active=True,
            )
            session.add(product)
            session.flush()
            product_id = product.id
        case = CporCase(
            currency_code="ZAR",
            case_code=f"W1C-NOUNITS-{uuid.uuid4().hex[:8]}",
            customer_id=int(customer_id),
            promotion_type="Sell out PP",
            window_start=date(2026, 10, 5),
            window_end=date(2026, 10, 11),
            status="draft",
            channel="reseller",
        )
        session.add(case)
        session.flush()
        line = CporCaseLine(
            case_id=case.id,
            product_id=int(product_id),
            window_start=case.window_start,
            window_end=case.window_end,
            srp=100,
            vat_rate=0.15,
            dealer_margin_pct=0.1,
            estimate_qty=7,
        )
        session.add(line)
        session.flush()
        written = builder.apply_cip_quantities(session, case)
        assert float(line.estimate_qty) == 7.0
        assert written["lines"] == []
        assert written["unavailable"] == [
            {"line_id": int(line.id), "reason": "no_sellthrough_units"}
        ]
        session.rollback()
