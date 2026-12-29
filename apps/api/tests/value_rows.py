"""Rows as ``quarter_values`` reads them, for tests that fake the database."""

from __future__ import annotations

from typing import Any


def value_row(product_id: int, *, quarter: str | None = None, customer_id: int | None = None, **values: Any) -> tuple:
    """One saved row. Values not given are empty."""
    from app.services.commercial_planner import quarter_values as qv

    known = {
        "id": product_id,
        "product_id": product_id,
        "period_label": quarter,
        "customer_id": customer_id,
        "controlled_cost_currency_code": "USD",
        **values,
    }
    return tuple(known.pop(c.key, None) for c in qv._COLUMNS)
