"""Names a person set aside, and the rows that are left out of the import because of them.

An ignore is kept on each staged row, per entity: ``flags_json.steward_ignored.<entity>`` with who,
when and why. ``skip_apply`` says that the row is not loaded. The file itself can also say that
(under discussion, or a status it does not know), so bringing a name back loads a row again only
when the file does not leave it out and no other ignored name is on it.

Rows from before this module carry a product ignore as ``steward_ignore_reason_code``. It is read as
the same thing.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, case, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.orm import Session

from app.models.cpor_historical import ImportCporHistoricalStagingLine
from app.models.cpor_payment import ImportCporPaymentStagingLine

IGNORED_KEY = "steward_ignored"
#: What an earlier version wrote for a product. ``diagnostics`` held nothing else.
_OLD_PRODUCT_KEYS = ("steward_ignore_reason_code", "diagnostics")
#: A payment whose numbers CIP has with another amount: it waits for a person (:mod:`...same_payment`).
PAYMENT_CHECK = "payment_check"
#: Flags of the rows that are left out for another reason than an ignored name.
FILE_LEAVES_OUT = ("under_discussion_skipped", "unknown_status", PAYMENT_CHECK)

NAME_FIELDS: dict[str, tuple[str, str]] = {
    "product": ("sales_model_token", "resolved_product_id"),
    "customer": ("customer_token", "resolved_customer_id"),
    "distributor": ("distributor_token", "resolved_distributor_id"),
}

#: The characters ``str.strip`` also removes, so a name is the same in Python and in SQL.
_BLANKS = " \t\n\r\f\v"
#: Target of a case code for which a new case is made when the payments are applied.
NEW_CASE = 0
#: What a person said about that new case (``flags_json``): its channel.
NEW_CASE_KEY = "new_case"


@dataclass(frozen=True)
class NameStore:
    """The staged rows of one importer: which table, which names are on a row, and what they match to."""

    importer: str  # in the steward audit
    line: Any
    fields: Mapping[str, tuple[str, str]]
    code: str  # the column with the case code

    @property
    def payments(self) -> bool:
        return "case" in self.fields

    def name(self, entity: str) -> Any:
        return func.trim(getattr(self.line, self.fields[entity][0]), _BLANKS)

    def target(self, entity: str) -> Any:
        return getattr(self.line, self.fields[entity][1])

    def is_open(self, entity: str) -> Any:
        """Nobody and nothing matched this name on the row yet."""
        if entity == "case":
            return and_(self.target(entity).is_(None), self.line.create_shell_case.is_(False))
        return self.target(entity).is_(None)

    def target_of(self, row: Any, entity: str) -> int | None:
        if entity == "case" and row.create_shell_case:
            return NEW_CASE
        value = getattr(row, self.fields[entity][1])
        return None if value is None else int(value)

    def flags(self) -> Any:
        column = self.line.flags_json
        return case((func.jsonb_typeof(column) == "object", column), else_=literal({}, JSONB))


HISTORICAL = NameStore("cpor", ImportCporHistoricalStagingLine, NAME_FIELDS, "case_code")
#: A payment also has a case code, which is matched to a case in CIP like a name to a customer.
PAYMENTS = NameStore(
    "cpor_payment",
    ImportCporPaymentStagingLine,
    {
        "customer": NAME_FIELDS["customer"],
        "distributor": NAME_FIELDS["distributor"],
        "case": ("external_case_code", "linked_case_id"),
    },
    "external_case_code",
)


def store_of(job: Any) -> NameStore:
    return PAYMENTS if (job.template_slug or "") == "cpor_payment_evidence" else HISTORICAL


def name_column(entity: str) -> Any:
    return HISTORICAL.name(entity)


def target_column(entity: str) -> Any:
    return HISTORICAL.target(entity)


def ignored_entities(flags: Any) -> dict[str, dict[str, Any]]:
    """What a person ignored on this row: entity -> who, when and why."""
    if not isinstance(flags, Mapping):
        return {}
    out = {e: dict(v) for e, v in (flags.get(IGNORED_KEY) or {}).items() if e in NAME_FIELDS or e == "case"}
    if flags.get(_OLD_PRODUCT_KEYS[0]):
        out.setdefault("product", {})
    return out


def file_leaves_out(flags: Any) -> bool:
    return isinstance(flags, Mapping) and any(f in FILE_LEAVES_OUT for f in flags.get("flags") or [])


def left_out_by_person(row: Any) -> bool:
    """The row would be loaded if no name on it was ignored."""
    return bool(row.skip_apply) and not file_leaves_out(row.flags_json) and bool(ignored_entities(row.flags_json))


def with_ignores(flags: dict[str, Any] | None, ignores: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The flags of a row read from the file again, with a person's earlier ignores put back."""
    return {**(flags or {}), IGNORED_KEY: {**((flags or {}).get(IGNORED_KEY) or {}), **ignores}}


# --------------------------------------------------------------------------- writing


def _ignored_of(store: NameStore) -> Any:
    return func.coalesce(store.flags().op("->", return_type=JSONB)(IGNORED_KEY), literal({}, JSONB))


def write_rows(db: Session, ids: list[int], values: dict[Any, Any], store: NameStore = HISTORICAL) -> None:
    for i in range(0, len(ids), 5000):
        db.execute(
            update(store.line)
            .where(store.line.id.in_(ids[i : i + 5000]))
            .values(values)
            .execution_options(synchronize_session=False)
        )


def ignore_cpor_tokens(
    db: Session,
    *,
    job_id: int,
    entity: str,
    tokens: Iterable[str],
    actor: str | None = None,
    notes: str | None = None,
    store: NameStore = HISTORICAL,
) -> dict[str, int]:
    """Leave every open row of these names out of the import. Returns the rows per name.

    A row that another ignored name already leaves out is marked too, so bringing that other name
    back does not bring this one back with it.
    """
    wanted = {t.strip() for t in tokens if t and t.strip()}
    if not wanted:
        return {}
    line, name, row_flags = store.line, store.name(entity), store.flags()
    has_ignore = or_(row_flags.has_key(IGNORED_KEY), row_flags.has_key(_OLD_PRODUCT_KEYS[0]))
    rows = db.execute(
        select(line.id, name, line.skip_apply)
        .where(
            line.import_job_id == job_id,
            name.in_(wanted),
            store.is_open(entity),
            or_(line.skip_apply.is_(False), has_ignore),
        )
        .order_by(line.id)
        .with_for_update()
    ).all()
    info = {
        "by": actor,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        **({"notes": notes} if notes else {}),
    }
    marked = _ignored_of(store).op("||", return_type=JSONB)(literal({entity: info}, JSONB))
    write_rows(
        db,
        [int(r[0]) for r in rows],
        {
            line.skip_apply: True,
            line.flags_json: row_flags.op("||", return_type=JSONB)(func.jsonb_build_object(IGNORED_KEY, marked)),
        },
        store,
    )
    counts: dict[str, int] = defaultdict(int)
    for _, token, skipped in rows:
        counts[token] += not skipped
    return dict(counts)


def restore_cpor_tokens(
    db: Session, *, job_id: int, entity: str, tokens: Iterable[str], store: NameStore = HISTORICAL
) -> dict[str, dict[str, int]]:
    """Take the ignore off these names. Per name: its ``rows``, and how many are ``loaded_again``."""
    wanted = {t.strip() for t in tokens if t and t.strip()}
    if not wanted:
        return {}
    line, name, row_flags, ignored = store.line, store.name(entity), store.flags(), _ignored_of(store)
    is_ignored = ignored.has_key(entity)
    if entity == "product":
        is_ignored = or_(is_ignored, row_flags.has_key(_OLD_PRODUCT_KEYS[0]))
    ids = list(
        db.scalars(
            select(line.id)
            .where(line.import_job_id == job_id, name.in_(wanted), is_ignored)
            .order_by(line.id)
            .with_for_update()
        )
    )
    rest = ignored.op("-", return_type=JSONB)(entity)
    kept = row_flags.op("-", return_type=JSONB)(IGNORED_KEY)
    still = rest != literal({}, JSONB)
    if entity == "product":
        for key in _OLD_PRODUCT_KEYS:
            kept = kept.op("-", return_type=JSONB)(key)
    else:
        still = or_(still, row_flags.has_key(_OLD_PRODUCT_KEYS[0]))
    by_file = func.coalesce(
        row_flags.op("->", return_type=JSONB)("flags").has_any(array(FILE_LEAVES_OUT)), False
    )
    write_rows(
        db,
        ids,
        {
            line.skip_apply: or_(by_file, still),
            line.flags_json: case(
                (
                    rest != literal({}, JSONB),
                    kept.op("||", return_type=JSONB)(func.jsonb_build_object(IGNORED_KEY, rest)),
                ),
                else_=kept,
            ),
        },
        store,
    )
    out: dict[str, dict[str, int]] = {}
    for i in range(0, len(ids), 5000):
        for token, skipped in db.execute(select(name, line.skip_apply).where(line.id.in_(ids[i : i + 5000]))):
            counts = out.setdefault(token, {"rows": 0, "loaded_again": 0})
            counts["rows"] += 1
            counts["loaded_again"] += not skipped
    return out


# --------------------------------------------------------------------------- reading


def ignored_names(
    staged: Iterable[Any], ids: Mapping[tuple[str, str], int]
) -> list[dict[str, Any]]:
    """Every ignored name with what it leaves out, most rows first. ``ids``: surrogate ids by name."""
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for row in staged:
        if not left_out_by_person(row):
            continue
        for entity, info in ignored_entities(row.flags_json).items():
            token = str(getattr(row, NAME_FIELDS[entity][0]) or "").strip()
            item = found.setdefault(
                (entity, token),
                {"rows": 0, "cases": set(), "units": 0.0, "support": 0.0, "info": info},
            )
            item["rows"] += 1
            item["cases"].add((row.case_code or "").strip())
            units = row.result_qty if row.result_qty is not None else row.estimate_qty
            item["units"] += float(units or 0)
            item["support"] += float(row.ttl_support or 0)
    out = [
        {
            "id": ids[entity, token],
            "entity": entity,
            "token": token,
            "row_count": item["rows"],
            "case_count": len(item["cases"] - {""}),
            "total_units": round(item["units"], 4),
            "total_support": round(item["support"], 4),
            "by": item["info"].get("by"),
            "at": item["info"].get("at"),
            "notes": item["info"].get("notes"),
        }
        for (entity, token), item in found.items()
        if (entity, token) in ids
    ]
    return sorted(out, key=lambda n: (-n["row_count"], n["entity"], n["token"].lower()))
