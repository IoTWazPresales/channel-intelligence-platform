"""Preview writes nothing to the database, and the database enforces it. cip_test only.

The Preview runs in a ``SET TRANSACTION READ ONLY`` transaction that is rolled back. This test proves
it three ways: no recorded statement is a write, the row counts and ``updated_at`` of every table a
discovery run could touch are unchanged, and a write attempted inside a Preview is rejected by
Postgres itself (``ReadOnlySqlTransaction``), so the guard is real and not just untested code.

``set_config('cip.product_lines', ...)`` is transaction-local context, not a table write. A fresh
pooled connection emits ``SET TRANSACTION READ ONLY`` first. A connection that already carried a
request scope emits ``set_config`` first. Both orders are valid. The read-only statement is still
required, and write SQL is still rejected.

No network: the getter, DNS and search are fakes. Fictional names, ``.test`` hosts.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from app.db.session_sync import SessionLocal, sync_engine
from app.models.customer_web_site import CustomerWebSite
from app.services.listing_capture.web_discovery import candidates as cand
from app.services.listing_capture.web_discovery import preview
from tests.web_discovery_db import ALPHA_HOST, World, committed_world  # noqa: F401
from tests.web_discovery_support import FakeSearch, FakeWeb, home_page, make_getter

WRITE = re.compile(r"^\s*(INSERT|UPDATE|DELETE|MERGE|CREATE|ALTER|DROP|TRUNCATE)\b", re.IGNORECASE)
# Transaction-local product-line scope. set_config(..., true) does not write a table.
# A pooled connection that already served a scoped request emits this on begin, before
# the preview's own statement, because the worker leaves the request scope unset.
_SCOPE_CONTEXT = re.compile(
    r"""
    ^\s*SELECT\s+set_config\(\s*'cip\.(?:product_lines|editable_product_lines|request_role)'
    \s*,\s*(?:'(?:[^']*)'|:[A-Za-z0-9_]+|%\([A-Za-z0-9_]+\)s)\s*,\s*true\s*\)
    (?:
        \s*,\s*set_config\(\s*'cip\.(?:product_lines|editable_product_lines|request_role)'
        \s*,\s*(?:'(?:[^']*)'|:[A-Za-z0-9_]+|%\([A-Za-z0-9_]+\)s)\s*,\s*true\s*\)
    )*
    \s*$
    """,
    re.IGNORECASE | re.VERBOSE,
)

_OWN_CUSTOMERS = "customer_id IN (SELECT id FROM dim_customer WHERE tenant_id = :t)"
SNAPSHOT_WHERE = {
    "customer_web_site": "tenant_id = :t",
    "listing_site": "tenant_id = :t",
    "listing_site_seller": "tenant_id = :t",
    "listing_link": "tenant_id = :t",
    "listing_link_queue": "tenant_id = :t",
    "cst_listing_seed": _OWN_CUSTOMERS,
    "customer_listing": _OWN_CUSTOMERS,
    "customer_report_config": _OWN_CUSTOMERS,
    "tenant_setting": "tenant_id = :t",
    "steward_audit_event": "tenant_id = :t",
}


def _snapshot(tenant: str) -> dict[str, tuple[Any, ...]]:
    """``(count, max(updated_at))`` per table, scoped to the test tenant."""
    out: dict[str, tuple[Any, ...]] = {}
    with SessionLocal() as session:
        for table, where in SNAPSHOT_WHERE.items():
            has_updated_at = session.execute(
                text("SELECT 1 FROM information_schema.columns WHERE table_name = :n AND column_name = 'updated_at'"),
                {"n": table},
            ).first()
            latest = "max(updated_at)" if has_updated_at else "NULL"
            row = session.execute(text(f"SELECT count(*), {latest} FROM {table} WHERE {where}"), {"t": tenant}).one()
            out[table] = tuple(row)
        session.rollback()
    return out


def _fake_world() -> tuple[FakeWeb, Any, FakeSearch, Any]:
    home = home_page("Alpha Gadgets", org="Alpha Gadgets")
    web = FakeWeb({f"https://{ALPHA_HOST}/": home, "https://typed.example.test/": home_page("Some shop")})
    hosts = {ALPHA_HOST, f"www.{ALPHA_HOST}"}

    def resolve(host: str) -> list[str]:
        return ["8.8.8.8"] if host in hosts else []

    search = FakeSearch({'"Widget One"': [ALPHA_HOST, "unrelated.example.test"]})
    return web, make_getter(web, resolve=resolve), search, resolve


def _leave_a_previously_scoped_connection() -> None:
    """Return one pooled connection that has already carried a request scope.

    The full suite does this by accident: an earlier test sets the product-line
    scope, and QueuePool hands that connection to the preview. A fresh process
    has no such connection, so the preview's first statement is the read-only
    guard and this test used to pass alone while failing in the suite.
    """
    from app.core.product_line_scope import ALL_PRODUCT_LINES, request_product_lines

    token = request_product_lines.set(ALL_PRODUCT_LINES)
    try:
        with SessionLocal() as session:
            session.execute(text("SELECT 1"))
            session.commit()
    finally:
        request_product_lines.reset(token)


def _run(world: World, request: dict[str, Any], getter, resolve, search) -> dict[str, Any]:
    """What the worker task does: its own session, then roll back."""
    with SessionLocal() as session:
        try:
            return preview.run_preview(
                session,
                tenant_id=world.tenant,
                preview_id=str(uuid.uuid4()),
                request=request,
                getter=getter,
                resolve=resolve,
                plan_store=preview.MemoryPlanStore(),
                search=search,
                engine_hosts=frozenset(),
            )
        finally:
            session.rollback()


def _assert_read_only_and_no_writes(statements: list[str]) -> None:
    """Accept set_config then read-only, or read-only first. Reject write SQL."""
    assert statements, "every preview runs at least the read-only statement"
    readonly_at = next(
        (
            index
            for index, statement in enumerate(statements)
            if statement.strip().upper().startswith("SET TRANSACTION READ ONLY")
        ),
        None,
    )
    assert readonly_at is not None, statements[0]
    assert all(_SCOPE_CONTEXT.match(statement) for statement in statements[:readonly_at]), statements[:readonly_at]
    assert [statement for statement in statements if WRITE.match(statement)] == []


def _recorded_previews(world: World, requests: list[dict[str, Any]], getter, resolve, search) -> list[list[str]]:
    runs: list[list[str]] = []

    def record(_conn, _cursor, statement, _params, _context, _executemany) -> None:
        runs[-1].append(statement)

    event.listen(sync_engine, "before_cursor_execute", record)
    plans = []
    try:
        for request in requests:
            runs.append([])
            plans.append(_run(world, request, getter, resolve, search))
    finally:
        event.remove(sync_engine, "before_cursor_execute", record)
    assert [plan["status"] for plan in plans] == ["done"] * len(requests)
    return runs


def test_preview_writes_nothing_for_every_scope(committed_world: World) -> None:
    world = committed_world
    _web, getter, search, resolve = _fake_world()
    requests = [
        {"scope": "customer", "customer_id": world.alpha_id},
        {"scope": "customer", "customer_id": world.beta_id},
        {"scope": "reporting"},
        {"scope": "domain", "customer_id": world.alpha_id, "domain": "typed.example.test"},
        {"scope": "unlinked_listings", "customer_id": world.alpha_id, "site_key": f"wd{world.tag}"[:32]},
    ]
    before = _snapshot(world.tenant)
    assert before["customer_listing"][0] == 1 and before["tenant_setting"][0] == 3

    # Fresh connections: the pool has never carried a request scope.
    sync_engine.dispose()
    fresh = _recorded_previews(world, requests, getter, resolve, search)
    assert fresh[0][0].strip().upper().startswith("SET TRANSACTION READ ONLY"), fresh[0][0]
    for statements in fresh:
        _assert_read_only_and_no_writes(statements)
        assert statements[0].strip().upper().startswith("SET TRANSACTION READ ONLY"), statements[0]

    # Previously scoped connection: set_config is first, then the read-only guard.
    sync_engine.dispose()
    _leave_a_previously_scoped_connection()
    scoped = _recorded_previews(world, requests, getter, resolve, search)
    assert _SCOPE_CONTEXT.match(scoped[0][0]), scoped[0][0]
    for statements in scoped:
        _assert_read_only_and_no_writes(statements)
        assert _SCOPE_CONTEXT.match(statements[0]), statements[0]

    assert _snapshot(world.tenant) == before


def test_the_preview_finds_the_customers_site_from_evidence(committed_world: World) -> None:
    world = committed_world
    _web, getter, search, resolve = _fake_world()
    plan = _run(world, {"scope": "customer", "customer_id": world.alpha_id}, getter, resolve, search)
    result = plan["result"]
    assert result["search"]["status"] == "ok" and result["search"]["provider_used"] == "ddg_html"
    (block,) = result["customers"]
    assert block["customer_name"] == "Alpha Gadgets (Pty) Ltd" and block["reporting"] is True
    by_domain = {c["domain"]: c for c in block["candidates"]}
    found = by_domain[ALPHA_HOST]
    assert found["outcome"] == "auto_accept"
    assert found["evidence"]["name_match"]["exact"] is True
    assert found["evidence"]["country_match"] == {"value": True, "how": "cctld"}
    assert found["evidence"]["product_search_hits"][0]["product_id"] == world.product_id
    # A search hit whose page is missing is shown as not usable, never saved. It is not a retailer,
    # so it is not listed under other retailers.
    assert by_domain["unrelated.example.test"]["outcome"] == "dropped"
    assert block["other_retailers"] == []
    assert result["totals"]["sites_auto"] == 1
    assert [s["domain"] for s in block["sites"]] == [ALPHA_HOST]


def test_the_reporting_scope_covers_only_reporting_customers(committed_world: World) -> None:
    world = committed_world
    _web, getter, search, resolve = _fake_world()
    plan = _run(world, {"scope": "reporting"}, getter, resolve, search)
    assert [b["customer_id"] for b in plan["result"]["customers"]] == [world.alpha_id]


def test_a_missing_setting_makes_the_preview_refuse_and_the_unlinked_scope_run_anyway(committed_world: World) -> None:
    world = committed_world
    with SessionLocal() as session:
        session.execute(text("DELETE FROM tenant_setting WHERE tenant_id = :t"), {"t": world.tenant})
        session.commit()
    web, getter, search, resolve = _fake_world()
    refused = _run(world, {"scope": "customer", "customer_id": world.alpha_id}, getter, resolve, search)
    assert refused["status"] == "failed" and refused["error"] == "settings_missing" and refused["result"] is None
    unlinked = _run(
        world,
        {"scope": "unlinked_listings", "customer_id": world.alpha_id, "site_key": f"wd{world.tag}"[:32]},
        getter, resolve, search,
    )
    assert unlinked["status"] == "done"
    assert web.calls == []  # nothing was fetched or searched for the refused scope
    assert search.queries == []


def test_a_write_inside_a_preview_is_rejected_by_the_database(committed_world: World, monkeypatch) -> None:
    world = committed_world
    _web, getter, search, resolve = _fake_world()
    with SessionLocal() as session:

        def evil_step(candidates, _getter, **_kwargs):
            session.add(
                CustomerWebSite(
                    tenant_id=world.tenant,
                    customer_id=world.alpha_id,
                    domain="evil.example.test",
                    status="proposed",
                    source="auto",
                    evidence={},
                )
            )
            session.flush()
            return candidates

        monkeypatch.setattr(cand, "load_homepages", evil_step)
        with pytest.raises(DBAPIError) as caught:
            preview.run_preview(
                session,
                tenant_id=world.tenant,
                preview_id=str(uuid.uuid4()),
                request={"scope": "customer", "customer_id": world.alpha_id},
                getter=getter,
                resolve=resolve,
                plan_store=preview.MemoryPlanStore(),
                search=search,
                engine_hosts=frozenset(),
            )
        session.rollback()
    original = caught.value.orig
    assert type(original).__name__ == "ReadOnlySqlTransaction" or "read-only" in str(caught.value).lower()
    assert _snapshot(world.tenant)["customer_web_site"][0] == 0
