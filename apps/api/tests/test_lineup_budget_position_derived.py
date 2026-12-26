"""Unit tests for lineup-derived budget position (no historical budget facts).

How each item is calculated is proved on real SQL in ``test_lineup_reservation_terms_db.py``.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from app.services.lineup.budget_position import (
    build_budget_position,
    normalize_period_label,
    period_label_sql_variants,
)


def _coverage(status: str, **skipped: int) -> dict:
    return {
        "status": status,
        "skipped": [{"reason": k, "items": n, "units": n} for k, n in skipped.items()],
    }


def test_normalize_period_label_variants():
    assert normalize_period_label("26Q2") == "2026Q2"
    assert normalize_period_label("2026 Q2") == "2026Q2"
    assert normalize_period_label("2026Q2") == "2026Q2"
    assert "26Q2" in period_label_sql_variants("2026Q2")
    assert "2026 Q2" in period_label_sql_variants("26Q2")


def test_build_budget_position_auto_derives_when_planned_empty(monkeypatch):
    db = AsyncMock()

    async def _fake_derive(*_a, **_k):
        return [{"product_id": 1, "reserved_amount": 100.0, "revenue": 1000.0}], _coverage("ok")

    monkeypatch.setattr(
        "app.services.lineup.budget_position.derive_planned_reservations_with_diagnostics",
        _fake_derive,
    )

    db.execute = AsyncMock(
        side_effect=[
            MagicMock(one=MagicMock(return_value=(25.0, 400.0, 3))),
            MagicMock(scalar=MagicMock(return_value=2)),
        ]
    )

    out = asyncio.run(build_budget_position(db, period_label="26Q2"))
    assert out["planned_from_lineup_derived"] is True
    assert out["tracks"]["money"]["planned_reservation_usd"] == 100.0
    assert out["tracks"]["money"]["drawn_cpor_usd"] == 25.0
    assert out["tracks"]["money"]["status"] == "ok"
    assert out["cpor_line_count"] == 3
    assert out["period_label_normalized"] == "2026Q2"


def test_build_budget_position_missing_sku_economics(monkeypatch):
    db = AsyncMock()

    async def _fake_derive(*_a, **_k):
        return [], _coverage("no_lineup")

    monkeypatch.setattr(
        "app.services.lineup.budget_position.derive_planned_reservations_with_diagnostics",
        _fake_derive,
    )

    db.execute = AsyncMock(
        side_effect=[
            MagicMock(one=MagicMock(return_value=(10.0, 100.0, 1))),
            MagicMock(scalar=MagicMock(return_value=0)),
        ]
    )

    out = asyncio.run(build_budget_position(db, period_label="2026Q2"))
    assert out["tracks"]["money"]["status"] == "missing_sku_economics"
    assert out["sku_assumption_count"] == 0


def test_build_budget_position_missing_srp_status(monkeypatch):
    db = AsyncMock()

    async def _fake_derive(*_a, **_k):
        return [], _coverage("not_configured", missing_srp=3)

    monkeypatch.setattr(
        "app.services.lineup.budget_position.derive_planned_reservations_with_diagnostics",
        _fake_derive,
    )

    db.execute = AsyncMock(
        side_effect=[
            MagicMock(one=MagicMock(return_value=(0.0, 0.0, 0))),
            MagicMock(scalar=MagicMock(return_value=5)),
        ]
    )

    out = asyncio.run(build_budget_position(db, period_label="2026Q2"))
    assert out["tracks"]["money"]["status"] == "missing_srp"
    assert out["reservation_coverage"]["skipped"][0]["items"] == 3
