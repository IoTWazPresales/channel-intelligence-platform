"""Physical customer FK repoint with all-or-nothing zero-ref guard (full merge).

Derived rows and unique keys:

- DERIVED tables the post-apply recompute rebuilds (``DERIVED_REPLACED``: customer velocity, and
  demand forecast rows that are not steward overrides) are not repointed. The loser's rows are
  deleted inside the merge transaction, and the merge enqueues the existing velocity recompute
  (which chains forecasting and demand forecast) for the distributors involved after commit.
- Every other table keeps its rows. A row that would collide with the keeper's row on a unique
  key (``merge_key_collisions``) is EVIDENCE: the preview reports it and the merge is blocked,
  never silently deleted or overwritten. The preview and the merge run the same check.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Session

from app.models.commercial_planner import CommercialCustomerTerm
from app.models.customer_report_config import CustomerReportConfig
from app.models.dimensions import DimCustomer
from app.models.import_distributor_si import CustomerSourceTokenAlias, ImportEntityMappingCandidate
from app.services.customer_fk_discovery import (
    TENANT_BOUND_TABLE_SETTINGS,
    discover_customer_fk_columns,
    extra_customer_ref_specs,
)
from app.services.customer_usage import _CUSTOMER_MAPPING_ENTITY_TYPES

# DERIVED tables rebuilt by the post-apply recompute (velocity -> forecasting -> demand forecast).
# table -> SQL predicate for the loser rows the merge deletes (the rest are repointed like any row).
DERIVED_REPLACED: dict[str, str] = {
    "fact_customer_velocity": "TRUE",
    # A steward override is input, not derived: it is repointed and its key is checked.
    "fact_demand_forecast": "is_override IS NOT TRUE",
}
DERIVED_REPLACED_REASON = "Recomputed for the keeper after the merge"

# Tables where repoint uses row-level dedup instead of blind UPDATE (unique per customer_id).
_UNIQUE_PER_CUSTOMER_TABLES = frozenset(
    {
        "commercial_customer_term",
        "customer_report_config",
    }
)


class CustomerFullRepointAbortError(RuntimeError):
    def __init__(self, message: str, *, loser_id: int, table: str | None = None, remaining: int = 0):
        self.loser_id = int(loser_id)
        self.table = table
        self.remaining = int(remaining)
        super().__init__(message)


def _customer_tenant(db: Session, customer_id: int) -> str | None:
    """The customer's tenant, or None when no such customer row exists."""
    return db.scalar(select(DimCustomer.tenant_id).where(DimCustomer.id == int(customer_id)))


@contextmanager
def tenant_bound_context(
    db: Session,
    pairs: tuple[tuple[str, str], ...],
    *,
    customer_id: int,
    keeper_id: int | None = None,
) -> Iterator[None]:
    """Bind the customers' tenant for tenant-bound row-security tables, then restore it.

    Does nothing unless one of ``pairs`` is a tenant-bound table. Refuses (rather than
    skipping) when the tenant cannot be known: a blank tenant, or a keeper in another
    tenant than the loser, because a row cannot move between tenants. A customer row
    that does not exist cannot be referenced by any row (foreign key), so there is
    nothing to bind and the count is truthfully zero.
    """
    settings = sorted(
        {TENANT_BOUND_TABLE_SETTINGS[t] for t, _column in pairs if t in TENANT_BOUND_TABLE_SETTINGS}
    )
    if not settings:
        yield
        return
    tenant = _customer_tenant(db, customer_id)
    if tenant is None:
        yield
        return
    if not tenant.strip():
        raise CustomerFullRepointAbortError(
            f"customer {customer_id} has no tenant; cannot bind tenant row security for {', '.join(sorted(t for t, _c in pairs if t in TENANT_BOUND_TABLE_SETTINGS))}",
            loser_id=int(customer_id),
        )
    if keeper_id is not None:
        keeper_tenant = _customer_tenant(db, keeper_id)
        if (keeper_tenant or "").strip() != tenant.strip():
            raise CustomerFullRepointAbortError(
                f"keeper {keeper_id} and loser {customer_id} are not in the same tenant; "
                "tenant-bound rows cannot move between tenants",
                loser_id=int(customer_id),
            )
    saved = {
        name: db.execute(text("SELECT current_setting(:g, true)"), {"g": name}).scalar()
        for name in settings
    }
    try:
        for name in settings:
            db.execute(text("SELECT set_config(:g, :t, true)"), {"g": name, "t": tenant})
        yield
    finally:
        try:
            for name, value in saved.items():
                db.execute(
                    text("SELECT set_config(:g, :t, true)"),
                    {"g": name, "t": "" if value is None else str(value)},
                )
        except DBAPIError:
            # The transaction already failed; its local settings end with it.
            pass


_UNIQUE_KEYS_SQL = text(
    """
    SELECT i.indexrelid::regclass::text AS index_name,
           pg_get_expr(i.indpred, i.indrelid) AS predicate,
           i.indnullsnotdistinct AS nulls_not_distinct,
           ARRAY(SELECT pg_get_indexdef(i.indexrelid, g, true)
                 FROM generate_series(1, i.indnkeyatts) g) AS exprs
    FROM pg_index i
    JOIN pg_class c ON c.oid = i.indrelid
    WHERE c.relname = :table AND i.indisunique AND NOT i.indisprimary
    ORDER BY 1
    """
)


def _unique_keys(db: Session, table: str, column: str) -> list[dict[str, Any]]:
    """Unique constraints and unique indexes on ``table`` whose key includes ``column``."""
    out: list[dict[str, Any]] = []
    for row in db.execute(_UNIQUE_KEYS_SQL, {"table": table}).mappings():
        exprs = [str(e) for e in row["exprs"]]
        if column in exprs:
            out.append({**row, "exprs": exprs})
    return out


def _remaining_predicate(table: str) -> str:
    """The loser rows a merge repoints (not deleted as derived)."""
    deleted = DERIVED_REPLACED.get(table)
    return "TRUE" if deleted is None else f"NOT ({deleted})"


def derived_rows_to_replace(db: Session, loser_id: int) -> dict[str, int]:
    """Per derived table, the loser rows the merge deletes and the recompute rebuilds."""
    out: dict[str, int] = {}
    for table, predicate in DERIVED_REPLACED.items():
        try:
            with db.begin_nested():
                n = int(
                    db.execute(
                        text(f"SELECT count(*) FROM {table} WHERE customer_id = :lid AND ({predicate})"),
                        {"lid": int(loser_id)},
                    ).scalar()
                    or 0
                )
        except ProgrammingError:
            n = 0
        if n:
            out[table] = n
    return out


def merge_key_collisions(
    db: Session,
    *,
    loser_id: int,
    keeper_id: int,
    earlier_loser_ids: list[int] | tuple[int, ...] = (),
) -> list[dict[str, Any]]:
    """Loser rows that would collide on a unique key once repointed to the keeper.

    The keeper side is the keeper's rows plus the rows of losers merged before this one in the
    same merge. Derived rows the merge deletes are left out on both sides. NULLs never collide
    unless the index is NULLS NOT DISTINCT. Tables deduplicated per customer
    (``_UNIQUE_PER_CUSTOMER_TABLES``) keep their existing rule.
    """
    lid, kid = int(loser_id), int(keeper_id)
    earlier = [int(x) for x in earlier_loser_ids]
    pairs = discover_customer_fk_columns(db)
    targets = [*pairs, *((t, c) for t, c, _w in extra_customer_ref_specs())]
    found: list[dict[str, Any]] = []
    with tenant_bound_context(db, pairs, customer_id=lid, keeper_id=kid):
        for table, column in targets:
            if table in _UNIQUE_PER_CUSTOMER_TABLES or (table, column) == ("dim_customer", "merged_into_customer_id"):
                continue
            remain = _remaining_predicate(table)
            for key in _unique_keys(db, table, column):
                exprs = key["exprs"]
                pred = f" AND ({key['predicate']})" if key["predicate"] else ""
                names = ", ".join(f"c{n}" for n in range(len(exprs)))
                loser_proj = ", ".join(":kid" if e == column else e for e in exprs)
                keeper_proj = ", ".join(":kid" if e == column else e for e in exprs)
                match = " AND ".join(
                    f"l.c{n} IS NOT DISTINCT FROM k.c{n}" if key["nulls_not_distinct"] else f"l.c{n} = k.c{n}"
                    for n in range(len(exprs))
                )
                sql = (
                    f"SELECT count(*) FROM (SELECT {loser_proj} FROM {table} "
                    f"WHERE {column} = :lid AND ({remain}){pred}) AS l({names}) "
                    f"WHERE EXISTS (SELECT 1 FROM (SELECT {keeper_proj} FROM {table} "
                    f"WHERE ({column} = :kid OR ({column} = ANY(:earlier) AND ({remain}))){pred}) "
                    f"AS k({names}) WHERE {match})"
                )
                try:
                    with db.begin_nested():
                        n = int(
                            db.execute(text(sql), {"lid": lid, "kid": kid, "earlier": earlier}).scalar() or 0
                        )
                except ProgrammingError:
                    n = 0
                if n:
                    key_cols = [e for e in exprs if e != column]
                    found.append(
                        {
                            "table": table,
                            "column": column,
                            "unique_key": key["index_name"],
                            "rows": n,
                            "reason": (
                                f"{n} row(s) in {table} already exist for the keeper with the same "
                                f"{', '.join(key_cols) or column}. Merging would duplicate source records, "
                                "so the merge is blocked until they are resolved."
                            ),
                        }
                    )
    return found


def count_customer_fk_refs(db: Session, customer_id: int) -> dict[str, int]:
    """Count rows referencing ``customer_id`` per discovered FK column."""
    cid = int(customer_id)
    counts: dict[str, int] = {}
    pairs = discover_customer_fk_columns(db)
    with tenant_bound_context(db, pairs, customer_id=cid):
        for table, column in pairs:
            key = f"{table}.{column}"
            try:
                with db.begin_nested():
                    n = int(
                        db.execute(
                            text(f"SELECT count(*) FROM {table} WHERE {column} = :cid"),
                            {"cid": cid},
                        ).scalar()
                        or 0
                    )
            except ProgrammingError:
                n = 0
            if n:
                counts[key] = n

    for table, column, where_extra in extra_customer_ref_specs():
        key = f"{table}.{column}"
        try:
            with db.begin_nested():
                n = int(
                    db.execute(
                        text(
                            f"SELECT count(*) FROM {table} WHERE {column} = :cid AND ({where_extra})"
                        ),
                        {"cid": cid},
                    ).scalar()
                    or 0
                )
        except ProgrammingError:
            n = 0
        if n:
            counts[key] = n
    return counts


def _strict_loser_ref_counts(db: Session, loser_id: int) -> dict[str, int]:
    return count_customer_fk_refs(db, int(loser_id))


def _assert_zero_loser_refs(db: Session, loser_id: int) -> None:
    for key, remaining in _strict_loser_ref_counts(db, int(loser_id)).items():
        if remaining > 0:
            table = key.split(".", 1)[0]
            raise CustomerFullRepointAbortError(
                f"dim_customer loser {loser_id} still referenced by {remaining} row(s) in {key} after repoint",
                loser_id=int(loser_id),
                table=table,
                remaining=remaining,
            )


def _require_repoint_rowcount(*, expected: int, actual: int, table: str, loser_id: int) -> None:
    if expected > 0 and actual != expected:
        raise CustomerFullRepointAbortError(
            f"repoint {table} for customer loser {loser_id}: expected {expected} row(s) updated, got {actual}",
            loser_id=int(loser_id),
            table=table,
            remaining=expected,
        )


def _repoint_customer_aliases_with_dedup(db: Session, *, keeper_id: int, loser_id: int) -> dict[str, int]:
    stats = {"updated": 0, "deleted_dup": 0}
    aliases = list(
        db.scalars(select(CustomerSourceTokenAlias).where(CustomerSourceTokenAlias.customer_id == int(loser_id))).all()
    )
    for al in aliases:
        dup = db.scalars(
            select(CustomerSourceTokenAlias)
            .where(
                CustomerSourceTokenAlias.customer_id == int(keeper_id),
                CustomerSourceTokenAlias.normalized_token == al.normalized_token,
                CustomerSourceTokenAlias.raw_token == al.raw_token,
                func.coalesce(CustomerSourceTokenAlias.source_definition_id, -1)
                == func.coalesce(al.source_definition_id, -1),
                func.coalesce(CustomerSourceTokenAlias.distributor_id, -1)
                == func.coalesce(al.distributor_id, -1),
            )
            .limit(1)
        ).first()
        if dup is not None:
            db.delete(al)
            stats["deleted_dup"] += 1
        else:
            al.customer_id = int(keeper_id)
            db.add(al)
            stats["updated"] += 1
    return stats


def _repoint_unique_per_customer_row(db: Session, *, table: str, keeper_id: int, loser_id: int) -> dict[str, int]:
    """Repoint or delete when ``customer_id`` is unique on the table."""
    stats = {"updated": 0, "deleted_dup": 0}
    if table == "commercial_customer_term":
        loser_row = db.scalar(select(CommercialCustomerTerm).where(CommercialCustomerTerm.customer_id == int(loser_id)))
        if loser_row is None:
            return stats
        keeper_exists = db.scalar(
            select(CommercialCustomerTerm.id).where(CommercialCustomerTerm.customer_id == int(keeper_id)).limit(1)
        )
        if keeper_exists is not None:
            db.delete(loser_row)
            stats["deleted_dup"] += 1
        else:
            loser_row.customer_id = int(keeper_id)
            db.add(loser_row)
            stats["updated"] += 1
        return stats
    if table == "customer_report_config":
        loser_row = db.scalar(select(CustomerReportConfig).where(CustomerReportConfig.customer_id == int(loser_id)))
        if loser_row is None:
            return stats
        keeper_exists = db.scalar(
            select(CustomerReportConfig.id).where(CustomerReportConfig.customer_id == int(keeper_id)).limit(1)
        )
        if keeper_exists is not None:
            db.delete(loser_row)
            stats["deleted_dup"] += 1
        else:
            loser_row.customer_id = int(keeper_id)
            db.add(loser_row)
            stats["updated"] += 1
        return stats
    return stats


def _repoint_import_mapping_candidates(db: Session, *, keeper_id: int, loser_id: int) -> int:
    rows = list(
        db.scalars(
            select(ImportEntityMappingCandidate).where(
                ImportEntityMappingCandidate.suggested_entity_id == int(loser_id),
                ImportEntityMappingCandidate.entity_type.in_(_CUSTOMER_MAPPING_ENTITY_TYPES),
            )
        ).all()
    )
    updated = 0
    for row in rows:
        row.suggested_entity_id = int(keeper_id)
        db.add(row)
        updated += 1
    return updated


def _replace_derived_rows(db: Session, loser_id: int) -> tuple[dict[str, int], list[int]]:
    """Delete the loser's ``DERIVED_REPLACED`` rows. Returns the rows deleted per table and the
    distributors whose velocity and forecasts the keeper needs rebuilt: the loser's sell-out moves
    to the keeper, and its derived rows are gone."""
    lid = int(loser_id)
    distributors: set[int] = set()
    for table in ("fact_sales_sellout", *DERIVED_REPLACED):
        try:
            with db.begin_nested():
                distributors |= {
                    int(d)
                    for d in db.execute(
                        text(f"SELECT DISTINCT distributor_id FROM {table} WHERE customer_id = :lid"),
                        {"lid": lid},
                    ).scalars()
                    if d is not None
                }
        except ProgrammingError:
            pass
    deleted: dict[str, int] = {}
    for table, predicate in DERIVED_REPLACED.items():
        try:
            with db.begin_nested():
                n = int(
                    db.execute(
                        text(f"DELETE FROM {table} WHERE customer_id = :lid AND ({predicate})"), {"lid": lid}
                    ).rowcount
                    or 0
                )
        except ProgrammingError:
            n = 0
        if n:
            deleted[table] = n
    return deleted, sorted(distributors)


def repoint_customer_footprint_full(
    db: Session,
    *,
    loser_id: int,
    keeper_id: int,
    expected_counts: dict[str, int] | None = None,
    replace_derived: bool = False,
) -> dict[str, Any]:
    """Repoint every discovered FK from loser → keeper; abort if any ref remains on loser.

    ``replace_derived``: delete the loser's ``DERIVED_REPLACED`` rows instead of repointing them.
    Only a caller that queues the recompute afterwards (the full merge) may pass it."""
    kid, lid = int(keeper_id), int(loser_id)
    if kid == lid:
        raise CustomerFullRepointAbortError("keeper and loser must differ", loser_id=lid)

    stats: dict[str, Any] = {
        "table_updates": {},
        "alias_dedup": {},
        "mapping_candidates": 0,
        "derived_deleted": {},
        "recompute_distributor_ids": [],
    }

    if replace_derived:
        stats["derived_deleted"], stats["recompute_distributor_ids"] = _replace_derived_rows(db, lid)

    alias_stats = _repoint_customer_aliases_with_dedup(db, keeper_id=kid, loser_id=lid)
    stats["alias_dedup"] = alias_stats

    for table in _UNIQUE_PER_CUSTOMER_TABLES:
        u = _repoint_unique_per_customer_row(db, table=table, keeper_id=kid, loser_id=lid)
        if u["updated"] or u["deleted_dup"]:
            stats["table_updates"][table] = u

    mapping_updates = _repoint_import_mapping_candidates(db, keeper_id=kid, loser_id=lid)
    stats["mapping_candidates"] = mapping_updates

    pairs = discover_customer_fk_columns(db)
    # Tenant-bound row-security tables (customer calendar) are counted and updated under
    # the customers' tenant, or forced row security would hide their rows from the merge.
    with tenant_bound_context(db, pairs, customer_id=lid, keeper_id=kid):
        for table, column in pairs:
            if table in _UNIQUE_PER_CUSTOMER_TABLES:
                continue
            if table == "customer_source_token_alias":
                continue
            key = f"{table}.{column}"
            expected = int((expected_counts or {}).get(key, -1))
            try:
                before = int(
                    db.execute(text(f"SELECT count(*) FROM {table} WHERE {column} = :lid"), {"lid": lid}).scalar()
                    or 0
                )
                if before == 0:
                    continue
                r = db.execute(
                    text(f"UPDATE {table} SET {column} = :kid WHERE {column} = :lid"),
                    {"kid": kid, "lid": lid},
                )
                actual = int(r.rowcount or 0)
                # Tombstone chain flatten, and derived tables whose loser rows were just deleted:
                # verify against the live before-count, not the preview snapshot.
                rowcount_expected = (
                    before
                    if (table == "dim_customer" and column == "merged_into_customer_id") or table in DERIVED_REPLACED
                    else expected
                )
                if rowcount_expected >= 0:
                    _require_repoint_rowcount(expected=rowcount_expected, actual=actual, table=key, loser_id=lid)
                elif before > 0:
                    _require_repoint_rowcount(expected=before, actual=actual, table=key, loser_id=lid)
                stats["table_updates"][key] = actual
            except ProgrammingError as exc:
                raise CustomerFullRepointAbortError(
                    f"repoint failed for {key}: {exc}",
                    loser_id=lid,
                    table=table,
                ) from exc

        db.flush()
        _assert_zero_loser_refs(db, lid)
    return stats
