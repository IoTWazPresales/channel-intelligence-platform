"""A line-up job belongs to the tenant that started it, and its parse in the worker reads only the
products, customers and distributors of that tenant (D-068, review round 2).

cip_test, synthetic records: two tenants that use the same names. One rolled-back transaction per test.
"""

from __future__ import annotations

import base64
import secrets
from contextlib import nullcontext

import pytest
from app.core.tenant_scope import request_tenant_id
from app.models.commercial_lineup import CommercialLineupCase, CommercialLineupLine
from app.models.customer_report_config import CustomerReportConfig
from app.models.dimensions import DimCustomer, DimDistributor, DimProduct
from app.models.iam import Tenant
from app.models.ingestion import ImportJob
from app.services.commercial_planner import lineup_bulk_backfill_apply as bulk
from app.services.commercial_planner.lineup_case_parser import parse_current_lineup_file
from app.services.commercial_planner.lineup_parse_dispatch import prepare_lineup_parse_import_job_sync
from sqlalchemy import select
from tests.rolled_back_async_session import rolled_back_async_session


@pytest.fixture
async def world():
    async with rolled_back_async_session() as db:
        tag = secrets.token_hex(4)
        tenants = (f"t-{tag}-a", f"t-{tag}-b")
        db.add_all([Tenant(id=t, name=t) for t in tenants])
        await db.flush()
        owned = {}
        for t in tenants:
            rows = (
                DimProduct(sku=f"PN-{t}", name=t, sales_model_name=f"SHARED-{tag}", tenant_id=t),
                DimCustomer(code=f"C-{t}", name=f"Shop {tag}", tenant_id=t),
                DimDistributor(code=f"D-{t}", name=f"Dist {tag}", tenant_id=t),
            )
            db.add_all(rows)
            await db.flush()
            db.add(CustomerReportConfig(customer_id=rows[1].id, reports_expected=True))
            owned[t] = tuple(int(r.id) for r in rows)
        await db.flush()
        yield db, tag, owned


def _file(tag: str) -> bytes:
    return f"model,qty,customer,distributor\nSHARED-{tag},5,Shop {tag},Dist {tag}\n".encode()


async def _case(db) -> int:
    case = CommercialLineupCase(period_label="26Q4", commercial_status="draft_imported")
    db.add(case)
    await db.flush()
    return int(case.id)


async def _parsed(db, case_id: int, tag: str, job_id: int | None):
    out = await parse_current_lineup_file(db, case_id, "lineup.csv", _file(tag), existing_import_job_id=job_id)
    line = (await db.scalars(select(CommercialLineupLine).where(CommercialLineupLine.case_id == case_id))).one()
    job = await db.get(ImportJob, out.import_job_id)
    return job.tenant_id, (line.product_id, line.customer_id, line.distributor_id)


async def _as(tenant: str, work):
    token = request_tenant_id.set(tenant)
    try:
        return await work
    finally:
        request_tenant_id.reset(token)


@pytest.mark.anyio
async def test_a_line_up_parsed_in_the_request_belongs_to_its_tenant(world) -> None:
    db, tag, owned = world
    for tenant, ids in owned.items():
        assert await _as(tenant, _parsed(db, await _case(db), tag, None)) == (tenant, ids)


@pytest.mark.anyio
async def test_a_line_up_parsed_in_the_worker_reads_the_tenant_of_its_job(world) -> None:
    db, tag, owned = world
    for tenant, ids in owned.items():
        case_id = await _case(db)
        job = await _as(
            tenant, db.run_sync(lambda s, c=case_id: prepare_lineup_parse_import_job_sync(s, case_id=c, filename="lineup.csv"))
        )
        # The worker has no request: only the job says whose line-up it is.
        assert await _parsed(db, case_id, tag, int(job.id)) == (tenant, ids)


@pytest.mark.anyio
async def test_the_jobs_of_a_bulk_line_up_keep_the_tenant_of_its_preview(world, monkeypatch) -> None:
    db, tag, owned = world
    started: list[dict] = []
    monkeypatch.setattr(bulk, "enqueue_lineup_parse_sync", lambda **kw: started.append(kw) or {"outcome": "enqueued"})
    for tenant, ids in owned.items():
        preview = {
            "preview_id": tag,
            "file_manifest": [{"file_key": "f0", "b64": base64.b64encode(_file(tag)).decode()}],
            "case_proposals": [{"proposal_key": "p0", "file_key": "f0", "filename": "lineup.csv", "status": "ready"}],
        }
        parent = await _as(tenant, bulk.persist_preview_session(db, preview))

        def apply(session, job_id=int(parent.id)):
            monkeypatch.setattr(bulk, "SessionLocal", lambda: nullcontext(session))
            return bulk.apply_bulk_lineup_batch_sync(job_id)

        await db.run_sync(apply)
        child = started.pop()
        assert await _parsed(db, child["case_id"], tag, child["import_job_id"]) == (tenant, ids)
