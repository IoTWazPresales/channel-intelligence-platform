"""Shared product names in a few clicks, and setting a person's match back to open (BACKLOG-307).

cip_test only, and every test rolls back.
"""

from __future__ import annotations

import time
from datetime import date
from types import SimpleNamespace

import pytest
from app.api.v1.endpoints import cpor_historical_import as api
from app.core.security import Role
from app.models.cpor import CporCase
from app.models.cpor_historical import ImportCporHistoricalStagingLine as Staged
from app.models.dimensions import DimCustomer, DimProduct
from app.models.import_distributor_si import CustomerSourceTokenAlias, DistributorSourceTokenAlias
from app.models.steward_audit import StewardAuditEvent
from app.services.cpor.historical_import import product_versions, staging
from app.services.cpor.historical_import.matched_names import UndoMatchesBody
from app.services.cpor.historical_import.resolution_plan_apply_sync import (
    run_cpor_historical_resolution_plan_apply_orchestrator as run_apply,
)
from app.services.cpor.historical_import.resolve import resolve_staging_entities
from app.services.cpor.historical_import.token_surrogate import get_or_create_token_surrogate
from fastapi import HTTPException
from sqlalchemy import select

from tests.test_cpor_fast_matching_db import SOLD_DAY, _ready_body, _refused, screen  # noqa: F401
from tests.test_cpor_matching_actions_db import FIELD, _from_file_again, _named, _tag, act  # noqa: F401
from tests.test_cpor_product_versions_db import _case, _job, _sold, env  # noqa: F401

OLD_DAYS = (date(2024, 3, 4), date(2024, 3, 31))  # nothing was sold by then


@pytest.fixture
def match(act):  # noqa: F811
    env, screen = act.env, act.screen  # noqa: F811

    def drawer(token=None):
        env.db.commit()
        return api.historical_product_versions(screen.job, token or env.name, screen.user)

    def choose(product, line_ids, other_rows=0, token=None):
        env.db.commit()
        out = api.historical_choose_versions(
            screen.job,
            api.VersionChoicesBody(confirm=True, choices=[{
                "token": token or env.name, "product_id": product, "line_ids": line_ids, "other_rows": other_rows,
            }]),
            screen.user,
        )["updated"]
        env.db.expire_all()
        return out

    def names(**want):
        # The screen lists a name before anyone can match it, and gives it its id then.
        for row in env.db.scalars(select(Staged).where(Staged.import_job_id == env.job.id)).all():
            for entity, field in FIELD.items():
                get_or_create_token_surrogate(env.db, job_id=env.job.id, entity=entity, token=getattr(row, field))
        env.db.commit()
        found = api.historical_matched_names(screen.job, screen.user)["names"]
        return [n for n in found if all(n[k] == v for k, v in want.items())]

    def preview(keys):
        env.db.commit()
        return api.historical_undo_matches_preview(screen.job, UndoMatchesBody(keys=keys), screen.user)

    def undo(keys, user=None, **more):
        env.db.commit()
        out = api.historical_undo_matches(screen.job, UndoMatchesBody(keys=keys, **more), user or screen.user)
        env.db.expire_all()
        return out

    return SimpleNamespace(act=act, env=env, screen=screen, drawer=drawer, choose=choose, names=names,
                           preview=preview, undo=undo)


def _three_levels(env):  # noqa: F811
    """Rows with a High, a Medium and no suggestion."""
    _sold(env, env.new, SOLD_DAY, 100)
    high = [_case(env), _case(env)]
    medium = _case(env, date(2026, 2, 2), date(2026, 3, 1))  # nothing newer near these dates
    low = [_case(env, *OLD_DAYS), _case(env, *OLD_DAYS)]
    return high, medium, low


def _products(rows):
    return [r.resolved_product_id for r in rows]


# --------------------------------------------------------------------------- shared names


def test_the_drawer_has_one_line_per_product(match):
    env = match.env  # noqa: F811
    env.db.get(DimProduct, env.old).lifecycle_status = "Disabled"
    env.db.get(DimProduct, env.new).lifecycle_status = "Published"
    env.db.get(DimProduct, env.new).ean = "4711387455463.0"
    _three_levels(env)
    shown = match.drawer()
    first, second = shown["products"]
    assert (first["product_id"], first["rows"], first["high"], first["medium"]) == (env.new, 3, 2, 1)
    assert (first["customers"], first["ean"]) == (1, "4711387455463")
    assert (second["product_id"], second["rows"], second["ean"]) == (env.old, 0, None)
    assert first["part_number"] == env.sku[env.new]
    assert {"field": "Status", "value": "Published"} in first["differs"]
    assert {"field": "Status", "value": "Disabled"} in second["differs"]
    assert shown["most_suggested"] == env.new
    assert sum(r["row_count"] for r in shown["rows"] if r["level"] == "low") == 2


def test_accept_all_then_one_version_for_the_rest(match):
    env = match.env  # noqa: F811
    high, medium, low = _three_levels(env)
    shown = match.drawer()["rows"]
    lines = [i for r in shown if r["level"] != "low" for i in r["line_ids"]]
    assert match.choose(env.new, lines) == 3
    assert _products([*high, medium, *low]) == [env.new] * 3 + [None, None]

    shown = match.drawer()
    # Nothing is suggested any more; what the name's saved rows have is still the most likely.
    assert shown["most_suggested"] == env.new and shown["products"][0]["saved_rows"] == 3
    left = [i for r in shown["rows"] for i in r["line_ids"]]
    assert sorted(left) == sorted(r.id for r in low)
    assert match.choose(env.old, left) == 2
    # The saved rows keep theirs, also when a stale page sends them along.
    assert _products([*high, medium, *low]) == [env.new] * 3 + [env.old] * 2
    with pytest.raises(HTTPException) as stale:
        match.choose(env.old, [high[0].id, low[0].id])
    assert stale.value.status_code == 409


def test_several_ticked_rows_get_one_version(match):
    env = match.env  # noqa: F811
    high, medium, low = _three_levels(env)
    with pytest.raises(HTTPException) as changed:
        match.choose(env.old, [high[0].id, low[0].id], other_rows=0)
    assert "suggestions changed" in changed.value.detail
    assert match.choose(env.old, [high[0].id, low[0].id], other_rows=1) == 2
    assert _products([*high, medium, *low]) == [env.old, None, None, env.old, None]


def test_one_version_for_all_says_how_many_have_another(match):
    env, act = match.env, match.act  # noqa: F811
    high, medium, low = _three_levels(env)
    [shown] = act.preview("resolve_product", "product", [env.name], product_id=env.old).results
    assert shown["shared_name"] == {"products": 2, "rows": 5, "other_rows": 3, "of_this_name": True}
    refused = act.apply(
        "resolve_product", "product", [env.name], product_id=env.old, by_name={"expected_other_rows": {env.name: 2}}
    )
    assert refused.by[env.name]["skip_reason"] == "changed"
    assert _products(high) == [None, None]
    done = act.apply(
        "resolve_product", "product", [env.name], product_id=env.old, by_name={"expected_other_rows": {env.name: 3}}
    )
    assert done.applied == 1
    assert set(_products([*high, medium, *low])) == {env.old}


def test_bulk_map_warns_only_for_the_shared_name(match):
    env, act = match.env, match.act  # noqa: F811
    _three_levels(env)
    # Without the whole model name in it: a catalogue code inside longer text is a match (D-068).
    [plain] = _named(act, "product", f"Plain {env.name[2:6]}")
    names = [env.name, plain.sales_model_token]
    shown = act.preview("resolve_product", "product", names, product_id=env.new)
    assert shown.by[env.name]["shared_name"]["other_rows"] == 0
    assert shown.by[names[1]]["shared_name"] is None
    stranger = env.db.scalar(select(DimProduct.id).where(DimProduct.id.not_in([env.old, env.new])).limit(1))
    shown = act.preview("resolve_product", "product", names, product_id=stranger)
    assert shown.by[env.name]["shared_name"] == {"products": 2, "rows": 5, "other_rows": 3, "of_this_name": False}
    done = act.apply("resolve_product", "product", names, product_id=stranger,
                     by_name={"expected_other_rows": {env.name: 3}})
    assert done.applied == 2 and plain.resolved_product_id == stranger


def test_the_review_has_one_line_per_name_for_the_remaining_rows(match):
    env = match.env  # noqa: F811
    _, _, low = _three_levels(env)
    summary = match.screen.summary()
    [line] = summary["remaining_versions"]
    assert (line["token"], line["row_count"], line["product_id"]) == (env.name, 2, env.new)
    assert sorted(line["line_ids"]) == sorted(r.id for r in low)
    assert {p["product_id"] for p in line["products"]} == {env.old, env.new}
    assert all("version_products" not in c for c in summary["candidate_snapshot"]["product"])
    body = api.VersionChoicesBody(confirm=True, revision=summary["revision"], choices=[
        {"token": env.name, "product_id": line["product_id"], "line_ids": line["line_ids"], "other_rows": 0},
    ])
    assert api.historical_choose_versions(match.screen.job, body, match.screen.user) == {"updated": 2}
    assert match.screen.summary()["remaining_versions"] == []


def test_a_name_without_any_suggestion_has_no_product_chosen(match):
    _case(match.env)
    [line] = match.screen.summary()["remaining_versions"]
    assert line["product_id"] is None and match.drawer()["most_suggested"] is None


# --------------------------------------------------------------------------- undo of each kind


def _match_one(match, kind):
    """One name matched in one way: (entity, its rows, what it was matched to)."""
    env, act, screen = match.env, match.act, match.screen  # noqa: F811
    if kind in ("saved_version", "medium", "whole_name", "bulk_shared"):
        high, medium, _ = _three_levels(env)
        if kind == "saved_version":
            match.choose(env.new, [r.id for r in high])
            return "product", high, env.new
        if kind == "medium":
            summary = screen.summary()
            [group] = [g for g in summary["medium_versions"] if g["token"] == env.name]
            env.db.commit()
            api.historical_choose_versions(screen.job, api.VersionChoicesBody(
                confirm=True, revision=summary["revision"],
                choices=[{"token": env.name, "product_id": env.new, "line_ids": group["line_ids"]}],
            ), screen.user)
            env.db.expire_all()
            return "product", [medium], env.new
        rows = list(env.db.scalars(select(Staged).where(Staged.sales_model_token == env.name)))
        if kind == "whole_name":
            screen.map("product", env.name, env.old)
        else:
            act.apply("resolve_product", "product", [env.name], product_id=env.old)
        env.db.expire_all()
        return "product", rows, env.old
    entity = "distributor" if kind.endswith("distributor") else "customer"
    name = _tag(act, "Match me")
    rows = _named(act, entity, name, name)
    target = getattr(env, entity)
    if kind.startswith("mapped"):
        act.apply(f"map_{entity}", entity, [name], **{f"{entity}_id": target})
    elif kind == "reviewed_customer":
        env.db.commit()
        api.historical_bulk_map_token(screen.job, api.ReviewedPartyBatch(
            entity=entity, confirm=True, reviewed=[{"token": name, "dim_id": target, "row_count": 2}],
        ), screen.user)
        env.db.expire_all()
    else:
        act.apply(f"create_provisional_{entity}", entity, [name])
        target = getattr(rows[0], f"resolved_{entity}_id")
    return entity, rows, target


KINDS = ["saved_version", "medium", "whole_name", "bulk_shared", "mapped_customer", "mapped_distributor",
         "reviewed_customer", "created_customer", "created_distributor"]


@pytest.mark.parametrize("kind", KINDS)
def test_undo_of_each_kind(match, kind):
    env = match.env  # noqa: F811
    entity, rows, target = _match_one(match, kind)
    field = f"resolved_{entity}_id"
    assert {getattr(r, field) for r in rows} == {target}
    [listed] = match.names(entity=entity)
    assert (listed["row_count"], listed["target_id"], listed["by"]) == (len(rows), target, "Steward One")
    assert listed["at"] and listed["target"]
    assert listed["how"] == {"saved_version": "rows", "medium": "rows"}.get(
        kind, "created" if kind.startswith("created") else "whole_name"
    )
    events = env.db.scalars(select(StewardAuditEvent.id).where(StewardAuditEvent.import_job_id == env.job.id)).all()

    shown = match.preview([listed["key"]])
    assert shown["totals"]["rows"] == len(rows) and {getattr(r, field) for r in rows} == {target}
    done = match.undo([listed["key"]], expected_rows={listed["key"]: len(rows)})
    assert (done["totals"]["ok_count"], done["totals"]["rows"]) == (1, len(rows))
    assert {getattr(r, field) for r in rows} == {None}
    assert match.names(entity=entity) == []
    # The record of the match stays, with one more for the undo.
    after = env.db.scalars(select(StewardAuditEvent.id).where(StewardAuditEvent.import_job_id == env.job.id)).all()
    assert len(after) == len(events) + 1 and set(events) < set(after)
    # Nothing is left to take back twice (the other tab).
    assert match.undo([listed["key"]])["results"][0]["ok"] is False

    # It is open again, and "Apply all ready" does not put it back.
    summary = match.screen.summary()
    assert summary["unresolved_counts"][entity] == 1
    env.db.commit()
    run_apply(env.db, env.job.id, _ready_body(summary))
    env.db.expire_all()
    assert target not in {getattr(r, field) for r in rows}


def test_several_matches_go_back_together(match):
    act = match.act
    a, b = _named(act, "customer", _tag(act, "A"), _tag(act, "B"))
    [d] = _named(act, "distributor", _tag(act, "D"))
    act.apply("map_customer", "customer", [a.customer_token, b.customer_token], customer_id=match.env.customer)
    act.apply("map_distributor", "distributor", [d.distributor_token], distributor_id=match.env.distributor)
    keys = [n["key"] for n in match.names()]
    assert len(keys) == 3  # one action for two names is two lines
    assert match.undo(keys)["totals"]["ok_count"] == 3
    assert (a.resolved_customer_id, b.resolved_customer_id, d.resolved_distributor_id) == (None, None, None)


def test_rows_of_matches_undone_together_do_not_count_as_staying(match):
    env = match.env  # noqa: F811
    high, medium, low = _three_levels(env)
    match.choose(env.new, [r.id for r in high])
    match.choose(env.new, [medium.id])
    match.choose(env.old, [r.id for r in low])
    keys = [n["key"] for n in match.names()]
    assert match.preview(keys)["totals"]["stay_other"] == 0
    two = match.undo([n["key"] for n in match.names(target_id=env.new)])["totals"]
    assert (two["ok_count"], two["rows"], two["stay_other"]) == (2, 3, 2)


def test_a_match_from_before_row_ids_were_kept_can_be_undone(match):
    env = match.env  # noqa: F811
    rows = [_case(env, resolved_product_id=env.old), _case(env, resolved_product_id=env.old)]
    other = _case(env, resolved_product_id=env.new)
    match.act.ids("product", [env.name])
    env.db.add(StewardAuditEvent(
        tenant_id=env.job.tenant_id, actor="Reviewer", action="map", importer="cpor", entity_type="product",
        entity_token=env.name, import_job_id=env.job.id, target_dim="product", target_id=env.old,
        payload_json={"updated": 2, "alias_id": None},
    ))
    env.db.flush()
    [listed] = match.names(entity="product")
    assert (listed["row_count"], listed["by"]) == (2, "Reviewer")
    [done] = match.undo([listed["key"]])["results"]
    assert done["stay_other"] == 1
    assert _products([*rows, other]) == [None, None, env.new]


def test_names_that_apply_all_ready_matched_can_be_undone(match):
    env, act = match.env, match.act  # noqa: F811
    product = DimProduct(sku=f"8{env.name}", name="One", sales_model_name=_tag(act, "Single"), tenant_id=env.job.tenant_id)
    env.db.add(product)
    from app.services.imports.product_resolution_index_cache import invalidate_product_resolution_index_cache

    invalidate_product_resolution_index_cache()
    [row] = _named(act, "product", product.sales_model_name)
    env.db.commit()
    run_apply(env.db, env.job.id, _ready_body(match.screen.summary()))
    env.db.expire_all()
    assert row.resolved_product_id == product.id
    [listed] = match.names()
    assert listed["how"] == "apply_ready"
    match.undo([listed["key"]])
    [found] = match.screen.summary()["candidate_snapshot"]["product"]
    assert found["plan_class"] == "needs_review" and "set this match back" in found["match_reason"]
    resolve_staging_entities(env.db, job_id=env.job.id)
    env.db.expire_all()
    assert row.resolved_product_id is None


# --------------------------------------------------------------------------- after an undo


def test_after_an_undo_the_suggestions_are_made_from_history_again(match):
    env = match.env  # noqa: F811
    high, medium, low = _three_levels(env)
    match.screen.map("product", env.name, env.old)
    later = _case(env)
    assert "chose this version" in match.drawer()["rows"][0]["reason"]
    [listed] = match.names()
    match.undo([listed["key"]])
    rows = match.drawer()["rows"]
    assert not any("chose this version" in r["reason"] for r in rows)
    by_line = {i: r for r in rows for i in r["line_ids"]}
    # What was taken back waits for a person; a row that never had it does not.
    assert by_line[high[0].id]["level"] == "medium" and by_line[high[0].id]["product_id"] == env.new
    assert by_line[high[0].id]["reason"].startswith("An earlier choice was undone here.")
    assert by_line[later.id]["level"] == "high" and by_line[low[0].id]["level"] == "low"
    # Accepting them saves and lists them as a new match.
    lines = [i for r in rows if r["level"] != "low" for i in r["line_ids"]]
    assert match.choose(env.new, lines) == 4
    assert [n["how"] for n in match.names()] == ["rows"]


@pytest.mark.parametrize("new_job", [False, True])
@pytest.mark.parametrize("kind", ["whole_name", "saved_version", "mapped_customer", "created_customer", "mapped_distributor"])
def test_validating_again_does_not_bring_it_back(match, kind, new_job):
    env = match.env  # noqa: F811
    entity, rows, target = _match_one(match, kind)
    match.undo([n["key"] for n in match.names(entity=entity)])
    parsed = [_from_file_again(r) for r in rows]
    job = _job(env) if new_job else env.job
    staging.carry_person_choices(env.db, job, parsed)
    staging.upsert_historical_staging_lines(env.db, job_id=job.id, rows=parsed)
    resolve_staging_entities(env.db, job_id=job.id)
    env.db.expire_all()
    again = list(env.db.scalars(select(Staged).where(Staged.source_key.in_([p["source_key"] for p in parsed]))))
    assert {r.import_job_id for r in again} == {job.id}
    assert {getattr(r, f"resolved_{entity}_id") for r in again} == {None}
    if entity == "product":
        _, decisions, _ = product_versions.decisions_for_names(env.db, job, [env.name])
        assert decisions and not any("chose this version" in d.reason for d in decisions.values())


def test_a_loaded_case_and_someone_elses_rows_stay(match):
    env = match.env  # noqa: F811
    high, medium, low = _three_levels(env)
    match.screen.map("product", env.name, env.old)
    env.db.add(CporCase(
        case_code=low[0].case_code, tenant_id=env.job.tenant_id, customer_id=env.customer, origin="historical_import",
        promotion_type="Sell-Through PP", window_start=low[0].window_start, window_end=low[0].window_end,
        currency_code="ZAR", channel="reseller",
    ))
    medium.resolved_product_id = env.new  # someone else changed this one
    env.db.flush()
    [listed] = match.names()
    [shown] = match.preview([listed["key"]])["results"]
    assert (shown["row_count"], shown["stay_loaded"], shown["stay_other"]) == (3, 1, 1)
    # The preview is old by one row: nothing happens to this name.
    [refused] = match.undo([listed["key"]], expected_rows={listed["key"]: 5})["results"]
    assert refused["ok"] is False and _products(high) == [env.old] * 2
    [done] = match.undo([listed["key"]], expected_rows={listed["key"]: 3})["results"]
    assert (done["row_count"], done["stay_loaded"], done["stay_other"]) == (3, 1, 1)
    assert _products([*high, medium, *low]) == [None, None, env.new, env.old, None]


def test_only_loaded_rows_cannot_be_undone_and_says_so(match):
    env, act = match.env, match.act  # noqa: F811
    [row] = _named(act, "customer", _tag(act, "Loaded"))
    match.screen.map("customer", row.customer_token, env.customer)
    env.db.add(CporCase(
        case_code=row.case_code, tenant_id=env.job.tenant_id, customer_id=env.customer, origin="historical_import",
        promotion_type="Sell-Through PP", window_start=row.window_start, window_end=row.window_end,
        currency_code="ZAR", channel="reseller",
    ))
    env.db.flush()
    [listed] = match.names()
    [out] = match.undo([listed["key"]])["results"]
    assert out["ok"] is False and "already loaded in CIP" in out["detail"]
    env.db.expire_all()
    assert row.resolved_customer_id == env.customer


@pytest.mark.parametrize("forget", [False, True])
@pytest.mark.parametrize("entity", ["customer", "distributor"])
def test_undo_of_a_remembered_name(match, entity, forget):
    env, act = match.env, match.act  # noqa: F811
    model = CustomerSourceTokenAlias if entity == "customer" else DistributorSourceTokenAlias
    name = _tag(act, "Remember me")
    [row] = _named(act, entity, name)
    target = getattr(env, entity)
    act.apply(f"map_{entity}", entity, [name], **{f"{entity}_id": target}, remember_name=True)
    [listed] = match.names(entity=entity)
    [shown] = match.preview([listed["key"]])["results"]
    assert shown["remembered"] is True
    [done] = match.undo([listed["key"]], forget=[listed["key"]] if forget else [])["results"]
    assert done["remembered"] is True and done["forgotten"] is forget
    alias = env.db.scalar(select(model).where(model.raw_token == name))
    assert alias.status == ("revoked" if forget else "approved")
    # This row stays open either way; a new row of the name follows what is still remembered.
    fresh = _named(act, entity, name)[0]
    resolve_staging_entities(env.db, job_id=env.job.id)
    env.db.expire_all()
    assert getattr(row, f"resolved_{entity}_id") is None
    assert getattr(fresh, f"resolved_{entity}_id") == (None if forget else target)


def test_a_planner_undoes_but_does_not_forget(match):
    env, act = match.env, match.act  # noqa: F811
    [row] = _named(act, "customer", _tag(act, "Remember me"))
    act.apply("map_customer", "customer", [row.customer_token], customer_id=env.customer, remember_name=True)
    [listed] = match.names()
    planner = {**match.screen.user, "role": Role.PLANNER}
    with pytest.raises(HTTPException) as refused:
        match.undo([listed["key"]], user=planner, forget=[listed["key"]])
    assert refused.value.status_code == 403
    env.db.expire_all()
    assert row.resolved_customer_id == env.customer
    assert match.undo([listed["key"]], user=planner)["totals"]["ok_count"] == 1


# --------------------------------------------------------------------------- two tabs, and speed


def test_two_tabs(match):
    env = match.env  # noqa: F811
    high, _, _ = _three_levels(env)
    match.choose(env.new, [high[0].id])
    [listed] = match.names()
    match.undo([listed["key"]])  # one tab takes it back and chooses again
    match.choose(env.old, [high[0].id], other_rows=1)
    [late] = match.undo([listed["key"]])["results"]  # the other tab still shows the first match
    assert late["ok"] is False and "in the meantime" in late["detail"]
    assert high[0].resolved_product_id == env.old


def test_no_undo_while_the_job_is_being_applied(match):
    env = match.env  # noqa: F811
    high, _, _ = _three_levels(env)
    match.choose(env.new, [high[0].id])
    [listed] = match.names()
    env.job.status = "running"
    env.db.flush()
    _refused(match.undo, [listed["key"]])
    assert high[0].resolved_product_id == env.new


def test_an_undo_reads_only_its_own_products(match):
    env = match.env  # noqa: F811
    _three_levels(env)
    match.screen.summary()
    match.screen.map("product", env.name, env.old)
    match.screen.summary()
    before = dict(match.screen.calls)
    match.undo([n["key"] for n in match.names()])
    assert match.screen.calls == before  # the save itself works nothing out
    match.screen.summary()
    assert match.screen.calls["evidence"] == before["evidence"]  # known from before


def test_two_hundred_rows_save_and_undo_in_under_two_seconds(match):
    env = match.env  # noqa: F811
    _sold(env, env.new, SOLD_DAY, 100)
    for i in range(200):
        _case(env, case_code=f"T307M-{env.name}-{i // 2}")
    match.screen.summary()
    lines = [i for r in match.drawer()["rows"] for i in r["line_ids"]]
    took = {}
    start = time.monotonic()
    assert match.choose(env.new, lines) == 200
    took["save"] = time.monotonic() - start
    [listed] = match.names()
    start = time.monotonic()
    assert match.undo([listed["key"]])["totals"]["rows"] == 200
    took["undo"] = time.monotonic() - start
    start = time.monotonic()
    assert match.screen.summary()["version_levels"]["medium"]["rows"] == 200
    took["refresh"] = time.monotonic() - start
    print({k: round(v, 2) for k, v in took.items()})
    assert took["save"] < 2 and took["undo"] < 2 and took["refresh"] < 8


def test_a_new_customer_record_stays_after_its_match_is_undone(match):
    env = match.env  # noqa: F811
    _, rows, target = _match_one(match, "created_customer")
    match.undo([n["key"] for n in match.names()])
    assert env.db.get(DimCustomer, target) is not None
    [found] = match.screen.summary()["candidate_snapshot"]["customer"]
    # Its own name is suggested again, and a person decides.
    assert found["plan_class"] != "ready_to_map" and found["suggestions"][0]["dim_id"] == target
    assert rows[0].resolved_customer_id is None
