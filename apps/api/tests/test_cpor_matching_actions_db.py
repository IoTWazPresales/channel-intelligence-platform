"""The CPOR matching actions, for one name and for many: map, create, ignore and bring back
(BACKLOG-307). A name that cannot be done is skipped with its reason and the others go through.

cip_test only, and every test rolls back.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.api.v1.endpoints import cpor_historical_import as api
from app.core.security import Role
from app.models.cpor_historical import ImportCporHistoricalStagingLine as Staged
from app.models.dimensions import DimCustomer, DimDistributor
from app.models.import_distributor_si import CustomerSourceTokenAlias, DistributorSourceTokenAlias
from app.models.steward_audit import StewardAuditEvent
from app.services.cpor.historical_import import staging
from app.services.cpor.historical_import.bulk_steward import CporBulkStewardBody
from app.services.cpor.historical_import.ignored_names import ignored_entities
from app.services.cpor.historical_import.token_surrogate import get_or_create_token_surrogate
from fastapi import HTTPException
from sqlalchemy import func, select

from tests.test_cpor_fast_matching_db import _refused, screen  # noqa: F401
from tests.test_cpor_historical_apply_rules_db import _apply, _events, _lines
from tests.test_cpor_historical_apply_rules_db import _row as _file_row
from tests.test_cpor_historical_apply_rules_db import env as rules_env  # noqa: F401
from tests.test_cpor_product_versions_db import _case, env  # noqa: F401

FIELD = {"product": "sales_model_token", "customer": "customer_token", "distributor": "distributor_token"}


@pytest.fixture
def act(screen):  # noqa: F811
    """The two endpoints, by name instead of by id."""
    env = screen.env  # noqa: F811

    def ids(entity, tokens):
        found = [get_or_create_token_surrogate(env.db, job_id=screen.job, entity=entity, token=t) for t in tokens]
        env.db.commit()
        return found

    def body(action, entity, tokens, **over):
        named = over.pop("by_name", {})
        by_id = dict(zip(tokens, ids(entity, tokens), strict=True))
        for key, values in named.items():
            over[key] = {by_id[t]: v for t, v in values.items()}
        return CporBulkStewardBody(action=action, candidate_ids=list(by_id.values()), **over)

    def answer(out):
        env.db.expire_all()
        return SimpleNamespace(**out, by={r["token"]: r for r in out["results"]})

    def preview(*args, **over):
        return answer(api.historical_steward_bulk_preview(screen.job, body(*args, **over), screen.user))

    def apply(*args, user=None, **over):
        return answer(api.historical_steward_bulk_apply(screen.job, body(*args, **over), user or screen.user))

    return SimpleNamespace(screen=screen, env=env, preview=preview, apply=apply, ids=ids)


def _open(act, entity):
    return act.screen.summary()["unresolved_counts"][entity]


def _named(act, entity, *names, **over):
    """One open row per name."""
    return [_case(act.env, **{FIELD[entity]: n, f"resolved_{entity}_id": None}, **over) for n in names]


def _tag(act, label):
    return f"{label} {act.env.name}"


def _record(act, entity, name, **over):
    model = DimCustomer if entity == "customer" else DimDistributor
    row = model(name=name, code=uuid4().hex[:30], tenant_id=act.env.job.tenant_id, **over)
    act.env.db.add(row)
    act.env.db.flush()
    return row


# --------------------------------------------------------------------------- map to existing


@pytest.mark.parametrize("many", [False, True])
@pytest.mark.parametrize("entity", ["product", "customer", "distributor"])
def test_map_to_existing(act, entity, many):
    names = [_tag(act, "A"), _tag(act, "B"), _tag(act, "C")][: 3 if many else 1]
    rows = _named(act, entity, *names)
    action, field = {
        "product": ("resolve_product", "product_id"),
        "customer": ("map_customer", "customer_id"),
        "distributor": ("map_distributor", "distributor_id"),
    }[entity]
    target = {"product": act.env.new, "customer": act.env.customer, "distributor": act.env.distributor}[entity]
    shown = act.preview(action, entity, names, **{field: target})
    assert shown.totals["ok_count"] == len(names)
    assert all(getattr(r, f"resolved_{entity}_id") is None for r in rows)
    done = act.apply(action, entity, names, **{field: target})
    assert (done.applied, done.failed) == (len(names), 0)
    assert {getattr(r, f"resolved_{entity}_id") for r in rows} == {target}
    assert {r["outcome"] for r in done.results} == {"mapped"}


def test_a_mapped_name_can_be_remembered_for_customers_and_distributors(act):
    for entity, model in (("customer", CustomerSourceTokenAlias), ("distributor", DistributorSourceTokenAlias)):
        name = _tag(act, entity)
        _named(act, entity, name)
        target = getattr(act.env, entity)
        act.apply(f"map_{entity}", entity, [name], **{f"{entity}_id": target}, remember_name=True)
        alias = act.env.db.scalar(select(model).where(model.raw_token == name))
        assert getattr(alias, f"{entity}_id") == target and alias.source_definition_id == act.env.job.source_id


def test_a_target_that_is_not_there_is_refused(act):
    _named(act, "customer", _tag(act, "A"))
    with pytest.raises(HTTPException) as refused:
        act.apply("map_customer", "customer", [_tag(act, "A")], customer_id=2_000_000_000)
    assert refused.value.status_code == 404


# --------------------------------------------------------------------------- create


@pytest.mark.parametrize("many", [False, True])
@pytest.mark.parametrize("entity", ["customer", "distributor"])
def test_create_provisional(act, entity, many):
    names = [_tag(act, "New A"), _tag(act, "New B")][: 2 if many else 1]
    rows = _named(act, entity, *names, *names)
    shown = act.preview(f"create_provisional_{entity}", entity, names)
    model = DimCustomer if entity == "customer" else DimDistributor
    assert shown.totals["ok_count"] == len(names)
    assert act.env.db.scalar(select(func.count()).select_from(model).where(model.name.in_(names))) == 0
    done = act.apply(f"create_provisional_{entity}", entity, names)
    assert done.applied == len(names)
    made = {r.name: r for r in act.env.db.scalars(select(model).where(model.name.in_(names)))}
    assert set(made) == set(names)
    prefix = "TMP-CUST-" if entity == "customer" else "TMP-DIST-"
    assert all(r.code.startswith(prefix) and r.tenant_id == act.env.job.tenant_id for r in made.values())
    assert all(getattr(r, f"resolved_{entity}_id") == made[getattr(r, FIELD[entity])].id for r in rows)
    events = act.env.db.scalars(
        select(StewardAuditEvent.entity_token).where(
            StewardAuditEvent.import_job_id == act.screen.job,
            StewardAuditEvent.action == f"create_provisional_{entity}",
        )
    )
    assert sorted(events) == sorted(names)
    # The name is approved for this source, so the next file matches by itself.
    assert _open(act, entity) == 0


def test_a_new_customer_keeps_what_the_person_filled_in(act):
    name = _tag(act, "shop 12")
    _named(act, "customer", name)
    act.apply(
        "create_provisional_customer", "customer", [name], partner_tier="tier_1",
        provisional_notes_summary="Asked the distributor", preferred_distributor_id=act.env.distributor,
        by_name={"display_names": {name: _tag(act, "Shop Twelve")}},
    )
    made = act.env.db.scalar(select(DimCustomer).where(DimCustomer.name == _tag(act, "Shop Twelve")))
    assert (made.partner_tier, made.customer_status) == ("tier_1", "unverified")
    assert made.preferred_distributor_id == act.env.distributor and "Asked the distributor" in made.notes_summary


@pytest.mark.parametrize("entity", ["customer", "distributor"])
def test_a_mixed_batch_skips_with_a_reason_and_does_the_rest(act, entity):
    good, there, twin = _tag(act, "Good"), _tag(act, "There"), _tag(act, "GOOD")
    known = _record(act, entity, there)
    rows = _named(act, entity, good, there, "unknown", twin)
    names = [good, there, "unknown", twin]
    action = f"create_provisional_{entity}"
    shown = act.preview(action, entity, names)
    assert {t: r["ok"] for t, r in shown.by.items()} == {good: True, there: False, "unknown": False, twin: False}
    assert shown.by[there]["existing"]["id"] == known.id and "already exists" in shown.by[there]["detail"]

    done = act.apply(action, entity, names)
    assert (done.applied, done.failed) == (1, 3)
    made, untouched = rows[0], rows[1:]
    assert getattr(made, f"resolved_{entity}_id") and all(
        getattr(r, f"resolved_{entity}_id") is None for r in untouched
    )
    assert done.by["unknown"]["skip_reason"] == (
        "invalid_name" if entity == "customer" else "suspicious_token_requires_confirm"
    )
    # The spelling twin can now be mapped to the one this batch made.
    new_id = getattr(made, f"resolved_{entity}_id")
    assert done.by[twin]["existing"]["id"] == new_id

    again = act.apply(
        action, entity, [there, twin], by_name={"map_existing": {there: known.id, twin: new_id}}
    )
    assert [r["outcome"] for r in again.results] == ["mapped", "mapped"]
    assert getattr(rows[1], f"resolved_{entity}_id") == known.id
    assert getattr(rows[3], f"resolved_{entity}_id") == new_id


def test_map_to_existing_only_takes_the_record_that_was_shown(act):
    there = _tag(act, "There")
    known = _record(act, "distributor", there)
    [row] = _named(act, "distributor", there)
    done = act.apply(
        "create_provisional_distributor", "distributor", [there],
        by_name={"map_existing": {there: act.env.distributor}},
    )
    assert done.failed == 1 and row.resolved_distributor_id is None and known.id


def test_a_merged_record_points_to_the_one_that_replaced_it(act):
    kept = _record(act, "distributor", _tag(act, "Kept"))
    _record(act, "distributor", _tag(act, "Old"), merged_into_distributor_id=kept.id, distributor_status="merged")
    _named(act, "distributor", _tag(act, "Old"))
    shown = act.preview("create_provisional_distributor", "distributor", [_tag(act, "Old")])
    assert shown.results[0]["existing"]["id"] == kept.id


def test_a_distributor_name_with_an_approved_match_is_not_made_twice(act):
    name = _tag(act, "Alias")
    _named(act, "distributor", name)
    act.env.db.add(DistributorSourceTokenAlias(
        tenant_id=act.env.job.tenant_id, distributor_id=act.env.distributor, raw_token=name,
        normalized_token=name.lower(), source_definition_id=act.env.job.source_id, status="approved",
    ))
    act.env.db.flush()
    done = act.apply("create_provisional_distributor", "distributor", [name])
    assert done.results[0]["skip_reason"] == "already_exists"
    assert done.results[0]["existing"]["id"] == act.env.distributor


def test_a_placeholder_distributor_needs_the_tick_and_is_never_remembered(act):
    [row] = _named(act, "distributor", "TBD")
    args = ("create_provisional_distributor", "distributor", ["TBD"])
    assert act.apply(*args).failed == 1
    done = act.apply(*args, confirm_for_suspicious_distributor_token=True)
    assert done.applied == 1 and row.resolved_distributor_id
    alias = DistributorSourceTokenAlias
    assert act.env.db.scalar(
        select(func.count()).select_from(alias).where(alias.distributor_id == row.resolved_distributor_id)
    ) == 0


def test_a_distributor_code_is_for_one_and_must_be_new(act):
    names = [_tag(act, "A"), _tag(act, "B")]
    _named(act, "distributor", *names)
    code = uuid4().hex[:20]
    args = ("create_provisional_distributor", "distributor")
    assert {r["skip_reason"] for r in act.apply(*args, names, provisional_distributor_code=code).results} == {"code_for_one"}
    assert act.apply(*args, names[:1], provisional_distributor_code=code).applied == 1
    assert act.apply(*args, names[1:], provisional_distributor_code=code).results[0]["skip_reason"] == "code_taken"


def test_a_planner_matches_and_ignores_but_makes_no_records(act):
    planner = {**act.screen.user, "role": Role.PLANNER}
    name = _tag(act, "A")
    _named(act, "distributor", name)
    with pytest.raises(HTTPException) as refused:
        act.apply("create_provisional_distributor", "distributor", [name], user=planner)
    assert refused.value.status_code == 403
    assert act.apply("ignore", "distributor", [name], user=planner).applied == 1


# --------------------------------------------------------------------------- ignore and bring back


@pytest.mark.parametrize("many", [False, True])
@pytest.mark.parametrize("entity", ["product", "customer", "distributor"])
def test_ignore_then_bring_back(act, entity, many):
    names = [_tag(act, "A"), _tag(act, "B")][: 2 if many else 1]
    rows = _named(act, entity, *names)
    _named(act, entity, _tag(act, "Stays"))
    before = act.screen.summary()
    done = act.apply("ignore", entity, names, notes="Not ours")
    assert done.applied == len(names)
    assert all(r.skip_apply and ignored_entities(r.flags_json)[entity]["notes"] == "Not ours" for r in rows)
    after = act.screen.summary()
    assert after["unresolved_counts"][entity] == before["unresolved_counts"][entity] - len(names)
    listed = after["ignored"]["names"]
    assert {(n["entity"], n["token"], n["by"], n["notes"]) for n in listed} == {
        (entity, n, "Steward One", "Not ours") for n in names
    }
    assert after["revision"] != before["revision"]

    back = act.apply("restore", entity, names[:1])
    assert back.applied == 1 and back.results[0]["outcome"] == "restored"
    assert not rows[0].skip_apply and "steward_ignored" not in rows[0].flags_json
    left = act.screen.summary()
    assert [n["token"] for n in left["ignored"]["names"]] == names[1:]
    act.apply("restore", entity, names[1:] or names)
    assert act.screen.summary()["unresolved_counts"] == before["unresolved_counts"]


def test_the_preview_says_what_is_left_out_and_which_cases_do_not_load(act):
    bad = _tag(act, "Bad")
    figures = {"estimate_qty": 10, "result_qty": 4, "ttl_support": 100, "ttl_support_usd": 5}
    whole = _named(act, "product", bad, case_code="WHOLE" + act.env.name, **figures)
    _named(act, "product", bad, case_code="PART" + act.env.name, **figures)
    _case(act.env, case_code="PART" + act.env.name, resolved_product_id=act.env.new, **figures)
    effect = act.preview("ignore", "product", [bad]).totals["effect"]
    assert (effect["rows"], effect["cases"], effect["planned_units"], effect["sold_units"]) == (2, 2, 20, 8)
    assert (effect["support"], effect["support_usd"]) == (200, 10)
    assert effect["cases_whole"] == ["WHOLE" + act.env.name] and effect["cases_partly"] == ["PART" + act.env.name]
    assert not whole[0].skip_apply
    act.apply("ignore", "product", [bad])
    assert act.preview("restore", "product", [bad]).totals["effect"]["cases_whole"] == effect["cases_whole"]


def test_bring_back_never_loads_what_the_file_or_another_name_leaves_out(act):
    product, customer = _tag(act, "P"), _tag(act, "C")
    both = _case(act.env, sales_model_token=product, resolved_product_id=None, customer_token=customer,
                 resolved_customer_id=None)
    by_file = _case(act.env, sales_model_token=product, resolved_product_id=None, skip_apply=True,
                    flags_json={"flags": ["under_discussion_skipped"]})
    act.apply("ignore", "product", [product])
    assert set(by_file.flags_json) == {"flags"}
    # The customer has no row left to load, but it is on a row that comes back with the product.
    act.env.db.execute(Staged.__table__.update().where(Staged.id == both.id).values(skip_apply=False))
    act.apply("ignore", "customer", [customer])
    effect = act.preview("restore", "product", [product]).totals["effect"]
    assert (effect["rows"], effect["rows_stay_out"], effect["cases_whole"]) == (0, 1, [])
    act.apply("restore", "product", [product])
    assert both.skip_apply and set(ignored_entities(both.flags_json)) == {"customer"}
    act.apply("restore", "customer", [customer])
    assert not both.skip_apply and by_file.skip_apply


def test_an_ignore_from_before_can_be_brought_back(act):
    name = _tag(act, "Old")
    row = _case(act.env, sales_model_token=name, resolved_product_id=None, skip_apply=True, flags_json={
        "flags": ["no_result"], "steward_ignore_reason_code": "ignore_no_catalogue",
        "diagnostics": ["steward_ignored_line:ignore_no_catalogue"],
    })
    assert [n["token"] for n in act.screen.summary()["ignored"]["names"]] == [name]
    act.apply("restore", "product", [name])
    assert not row.skip_apply and row.flags_json == {"flags": ["no_result"]}


def _from_file_again(row):
    """The row as a new validate reads it: nothing matched, nothing ignored."""
    keep = {c.name: getattr(row, c.name) for c in Staged.__table__.columns}
    for name in ("id", "import_job_id", "created_at", "updated_at"):
        keep.pop(name)
    return {**keep, "resolved_product_id": None, "resolved_customer_id": None, "resolved_distributor_id": None,
            "skip_apply": False, "flags_json": {"flags": []}}


@pytest.mark.parametrize("new_job", [False, True])
@pytest.mark.parametrize("entity", ["product", "customer", "distributor"])
def test_validating_again_keeps_the_ignore(act, entity, new_job):
    from tests.test_cpor_product_versions_db import _job

    env = act.env  # noqa: F811
    name = _tag(act, "Out")
    [row] = _named(act, entity, name)
    act.apply("ignore", entity, [name], notes="Not ours")
    job = _job(env) if new_job else env.job
    parsed = [_from_file_again(row)]
    kept = staging.carry_person_choices(env.db, job, parsed)
    staging.upsert_historical_staging_lines(env.db, job_id=job.id, rows=parsed)
    env.db.expire_all()
    assert kept[f"ignored_{entity}"] == 1
    again = env.db.scalar(select(Staged).where(Staged.source_key == parsed[0]["source_key"]))
    assert again.import_job_id == job.id and again.skip_apply
    assert ignored_entities(again.flags_json)[entity]["notes"] == "Not ours"
    # And a name that was brought back stays back.
    act.screen.job = job.id
    act.apply("restore", entity, [name])
    parsed = [_from_file_again(again)]
    staging.carry_person_choices(env.db, job, parsed)
    assert parsed[0]["skip_apply"] is False


def test_a_row_whose_name_changed_in_the_file_is_not_left_out(act):
    [row] = _named(act, "product", _tag(act, "Out"))
    act.apply("ignore", "product", [_tag(act, "Out")])
    parsed = [{**_from_file_again(row), "sales_model_token": _tag(act, "Another")}]
    staging.carry_person_choices(act.env.db, act.env.job, parsed)
    assert parsed[0]["skip_apply"] is False


# --------------------------------------------------------------------------- the cases


def _ignore_product(env, *tokens):  # noqa: F811
    from app.services.cpor.historical_import.ignored_names import ignore_cpor_tokens

    ignore_cpor_tokens(env.db, job_id=env.job.id, entity="product", tokens=tokens, actor="Steward One")


def _explains_the_file(account):
    parts = [account[g] for g in ("load", "held", "ignored", "file_leaves_out", "no_case_id")]
    for name in account["file"]:
        if name != "cases":  # one case can have rows in two groups
            assert sum(p[name] for p in parts) == pytest.approx(account["file"][name]), name


def test_a_case_with_some_rows_ignored_loads_and_says_so(rules_env):  # noqa: F811
    env = rules_env  # noqa: F811
    _file_row(env, 1)
    _file_row(env, 2, sales_model_token="GONE", resolved_product_id=None, lifecycle_status="draft")
    _file_row(env, 3, skip_apply=True, flags_json={"flags": ["under_discussion_skipped"]}, lifecycle_status="settled")
    _ignore_product(env, "GONE")
    result = _apply(env)
    assert result["applied_cases"] == 1 and result["blocked_cases"] == 0
    [line] = _lines(env)
    assert (float(line.estimate_qty), float(line.ttl_support)) == (10, 1000)
    said = result["review"][env.code]
    assert any("ignored a name: product GONE (1)" in n and "10 planned units" in n for n in said), said
    assert _events(env)[-1].payload_json["review"] == said  # what the case page shows
    assert _events(env)[-1].payload_json["status"]["file"] == "settled"  # the ignored draft has no say
    assert result["ignored"] == {"cases_left_out": [], "cases_partly": {env.code: 1}}
    account = result["file_account"]
    assert [account[g]["rows"] for g in ("load", "ignored", "file_leaves_out", "file")] == [1, 1, 1, 3]
    assert account["load"]["ttl_support"] == result["totals"]["loaded"]["ttl_support"]
    _explains_the_file(account)
    assert _apply(env)["outcomes"]["unchanged"] == 1


def test_a_case_with_all_rows_ignored_does_not_load_and_is_named(rules_env):  # noqa: F811
    env = rules_env  # noqa: F811
    _file_row(env, 1, sales_model_token="GONE", resolved_product_id=None)
    _file_row(env, 2, case_code=env.code + "-B")
    _ignore_product(env, "GONE")
    result = _apply(env)
    assert result["applied_cases"] == 1 and not _lines(env)
    assert result["ignored"] == {"cases_left_out": [env.code], "cases_partly": {}}
    assert result["blocked_detail"] == {}
    _explains_the_file(result["file_account"])


def test_the_screen_accounts_for_the_whole_file(act):
    _named(act, "product", _tag(act, "Held"))
    _named(act, "product", _tag(act, "Out"), case_code="OUT" + act.env.name)
    _case(act.env, resolved_product_id=act.env.new)
    act.apply("ignore", "product", [_tag(act, "Out")])
    shown = act.screen.summary()
    assert [shown["file_account"][g]["rows"] for g in ("load", "held", "ignored", "file")] == [1, 1, 1, 3]
    assert shown["ignored"]["cases_left_out"] == ["OUT" + act.env.name]
    _explains_the_file(shown["file_account"])


# --------------------------------------------------------------------------- two tabs, and speed


@pytest.mark.parametrize("action", ["ignore", "map_customer", "create_provisional_customer"])
def test_two_tabs_do_not_overwrite_each_other(act, action):
    done, still = _tag(act, "Done elsewhere"), _tag(act, "Still open")
    rows = _named(act, "customer", done, still)
    more = {"customer_id": act.env.other} if action == "map_customer" else {}
    act.preview(action, "customer", [done, still], **more)
    act.screen.map("customer", done, act.env.customer)  # the other tab
    out = act.apply(action, "customer", [done, still], **more)
    assert (out.by[done]["ok"], out.by[done]["skip_reason"], out.by[still]["ok"]) == (False, "not_open", True)
    assert rows[0].resolved_customer_id == act.env.customer and not rows[0].skip_apply
    # A map from a list that still shows the ignored name is refused as well.
    if action == "ignore":
        _refused(act.screen.map, "customer", still, act.env.customer)
        assert act.apply("restore", "customer", [still]).applied == 1
        assert act.apply("restore", "customer", [still]).results[0]["skip_reason"] == "not_open"


def test_a_name_whose_rows_changed_since_the_preview_is_skipped(act):
    name = _tag(act, "A")
    _named(act, "distributor", name, name)
    out = act.apply("ignore", "distributor", [name], by_name={"expected_rows": {name: 1}})
    assert out.results[0]["skip_reason"] == "changed"


def test_nothing_is_changed_while_the_job_is_being_applied(act):
    _named(act, "product", _tag(act, "A"))
    act.env.job.status = "running"
    act.env.db.commit()
    for action in ("ignore", "restore"):
        with pytest.raises(HTTPException) as busy:
            act.apply(action, "product", [_tag(act, "A")])
        assert busy.value.status_code == 409


@pytest.mark.parametrize("action", ["create_provisional_customer", "create_provisional_distributor", "ignore"])
def test_a_hundred_names_in_one_batch_take_under_ten_seconds(act, action):
    entity = "distributor" if action.endswith("distributor") else "customer"
    names = [_tag(act, f"Shop {i:03d}") for i in range(100)]
    _named(act, entity, *names)
    act.ids(entity, names)
    began = time.perf_counter()
    assert act.apply(action, entity, names).applied == 100
    took = time.perf_counter() - began
    print(f"{action}: 100 names in {took:.2f} s")
    assert took < 10


def test_a_save_works_nothing_out_again(act):
    _named(act, "customer", _tag(act, "A"), _tag(act, "B"))
    act.screen.summary()
    act.apply("ignore", "customer", [_tag(act, "A")])
    act.apply("create_provisional_customer", "customer", [_tag(act, "B")])
    assert act.screen.calls["candidates"] == 1
