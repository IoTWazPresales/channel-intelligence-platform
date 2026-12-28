"""Which CPOR case lines a read sees. One rule for every ORM select, so no reader can forget it.

- A voided line does not count. Only a read that says ``INCLUDE_VOIDED`` gets it (the case screen's
  list of voided lines, void and restore, and the historical import's matching).
- While My accounts is on for the request, only the lines of those customers are read, and only the
  cases that have one. A case with several customers shows a limited person their own part.

The query model reads tables, not mapped classes; it states the same rule in ``query/model/rules.py``.

One shape is not covered: ``select(func.sum(CporCaseLine.x).filter(...))`` with nothing else that
names the line. Add ``.select_from(CporCaseLine)`` there.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import event, select
from sqlalchemy.orm import Session, with_loader_criteria

INCLUDE_VOIDED = {"cpor_include_voided_lines": True}


def case_has_customer(case_cls: Any, line_cls: Any, condition: Any) -> Any:
    """Case predicate: ``condition(column)`` holds for the case's customer or for one of its lines."""
    line, case = line_cls.__table__.alias(), case_cls.__table__.alias()
    # One list from two indexed reads. "customer is X or id in (...)" makes the database read every case.
    return case_cls.id.in_(
        select(case.c.id)
        .where(condition(case.c.customer_id))
        .union(select(line.c.case_id).where(condition(line.c.customer_id), line.c.voided_at.is_(None)))
    )


def install_case_line_scope(case_cls: Any, line_cls: Any) -> None:
    from app.core.my_accounts import account_predicate, request_my_account_ids

    counts = with_loader_criteria(line_cls, line_cls.voided_at.is_(None), include_aliases=True)

    @event.listens_for(Session, "do_orm_execute")
    def _scope_case_lines(state: Any) -> None:
        if not state.is_select or state.is_column_load:
            return
        options = []
        if not state.execution_options.get("cpor_include_voided_lines"):
            options.append(counts)
        if request_my_account_ids.get():
            options += [
                with_loader_criteria(line_cls, account_predicate(line_cls.customer_id), include_aliases=True),
                with_loader_criteria(
                    case_cls, case_has_customer(case_cls, line_cls, account_predicate), include_aliases=True
                ),
            ]
        if options:
            state.statement = state.statement.options(*options)
