"""One result for the CPOR matching screen: candidates, plan and case totals, worked out once.

The list, the plan and the totals used to be separate computations of the same candidates. Here one
computation gives all three, with the ``revision`` of the staged rows it was made from. Applying
sends that revision back, and is refused when any staged row changed since.

Kept between requests, per job and per what the user may see: the staged rows (only changed ones are
read again), the history (:mod:`...history_store`) and the last result, for its pages.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass
from typing import Any

from sqlalchemy import literal_column, select
from sqlalchemy.orm import Session

from app.models.cpor_historical import ImportCporHistoricalStagingLine
from app.models.ingestion import ImportJob
from app.services.cpor.historical_import.case_state import CaseCheck, check_cases
from app.services.cpor.historical_import.history_store import Shared, read_scope, shared_history
from app.services.cpor.historical_import.ignored_names import left_out_by_person
from app.services.cpor.historical_import.resolution_plan import plan_from_candidates
from app.services.cpor.historical_import.resolve import (
    list_unresolved_candidates,
    previous_product_reviews,
)
from app.services.cpor.historical_import.token_surrogate import (
    get_or_create_token_surrogate,
    load_token_surrogate_ids,
    surrogate_key,
)

LIST_CHANGED = "The list changed since it was shown. It is being refreshed. Check it, then try again."

_Line = ImportCporHistoricalStagingLine
_T = _Line.__tablename__
#: PostgreSQL gives every written version of a row a new pair of these.
_STAMP = (literal_column(f"{_T}.xmin::text"), literal_column(f"{_T}.ctid::text"))
#: The order the rows are stored in, which is the order an unordered read gives them.
_STORED = literal_column(f"{_T}.ctid")

Stamp = tuple[str, str]


def _stamps(db: Session, job_id: int) -> list[tuple[int, Stamp]]:
    rows = db.execute(select(_Line.id, *_STAMP).where(_Line.import_job_id == job_id).order_by(_STORED))
    return [(int(i), (xmin, ctid)) for i, xmin, ctid in rows]


def _revision(stamps: list[tuple[int, Stamp]]) -> str:
    text = ";".join(f"{i}:{xmin}:{ctid}" for i, (xmin, ctid) in sorted(stamps))
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def current_revision(db: Session, job_id: int) -> str:
    """Changes whenever any staged row of the job is written, added or removed."""
    return _revision(_stamps(db, job_id))


@dataclass(frozen=True)
class JobView:
    revision: str
    staged: list[ImportCporHistoricalStagingLine]
    rows: list[ImportCporHistoricalStagingLine]
    candidates: dict[str, list[dict[str, Any]]]
    plan: dict[str, Any]
    reviews: dict[tuple[str, int], dict[str, Any]]
    checks: dict[str, CaseCheck]


class _JobState:
    """What is kept for one job. ``lock`` makes simultaneous requests share one computation."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.view: JobView | None = None
        self._counter = threading.Lock()
        self._asked = 0
        self._answered = 0
        self.checks: dict[str, Any] = {}
        self._rows: dict[int, tuple[Stamp, ImportCporHistoricalStagingLine]] = {}

    def ask(self) -> int:
        with self._counter:
            self._asked += 1
            return self._asked

    def answered(self, ticket: int) -> bool:
        """A computation that started after this request came in has everything it could know."""
        return self.view is not None and self._answered >= ticket

    def begin(self) -> int:
        with self._counter:
            return self._asked

    def finish(self, started_for: int, view: JobView) -> None:
        self.view, self._answered = view, started_for

    def staged(self, db: Session, job_id: int) -> tuple[list[ImportCporHistoricalStagingLine], str]:
        """All staged rows, detached. Only rows written since the last call are read again."""
        stamps = _stamps(db, job_id)
        stale = [i for i, stamp in stamps if i not in self._rows or self._rows[i][0] != stamp]
        fresh: dict[int, tuple[Stamp, ImportCporHistoricalStagingLine]] = {}
        if len(stale) > 2000:
            parts = [_Line.import_job_id == job_id]
        else:
            parts = [_Line.id.in_(stale[i : i + 500]) for i in range(0, len(stale), 500)]
        for part in parts:
            for row, xmin, ctid in db.execute(
                select(_Line, *_STAMP).where(part).execution_options(populate_existing=True)
            ):
                fresh[int(row.id)] = ((xmin, ctid), row)
        for _, row in fresh.values():
            db.expunge(row)
        kept = {i: fresh.get(i) or self._rows[i] for i, _ in stamps if i in fresh or i in self._rows}
        if any(kept[i][0] != stamp for i, stamp in stamps if i in kept):
            # Written between the two reads: the stored order may have changed with it.
            place = {i: tuple(map(int, s[1][1].strip("()").split(","))) for i, s in kept.items()}
            kept = {i: kept[i] for i in sorted(kept, key=place.__getitem__)}
        self._rows = kept
        return [row for _, row in kept.values()], _revision([(i, s) for i, (s, _) in kept.items()])


# Two, because one job's rows are large.
_jobs = Shared(_JobState, size=2)


def _create_missing_ids(db: Session, job_id: int, rows: list[ImportCporHistoricalStagingLine]) -> None:
    """Give new open names their id in a commit of their own. Left to the end, the insert would hold
    the job against a customer being created for the whole computation."""
    wanted = {
        surrogate_key(entity, token)
        for r in rows
        for entity, token, resolved in (
            ("product", r.sales_model_token, r.resolved_product_id),
            ("customer", r.customer_token, r.resolved_customer_id),
            ("distributor", r.distributor_token, r.resolved_distributor_id),
        )
        if token and resolved is None
    }
    missing = wanted - set(load_token_surrogate_ids(db, job_id=job_id))
    for entity, token in sorted(missing):
        get_or_create_token_surrogate(db, job_id=job_id, entity=entity, token=token)
    if missing:
        db.commit()


def _compute(db: Session, job: ImportJob, state: _JobState) -> JobView:
    job_id = int(job.id)
    staged, revision = state.staged(db, job_id)
    rows = [r for r in staged if not r.skip_apply]
    # An ignored name keeps its id too: that is how it is brought back.
    _create_missing_ids(db, job_id, [*rows, *(r for r in staged if left_out_by_person(r))])
    history = shared_history(db, job.tenant_id)
    candidates = list_unresolved_candidates(db, job_id=job_id, rows=rows, history=history)
    reviews = previous_product_reviews(db, job, rows)
    # The same checks as apply, so the numbers here are what apply will do.
    checks = check_cases(db, job, staged, reviews, state.checks)
    return JobView(
        revision, staged, rows, candidates, plan_from_candidates(job_id, candidates), reviews, checks
    )


def load_job_view(db: Session, job: ImportJob) -> JobView:
    """The current result. Requests that wait for each other get the same one."""
    state: _JobState = _jobs.get((int(job.id), read_scope()))
    ticket = state.ask()
    with state.lock:
        if not state.answered(ticket):
            started_for = state.begin()
            state.finish(started_for, _compute(db, job, state))
        return state.view  # type: ignore[return-value]


def shown_view(job_id: int, revision: str | None) -> JobView | None:
    """The last result, when it is the one the screen shows: for its pages."""
    if not revision:
        return None
    view = _jobs.get((job_id, read_scope())).view
    return view if view is not None and view.revision == revision else None


def clear_job_views() -> None:
    _jobs.clear()
