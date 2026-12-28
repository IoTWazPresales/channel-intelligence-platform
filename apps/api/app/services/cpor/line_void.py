"""Take a case line out, or put it back. The row and all its figures stay; nothing is deleted.

A voided line counts nowhere (``db/case_line_scope.py``). It keeps who, when and why, and the case
event keeps the same after a restore. No commit here.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, undefer

from app.db.case_line_scope import INCLUDE_VOIDED
from app.models.cpor import CporCase, CporCaseEvent, CporCaseLine
from app.services.budget_ledger import reverse_line_amounts
from app.services.cpor.lifecycle import EDITABLE_STATUSES

VOIDED, RESTORED = "line_voided", "line_restored"
_KEY = ("product_id", "distributor_id", "pod_quarter", "window_start", "split_no")


class LineVoidRefused(Exception):
    """The reason is plain text for the screen."""


def lines_with_voided(session: Session, case_id: int) -> list[CporCaseLine]:
    return list(
        session.scalars(
            select(CporCaseLine)
            .where(CporCaseLine.case_id == int(case_id))
            .options(undefer(CporCaseLine.file_status))
            .order_by(CporCaseLine.id)
            .execution_options(**INCLUDE_VOIDED)
        )
    )


def get_line(session: Session, case: CporCase, line_id: int) -> CporCaseLine | None:
    """A line of this case, voided or not. None when it is not on the case or not this person's."""
    return session.scalar(
        select(CporCaseLine)
        .where(CporCaseLine.id == int(line_id), CporCaseLine.case_id == case.id)
        .execution_options(**INCLUDE_VOIDED)
    )


def can_void(case: CporCase) -> bool:
    """A case made in CIP follows the same rule as every other line edit. A historical case has no
    draft step, so a wrong line in it can be taken out in any status."""
    return case.status in EDITABLE_STATUSES or getattr(case, "origin", None) == "historical_import"


def void_line(
    session: Session,
    case: CporCase,
    line: CporCaseLine,
    *,
    reason: str,
    actor: str,
    trail: dict[str, Any] | None = None,
) -> None:
    reason = (reason or "").strip()
    if not reason:
        raise LineVoidRefused("Give a reason for voiding this line.")
    if line.voided_at is not None:
        raise LineVoidRefused("This line is already voided.")
    if not can_void(case):
        raise LineVoidRefused(f"Lines not editable in status={case.status}")
    line.voided_at, line.voided_by, line.void_reason = datetime.now(timezone.utc), actor[:128], reason
    reverse_line_amounts(session, line, actor=actor)
    _record(session, line, VOIDED, actor, reason, trail)


def restore_line(
    session: Session,
    case: CporCase,
    line: CporCaseLine,
    *,
    actor: str,
    reason: str | None = None,
    trail: dict[str, Any] | None = None,
) -> None:
    if line.voided_at is None:
        raise LineVoidRefused("This line is not voided.")
    if not can_void(case):
        raise LineVoidRefused(f"Lines not editable in status={case.status}")
    # The unique key treats an empty distributor or quarter as different every time; so does this.
    if None not in [getattr(line, k) for k in _KEY]:
        taken = session.scalar(
            select(CporCaseLine.id).where(
                CporCaseLine.case_id == case.id,
                CporCaseLine.id != line.id,
                *(getattr(CporCaseLine, k) == getattr(line, k) for k in _KEY),
            )
        )
        if taken is not None:
            raise LineVoidRefused(
                "Another line now has the same product, distributor, POD quarter and start date. "
                "Void that line first."
            )
    _record(session, line, RESTORED, actor, (reason or "").strip() or None, trail)
    line.voided_at = line.voided_by = line.void_reason = None
    reverse_line_amounts(session, line, actor=actor, restore=True)
    session.flush()


def _record(
    session: Session, line: CporCaseLine, kind: str, actor: str, reason: str | None, trail: dict[str, Any] | None
) -> None:
    session.add(
        CporCaseEvent(
            case_id=line.case_id,
            event_type=kind,
            actor=actor,
            payload_json={
                "line_id": int(line.id),
                "reason": reason,
                # The figures were not touched, so the next import may still update the live lines.
                "figures_kept": True,
                "voided_by": line.voided_by,
                "voided_at": line.voided_at.isoformat() if line.voided_at else None,
                **(trail or {}),
            },
        )
    )
    session.flush()
