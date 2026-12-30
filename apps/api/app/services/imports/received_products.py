"""What each distributor received, to choose between products a row's codes leave open (D-068).

For every import whose rows name a distributor (Warren 2026-12-29): when several products are left,
what that distributor received comes before the catalogue dates. Two steps, each only among the
products left:

1. ``receipts``: only one of them was ever received, or only one was on its way or arrived on the date;
2. ``stock_period``: only one of them had been shipped to this distributor by the date.

Loaded at most once per file, and only when a row needs it: no query per row.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.services.imports.product_resolution_standard import TieBreak, TieBreaker

STEP_RECEIPTS = "receipts"
STEP_STOCK_PERIOD = "stock_period"


@dataclass(frozen=True, slots=True)
class Delivery:
    """The day a product landed at the distributor, or was sent when the landing is not known by then."""

    day: date
    landed: bool


class ReceivedProducts:
    """One file's receipts. Without a session it opens a short one of its own when first asked."""

    def __init__(self, session: Session | None = None, receipt_lines: list[Any] | None = None) -> None:
        """``receipt_lines``: already read, see ``load_shipments_and_receipts``."""
        self._session = session
        self._lines = receipt_lines
        self._loaded: tuple[Any, Any, dict[int, str]] | None = None

    def read_now(self) -> ReceivedProducts:
        """Read everything and let go of the session, for whoever keeps this longer than one file."""
        self._load()
        self._session = self._lines = None
        return self

    def still_holds_for(self, names: dict[int, str]) -> bool:
        """Whether the distributors read then still have the same names. New ones are added."""
        known = self._load()[2]
        if any(names.get(i) != name for i, name in known.items()):
            return False
        known.update(names)
        return True

    def last_delivery(self, distributor_id: int, pick: TieBreak, until: date) -> Delivery | None:
        """The last delivery of a picked product up to ``until``; None when it was first sent later."""
        from app.services.imports.dsi_distributor_receipt_disambiguation import _sales_model_key_from_token

        receipts, periods, names = self._load()
        name = names.get(int(distributor_id))
        if name is None:
            return None
        if pick.step == STEP_STOCK_PERIOD:
            window = periods.distributor_window(name, pick.product_id)
            return Delivery(window.first_ship, False) if window and window.first_ship <= until else None
        key = _sales_model_key_from_token((pick.evidence or {}).get("code"))
        sent = [d for d in receipts.lines_for_scope(name, key).get(pick.product_id, ()) if d.ship_date <= until]
        landed = [d.pod_date for d in sent if d.arrived and d.pod_date and d.pod_date <= until]
        if landed:
            return Delivery(max(landed), True)
        return Delivery(max(d.ship_date for d in sent), False) if sent else None

    def _load(self) -> tuple[Any, Any, dict[int, str]]:
        if self._loaded is None:
            if self._session is not None:
                self._loaded = _read(self._session, self._lines)
            else:
                from app.db.session_sync import SessionLocal

                with SessionLocal() as session:
                    self._loaded = _read(session, self._lines)
        return self._loaded

    def tie_break(self, distributor_id: int | None, as_of: date | None) -> TieBreaker | None:
        """The tie-break of one row; None when the row names no distributor or has no date."""
        if distributor_id is None or as_of is None:
            return None

        def choose(ids: tuple[int, ...], codes: tuple[str, ...]) -> TieBreak | None:
            return self._choose(int(distributor_id), as_of, ids, codes)

        return choose

    def _choose(
        self, distributor_id: int, as_of: date, ids: tuple[int, ...], codes: tuple[str, ...]
    ) -> TieBreak | None:
        from app.services.imports.dsi_distributor_receipt_disambiguation import try_receipt_disambiguate_product
        from app.services.imports.dsi_temporal_supersession import try_temporal_supersession_product

        receipts, periods, names = self._load()
        asked: dict[str, Any] = {
            "distributor_id": distributor_id,
            "dist_id_to_canonical": names,
            "eligible_product_ids": list(ids),
            "evidence_date": as_of,
            "ambiguous_eligible": {"product_ids": list(ids)},
        }
        for code in codes:
            found = try_receipt_disambiguate_product(receipts, raw_product_token=code, **asked)
            if found.product_id is not None:
                return TieBreak(int(found.product_id), STEP_RECEIPTS, {"code": code, "reason": found.resolve_reason})
        period = try_temporal_supersession_product(periods, **asked)
        if period.product_id is not None:
            return TieBreak(int(period.product_id), STEP_STOCK_PERIOD, {"reason": period.resolve_reason})
        return None


def _read(session: Session, lines: list[Any] | None) -> tuple[Any, Any, dict[int, str]]:
    from app.services.imports.dsi_distributor_receipt_disambiguation import DistributorReceiptProductIndex
    from app.services.imports.dsi_temporal_supersession import ProductShipmentWindowIndex
    from app.services.imports.provisional_entity_consolidation import build_distributor_id_to_canonical_key

    names = build_distributor_id_to_canonical_key(session)
    receipts = (
        DistributorReceiptProductIndex.load(session, names)
        if lines is None
        else DistributorReceiptProductIndex.from_rows(lines, names)
    )
    return receipts, ProductShipmentWindowIndex.load(session, names), names
