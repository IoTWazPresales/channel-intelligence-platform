"""Shared staging write (D-069): every write method stores what an ORM flush of the same lines stores."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from app.db.session_sync import SessionLocal
from app.models.import_customer_sellthrough_staging import (
    ImportCustomerSellthroughStagingLine as Line,
)
from app.models.ingestion import ImportJob
from app.services.imports.customer_sell_through import staging_insert_row, staging_writer
from app.services.imports.row_batch_writer import RowBatchWriter, write_row_batch
from sqlalchemy import func, select, text

BASE = 70_000_000


def _lines(offset: int) -> list[Line]:
    """Lines as the sell-through loops build them: some columns unset, explicit Nones, JSON None."""
    out = []
    for i in range(7):
        kw = dict(
            source_row_number=offset + i,
            raw_row_payload={"Article": f"A{i}", "Qty": i, "nested": {"x": [1, None]}},
            raw_product_token=f"P{i}",
            units_sold=[Decimal("1.5"), 2, 3.25, None, Decimal("0.0001"), 7, None][i],
            period_start_date=date(2026, 11, 1 + i),
        )
        line = Line(**kw)
        if i % 2:
            line.site_label = None  # explicit None on a plain column
            line.product_identifier_check = None  # explicit None on a JSON column
            line.resolution_status = "unresolved"
        else:
            line.product_identifier_check = {"tier": "barcode", "ok": True}
            line.is_mtd_estimate = True
        if i == 3:
            line.resolved_product_id = None
        out.append(line)
    return out


def _hashes(db, job_id: int, lo: int, hi: int) -> dict[int, str]:
    rows = db.execute(
        text(
            "select source_row_number - :lo, md5((to_jsonb(s) - 'id' - 'source_row_number' - 'created_at'"
            " - 'updated_at')::text) from import_customer_sellthrough_staging_line s"
            " where import_job_id = :j and source_row_number between :lo and :hi"
        ),
        {"j": job_id, "lo": lo, "hi": hi},
    ).all()
    return dict(rows)


@pytest.fixture
def db_job():
    with SessionLocal() as db:
        job_id = db.scalar(select(func.min(ImportJob.id)))
        if job_id is None:
            pytest.skip("no import_job row to attach staging lines to")
        yield db, int(job_id)
        db.rollback()


@pytest.mark.parametrize("method", ["copy", "values", "executemany"])
def test_write_methods_store_what_the_orm_stores(db_job, method) -> None:
    db, job_id = db_job
    for line in _lines(BASE):
        line.import_job_id = job_id
        db.add(line)
    db.flush()
    rows = []
    for line in _lines(BASE + 100):
        line.import_job_id = job_id
        rows.append(staging_insert_row(line))
    writer = RowBatchWriter(db, Line.__table__, batch_size=3, method=method)
    for row in rows:
        writer.add(row)
    writer.flush()
    db.flush()
    orm = _hashes(db, job_id, BASE, BASE + 99)
    got = _hashes(db, job_id, BASE + 100, BASE + 199)
    assert len(orm) == 7
    assert got == orm
    assert writer.stats.rows == 7 and writer.stats.batches == 3


def test_rows_keep_their_insert_order(db_job) -> None:
    db, job_id = db_job
    writer = staging_writer(db)
    for line in _lines(BASE + 200):
        line.import_job_id = job_id
        writer.add(staging_insert_row(line))
    writer.flush()
    ids = db.execute(
        select(Line.source_row_number)
        .where(Line.import_job_id == job_id, Line.source_row_number >= BASE + 200, Line.source_row_number < BASE + 300)
        .order_by(Line.id)
    ).scalars().all()
    assert ids == [BASE + 200 + i for i in range(7)]


def test_replace_on_deletes_the_batch_keys_first(db_job) -> None:
    db, job_id = db_job
    rows = []
    for line in _lines(BASE + 300):
        line.import_job_id = job_id
        rows.append(staging_insert_row(line))
    key = (Line.import_job_id, Line.source_row_number)
    write_row_batch(db, Line.__table__, rows, method="values", replace_on=key, replace_coerce=int)
    statements = write_row_batch(db, Line.__table__, rows, method="values", replace_on=key, replace_coerce=int)
    n = db.scalar(
        select(func.count()).where(
            Line.import_job_id == job_id, Line.source_row_number.between(BASE + 300, BASE + 399)
        )
    )
    assert n == 7
    shapes = [frozenset(r) for r in rows]
    runs = 1 + sum(1 for a, b in zip(shapes, shapes[1:]) if a != b)
    assert statements == 1 + runs  # one delete, then one INSERT per run of rows setting the same columns


def test_staging_insert_row_mirrors_the_orm_insert() -> None:
    line = Line(import_job_id=1, source_row_number=2, raw_row_payload={"a": 1}, units_sold=None)
    line.product_identifier_check = None
    line.site_label = None
    row = staging_insert_row(line)
    assert row == {
        "import_job_id": 1,
        "source_row_number": 2,
        "raw_row_payload": {"a": 1},
        "product_identifier_check": None,
    }


def test_empty_flush_writes_nothing(db_job) -> None:
    db, _ = db_job
    writer = RowBatchWriter(db, Line.__table__)
    assert writer.flush() == 0
    assert writer.stats.batches == 0


@pytest.mark.parametrize("method", ["copy", "values", "executemany"])
def test_floats_on_numeric_columns_round_as_the_orm_rounds(db_job, method) -> None:
    """The ORM sends a float as float8 and the server casts it to NUMERIC through 15 digits, so
    1.0000499999999999 stores 1.0001; every write method must store the same."""
    db, job_id = db_job
    values = [1.0000499999999999, 2.00005, 0.30000000000000004, 123456.78905000001, 1e-05, Decimal("7.12345")]
    for i, v in enumerate(values):
        db.add(Line(import_job_id=job_id, source_row_number=BASE + 400 + i, raw_row_payload={}, units_sold=v))
    db.flush()
    rows = [
        staging_insert_row(Line(import_job_id=job_id, source_row_number=BASE + 500 + i, raw_row_payload={}, units_sold=v))
        for i, v in enumerate(values)
    ]
    write_row_batch(db, Line.__table__, rows, method=method)
    got = dict(db.execute(text(
        "select source_row_number, units_sold::text from import_customer_sellthrough_staging_line"
        " where import_job_id = :j and source_row_number between :lo and :hi"),
        {"j": job_id, "lo": BASE + 400, "hi": BASE + 599}).all())
    orm = [got[BASE + 400 + i] for i in range(len(values))]
    assert orm[0] == "1.0001"
    assert [got[BASE + 500 + i] for i in range(len(values))] == orm
