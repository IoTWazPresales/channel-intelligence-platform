"""T1a: planning overview reads the lineup lines once (readiness + not-ready in one scan)."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from app.services import planning_overview as mod

from tests.value_rows import value_row


class _Result:
    def __init__(self, *, scalar=None, scalars=None, mapping=None):
        self._scalar = scalar
        self._scalars = scalars
        self._mapping = mapping

    def scalar(self):
        return self._scalar

    def scalars(self):
        m = MagicMock()
        m.all.return_value = list(self._scalars or [])
        return m

    def mappings(self):
        m = MagicMock()
        m.one.return_value = self._mapping
        m.all.return_value = self._mapping
        return m


def _lines(n, *, product=1, quarter="26Q1", terms=True, distributor=True):
    return {
        "period_label": quarter,
        "inferred_period_start": None,
        "product_id": product,
        "customer_id": 1,
        "has_terms": terms,
        "has_distributor": distributor,
        "lines": n,
        "plan_units": n * 50,
    }


LINE_ROWS = [
    _lines(65),
    _lines(10, product=2),  # a reserve but no cost
    _lines(5, quarter="26Q2"),  # the quarter has no values: Q1 values are not used
    _lines(12, terms=False),
    _lines(8, distributor=False),
]


def _db():
    results = [
        _Result(scalar="cip_test"),  # current_database()
        _Result(scalars=[1, 2]),  # reporting customer ids (the shared definition)
        _Result(scalar=3),  # active case count (reporting customers only)
        _Result(scalars=["26Q1", "26Q2"]),  # period labels
        _Result(mapping=LINE_ROWS),
        MagicMock(
            all=MagicMock(
                return_value=[
                    value_row(1, quarter="2026Q1", controlled_cost_amount=100),
                    value_row(2, quarter="2026Q1", reserve_total_pct=0.1),
                ]
            )
        ),
        _Result(mapping={"plan_lines": 10, "flagged": 2}),
    ]
    db = MagicMock()
    db.execute = AsyncMock(side_effect=results)
    return db


def test_not_ready_comes_from_the_single_line_scan():
    db = _db()
    execution = {
        "period": "26Q2",
        "fill_rate": 0.5,
        "planned_units_execution": 10.0,
        "shipped_units_in_plan": 5.0,
        "by_customer": [],
    }
    with patch.object(mod, "_shipped_vs_plan", AsyncMock(return_value=execution)):
        out = asyncio.run(mod.planning_overview(db, None))
    assert out["data_unavailable"] is False
    # One more read for the saved costs and reserves.
    # was 6 before T1a (a second full scan of the lines for "not ready"); +1 for the one
    # reporting-customer-ids read the reporting-only rule needs.
    assert db.execute.await_count == 7
    assert out["readiness_missing"] == 35
    assert out["readiness_ok"] == 65
    assert out["lines"] == 100
    assert out["economics_ok"] == 8
    assert out["fill_rate_pct"] == 50
