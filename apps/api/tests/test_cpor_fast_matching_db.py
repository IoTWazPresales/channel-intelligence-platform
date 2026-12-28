"""The matching screen works its candidates out once per refresh, reuses what did not change, and
never applies from an old list (BACKLOG-307).

cip_test only, and every test rolls back.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from app.api.v1.endpoints import cpor_historical_import as api
from app.core.security import Role
from app.models.dimensions import DimCustomer
from app.services.cpor.historical_import import history_store, job_view, resolution_plan
from app.services.cpor.historical_import.resolution_plan_apply_sync import (
    run_cpor_historical_resolution_plan_apply_orchestrator as run_apply,
)
from app.services.cpor.historical_import.token_surrogate import get_or_create_token_surrogate
from fastapi import HTTPException
from sqlalchemy.orm import sessionmaker

from tests.test_cpor_product_versions_db import _case, _sold, env  # noqa: F401

SOLD_DAY = date(2025, 9, 1)


@pytest.fixture
def screen(env, monkeypatch):  # noqa: F811
    """The endpoints on the test's own transaction, with a count of what each refresh reads."""
    env.db.commit()  # to its savepoint, so other sessions on the connection see it
    make = sessionmaker(bind=env.db.connection(), join_transaction_mode="create_savepoint")
    monkeypatch.setattr(api, "SessionLocal", make)
    # A transaction that wrote history itself may not reuse any, and this whole test is one.
    source = SimpleNamespace(version=1)
    monkeypatch.setattr(history_store, "history_version", lambda db: (source.version,))
    calls = {"candidates": 0, "evidence": 0, "support": 0}

    def counted(module, name, key):
        real = getattr(module, name)

        def call(*args, **kw):
            calls[key] += 1
            return real(*args, **kw)

        monkeypatch.setattr(module, name, call)

    counted(job_view, "list_unresolved_candidates", "candidates")
    counted(resolution_plan, "list_unresolved_candidates", "candidates")
    counted(history_store, "load_version_evidence", "evidence")
    counted(history_store, "load_support_history", "support")
    job_view.clear_job_views()
    history_store.clear_shared_history()
    user = {
        "id": 1, "email": None, "display_name": "Steward One", "tenant_id": env.job.tenant_id, "role": Role.STEWARD,
    }

    def summary():
        env.db.commit()
        return api.historical_job_summary(env.job.id, user)

    def map_token(entity, token, dim_id):
        env.db.commit()
        body = api.MapTokenBody(entity=entity, token=token, dim_id=dim_id)
        return api.historical_map_token(env.job.id, body, user)["updated"]

    yield SimpleNamespace(
        env=env, user=user, calls=calls, source=source, summary=summary, map=map_token, make=make, job=env.job.id
    )
    job_view.clear_job_views()
    history_store.clear_shared_history()


def _similar_name(env):  # noqa: F811
    """A name close to a product's, so the screen also needs the history shown next to suggestions."""
    _case(env, sales_model_token=f"{env.name}7Q")


def _plain(result):
    return json.loads(json.dumps(result, default=str, sort_keys=True))


def _from_nothing(screen):
    """The same summary with everything read again."""
    job_view.clear_job_views()
    history_store.clear_shared_history()
    return _plain(screen.summary())


def _refused(call, *args):
    with pytest.raises(HTTPException) as refused:
        call(*args)
    assert refused.value.status_code == 409
    return refused.value.detail


def _create(screen, name):
    screen.env.db.commit()
    with screen.make() as db:
        cid = get_or_create_token_surrogate(db, job_id=screen.job, entity="customer", token=name)
        db.commit()
    body = api.CporBulkStewardBody(action="create_provisional_customer", candidate_ids=[cid])
    return api.historical_steward_bulk_apply(screen.job, body, screen.user)


def _ready_body(summary, **over):
    ready = [r for r in summary["plan"]["rows"] if r["ready"]]
    return {
        "candidate_ids": [r["candidate_id"] for r in ready],
        "expected_targets": {str(r["candidate_id"]): r["suggested_target_id"] for r in ready},
        "revision": summary["revision"],
        **over,
    }


# --------------------------------------------------------------------------- once per refresh


def test_one_refresh_works_the_candidates_out_once(screen):
    """Fails if suggestions, totals or a page of the list start a second full computation."""
    env = screen.env
    _sold(env, env.new, SOLD_DAY, 100)
    _case(env)
    _case(env, resolved_customer_id=None, customer_token="Shop A")
    _similar_name(env)
    result = screen.summary()
    assert screen.calls == {"candidates": 1, "evidence": 1, "support": 1}

    # Suggestions and totals are in it, and they agree.
    ready = [r for r in result["plan"]["rows"] if r["ready"]]
    assert [(r["token"], r["suggested_target_id"]) for r in ready] == [(env.name, env.new)]
    assert result["version_levels"]["high"]["rows"] == ready[0]["row_count"]
    assert result["unresolved_counts"] == {"product": 2, "customer": 1, "distributor": 0}
    assert result["plan"]["summary"]["total"] == 3

    # The pages of a long list come from the same computation.
    page = api.historical_candidates(screen.job, "customer", None, 0, 100, result["revision"], screen.user)
    assert [c["token"] for c in page["items"]] == ["Shop A"]
    assert screen.calls["candidates"] == 1


def test_a_refresh_after_a_mapping_reads_no_history_again(screen):
    env = screen.env
    _sold(env, env.new, SOLD_DAY, 100)
    _case(env)
    _case(env, resolved_customer_id=None, customer_token="Shop A")
    _similar_name(env)
    before = screen.summary()
    assert before["version_levels"]["medium"]["rows"] + before["version_levels"]["low"]["rows"] == 1
    assert screen.map("customer", "Shop A", env.customer) == 1
    after = screen.summary()
    # The other rows follow the customer at once, from history that was already read.
    assert after["version_levels"]["high"]["rows"] == 2
    assert screen.calls == {"candidates": 2, "evidence": 1, "support": 1}
    assert after["revision"] != before["revision"]
    assert _plain(after) == _from_nothing(screen)


def test_history_that_changed_is_read_again(screen):
    env = screen.env
    _case(env)
    assert screen.summary()["version_levels"]["low"]["rows"] == 1
    _sold(env, env.new, SOLD_DAY, 100)
    screen.source.version += 1  # what PostgreSQL's counters say after an import
    assert screen.summary()["version_levels"]["high"]["rows"] == 1
    assert screen.calls["evidence"] == 2


def test_a_transaction_that_wrote_history_never_reuses_it(env):  # noqa: F811
    with sessionmaker()(bind=env.db.connection()) as fresh:
        _sold(env, env.new, SOLD_DAY, 1)
        assert history_store.history_version(fresh) is None


def test_only_changed_rows_are_read_again(screen):
    env = screen.env
    rows = [_case(env, customer_token=f"Shop {i}", resolved_customer_id=None) for i in range(5)]
    env.db.commit()
    state = job_view._JobState()
    with screen.make() as db:
        first, revision = state.staged(db, screen.job)
    screen.map("customer", "Shop 3", env.customer)
    with screen.make() as db:
        second, changed = state.staged(db, screen.job)
    by_id = {r.id: r for r in first}
    assert [r.id for r in second if by_id[r.id] is not r] == [rows[3].id]
    assert changed != revision
    assert next(r for r in second if r.id == rows[3].id).resolved_customer_id == env.customer


def test_requests_that_wait_for_each_other_share_one_computation(monkeypatch):
    """Two browser tabs: everyone who came in while one was running gets the next one, together."""
    started, release, made = threading.Event(), threading.Event(), []

    def compute(db, job, state):
        made.append(len(made))
        started.set()
        release.wait(10)
        return SimpleNamespace(revision=str(len(made)))

    monkeypatch.setattr(job_view, "_compute", compute)
    job_view.clear_job_views()
    got = []
    threads = [
        threading.Thread(target=lambda: got.append(job_view.load_job_view(None, SimpleNamespace(id=-1)).revision))
        for _ in range(5)
    ]
    try:
        threads[0].start()
        assert started.wait(10)
        for t in threads[1:]:
            t.start()
        state = job_view._jobs.get((-1, history_store.read_scope()))
        deadline = time.monotonic() + 10
        while state.begin() < 5 and time.monotonic() < deadline:
            time.sleep(0.01)
        release.set()
        for t in threads:
            t.join(10)
    finally:
        release.set()
        job_view.clear_job_views()
    # The four that came later may not get the first result: it started before their save.
    assert sorted(got) == ["1", "2", "2", "2", "2"]


# --------------------------------------------------------------------------- quick work


def test_ten_quick_mappings_in_a_row(screen):
    env = screen.env
    for week in range(3):
        _sold(env, env.new, SOLD_DAY + timedelta(weeks=week), 50)
        _sold(env, env.old, SOLD_DAY + timedelta(weeks=week), 50, customer=env.other)
    for i in range(12):
        _case(env, resolved_customer_id=None, customer_token=f"Shop {i}")
    _similar_name(env)
    screen.summary()
    for i in range(10):
        assert screen.map("customer", f"Shop {i}", env.customer if i % 2 else env.other) == 1
    assert screen.calls["candidates"] == 1  # a save starts no computation
    after = screen.summary()
    assert screen.calls == {"candidates": 2, "evidence": 1, "support": 1}
    assert after["unresolved_counts"]["customer"] == 2
    assert after["version_levels"]["high"]["rows"] == 10
    targets = {r["suggested_target_id"] for r in after["plan"]["rows"] if r["ready"]}
    assert targets == {env.old, env.new}
    assert _plain(after) == _from_nothing(screen)


def test_a_mapping_during_a_refresh_makes_that_result_old(screen, monkeypatch):
    env = screen.env
    _sold(env, env.new, SOLD_DAY, 100)
    _case(env)
    _case(env, resolved_customer_id=None, customer_token="Shop A")
    real = job_view.check_cases

    def save_meanwhile(db, *args, **kw):
        monkeypatch.setattr(job_view, "check_cases", real)
        line = job_view._Line.__table__
        db.execute(line.update().where(
            line.c.customer_token == "Shop A", line.c.import_job_id == screen.job
        ).values(resolved_customer_id=env.customer))
        db.commit()
        return real(db, *args, **kw)

    monkeypatch.setattr(job_view, "check_cases", save_meanwhile)
    during = screen.summary()
    assert during["unresolved_counts"]["customer"] == 1  # worked out from the rows before the save
    body = api.ResolutionPlanApplyBody(**_ready_body(during))
    assert _refused(api.historical_resolution_plan_apply_async, screen.job, body, screen.user)["error"] == "list_changed"
    after = screen.summary()
    assert after["unresolved_counts"]["customer"] == 0
    assert after["version_levels"]["high"]["rows"] == 2


def test_a_new_customer_whose_sales_make_other_rows_high(screen):
    env = screen.env
    name = f"New Shop {env.name}"
    _case(env, resolved_customer_id=None, customer_token=name)
    _case(env, date(2025, 10, 13), date(2025, 11, 9), resolved_customer_id=None, customer_token=name)
    assert screen.summary()["version_levels"]["high"]["rows"] == 0
    [made] = _create(screen, name)["results"]
    assert (made["outcome"], made["row_count"]) == ("created", 2)
    created = env.db.query(DimCustomer).filter_by(name=name).one()
    after = screen.summary()
    assert after["unresolved_counts"]["customer"] == 0
    _sold(env, env.new, SOLD_DAY, 100, customer=created.id)
    screen.source.version += 1
    after = screen.summary()
    assert after["version_levels"]["high"]["rows"] == 2
    assert _plain(after) == _from_nothing(screen)


# --------------------------------------------------------------------------- never from an old list


def test_apply_all_ready_from_an_old_list_is_refused(screen, monkeypatch):
    env = screen.env
    _sold(env, env.new, SOLD_DAY, 100)
    row = _case(env)
    _case(env, resolved_customer_id=None, customer_token="Shop A")
    shown = screen.summary()
    sent = []
    from app.services.cpor.historical_import import resolution_plan_enqueue as queue

    monkeypatch.setattr(queue, "enqueue_cpor_resolution_plan_task", lambda **kw: sent.append(kw) or ("t", True))

    def apply(**over):
        body = api.ResolutionPlanApplyBody(**_ready_body(shown, **over))
        return api.historical_resolution_plan_apply_async(screen.job, body, screen.user)

    assert _refused(lambda: apply(revision=None))["error"] == "list_revision_required"
    screen.map("customer", "Shop A", env.customer)  # the other tab
    refused = _refused(apply)
    assert refused["error"] == "list_changed" and "changed since it was shown" in refused["message"]
    assert sent == []

    # The worker checks as well: a save can come between the click and its turn.
    with screen.make() as db:
        assert run_apply(db, screen.job, _ready_body(shown))["list_changed"] is True
    env.db.expire_all()
    assert row.resolved_product_id is None

    shown = screen.summary()
    assert apply()["task_id"] == "t"
    with screen.make() as db:
        result = run_apply(db, screen.job, _ready_body(shown))
    assert (result["applied"], result["failed"]) == (1, 0)
    env.db.expire_all()
    assert row.resolved_product_id == env.new


def test_the_worker_refuses_when_a_row_changes_while_it_reads(screen, monkeypatch):
    env = screen.env
    _sold(env, env.new, SOLD_DAY, 100)
    row = _case(env)
    _case(env, resolved_customer_id=None, customer_token="Shop A")
    shown = screen.summary()
    from app.services.cpor.historical_import import resolution_plan_apply_sync as worker

    real = worker.build_cpor_historical_resolution_plan_sync

    def slow(*args, **kw):
        plan = real(*args, **kw)
        env.db.commit()
        env.db.execute(job_view._Line.__table__.update().where(
            job_view._Line.customer_token == "Shop A", job_view._Line.import_job_id == screen.job
        ).values(resolved_customer_id=env.other))
        return plan

    monkeypatch.setattr(worker, "build_cpor_historical_resolution_plan_sync", slow)
    result = run_apply(env.db, screen.job, _ready_body(shown))
    assert result["list_changed"] is True and result["applied"] == 0
    assert row.resolved_product_id is None


def test_medium_confirm_and_apply_cases_from_an_old_list_are_refused(screen, monkeypatch):
    env = screen.env
    _sold(env, env.new, date(2025, 5, 5), 40)
    row = _case(env)
    _case(env, resolved_customer_id=None, customer_token="Shop A")
    shown = screen.summary()
    medium = [g for g in shown["medium_versions"] if row.id in g["line_ids"]]
    assert medium

    def confirm(revision):
        env.db.commit()
        body = api.VersionChoicesBody(
            choices=[{"token": g["token"], "product_id": g["product_id"], "line_ids": g["line_ids"]} for g in medium],
            confirm=True, revision=revision,
        )
        return api.historical_choose_versions(screen.job, body, screen.user)

    started = []
    monkeypatch.setattr(api, "_dispatch_cpor_historical_apply", lambda j: (started.append(j) or True, None))

    def apply_cases(revision):
        env.db.commit()
        return api.historical_apply(screen.job, api.ApplyBody(confirm=True, revision=revision), screen.user)

    screen.map("customer", "Shop A", env.other)
    assert _refused(confirm, shown["revision"])["error"] == "list_changed"
    assert _refused(apply_cases, shown["revision"])["error"] == "list_changed"
    assert _refused(apply_cases, None)["error"] == "list_revision_required"
    env.db.expire_all()
    assert row.resolved_product_id is None and started == []
    assert env.job.status == "completed"  # the refused apply left the job free

    assert confirm(screen.summary()["revision"])["updated"] >= 1
    assert apply_cases(screen.summary()["revision"])["async"] is True
    assert started == [screen.job]
    # While it runs, nothing is mapped under it.
    with pytest.raises(HTTPException) as busy:
        screen.map("customer", "Shop A", env.customer)
    assert busy.value.status_code == 409


# --------------------------------------------------------------------------- creating while refreshing


def test_a_running_plan_does_not_refuse_a_new_customer_but_an_apply_does(screen, monkeypatch):
    from app.services.imports import background_tasks

    env = screen.env
    monkeypatch.setattr(background_tasks, "read_celery_with_timeout", lambda *a, **kw: ("STARTED", None))
    names = [f"New {i} {env.name}" for i in (1, 2)]
    for name in names:
        _case(env, resolved_customer_id=None, customer_token=name)
    env.db.commit()

    api._write_cpor_resolution_plan_slot(screen.job, "t1", async_poll=True, label=api.PLAN_COMPUTE_LABEL)
    assert _create(screen, names[0])["applied"] == 1
    api._write_cpor_resolution_plan_slot(screen.job, "t2", async_poll=True, label=api.PLAN_APPLY_LABEL)
    assert _refused(_create, screen, names[1])["error"] == "cpor_resolution_plan_busy"
