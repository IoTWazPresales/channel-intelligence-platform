"""Shared staging write (D-069, staging write): buffered row batches into one table.

Extracted from DSI's buffered staging flush (``distributor_sales_inventory._flush_dsi_staging_batch``
/ ``_flush_dsi_staging_buffer``). The caller supplies the table, the replace keys, the checkpoint
policy and the diagnostics; the primitive owns only "write these rows, in this order, as one batch".

* :func:`write_row_batch` writes one batch. With ``replace_on=(scope, key)`` it first deletes the
  rows of the same scope with the batch's keys (DSI's commit-retry idempotency).
* :class:`RowBatchWriter` buffers rows and writes a batch every ``batch_size`` rows. After each
  batch it calls ``on_batch(stats)``: that is where a caller commits a checkpoint (DSI) or does
  nothing (sell-through, which writes the whole job in one transaction).

Write methods, all of which store the same values as an ORM flush of the same rows:

* ``"values"``: one ``INSERT ... VALUES (...), (...)`` per batch (DSI's statement).
* ``"executemany"``: ``insert(table)`` with the batch as parameter sets.
* ``"copy"``: ``COPY ... FROM STDIN`` on the session's own connection and transaction. Each value
  goes through the column type's SQLAlchemy bind processor first, and a column a row does not set
  gets the column's Python-side scalar default, exactly as Core and the ORM do; a column with no
  Python default is left out, so the database default applies. Measured on 47,633 sell-through
  staging rows (cip_test, 13 Dec 2026): ORM add + flush 46.0 s, ``values`` 78.4 s, ``executemany``
  23.4 s, ``copy`` 14.9 s, with identical stored rows.

Rows are dicts of column name to value, in insertion order. ``values`` and ``executemany`` write
consecutive rows that set the same columns together. ``copy`` sends one column list per batch (a
row's unset columns get their default or NULL) and splits only where rows differ in setting a
column the database fills. No queries are made per row.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import Float, Numeric, Table, delete, insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

Method = Literal["values", "executemany", "copy"]


@dataclass
class RowBatchStats:
    """Diagnostics a caller can read (or log) after each batch and at the end."""

    rows: int = 0
    batches: int = 0
    statements: int = 0
    seconds: float = 0.0
    last_key: Any = None
    extra: dict[str, Any] = field(default_factory=dict)


def _runs(
    rows: Sequence[Mapping[str, Any]], group: Callable[[Mapping[str, Any]], Any]
) -> Iterable[tuple[Any, list[Mapping[str, Any]]]]:
    """Consecutive rows with the same ``group(row)``, in order."""
    run: list[Mapping[str, Any]] = []
    current: Any = None
    for row in rows:
        g = group(row)
        if run and g != current:
            yield current, run
            run = []
        current = g
        run.append(row)
    if run:
        yield current, run


def _column_set(row: Mapping[str, Any]) -> frozenset[str]:
    return frozenset(row.keys())


def _db_fills(col: Any) -> bool:
    return col.server_default is not None or (col.primary_key and col.autoincrement in (True, "auto"))


def _numeric_text(value: Any) -> Any:
    """A float bound for a NUMERIC column, as the text Postgres's float8 -> numeric cast reads it
    (``%.15g``, DBL_DIG digits). Core and the ORM send such a float as a float8 parameter that the
    server casts, so ``1.0000499999999999`` stores 1.0001 there; its repr text would store 1.0000."""
    return format(value, ".15g") if isinstance(value, float) else value


def _copy_plan(table: Table, dialect: Any, present: frozenset[str]) -> list[tuple[str, Any, bool, Any]]:
    """``(column, bind processor, has Python default, default)`` for every column COPY sends.

    Sent: every column except those the database fills (a server default, or an autoincrement
    primary key) unless the rows set them. A row that does not set a sent column gets its Python
    scalar default, or NULL when it has none: what Core and the ORM insert for that row.
    """
    plan = []
    for col in table.columns:
        if _db_fills(col) and col.name not in present:
            continue
        default = col.default
        if default is not None and not getattr(default, "is_scalar", False):
            raise NotImplementedError(f"copy: column {col.name} has a non-scalar Python default")
        proc = col.type.bind_processor(dialect)
        if isinstance(col.type, Numeric) and not isinstance(col.type, Float):
            proc = (lambda p: (lambda v: _numeric_text(p(v) if p is not None else v)))(proc)
        plan.append((col.name, proc, default is not None, default.arg if default is not None else None))
    return plan


def _copy(db: Session, table: Table, present: frozenset[str], rows: Sequence[Mapping[str, Any]]) -> None:
    conn = db.connection()
    dialect = conn.dialect
    plan = _copy_plan(table, dialect, present)
    quoted = ", ".join(dialect.identifier_preparer.quote(name) for name, *_ in plan)
    target = dialect.identifier_preparer.format_table(table)
    raw = conn.connection.dbapi_connection
    missing = object()
    with raw.cursor() as cur:
        with cur.copy(f"COPY {target} ({quoted}) FROM STDIN") as copy:
            for row in rows:
                out = []
                for name, proc, has_default, default in plan:
                    value = row.get(name, missing)
                    if value is missing:
                        if not has_default:
                            out.append(None)
                            continue
                        value = default
                    out.append(proc(value) if proc is not None else value)
                copy.write_row(out)


def write_row_batch(
    db: Session,
    table: Table,
    rows: Sequence[Mapping[str, Any]],
    *,
    method: Method = "values",
    replace_on: tuple[Any, Any] | None = None,
    replace_coerce: Callable[[Any], Any] | None = None,
) -> int:
    """Write one batch; returns the number of statements. ``replace_on=(scope_attr, key_attr)``
    (ORM attributes, e.g. ``(Line.import_job_id, Line.source_row_number)``) first deletes this
    scope's rows with the batch's keys; the scope value is the first row's. ``replace_coerce``
    (e.g. ``int``) converts the scope and key values first."""
    if not rows:
        return 0
    statements = 0
    if replace_on is not None:
        scope_attr, key_attr = replace_on
        conv = replace_coerce or (lambda v: v)
        scope_value = conv(rows[0][scope_attr.key])
        db.execute(
            delete(scope_attr.class_).where(
                scope_attr == scope_value,
                key_attr.in_([conv(r[key_attr.key]) for r in rows]),
            )
        )
        statements += 1
    if method == "copy":
        filled = frozenset(c.name for c in table.columns if _db_fills(c))
        for present, run in _runs(rows, lambda r: filled.intersection(r.keys())):
            _copy(db, table, present, run)
            statements += 1
        return statements
    if method not in ("values", "executemany"):
        raise ValueError(f"unknown method {method!r}")
    for _keys, run in _runs(rows, _column_set):
        if method == "values":
            db.execute(pg_insert(table).values(list(run)))
        else:
            db.execute(insert(table), list(run))
        statements += 1
    return statements


class RowBatchWriter:
    """Buffer rows for one table and write them in batches (see the module docstring)."""

    def __init__(
        self,
        db: Session,
        table: Table,
        *,
        batch_size: int = 2000,
        method: Method = "copy",
        replace_on: tuple[Any, Any] | None = None,
        replace_coerce: Callable[[Any], Any] | None = None,
        key: Callable[[Mapping[str, Any]], Any] | None = None,
        on_batch: Callable[[RowBatchStats], None] | None = None,
        stats: RowBatchStats | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        self.db = db
        self.table = table
        self.batch_size = int(batch_size)
        self.method: Method = method
        self.replace_on = replace_on
        self.replace_coerce = replace_coerce
        self.key = key
        self.on_batch = on_batch
        self.stats = stats if stats is not None else RowBatchStats()
        self._buffer: list[Mapping[str, Any]] = []

    def add(self, row: Mapping[str, Any]) -> None:
        self._buffer.append(row)
        if len(self._buffer) >= self.batch_size:
            self.flush()

    def flush(self) -> int:
        """Write what is buffered (if anything) as one batch; returns the rows written."""
        if not self._buffer:
            return 0
        rows, self._buffer = self._buffer, []
        t0 = time.perf_counter()
        self.stats.statements += write_row_batch(
            self.db, self.table, rows, method=self.method, replace_on=self.replace_on,
            replace_coerce=self.replace_coerce,
        )
        self.stats.seconds += time.perf_counter() - t0
        self.stats.rows += len(rows)
        self.stats.batches += 1
        if self.key is not None:
            self.stats.last_key = self.key(rows[-1])
        if self.on_batch is not None:
            self.on_batch(self.stats)
        return len(rows)

    def __len__(self) -> int:
        return len(self._buffer)
