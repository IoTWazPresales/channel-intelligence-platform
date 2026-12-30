"""The customers of a CPOR case.

Each line holds its own customer. ``CporCase.customer_id`` is the case's first customer: the only one
for almost every case. A case with several stays one case, and every name is shown.

Readers that need a customer per figure use ``CporCaseLine.customer_id``, so the customers of a case
always add up to the case.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable

from sqlalchemy import and_, exists, func, or_, select, true
from sqlalchemy.orm import Session

from app.core.my_accounts import account_view, request_account_view_ids, request_my_account_ids
from app.db.case_line_scope import case_has_customer
from app.models.cpor import CporCase, CporCaseLine
from app.models.dimensions import DimCustomer
from app.services.commercial_planner.quarter_values import quarter_of
from app.services.cpor.pivot import (
    SUPPORT_FIGURES,
    claims_back_by_tenant,
    counted_support,
    counted_support_sql,
    no_support_due,
    no_support_due_sql,
)

SHARED_CASE_MESSAGE = (
    "This case has lines of more than one customer. {what} would show each customer the other's lines."
)


def line_customer_id(line: Any, case: Any) -> int | None:
    """The line's own customer. A line not stored yet belongs to the case's customer."""
    own = getattr(line, "customer_id", None)
    value = own if own is not None else getattr(case, "customer_id", None)
    return int(value) if value is not None else None


def promotion_quarter(line: Any, case: Any) -> str | None:
    """The quarter the promotion starts in: the line's own start date, else the case's."""
    start = getattr(line, "window_start", None) or getattr(case, "window_start", None)
    return quarter_of(start=start)


def case_of_customer(customer_id: int) -> Any:
    """Case predicate: the case has at least one line of this customer, or is this customer's."""
    return case_has_customer(CporCase, CporCaseLine, lambda column: column == int(customer_id))


def case_of_customers(condition: Any) -> Any:
    return case_has_customer(CporCase, CporCaseLine, condition)


def case_customer_ids(case: Any, lines: Iterable[Any]) -> list[int]:
    """The case's own customer first, then the others by name order of appearance."""
    found = list(dict.fromkeys(c for c in (line_customer_id(line, case) for line in lines) if c is not None))
    own = getattr(case, "customer_id", None)
    if not found:
        return [int(own)] if own is not None else []
    return sorted(found, key=lambda c: c != own)


_SUMS = ("estimate_qty", "result_qty", "ttl_support", "ttl_support_usd", "ttl_result")


def _total(values: Iterable[Any]) -> Any:
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def _shares_of(lines: Iterable[Any], tenant_of: dict[int, str | None]) -> list[tuple[Any, ...]]:
    """The same rows as the query below, from lines that are already loaded."""
    groups: dict[tuple[int, int], list[Any]] = defaultdict(list)
    for line in lines:
        if line.voided_at is None:
            groups[(int(line.case_id), int(line.customer_id))].append(line)
    claims_back_of = claims_back_by_tenant()
    rows = []
    for (case_id, customer_id), group in groups.items():
        back = claims_back_of(tenant_of.get(case_id))
        none_due = [ln for ln in group if no_support_due(ln, claims_back=back)]
        rows.append(
            (
                case_id,
                customer_id,
                len(group),
                *(
                    _total(counted_support(ln, f, claims_back=back) if f in SUPPORT_FIGURES else getattr(ln, f) for ln in group)
                    for f in _SUMS
                ),
                len(none_due),
                _total(ln.ttl_support for ln in none_due),
            )
        )
    return rows


def load_case_customers(
    session: Session, cases: list[Any], *, lines: Iterable[Any] | None = None
) -> dict[int, list[dict[str, Any]]]:
    """Per case: each customer with its share of the case. The shares add up to the case.

    A case with no line yet gives its own customer with nothing on it. ``lines``: all lines of the
    cases, when the caller has them already. Support below zero counts as zero (``pivot.py``);
    ``no_support_due_lines`` and ``no_support_due_calculated`` say how many lines and what was calculated.
    """
    if not cases:
        return {}
    none_due = no_support_due_sql(CporCaseLine)
    rows = _shares_of(lines, {int(c.id): c.tenant_id for c in cases}) if lines is not None else session.execute(
        select(
            CporCaseLine.case_id,
            CporCaseLine.customer_id,
            func.count(CporCaseLine.id),
            func.sum(CporCaseLine.estimate_qty),
            func.sum(CporCaseLine.result_qty),
            *(func.sum(counted_support_sql(CporCaseLine, f)) for f in ("ttl_support", "ttl_support_usd", "ttl_result")),
            func.count(CporCaseLine.id).filter(none_due),
            func.sum(CporCaseLine.ttl_support).filter(none_due),
        )
        .where(CporCaseLine.case_id.in_([int(c.id) for c in cases]))
        .group_by(CporCaseLine.case_id, CporCaseLine.customer_id)
    ).all()
    by_case: dict[int, list[Any]] = defaultdict(list)
    for row in rows:
        by_case[int(row[0])].append(row)
    ids = {int(r[1]) for r in rows} | {int(c.customer_id) for c in cases if int(c.id) not in by_case}
    names = {
        int(i): (code, name)
        for i, code, name in session.execute(
            select(DimCustomer.id, DimCustomer.code, DimCustomer.name).where(DimCustomer.id.in_(ids))
        )
    }
    out: dict[int, list[dict[str, Any]]] = {}
    for case in cases:
        own = by_case.get(int(case.id)) or [(case.id, case.customer_id, 0, None, None, None, None, None, 0, None)]
        own.sort(key=lambda r: (int(r[1]) != int(case.customer_id), (names.get(int(r[1])) or ("", ""))[1] or ""))
        out[int(case.id)] = [
            {
                "customer_id": int(cid),
                "customer_code": (names.get(int(cid)) or (None, None))[0],
                "customer_name": (names.get(int(cid)) or (None, None))[1],
                "line_count": int(n),
                "estimate_qty": _float(planned),
                "result_qty": _float(result),
                "ttl_support_zar": _float(support),
                "ttl_support_usd": _float(support_usd),
                "ttl_result": _float(result_amount),
                "no_support_due_lines": int(none_due_lines),
                "no_support_due_calculated": _float(calculated),
            }
            for _case, cid, n, planned, result, support, support_usd, result_amount, none_due_lines, calculated in own
        ]
    return out


def _float(value: Any) -> float | None:
    return float(value) if value is not None else None


def shown_customer(customers: list[dict[str, Any]]) -> dict[str, Any]:
    """The case's customer fields for a screen or a file: every name, none hidden."""
    return {
        "customer_id": customers[0]["customer_id"] if customers else None,
        "customer_name": ", ".join(str(c["customer_name"]) for c in customers if c["customer_name"]) or None,
        "customer_code": ", ".join(str(c["customer_code"]) for c in customers if c["customer_code"]) or None,
    }


def case_visible(session: Session, case: CporCase) -> bool:
    """False when My accounts is on and the case has nothing of those customers."""
    with account_view():
        if not request_my_account_ids.get():
            return True
        return session.scalar(select(CporCase.id).where(CporCase.id == case.id)) is not None


def line_visible(line: Any) -> bool:
    ids = request_my_account_ids.get() or request_account_view_ids.get()
    return not ids or getattr(line, "customer_id", None) in ids


def payment_visible(payment: Any, *, shared_case: bool) -> bool:
    """A payment of another customer is never shown. One that names no customer is held back on a
    case that also has lines of customers this person does not see."""
    ids = request_my_account_ids.get() or request_account_view_ids.get()
    if not ids:
        return True
    customer = getattr(payment, "customer_id", None)
    return customer in ids if customer is not None else not shared_case


def payments_shown() -> Any:
    """The same rule as SQL, for lists of payments. A payment without a customer and without a case
    of this person's customers is not shown."""
    from app.models.cpor_payment import CporPaymentEvidence as Paid

    ids = request_my_account_ids.get() or request_account_view_ids.get()
    if not ids:
        return true()
    mine = sorted(ids)
    case, line = CporCase.__table__, CporCaseLine.__table__  # tables: no other filter is added
    live = and_(line.c.case_id == case.c.id, line.c.voided_at.is_(None))
    own_case = (
        exists()
        .where(
            or_(case.c.id == Paid.case_id, and_(Paid.case_id.is_(None), case.c.case_code == Paid.external_case_code)),
            or_(
                exists().where(live, line.c.customer_id.in_(mine)).correlate(case),
                and_(~exists().where(live).correlate(case), case.c.customer_id.in_(mine)),
            ),
            ~exists().where(live, line.c.customer_id.not_in(mine)).correlate(case),
        )
        .correlate(Paid)
    )
    return or_(Paid.customer_id.in_(mine), and_(Paid.customer_id.is_(None), own_case))


def cases_with_hidden_lines(session: Session, case_ids: Iterable[int]) -> set[int]:
    """Cases that also have lines of a customer this person's My accounts leaves out.

    What names no customer (an event, a stored export, an unlabelled payment) is held back there.
    """
    ids = request_my_account_ids.get() or request_account_view_ids.get()
    if not ids:
        return set()
    line = CporCaseLine.__table__  # the table, so the account filter is not added
    return {
        int(c)
        for c in session.scalars(
            select(line.c.case_id)
            .where(
                line.c.case_id.in_([int(c) for c in case_ids]),
                line.c.voided_at.is_(None),
                line.c.customer_id.not_in(sorted(ids)),
            )
            .distinct()
        )
    }


def require_single_customer(session: Session, case: CporCase, what: str) -> None:
    """A document for one customer cannot be made from a case that has lines of several."""
    n = session.scalar(
        select(func.count(func.distinct(CporCaseLine.customer_id))).where(CporCaseLine.case_id == case.id)
    )
    if int(n or 0) > 1:
        raise ValueError(SHARED_CASE_MESSAGE.format(what=what))
