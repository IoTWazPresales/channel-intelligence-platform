"""CST batch upload runs off the API's event loop.

6 Dec 2026, job 1702: an 11 MB upload froze /health, the supervisor killed the API and the web
proxy answered 502.

- the upload stores the files and the job and hands the job to the worker (``imports.process_job``);
  nothing is parsed in the request;
- the worker task loads it with the same rows, row results and facts as the former inline path,
  on a generated several-MB file;
- a load that cannot be started marks the job failed and says so (never ``running`` with no task);
- the request's file and DB work runs in a worker thread, never on the event loop (upload and
  preview);
- the upload reads only the top of each file to match its layout: the same columns as a whole read;
- preview and upload read the files in child processes and keep one result per file by position:
  two files with one name each keep their own, and a file whose read fails is reported on its own.

DB tests run in one rolled-back transaction on cip_test: every ``SessionLocal`` (endpoint, dispatch
claim, task ledger, worker task, pipeline) is bound to it. Celery uses the in-memory broker that
conftest pins.
"""

from __future__ import annotations

import asyncio
import io
import sys
import time
from datetime import date, timedelta

import pandas as pd
import pytest
from app.core.config import get_settings
from app.db import session_sync
from app.db.sync_url import sqlalchemy_sync_engine_url
from app.main import app
from app.models.customer_report_config import CustomerReportConfig
from app.models.dimensions import DimCustomer, DimProduct
from app.models.fact_customer_sellthrough import FactCustomerSellthrough
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine
from app.models.ingestion import ImportJob, ImportRowResult
from app.models.task_run import TaskRun
from app.services.imports.cst_layouts import (
    SNIFF_MAX_ROWS,
    create_customer_upload_jobs,
    cst_template_expected_columns,
    inspect_files_for_customer,
    layout_signature,
    sniff_columns,
)
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

ADMIN = {"X-User-Role": "admin"}

# A header set no alias knows, so the layout comes from the mapping step (as in
# test_cst_layouts_db).
HEADER = ["Artikel Nr", "Stuks", "Voorraad", "Verkoopdatum", "Omskrywing"]
MAPPING = {
    "Artikel Nr": "raw_product_token",
    "Stuks": "units_sold",
    "Voorraad": "reported_soh",
    "Verkoopdatum": "raw_period_ref",
}


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch):
    """One cip_test transaction, rolled back; every app SessionLocal opens a savepoint on it."""
    engine = create_engine(sqlalchemy_sync_engine_url(get_settings().database_url_sync))
    conn = engine.connect()
    try:
        if conn.execute(text("select current_database()")).scalar() != "cip_test":
            pytest.skip("cip_test only")
        if not conn.execute(text("select to_regclass('customer_sellthrough_layout')")).scalar():
            pytest.skip("20261016_0043 is not applied")
        conn.rollback()
        outer = conn.begin()

        def _factory() -> Session:
            return Session(bind=conn, join_transaction_mode="create_savepoint", autoflush=False)

        original = session_sync.SessionLocal
        for mod in list(sys.modules.values()):
            if mod is not None and getattr(mod, "SessionLocal", None) is original:
                monkeypatch.setattr(mod, "SessionLocal", _factory)
        db = _factory()
        try:
            yield db
        finally:
            db.close()
            outer.rollback()
    finally:
        conn.close()
        engine.dispose()


def _customer(db: Session, code: str) -> int:
    cust = DimCustomer(code=code, name=f"{code} name", is_key_account=True)
    db.add(cust)
    db.flush()
    db.add(
        CustomerReportConfig(customer_id=cust.id, reports_expected=True, expected_cadence="weekly")
    )
    db.flush()
    return int(cust.id)


def _products(db: Session, n: int) -> list[DimProduct]:
    prods = list(
        db.scalars(
            select(DimProduct).where(DimProduct.sku.is_not(None)).order_by(DimProduct.id).limit(n)
        ).all()
    )
    if len(prods) < 2:
        pytest.skip("cip_test needs products")
    return prods


def _large_csv(prods: list[DimProduct], *, target_bytes: int) -> bytes:
    """One row per product and week; a long unmapped description column reaches ``target_bytes``."""
    weeks = max(1, min(260, 6000 // len(prods)))
    rows = len(prods) * weeks
    filler = "x" * max(10, target_bytes // rows - 40)
    start = date(2023, 1, 2)
    lines = [",".join(HEADER)]
    for w in range(weeks):
        day = (start + timedelta(weeks=w)).isoformat()
        for i, p in enumerate(prods):
            lines.append(f"{p.sku},{(w + i) % 17 + 1},{(w * 3 + i) % 41},{day},{filler}")
    return ("\n".join(lines) + "\n").encode()


def _post_upload(client: TestClient, customer_id: int, name: str, data: bytes, signature: str):
    import json

    return client.post(
        "/api/v1/imports/cst/batch-jobs",
        data={
            "customer_id": str(customer_id),
            "import_mode": "apply",
            "layouts": json.dumps(
                [{"signature": signature, "name": "Weekly report", "field_mapping": MAPPING}]
            ),
        },
        files=[("files", (name, data, "text/csv"))],
        headers=ADMIN,
    )


def _job_results(db: Session, job_id: int) -> dict:
    db.expire_all()
    job = db.get(ImportJob, job_id)
    staging = db.execute(
        select(
            ImportCustomerSellthroughStagingLine.source_row_number,
            ImportCustomerSellthroughStagingLine.raw_product_token,
            ImportCustomerSellthroughStagingLine.resolved_product_id,
            ImportCustomerSellthroughStagingLine.period_start_date,
            ImportCustomerSellthroughStagingLine.period_type,
            ImportCustomerSellthroughStagingLine.units_sold,
            ImportCustomerSellthroughStagingLine.reported_soh,
        )
        .where(ImportCustomerSellthroughStagingLine.import_job_id == job_id)
        .order_by(ImportCustomerSellthroughStagingLine.source_row_number)
    ).all()
    row_results = db.execute(
        select(
            ImportRowResult.row_number,
            ImportRowResult.severity,
            ImportRowResult.code,
            ImportRowResult.message,
        )
        .where(ImportRowResult.job_id == job_id)
        .order_by(ImportRowResult.row_number, ImportRowResult.code, ImportRowResult.message)
    ).all()
    facts = db.execute(
        select(
            FactCustomerSellthrough.product_id,
            FactCustomerSellthrough.period_start_date,
            FactCustomerSellthrough.period_type,
            FactCustomerSellthrough.units_sold,
            FactCustomerSellthrough.reported_soh,
        )
        .where(FactCustomerSellthrough.import_job_id == job_id)
        .order_by(FactCustomerSellthrough.product_id, FactCustomerSellthrough.period_start_date)
    ).all()
    return {
        "status": job.status,
        "stage": job.stage,
        "error_summary": job.error_summary,
        "staging": [tuple(r) for r in staging],
        "row_results": [tuple(r) for r in row_results],
        "facts": [tuple(r) for r in facts],
    }


def test_upload_stores_the_job_and_hands_it_to_the_worker(
    bound: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.worker.celery_app import celery_app

    sent: list[tuple[str, list]] = []
    real_send = celery_app.send_task

    def _spy(name, args=None, **kw):
        sent.append((name, list(args or [])))
        return real_send(name, args=args, **kw)

    monkeypatch.setattr(celery_app, "send_task", _spy)
    prods = _products(bound, 2)
    cid = _customer(bound, "CSTASYNC-QUEUE")
    data = _large_csv(prods[:2], target_bytes=200_000)
    sig = inspect_files_for_customer(bound, cid, [("w.csv", data)])[0]["layout_signature"]

    with TestClient(app) as client:
        r = _post_upload(client, cid, "w.csv", data, sig)
    assert r.status_code == 200, r.text
    [out] = r.json()["jobs"]
    assert out["outcome"] == "created" and out["task_id"]
    # Stored and claimed, not read: the worker reads it.
    assert out["status"] == "running" and out["stage"] == "uploaded"
    job_id = int(out["import_job_id"])
    assert sent == [("imports.process_job", [job_id])]

    bound.expire_all()
    job = bound.get(ImportJob, job_id)
    assert job.import_mode == "apply" and job.staged_metadata["customer_id"] == cid
    assert job.staged_metadata["celery_task_id"] == out["task_id"]
    assert job.staged_metadata.get("pipeline_queued_at")
    assert (
        bound.scalar(
            select(func.count())
            .select_from(ImportCustomerSellthroughStagingLine)
            .where(ImportCustomerSellthroughStagingLine.import_job_id == job_id)
        )
        == 0
    )
    run = bound.get(TaskRun, out["task_id"])
    assert run is not None and run.task_name == "imports.process_job" and run.entity_id == job_id


def test_the_worker_loads_a_large_file_with_the_same_results_as_the_inline_path(
    bound: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.worker.tasks import process_import_job_task

    prods = _products(bound, 50)
    data = _large_csv(prods, target_bytes=4_000_000)
    assert len(data) >= 3_500_000  # several MB
    via_worker = _customer(bound, "CSTASYNC-WORKER")
    inline = _customer(bound, "CSTASYNC-INLINE")
    sig = inspect_files_for_customer(bound, via_worker, [("big.csv", data)])[0]["layout_signature"]

    # 1. The upload returns without reading the rows.
    with TestClient(app) as client:
        started = time.perf_counter()
        r = _post_upload(client, via_worker, "big.csv", data, sig)
        upload_s = time.perf_counter() - started
    assert r.status_code == 200, r.text
    [out] = r.json()["jobs"]
    worker_job = int(out["import_job_id"])
    assert out["stage"] == "uploaded"
    # The request stores and sniffs the top of the file only (whole-file parse is the worker's).
    assert upload_s < 5, upload_s

    # 2. The worker task (same entry point the broker runs) reads, checks and loads it.
    progress: list[dict] = []
    monkeypatch.setattr(
        process_import_job_task,
        "update_state",
        lambda state=None, meta=None, **kw: progress.append(meta or {}),
    )
    process_import_job_task.apply(args=[worker_job], task_id=out["task_id"], throw=True)

    # 3. The former inline path on the same bytes, for another customer.
    [inline_out] = create_customer_upload_jobs(
        bound,
        customer_id=inline,
        filenames_and_bytes=[("big.csv", data)],
        new_layouts=[{"signature": sig, "name": "Weekly report", "field_mapping": MAPPING}],
        import_mode="apply",
    )
    assert inline_out["outcome"] == "created"

    a = _job_results(bound, worker_job)
    b = _job_results(bound, int(inline_out["import_job_id"]))
    assert a["status"] == b["status"] and a["stage"] == b["stage"] == "loaded"
    assert a["error_summary"] == b["error_summary"]
    assert len(a["staging"]) == len(prods) * max(1, min(260, 6000 // len(prods)))
    assert a["staging"] == b["staging"]
    assert a["row_results"] == b["row_results"]
    assert len(a["facts"]) > 0 and a["facts"] == b["facts"]
    print(
        f"cst-async e2e: {len(data) / 1e6:.1f} MB, {len(a['staging'])} rows, "
        f"{len(a['row_results'])} row results, "
        f"{len(a['facts'])} facts, upload request {upload_s:.2f}s, {len(progress)} progress updates"
    )
    # The task reports progress the upload dialog polls (``/dsi-progress`` reads it).
    assert progress and {"phase", "phase_label", "pct"} <= set(progress[-1])
    bound.expire_all()
    meta = bound.get(ImportJob, worker_job).staged_metadata or {}
    assert not meta.get("celery_task_id")  # cleared when the pipeline finished


def test_a_load_that_cannot_be_started_marks_the_job_failed(
    bound: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api.v1.endpoints import imports as ep

    def _boom(*_a, **_k):
        raise RuntimeError("broker and fallback both down")

    monkeypatch.setattr(ep, "_enqueue_import_pipeline_job", _boom)
    prods = _products(bound, 2)
    cid = _customer(bound, "CSTASYNC-FAIL")
    data = _large_csv(prods[:2], target_bytes=10_000)
    sig = inspect_files_for_customer(bound, cid, [("w.csv", data)])[0]["layout_signature"]
    with TestClient(app) as client:
        r = _post_upload(client, cid, "w.csv", data, sig)
    assert r.status_code == 200, r.text
    [out] = r.json()["jobs"]
    assert out["outcome"] == "error" and "could not be started" in out["error"]
    assert "broker and fallback both down" in out["error"]
    bound.expire_all()
    job = bound.get(ImportJob, int(out["import_job_id"]))
    assert (
        job.status == "failed"
        and job.stage == "failed"
        and "could not be started" in job.error_summary
    )


def _assert_off_event_loop() -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise AssertionError("sync file/DB work ran on the event loop")


def test_upload_and_preview_work_never_runs_on_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.imports import cst_batch, cst_layouts

    calls: list[str] = []

    def _fake_create(_db, **_kw):
        _assert_off_event_loop()
        calls.append("create")
        return [{"outcome": "error", "filenames": ["a.csv"], "error": "stub"}]

    def _fake_propose(_files, **_kw):
        _assert_off_event_loop()
        calls.append("propose")
        return []

    def _fake_expected():
        _assert_off_event_loop()
        return {}

    monkeypatch.setattr(cst_layouts, "create_customer_upload_jobs", _fake_create)
    monkeypatch.setattr(cst_batch, "propose_cst_batch_groups", _fake_propose)
    monkeypatch.setattr(session_sync, "SessionLocal", lambda: _NullSession())
    from app.api.v1.endpoints import imports as ep

    monkeypatch.setattr(ep, "SessionLocal", lambda: _NullSession())
    monkeypatch.setattr(ep, "_cst_expected_columns", _fake_expected)
    f = ("files", ("a.csv", b"SKU,Units\nA1,1\n", "text/csv"))
    with TestClient(app) as client:
        r = client.post(
            "/api/v1/imports/cst/batch-jobs", data={"customer_id": "1"}, files=[f], headers=ADMIN
        )
        assert r.status_code == 200, r.text
        assert r.json()["jobs"][0]["error"] == "stub"
        r = client.post("/api/v1/imports/cst/batch-propose", files=[f], headers=ADMIN)
        assert r.status_code == 200, r.text
    assert calls == ["create", "propose"]


class _NullSession:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _xlsx(sheets: dict[str, list[list]]) -> bytes:
    bio = io.BytesIO()
    with pd.ExcelWriter(bio, engine="openpyxl") as xw:
        for name, rows in sheets.items():
            pd.DataFrame(rows).to_excel(xw, sheet_name=name, header=False, index=False)
    return bio.getvalue()


def test_the_upload_reads_the_top_of_each_file_and_finds_the_same_columns() -> None:
    expected = {"units_sold": {"aliases": ["units"]}, "raw_product_token": {"aliases": ["sku"]}}
    body = [
        [f"A{i}", i, None if i < SNIFF_MAX_ROWS + 50 else i * 2] for i in range(SNIFF_MAX_ROWS * 3)
    ]
    cases = {
        # Header found by its aliases under a title block, on the second sheet.
        "aliased.xlsx": _xlsx(
            {
                "Read me": [["About this report"]],
                "Data": [["Weekly sales"], [], ["SKU", "Units", "Late col"], *body],
            }
        ),
        # No alias known: the fullest of the first rows.
        "unknown.xlsx": _xlsx({"Sheet1": [["Report"], ["Artikel", "Stuks", "Voorraad"], *body]}),
        "plain.csv": (
            "SKU,Units,Late col\n" + "".join(f"{r[0]},{r[1]},{r[2] or ''}\n" for r in body)
        ).encode(),
    }
    for name, raw in cases.items():
        top = sniff_columns(name, raw, expected, max_rows=SNIFF_MAX_ROWS)
        whole = sniff_columns(name, raw, expected)
        assert top is not None and whole is not None, name
        assert top["columns"] == whole["columns"], name
        assert layout_signature(top["columns"]) == layout_signature(whole["columns"]), name
    # A column blank at the top keeps its samples only on a whole read (the mapping step reads
    # whole files).
    whole = sniff_columns("plain.csv", cases["plain.csv"], expected)
    assert whole["samples"]["Late col"]


def test_propose_signature_reads_the_top_of_each_sheet(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.imports import cst_batch
    from app.services.imports.parsers import customer_sell_through_flat as flat

    seen: list[int | None] = []
    real = flat._read_workbook_sheets

    def _spy(b, f, *, max_rows=None, sheet_name=None):
        seen.append(max_rows)
        return real(b, f, max_rows=max_rows, sheet_name=sheet_name)

    monkeypatch.setattr(flat, "_read_workbook_sheets", _spy)
    raw = b"SKU,Units\nA1,1\nA2,2\n"
    cst_batch.normalized_cst_header_signature("a.csv", raw)
    assert seen == [SNIFF_MAX_ROWS]


def _fail_reads_of(monkeypatch: pytest.MonkeyPatch, bad_name: str) -> None:
    """The child read of ``bad_name`` raises; every other file is read in a child as usual."""
    from app.services.imports import cst_file_preview

    real = cst_file_preview.run_in_child

    async def _flaky(fn, path, name, expected, *args):
        if name == bad_name:
            raise RuntimeError("cannot read this one")
        return await real(fn, path, name, expected, *args)

    monkeypatch.setattr(cst_file_preview, "run_in_child", _flaky)


def test_preview_keeps_same_named_files_apart_and_reports_a_bad_file_alone(
    bound: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_reads_of(monkeypatch, "boom.csv")
    cid = _customer(bound, "CSTASYNC-PREVIEW")
    first = b"Artikel Nr,Stuks\nA1,1\n"
    second = b"Barcode,Qty,Store\n600,2,S1\n"
    files = [
        ("files", ("week.csv", first, "text/csv")),
        ("files", ("week.csv", second, "text/csv")),
        ("files", ("broken.xlsx", b"not a workbook", "application/octet-stream")),
        ("files", ("boom.csv", first, "text/csv")),
    ]
    with TestClient(app) as client:
        r = client.post(
            "/api/v1/imports/cst/batch-propose",
            data={"customer_id": str(cid)},
            files=files,
            headers=ADMIN,
        )
    assert r.status_code == 200, r.text
    body = r.json()
    out = body["files"]
    assert [f["index"] for f in out] == [0, 1, 2, 3]
    assert [f["filename"] for f in out] == ["week.csv", "week.csv", "broken.xlsx", "boom.csv"]
    assert out[0]["columns"] == ["Artikel Nr", "Stuks"]
    assert out[1]["columns"] == ["Barcode", "Qty", "Store"]
    assert out[0]["layout_signature"] != out[1]["layout_signature"]
    assert out[2]["readable"] is False and "could not be read" in out[2]["unreadable_reason"]
    assert out[3]["readable"] is False
    assert out[3]["unreadable_reason"] == (
        "The file could not be read: the reader failed (RuntimeError)"
    )
    # The examples' read is recorded for the mapping step's note.
    assert out[0]["sample_rows_scanned"] == 2 and out[0]["samples_whole_file"] is True
    assert body["file_count"] == 4


def test_upload_keeps_same_named_files_apart_and_fails_a_bad_file_alone(
    bound: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_reads_of(monkeypatch, "boom.csv")
    prods = _products(bound, 2)
    cid = _customer(bound, "CSTASYNC-UPLOADBAD")
    data = _large_csv(prods[:2], target_bytes=10_000)
    sig = inspect_files_for_customer(bound, cid, [("w.csv", data)])[0]["layout_signature"]
    import json

    with TestClient(app) as client:
        r = client.post(
            "/api/v1/imports/cst/batch-jobs",
            data={
                "customer_id": str(cid),
                "layouts": json.dumps(
                    [{"signature": sig, "name": "Weekly report", "field_mapping": MAPPING}]
                ),
            },
            files=[
                ("files", ("w.csv", data, "text/csv")),
                ("files", ("w.csv", b"", "text/csv")),
                ("files", ("boom.csv", data, "text/csv")),
            ],
            headers=ADMIN,
        )
    assert r.status_code == 200, r.text
    jobs = r.json()["jobs"]
    created = [j for j in jobs if j["outcome"] == "created"]
    errors = sorted((j["filenames"][0], j["error"]) for j in jobs if j["outcome"] == "error")
    assert len(created) == 1 and created[0]["filenames"] == ["w.csv"]
    assert errors == [
        ("boom.csv", "The file could not be read: the reader failed (RuntimeError)"),
        ("w.csv", "The file could not be read or has no header row"),
    ]


def test_cst_template_columns_are_read_for_the_sniff(bound: Session) -> None:
    # The sniff's expected columns come from the template row; a bounded read still resolves
    # its aliases.
    expected = cst_template_expected_columns(bound)
    raw = ("SKU,Units\n" + "".join(f"A{i},{i}\n" for i in range(SNIFF_MAX_ROWS * 2))).encode()
    assert (
        sniff_columns("a.csv", raw, expected, max_rows=SNIFF_MAX_ROWS)["columns"]
        == sniff_columns("a.csv", raw, expected)["columns"]
    )
