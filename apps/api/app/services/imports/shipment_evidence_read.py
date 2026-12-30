"""Read-source helpers for shipment evidence (Plan D current-state reads).

D4: the legacy ``CIP_SHIPMENT_BITEMPORAL_READ=0`` branch (reading the payload off ``shipment_evidence_line``) is gone, because the
line no longer carries a payload. Every read goes through the ``shipment_evidence_current`` view.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select
from sqlalchemy.sql import ColumnElement


#: What a distributor received (Warren 2026-10-28 and 2026-12-30): a shipment line without a ship confirm
#: date is unshipped, so nobody received it. Every step that asks what a distributor received takes the
#: rule and the day from here, never from the planned or promised date of an order.
SENT_DAY_SQL = "ship_confirm_date"
SENT_LINE_SQL = f"{SENT_DAY_SQL} IS NOT NULL"


def sent_line(model: Any) -> ColumnElement[bool]:
    """``SENT_LINE_SQL`` for a query on the model."""
    return model.ship_confirm_date.is_not(None)


def shipment_evidence_read_relation() -> str:
    """SQL relation for read paths (the current-state view)."""
    return "shipment_evidence_current"


def shipment_evidence_read_model():
    """ORM class for read queries."""
    from app.models.shipment_evidence_current import ShipmentEvidenceCurrent

    return ShipmentEvidenceCurrent


def apply_active_evidence_filter(stmt: Select, model=None) -> Select:
    """The current view already excludes superseded observations; nothing to add."""
    return stmt


def active_evidence_line_predicate(model=None) -> ColumnElement[bool] | None:
    """The current view already excludes superseded observations; no extra predicate."""
    return None
