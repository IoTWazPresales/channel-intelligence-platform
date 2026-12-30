"""What the distributor of a CPOR case received, as the first suggestion for its product (Warren, 30 Dec 2026).

When several products share the name and the receipts of the case's distributor point to one, that one
is suggested first, with the reason in words. It is only a suggestion: a person confirms it, and what
history decides by itself, a person's earlier choice and the product already on the case stay ahead.

The matcher (D-068) says which products and codes are left for a name, and ``ReceivedProducts`` which
of them the distributor received: the steps every other import with a distributor takes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.services.imports.distributor_sales_inventory import ProductResolutionIndex
from app.services.imports.dsi_distributor_receipt_disambiguation import REASON_OVERLAP_REFINED
from app.services.imports.product_resolution_standard import (
    SLOT_SALES_MODEL,
    TieBreak,
    resolve_product_by_identifiers,
)
from app.services.imports.received_products import STEP_STOCK_PERIOD, Delivery, ReceivedProducts

#: ``VersionDecision.source`` of a suggestion made here.
BY_RECEIPTS = "received"


@dataclass(frozen=True, slots=True)
class ReceivedVersion:
    product_id: int
    reason: str


def _reason(pick: TieBreak, last: Delivery) -> str:
    month = f"{last.day:%B %Y}"
    did = f"received this version in {month}" if last.landed else f"was sent this version in {month}"
    if pick.step == STEP_STOCK_PERIOD:
        return f"This distributor {did}, and none of the others before the promotion started."
    if (pick.evidence or {}).get("reason") == REASON_OVERLAP_REFINED:
        return f"This distributor {did}. It received others too, but only this one was on its way when the promotion started."
    return f"This distributor {did}, and none of the others."


class ReceivedVersions:
    """The suggestions for one catalogue and one reading of the receipts. Each is worked out once."""

    def __init__(self, received: ReceivedProducts, index: ProductResolutionIndex) -> None:
        self.received, self.index = received, index
        self._left: dict[str, list[tuple[tuple[int, ...], tuple[str, ...]]]] = {}
        self._found: dict[tuple[str, int, date, date | None], ReceivedVersion | None] = {}

    def _what_is_left(self, token: str) -> list[tuple[tuple[int, ...], tuple[str, ...]]]:
        """The products and codes the matcher would ask a tie-break about. The same for every date."""
        left = self._left.get(token)
        if left is None:
            left = []

            def note(ids: tuple[int, ...], codes: tuple[str, ...]) -> None:
                left.append((ids, codes))

            resolve_product_by_identifiers(
                self.index, {SLOT_SALES_MODEL: token}, use_steward_alias=False, tie_break=note
            )
            self._left[token] = left
        return left

    def suggestion(
        self, token: str, distributor_id: int | None, start: date | None, end: date | None
    ) -> ReceivedVersion | None:
        choose = self.received.tie_break(distributor_id, start)
        if choose is None:
            return None
        key = (token, int(distributor_id), start, end)
        if key not in self._found:
            pick = next((p for ids, codes in self._what_is_left(token) if (p := choose(ids, codes))), None)
            # What was first sent after the promotion ended was not in it.
            last = self.received.last_delivery(distributor_id, pick, end or start) if pick else None
            self._found[key] = ReceivedVersion(pick.product_id, _reason(pick, last)) if last else None
        return self._found[key]
