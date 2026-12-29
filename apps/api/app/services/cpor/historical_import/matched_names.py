"""Names a person matched, and setting them back to open (BACKLOG-307).

Nothing extra is stored for a match. It is read from what is there: a version saved for some rows is
on those rows (``flags_json.product_choice``), a match of a whole name is in the steward audit. So
matches made before this module existed can be taken back too.

Taking a match back writes an ``undo_match`` event and never changes the earlier one. Whoever reads
the audit for what a person chose must respect it (``product_versions._earlier_choices``). The rows
keep a mark of what was taken back, so neither validating again nor "Apply all ready" puts it back
without a person.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import func, literal, not_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.models.cpor import CporCase
from app.models.cpor_historical import ImportCporHistoricalTokenSurrogate
from app.models.cpor_payment import CporPaymentEvidence
from app.models.dimensions import DimCustomer, DimDistributor, DimProduct
from app.models.import_distributor_si import CustomerSourceTokenAlias, DistributorSourceTokenAlias
from app.models.ingestion import ImportJob
from app.models.steward_audit import StewardAuditEvent
from app.services.cpor.historical_import import ignored_names as names
from app.services.cpor.historical_import.product_versions import (
    BY_PERSON,
    CHOICE_KEY,
    SCOPE_ROWS,
    UNDO_MATCH,
    UNDONE_KEY,
    UNMATCHED_KEY,
    jobs_with_choices,
)
from app.services.cpor.historical_import.provisional_parties import _historical_source
from app.services.cpor.historical_import.token_surrogate import load_token_surrogate_ids
from app.services.imports.distributor_sales_inventory import _norm_key
from app.services.imports.dsi_customer_alias_scope import (
    customer_alias_scope_key,
    load_approved_customer_aliases_for_scopes,
)
from app.services.imports.dsi_steward_candidate_ops import StewardOpError
from app.services.imports.provisional_entity_identity import customer_source_token_alias_key
from app.services.imports.tenant_mapping_scope import tenant_scope_predicate
from app.services.steward_audit import record_steward_audit_sync

#: What "Apply all ready" writes for a name that only one record fits.
APPLY_READY = "apply_ready"
_HOW = {
    "map": "whole_name",
    "bulk_map": "whole_name",
    APPLY_READY: "apply_ready",
    "create_provisional_customer": "created",
    "create_provisional_distributor": "created",
    #: A case code of a payment: one new case for it when the payments are applied.
    "create_case": "created",
}


def _columns(store: names.NameStore) -> tuple[Any, ...]:
    line = store.line
    more = (line.source_key, line.create_shell_case) if store.payments else ()
    return (
        line.id, getattr(line, store.code).label("case_code"), line.flags_json, line.skip_apply, *more,
        *(getattr(line, c) for pair in store.fields.values() for c in pair),
    )


GONE = "It was already set back to open, or matched again, in the meantime."
CHANGED = "Its rows changed since this was shown, so nothing was done. Look at it again."
LOADED = "All its rows are in cases that are already loaded in CIP, so they stay."
APPLIED = "All its payments are already applied in CIP, so they stay as they are."
MAX_MATCHES = 500


class UndoMatchesBody(BaseModel):
    keys: list[str] = Field(min_length=1, max_length=MAX_MATCHES)
    #: Rows per match as the preview showed them.
    expected_rows: dict[str, int] = Field(default_factory=dict)
    #: Matches whose name should also be forgotten for later imports.
    forget: list[str] = Field(default_factory=list, max_length=MAX_MATCHES)


@dataclass
class Match:
    """One name matched to one record in one action."""

    key: str
    candidate_id: int
    entity: str
    token: str
    target_id: int
    how: str
    by: str | None
    at: str | None
    event_id: int | None = None
    batch: str | None = None
    #: For saved versions: the level of the suggestion, when all rows had the same one.
    level: str | None = None
    rows: list[Any] = field(default_factory=list)


def match_events(db: Session, job: ImportJob) -> list[StewardAuditEvent]:
    """What people matched and took back in this job, and in the jobs it took rows from."""
    event = StewardAuditEvent
    return list(
        db.scalars(
            select(event)
            .where(
                event.import_job_id.in_(jobs_with_choices(job)),
                event.tenant_id == job.tenant_id,
                event.importer == names.store_of(job).importer,
                event.action.in_((*_HOW, UNDO_MATCH)),
                # Versions saved for some rows are read from the rows.
                func.coalesce(event.payload_json["scope"].astext, "") != SCOPE_ROWS,
            )
            .order_by(event.id)
        )
    )


def _targets(event: StewardAuditEvent) -> dict[str, int]:
    """name -> record."""
    payload = event.payload_json or {}
    each = payload.get("reviewed_targets")
    if isinstance(each, Mapping):
        return {str(t).strip(): int(i) for t, i in each.items()}
    if event.target_id is None:
        return {}
    tokens = [event.entity_token] if event.entity_token else payload.get("tokens") or []
    return {str(t).strip(): int(event.target_id) for t in tokens if t}


def find_matches(
    rows: Iterable[Any], events: Iterable[StewardAuditEvent], ids: Mapping[tuple[str, str], int],
    store: names.NameStore = names.HISTORICAL,
) -> list[Match]:
    """The matches that still stand, with the rows they hold now. ``ids``: surrogate ids by name.

    A row belongs to the action that wrote it. Actions from before the audit kept row ids, and rows
    that validate matched through a remembered name, go with the last standing match of that name
    to that record.
    """
    standing: dict[tuple[str, str, int], list[StewardAuditEvent]] = defaultdict(list)
    owner: dict[tuple[str, int], StewardAuditEvent] = {}
    for event in events:
        payload, entity = event.payload_json or {}, str(event.entity_type)
        if event.action == UNDO_MATCH:
            key = (entity, str(event.entity_token or ""), int(event.target_id or 0))
            standing[key] = [e for e in standing[key] if e.id != payload.get("event_id")]
            continue
        for token, target in _targets(event).items():
            standing[entity, token, target].append(event)
        for line_id in payload.get("line_ids") or []:
            owner[entity, int(line_id)] = event

    found: dict[str, Match] = {}
    for row in rows:
        for entity, (token_name, _) in store.fields.items():
            target = store.target_of(row, entity)
            token = (getattr(row, token_name) or "").strip()
            candidate = ids.get((entity, token[:256])) if target is not None else None
            if candidate is None:
                continue
            choice = (row.flags_json or {}).get(CHOICE_KEY) if entity == "product" else None
            if isinstance(choice, dict) and choice.get("product_id") == target:
                if choice.get("by") != BY_PERSON:
                    continue  # An automatic batch: it has its own undo.
                key = f"{candidate}:rows:{choice.get('batch')}:{target}"
                match = found.get(key) or Match(
                    key, candidate, entity, token, target, "rows",
                    choice.get("actor"), choice.get("at"), batch=choice.get("batch"),
                )
                level = (choice.get("evidence") or {}).get("level")
                match.level = level if not match.rows or match.level == level else None
            else:
                possible = standing.get((entity, token, target))
                if not possible:
                    continue
                mine = owner.get((entity, int(row.id)))
                event = mine if mine is not None and any(e.id == mine.id for e in possible) else possible[-1]
                key = f"{candidate}:name:{event.id}:{target}"
                match = found.get(key) or Match(
                    key, candidate, entity, token, target, _HOW[event.action], event.actor,
                    event.created_at.astimezone(UTC).isoformat(timespec="seconds") if event.created_at else None,
                    event_id=int(event.id),
                )
            found[key] = match
            match.rows.append(row)
    return sorted(found.values(), key=lambda m: (m.at or "", len(m.rows), m.key), reverse=True)


def _labels(db: Session, matches: list[Match]) -> dict[tuple[str, int], str]:
    out: dict[tuple[str, int], str] = {}
    for entity, model in (("product", DimProduct), ("customer", DimCustomer), ("distributor", DimDistributor)):
        wanted = {m.target_id for m in matches if m.entity == entity}
        if not wanted:
            continue
        code = (model.part_number, model.sku) if entity == "product" else ()
        for rid, name, *codes in db.execute(select(model.id, model.name, *code).where(model.id.in_(wanted))):
            first = next((c for c in codes if c), None)
            out[entity, int(rid)] = f"{first} · {name}" if first and first != name else str(name)
    if cases := {m.target_id for m in matches if m.entity == "case"}:
        out["case", names.NEW_CASE] = "New case on apply"
        for rid, code, name in db.execute(
            select(CporCase.id, CporCase.case_code, CporCase.case_name).where(CporCase.id.in_(cases))
        ):
            out["case", int(rid)] = f"{code} · {name}" if name and name != code else str(code)
    return out


def matched_names(db: Session, job: ImportJob) -> list[dict[str, Any]]:
    """The list for the screen, newest first."""
    store = names.store_of(job)
    line = store.line
    rows = db.execute(select(*_columns(store)).where(line.import_job_id == job.id).order_by(line.id)).all()
    matches = find_matches(rows, match_events(db, job), load_token_surrogate_ids(db, job_id=int(job.id)), store)
    labels = _labels(db, matches)
    return [
        {
            "key": m.key,
            "id": m.candidate_id,
            "entity": m.entity,
            "token": m.token,
            "target_id": m.target_id,
            "target": labels.get((m.entity, m.target_id), f"#{m.target_id}"),
            "row_count": len(m.rows),
            "how": m.how,
            "level": m.level,
            "by": m.by,
            "at": m.at,
        }
        for m in matches
    ]


# --------------------------------------------------------------------------- remembered names


def _remembered(db: Session, job: ImportJob, matches: list[Match]) -> dict[str, Any]:
    """match key -> the approved name behind it, when later imports from this source use it."""
    parties = [m for m in matches if m.entity in ("customer", "distributor")]
    if not parties:
        return {}
    source = _historical_source(db, job)
    out: dict[str, Any] = {}
    customers = {m.key: customer_source_token_alias_key(m.token) for m in parties if m.entity == "customer"}
    if any(customers.values()):
        found = load_approved_customer_aliases_for_scopes(
            db,
            {customer_alias_scope_key(k, source, None) for k in customers.values() if k},
            tenant_id=job.tenant_id,
        )
        by_key = {scope[0]: a for scope, a in found.items()}
        for m in parties:
            alias: Any = by_key.get(customers.get(m.key) or "")
            if alias is not None and int(alias.customer_id) == m.target_id:
                out[m.key] = alias
    distributors = {m.key: _norm_key(m.token)[:512] for m in parties if m.entity == "distributor"}
    if distributors:
        alias_of = DistributorSourceTokenAlias
        found_d = {
            a.normalized_token: a
            for a in db.scalars(
                select(alias_of).where(
                    alias_of.status == "approved",
                    alias_of.source_definition_id == source,
                    alias_of.normalized_token.in_(set(distributors.values())),
                    tenant_scope_predicate(alias_of, job.tenant_id),
                )
            )
        }
        for m in parties:
            alias = found_d.get(distributors.get(m.key) or "")
            if alias is not None and int(alias.distributor_id) == m.target_id:
                out[m.key] = alias
    return out


def _forget(alias: CustomerSourceTokenAlias | DistributorSourceTokenAlias, who: str | None) -> int:
    """The same soft end as for line-up names: the record of it stays."""
    alias.status = "revoked"
    said = f"Forgotten when a CPOR match was undone by {who or 'a person'}, {datetime.now(UTC):%Y-%m-%d}"
    alias.notes = f"{alias.notes}. {said}" if alias.notes else said
    return int(alias.id)


# --------------------------------------------------------------------------- undo


@dataclass
class _Picked:
    key: str
    match: Match | None
    free: list[Any]  # rows that go back to open
    loaded: int  # rows of cases that are in CIP already
    others: int  # rows of the name that a match not asked for here made


def _in_cip(db: Session, store: names.NameStore, picked: list[Match]) -> set[tuple[str, int]]:
    """``(match key, row id)`` of what is loaded already, which a match taken back does not change.

    A historical row is loaded with its case. A payment is, when CIP has it with this very match."""
    if not store.payments:
        codes = sorted({(r.case_code or "").strip() for m in picked for r in m.rows} - {""})
        loaded: set[str] = set()
        for i in range(0, len(codes), 1000):
            loaded.update(
                db.scalars(
                    select(CporCase.case_code).where(
                        CporCase.case_code.in_(codes[i : i + 1000]), CporCase.origin == "historical_import"
                    )
                )
            )
        return {(m.key, int(r.id)) for m in picked for r in m.rows if (r.case_code or "").strip() in loaded}
    paid = CporPaymentEvidence
    keys = sorted({r.source_key for m in picked for r in m.rows})
    applied: dict[str, Any] = {}
    for i in range(0, len(keys), 1000):
        for found in db.execute(
            select(paid.source_key, paid.customer_id, paid.distributor_id, paid.case_id).where(
                paid.source_key.in_(keys[i : i + 1000])
            )
        ):
            applied[found.source_key] = found
    out = set()
    for m in picked:
        for r in m.rows:
            found = applied.get(r.source_key)
            now = None if found is None else getattr(found, f"{m.entity}_id")
            if now is not None and now == getattr(r, store.fields[m.entity][1]):
                out.add((m.key, int(r.id)))
    return out


def _pick(db: Session, job: ImportJob, keys: Iterable[str], *, lock: bool = False) -> list[_Picked]:
    """The matches behind the keys as they are now, in the order asked for."""
    store = names.store_of(job)
    line = store.line
    keys = list(dict.fromkeys(keys))
    surrogate = ImportCporHistoricalTokenSurrogate
    wanted = {int(head) for k in keys if (head := k.split(":", 1)[0]).isdecimal() and len(head) < 19}
    ids = {
        (str(entity), str(token)): int(sid)
        for sid, entity, token in db.execute(
            select(surrogate.id, surrogate.entity, surrogate.token).where(
                surrogate.import_job_id == job.id, surrogate.id.in_(wanted)
            )
        )
    }
    rows: dict[int, Any] = {}
    for entity in sorted({e for e, _ in ids}):
        stmt = select(*_columns(store)).where(
            line.import_job_id == job.id,
            store.name(entity).in_({t for e, t in ids if e == entity}),
            not_(store.is_open(entity)),
        ).order_by(line.id)
        rows.update({int(r.id): r for r in db.execute(stmt.with_for_update() if lock else stmt)})
    matches = {m.key: m for m in find_matches(rows.values(), match_events(db, job), ids, store)}
    picked = [matches[k] for k in keys if k in matches]
    loaded = _in_cip(db, store, picked)
    matched = Counter(
        (e, (getattr(r, store.fields[e][0]) or "").strip())
        for r in rows.values() for e in store.fields if store.target_of(r, e) is not None
    )
    asked = Counter({(m.entity, m.token): 0 for m in picked})
    for m in picked:
        asked[m.entity, m.token] += len(m.rows)
    out = []
    for key in keys:
        m = matches.get(key)
        free = [r for r in m.rows if (key, int(r.id)) not in loaded] if m else []
        out.append(
            _Picked(
                key, m, free, len(m.rows) - len(free) if m else 0,
                matched[m.entity, m.token] - asked[m.entity, m.token] if m else 0,
            )
        )
    return out


def _answer(p: _Picked, label: str | None, *, remembered: bool, ok: bool, **more: Any) -> dict[str, Any]:
    m = p.match
    return {
        "key": p.key,
        "ok": ok,
        "entity": m.entity if m else None,
        "token": m.token if m else None,
        "target": label,
        "how": m.how if m else None,
        "row_count": len(p.free),
        "stay_loaded": p.loaded,
        "stay_other": p.others,
        "remembered": remembered,
        "detail": None,
        **more,
    }


def _totals(results: list[dict[str, Any]]) -> dict[str, int]:
    done = [r for r in results if r["ok"]]
    # Two matches of one name have the same other rows.
    others = {(r["entity"], r["token"]): r["stay_other"] for r in results}
    return {
        "ok_count": len(done),
        "not_ok_count": len(results) - len(done),
        "rows": sum(r["row_count"] for r in done),
        "stay_loaded": sum(r["stay_loaded"] for r in results),
        "stay_other": sum(others.values()),
        "remembered": sum(r["remembered"] for r in done),
    }


def _refusal(p: _Picked, store: names.NameStore, expected: Mapping[str, int] | None = None) -> str | None:
    if p.match is None:
        return GONE
    if not p.free:
        return APPLIED if store.payments else LOADED
    if expected and expected.get(p.key, len(p.free)) != len(p.free):
        return CHANGED
    return None


def preview_undo(db: Session, job: ImportJob, keys: Iterable[str]) -> dict[str, Any]:
    """What would go back to open and what stays. Nothing is written."""
    picked = _pick(db, job, keys)
    matches = [p.match for p in picked if p.match]
    labels, remembered = _labels(db, matches), _remembered(db, job, matches)
    results = []
    for p in picked:
        why = _refusal(p, names.store_of(job))
        label = labels.get((p.match.entity, p.match.target_id)) if p.match else None
        results.append(_answer(p, label, remembered=p.key in remembered, ok=why is None, detail=why))
    return {"results": results, "totals": _totals(results)}


def _reopen(db: Session, store: names.NameStore, m: Match, rows: list[Any], who: str | None) -> None:
    line_ids, row_flags = [int(r.id) for r in rows], store.flags()
    if m.entity == "product":
        mark = {UNDONE_KEY: {"batch": m.batch, "product_id": m.target_id}}
        flags = row_flags.op("-", return_type=JSONB)(CHOICE_KEY).op("||", return_type=JSONB)(literal(mark, JSONB))
    else:
        info = {m.entity: {"target_id": m.target_id, "by": who, "at": datetime.now(UTC).isoformat(timespec="seconds")}}
        kept = func.coalesce(row_flags.op("->", return_type=JSONB)(UNMATCHED_KEY), literal({}, JSONB))
        flags = row_flags.op("||", return_type=JSONB)(
            func.jsonb_build_object(UNMATCHED_KEY, kept.op("||", return_type=JSONB)(literal(info, JSONB)))
        )
    values = {store.target(m.entity): None, store.line.flags_json: flags}
    if m.entity == "case":
        values[store.line.create_shell_case] = False
    names.write_rows(db, line_ids, values, store)


def undo_matches(
    db: Session, job: ImportJob, body: UndoMatchesBody, user: dict[str, Any], *, may_forget: bool
) -> dict[str, Any]:
    """Set the rows back to open. A match that changed is skipped with its reason, the others go
    through. The caller holds the job and commits."""
    if body.forget and not may_forget:
        raise StewardOpError("Only a steward or admin can have a name forgotten.", status_code=403)
    who = str(user.get("display_name") or user.get("email") or user.get("id") or "") or None
    store = names.store_of(job)
    picked = _pick(db, job, body.keys, lock=True)
    matches = [p.match for p in picked if p.match]
    labels, remembered = _labels(db, matches), _remembered(db, job, matches)
    forget, results = set(body.forget), []
    for p in picked:
        m, why = p.match, _refusal(p, store, body.expected_rows)
        label = labels.get((m.entity, m.target_id)) if m else None
        if m is None or why is not None:
            results.append(_answer(p, label, remembered=p.key in remembered, ok=False, detail=why))
            continue
        _reopen(db, store, m, p.free, who)
        alias = remembered.get(p.key)
        forgotten = _forget(alias, who) if alias is not None and p.key in forget else None
        record_steward_audit_sync(
            {**user, "tenant_id": job.tenant_id},
            db=db,
            action=UNDO_MATCH,
            importer=store.importer,
            entity_type=m.entity,
            entity_token=m.token,
            import_job_id=int(job.id),
            target_dim=m.entity,
            target_id=m.target_id,
            payload={
                "event_id": m.event_id, "batch": m.batch, "updated": len(p.free),
                "line_ids": [int(r.id) for r in p.free], "stay_loaded": p.loaded, "stay_other": p.others,
                "forgotten_alias_id": forgotten,
            },
        )
        results.append(
            _answer(p, label, remembered=alias is not None, ok=True, forgotten=forgotten is not None)
        )
    return {"results": results, "totals": _totals(results)}
