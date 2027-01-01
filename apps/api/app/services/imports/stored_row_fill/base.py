"""What every importer shares: the preview, one filling step, and taking that step back.

The step is safe to take back because it keeps the rows themselves: before and after filling, every
row the step can touch is read as the database holds it. Only what differs is kept, with the event in
the steward audit. Undo first checks that each of those rows is still as the step left it. When one
is not (a later load, or a person, changed it), nothing at all is taken back.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import Integer, Text, cast, column, func, literal_column, select, table, text, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.dimensions import DimProduct
from app.models.import_distributor_si import ImportEntityMappingCandidate as Candidate
from app.models.steward_audit import StewardAuditEvent
from app.services.imports.dsi_own_file_rule import bring_back_all, lock_distributors, settle
from app.services.imports.product_resolution_index_cache import get_product_resolution_index
from app.services.steward_audit import record_steward_audit_sync

FILL = "fill_stored_rows"
UNDO = "undo_fill_stored_rows"
TARGET = "stored_row_fill"
#: Payload key of the kept rows. Large: lists of audit events leave it out.
IMAGES = "row_images"
#: The records of replaced figures can be read, added and removed, never changed, so not locked either.
_NEVER_CHANGED = {"fact_customer_sellthrough_superseded", "fact_distributor_line_superseded"}
_CHUNK = 5000

_DISTRIBUTOR_LINES = "import_distributor_si_staging_line"

IGNORED = "ignored"
MATCHED_BY_PERSON = "matched_by_person"
REPLACED = "replaced_by_later_file"
HELD = "stored_figure_unclear"
NOTHING_TO_LOAD = "nothing_to_load"
#: Why a row that would get a product is left out, in the words of the screen.
LEFT_OUT_LABELS = {
    IGNORED: "A person ignored the code",
    MATCHED_BY_PERSON: "A person already decided this code",
    REPLACED: "A later file replaced the row",
    HELD: "A stored figure of the same file exists, and which rows it holds is not known",
    NOTHING_TO_LOAD: "The row has no figure, date or customer to load",
}


class FillError(ValueError):
    """The step cannot be done as asked; the message is for the person."""


CHANGED_SINCE = "The rows changed after you opened this list. Open it again and check your choice."


@dataclass
class CodeFill:
    """One code, the product it would get today, and what filling it does."""

    key: str
    code: str
    #: Which of the codes on the row decided, in plain words.
    step: str
    product_id: int
    #: Customer or distributor name, when the code belongs to one.
    account: str | None = None
    note: str | None = None
    line_ids: list[int] = field(default_factory=list)
    job_ids: set[int] = field(default_factory=set)
    units: float = 0.0
    #: Stored figures that would be added, and existing ones that would change.
    facts_new: set[str] = field(default_factory=set)
    facts_changed: set[str] = field(default_factory=set)

    def stamp(self) -> str:
        """Changes when anything the person saw for this code changes."""
        seen = (
            self.key, self.product_id, sorted(self.line_ids), round(self.units, 4),
            sorted(self.facts_new), sorted(self.facts_changed),
        )
        return hashlib.sha256(repr(seen).encode()).hexdigest()[:32]


@dataclass(frozen=True)
class Other:
    """Rows that hold one product and would get another one today."""

    code: str
    stored_product_id: int
    product_id: int
    rows: int
    job_id: int | None = None
    account_id: int | None = None


@dataclass
class Found:
    codes: list[CodeFill]
    #: reason -> rows that would get a product but are left out
    left_out: dict[str, int] = field(default_factory=dict)
    #: Rows without a product that were looked at.
    open_rows: int = 0
    #: Kept by the importer between finding and filling.
    context: Any = None


@dataclass(frozen=True)
class Scope:
    """Rows of one table a step can touch."""

    #: The table: ``Model.__table__``, or ``sqlalchemy.table`` for one without a model.
    table: Any
    where: tuple[Any, ...]
    #: Worked out from other figures. When these changed since, undo works them out again.
    derived: bool = False


class Importer(Protocol):
    key: str
    label: str

    def find(self, db: Session, tenant_id: str) -> Found: ...

    def scopes(self, db: Session, found: Found, picked: list[CodeFill], tenant_id: str) -> list[Scope]: ...

    def fill(self, db: Session, found: Found, picked: list[CodeFill], tenant_id: str) -> None: ...

    def rework_derived(self, db: Session, tenant_id: str, touched: list[dict[str, int]]) -> None: ...

    def after_undo(self, db: Session, tenant_id: str, gone: dict[str, list[dict[str, Any]]]) -> list[dict[str, int]]:
        """``gone``: per table the rows as they were just before the undo. Returns what to work out again."""
        ...

    def others(self, db: Session, tenant_id: str) -> Iterable[Other]: ...

    def account_names(self, db: Session, ids: set[int]) -> dict[int, str]: ...


def in_chunks(values: Iterable[Any], size: int = _CHUNK) -> Iterator[list[Any]]:
    held = list(values)
    for start in range(0, len(held), size):
        yield held[start : start + size]


def importers() -> dict[str, Importer]:
    from app.services.imports.stored_row_fill.distributor_sales import DistributorSales
    from app.services.imports.stored_row_fill.line_ups import LineUps
    from app.services.imports.stored_row_fill.sell_through import SellThrough
    from app.services.imports.stored_row_fill.shipments import Shipments

    return {i.key: i for i in (SellThrough(), Shipments(), DistributorSales(), LineUps())}


def importer_for(key: str) -> Importer:
    found = importers().get(key)
    if found is None:
        raise FillError("This import type has no list of rows to fill.")
    return found


def product_labels(db: Session, ids: Iterable[int], tenant_id: str) -> dict[int, dict[str, Any]]:
    index = get_product_resolution_index(db, tenant_id=tenant_id)
    out: dict[int, dict[str, Any]] = {}
    for pid in {int(i) for i in ids}:
        row = index.products_by_id.get(pid) or db.get(DimProduct, pid)
        out[pid] = {
            "product": getattr(row, "sales_model_name", None) or getattr(row, "sku", None),
            "part_number": getattr(row, "part_number", None) or getattr(row, "sku", None),
        }
    return out


def preview(db: Session, importer_key: str, tenant_id: str) -> dict[str, Any]:
    """What could be filled now. Reads only."""
    importer = importer_for(importer_key)
    found = importer.find(db, tenant_id)
    labels = product_labels(db, (c.product_id for c in found.codes), tenant_id)
    return {
        "importer": importer.key,
        "label": importer.label,
        "open_rows": found.open_rows,
        "rows": sum(len(c.line_ids) for c in found.codes),
        "units": round(sum(c.units for c in found.codes), 4),
        "codes": [
            {
                "key": c.key,
                "stamp": c.stamp(),
                "code": c.code,
                "account": c.account,
                "step": c.step,
                "note": c.note,
                "product_id": c.product_id,
                **labels[c.product_id],
                "rows": len(c.line_ids),
                "units": round(c.units, 4),
                "facts_new": len(c.facts_new),
                "facts_changed": len(c.facts_changed),
                "job_ids": sorted(c.job_ids),
            }
            for c in sorted(found.codes, key=lambda c: (-len(c.line_ids), c.code, c.key))
        ],
        "left_out": [
            {"reason": reason, "label": LEFT_OUT_LABELS[reason], "rows": rows}
            for reason, rows in found.left_out.items()
            if rows
        ],
    }


def other_products(db: Session, importer_key: str, tenant_id: str) -> dict[str, Any]:
    """Rows that have a product and would get another one today. Reads only; nothing changes these rows.

    A product a person chose is not in the list. A row the matcher leaves open today is not either:
    its product stands.
    """
    importer = importer_for(importer_key)
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    for o in importer.others(db, tenant_id):
        key = (o.account_id, o.code.strip().lower(), o.stored_product_id, o.product_id)
        group = groups.setdefault(key, {"code": o.code, "rows": 0, "job_ids": set()})
        group["rows"] += o.rows
        if o.job_id is not None:
            group["job_ids"].add(o.job_id)
    labels = product_labels(db, {p for k in groups for p in k[2:]}, tenant_id)
    names = importer.account_names(db, {k[0] for k in groups if k[0] is not None})
    codes = [
        {
            "key": "|".join(map(str, (account or "", token, stored, today))),
            "code": g["code"],
            "account": names.get(account),
            "rows": g["rows"],
            "job_ids": sorted(g["job_ids"]),
            "stored_product": labels[stored]["product"],
            "stored_part_number": labels[stored]["part_number"],
            "product": labels[today]["product"],
            "part_number": labels[today]["part_number"],
        }
        for (account, token, stored, today), g in groups.items()
    ]
    codes.sort(key=lambda c: (-c["rows"], c["code"], c["key"]))
    return {
        "importer": importer.key, "label": importer.label, "rows": sum(c["rows"] for c in codes), "codes": codes,
    }


# ---------------------------------------------------------------------- the rows themselves


def _whole_row(t: Any) -> Any:
    return cast(func.to_jsonb(literal_column(t.name)), Text)


def _named(name: str) -> Any:
    if not name.isidentifier():
        raise FillError("This filling step cannot be read.")
    return table(name, column("id", Integer))


def _md5(value: str) -> str:
    return hashlib.md5(value.encode()).hexdigest()  # noqa: S324 - only to compare


def read_rows(db: Session, scope: Scope) -> dict[int, str]:
    db.flush()
    t = scope.table
    return {int(i): row for i, row in db.execute(select(t.c.id, _whole_row(t)).where(*scope.where))}


def _rows_by_id(db: Session, t: Any, ids: Iterable[int]) -> dict[int, str]:
    """The rows as they are now, held for this transaction."""
    out: dict[int, str] = {}
    lock = t.name not in _NEVER_CHANGED
    for chunk in in_chunks(sorted(ids)):
        stmt = select(t.c.id, _whole_row(t)).where(t.c.id.in_(chunk)).order_by(t.c.id)
        out.update((int(i), row) for i, row in db.execute(stmt.with_for_update() if lock else stmt))
    return out


def _difference(scope: Scope, before: dict[int, str], after: dict[int, str]) -> dict[str, Any] | None:
    changed = [
        {"id": i, "before": row, "after": _md5(after[i])}
        for i, row in before.items()
        if i in after and after[i] != row
    ]
    kept = {
        "table": scope.table.name,
        "derived": scope.derived,
        "added": [{"id": i, "after": _md5(row)} for i, row in after.items() if i not in before],
        "changed": changed,
        "removed": [{"id": i, "before": row} for i, row in before.items() if i not in after],
    }
    if not (kept["added"] or kept["changed"] or kept["removed"]):
        return None
    if scope.derived:
        # What to work out again when these rows are no longer as this step left them.
        rows = [json.loads(row) for row in (*before.values(), *after.values())]
        kept["about"] = [
            {"customer_id": c, "product_id": p} for c, p in sorted({(r["customer_id"], r["product_id"]) for r in rows})
        ]
    return kept


def close_candidates(db: Session, entity_type: str, filled: dict[tuple[int, str], list[Any]]) -> None:
    """A code with no open row left is no longer a question; one with rows left counts only those.

    ``filled``: (job, code as the question is kept) -> units of each filled row.
    """
    if not filled:
        return
    for candidate in db.scalars(
        select(Candidate).where(
            Candidate.entity_type == entity_type,
            Candidate.status == "needs_review",
            tuple_(Candidate.import_job_id, Candidate.normalized_key).in_(list(filled)),
        )
    ):
        units = filled[(int(candidate.import_job_id), candidate.normalized_key)]
        left = int(candidate.row_count or 0) - len(units)
        if left <= 0:
            db.delete(candidate)
            continue
        candidate.row_count = left
        if candidate.total_units is not None:
            candidate.total_units = float(candidate.total_units) - sum(float(u or 0) for u in units)
    db.flush()


def candidate_scope(entity_type: str, keys: Iterable[tuple[int, str]]) -> Scope:
    return Scope(
        Candidate.__table__,
        (
            Candidate.entity_type == entity_type,
            tuple_(Candidate.import_job_id, Candidate.normalized_key).in_(list(keys)),
        ),
    )


# ---------------------------------------------------------------------- one step


def _one_at_a_time(db: Session, tenant_id: str) -> None:
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"{TARGET}:{tenant_id}"))))


def fill(
    db: Session,
    importer_key: str,
    picks: Sequence[dict[str, str]],
    *,
    tenant_id: str,
    user: dict[str, Any] | None,
) -> dict[str, Any]:
    """Fill the picked codes, all or none, and keep what is needed to take it back.

    Everything is found again here. A pick whose rows, product or figures are no longer what the
    person saw stops the whole step. The caller commits.
    """
    if not picks:
        raise FillError("Pick at least one code.")
    importer = importer_for(importer_key)
    _one_at_a_time(db, tenant_id)
    found = importer.find(db, tenant_id)
    now = {c.key: c for c in found.codes}
    picked: list[CodeFill] = []
    for pick in {p["key"]: p for p in picks}.values():
        code = now.get(pick["key"])
        if code is None or code.stamp() != pick["stamp"]:
            raise FillError(CHANGED_SINCE)
        picked.append(code)

    # Distributor sales that gave way to another file are put back for the step and settled after it, so
    # that the images hold what this step did and nothing else.
    accounts = {int(a) for a in getattr(importer, "accounts_of", lambda *_: ())(found, picked)}
    lock_distributors(db, accounts)
    bring_back_all(db, accounts)
    scopes = importer.scopes(db, found, picked, tenant_id)
    before = [read_rows(db, s) for s in scopes]
    importer.fill(db, found, picked, tenant_id)
    after = [read_rows(db, s) for s in scopes]
    images = [d for d in map(_difference, scopes, before, after) if d is not None]
    settle(db, accounts, tenant_id=tenant_id)

    labels = product_labels(db, (c.product_id for c in picked), tenant_id)
    figures = [i for i in images if i["table"].startswith("fact_") and not i["table"].endswith("_superseded")]
    summary = {
        "importer": importer.key,
        "label": importer.label,
        "codes": len(picked),
        "rows": sum(len(c.line_ids) for c in picked),
        "units": round(sum(c.units for c in picked), 4),
        "facts_added": sum(len(i["added"]) for i in figures),
        "facts_changed": sum(len(i["changed"]) for i in figures),
        "facts_replaced": sum(len(i["removed"]) for i in figures),
    }
    event = record_steward_audit_sync(
        {**(user or {}), "tenant_id": tenant_id},
        action=FILL,
        importer=importer.key,
        entity_type="product",
        target_dim=TARGET,
        payload={
            "summary": summary,
            "codes": [
                {
                    "code": c.code, "account": c.account, "product_id": c.product_id, **labels[c.product_id],
                    "step": c.step, "rows": len(c.line_ids), "units": round(c.units, 4),
                }
                for c in picked
            ],
            IMAGES: images,
        },
        db=db,
    )
    return {"fill_id": int(event.id), **summary, "distributor_ids": sorted(accounts)}


def undo(db: Session, fill_id: int, *, tenant_id: str, user: dict[str, Any] | None) -> dict[str, Any]:
    """Put every row of one filling step back exactly as it was. All or nothing. The caller commits."""
    _one_at_a_time(db, tenant_id)
    event = db.get(StewardAuditEvent, int(fill_id))
    if event is None or event.action != FILL or event.tenant_id != tenant_id:
        raise FillError("This filling step was not found.")
    if fill_id in _undone(db, tenant_id):
        raise FillError("This filling step was already undone.")
    payload = event.payload_json or {}
    rework: list[dict[str, int]] = []
    todo = []
    accounts = {
        int(d)
        for image in payload.get(IMAGES) or [] if image["table"] == _DISTRIBUTOR_LINES
        for row in image["changed"] if (d := json.loads(row["before"]).get("resolved_distributor_id"))
    }
    lock_distributors(db, accounts)
    bring_back_all(db, accounts)
    gone: dict[str, list[dict[str, Any]]] = {}
    for image in payload.get(IMAGES) or []:
        t = _named(image["table"])
        left = {int(r["id"]): r["after"] for r in (*image["added"], *image["changed"])}
        stored = _rows_by_id(db, t, left)
        same = all(i in stored and _md5(stored[i]) == after for i, after in left.items()) and not _rows_by_id(
            db, t, (int(r["id"]) for r in image["removed"])
        )
        if same:
            todo.append(image)
            gone[image["table"]] = [json.loads(row) for row in stored.values()]
        elif image["derived"]:
            rework += image["about"]
        else:
            raise FillError(
                "This step cannot be undone any more: a later load or a person changed rows it filled. Nothing was changed."
            )

    try:
        with db.begin_nested():
            for image in todo:
                _put_back(db, image)
    except IntegrityError as exc:
        raise FillError(
            "This step cannot be undone any more: a later load stored the same figures again. Nothing was changed."
        ) from exc
    db.expire_all()
    settle(db, accounts, tenant_id=tenant_id)
    rework += importer_for(event.importer).after_undo(db, tenant_id, gone)
    if rework:
        importer_for(event.importer).rework_derived(db, tenant_id, rework)
    summary = payload.get("summary") or {}
    record_steward_audit_sync(
        {**(user or {}), "tenant_id": tenant_id},
        action=UNDO,
        importer=event.importer,
        entity_type="product",
        target_dim=TARGET,
        target_id=int(fill_id),
        payload={"summary": summary},
        db=db,
    )
    return {"fill_id": int(fill_id), **summary, "distributor_ids": sorted(accounts)}


def _put_back(db: Session, image: dict[str, Any]) -> None:
    """One table: take out what was added, bring back what was removed, restore what changed."""
    name = image["table"]
    columns = db.scalars(
        text(
            "SELECT quote_ident(attname) FROM pg_attribute "
            "WHERE attrelid = CAST(:t AS regclass) AND attnum > 0 AND NOT attisdropped AND attname <> 'id'"
        ),
        {"t": name},
    ).all()
    done = 0
    for chunk in in_chunks(int(r["id"]) for r in image["added"]):
        done += db.execute(text(f"DELETE FROM {name} WHERE id = ANY(:ids)"), {"ids": chunk}).rowcount
    stored_as = f"SELECT p.* FROM unnest(CAST(:rows AS text[])) AS r, jsonb_populate_record(NULL::{name}, r::jsonb) AS p"
    for chunk in in_chunks((r["before"] for r in image["removed"]), 1000):
        done += db.execute(text(f"INSERT INTO {name} {stored_as}"), {"rows": chunk}).rowcount
    sets = ", ".join(f"{c} = b.{c}" for c in columns)
    for chunk in in_chunks((r["before"] for r in image["changed"]), 1000):
        done += db.execute(
            text(f"UPDATE {name} AS t SET {sets} FROM ({stored_as}) AS b WHERE t.id = b.id"), {"rows": chunk}
        ).rowcount
    if done != len(image["added"]) + len(image["removed"]) + len(image["changed"]):
        raise FillError("You cannot change every row of this step, so nothing was undone.")


def _undone(db: Session, tenant_id: str) -> set[int]:
    return {
        int(i)
        for i in db.scalars(
            select(StewardAuditEvent.target_id).where(
                StewardAuditEvent.tenant_id == tenant_id,
                StewardAuditEvent.action == UNDO,
                StewardAuditEvent.target_dim == TARGET,
                StewardAuditEvent.target_id.is_not(None),
            )
        )
    }


def steps(db: Session, importer_key: str, tenant_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
    """Earlier filling steps of one importer, newest first."""
    importer = importer_for(importer_key)
    undone = {
        int(e.target_id): (e.created_at, e.actor)
        for e in db.execute(
            select(StewardAuditEvent.target_id, StewardAuditEvent.created_at, StewardAuditEvent.actor).where(
                StewardAuditEvent.tenant_id == tenant_id,
                StewardAuditEvent.action == UNDO,
                StewardAuditEvent.importer == importer.key,
                StewardAuditEvent.target_id.is_not(None),
            )
        )
    }
    out = []
    for e in db.execute(
        select(
            StewardAuditEvent.id, StewardAuditEvent.created_at, StewardAuditEvent.actor,
            StewardAuditEvent.payload_json["summary"].label("summary"),
        )
        .where(
            StewardAuditEvent.tenant_id == tenant_id,
            StewardAuditEvent.action == FILL,
            StewardAuditEvent.importer == importer.key,
        )
        .order_by(StewardAuditEvent.id.desc())
        .limit(limit)
    ):
        when, who = undone.get(int(e.id), (None, None))
        out.append(
            {"fill_id": int(e.id), "filled_at": e.created_at, "filled_by": e.actor, **(e.summary or {}),
             "undone_at": when, "undone_by": who}
        )
    return out
