"""What the distributor of a CPOR case received is the first suggestion for its product (Warren, 30 Dec 2026).

cip_test only, and every test rolls back.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.models.dimensions import DimDistributor
from app.models.shipment_evidence_observation import ShipmentEvidenceObservation
from app.services.cpor.historical_import import history_store, product_versions
from app.services.cpor.historical_import.history_store import HistoryStore
from app.services.cpor.historical_import.resolve import list_unresolved_candidates, map_staging_token
from app.services.imports.received_products import ReceivedProducts
from app.services.steward_audit import record_steward_audit_sync

from tests.test_cpor_product_versions_db import (  # noqa: F401
    END,
    _add,
    _apply_ready,
    _bought,
    _case,
    _groups,
    _sold,
    env,
)

D = date


@pytest.fixture(autouse=True)
def own_distributor(env):  # noqa: F811
    """A distributor without any receipts of its own yet."""
    env.distributor = _distributor(env)


def _distributor(env, name=None):  # noqa: F811
    code = uuid4().hex[:10].upper()
    return _add(env, DimDistributor(code=f"ZQ{code}", name=name or f"Received test {code}", tenant_id=env.source.tenant_id)).id


def _received(env, product, sent, landed=None, units=50, distributor=None):  # noqa: F811
    now = datetime.now(UTC)
    return _add(env, ShipmentEvidenceObservation(
        line_identity_key=uuid4().hex, import_job_id=env.job.id, source_key=uuid4().hex, source_row_hash=uuid4().hex,
        valid_from=now, observed_at=now, source_row_number=1, report_type="test", line_state="shipped",
        raw_source_row={}, product_resolution_status="resolved", distributor_resolution_status="resolved",
        product_id=product, distributor_id=distributor or env.distributor, quantity=units, sales_model_name=env.name,
        ship_confirm_date=sent, pod_date=landed,
    ))


def _one(env):  # noqa: F811
    [group] = _groups(env)
    return group


def test_the_version_the_distributor_received_comes_first_and_waits_for_a_person(env):  # noqa: F811
    _received(env, env.new, D(2025, 5, 20), D(2025, 6, 12))
    row = _case(env)
    group = _one(env)
    assert (group["level"], group["product_id"]) == ("medium", env.new)
    assert group["reason"].startswith("This distributor received this version in June 2025, and none of the others.")
    _apply_ready(env)
    assert row.resolved_product_id is None  # never chosen automatically


def test_it_comes_before_what_past_sales_only_suggest_and_says_so(env):  # noqa: F811
    _bought(env, env.old, D(2025, 9, 22), 300)
    row = _case(env)
    assert (_one(env)["level"], _one(env)["product_id"]) == ("medium", env.old)
    _received(env, env.new, D(2025, 5, 20), D(2025, 6, 12))
    group = _one(env)
    assert (group["level"], group["product_id"]) == ("medium", env.new)
    assert "History points to another version: " in group["reason"] and "300 units" in group["reason"]
    _apply_ready(env)
    assert row.resolved_product_id is None


def test_an_automatic_match_does_not_change(env):  # noqa: F811
    for week in range(4):
        _sold(env, env.old, D(2025, 9, 1) + timedelta(weeks=week), 100)
    _received(env, env.new, D(2025, 5, 20), D(2025, 6, 12))
    row = _case(env)
    assert _one(env)["level"] == "high"
    _apply_ready(env)
    assert row.resolved_product_id == env.old


def test_a_persons_choice_for_the_name_stays_first(env):  # noqa: F811
    _received(env, env.new, D(2025, 5, 20), D(2025, 6, 12))
    done = _case(env)
    assert map_staging_token(env.db, job_id=env.job.id, entity="product", token=env.name, dim_id=env.old) == 1
    record_steward_audit_sync(
        {"display_name": "Planner One", "tenant_id": env.job.tenant_id}, action="map", importer="cpor",
        entity_type="product", entity_token=env.name, import_job_id=env.job.id, target_dim="product",
        target_id=env.old, db=env.db,
    )
    _case(env)
    group = _one(env)
    assert group["product_id"] == env.old
    assert "What was received points to another version: This distributor received" in group["reason"]
    env.db.refresh(done)
    assert done.resolved_product_id == env.old


def test_what_a_person_took_off_the_row_is_not_put_first_again(env):  # noqa: F811
    _bought(env, env.old, D(2025, 9, 22), 300)
    _received(env, env.new, D(2025, 5, 20), D(2025, 6, 12))
    _case(env, flags_json={product_versions.UNDONE_KEY: {"batch": "b", "product_id": env.new}})
    assert _one(env)["product_id"] == env.old


def test_rows_of_one_name_with_different_receipts_are_two_groups(env):  # noqa: F811
    first, second = env.distributor, _distributor(env)
    _received(env, env.old, D(2025, 5, 20), D(2025, 6, 12), distributor=first)
    _received(env, env.new, D(2025, 7, 20), D(2025, 8, 12), distributor=second)
    a = _case(env, resolved_distributor_id=first)
    b = _case(env, resolved_distributor_id=second)
    c = _case(env, resolved_distributor_id=second)
    groups = {g["product_id"]: g["line_ids"] for g in _groups(env)}
    assert groups == {env.old: [a.id], env.new: sorted([b.id, c.id])}


def test_both_received_the_one_on_its_way_at_the_start(env):  # noqa: F811
    _received(env, env.old, D(2025, 1, 10), D(2025, 2, 10))
    _received(env, env.new, D(2025, 9, 20), D(2025, 10, 12))
    _case(env)
    group = _one(env)
    assert group["product_id"] == env.new
    assert group["reason"].startswith("This distributor received this version in October 2025. It received others too, but")


def test_first_sent_after_the_promotion_is_no_suggestion(env):  # noqa: F811
    _received(env, env.new, END + timedelta(days=5), END + timedelta(days=30))
    _case(env)
    assert (_one(env)["level"], _one(env)["product_id"]) == ("low", None)


def test_an_expected_arrival_is_not_called_received(env):  # noqa: F811
    _received(env, env.new, D(2025, 5, 20)).est_pod_date = D(2025, 6, 12)
    env.db.flush()
    _case(env)
    assert _one(env)["reason"].startswith("This distributor was sent this version in May 2025, and none of the others.")


def test_the_saved_evidence_is_about_the_product_it_names(env):  # noqa: F811
    _bought(env, env.old, D(2025, 9, 22), 300)
    _received(env, env.new, D(2025, 5, 20), D(2025, 6, 12))
    row = _case(env)
    kept = _decision(env, row).to_json()
    assert (kept["product_id"], kept["source"], kept["share"]) == (env.new, "received", 0.0)
    other = product_versions._prefer(_decision(env, row), env.old, "Chosen before.").to_json()
    assert (other["product_id"], other["source"], other["share"]) == (env.old, "earlier", 1.0)


def _decision(env, row):  # noqa: F811
    history = HistoryStore()
    history.check(env.db)
    return product_versions.decisions_for_names(env.db, env.job, [env.name], history, history.known_catalogue())[1][row.id]


def test_an_old_answer_is_refused_when_a_row_got_another_suggestion(env, monkeypatch):  # noqa: F811
    from app.api.v1.endpoints import cpor_historical_import as api
    from fastapi import HTTPException
    from sqlalchemy.orm import Session

    connection = env.db.connection()
    monkeypatch.setattr(api, "SessionLocal", lambda: Session(bind=connection, join_transaction_mode="create_savepoint"))
    user = {"id": "u1", "email": None, "display_name": "Planner One", "tenant_id": env.job.tenant_id}
    other = _distributor(env)
    _received(env, env.new, D(2025, 5, 20), D(2025, 6, 12))
    _received(env, env.old, D(2025, 5, 20), D(2025, 6, 12), distributor=other)
    a, b = _case(env), _case(env, resolved_distributor_id=other)

    def confirm(*rows):
        return api.historical_choose_versions(env.job.id, api.VersionChoicesBody(confirm=True, choices=[
            {"token": env.name, "product_id": env.new, "line_ids": [r.id for r in rows]}]), user)

    with pytest.raises(HTTPException) as refused:
        confirm(a, b)
    assert refused.value.status_code == 409 and "The suggestions changed" in refused.value.detail
    env.db.expire_all()
    assert (a.resolved_product_id, b.resolved_product_id) == (None, None)
    # A row whose suggestion is gone does not take the old one either.
    c = _case(env, resolved_distributor_id=_distributor(env))
    assert _decision(env, c).level == "low"
    with pytest.raises(HTTPException):
        confirm(a, c)
    assert confirm(a) == {"updated": 1}


@pytest.mark.parametrize("missing", ["resolved_distributor_id", "window_start"])
def test_without_a_distributor_or_a_date_nothing_is_said_about_receipts(env, missing):  # noqa: F811
    _received(env, env.new, D(2025, 5, 20), D(2025, 6, 12))
    _case(env, **{missing: None})
    assert "This distributor" not in _one(env)["reason"]


def test_receipts_are_read_once_and_again_when_shipments_change(env, monkeypatch):  # noqa: F811
    version, reads = SimpleNamespace(now=(("a", 1),)), []
    monkeypatch.setattr(history_store, "history_version", lambda db: version.now)
    real = ReceivedProducts.read_now
    monkeypatch.setattr(ReceivedProducts, "read_now", lambda self: reads.append(1) or real(self))
    store = HistoryStore()

    def suggested():
        store.check(env.db)
        [name] = [c for c in list_unresolved_candidates(env.db, job_id=env.job.id, history=store)["product"]
                  if c["token"] == env.name]
        return [(g["level"], g["product_id"]) for g in name["version_groups"]]

    _case(env)
    assert suggested() == suggested() == [("low", None)] and len(reads) == 1
    _received(env, env.new, D(2025, 5, 20), D(2025, 6, 12))
    version.now = (("a", 2),)
    assert suggested() == [("medium", env.new)] and len(reads) == 2
    # A new distributor needs no new reading; one that got another name does.
    _distributor(env)
    assert suggested() == [("medium", env.new)] and len(reads) == 2
    env.db.get(DimDistributor, env.distributor).name = f"Renamed {uuid4().hex}"
    env.db.flush()
    assert suggested() == [("medium", env.new)] and len(reads) == 3
