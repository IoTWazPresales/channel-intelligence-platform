"""Choose the product version of each historical CPOR row when several share the name (BACKLOG-307).

One name can mean different products for different customers and periods, so the choice is made per
row (customer, distributor, promotion dates) by the shared scoring in
``app.services.imports.product_version_evidence`` and shown grouped by version and level.

- High rows are ready rows of the resolution plan. Applying them writes one batch that can be undone.
- Medium rows are preselected and wait for a person. Low rows are chosen by a person.
- A person's earlier choice is never replaced: a matched row is not touched, and an earlier choice
  for the name, or the version the case already has in CIP, comes before the history.

The choice and its evidence are kept on the staged row (``flags_json.product_choice``) and in the
steward audit. Nothing is stored for a suggestion, so it is worked out again on every read and
follows a customer or distributor as soon as it is matched.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.cpor import CporCase, CporCaseLine
from app.models.cpor_historical import ImportCporHistoricalStagingLine
from app.models.dimensions import DimCustomer, DimDistributor
from app.models.ingestion import ImportJob
from app.models.steward_audit import StewardAuditEvent
from app.services.imports.distributor_sales_inventory import ProductResolutionIndex
from app.services.imports.product_version_evidence import (
    HIGH,
    LOW,
    MEDIUM,
    Scope,
    VersionDecision,
    decide_version,
    exact_namer,
    first_on_record,
    load_version_evidence,
)
from app.services.steward_audit import record_steward_audit_sync

if TYPE_CHECKING:
    from app.services.cpor.historical_import.history_store import HistoryStore

CHOICE_KEY = "product_choice"
UNDONE_KEY = "product_choice_undone"
BY_HISTORY = "history"
BY_PERSON = "person"
#: Audit payloads for some rows of a name carry this, so they never count as a choice for all of it.
SCOPE_ROWS = "rows"
LEVELS = (HIGH, MEDIUM, LOW)
_COLLISION = "exact_key_collision:"
_NOT_EXACT = ("trailer_stripped", "inferred_base")
_GROUP_FACTOR = 100_000_000


class VersionChoiceError(ValueError):
    """The rows or versions sent are not what the job holds now."""


def group_id(candidate_id: int, product_id: int) -> int:
    """A plan row id for one version of one name. Negative, so it never equals a name's own id."""
    return -(int(candidate_id) * _GROUP_FACTOR + int(product_id))


def _token(row: ImportCporHistoricalStagingLine) -> str:
    return (row.sales_model_token or "").strip()


def _scope(row: ImportCporHistoricalStagingLine) -> Scope:
    return Scope(
        row.resolved_customer_id, row.resolved_distributor_id, row.window_start, row.window_end
    )


def _earlier_choices(
    db: Session, job: ImportJob, tokens: set[str]
) -> dict[str, tuple[int, StewardAuditEvent]]:
    """The last version a person chose for a whole name in this job or a job it took rows from."""
    from app.services.cpor.historical_import.resolve import CARRIED_FROM_JOBS_KEY

    jobs = [job.id, *((job.staged_metadata or {}).get(CARRIED_FROM_JOBS_KEY) or [])]
    out: dict[str, tuple[int, StewardAuditEvent]] = {}
    for event in db.scalars(
        select(StewardAuditEvent)
        .where(
            StewardAuditEvent.import_job_id.in_(jobs),
            StewardAuditEvent.tenant_id == job.tenant_id,
            StewardAuditEvent.importer == "cpor",
            StewardAuditEvent.entity_type == "product",
            StewardAuditEvent.action.in_(("map", "bulk_map")),
        )
        .order_by(StewardAuditEvent.id)
    ):
        payload = event.payload_json or {}
        if payload.get("scope") == SCOPE_ROWS or event.target_id is None:
            continue
        for token in [event.entity_token] if event.entity_token else payload.get("tokens", []):
            if token and token.strip() in tokens:
                out[token.strip()] = (int(event.target_id), event)
    return out


def _loaded_versions(db: Session, codes: set[str], product_ids: set[int]) -> dict[str, set[int]]:
    """Versions already on the CIP case with this code. Another version would add a second line."""
    out: dict[str, set[int]] = defaultdict(set)
    ordered = sorted(codes)
    for i in range(0, len(ordered), 1000):
        for code, pid in db.execute(
            select(CporCase.case_code, CporCaseLine.product_id)
            .join(CporCaseLine, CporCaseLine.case_id == CporCase.id)
            .where(CporCase.case_code.in_(ordered[i : i + 1000]), CporCaseLine.product_id.in_(product_ids))
        ).tuples():
            out[code].add(pid)
    return out


def _prefer(decision: VersionDecision, product_id: int, why: str) -> VersionDecision:
    """A known choice comes first. History can agree with it, but never replaces it."""
    if decision.product_id == product_id:
        return replace(decision, level=HIGH if decision.level == HIGH else MEDIUM, reason=f"{why} {decision.reason}")
    note = f" History points to another version: {decision.reason}" if decision.product_id else ""
    return replace(decision, level=MEDIUM, product_id=product_id, reason=f"{why}{note}")


def decide_rows(
    db: Session,
    job: ImportJob,
    index: ProductResolutionIndex,
    versions: dict[str, tuple[list[int], bool]],
    rows: Iterable[ImportCporHistoricalStagingLine],
    history: HistoryStore | None = None,
) -> dict[int, VersionDecision]:
    """The decision for every open row, by staging line id.

    ``versions``: name -> (the products that match it, whether the name matches as written).
    ``history`` reuses what it already read, and what was decided from it, while neither changed.
    """
    open_rows = [r for r in rows if r.resolved_product_id is None and not r.skip_apply and _token(r) in versions]
    if not open_rows:
        return {}
    product_ids = {p for ids, _ in versions.values() for p in ids}
    ends = [r.window_end for r in open_rows if r.window_end]
    # Everyone's records, so the reason can say whether another version is known at all.
    until = max(ends) if ends else None
    decided: dict[tuple[tuple[int, ...], Scope], VersionDecision]
    if history is not None:
        evidence, on_record, decided = history.version_evidence(
            db, tenant_id=job.tenant_id, product_ids=product_ids, index=index, until=until
        )
    else:
        evidence = load_version_evidence(
            db,
            tenant_id=job.tenant_id,
            product_ids=product_ids,
            names_product=exact_namer(index),
            until=until,
        )
        on_record, decided = first_on_record(evidence), {}
    chosen = _earlier_choices(db, job, set(versions))
    loaded = _loaded_versions(db, {(r.case_code or "").strip() for r in open_rows}, product_ids)

    out: dict[int, VersionDecision] = {}
    for row in open_rows:
        token, scope = _token(row), _scope(row)
        ids, exact = versions[token]
        key = (tuple(ids), scope)
        base = decided.get(key)
        if base is None:
            base = decided[key] = decide_version(ids, scope, evidence, on_record=on_record)
        decision = base
        if not exact and decision.level == HIGH:
            decision = replace(
                decision,
                level=MEDIUM,
                reason=f"The catalogue does not have this name's ending. {decision.reason}",
            )
        there = loaded.get((row.case_code or "").strip(), set()) & set(ids)
        if token in chosen and chosen[token][0] in ids:
            pid, event = chosen[token]
            when = f" on {event.created_at:%d %b %Y}" if event.created_at else ""
            decision = _prefer(decision, pid, f"{event.actor} chose this version for this name{when}.")
        elif len(there) == 1:
            decision = _prefer(decision, next(iter(there)), "This case is already in CIP with this version.")
        # An open row that carries a choice had it taken back, by undo or by unmatching the name.
        flags = row.flags_json or {}
        if decision.level == HIGH and (flags.get(UNDONE_KEY) or flags.get(CHOICE_KEY)):
            decision = replace(
                decision, level=MEDIUM, reason=f"An earlier choice was undone here. {decision.reason}"
            )
        out[int(row.id)] = decision
    return out


def _versions_of(candidate: dict[str, Any]) -> tuple[list[int], bool] | None:
    """The products that match the name, when several do. Similar names never get here."""
    suggestions = candidate.get("suggestions") or []
    if candidate.get("plan_class") != "ambiguous_eligible" or len(suggestions) < 2:
        return None
    reason = str(suggestions[0].get("reason") or "")
    if not reason.startswith(_COLLISION):
        return None
    return [int(s["dim_id"]) for s in suggestions], reason.removeprefix(_COLLISION) not in _NOT_EXACT


def add_version_groups(
    db: Session,
    job: ImportJob,
    index: ProductResolutionIndex | None,
    candidates: list[dict[str, Any]],
    rows: list[ImportCporHistoricalStagingLine],
    history: HistoryStore | None = None,
) -> dict[int, VersionDecision]:
    """Put each shared name's rows on its candidate, grouped by version and level."""
    versions = {c["token"]: v for c in candidates if (v := _versions_of(c))}
    if index is None or not versions:
        return {}
    decisions = decide_rows(db, job, index, versions, rows, history)
    by_token: dict[str, dict[tuple[str, int | None], list[Any]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        decision = decisions.get(int(row.id))
        if decision is not None:
            pid = None if decision.level == LOW else decision.product_id
            by_token[_token(row)][decision.level, pid].append(row)

    for candidate in candidates:
        if candidate["token"] not in versions:
            continue
        # The versions share the name, so the SKU is what tells them apart.
        labels = {pid: f"SKU {index.products_by_id[pid].sku}" for pid in versions[candidate["token"]][0]}
        groups = []
        for (level, pid), lines in by_token[candidate["token"]].items():
            starts = [r.window_start for r in lines if r.window_start]
            ends = [r.window_end for r in lines if r.window_end]
            reasons = Counter(decisions[int(r.id)].reason for r in lines)
            groups.append(
                {
                    "id": group_id(candidate["id"], pid or 0),
                    "candidate_id": candidate["id"],
                    "token": candidate["token"],
                    "product_id": pid,
                    "label": labels.get(pid) if pid else None,
                    "level": level,
                    "row_count": len(lines),
                    "line_ids": sorted(int(r.id) for r in lines),
                    "case_codes": sorted({r.case_code for r in lines if r.case_code}),
                    "customer_count": len({r.customer_token for r in lines}),
                    "from": min(starts).isoformat() if starts else None,
                    "to": max(ends).isoformat() if ends else None,
                    "reason": reasons.most_common(1)[0][0],
                    "reason_count": len(reasons),
                }
            )
        groups.sort(key=lambda g: (LEVELS.index(g["level"]), -g["row_count"]))
        counts = {level: sum(g["row_count"] for g in groups if g["level"] == level) for level in LEVELS}
        won = Counter()
        for g in groups:
            won[g["product_id"]] += g["row_count"]
        total = sum(counts.values())
        candidate["suggestions"].sort(key=lambda s: -won[int(s["dim_id"])])
        for s in candidate["suggestions"]:
            s["support"] = f"Suggested for {won[int(s['dim_id'])]} of {total} rows"
        candidate["version_groups"] = groups
        candidate["version_levels"] = counts
        candidate["confidence_band"] = max(LEVELS, key=lambda level: (counts[level], LEVELS.index(level)))
        candidate["match_reason"] = f"{len(labels)} products share this name. The version is chosen per row"
    return decisions


def describe_rows(
    db: Session,
    rows: list[ImportCporHistoricalStagingLine],
    decisions: dict[int, VersionDecision],
) -> list[dict[str, Any]]:
    """Every decided row with its own reason. Rows with the same parties, dates and choice
    are one entry."""
    mine = [r for r in rows if int(r.id) in decisions]
    names = {}
    for model, label, ids in (
        (DimCustomer, DimCustomer.name, {r.resolved_customer_id for r in mine}),
        (DimDistributor, DimDistributor.name, {r.resolved_distributor_id for r in mine}),
    ):
        names[model] = dict(db.execute(select(model.id, label).where(model.id.in_(ids - {None}))).tuples().all())
    grouped: dict[tuple, list[Any]] = defaultdict(list)
    for r in mine:
        d = decisions[int(r.id)]
        grouped[
            r.resolved_customer_id, r.customer_token, r.resolved_distributor_id, r.distributor_token,
            r.window_start, r.window_end, d.level, d.product_id, d.reason,
        ].append(r)
    out = []
    for (cid, ctok, did, dtok, start, end, level, pid, reason), lines in grouped.items():
        out.append(
            {
                "key": min(int(r.id) for r in lines),
                "customer": names[DimCustomer].get(cid) or ctok,
                "customer_matched": cid is not None,
                "distributor": names[DimDistributor].get(did) or dtok,
                "distributor_matched": did is not None,
                "start": start.isoformat() if start else None,
                "end": end.isoformat() if end else None,
                "level": level,
                "product_id": pid,
                "reason": reason,
                "row_count": len(lines),
                "line_ids": sorted(int(r.id) for r in lines),
                "case_codes": sorted({r.case_code for r in lines if r.case_code}),
            }
        )
    out.sort(key=lambda i: (LEVELS.index(i["level"]), i["customer"] or "", i["start"] or "", i["key"]))
    return out


def level_totals(candidates: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Rows and cases at each level, for the summary."""
    out = {}
    for level in LEVELS:
        groups = [g for c in candidates for g in c.get("version_groups") or [] if g["level"] == level]
        out[level] = {
            "rows": sum(g["row_count"] for g in groups),
            "cases": len({code for g in groups for code in g["case_codes"]}),
            "groups": len(groups),
        }
    return out


def shorten_groups(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Leave only what the list shows on each name; return the medium groups whole, for the review."""
    medium = []
    for candidate in candidates:
        groups = candidate.get("version_groups") or []
        medium += [g for g in groups if g["level"] == MEDIUM]
        if groups:
            candidate["version_groups"] = [
                {k: g[k] for k in ("id", "level", "product_id", "label", "row_count")} for g in groups
            ]
    return medium


# --------------------------------------------------------------------------- writing


def new_batch_id() -> str:
    return uuid.uuid4().hex


def write_choice(
    db: Session,
    job: ImportJob,
    *,
    token: str,
    product_id: int,
    line_ids: Iterable[int],
    decisions: dict[int, VersionDecision],
    by: str,
    batch_id: str,
    user: dict[str, Any] | None,
) -> int:
    """Set the version on exactly these open rows and keep the evidence. All of them or none."""
    line = ImportCporHistoricalStagingLine
    wanted = sorted({int(i) for i in line_ids})
    rows = list(
        db.scalars(
            select(line)
            .where(
                line.id.in_(wanted),
                line.import_job_id == job.id,
                line.skip_apply.is_(False),
                line.resolved_product_id.is_(None),
            )
            .order_by(line.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if not wanted or len(rows) != len(wanted) or any(_token(r) != token for r in rows):
        raise VersionChoiceError("Some of these rows changed. Refresh the plan.")
    at = datetime.now(UTC).isoformat(timespec="seconds")
    actor = (user or {}).get("display_name") or (user or {}).get("email") or (user or {}).get("id")
    for row in rows:
        decision = decisions.get(int(row.id))
        flags = dict(row.flags_json or {})
        flags.pop(UNDONE_KEY, None)
        flags[CHOICE_KEY] = {
            "batch": batch_id,
            "by": by,
            "actor": str(actor) if actor else None,
            "at": at,
            "product_id": int(product_id),
            "evidence": decision.to_json() if decision is not None else None,
        }
        row.resolved_product_id = int(product_id)
        row.flags_json = flags
    db.flush()
    reasons = Counter(decisions[i].reason for i in wanted if i in decisions)
    record_steward_audit_sync(
        {**(user or {}), "tenant_id": job.tenant_id},
        action="auto_map" if by == BY_HISTORY else "map",
        importer="cpor",
        entity_type="product",
        entity_token=token,
        import_job_id=int(job.id),
        target_dim="product",
        target_id=int(product_id),
        payload={
            "scope": SCOPE_ROWS,
            "batch": batch_id,
            "updated": len(rows),
            "line_ids": wanted,
            "reasons": dict(reasons.most_common(20)),
        },
        db=db,
    )
    return len(rows)


def _can_undo(job: ImportJob, row: ImportCporHistoricalStagingLine) -> bool:
    """A loaded case keeps its product: undoing the staged row would not change the case."""
    if job.stage != "loaded":
        return True
    apply = ((job.staged_metadata or {}).get("cpor_historical") or {}).get("apply") or {}
    return (row.case_code or "").strip() in (apply.get("blocked_detail") or {})


def _automatic(row: ImportCporHistoricalStagingLine) -> dict[str, Any] | None:
    choice = (row.flags_json or {}).get(CHOICE_KEY)
    if not isinstance(choice, dict) or choice.get("by") != BY_HISTORY:
        return None
    return choice if choice.get("product_id") == row.resolved_product_id else None


def automatic_batches(job: ImportJob, rows: Iterable[ImportCporHistoricalStagingLine]) -> list[dict[str, Any]]:
    """What was chosen automatically and can still be undone, newest first."""
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        choice = _automatic(row)
        if choice is None or not _can_undo(job, row):
            continue
        batch = out.setdefault(
            choice["batch"], {"batch": choice["batch"], "at": choice["at"], "actor": choice["actor"], "rows": 0}
        )
        batch["rows"] += 1
    return sorted(out.values(), key=lambda b: b["at"], reverse=True)


def undo_batch(db: Session, job: ImportJob, batch_id: str, user: dict[str, Any] | None) -> int:
    """Take back one automatic batch. Rows a person changed since, and loaded cases, stay."""
    line = ImportCporHistoricalStagingLine
    rows = [
        r
        for r in db.scalars(
            select(line)
            .where(
                line.import_job_id == job.id,
                line.flags_json[CHOICE_KEY]["batch"].astext == batch_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if _automatic(r) is not None and _can_undo(job, r)
    ]
    if not rows:
        return 0
    products = Counter(int(r.resolved_product_id) for r in rows)
    for row in rows:
        flags = dict(row.flags_json or {})
        flags[UNDONE_KEY] = {"batch": batch_id, "product_id": flags.pop(CHOICE_KEY)["product_id"]}
        row.flags_json = flags
        row.resolved_product_id = None
    db.flush()
    record_steward_audit_sync(
        {**(user or {}), "tenant_id": job.tenant_id},
        action="undo_auto_map",
        importer="cpor",
        entity_type="product",
        import_job_id=int(job.id),
        target_dim="product",
        payload={"batch": batch_id, "updated": len(rows), "products": dict(products),
                 "line_ids": sorted(int(r.id) for r in rows)},
        db=db,
    )
    return len(rows)


def decisions_for_names(
    db: Session, job: ImportJob, tokens: Iterable[str], history: HistoryStore | None = None
) -> tuple[list[ImportCporHistoricalStagingLine], dict[int, VersionDecision], dict[str, list[int]]]:
    """Open rows, decisions and matching products for some names, worked out now."""
    from app.services.cpor.historical_import.resolve import _product_exact_ids
    from app.services.imports.product_resolution_index_cache import get_product_resolution_index

    wanted = {t.strip() for t in tokens if t and t.strip()}
    line = ImportCporHistoricalStagingLine
    rows = [
        r
        for r in db.scalars(
            select(line).where(
                line.import_job_id == job.id, line.skip_apply.is_(False), line.resolved_product_id.is_(None)
            )
        )
        if _token(r) in wanted
    ]
    index = get_product_resolution_index(db, tenant_id=job.tenant_id)
    versions = {}
    for token in wanted:
        ids, tier = _product_exact_ids(index, token)
        if len(ids) > 1:
            versions[token] = (ids, tier not in _NOT_EXACT)
    return rows, decide_rows(db, job, index, versions, rows, history), {t: ids for t, (ids, _) in versions.items()}
