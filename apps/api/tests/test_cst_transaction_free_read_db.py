"""The CST worker releases its PostgreSQL transaction before reading the stored workbook."""
from __future__ import annotations

import time

from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.sync_url import sqlalchemy_sync_engine_url
from app.ingestion.pipeline import process_import_job_sync
from app.models.ingestion import ImportJob, SourceDefinition, ImportTemplate, RawFileMetadata
from app.services.imports.cst_batch import create_cst_batch_job_sync
from app.services.imports import customer_sell_through as cst


def test_workbook_read_outlasts_idle_transaction_timeout(tmp_path, monkeypatch):
    import pytest

    engine = create_engine(sqlalchemy_sync_engine_url(get_settings().database_url_sync))
    with engine.connect() as conn, engine.connect() as observer:
        name = conn.scalar(text("select current_database()"))
        print("current_database() =", name)
        if name != "cip_test":
            pytest.skip("cip_test only")
        pid = conn.scalar(text("select pg_backend_pid()"))
        conn.commit()
        db = Session(bind=conn)
        source = db.scalar(select(SourceDefinition).join(ImportTemplate).where(
            ImportTemplate.slug == "customer_sell_through", SourceDefinition.is_active,
        ).order_by(SourceDefinition.id))
        if source is None:
            pytest.skip("CST needs an active feed")
        job_id = None
        monkeypatch.setattr(get_settings(), "local_storage_path", str(tmp_path))
        try:
            job = create_cst_batch_job_sync(
                db, source_id=source.id, filenames_and_bytes=[("timeout.csv", b"Chain,Sku,Units,Stock,Date\nHold,X,1,1,2026-03-02\n")],
                sheet_name="Sheet1", process=False, field_mapping={
                    "Chain": "raw_customer_token", "Sku": "raw_sales_model_token", "Units": "units_sold",
                    "Stock": "reported_soh", "Date": "raw_period_ref",
                },
            )
            job_id = job.id
            db.execute(text("set idle_in_transaction_session_timeout = '2000ms'"))
            db.commit()
            real_parse = cst.parse_flat_report
            observed = []

            def slow_parse(*args, **kwargs):
                time.sleep(2.5)
                observed.append(observer.scalar(text("select state from pg_stat_activity where pid=:pid"), {"pid": pid}))
                return real_parse(*args, **kwargs)

            monkeypatch.setattr(cst, "parse_flat_report", slow_parse)
            result = process_import_job_sync(db, job_id)
            assert observed == ["idle"]
            assert result.stage == "validated", result.error_summary
            assert db.scalar(text("select pg_backend_pid()")) == pid
        finally:
            db.close()
            if job_id is not None:
                with Session(engine) as cleanup:
                    cleanup.execute(delete(RawFileMetadata).where(RawFileMetadata.job_id == job_id))
                    cleanup.execute(delete(ImportJob).where(ImportJob.id == job_id))
                    cleanup.commit()
    engine.dispose()
