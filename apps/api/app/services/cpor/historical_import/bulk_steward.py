"""One set of matching actions for one or many names of a historical CPOR job.

Map to existing, create provisional customers or distributors, ignore, and bring back. The body and
the answers have the same shape as for DSI and shipments, so the shared bulk screen works with them.
A single name is a batch of one.

Every name is judged on its own: a name that cannot be done is skipped with its reason and the others
still go through. Rows are locked and counted before anything is written, so a name whose rows changed
since the preview is skipped too.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.cpor import CporCase
from app.models.cpor_historical import ImportCporHistoricalStagingLine, ImportCporHistoricalTokenSurrogate
from app.models.dimensions import DimChannel, DimCustomer, DimDistributor, DimProduct, DimRegion
from app.models.ingestion import ImportJob
from app.services.commercial_tenant_profile import tenant_currency_code
from app.services.cpor.historical_import import ignored_names as ignores
from app.services.cpor.historical_import import product_versions
from app.services.cpor.historical_import.provisional_parties import (
    REMEMBER,
    NewParty,
    NewPartyOptions,
    _historical_source,
    check_new_parties,
    create_party,
)
from app.services.cpor.historical_import.resolve import map_staging_tokens
from app.services.imports.dsi_steward_candidate_ops import StewardOpError
from app.services.merge_redirect import living_customer_clause, living_distributor_clause
from app.services.steward_audit import record_steward_audit_sync

if TYPE_CHECKING:
    from app.services.cpor.historical_import.history_store import HistoryStore

MAP_ACTIONS = {"map_customer": "customer", "map_distributor": "distributor", "resolve_product": "product"}
CREATE_ACTIONS = {
    "create_provisional_customer": "customer",
    "create_provisional_distributor": "distributor",
}
#: As for DSI: many small writes for a new record, one write for the rest.
MAX_CREATE = 200
MAX_NAMES = 5000

_Line = ImportCporHistoricalStagingLine

NOT_OPEN = "It has no open rows any more. It was matched or ignored in the meantime."
CHANGED = "Its rows changed since the preview, so nothing was done. Look at it again."
SUGGESTIONS_CHANGED = "Its suggestions changed since the preview, so nothing was done. Look at it again."


class CporBulkStewardBody(BaseModel):
    action: Literal[
        "map_customer",
        "map_distributor",
        "resolve_product",
        "create_provisional_customer",
        "create_provisional_distributor",
        "ignore",
        "restore",
    ]
    candidate_ids: list[int] = Field(min_length=1, max_length=MAX_NAMES)
    customer_id: int | None = Field(default=None, gt=0)
    distributor_id: int | None = Field(default=None, gt=0)
    product_id: int | None = Field(default=None, gt=0)
    #: Keep a mapped customer or distributor name for later imports from this source.
    remember_name: bool = False
    #: A name of the person's own for a new record, by candidate id.
    display_names: dict[int, str] = Field(default_factory=dict)
    region_id: int | None = Field(default=None, gt=0)
    channel_id: int | None = Field(default=None, gt=0)
    partner_tier: str | None = Field(default="unmanaged", max_length=32)
    preferred_distributor_id: int | None = Field(default=None, gt=0)
    provisional_notes_summary: str | None = Field(default=None, max_length=400)
    confirm_for_suspicious_distributor_token: bool = False
    provisional_distributor_code: str | None = Field(default=None, max_length=32)
    #: Names that already exist and that the person wants mapped to that record: candidate -> record.
    map_existing: dict[int, int] = Field(default_factory=dict)
    notes: str | None = Field(default=None, max_length=400)
    #: Rows per candidate as the preview showed them.
    expected_rows: dict[int, int] = Field(default_factory=dict)
    #: For a name several products share: rows with a suggestion for another product, as shown.
    expected_other_rows: dict[int, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _complete(self) -> CporBulkStewardBody:
        if self.action in MAP_ACTIONS and self.target_id is None:
            raise ValueError("Choose what to map to.")
        if self.action in CREATE_ACTIONS and len(self.candidate_ids) > MAX_CREATE:
            raise ValueError(f"Create up to {MAX_CREATE} at a time.")
        return self

    @property
    def target_id(self) -> int | None:
        return {
            "map_customer": self.customer_id,
            "map_distributor": self.distributor_id,
            "resolve_product": self.product_id,
        }.get(self.action)


@dataclass(frozen=True)
class _Row:
    id: int
    case_code: str
    planned: float
    sold: float
    units: float  # the list's "Units": sold, or planned when the file has no result
    support: float
    support_usd: float
    value: float | None
    ignored: int = 0  # how many names on this row are ignored


@dataclass
class _Name:
    candidate_id: int
    entity: str | None = None
    token: str | None = None
    rows: tuple[_Row, ...] = ()

    def answer(self, ok: bool, **more: Any) -> dict[str, Any]:
        values = [r.value for r in self.rows if r.value is not None]
        return {
            "candidate_id": self.candidate_id,
            "entity_type": self.entity,
            "token": self.token,
            "ok": ok,
            "row_count": len(self.rows),
            "case_count": len({r.case_code for r in self.rows} - {""}),
            "total_units": round(sum(r.units for r in self.rows), 4),
            "total_support": round(sum(r.support for r in self.rows), 4),
            "total_reported_value": round(sum(values), 4) if values else None,
            **more,
        }

    def skipped(self, reason: str, detail: str, **more: Any) -> dict[str, Any]:
        return self.answer(False, skip_reason=reason, detail=detail, **more)


def _load_names(
    db: Session, job_id: int, candidate_ids: Iterable[int], *, lock: bool = False, ignored: bool = False
) -> list[_Name]:
    """The names behind the ids, in the order asked for, with their open (or ignored) rows."""
    ids = list(dict.fromkeys(int(i) for i in candidate_ids))
    surrogate = ImportCporHistoricalTokenSurrogate
    known = {
        int(sid): (str(entity), str(token))
        for sid, entity, token in db.execute(
            select(surrogate.id, surrogate.entity, surrogate.token).where(
                surrogate.import_job_id == job_id, surrogate.id.in_(ids)
            )
        )
    }
    rows: dict[tuple[str, str], list[_Row]] = defaultdict(list)
    for entity in sorted({e for e, _ in known.values()}):
        name = ignores.name_column(entity)
        stmt = select(
            _Line.id, name, _Line.case_code, _Line.estimate_qty, _Line.result_qty, _Line.ttl_support,
            _Line.ttl_support_usd, _Line.ttl_result_usd, _Line.skip_apply, _Line.flags_json,
        ).where(_Line.import_job_id == job_id, name.in_({t for e, t in known.values() if e == entity}))
        if ignored:
            stmt = stmt.where(_Line.skip_apply.is_(True))
        else:
            stmt = stmt.where(_Line.skip_apply.is_(False), ignores.target_column(entity).is_(None))
        if lock:
            stmt = stmt.order_by(_Line.id).with_for_update()
        for rid, token, code, planned, sold, support, usd, value, _skip, flags in db.execute(stmt):
            on_row = ignores.ignored_entities(flags) if ignored else {}
            if ignored and (entity not in on_row or ignores.file_leaves_out(flags)):
                continue
            rows[entity, token].append(
                _Row(
                    int(rid), (code or "").strip(), float(planned or 0), float(sold or 0),
                    float((sold if sold is not None else planned) or 0), float(support or 0), float(usd or 0),
                    None if value is None else float(value), len(on_row),
                )
            )
    return [
        _Name(i, *known[i], tuple(rows.get(known[i], ()))) if i in known else _Name(i)
        for i in ids
    ]


def _case_effect(db: Session, job: ImportJob, names: list[_Name], *, bring_back: bool = False) -> dict[str, Any]:
    """What leaving these names out (or bringing them back) means for the import."""
    found = {r.id: r for n in names for r in n.rows}
    named = Counter(r.id for n in names for r in n.rows)
    # A row comes back only when every ignored name on it does.
    rows = [r for r in found.values() if not bring_back or named[r.id] == r.ignored]
    lost: dict[str, int] = defaultdict(int)
    for r in rows:
        lost[r.case_code] += 1
    codes = sorted(set(lost) - {""})
    loading: dict[str, int] = {}
    existing: set[str] = set()
    code_of = func.trim(_Line.case_code)
    for i in range(0, len(codes), 1000):
        part = codes[i : i + 1000]
        loading.update(
            db.execute(
                select(code_of, func.count())
                .where(_Line.import_job_id == job.id, _Line.skip_apply.is_(False), code_of.in_(part))
                .group_by(code_of)
            ).tuples().all()
        )
        existing.update(db.scalars(select(CporCase.case_code).where(CporCase.case_code.in_(part))))
    whole = [c for c in codes if loading.get(c, 0) - (0 if bring_back else lost[c]) <= 0]
    return {
        "rows": len(rows),
        "rows_stay_out": len(found) - len(rows),
        "cases": len(codes),
        "planned_units": round(sum(r.planned for r in rows), 4),
        "sold_units": round(sum(r.sold for r in rows), 4),
        "support": round(sum(r.support for r in rows), 4),
        "support_usd": round(sum(r.support_usd for r in rows), 4),
        "currency_code": tenant_currency_code(job.tenant_id),
        # Ignore: would not load at all. Bring back: do not load now and would again.
        "cases_whole": whole,
        "cases_partly": [c for c in codes if c not in set(whole)],
        "cases_in_cip": sorted(existing),
    }


def _target_name(db: Session, job: ImportJob, entity: str, target_id: int) -> str:
    if entity == "product":
        found = db.execute(
            select(DimProduct.name, DimProduct.sku).where(
                DimProduct.id == target_id, DimProduct.tenant_id == job.tenant_id
            )
        ).first()
        label = None if found is None else " · ".join(dict.fromkeys(v for v in found if v))
    else:
        model = DimCustomer if entity == "customer" else DimDistributor
        living = living_customer_clause() if entity == "customer" else living_distributor_clause()
        label = db.scalar(
            select(model.name).where(model.id == target_id, model.tenant_id == job.tenant_id, living)
        )
    if label is None:
        raise StewardOpError(f"This {entity} is not available. Choose another one.", status_code=404)
    return label


def _options(db: Session, body: CporBulkStewardBody, names: list[_Name]) -> NewPartyOptions:
    for model, value, label in (
        (DimRegion, body.region_id, "region"),
        (DimChannel, body.channel_id, "channel"),
        (DimDistributor, body.preferred_distributor_id, "preferred distributor"),
    ):
        if value is not None and db.get(model, value) is None:
            raise StewardOpError(f"The {label} does not exist.", status_code=400)
    return NewPartyOptions(
        region_id=body.region_id,
        channel_id=body.channel_id,
        partner_tier=(body.partner_tier or "unmanaged").strip().lower() or "unmanaged",
        preferred_distributor_id=body.preferred_distributor_id,
        notes=(body.provisional_notes_summary or "").strip() or None,
        allow_placeholder=body.confirm_for_suspicious_distributor_token,
        code=(body.provisional_distributor_code or "").strip() or None,
        display_names={
            n.token: text.strip()
            for n in names
            if n.token and (text := body.display_names.get(n.candidate_id)) and text.strip()
        },
    )


def _sort_out(
    names: list[_Name], entity: str | None, *, expected: dict[int, int] | None = None, ignored: bool = False
) -> tuple[list[_Name], dict[int, dict[str, Any]]]:
    """The names this action can take, and an answer for each it cannot."""
    usable, answers = [], {}
    for n in names:
        if n.token is None:
            answers[n.candidate_id] = n.skipped("not_found", "This name is not in this job.")
        elif entity is not None and n.entity != entity:
            answers[n.candidate_id] = n.skipped("other_type", f"This is a {n.entity} name.")
        elif not n.rows:
            answers[n.candidate_id] = n.skipped(
                "not_open", "It is not ignored any more." if ignored else NOT_OPEN
            )
        elif expected and expected.get(n.candidate_id, len(n.rows)) != len(n.rows):
            answers[n.candidate_id] = n.skipped("changed", CHANGED)
        else:
            usable.append(n)
    return usable, answers


def _entity_of(action: str) -> str | None:
    return MAP_ACTIONS.get(action) or CREATE_ACTIONS.get(action)


def _totals(results: list[dict[str, Any]]) -> dict[str, Any]:
    done = [r for r in results if r["ok"]]
    return {
        "ok_count": len(done),
        "not_ok_count": len(results) - len(done),
        "staging_rows_affected": sum(r["row_count"] for r in done),
        "total_units_affected": round(sum(r["total_units"] for r in done), 4),
        "total_reported_value_affected": round(sum(r["total_reported_value"] or 0 for r in done), 4),
    }


def _shared_names(
    db: Session, job: ImportJob, names: list[_Name], target: int, history: HistoryStore | None
) -> dict[int, dict[str, int]]:
    """Of these names, the ones several products share, with what one product for all rows means."""
    if not names:
        return {}
    _, decisions, products = product_versions.decisions_for_names(
        db, job, [n.token or "" for n in names], history, history.known_catalogue() if history else None
    )
    return {
        n.candidate_id: {
            "products": len(products[n.token or ""]),
            "rows": len(n.rows),
            "other_rows": product_versions.rows_of_another([r.id for r in n.rows], target, decisions),
            "of_this_name": target in products[n.token or ""],
        }
        for n in names
        if n.token in products
    }


def preview_bulk(
    db: Session, job: ImportJob, body: CporBulkStewardBody, history: HistoryStore | None = None
) -> dict[str, Any]:
    """What the action would do, name by name. Nothing is written."""
    ignored = body.action == "restore"
    names = _load_names(db, int(job.id), body.candidate_ids, ignored=ignored)
    entity = _entity_of(body.action)
    usable, answers = _sort_out(names, entity, ignored=ignored)
    effect = None
    if body.action in MAP_ACTIONS:
        label = _target_name(db, job, entity or "", body.target_id or 0)
        shared = _shared_names(db, job, usable, body.target_id or 0, history) if entity == "product" else {}
        for n in usable:
            answers[n.candidate_id] = n.answer(
                True, proposed_display_name=label, detail=None, shared_name=shared.get(n.candidate_id)
            )
    elif body.action in CREATE_ACTIONS:
        checked = check_new_parties(
            db, job, entity or "", [n.token or "" for n in usable], _options(db, body, usable)
        )
        for n in usable:
            item = checked[n.token or ""]
            answers[n.candidate_id] = n.answer(
                item.skip_reason is None,
                proposed_display_name=item.name,
                detail=item.detail,
                skip_reason=item.skip_reason,
                existing=item.existing,
            )
    else:
        for n in usable:
            answers[n.candidate_id] = n.answer(True, detail=None)
        effect = _case_effect(db, job, usable, bring_back=ignored)
    results = [answers[n.candidate_id] for n in names]
    totals = _totals(results)
    if effect is not None:
        totals["effect"] = effect
    return {"import_job_id": int(job.id), "action": body.action, "results": results, "totals": totals}


def apply_bulk(
    db: Session, job: ImportJob, body: CporBulkStewardBody, user: dict[str, Any], *, may_remember: bool,
    history: HistoryStore | None = None,
) -> dict[str, Any]:
    """Do it. The caller holds the job and commits; an exception means nothing was done at all."""
    ignored = body.action == "restore"
    names = _load_names(db, int(job.id), body.candidate_ids, lock=True, ignored=ignored)
    entity = _entity_of(body.action)
    usable, answers = _sort_out(names, entity, expected=body.expected_rows, ignored=ignored)
    if body.action == "resolve_product" and body.expected_other_rows:
        asked = [n for n in usable if n.candidate_id in body.expected_other_rows]
        now = _shared_names(db, job, asked, body.target_id or 0, history)
        for n in asked:
            if now.get(n.candidate_id, {}).get("other_rows", 0) != body.expected_other_rows[n.candidate_id]:
                answers[n.candidate_id] = n.skipped("changed", SUGGESTIONS_CHANGED)
        usable = [n for n in usable if n.candidate_id not in answers]
    if body.action in MAP_ACTIONS:
        answers |= _map(db, job, body, user, entity or "", usable, may_remember=may_remember)
    elif body.action in CREATE_ACTIONS:
        answers |= _create(db, job, body, user, entity or "", usable)
    else:
        answers |= _set_aside(db, job, body, user, usable, bring_back=ignored)
    results = [answers[n.candidate_id] for n in names]
    totals = _totals(results)
    return {
        "import_job_id": int(job.id),
        "action": body.action,
        "applied": totals["ok_count"],
        "failed": totals["not_ok_count"],
        "results": results,
        "totals": totals,
    }


def _audit(db: Session, job: ImportJob, user: dict[str, Any], entity: str, **event: Any) -> None:
    record_steward_audit_sync(
        {**user, "tenant_id": job.tenant_id}, db=db, importer="cpor", entity_type=entity,
        import_job_id=int(job.id), **event,
    )


def _map(
    db: Session, job: ImportJob, body: CporBulkStewardBody, user: dict[str, Any], entity: str,
    names: list[_Name], *, may_remember: bool,
) -> dict[int, dict[str, Any]]:
    target = body.target_id or 0
    label = _target_name(db, job, entity, target)
    if not names:
        return {}
    tokens = [n.token or "" for n in names]
    updated = map_staging_tokens(db, job_id=int(job.id), entity=entity, tokens=tokens, dim_id=target)
    if updated != sum(len(n.rows) for n in names):
        raise StewardOpError("This selection changed. Refresh the job.", status_code=409)
    remembered: list[int] = []
    problem: dict[str, str] = {}
    if body.remember_name and entity in REMEMBER:
        if not may_remember:
            raise StewardOpError("Only a steward or admin can have a name remembered.", status_code=403)
        source = _historical_source(db, job)
        for token in tokens:
            try:
                remembered.append(REMEMBER[entity](db, job, token, target, source=source))
            except StewardOpError:
                problem[token] = "Mapped, but not remembered: this source already has a match for the name, or it is a placeholder."
    _audit(
        db, job, user, entity, action="bulk_map", target_dim=entity, target_id=target,
        payload={
            "updated": updated, "token_count": len(tokens), "tokens": tokens, "alias_ids": remembered,
            "line_ids": [r.id for n in names for r in n.rows],
        },
    )
    return {
        n.candidate_id: n.answer(
            True, outcome="mapped", target_id=target, target_label=label, detail=problem.get(n.token or "")
        )
        for n in names
    }


def _create(
    db: Session, job: ImportJob, body: CporBulkStewardBody, user: dict[str, Any], entity: str,
    names: list[_Name],
) -> dict[int, dict[str, Any]]:
    # The same new name can come from two jobs at once; only one may create it.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"cpor-new-{entity}:{job.tenant_id}"))))
    options = _options(db, body, names)
    source = _historical_source(db, job)
    checked = check_new_parties(db, job, entity, [n.token or "" for n in names], options)
    out: dict[int, dict[str, Any]] = {}
    targets: dict[str, int] = {}
    done: list[tuple[_Name, NewParty, str, int]] = []
    for n in names:
        item = checked[n.token or ""]
        chosen = body.map_existing.get(n.candidate_id)
        if chosen is not None and item.existing is not None and item.existing["id"] == chosen:
            targets[item.token] = chosen
            done.append((n, item, "mapped", 0))
        elif item.skip_reason is not None:
            out[n.candidate_id] = n.skipped(
                item.skip_reason, item.detail or "", existing=item.existing, proposed_display_name=item.name
            )
        else:
            try:
                made, alias = create_party(db, job, entity, item, options, source)
            except StewardOpError as exc:
                out[n.candidate_id] = n.skipped("not_created", str(exc.detail))
                continue
            targets[item.token] = made
            done.append((n, item, "created", alias))
    # A name that lost against another one of this batch can be mapped to what that one became.
    for n in names:
        answer = out.get(n.candidate_id)
        if answer and answer["skip_reason"] == "same_name_in_batch":
            again = check_new_parties(db, job, entity, [n.token or ""], options)[n.token or ""]
            answer.update(existing=again.existing, detail=again.detail)
    if targets:
        rows = {n.token or "": len(n.rows) for n, *_ in done}
        updated = map_staging_tokens(
            db, job_id=int(job.id), entity=entity, tokens=list(targets), dim_id=targets, expected_counts=rows
        )
        if not updated:
            raise StewardOpError("This selection changed. Refresh the job.", status_code=409)
    for n, item, outcome, alias in done:
        label = item.name if outcome == "created" else (item.existing or {}).get("name")
        if outcome == "mapped":
            try:
                alias = REMEMBER[entity](db, job, item.token, targets[item.token], source=source)
            except StewardOpError:
                alias = 0  # It has an approved match, or resolves by its own name.
        _audit(
            db, job, user, entity,
            action=f"create_provisional_{entity}" if outcome == "created" else "map",
            entity_token=item.token, target_dim=entity, target_id=targets[item.token],
            payload={"updated": len(n.rows), "alias_id": alias or None, "line_ids": [r.id for r in n.rows]},
        )
        out[n.candidate_id] = n.answer(
            True, outcome=outcome, target_id=targets[item.token], target_label=label,
            proposed_display_name=label, detail=None,
        )
    return out


def _set_aside(
    db: Session, job: ImportJob, body: CporBulkStewardBody, user: dict[str, Any], names: list[_Name],
    *, bring_back: bool,
) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    notes = (body.notes or "").strip() or None
    who = str(user.get("display_name") or user.get("email") or user.get("id") or "") or None
    for entity in sorted({n.entity for n in names if n.entity}):
        mine = [n for n in names if n.entity == entity]
        tokens = [n.token or "" for n in mine]
        if bring_back:
            back = ignores.restore_cpor_tokens(db, job_id=int(job.id), entity=entity, tokens=tokens)
            for n in mine:
                counts = back.get(n.token or "", {"rows": 0, "loaded_again": 0})
                still = counts["rows"] - counts["loaded_again"]
                out[n.candidate_id] = n.answer(
                    True, outcome="restored",
                    detail=f"{still} row(s) stay out: the file or another ignored name leaves them out."
                    if still else None,
                )
        else:
            left = ignores.ignore_cpor_tokens(
                db, job_id=int(job.id), entity=entity, tokens=tokens, actor=who, notes=notes
            )
            if any(left.get(n.token or "") != len(n.rows) for n in mine):
                raise StewardOpError("This selection changed. Refresh the job.", status_code=409)
            for n in mine:
                out[n.candidate_id] = n.answer(True, outcome="ignored", detail=None)
        _audit(
            db, job, user, entity, action="restore" if bring_back else "ignore",
            payload={
                "tokens": tokens, "token_count": len(tokens), "updated": sum(len(n.rows) for n in mine),
                "notes": notes,
            },
        )
    return out
