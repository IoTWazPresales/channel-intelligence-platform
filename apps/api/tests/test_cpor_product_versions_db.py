"""BACKLOG-307: which product version a historical CPOR row means, decided per row from units sold.

cip_test only, and every test rolls back. Scenario tests use only entry points that existed before
the per-row choice, so the same file runs (and fails) against the older code.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.db.session_sync import SessionLocal
from app.models.cpor_historical import ImportCporHistoricalStagingLine as Staged
from app.models.dimensions import DimCustomer, DimDistributor, DimProduct
from app.models.fact_customer_sellthrough import FactCustomerSellthrough
from app.models.facts import FactSalesSellout
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine
from app.models.import_distributor_si import ImportDistributorSiStagingLine
from app.models.ingestion import ImportJob, ImportTemplate, SourceDefinition
from app.models.shipment_evidence_observation import ShipmentEvidenceObservation
from app.models.steward_audit import StewardAuditEvent
from app.services.cpor.historical_import import staging
from app.services.cpor.historical_import.resolution_plan import (
    build_cpor_historical_resolution_plan_sync,
)
from app.services.cpor.historical_import.resolution_plan_apply_sync import (
    run_cpor_historical_resolution_plan_apply_orchestrator,
)
from app.services.cpor.historical_import.resolve import (
    list_unresolved_candidates,
    map_staging_token,
)
from app.services.imports.product_resolution_index_cache import (
    invalidate_product_resolution_index_cache,
)
from sqlalchemy import select, text
from sqlalchemy.orm import Session

D = date
START, END = D(2025, 10, 6), D(2025, 11, 2)


@pytest.fixture
def env():
    with SessionLocal() as probe:
        if probe.scalar(text("select current_database()")) != "cip_test":
            pytest.skip("cip_test only")
        db = Session(bind=probe.connection(), join_transaction_mode="create_savepoint")
        source = db.scalar(
            select(SourceDefinition).join(ImportTemplate).where(ImportTemplate.slug == "cpor_historical_cases")
        )
        customers = list(db.scalars(select(DimCustomer.id).order_by(DimCustomer.id).limit(2)))
        distributor = db.scalar(select(DimDistributor.id).order_by(DimDistributor.id).limit(1))
        if source is None or len(customers) < 2 or distributor is None:
            pytest.skip("cip_test has too few masters")
        tag = uuid4().hex[:8].upper()
        name = f"ZQ{tag}-I5"
        products = [
            DimProduct(sku=f"9{tag}-{i}", name=f"Version {i}", sales_model_name=name, tenant_id=source.tenant_id)
            for i in (1, 2)
        ]
        db.add_all(products)
        db.flush()
        e = SimpleNamespace(
            db=db, source=source, name=name, customer=customers[0], other=customers[1], distributor=distributor,
            old=products[0].id, new=products[1].id, sku={p.id: p.sku for p in products}, n=0,
        )
        e.job = _job(e)
        invalidate_product_resolution_index_cache()
        try:
            yield e
        finally:
            invalidate_product_resolution_index_cache()
            db.close()
            probe.rollback()


def _job(env):
    job = ImportJob(
        source_id=env.source.id, tenant_id=env.source.tenant_id, template_slug="cpor_historical_cases",
        stage="validated", status="completed", file_name="versions-test.xlsx",
    )
    env.db.add(job)
    env.db.flush()
    return job


def _add(env, row):
    env.db.add(row)
    env.db.flush()
    return row


def _case(env, start=START, end=END, **over):
    env.n += 1
    values = {
        "import_job_id": env.job.id, "source_key": uuid4().hex, "source_row_number": env.n,
        "sheet_name": "Data", "channel": "reseller", "case_code": f"T307V-{env.name}-{env.n}",
        "case_name": "Case", "promotion_type": "Sell-Through PP", "lifecycle_status": "settled",
        "window_start": start, "window_end": end, "customer_token": "Customer",
        "distributor_token": "Distributor", "sales_model_token": env.name,
        "resolved_customer_id": env.customer, "resolved_distributor_id": env.distributor,
        "raw_source_row": {}, **over,
    }
    return _add(env, Staged(**values))


def _sold(env, product, start, units, customer=None, tier="barcode_override", token=None, soh=None):
    """A week the customer reported. ``tier`` says what named the product."""
    fact = _add(env, FactCustomerSellthrough(
        source_key=uuid4().hex, customer_id=customer or env.customer, product_id=product,
        period_start_date=start, period_type="weekly", period_grain="week", units_sold=units,
        reported_soh=soh, tenant_id=env.source.tenant_id,
    ))
    _add(env, ImportCustomerSellthroughStagingLine(
        import_job_id=env.job.id, source_row_number=1, raw_row_payload={}, product_match_tier=tier,
        raw_sales_model_token=token or env.name, resolved_product_id=product, fact_sellthrough_row_id=fact.id,
    ))


def _bought(env, product, day, units, token=None):
    line = _add(env, ImportDistributorSiStagingLine(
        import_job_id=env.job.id, source_row_number=1, raw_product_token=token or env.sku[product],
    ))
    _add(env, FactSalesSellout(
        source_key=uuid4().hex, product_id=product, customer_id=env.customer, distributor_id=env.distributor,
        period_start=day, transaction_date=day, units=units, revenue=0, staging_line_id=line.id,
        tenant_id=env.source.tenant_id,
    ))


def _landed(env, product, day, units):
    now = datetime.now(UTC)
    _add(env, ShipmentEvidenceObservation(
        line_identity_key=uuid4().hex, import_job_id=env.job.id, source_key=uuid4().hex, source_row_hash="x",
        valid_from=now, observed_at=now, source_row_number=1, report_type="test", line_state="shipped",
        raw_source_row={}, product_resolution_status="resolved", distributor_resolution_status="resolved",
        product_id=product, distributor_id=env.distributor, quantity=units,
        ship_confirm_date=day, pod_date=day,
    ))


def _apply_ready(env):
    """What "Apply all ready across job" does: every ready plan row, with the targets shown."""
    plan = build_cpor_historical_resolution_plan_sync(env.db, env.job.id)
    ready = [r for r in plan["rows"] if r["ready"]]
    result = run_cpor_historical_resolution_plan_apply_orchestrator(
        env.db, env.job.id,
        {
            "candidate_ids": [r["candidate_id"] for r in ready],
            "expected_targets": {str(r["candidate_id"]): r["suggested_target_id"] for r in ready},
        },
    )
    env.db.expire_all()
    return result


def _groups(env):
    found = [c for c in list_unresolved_candidates(env.db, job_id=env.job.id)["product"] if c["token"] == env.name]
    return found[0].get("version_groups", []) if found else []


# ------------------------------------------------------------------- the six cases of the job


def test_one_stray_old_record_does_not_block_strong_recent_history(env):
    _sold(env, env.old, D(2025, 1, 6), 3)
    for week in range(4):
        _sold(env, env.new, D(2025, 9, 1) + timedelta(weeks=week), 100)
    row = _case(env)
    _apply_ready(env)
    assert row.resolved_product_id == env.new
    evidence = row.flags_json["product_choice"]["evidence"]
    assert evidence["level"] == "high"
    assert evidence["reason"] == "400 units sold here in Sep 2025; the other version 3 (last in Jan 2025)."


def test_a_bigger_old_total_with_nothing_near_the_dates_does_not_win(env):
    _sold(env, env.old, D(2024, 7, 1), 5000)
    _sold(env, env.new, D(2025, 9, 22), 60)
    row = _case(env)
    _apply_ready(env)
    assert row.resolved_product_id == env.new


def test_two_periods_with_two_right_answers(env):
    _sold(env, env.old, D(2024, 3, 4), 80)
    _sold(env, env.new, D(2025, 9, 22), 90)
    first = _case(env, D(2024, 3, 4), D(2024, 3, 31))
    second = _case(env)
    _apply_ready(env)
    assert (first.resolved_product_id, second.resolved_product_id) == (env.old, env.new)


def test_no_history_stays_with_a_person_and_says_so(env):
    row = _case(env)
    [group] = _groups(env)
    assert (group["level"], group["product_id"]) == ("low", None)
    assert group["reason"].startswith("No sales, stock or shipments")
    _apply_ready(env)
    assert row.resolved_product_id is None


def test_customer_not_matched_says_so_and_is_worked_out_again_once_matched(env):
    _landed(env, env.old, D(2025, 8, 1), 500)
    _sold(env, env.new, D(2025, 9, 22), 90)
    row = _case(env, resolved_customer_id=None)
    [group] = _groups(env)
    assert (group["level"], group["product_id"]) == ("medium", env.old)
    assert group["reason"].startswith("The customer is not matched yet.")
    _apply_ready(env)
    assert row.resolved_product_id is None

    row.resolved_customer_id = env.customer
    env.db.flush()
    _apply_ready(env)
    assert row.resolved_product_id == env.new


def test_a_persons_choice_is_kept(env):
    """Rows a person matched stay, and their choice for the name comes before the history."""
    _sold(env, env.new, D(2025, 9, 22), 90)
    chosen = _case(env, resolved_product_id=env.old)
    env.db.add(StewardAuditEvent(
        tenant_id=env.job.tenant_id, actor="Reviewer", action="map", importer="cpor", entity_type="product",
        entity_token=env.name, import_job_id=env.job.id, target_dim="product", target_id=env.old,
    ))
    later = _case(env)
    [group] = _groups(env)
    assert (group["level"], group["product_id"]) == ("medium", env.old)
    assert "Reviewer chose this version" in group["reason"]
    assert "90 units sold here" in group["reason"]
    _apply_ready(env)
    assert chosen.resolved_product_id == env.old
    assert later.resolved_product_id is None  # waits for a person, preselected


# ------------------------------------------------------------------- what may count


def test_records_that_name_only_the_shared_model_do_not_count(env):
    """CIP filled in their version by a rule for the whole tenant: reading it back proves nothing."""
    _sold(env, env.old, D(2025, 9, 22), 900, tier="steward_alias")
    _bought(env, env.old, D(2025, 9, 22), 900, token=env.name)
    _case(env)
    [group] = _groups(env)
    assert group["level"] == "low" and group["reason"].startswith("No sales, stock or shipments")


def test_nothing_after_the_promotion_is_read(env):
    _sold(env, env.old, D(2025, 11, 3), 900)
    _sold(env, env.new, D(2025, 10, 27), 5)  # ends 2 Nov, the last day
    row = _case(env)
    _apply_ready(env)
    assert row.resolved_product_id == env.new


def test_another_customers_sales_do_not_count(env):
    _sold(env, env.old, D(2025, 9, 22), 900, customer=env.other)
    row = _case(env)
    _apply_ready(env)
    assert row.resolved_product_id is None


def test_only_the_customers_own_records_apply_without_a_person(env):
    _bought(env, env.new, D(2025, 9, 22), 300)
    row = _case(env)
    [group] = _groups(env)
    assert (group["level"], group["product_id"]) == ("medium", env.new)
    assert group["reason"].startswith("The distributor sold this customer 300 units in Sep 2025")
    _apply_ready(env)
    assert row.resolved_product_id is None


def test_the_distributors_sales_can_contradict(env):
    _sold(env, env.new, D(2025, 9, 22), 90)
    _bought(env, env.old, D(2025, 9, 22), 300)
    _case(env)
    [group] = _groups(env)
    assert group["level"] == "medium" and "name another version" in group["reason"]


def test_two_versions_selling_together_wait_for_a_person(env):
    _sold(env, env.new, D(2025, 9, 22), 80)
    _sold(env, env.old, D(2025, 9, 22), 20)
    lead = _case(env)
    [group] = _groups(env)
    assert (group["level"], group["product_id"]) == ("medium", env.new)
    _sold(env, env.old, D(2025, 9, 15), 70)
    [group] = _groups(env)
    assert (group["level"], group["product_id"]) == ("low", None)
    assert lead.resolved_product_id is None


# ------------------------------------------------------------------- undo, confirm, carry


def test_automatic_choices_are_undone_as_a_group_and_not_applied_again(env):
    from app.services.cpor.historical_import import product_versions

    _sold(env, env.new, D(2025, 9, 22), 90)
    rows = [_case(env), _case(env)]
    by_person = _case(env, resolved_product_id=env.old)
    result = _apply_ready(env)
    assert {r.resolved_product_id for r in rows} == {env.new}
    [batch] = product_versions.automatic_batches(env.job, [*rows, by_person])
    assert (batch["batch"], batch["rows"]) == (result["batch"], 2)

    rows[1].resolved_product_id = env.old  # a person changed this one since
    env.db.flush()
    assert product_versions.undo_batch(env.db, env.job, batch["batch"], None) == 1
    assert [r.resolved_product_id for r in (*rows, by_person)] == [None, env.old, env.old]
    assert product_versions.undo_batch(env.db, env.job, batch["batch"], None) == 0

    [group] = _groups(env)
    assert group["level"] == "medium" and group["reason"].startswith("An earlier choice was undone here.")
    actions = env.db.scalars(
        select(StewardAuditEvent.action).where(StewardAuditEvent.import_job_id == env.job.id)
        .order_by(StewardAuditEvent.id)
    ).all()
    assert actions == ["auto_map", "undo_auto_map"]


def test_a_stale_choice_is_refused_whole(env):
    from app.services.cpor.historical_import import product_versions

    open_row, matched = _case(env), _case(env, resolved_product_id=env.old)
    with pytest.raises(product_versions.VersionChoiceError):
        product_versions.write_choice(
            env.db, env.job, token=env.name, product_id=env.new, line_ids=[open_row.id, matched.id],
            decisions={}, by=product_versions.BY_PERSON, batch_id="b", user=None,
        )
    assert (open_row.resolved_product_id, matched.resolved_product_id) == (None, env.old)


@pytest.mark.parametrize("by_person", [False, True])
def test_after_new_dates_only_a_persons_choice_is_carried(env, by_person):
    from app.services.cpor.historical_import import product_versions

    _sold(env, env.new, D(2025, 9, 22), 90)
    row = _case(env)
    _apply_ready(env)
    if by_person:  # someone corrects the automatic choice
        row.resolved_product_id = env.old
        env.db.flush()
    values = {c.name: getattr(row, c.name) for c in Staged.__table__.columns}
    for end, kept in ((END, True), (END + timedelta(days=7), by_person)):
        again = {
            **values, "window_end": end, "resolved_product_id": None, "flags_json": {},
        }
        staging.carry_person_choices(env.db, env.job, [again])
        assert (again["resolved_product_id"] == row.resolved_product_id) is kept
        assert (product_versions.CHOICE_KEY in again["flags_json"]) is kept


def test_mapping_the_whole_name_still_works_and_beats_history(env):
    _sold(env, env.new, D(2025, 9, 22), 90)
    row = _case(env)
    assert map_staging_token(env.db, job_id=env.job.id, entity="product", token=env.name, dim_id=env.old) == 1
    _apply_ready(env)
    env.db.expire_all()
    assert row.resolved_product_id == env.old


def test_the_screen_confirms_and_undoes_through_the_api(env, monkeypatch):
    from app.api.v1.endpoints import cpor_historical_import as api
    from app.services.cpor.historical_import.resolve import previous_product_reviews
    from fastapi import HTTPException

    connection = env.db.connection()
    monkeypatch.setattr(
        api, "SessionLocal", lambda: Session(bind=connection, join_transaction_mode="create_savepoint")
    )
    user = {"id": "u1", "email": None, "display_name": "Planner One", "tenant_id": env.job.tenant_id}
    _bought(env, env.new, D(2025, 9, 22), 300)
    row = _case(env)
    [entry] = api.historical_product_versions(env.job.id, env.name, user)["rows"]
    assert (entry["level"], entry["product_id"], entry["line_ids"]) == ("medium", env.new, [row.id])
    assert entry["customer_matched"] and entry["customer"] != "Customer"

    def choose(product, lines):
        body = api.VersionChoicesBody(
            choices=[{"token": env.name, "product_id": product, "line_ids": lines}], confirm=True
        )
        return api.historical_choose_versions(env.job.id, body, user)

    stranger = env.db.scalar(select(DimProduct.id).where(DimProduct.id.not_in([env.old, env.new])).limit(1))
    with pytest.raises(HTTPException):
        choose(stranger, [row.id])
    assert choose(env.new, [row.id]) == {"updated": 1}
    env.db.expire_all()
    assert row.resolved_product_id == env.new
    assert row.flags_json["product_choice"]["by"] == "person"
    assert previous_product_reviews(env.db, env.job, [row]) == {}
    with pytest.raises(HTTPException) as again:
        choose(env.old, [row.id])  # someone else was faster
    assert again.value.status_code == 409

    batch = row.flags_json["product_choice"]["batch"]
    with pytest.raises(HTTPException):  # undo is for automatic choices only
        api.historical_undo_versions(env.job.id, api.UndoVersionsBody(batch=batch, confirm=True), user)
    env.db.expire_all()
    assert row.resolved_product_id == env.new
    # Choosing some rows is not a choice for the whole name.
    _case(env, D(2024, 3, 4), D(2024, 3, 31))
    assert [g["level"] for g in _groups(env)] == ["low"]
