"""What the database already knows about the cases in a historical file, and what holds them.

A person's decision is read from ``cpor_case_event``, never from a list of case codes.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.cpor import CporCase, CporCaseEvent, CporCaseLine
from app.models.cpor_historical import ImportCporHistoricalStagingLine
from app.models.ingestion import ImportJob
from app.services.cpor.close_for_review import CLOSE_FOR_REVIEW_TRIGGER
from app.services.cpor.historical_import import case_rules as rules
from app.services.cpor.historical_import.ignored_names import (
    NAME_FIELDS,
    ignored_entities,
    left_out_by_person,
)
from app.services.cpor.payment_evidence.case_link import SHELL_ORIGIN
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
    # Made only to hold payments: no line, and no person changed it. The file fills it.
    payment_shell: bool = False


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
        elif (kind in _FIGURE_EDITS and not payload.get("figures_kept")) or (kind == "case_patched" and _HEADER_FIELDS & set(payload)):
            out.person_edit = out.person_edit or e
    return out


def load_histories(db: Session, codes: list[str]) -> dict[str, CaseHistory]:
    out: dict[str, CaseHistory] = {}
    for i in range(0, len(codes), 500):
        cases = {int(c.id): c for c in db.scalars(select(CporCase).where(CporCase.case_code.in_(codes[i : i + 500])))}
        shells = {cid for cid, c in cases.items() if c.origin == SHELL_ORIGIN and c.status == "draft"}
        if shells:
            shells -= set(db.scalars(select(CporCaseLine.case_id).where(CporCaseLine.case_id.in_(shells)).distinct()))
        events: dict[int, list[CporCaseEvent]] = defaultdict(list)
        for e in db.scalars(
            select(CporCaseEvent).where(CporCaseEvent.case_id.in_(list(cases))).order_by(CporCaseEvent.id)
        ):
            events[int(e.case_id)].append(e)
        for cid, case in cases.items():
            history = read_history(events[cid])
            history.case = case
            history.payment_shell = (
                cid in shells and history.person_status is None and history.person_edit is None
            )
            out[case.case_code] = history
    return out


@dataclass
class CaseCheck:
    code: str
    rows: list[Any]  # rows that would be loaded, in workbook order
    all_rows: list[Any]  # also the rows the file marks as not to load, never what a person ignored
    history: CaseHistory
    blockers: list[str]
    notes: list[str]  # plain reasons for the held case
    review: list[str]  # loaded, but a person should look
    ignored: list[Any] = field(default_factory=list)  # rows a person left out
    file_status: rules.StatusDecision | None = None

    @property
    def becomes_settled(self) -> bool:
        """In CIP and still open, only because of ended rows without a result. Apply settles it."""
        case, status = self.history.case, self.file_status
        return (
            case is not None
            and self.history.person_status is None
            and status is not None
            and status.ended_without_result > 0
            and status.status == "settled"
            and case.status != "settled"
        )


def _person(e: CporCaseEvent) -> str:
    when = f" on {e.created_at.date().isoformat()}" if e.created_at else ""
    return f"{f'user {e.actor}' if e.actor else 'a person'}{when}"


def ignored_note(ignored: list[Any]) -> str | None:
    """What a case is loaded without, because a person ignored a name on these rows."""
    if not ignored:
        return None
    names: dict[tuple[str, str], int] = {}
    for row in ignored:
        for entity in ignored_entities(row.flags_json):
            key = (entity, str(getattr(row, NAME_FIELDS[entity][0]) or "").strip())
            names[key] = names.get(key, 0) + 1
    said = ", ".join(f"{entity} {token} ({n})" for (entity, token), n in sorted(names.items()))
    planned, sold, support = (rules.total(ignored, f) for f in ("estimate_qty", "result_qty", "ttl_support"))
    return (
        f"{len(ignored)} row(s) are left out because a person ignored a name: {said}. Not in this case: "
        f"{rules.plain(planned or 0)} planned units, {rules.plain(sold or 0)} sold units and "
        f"{rules.plain(support or 0)} support."
    )


def review_notes(
    rows: list[Any], all_rows: list[Any], history: CaseHistory, ignored: list[Any] | None = None
) -> list[str]:
    out: list[str] = []

    def add(reason: str, text: str) -> None:
        out.append(rules.Note(reason, text))

    if note := ignored_note(ignored or []):
        add("rows_ignored", note)
    status = rules.decide_status(all_rows)
    case = history.case
    if history.payment_shell:
        add(
            "fills_payment_case",
            "This case was made earlier to hold its payments. The file fills it, and the payments stay on it.",
        )
    if status.differs:
        add(
            "statuses_differ",
            f"The rows give different statuses ({status.describe()}). The least finished is {status.status}.",
        )
    if n := status.ended_without_result:
        add(
            "ended_without_result",
            f"{n} ended row(s) have no result quantity and no result amount, so they do not keep the case open. "
            f"By the file the case is {status.status}.",
        )
    if history.person_status is not None and case is not None and case.status != status.status:
        add(
            "status_kept",
            f"The file says {status.status}, but {_person(history.person_status)} set the case to "
            f"{case.status}. That status is kept.",
        )
    rates = rules.file_rates(rows)
    booked = case is not None and case.fx_booked_source is not None
    stored = rules.number(case.roe_snapshot, rules.RATE) if case is not None else None
    if len(rates) > 1:
        kept = f"The case keeps {rules.plain(stored)}" if stored is not None else "The case has no rate"
        add(
            "rates_differ" if stored is not None else "rates_differ_no_rate",
            f"The rows give different exchange rates ({', '.join(map(rules.plain, rates))}). "
            f"{kept}; each line keeps its own.",
        )
    elif rates and booked and rates[0] != stored:
        add("booked_rate_kept", f"The file gives rate {rules.plain(rates[0])}. The booked rate {rules.plain(stored)} is kept.")
    skipped = len(all_rows) - len(rows)
    if skipped:
        add("rows_not_loaded", f"{skipped} row(s) are not loaded (under discussion, no status, or set aside).")
    for _n, group in rules.line_groups(rows):
        if len(group) > 1 and rules.LinePlan(values={}, rows=group).exact_copies:
            add(
                "exact_copies",
                f"{', '.join(rules.row_label(r) for r in group)} include exact copies. Their quantities are added.",
            )
    if note := rules.customers_note(rows):
        out.append(note)
    return out + rules.split_notes(rows)


def fingerprint(check: CaseCheck) -> str:
    """The rows a case loads and what they are matched to."""
    rows = sorted(
        (str(r.source_key), r.resolved_product_id, r.resolved_customer_id, r.resolved_distributor_id)
        for r in check.rows
    )
    return hashlib.sha256(repr(rows).encode()).hexdigest()[:16]


def _products(rows: list[Any]) -> set[tuple[str, int | None]]:
    return {((r.sales_model_token or "").strip(), r.resolved_product_id) for r in rows}


def _history_key(history: CaseHistory) -> tuple[Any, ...]:
    """Everything of the history that a check reads. Events are never changed after they are written."""
    case, status, edit = history.case, history.person_status, history.person_edit
    return (
        case and (case.id, case.origin, case.status, case.fx_booked_source, case.roe_snapshot),
        status and status.id,
        edit and edit.id,
        history.payment_shell,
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
        every = by_case[code]
        ignored = [r for r in every if left_out_by_person(r)]
        # An ignored row is out of the import, so it has no say in the status either.
        all_rows = [r for r in every if not left_out_by_person(r)] if ignored else every
        rows = [r for r in all_rows if not r.skip_apply]
        history = histories.get(code) or CaseHistory()
        seen = (tuple(every), _history_key(history), frozenset(recheck & _products(rows)) if recheck else None)
        earlier = known.get(code) if known is not None else None
        if earlier is not None and earlier[0] == seen:
            out[code] = replace(earlier[1], history=history)
            continue
        blockers = set(historical_case_blockers(rows, recheck))
        notes = []
        if history.payment_shell:
            pass
        elif history.case is not None and (history.case.origin or "native") != "historical_import":
            blockers.add("native_collision")
        elif history.person_edit is not None:
            blockers.add("edited_in_cip")
            notes.append(
                f"{_person(history.person_edit).capitalize()} changed this case in CIP after the last import. "
                "The file does not replace those changes."
            )
        file_status = rules.decide_status(all_rows)
        if file_status.status is None:
            blockers.add("status_unknown")
        out[code] = CaseCheck(
            code, rows, all_rows, history, sorted(blockers), notes,
            review_notes(rows, all_rows, history, ignored), ignored, file_status,
        )
        if known is not None:
            known[code] = (seen, replace(out[code], history=CaseHistory()))
    return out


def ignored_cases(staged: Iterable[Any]) -> tuple[list[str], dict[str, int]]:
    """Cases that ignored names leave out whole, and cases that lose some rows: code -> rows."""
    lost: dict[str, int] = defaultdict(int)
    loads = set()
    for row in staged:
        code = (row.case_code or "").strip()
        if not row.skip_apply:
            loads.add(code)
        elif code and left_out_by_person(row):
            lost[code] += 1
    return sorted(set(lost) - loads), {c: n for c, n in sorted(lost.items()) if c in loads}


#: Where each row of the file goes. Every row is in exactly one, so together they are the file.
ROW_GROUPS = ("load", "held", "ignored", "file_leaves_out", "no_case_id")


def account_for_file(
    staged: Iterable[Any], loads: set[str], loaded: set[str] | None = None
) -> dict[str, dict[str, float]]:
    """Rows, cases and totals per group, and of the whole file. ``loads``: codes of the cases that
    load, or did load. With ``loaded``, those already in CIP are a group of their own."""
    groups = ROW_GROUPS if loaded is None else ("loaded", *ROW_GROUPS)
    sums = {g: [Decimal(0)] * len(rules.SUM_FIELDS) for g in (*groups, "file")}
    count = dict.fromkeys(sums, 0)
    codes: dict[str, set[str]] = {g: set() for g in sums}
    for row in staged:
        code = (row.case_code or "").strip()
        if row.skip_apply:
            group = "ignored" if left_out_by_person(row) else "file_leaves_out"
        elif not code:
            group = "no_case_id"
        else:
            group = "loaded" if code in (loaded or ()) else "load" if code in loads else "held"
        values = [getattr(row, f) for f in rules.SUM_FIELDS]
        for g in (group, "file"):
            count[g] += 1
            codes[g].add(code)
            sums[g] = [a if b is None else a + Decimal(b) for a, b in zip(sums[g], values, strict=True)]
    return {
        g: {
            "rows": count[g],
            "cases": len(codes[g] - {""}),
            **{f: float(v) for f, v in zip(rules.SUM_FIELDS, sums[g], strict=True)},
        }
        for g in sums
    }
