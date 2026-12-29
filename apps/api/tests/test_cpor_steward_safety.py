"""CPOR steward safety. Database examples are transaction-local on cip_test."""

from uuid import uuid4

import pytest
from app.db.session_sync import SessionLocal
from app.models.cpor_historical import ImportCporHistoricalStagingLine as Line
from app.models.dimensions import DimCustomer
from app.models.ingestion import ImportJob, ImportTemplate, SourceDefinition
from app.services.cpor.historical_import import resolution_plan_apply_sync as apply
from app.services.cpor.historical_import.bulk_steward import CporBulkStewardBody, apply_bulk
from app.services.cpor.historical_import.token_surrogate import get_or_create_token_surrogate
from app.services.cpor.historical_import.resolve import map_staging_tokens
from app.services.imports.dsi_steward_candidate_ops import StewardOpError
from sqlalchemy import select, text


def create_customers(db, job, tokens, user):
    ids = [get_or_create_token_surrogate(db, job_id=job.id, entity="customer", token=t) for t in tokens]
    body = CporBulkStewardBody(action="create_provisional_customer", candidate_ids=ids)
    return {r["token"]: r for r in apply_bulk(db, job, body, user, may_remember=True)["results"]}


def test_preview_target_changed_missing_and_duplicate(monkeypatch):
    plan = {
        "rows": [
            {
                "candidate_id": i,
                "entity": "product",
                "token": str(i),
                "ready": True,
                "suggested_target_id": 10,
            }
            for i in range(1, 5)
        ]
    }
    monkeypatch.setattr(apply, "build_cpor_historical_resolution_plan_sync", lambda *a, **kw: plan)
    called = []

    def write(session, **kw):
        called.append(kw["token"])
        return 0 if kw["token"] == "4" else 1

    monkeypatch.setattr(apply, "map_staging_token", write)
    recorded = []
    monkeypatch.setattr(apply, "_record_names", lambda session, job_id, user, matched: recorded.append(matched))
    session = type("Stub", (), {"commit": lambda self: None})()
    result = apply.run_cpor_historical_resolution_plan_apply_orchestrator(
        session,
        1,
        {"candidate_ids": [1, 2, 2, 3, 4], "expected_targets": {"1": 11, "2": 10, "4": 10}},
    )
    assert called == ["2", "4"]
    assert result["applied"] == 1 and result["failed"] == 3 and result["partial_success"]
    assert recorded == [{"product": {"2": 10}}]  # only what was written can be set back to open


@pytest.fixture
def cpor_job():
    with SessionLocal() as db:
        if db.get_bind().url.database != "cip_test":
            pytest.skip("Requires cip_test")
        assert db.scalar(text("select current_database()")) == "cip_test"
        source = db.scalar(
            select(SourceDefinition)
            .join(ImportTemplate)
            .where(ImportTemplate.slug == "cpor_historical_cases")
        )
        if not source:
            pytest.skip("Missing CPOR source")
        job = ImportJob(
            source_id=source.id,
            tenant_id=source.tenant_id,
            template_slug="cpor_historical_cases",
            stage="validated",
            status="completed",
            file_name="transaction-only.xlsx",
        )
        db.add(job)
        db.flush()
        name = "Test dealer " + uuid4().hex
        for i, token in enumerate([name, name, name.lower(), name, name + " branch"]):
            db.add(
                Line(
                    import_job_id=job.id,
                    source_key=uuid4().hex,
                    source_row_number=i + 1,
                    sheet_name="Data",
                    channel="Retail",
                    case_code="Test",
                    customer_token=token,
                    raw_source_row={},
                    skip_apply=i == 3,
                )
            )
        db.flush()
        yield db, job, name, {"tenant_id": source.tenant_id, "email": "test@example.invalid"}
        db.rollback()


def test_explicit_creation_and_existing_mapping_protection(cpor_job):
    db, job, name, user = cpor_job
    result = create_customers(db, job, [name, name + " branch"], user)
    assert {t: (r["outcome"], r["row_count"]) for t, r in result.items()} == {
        name: ("created", 2), name + " branch": ("created", 1),
    }
    ids = list(
        db.scalars(
            select(Line.resolved_customer_id)
            .where(Line.import_job_id == job.id)
            .order_by(Line.source_row_number)
        )
    )
    assert ids[0] == ids[1] and ids[0] and ids[2:4] == [None, None] and ids[4] != ids[0]
    assert db.get(DimCustomer, ids[0]).customer_status == "unverified"
    assert not map_staging_tokens(
        db, job_id=job.id, entity="customer", tokens=[name], dim_id=ids[4]
    )
    [twin] = create_customers(db, job, [name.lower()], user).values()
    assert twin["skip_reason"] == "already_exists" and twin["existing"]["id"] == ids[0]


def test_a_duplicate_or_stale_name_is_skipped_and_the_rest_is_made(cpor_job):
    db, job, name, user = cpor_job
    result = create_customers(db, job, [name, name.lower(), name + " stale"], user)
    assert {t: r["ok"] for t, r in result.items()} == {name: True, name.lower(): False, name + " stale": False}
    assert result[name.lower()]["existing"]["id"] == result[name]["target_id"]
    assert result[name + " stale"]["skip_reason"] == "not_open"
    assert db.scalar(select(DimCustomer.id).where(DimCustomer.name == name + " stale")) is None


def test_manual_memory_is_source_specific_and_never_replaces_an_alias(cpor_job):
    from app.services.cpor.historical_import.provisional_parties import approve_source_name
    from app.services.cpor.historical_import.resolve import _customer_aliases
    from app.services.imports.provisional_entity_identity import customer_source_token_alias_key

    db, job, name, user = cpor_job
    create_customers(db, job, [name + " branch"], user)
    target = db.scalar(select(DimCustomer.id).where(DimCustomer.name == name + " branch"))
    assert target
    assert _customer_aliases(db, job, {name}, {target: name}) == {}
    assert approve_source_name(db, job, name, target)
    assert _customer_aliases(db, job, {name}, {target: name}) == {
        customer_source_token_alias_key(name): target
    }
    with pytest.raises(StewardOpError, match="alias changed"):
        approve_source_name(db, job, name, target)
    job.source_id = -1
    assert _customer_aliases(db, job, {name}, {target: name}) == {}


@pytest.mark.parametrize("operation", ["compute", "apply"])
def test_worker_keeps_restricted_scope_and_resets_it_on_failure(monkeypatch, operation):
    import json
    from contextvars import Context

    from app.services.cpor.historical_import import resolution_plan_enqueue as queue

    def enqueue():
        queue.request_tenant_id.set("tenant")
        queue.request_product_lines.set(frozenset({"one"}))
        queue.request_editable_product_lines.set(frozenset())
        queue.request_role.set("planner")
        return json.loads(json.dumps(queue.capture_plan_scope()))

    scope = Context().run(enqueue)

    def work(*args, **kwargs):
        assert queue.capture_plan_scope() == scope
        assert queue.request_editable_product_lines.get() == frozenset()
        raise RuntimeError("worker failed")

    worker = Context()
    before = worker.run(queue.capture_plan_scope)
    monkeypatch.setattr(queue, f"_{operation}_sync", work)
    run = getattr(queue, f"run_cpor_historical_resolution_plan_{operation}_sync")
    with pytest.raises(RuntimeError, match="worker failed"):
        worker.run(run, 1, {"request_scope": scope})
    assert worker.run(queue.capture_plan_scope) == before


def test_payment_suggestions_are_review_only_and_mapping_preserves_existing_targets(cpor_job):
    from app.models.cpor_payment import ImportCporPaymentStagingLine as Payment
    from app.services.cpor.historical_import.resolve import add_party_suggestions_for_review
    from app.services.cpor.historical_import.ignored_names import PAYMENTS
    from app.services.cpor.historical_import.resolve import map_staging_tokens

    db, historical, name, _ = cpor_job
    source = db.scalar(
        select(SourceDefinition)
        .join(ImportTemplate)
        .where(
            ImportTemplate.slug == "cpor_payment_evidence",
            SourceDefinition.tenant_id == historical.tenant_id,
        )
    )
    assert source
    job = ImportJob(
        source_id=source.id,
        tenant_id=source.tenant_id,
        template_slug="cpor_payment_evidence",
        stage="validated",
        status="completed",
        file_name="payment-fixture.xlsx",
    )
    db.add(job)
    first = DimCustomer(tenant_id=job.tenant_id, name=name + " South", code=uuid4().hex)
    other = DimCustomer(tenant_id=job.tenant_id, name="Independent", code=uuid4().hex)
    db.add_all([first, other])
    db.flush()
    rows = [
        Payment(
            import_job_id=job.id,
            source_key=uuid4().hex,
            source_row_number=i + 1,
            sheet_name="Payments",
            external_case_code="Test",
            customer_token=name,
            resolved_customer_id=cid,
            raw_source_row={},
        )
        for i, cid in enumerate([None, other.id])
    ]
    db.add_all(rows)
    db.flush()
    items = [{"token": name}]
    add_party_suggestions_for_review(db, job, "customer", items)
    assert items[0]["suggestions"][0]["dim_id"] == first.id
    assert not items[0].get("ready")
    assert rows[0].resolved_customer_id is None
    updated = map_staging_tokens(
        db, job_id=job.id, entity="customer", tokens=[name], dim_id=first.id, store=PAYMENTS
    )
    assert updated == 1
    db.expire_all()
    assert rows[0].resolved_customer_id == first.id
    assert rows[1].resolved_customer_id == other.id
    assert not any(row.create_shell_case for row in rows)

    from app.services.cpor.payment_evidence.resolve import resolve_payment_staging

    rows[0].resolved_customer_id = None
    db.flush()
    assert resolve_payment_staging(db, job.id)["customers"] == 0
    rows[0].customer_token = rows[1].customer_token = first.name
    db.flush()
    assert resolve_payment_staging(db, job.id)["customers"] == 1
    assert rows[0].resolved_customer_id == first.id and rows[1].resolved_customer_id == other.id


def test_other_source_alias_for_review_only(cpor_job):
    from app.models.import_distributor_si import CustomerSourceTokenAlias as Alias
    from app.services.cpor.historical_import.provisional_parties import approve_source_name
    from app.services.cpor.historical_import.resolve import (
        _review_party_evidence,
        add_party_suggestions_for_review,
        list_unresolved_candidates,
    )

    db, job, name, user = cpor_job
    create_customers(db, job, [name + " branch"], user)
    target = db.scalar(select(DimCustomer.id).where(DimCustomer.name == name + " branch"))
    assert target and approve_source_name(db, job, name, target)
    alias = db.scalar(select(Alias).where(Alias.raw_token == name))
    alias.source_definition_id = db.scalar(
        select(SourceDefinition.id).where(
            SourceDefinition.id != job.source_id, SourceDefinition.tenant_id == job.tenant_id
        )
    )
    assert alias.source_definition_id
    db.flush()
    candidate = list_unresolved_candidates(db, job_id=job.id)["customer"][0]
    assert candidate["plan_class"] == "needs_review" and candidate["confidence"] is None
    assert "another source" in candidate["match_reason"]
    assert candidate["suggestions"][0]["dim_id"] == target
    items = [{"token": name}]
    add_party_suggestions_for_review(db, job, "customer", items)
    assert items[0]["suggestions"] == candidate["suggestions"]
    exact = dict(candidate, plan_class="ready_to_map", suggestions=[{"reason": "exact_key"}])
    _review_party_evidence(db, job, "customer", [exact], {target: name})
    assert exact["plan_class"] == "ready_to_map"
    assert exact["suggestions"] == [{"reason": "exact_key"}]
    other_job = ImportJob(tenant_id="other", source_id=job.source_id)
    row = {"token": name, "suggestions": []}
    _review_party_evidence(db, other_job, "customer", [row], {target: name})
    assert not row["suggestions"]
    for field, value in (("status", "pending"), ("dealer_group_token", "G")):
        old = getattr(alias, field)
        setattr(alias, field, value)
        db.flush()
        row = {"token": name, "suggestions": []}
        _review_party_evidence(db, job, "customer", [row], {target: name})
        assert not row["suggestions"]
        setattr(alias, field, old)


def test_normalized_name_is_explained_but_still_review_only():
    from app.services.cpor.historical_import.resolve import _review_party_evidence

    row = {
        "token": "DG Store", "plan_class": "needs_review",
        "suggestions": [{"dim_id": 7, "label": "Dgstore", "reason": "fuzzy_high"}],
    }
    _review_party_evidence(None, None, "distributor", [row], {7: "Dgstore"})
    assert "DSI normalization" in row["match_reason"]
    assert row["plan_class"] == "needs_review"



def test_reviewed_targets_are_atomic_and_preserve_skipped_lines(cpor_job):
    db, job, name, _ = cpor_job
    ids = list(db.scalars(select(DimCustomer.id).where(
        DimCustomer.tenant_id == job.tenant_id,
        DimCustomer.merged_into_customer_id.is_(None)
    ).limit(2)))
    assert len(ids) == 2
    targets = {name: ids[0], name.lower(): ids[1]}
    args = dict(job_id=job.id, entity="customer", tokens=list(targets), dim_id=targets)
    stmt = select(Line.resolved_customer_id).where(
        Line.import_job_id == job.id
    ).order_by(Line.source_row_number)
    assert map_staging_tokens(db, **args, expected_counts={name: 1, name.lower(): 1}) == 0
    assert list(db.scalars(stmt)) == [None] * 5
    counts = {name: 2, name.lower(): 1}
    assert map_staging_tokens(db, **args, expected_counts=counts) == 3
    assert list(db.scalars(stmt)) == [ids[0], ids[0], ids[1], None, None]
    assert map_staging_tokens(db, **args, expected_counts=counts) == 0


def test_product_display_strips_only_numeric_excel_suffixes():
    from types import SimpleNamespace
    from app.services.cpor.historical_import.resolve import _product_label

    product = SimpleNamespace(sales_model_name="X", marketing_name=None, model_name=None,
                              sku="SKU.0", part_number="Part.0", ean="0012345678901.0",
                              upc="012345678901.0")
    label = _product_label(product, 1)
    assert "EAN 0012345678901 " in label and "UPC 012345678901 " in label
    assert "SKU.0" in label and "Part.0" in label



def test_review_batch_endpoint_rejects_unavailable_targets_and_updates_summary(cpor_job, monkeypatch):
    from app.api.v1.endpoints import cpor_historical_import as api
    from fastapi import HTTPException
    from sqlalchemy.orm import Session

    db, job, name, user = cpor_job
    connection = db.connection()
    monkeypatch.setattr(api, "SessionLocal", lambda: Session(
        bind=connection, join_transaction_mode="create_savepoint"
    ))
    ids = list(db.scalars(select(DimCustomer.id).where(
        DimCustomer.tenant_id == job.tenant_id, DimCustomer.merged_into_customer_id.is_(None)
    ).limit(2)))
    batch = api.ReviewedPartyBatch(entity="customer", confirm=True, reviewed=[
        api.ReviewedPartyTarget(token=name, dim_id=ids[0], row_count=2),
        api.ReviewedPartyTarget(token=name.lower(), dim_id=2147483647, row_count=1),
    ])
    with pytest.raises(HTTPException) as err:
        api.historical_bulk_map_token(job.id, batch, user)
    assert err.value.status_code == 404
    batch.reviewed[1].dim_id = ids[1]
    batch.remember_name = True
    with pytest.raises(HTTPException) as denied:
        api.historical_bulk_map_token(job.id, batch, {**user, "role": api.Role.PLANNER})
    assert denied.value.status_code == 403
    user = {**user, "role": api.Role.STEWARD}
    with pytest.raises(HTTPException) as conflict:
        api.historical_bulk_map_token(job.id, batch, user)
    assert conflict.value.status_code == 409
    batch.reviewed[1].dim_id = ids[0]
    batch.reviewed[0].row_count = 3
    with pytest.raises(HTTPException) as stale:
        api.historical_bulk_map_token(job.id, batch, user)
    assert stale.value.status_code == 409
    batch.reviewed[0].row_count = 2
    assert api.historical_bulk_map_token(job.id, batch, user)["updated"] == 3
    from app.services.cpor.historical_import.resolve import _customer_aliases

    assert list(_customer_aliases(db, job, {name}, {ids[0]: name}).values()) == [ids[0]]
    result = api.historical_job_summary(job.id, user)
    assert result["unresolved_counts"]["customer"] == 1
    assert result["candidate_snapshot"]["customer"][0]["token"] == name + " branch"


def test_block_reversed_dates_and_unconfirmed_staged_product():
    from datetime import date
    from app.services.cpor.historical_import.resolve import historical_case_blockers

    first = Line(resolved_customer_id=1, sales_model_token="X", resolved_product_id=7,
                 window_start=date(2026, 1, 1), window_end=date(2026, 1, 2))
    second = Line(resolved_customer_id=2, resolved_product_id=8,
                  window_start=first.window_end, window_end=first.window_start)
    assert historical_case_blockers([first], set()) == []
    assert historical_case_blockers([first, second], {("X", 7)}) == [
        "previous_product_mapping", "reversed_window"  # two customers do not hold a case
    ]


def test_previous_product_requires_current_scope_and_a_recorded_choice(cpor_job, monkeypatch):
    from app.api.v1.endpoints import cpor_historical_import as api
    from app.models.dimensions import DimProduct
    from app.services.cpor.historical_import.token_surrogate import get_or_create_token_surrogate
    from fastapi import HTTPException
    from sqlalchemy.orm import Session

    db, job, token, user = cpor_job
    connection = db.connection()
    monkeypatch.setattr(api, "SessionLocal", lambda: Session(
        bind=connection, join_transaction_mode="create_savepoint"
    ))
    pid = db.scalar(select(DimProduct.id).where(DimProduct.tenant_id == job.tenant_id))
    assert pid
    for row in db.scalars(select(Line).where(Line.import_job_id == job.id)):
        row.sales_model_token, row.resolved_product_id = token, pid
    get_or_create_token_surrogate(db, job_id=job.id, entity="product", token=token)
    db.flush()
    summary = api.historical_job_summary(job.id, user)
    assert summary["previous_products"][0]["row_count"] == 4
    assert summary["case_blockers"]["previous_product_mapping"] == ["Test"]
    body = api.MapTokenBody(entity="product", token=token, dim_id=pid,
                            previous_product=api.PreviousProduct(product_id=pid, row_count=3))
    with pytest.raises(HTTPException) as stale:
        api.historical_map_token(job.id, body, user)
    assert stale.value.status_code == 409
    body.previous_product.row_count = 4
    assert api.historical_map_token(job.id, body, user)["updated"] == 4
    assert not api.historical_job_summary(job.id, user)["previous_products"]
    with pytest.raises(HTTPException) as repeat:
        api.historical_map_token(job.id, body, user)
    assert repeat.value.status_code == 409
