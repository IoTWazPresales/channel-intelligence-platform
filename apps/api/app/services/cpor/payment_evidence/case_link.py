"""Which case a payment belongs to, by its case code. Used at validate, at apply and for payments
that are in CIP already, so the same code always gives the same case.

A code fits a case when they are the same text. A combined code ("OLD>NEW") on either side fits by
each of its exact parts. Letters are compared as they are written, and nothing is matched by
similarity. When several cases fit, a person chooses.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from app.models.cpor import CporCase, CporCaseLine

EXACT, PART = "exact", "part"
CASE_CODE_MAX = 64
SHELL_ORIGIN = "payment_evidence"

_SEPARATORS = r"[>/|;,&+\s]"
_SPLIT = re.compile(_SEPARATORS + "+")
_MIN_PART = 4


@dataclass(frozen=True)
class Fit:
    case_id: int
    code: str
    name: str | None
    status: str
    rule: str
    shell: bool = False  # made for payments only: it has no lines of its own


def code_parts(code: str | None) -> list[str]:
    """The codes inside a combined code. Empty when it is one code.

    Every part must look like a code of its own, so a remark behind a code does not make it combined.
    """
    parts = list(dict.fromkeys(p for p in _SPLIT.split((code or "").strip()) if p))
    if len(parts) < 2 or any(len(p) < _MIN_PART or not any(c.isdigit() for c in p) for p in parts):
        return []
    return parts


def find_fits(db: Session, tenant_id: str, codes: Iterable[str]) -> dict[str, list[Fit]]:
    """code -> every case that fits, by case code. A code that no case fits is left out."""
    wanted = {c.strip() for c in codes if c and c.strip()}
    if not wanted:
        return {}
    parts_of = {code: code_parts(code) for code in wanted}
    look_up = sorted(wanted | {p for parts in parts_of.values() for p in parts})
    has_line = exists().where(CporCaseLine.case_id == CporCase.id).correlate(CporCase)
    columns = (
        CporCase.id, CporCase.case_code, CporCase.case_name, CporCase.status, CporCase.origin,
        has_line.label("has_line"),
    )
    found = {}
    clauses = [CporCase.case_code.in_(look_up[i : i + 5000]) for i in range(0, len(look_up), 5000)]
    clauses.append(CporCase.case_code.op("~")(_SEPARATORS))
    for clause in clauses:
        for row in db.execute(select(*columns).where(or_(clause), CporCase.tenant_id == tenant_id)):
            found[int(row.id)] = row

    by_code: dict[str, int] = {}
    by_part: dict[str, set[int]] = defaultdict(set)
    for case_id, row in found.items():
        by_code[row.case_code.strip()] = case_id
        for part in code_parts(row.case_code):
            by_part[part].add(case_id)

    out: dict[str, list[Fit]] = {}
    for code in wanted:
        rules: dict[int, str] = {}
        if code in by_code:
            rules[by_code[code]] = EXACT
        for case_id in by_part.get(code, ()):
            rules.setdefault(case_id, PART)
        for part in parts_of[code]:
            for case_id in ({by_code[part]} if part in by_code else set()) | by_part.get(part, set()):
                rules.setdefault(case_id, PART)
        fits = [
            Fit(
                case_id, found[case_id].case_code, found[case_id].case_name, found[case_id].status, rule,
                found[case_id].origin == SHELL_ORIGIN and not found[case_id].has_line,
            )
            for case_id, rule in rules.items()
        ]
        # A case made only to hold payments gives way to the real one.
        real = [f for f in fits if not f.shell]
        if fits:
            out[code] = sorted(real or fits, key=lambda f: (f.rule != EXACT, f.code))
    return out


def parties_of_cases(db: Session, case_ids: set[int]) -> dict[int, tuple[set[int], set[int]]]:
    """case -> its customers and its distributors, from the lines that are not voided."""
    out: dict[int, tuple[set[int], set[int]]] = {}
    ids = sorted(case_ids)
    for i in range(0, len(ids), 5000):
        part = ids[i : i + 5000]
        own = {int(c): int(p) for c, p in db.execute(select(CporCase.id, CporCase.customer_id).where(CporCase.id.in_(part)))}
        lines: dict[int, tuple[set[int], set[int]]] = defaultdict(lambda: (set(), set()))
        for cid, customer, distributor in db.execute(
            select(CporCaseLine.case_id, CporCaseLine.customer_id, CporCaseLine.distributor_id)
            .where(CporCaseLine.case_id.in_(part), CporCaseLine.voided_at.is_(None))
            .distinct()
        ):
            if customer is not None:
                lines[int(cid)][0].add(int(customer))
            if distributor is not None:
                lines[int(cid)][1].add(int(distributor))
        for cid, customer in own.items():
            customers, distributors = lines.get(cid, (set(), set()))
            out[cid] = (customers or {customer}, distributors)
    return out
