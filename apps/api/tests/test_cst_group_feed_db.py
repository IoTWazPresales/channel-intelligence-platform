"""Sell-through feeds whose files carry the customer (D1-D5, BACKLOG-300), end to end on cip_test.

- one job per file; the first Validate fills the Customers, Products and Locations tabs (D2);
- rows whose customer is not mapped are held: visible, never loaded (D2);
- Apply is one transaction: a failure for one customer loads nobody (D2);
- an article alias confirmed for one of the feed's customers is a ready, exact suggestion for the
  feed's other customers when the feed shares article numbers, and is never applied by itself (D4);
- a former group-upload job's stored workbook is retried through its feed without a new upload,
  and the former job is left as it was.

Every app ``SessionLocal`` is bound to one cip_test transaction that is rolled back. The broker is
unreachable, so the shared dispatcher runs the worker code inline (its documented fallback).
"""

from __future__ import annotations

import json
import sys
from datetime import date

import app.services.imports.cst_apply_sync  # noqa: F401  (bind its SessionLocal in the fixture)
import pytest
from app.core.config import get_settings
from app.db import session_sync
from app.db.sync_url import sqlalchemy_sync_engine_url
from app.main import app
from app.models.customer_article_alias import CustomerArticleAlias
from app.models.customer_report_config import CustomerReportConfig
from app.models.dimensions import DimCustomer, DimProduct
from app.models.fact_customer_sellthrough import FactCustomerSellthrough
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine as Line
from app.models.ingestion import ImportJob, RawFileMetadata, SourceDefinition
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

ADMIN = {"X-User-Role": "admin"}
API = "/api/v1/imports"
HEADER = "Chain,Article,Units,Stock,Week,Store"
MAPPING = {
    "Chain": "raw_customer_token",
    "Article": "raw_article_token",
    "Units": "units_sold",
    "Stock": "reported_soh",
    "Week": "raw_period_ref",
    "Store": "raw_location_token",
}


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch, tmp_path):
    engine = create_engine(sqlalchemy_sync_engine_url(get_settings().database_url_sync))
    conn = engine.connect()
    try:
        name = conn.execute(text("select current_database()")).scalar()
        print("current_database() =", name)
        if name != "cip_test":
            pytest.skip("cip_test only")
        if not conn.execute(text(
            "select 1 from information_schema.columns where table_name = 'source_definition' "
            "and column_name = 'cst_fixed_customer_id'"
        )).scalar():
            pytest.skip("20261209_0069 is not applied")
        conn.rollback()
        outer = conn.begin()

        def _factory() -> Session:
            return Session(bind=conn, join_transaction_mode="create_savepoint", autoflush=False)

        original = session_sync.SessionLocal
        for mod in list(sys.modules.values()):
            if mod is not None and getattr(mod, "SessionLocal", None) is original:
                monkeypatch.setattr(mod, "SessionLocal", _factory)
        monkeypatch.setattr(get_settings(), "local_storage_path", str(tmp_path))
        from app.worker.celery_app import celery_app

        def _no_broker(*_a, **_k):
            raise ConnectionError("test: broker unreachable")

        monkeypatch.setattr(celery_app, "send_task", _no_broker)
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
    db.add(CustomerReportConfig(customer_id=cust.id, reports_expected=False, expected_cadence="weekly"))
    db.flush()
    return int(cust.id)


def _product(db: Session) -> DimProduct:
    prod = db.scalar(select(DimProduct).where(DimProduct.sku.is_not(None)).order_by(DimProduct.id).limit(1))
    if prod is None:
        pytest.skip("cip_test needs a product")
    return prod


def _csv(tag: str) -> bytes:
    rows = [HEADER]
    for week in ("2026-03-02", "2026-03-09"):
        rows.append(f"Alpha {tag},ART-{tag},3,7,{week},Store A1")
        rows.append(f"Beta {tag},ART-{tag},2,5,{week},Store B1")
        rows.append(f"Gamma {tag},ART-{tag},1,4,{week},Store G1")
    return ("\n".join(rows) + "\n").encode()


def _upload(client: TestClient, feed_id: int, name: str, data: bytes) -> int:
    form = {"source_id": str(feed_id), "sheet": "Sheet1"}
    prop = client.post(f"{API}/cst/batch-propose", headers=ADMIN, data=form, files=[("files", (name, data))])
    assert prop.status_code == 200, prop.text
    signature = prop.json()["files"][0]["layout_signature"]
    layouts = [{"signature": signature, "name": "Group layout", "field_mapping": MAPPING}]
    made = client.post(f"{API}/cst/batch-jobs", headers=ADMIN, data={**form, "layouts": json.dumps(layouts)},
                       files=[("files", (name, data))])
    assert made.status_code == 200, made.text
    jobs = made.json()["jobs"]
    assert [j["outcome"] for j in jobs] == ["created"], jobs
    return int(jobs[0]["import_job_id"])


def _tab(client: TestClient, job_id: int, entity: str) -> list[dict]:
    resp = client.get(f"{API}/jobs/{job_id}/cst-candidates", headers=ADMIN, params={"entity": entity, "limit": 500})
    assert resp.status_code == 200, resp.text
    return resp.json()["items"]


def _map_customers(client: TestClient, job_id: int, targets: dict[str, int]) -> None:
    for item in _tab(client, job_id, "customer"):
        cid = targets.get(item["normalized_key"])
        if cid is not None:
            resp = client.post(f"{API}/jobs/{job_id}/cst-candidates/{item['id']}/resolve", headers=ADMIN,
                               json={"entity_id": cid})
            assert resp.status_code == 200, resp.text
    _validate_assigned_rows(client, job_id)


def _validate_assigned_rows(client: TestClient, job_id: int) -> None:
    # Apply waits until the customer decisions have been validated.
    blocked = client.post(f"{API}/jobs/{job_id}/cst-load", headers=ADMIN, json={})
    assert blocked.status_code == 409 and "Validate assigned rows" in blocked.text, blocked.text
    resp = client.post(f"{API}/jobs/{job_id}/cst-revalidate", headers=ADMIN, json={})
    assert resp.status_code == 200, resp.text
    assert resp.json()["stage"] == "validated", resp.json()


def _setup(bound: Session, tag: str, *, shared: bool):
    client = TestClient(app)
    alpha, beta = _customer(bound, f"ALPHA-{tag}"), _customer(bound, f"BETA-{tag}")
    prod = _product(bound)
    # Alpha's own confirmed article alias for ART-<tag>, valid from before the file.
    bound.add(CustomerArticleAlias(customer_id=alpha, article_no_normalized=f"art-{tag}",
                                   product_id=prod.id, status="confirmed", valid_from=date(2026, 1, 5)))
    bound.flush()
    feed = client.post(f"{API}/cst/feeds", headers=ADMIN, json={"name": f"Group {tag}", "shared_article_numbers": shared})
    assert feed.status_code == 200, feed.text
    assert feed.json()["fixed_customer_id"] is None
    return client, alpha, beta, prod, int(feed.json()["id"])


def test_one_job_fills_three_tabs_holds_unmapped_customers_and_loads_only_mapped(bound: Session) -> None:
    tag = "g1"
    client, alpha, beta, prod, feed_id = _setup(bound, tag, shared=False)
    job_id = _upload(client, feed_id, "group.csv", _csv(tag))

    job = bound.get(ImportJob, job_id)
    assert job.source_id == feed_id and job.stage == "validated", (job.stage, job.error_summary)
    # First Validate: all three tabs are filled at once.
    customers = _tab(client, job_id, "customer")
    assert sorted(c["normalized_key"] for c in customers) == [f"alpha {tag}", f"beta {tag}", f"gamma {tag}"]
    assert _tab(client, job_id, "product") and _tab(client, job_id, "location")
    assert bound.scalar(select(func.count()).where(Line.import_job_id == job_id, Line.resolution_status == "resolved")) == 0

    _map_customers(client, job_id, {f"alpha {tag}": alpha, f"beta {tag}": beta})
    bound.expire_all()
    # Alpha's own dated alias resolves Alpha's rows; Beta waits on its product; Gamma is held.
    by_customer = dict(bound.execute(
        select(Line.raw_customer_token, func.count()).where(
            Line.import_job_id == job_id, Line.resolution_status == "resolved"
        ).group_by(Line.raw_customer_token)
    ).all())
    assert by_customer == {f"Alpha {tag}": 2}
    gamma = bound.execute(select(Line.resolved_customer_id, Line.resolution_status).where(
        Line.import_job_id == job_id, Line.raw_customer_token == f"Gamma {tag}")).all()
    assert gamma and all(cid is None and status != "resolved" for cid, status in gamma)

    resp = client.post(f"{API}/jobs/{job_id}/cst-load", headers=ADMIN, json={})
    assert resp.status_code == 200, resp.text
    bound.expire_all()
    facts = dict(bound.execute(select(FactCustomerSellthrough.customer_id, func.count()).where(
        FactCustomerSellthrough.import_job_id == job_id).group_by(FactCustomerSellthrough.customer_id)).all())
    assert facts == {alpha: 2}
    assert bound.get(ImportJob, job_id).stage == "loaded"
    # Held rows stay visible in the Customers tab.
    assert any(c["normalized_key"] == f"gamma {tag}" and c["status"] != "resolved"
               for c in _tab(client, job_id, "customer"))


def test_shared_article_numbers_suggest_but_never_apply(bound: Session) -> None:
    tag = "g2"
    client, alpha, beta, prod, feed_id = _setup(bound, tag, shared=True)
    job_id = _upload(client, feed_id, "group.csv", _csv(tag))
    _map_customers(client, job_id, {f"alpha {tag}": alpha, f"beta {tag}": beta})
    bound.expire_all()

    beta_products = [p for p in _tab(client, job_id, "product") if p.get("customer_id") == beta]
    assert len(beta_products) == 1
    cand = beta_products[0]
    assert cand["status"] == "needs_review"
    assert cand["suggestions"][0]["dim_id"] == prod.id
    assert cand["suggestions"][0]["reason"] == "shared_feed_article"
    assert cand["ready"] is True
    # Never applied by itself: Beta's rows have no product until the steward approves.
    assert bound.scalar(select(func.count()).where(
        Line.import_job_id == job_id, Line.resolved_customer_id == beta, Line.resolved_product_id.is_not(None))) == 0


def test_without_feed_opt_in_there_is_no_shared_article_suggestion(bound: Session) -> None:
    tag = "g3"
    client, alpha, beta, prod, feed_id = _setup(bound, tag, shared=False)
    job_id = _upload(client, feed_id, "group.csv", _csv(tag))
    _map_customers(client, job_id, {f"alpha {tag}": alpha, f"beta {tag}": beta})
    beta_products = [p for p in _tab(client, job_id, "product") if p.get("customer_id") == beta]
    assert beta_products and all(
        s.get("reason") != "shared_feed_article" for p in beta_products for s in (p.get("suggestions") or [])
    )


def test_apply_is_all_or_nothing(bound: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    tag = "g4"
    client, alpha, beta, prod, feed_id = _setup(bound, tag, shared=False)
    job_id = _upload(client, feed_id, "group.csv", _csv(tag))
    _map_customers(client, job_id, {f"alpha {tag}": alpha, f"beta {tag}": beta})
    beta_product = next(p for p in _tab(client, job_id, "product") if p.get("customer_id") == beta)
    resp = client.post(f"{API}/jobs/{job_id}/cst-candidates/{beta_product['id']}/resolve", headers=ADMIN,
                       json={"entity_id": prod.id})
    assert resp.status_code == 200, resp.text

    from app.services.channel_intelligence import customer_stock_gap

    real = customer_stock_gap.recompute_customer_stock_positions

    def _fail_for_beta(db, *, tenant_id, customer_id, product_ids):
        if customer_id == beta:
            raise RuntimeError("simulated failure for the second customer")
        return real(db, tenant_id=tenant_id, customer_id=customer_id, product_ids=product_ids)

    monkeypatch.setattr(customer_stock_gap, "recompute_customer_stock_positions", _fail_for_beta)
    resp = client.post(f"{API}/jobs/{job_id}/cst-load", headers=ADMIN, json={})
    assert resp.status_code == 200, resp.text
    bound.expire_all()
    assert bound.scalar(select(func.count()).select_from(FactCustomerSellthrough).where(
        FactCustomerSellthrough.import_job_id == job_id)) == 0
    job = bound.get(ImportJob, job_id)
    assert job.stage != "loaded" and "simulated failure" in (job.error_summary or "")

    monkeypatch.setattr(customer_stock_gap, "recompute_customer_stock_positions", real)
    resp = client.post(f"{API}/jobs/{job_id}/cst-load", headers=ADMIN, json={})
    assert resp.status_code == 200, resp.text
    bound.expire_all()
    facts = dict(bound.execute(select(FactCustomerSellthrough.customer_id, func.count()).where(
        FactCustomerSellthrough.import_job_id == job_id).group_by(FactCustomerSellthrough.customer_id)).all())
    assert facts == {alpha: 2, beta: 2}


def test_former_group_job_is_retried_from_its_stored_workbook(bound: Session) -> None:
    from app.storage.local import get_storage_backend

    tag = "g5"
    client = TestClient(app)
    alpha = _customer(bound, f"ALPHA-{tag}")
    anchor = bound.scalar(select(SourceDefinition).where(SourceDefinition.code == "cst_customer_upload"))
    if anchor is None:
        pytest.skip("cip_test has no anchor source")
    key = get_storage_backend().save(f"imports/{tag}/former.csv", _csv(tag))
    state = {
        "feed_name": f"Former group {tag}", "original_key": key, "sales_only": False, "stock_only": False,
        "layout_override": {"sheet": "Sheet1", "header_row": 1, "customer_column": "Chain"},
        "field_mapping": {h: t for h, t in MAPPING.items() if h != "Chain"},
    }
    former = ImportJob(tenant_id="default", source_id=anchor.id, template_slug="customer_sell_through",
                       status="failed", stage="failed", file_name="former.csv", error_summary="connection lost",
                       staged_metadata={"cst_group_intake": state})
    bound.add(former)
    bound.flush()
    bound.add(RawFileMetadata(job_id=former.id, storage_key=key, byte_size=1, checksum=None))
    bound.flush()
    before = (former.status, former.stage, dict(former.staged_metadata))

    resp = client.post(f"{API}/jobs/{former.id}/cst-retry-archive", headers=ADMIN, json={})
    assert resp.status_code == 200, resp.text
    jobs = resp.json()["jobs"]
    assert [j["outcome"] for j in jobs] == ["created"], jobs
    new_id = int(jobs[0]["import_job_id"])
    bound.expire_all()
    new = bound.get(ImportJob, new_id)
    feed = bound.get(SourceDefinition, new.source_id)
    assert feed.name == f"Former group {tag}" and feed.cst_fixed_customer_id is None
    assert new.staged_metadata["cst_retry_of"] == former.id and new.stage == "validated"
    assert "raw_customer_token" in new.field_mapping.values()
    assert {c["normalized_key"] for c in _tab(client, new_id, "customer")} == {
        f"alpha {tag}", f"beta {tag}", f"gamma {tag}"}
    # The former job is untouched; a second retry returns the same new job.
    old = bound.get(ImportJob, former.id)
    assert (old.status, old.stage, dict(old.staged_metadata)) == before
    again = client.post(f"{API}/jobs/{former.id}/cst-retry-archive", headers=ADMIN, json={})
    assert again.json()["jobs"] == [{"outcome": "existing", "import_job_id": new_id}]
    del alpha


def test_mapping_a_product_or_location_changes_only_that_customers_rows(bound: Session) -> None:
    from app.models.dimensions import CustomerLocation

    tag = "g6"
    client, alpha, beta, prod, feed_id = _setup(bound, tag, shared=False)
    # Beta and Gamma report the same article at the same store name.
    rows = [HEADER]
    for week in ("2026-03-02", "2026-03-09"):
        rows += [f"Beta {tag},ART-{tag},2,5,{week},Shared", f"Gamma {tag},ART-{tag},1,4,{week},Shared",
                 f"Beta {tag},OTHER-{tag},1,1,{week},Shared"]
    job_id = _upload(client, feed_id, "group.csv", ("\n".join(rows) + "\n").encode())
    _map_customers(client, job_id, {f"beta {tag}": beta})
    store = CustomerLocation(customer_id=beta, location_code="shared", location_name="Shared")
    bound.add(store)
    bound.flush()

    products = [p for p in _tab(client, job_id, "product") if p.get("customer_id") == beta]
    art = next(p for p in products if p["normalized_key"].endswith(f"art-{tag}"))
    resp = client.post(f"{API}/jobs/{job_id}/cst-candidates/{art['id']}/resolve", headers=ADMIN,
                       json={"entity_id": prod.id})
    assert resp.status_code == 200, resp.text
    location = next(c for c in _tab(client, job_id, "location") if c.get("customer_id") == beta)
    resp = client.post(f"{API}/jobs/{job_id}/cst-candidates/{location['id']}/resolve", headers=ADMIN,
                       json={"entity_id": store.id})
    assert resp.status_code == 200, resp.text

    bound.expire_all()
    got = sorted(bound.execute(select(
        Line.raw_customer_token, Line.raw_article_token, Line.resolved_product_id, Line.product_match_tier,
        Line.resolution_status, Line.resolved_location_id,
    ).where(Line.import_job_id == job_id)).all())
    beta_art = [r for r in got if r[0] == f"Beta {tag}" and r[1] == f"ART-{tag}"]
    beta_other = [r for r in got if r[0] == f"Beta {tag}" and r[1] == f"OTHER-{tag}"]
    gamma = [r for r in got if r[0] == f"Gamma {tag}"]
    assert len(beta_art) == 2 and all(r[2:] == (prod.id, "steward", "resolved", store.id) for r in beta_art)
    assert len(beta_other) == 2 and all(r[2] is None and r[4] != "resolved" and r[5] == store.id for r in beta_other)
    assert len(gamma) == 2 and all(r[2] is None and r[4] != "resolved" and r[5] is None for r in gamma)


def _rows(bound: Session, job_id: int, raw_customer: str) -> list:
    bound.expire_all()
    return bound.execute(select(Line.resolved_customer_id, Line.resolved_location_id, Line.resolution_status)
                         .where(Line.import_job_id == job_id, Line.raw_customer_token == raw_customer)).all()


def _resolve(client: TestClient, job_id: int, entity: str, key: str, target: int):
    item = next(c for c in _tab(client, job_id, entity) if c["normalized_key"] == key)
    return client.post(f"{API}/jobs/{job_id}/cst-candidates/{item['id']}/resolve", headers=ADMIN,
                       json={"entity_id": target})


def test_remapping_a_customer_revalidates_its_rows_for_the_new_customer(bound: Session) -> None:
    from app.models.dimensions import CustomerLocation

    tag = "g7"
    client, alpha, beta, prod, feed_id = _setup(bound, tag, shared=False)
    store = CustomerLocation(customer_id=beta, location_code="Store B1", location_name="Store B1")
    bound.add(store)
    bound.flush()
    job_id = _upload(client, feed_id, "group.csv", _csv(tag))
    # Wrong first: Beta's token to Alpha. Validate gives the rows Alpha's identity.
    assert _resolve(client, job_id, "customer", f"beta {tag}", alpha).status_code == 200
    _validate_assigned_rows(client, job_id)
    assert {r[0] for r in _rows(bound, job_id, f"Beta {tag}")} == {alpha}
    # Corrected: nothing of Alpha's survives on Beta's rows, and Beta's own store is found by Validate.
    assert _resolve(client, job_id, "customer", f"beta {tag}", beta).status_code == 200
    _validate_assigned_rows(client, job_id)
    rows = _rows(bound, job_id, f"Beta {tag}")
    assert rows and all(r[0] == beta and r[1] == store.id for r in rows), rows


def test_ignoring_an_approved_customer_holds_its_rows_on_this_job(bound: Session) -> None:
    tag = "g8"
    client, alpha, beta, prod, feed_id = _setup(bound, tag, shared=False)
    first = _upload(client, feed_id, "week1.csv", _csv(tag))
    _map_customers(client, first, {f"alpha {tag}": alpha, f"beta {tag}": beta})
    # The next file: Beta is approved through the feed's alias at the first Validate.
    second = _upload(client, feed_id, "week2.csv", _csv(tag))
    assert {r[0] for r in _rows(bound, second, f"Beta {tag}")} == {beta}
    beta_cand = next(c for c in _tab(client, second, "customer") if c["normalized_key"] == f"beta {tag}")
    resp = client.post(f"{API}/jobs/{second}/cst-candidates/{beta_cand['id']}/ignore", headers=ADMIN, json={})
    assert resp.status_code == 200, resp.text
    _validate_assigned_rows(client, second)
    rows = _rows(bound, second, f"Beta {tag}")
    assert rows and all(r[0] is None and r[2] != "resolved" for r in rows), rows
    assert next(c for c in _tab(client, second, "customer") if c["normalized_key"] == f"beta {tag}")["status"] == "ignored"
    # Beta's receipts for these weeks no longer come from the second file; the first file still counts.
    from app.models.customer_cst_report_slot import CustomerCstReportSlot

    slots = bound.execute(select(CustomerCstReportSlot.week_start_date, CustomerCstReportSlot.status,
                                 CustomerCstReportSlot.import_job_id)
                          .where(CustomerCstReportSlot.customer_id == beta)).all()
    assert slots and all(status == "received" and jid == first for _w, status, jid in slots), slots
    resp = client.post(f"{API}/jobs/{second}/cst-load", headers=ADMIN, json={})
    assert resp.status_code == 200, resp.text
    bound.expire_all()
    assert bound.scalar(select(func.count()).select_from(FactCustomerSellthrough).where(
        FactCustomerSellthrough.import_job_id == second, FactCustomerSellthrough.customer_id == beta)) == 0


def test_blank_customer_rows_stay_visible_and_cannot_be_assigned(bound: Session) -> None:
    tag = "g9"
    client, alpha, beta, prod, feed_id = _setup(bound, tag, shared=False)
    data = _csv(tag) + f",ART-{tag},9,9,2026-03-02,Total\n".encode()
    job_id = _upload(client, feed_id, "group.csv", data)
    blank = next(c for c in _tab(client, job_id, "customer") if c["normalized_key"] == "")
    assert blank["row_count"] == 1
    resp = client.post(f"{API}/jobs/{job_id}/cst-candidates/{blank['id']}/resolve", headers=ADMIN,
                       json={"entity_id": alpha})
    assert resp.status_code == 400, resp.text
    _map_customers(client, job_id, {f"alpha {tag}": alpha})
    resp = client.post(f"{API}/jobs/{job_id}/cst-load", headers=ADMIN, json={})
    assert resp.status_code == 200, resp.text
    bound.expire_all()
    loaded_units = bound.scalar(select(func.sum(FactCustomerSellthrough.units_sold)).where(
        FactCustomerSellthrough.import_job_id == job_id))
    assert float(loaded_units) == 6.0  # Alpha's two weeks of 3; the blank total row is held


def test_a_feed_name_belongs_to_one_customer_setup(bound: Session) -> None:
    client = TestClient(app)
    alpha = _customer(bound, "ALPHA-g10")
    fixed = client.post(f"{API}/cst/feeds", headers=ADMIN, json={"name": "Feed g10", "fixed_customer_id": alpha})
    assert fixed.status_code == 200, fixed.text
    again = client.post(f"{API}/cst/feeds", headers=ADMIN, json={"name": " feed  G10 ", "fixed_customer_id": alpha})
    assert again.json()["id"] == fixed.json()["id"]
    clash = client.post(f"{API}/cst/feeds", headers=ADMIN, json={"name": "Feed g10"})
    assert clash.status_code == 409, clash.text


def test_a_receipt_only_this_file_gave_is_withdrawn_when_its_customer_is_ignored(bound: Session) -> None:
    from app.models.customer_cst_report_slot import CustomerCstReportSlot

    from datetime import datetime, timezone

    tag = "g11"
    client, alpha, beta, prod, feed_id = _setup(bound, tag, shared=False)
    # The schedule already expected Beta's week of 9 March (due Monday 16 March).
    bound.add(CustomerCstReportSlot(customer_id=beta, week_start_date=date(2026, 3, 9), status="due",
                                    due_at=datetime(2026, 3, 16, tzinfo=timezone.utc)))
    bound.flush()
    job_id = _upload(client, feed_id, "group.csv", _csv(tag))
    _map_customers(client, job_id, {f"alpha {tag}": alpha, f"beta {tag}": beta})
    count = lambda: bound.scalar(select(func.count()).select_from(CustomerCstReportSlot).where(  # noqa: E731
        CustomerCstReportSlot.customer_id == beta, CustomerCstReportSlot.status == "received"))
    bound.expire_all()
    assert count() == 2
    assert bound.scalar(select(CustomerReportConfig.last_report_received).where(
        CustomerReportConfig.customer_id == beta)) == date(2026, 3, 9)
    beta_cand = next(c for c in _tab(client, job_id, "customer") if c["normalized_key"] == f"beta {tag}")
    assert client.post(f"{API}/jobs/{job_id}/cst-candidates/{beta_cand['id']}/ignore", headers=ADMIN,
                       json={}).status_code == 200
    _validate_assigned_rows(client, job_id)
    bound.expire_all()
    assert count() == 0
    # The scheduled week is long past its Tuesday: it is missing again, not received and not "due".
    sched = bound.scalar(select(CustomerCstReportSlot).where(CustomerCstReportSlot.customer_id == beta,
                                                             CustomerCstReportSlot.week_start_date == date(2026, 3, 9)))
    assert (sched.status, sched.import_job_id, sched.received_at) == ("missing", None, None)
    assert sched.late_at is not None
    # Beta's last report date came only from this file, so it is withdrawn; Alpha's stays.
    cfg = bound.scalar(select(CustomerReportConfig).where(CustomerReportConfig.customer_id == beta))
    assert cfg is not None and cfg.last_report_received is None, cfg
    alpha_cfg = bound.scalar(select(CustomerReportConfig).where(CustomerReportConfig.customer_id == alpha))
    assert alpha_cfg.last_report_received == date(2026, 3, 9)


def test_validate_assigned_rows_on_a_running_job_is_refused_and_the_job_kept(bound: Session) -> None:
    tag = "g12"
    client, alpha, beta, prod, feed_id = _setup(bound, tag, shared=False)
    job_id = _upload(client, feed_id, "group.csv", _csv(tag))
    job = bound.get(ImportJob, job_id)
    job.status = "running"
    job.staged_metadata = {**(job.staged_metadata or {}), "pipeline_dispatch_claim": "held"}
    bound.flush()
    resp = client.post(f"{API}/jobs/{job_id}/cst-revalidate", headers=ADMIN, json={})
    assert resp.status_code == 409, resp.text
    bound.expire_all()
    assert bound.get(ImportJob, job_id).stage == "validated"


def test_validate_assigned_rows_holds_the_job_until_its_run_finishes(bound: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api.v1.endpoints import imports as imports_ep

    tag = "g13"
    client, alpha, beta, prod, feed_id = _setup(bound, tag, shared=False)
    job_id = _upload(client, feed_id, "group.csv", _csv(tag))
    beta_cand = next(c for c in _tab(client, job_id, "customer") if c["normalized_key"] == f"beta {tag}")
    assert _resolve(client, job_id, "customer", f"alpha {tag}", alpha).status_code == 200
    seen: dict = {}
    real = imports_ep._dispatch_cst_upload_job

    def dispatch(jid: int, *, claimed: bool = False):
        # While the run is in flight: the job is claimed, a second Validate and a customer edit are refused.
        bound.expire_all()
        job = bound.get(ImportJob, jid)
        seen["claimed"], seen["status"] = claimed, job.status
        seen["claim_key"] = "pipeline_dispatch_claim" in (job.staged_metadata or {})
        seen["again"] = client.post(f"{API}/jobs/{jid}/cst-revalidate", headers=ADMIN, json={}).status_code
        seen["edit"] = client.post(f"{API}/jobs/{jid}/cst-candidates/{beta_cand['id']}/resolve", headers=ADMIN,
                                   json={"entity_id": beta}).status_code
        return real(jid, claimed=claimed)

    monkeypatch.setattr(imports_ep, "_dispatch_cst_upload_job", dispatch)
    resp = client.post(f"{API}/jobs/{job_id}/cst-revalidate", headers=ADMIN, json={})
    assert resp.status_code == 200, resp.text
    assert seen == {"claimed": True, "status": "running", "claim_key": True, "again": 409, "edit": 409}, seen
    assert resp.json()["stage"] == "validated", resp.json()
