"""CPOR over-money-ceiling reapproval (Q-001 / BACKLOG-095).

When the tenant binding axis is money and spend exceeds the configured ceiling,
cases must be explicitly reapproved (confirm_over_budget_reapproval) before
approve/export can proceed under HARD_ENFORCE_BUDGET.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.cpor import CporCase, CporCaseLine
from app.services import commercial_tenant_profile as tenant_profile
from app.services.cpor.pivot import counted_ttl_support_usd

# Statuses whose planned support counts toward the money ceiling.
_COMMITTED_STATUSES = frozenset(
    {"proposed", "approved", "active", "ended", "settled"}
)


def case_support_usd(session: Session, case_id: int) -> float:
    """Sum planned support USD for a case's lines. Support below zero counts as zero."""
    rows = session.scalars(select(CporCaseLine).where(CporCaseLine.case_id == int(case_id))).all()
    tenant = session.scalar(select(CporCase.tenant_id).where(CporCase.id == int(case_id)))
    claims_back = tenant_profile.claims_back_negative_support(tenant)
    total = 0.0
    for line in rows:
        total += counted_ttl_support_usd(line, claims_back=claims_back) or 0.0
    return total


def portfolio_committed_usd(session: Session, *, include_case_id: int | None = None) -> float:
    """Sum support USD across cases in committed lifecycle statuses.

    When the budget ledger exists, this is the ledger draw. Draft and cancelled
    cases are not on that draw, because the ledger only holds ``commit`` rows once a
    case is approved. So the case being checked (``include_case_id``) is added at its
    own support when the ledger holds no draw row for it (commit, commit_adjust,
    release or consume: the kinds ``used_usd`` sums). A case with any of those rows,
    including a settled case with consume rows and no commit, is already in the draw
    and is not counted twice.
    """
    from app.services.budget_ledger import case_has_draw_rows, used_usd

    ledger = used_usd(session)
    if ledger is not None:
        if include_case_id is not None and not case_has_draw_rows(session, int(include_case_id)):
            return ledger + case_support_usd(session, int(include_case_id))
        return ledger
    return _portfolio_committed_from_cases(session, include_case_id=include_case_id)


def _portfolio_committed_from_cases(session: Session, *, include_case_id: int | None = None) -> float:
    """Sum support USD across cases in committed lifecycle statuses."""
    cases = session.scalars(
        select(CporCase).where(CporCase.status.in_(sorted(_COMMITTED_STATUSES)))
    ).all()
    total = 0.0
    seen = set()
    for case in cases:
        seen.add(int(case.id))
        total += case_support_usd(session, int(case.id))
    if include_case_id is not None and int(include_case_id) not in seen:
        total += case_support_usd(session, int(include_case_id))
    return total


def money_ceiling_usd() -> float | None:
    # Prefer live env/settings over module import-time snapshot.
    from app.services.commercial_tenant_profile import _env_float

    return _env_float("MONEY_CEILING_USD")


def evaluate_money_position(
    session: Session,
    *,
    case_id: int,
    include_this_case: bool = True,
) -> dict[str, Any]:
    """Explain money-ceiling position for a case (portfolio drawn vs tenant ceiling)."""
    ceiling = money_ceiling_usd()
    drawn = portfolio_committed_usd(
        session,
        include_case_id=int(case_id) if include_this_case else None,
    )
    case_usd = case_support_usd(session, int(case_id))
    over = bool(ceiling is not None and drawn > ceiling)
    case = session.get(CporCase, int(case_id))
    flagged = bool(case.needs_reapproval) if case is not None else False
    return {
        "binding_axis": tenant_profile.CONSTRAINT_AXIS,
        "over_budget_action": tenant_profile.OVER_BUDGET_ACTION,
        "hard_enforce": tenant_profile._env_bool("HARD_ENFORCE_BUDGET", True),
        "money_ceiling_usd": ceiling,
        "portfolio_committed_usd": round(drawn, 4),
        "case_support_usd": round(case_usd, 4),
        "money_over": over,
        "needs_reapproval": flagged,
        "status": (
            "over"
            if over
            else ("needs_reapproval" if flagged else ("ok" if ceiling else "no_ceiling_configured"))
        ),
    }


def should_require_reapproval(position: dict[str, Any]) -> bool:
    if tenant_profile.CONSTRAINT_AXIS not in ("money", "dual"):
        return False
    if tenant_profile.OVER_BUDGET_ACTION != "require_reapproval":
        return False
    return bool(position.get("money_over") or position.get("needs_reapproval"))


def apply_reapproval_flag(session: Session, case: CporCase, *, money_over: bool) -> bool:
    """Set needs_reapproval when money is over; return whether flag is now True."""
    if money_over and tenant_profile.CONSTRAINT_AXIS in ("money", "dual"):
        case.needs_reapproval = True
    return bool(case.needs_reapproval)


def gate_detail(position: dict[str, Any], *, action: str) -> dict[str, Any]:
    return {
        "message": (
            f"Money ceiling exceeded — case requires over-budget reapproval before {action}. "
            "Pass confirm_over_budget_reapproval=true to approve, or reduce support / raise ceiling."
            if action == "approve"
            else "Money ceiling / needs_reapproval — export blocked until case is reapproved."
        ),
        "remediation": "confirm_over_budget_reapproval",
        "budget": position,
    }
