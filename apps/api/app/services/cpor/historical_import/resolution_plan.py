"""CPOR historical steward resolution-plan engine (Unit C, D-013).

Mirrors ``app.services.imports.shipment_resolution_plan`` / ``dsi_resolution_plan``: a
transient, job-scoped plan built from the same suggestion intelligence already used by the
steward candidates list (:func:`app.services.cpor.historical_import.resolve.list_unresolved_candidates`).
Never persisted — regenerate on demand.

Locked (D-013): plan apply maps **per-token → its own top suggestion target**, never a bulk
single target across many different tokens. Ready means the candidate's ``plan_class`` is
``ready_to_map`` (a single high-confidence suggestion) with a resolvable dim id. A name that several
products share is not mapped as a whole: its High rows are ready rows of their own, one per version
(:mod:`app.services.cpor.historical_import.product_versions`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from app.models.ingestion import ImportJob
from app.services.cpor.historical_import.resolve import list_unresolved_candidates
from app.services.imports.product_version_evidence import HIGH

if TYPE_CHECKING:
    from app.services.cpor.historical_import.history_store import HistoryStore

TEMPLATE_SLUG = "cpor_historical_cases"

_ACTION_BY_ENTITY: dict[str, str] = {
    "product": "map_product",
    "customer": "map_customer",
    "distributor": "map_distributor",
    "case": "map_case",
}


def _plan_row_from_candidate(cand: dict[str, Any]) -> dict[str, Any]:
    entity = str(cand.get("entity") or "")
    suggestions = cand.get("suggestions") or []
    top = suggestions[0] if suggestions else None
    ready = bool(top) and cand.get("plan_class") == "ready_to_map"
    target_id = int(top["dim_id"]) if ready and top is not None else None
    return {
        "candidate_id": int(cand["id"]),
        "entity": entity,
        "token": cand.get("token"),
        "row_count": cand.get("row_count"),
        "plan_class": cand.get("plan_class"),
        "confidence": cand.get("confidence"),
        "ready": ready,
        "suggested_action": _ACTION_BY_ENTITY.get(entity, "none") if ready else "none",
        "suggested_target_id": target_id,
        "suggested_target_label": (top.get("label") if ready and top is not None else None),
        "reason": cand.get("match_reason"),
        "resolution_blockers": [] if ready else [str(cand.get("plan_class") or "not_ready")],
    }


def _version_rows(cand: dict[str, Any]) -> list[dict[str, Any]]:
    """High rows of a shared name: one ready plan row per version, next to the name's own row."""
    return [
        {
            "candidate_id": g["id"],
            "parent_candidate_id": int(cand["id"]),
            "entity": "product",
            "token": g["token"],
            "row_count": g["row_count"],
            "line_ids": g["line_ids"],
            "plan_class": "ready_to_map",
            "confidence": None,
            "level": g["level"],
            "ready": True,
            "suggested_action": "map_product_rows",
            "suggested_target_id": g["product_id"],
            "suggested_target_label": g["label"],
            "case_codes": g["case_codes"],
            "from": g["from"],
            "to": g["to"],
            "reason": g["reason"],
            "resolution_blockers": [],
        }
        for g in cand.get("version_groups") or []
        if g["level"] == HIGH
    ]


def build_cpor_historical_resolution_plan_sync(
    db: Session,
    job_id: int,
    *,
    candidate_ids: list[int] | None = None,
    history: HistoryStore | None = None,
) -> dict[str, Any]:
    """Build the resolution plan for unresolved CPOR historical steward candidates.

    ``candidate_ids`` (token-surrogate ids, D-014) scope the plan to a subset; omit for the
    full unresolved set. Caller owns commit — this calls
    :func:`list_unresolved_candidates`, which may get-or-create token-surrogate rows.
    """
    job = db.get(ImportJob, job_id)
    if job is None or (job.template_slug or "") != TEMPLATE_SLUG:
        raise ValueError("Import job not found")

    shared = {"history": history} if history is not None else {}
    return plan_from_candidates(
        job_id, list_unresolved_candidates(db, job_id=job_id, **shared), candidate_ids=candidate_ids
    )


def plan_from_candidates(
    job_id: int,
    all_c: dict[str, list[dict[str, Any]]],
    *,
    candidate_ids: list[int] | None = None,
) -> dict[str, Any]:
    """The plan for candidates already worked out, so the list, totals and plan are one result."""
    flat = [row for rows in all_c.values() for row in rows]
    rows = [p for r in flat for p in (_plan_row_from_candidate(r), *_version_rows(r))]
    if candidate_ids is not None:
        wanted = {int(c) for c in candidate_ids}
        rows = [r for r in rows if r["candidate_id"] in wanted]
    # A name whose rows are all High has nothing left for a person.
    names = [r for r in rows if "parent_candidate_id" not in r]
    ready_lines: dict[int, int] = {}
    for r in rows:
        if "parent_candidate_id" in r:
            ready_lines[r["parent_candidate_id"]] = ready_lines.get(r["parent_candidate_id"], 0) + r["row_count"]
    not_ready = sum(
        1 for r in names if not r["ready"] and ready_lines.get(r["candidate_id"], 0) < (r["row_count"] or 1)
    )
    ready_n = sum(1 for r in rows if r["ready"])
    return {
        "import_job_id": job_id,
        "rows": rows,
        "summary": {
            "total": len(names),
            "ready": ready_n,
            "not_ready": not_ready,
        },
    }
