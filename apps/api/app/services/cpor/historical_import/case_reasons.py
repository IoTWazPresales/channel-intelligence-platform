"""Loaded, to update, ready or held: where each case of a historical job stands, and what loaded cases need a look.

Notes are grouped by reason, so a person reads one line per reason and not every case. A reason is
either a decision for a person or information only.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.case_line_scope import INCLUDE_VOIDED
from app.models.cpor import CporCaseLine
from app.services.cpor.historical_import.case_state import CaseCheck, fingerprint


@dataclass(frozen=True)
class Reason:
    title: str
    #: What a person has to decide. None: information only.
    decide: str | None = None


REASONS: dict[str, Reason] = {
    "lines_not_in_file": Reason(
        "Stored lines that are not in the file still count", "Void the lines that should not count, or keep them."
    ),
    "statuses_differ": Reason(
        "The rows give different statuses. The case has the least finished one",
        "Is that status right for these cases?",
    ),
    "rates_differ_no_rate": Reason(
        "The rows give different exchange rates and the case has no rate", "Choose the rate for the case."
    ),
    "exact_copies": Reason(
        "Rows that are exact copies were added together", "Are they two sales, or one row typed twice?"
    ),
    "cancelled_beside_live": Reason(
        "Cancelled rows next to live rows count as the file has them",
        "Should cancelled rows count in the case? If not, void those lines.",
    ),
    "ended_without_result": Reason("Ended rows without a result do not keep the case open"),
    "separate_lines": Reason("Rows with different figures are each their own line"),
    "several_customers": Reason("The case covers more than one customer. Each line has its own"),
    "rates_differ": Reason("The rows give different exchange rates. Each line keeps its own"),
    "booked_rate_kept": Reason("The file gives another rate. The booked rate is kept"),
    "status_kept": Reason("A person set another status in CIP. That status is kept"),
    "rows_not_loaded": Reason("Some rows are under discussion or have no status. They are not loaded"),
    "rows_ignored": Reason("Some rows are left out because a person ignored a name"),
    "voided_line_in_file": Reason("Lines voided in CIP stay out, although the file has them"),
    "fills_payment_case": Reason("The case was made earlier to hold its payments. The file fills it"),
}


def sort_cases(job_apply: dict[str, Any], checks: dict[str, CaseCheck]) -> dict[str, list[str]]:
    """``loaded``: in CIP as these rows give it. ``update``: loaded, and apply would settle it.
    ``ready``: would load now. ``held``: cannot load."""
    out: dict[str, list[str]] = {"loaded": [], "update": [], "ready": [], "held": []}
    held_then = job_apply.get("blocked_detail") or {}
    made_from = job_apply.get("loaded_cases")  # not saved by applies before 28 Dec 2026
    for code, check in checks.items():
        in_cip = check.history.case is not None and bool(job_apply)
        if in_cip and made_from is not None:
            loaded = made_from.get(code) == fingerprint(check)
        else:
            loaded = in_cip and code not in held_then
        in_step = "update" if check.becomes_settled else "loaded"
        out["held" if check.blockers else in_step if loaded else "ready"].append(code)
    return out


def _line_notes(db: Session, job_apply: dict[str, Any]) -> dict[str, dict[str, list[int]]]:
    """What the last apply said about stored lines, where it is still so."""
    said = {
        "lines_not_in_file": job_apply.get("lines_not_in_file") or {},
        "voided_line_in_file": job_apply.get("voided_lines_in_file") or {},
    }
    ids = [int(i) for cases in said.values() for lines in cases.values() for i in lines]
    if not ids:
        return {}
    voided = {
        int(i): at is not None
        for i, at in db.execute(
            select(CporCaseLine.id, CporCaseLine.voided_at)
            .where(CporCaseLine.id.in_(ids))
            .execution_options(**INCLUDE_VOIDED)
        )
    }
    out: dict[str, dict[str, list[int]]] = {}
    for reason, cases in said.items():
        want = reason == "voided_line_in_file"
        still = {c: [int(i) for i in lines if voided.get(int(i)) is want] for c, lines in cases.items()}
        out[reason] = {c: lines for c, lines in still.items() if lines}
    return out


def group_by_reason(
    db: Session, job_apply: dict[str, Any], checks: dict[str, CaseCheck], codes: list[str]
) -> list[dict[str, Any]]:
    """One entry per reason: decisions first, then the most cases. A case can have several reasons."""
    found: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    wanted = set(codes)
    for code in codes:
        for note in checks[code].review:
            found[note.reason][code].append(str(note))
    for reason, cases in _line_notes(db, job_apply).items():
        for code, ids in cases.items():
            if code in wanted:
                found[reason][code].append(f"Line id {', '.join(map(str, ids))}.")
    out = [
        {
            "reason": reason,
            "title": REASONS[reason].title,
            "decide": REASONS[reason].decide,
            "case_count": len(cases),
            "cases": [
                {"case_code": c, "case_id": case_id(checks[c]), "notes": notes} for c, notes in sorted(cases.items())
            ],
        }
        for reason, cases in found.items()
    ]
    return sorted(out, key=lambda g: (g["decide"] is None, -g["case_count"], g["reason"]))


def case_id(check: CaseCheck) -> int | None:
    return int(check.history.case.id) if check.history.case is not None else None
