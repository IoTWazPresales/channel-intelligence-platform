"""What the database already knows about the cases in a historical file, and what holds them.

A person's decision is read from ``cpor_case_event``, never from a list of case codes.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.cpor import CporCase, CporCaseEvent
from app.models.cpor_historical import ImportCporHistoricalStagingLine
from app.models.ingestion import ImportJob
from app.services.cpor.close_for_review import CLOSE_FOR_REVIEW_TRIGGER
from app.services.cpor.historical_import import case_rules as rules
from app.services.cpor.historical_import.resolve import historical_case_blockers, previous_product_reviews

IMPORT_EVENT = "historical_import"

# A person changed figures the import also writes. The file must not replace them.
_FIGURE_EDITS = frozenset(
    {
        "line_created",
        "line_patched",
        "line_voided",
        "line_split_layers",
        "cip_quantities_applied",
        "claim_evidence_imported",
    }
)
_HEADER_FIELDS = frozenset(
    {"case_name", "customer_id", "promotion_type", "window_start", "window_end", "channel"}
)


@dataclass
class CaseHistory:
    case: CporCase | None = None
    # The person's status change that still stands (no import has replaced it since).
    person_status: CporCaseEvent | None = None
    # The first figure or header edit a person made after the last import.
    person_edit: CporCaseEvent | None = None
    last_import: dict[str, Any] = field(default_factory=dict)


def read_history(events: list[CporCaseEvent]) -> CaseHistory:
    """``events`` in id order. An import that kept a person's status does not end that decision."""
    out = CaseHistory()
    for e in events:
        payload = e.payload_json if isinstance(e.payload_json, dict) else {}
        kind = str(e.event_type or "")
        if kind == IMPORT_EVENT:
            if not (payload.get("status") or {}).get("kept"):
                out.person_status = None
            out.person_edit = None
            out.last_import = payload
        elif kind.startswith("transition_"):
            automatic = payload.get("trigger") == CLOSE_FOR_REVIEW_TRIGGER
            out.person_status = None if automatic else e
        elif kind in _FIGURE_EDITS or (kind == "case_patched" and _HEADER_FIELDS & set(payload)):
            out.person_edit = out.person_edit or e
    return out


def load_histories(db: Session, codes: list[str]) -> dict[str, CaseHistory]:
    out: dict[str, CaseHistory] = {}
    for i in range(0, len(codes), 500):
        cases = {int(c.id): c for c in db.scalars(select(CporCase).where(CporCase.case_code.in_(codes[i : i + 500])))}
        events: dict[int, list[CporCaseEvent]] = defaultdict(list)
        for e in db.scalars(
            select(CporCaseEvent).where(CporCaseEvent.case_id.in_(list(cases))).order_by(CporCaseEvent.id)
        ):
            events[int(e.case_id)].append(e)
        for cid, case in cases.items():
            history = read_history(events[cid])
            history.case = case
            out[case.case_code] = history
    return out


@dataclass
class CaseCheck:
    code: str
    rows: list[Any]  # rows that would be loaded, in workbook order
    all_rows: list[Any]  # also the rows the file marks as not to load
    history: CaseHistory
    blockers: list[str]
    notes: list[str]  # plain reasons for the held case
    review: list[str]  # loaded, but a person should look


def _person(e: CporCaseEvent) -> str:
    when = f" on {e.created_at.date().isoformat()}" if e.created_at else ""
    return f"{f'user {e.actor}' if e.actor else 'a person'}{when}"


def review_notes(rows: list[Any], all_rows: list[Any], history: CaseHistory) -> list[str]:
    out = []
    status = rules.decide_status(all_rows)
    case = history.case
    if status.differs:
        out.append(
            f"The rows give different statuses ({status.describe()}). The least finished is {status.status}."
        )
    if history.person_status is not None and case is not None and case.status != status.status:
        out.append(
            f"The file says {status.status}, but {_person(history.person_status)} set the case to "
            f"{case.status}. That status is kept."
        )
    rates = rules.file_rates(rows)
    booked = case is not None and case.fx_booked_source is not None
    stored = rules.number(case.roe_snapshot, rules.RATE) if case is not None else None
    if len(rates) > 1:
        kept = f"The case keeps {rules.plain(stored)}" if stored is not None else "The case has no rate"
        out.append(
            f"The rows give different exchange rates ({', '.join(map(rules.plain, rates))}). "
            f"{kept}; each line keeps its own."
        )
    elif rates and booked and rates[0] != stored:
        out.append(f"The file gives rate {rules.plain(rates[0])}. The booked rate {rules.plain(stored)} is kept.")
    skipped = len(all_rows) - len(rows)
    if skipped:
        out.append(f"{skipped} row(s) are not loaded (under discussion, no status, or set aside).")
    for group in rules.group_rows(rows).values():
        if len(group) > 1 and rules.LinePlan(values={}, rows=group).exact_copies:
            out.append(
                f"{', '.join(rules.row_label(r) for r in group)} include exact copies. Their quantities are added."
            )
    return out


def _products(rows: list[Any]) -> set[tuple[str, int | None]]:
    return {((r.sales_model_token or "").strip(), r.resolved_product_id) for r in rows}


def _history_key(history: CaseHistory) -> tuple[Any, ...]:
    """Everything of the history that a check reads. Events are never changed after they are written."""
    case, status, edit = history.case, history.person_status, history.person_edit
    return (
        case and (case.id, case.origin, case.status, case.fx_booked_source, case.roe_snapshot),
        status and status.id,
        edit and edit.id,
    )


def check_cases(
    db: Session,
    job: ImportJob,
    staged: list[ImportCporHistoricalStagingLine],
    product_reviews: Iterable[tuple[str, int]] | None = None,
    known: dict[str, tuple[tuple[Any, ...], CaseCheck]] | None = None,
) -> dict[str, CaseCheck]:
    """Every case of the job that has a row to load. Summary and apply both use this.

    ``known``: earlier checks to reuse and add to. A case is checked again when one of its rows was
    read again (a row object stands for one version of the row), or what CIP has for it changed.
    """
    meta = (job.staged_metadata or {}).get("cpor_historical") or {}
    ordered = rules.in_workbook_order(staged, meta.get("sheet_order"))
    by_case: dict[str, list[Any]] = defaultdict(list)
    for row in ordered:
        code = (row.case_code or "").strip()
        if code:
            by_case[code].append(row)
    if product_reviews is None:
        product_reviews = previous_product_reviews(db, job, [r for r in ordered if not r.skip_apply])
    recheck = set(product_reviews)
    codes = sorted(code for code, rows in by_case.items() if any(not r.skip_apply for r in rows))
    histories = load_histories(db, codes)
    out = {}
    for code in codes:
        all_rows = by_case[code]
        rows = [r for r in all_rows if not r.skip_apply]
        history = histories.get(code) or CaseHistory()
        seen = (tuple(all_rows), _history_key(history), frozenset(recheck & _products(rows)) if recheck else None)
        earlier = known.get(code) if known is not None else None
        if earlier is not None and earlier[0] == seen:
            out[code] = replace(earlier[1], history=history)
            continue
        blockers = set(historical_case_blockers(rows, recheck))
        notes = []
        if "duplicate_line_grain" in blockers:
            notes += rules.describe_line_conflicts(rows)
        if "multiple_customers" in blockers:
            notes.append(rules.describe_multiple_customers(rows))
        if history.case is not None and (history.case.origin or "native") != "historical_import":
            blockers.add("native_collision")
        elif history.person_edit is not None:
            blockers.add("edited_in_cip")
            notes.append(
                f"{_person(history.person_edit).capitalize()} changed this case in CIP after the last import. "
                "The file does not replace those changes."
            )
        if rules.decide_status(all_rows).status is None:
            blockers.add("status_unknown")
        out[code] = CaseCheck(
            code, rows, all_rows, history, sorted(blockers), notes, review_notes(rows, all_rows, history)
        )
        if known is not None:
            known[code] = (seen, replace(out[code], history=CaseHistory()))
    return out
