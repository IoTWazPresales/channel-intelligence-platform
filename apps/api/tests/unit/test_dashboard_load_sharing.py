"""One dashboard cannot make the API do the same slow work twice, or show one person another's figures."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from types import SimpleNamespace

import httpx
import pytest
from app.api.v1.endpoints import channel_intelligence as ci
from app.core.logging_setup import RequestTimer, configure_access_log_duration
from app.core.my_accounts import request_my_account_ids
from app.core.product_line_scope import request_product_lines, request_role
from app.main import app, statement_timeout_in_plain_words
from app.query import shared_reads
from app.query.model import execute
from app.query.model.graph import V2Request
from app.services import brief_signals
from app.services.brief_swr_cache import StaleWhileRevalidate
from app.services.ops_logs import LineParser
from sqlalchemy.exc import DBAPIError


@pytest.fixture(autouse=True)
def _clean():
    shared_reads.clear_shared_reads()
    yield
    shared_reads.clear_shared_reads()


@contextlib.contextmanager
def _scope(*, lines=("*",), role="admin", accounts=None):
    tokens = [
        (request_product_lines, request_product_lines.set(frozenset(lines))),
        (request_role, request_role.set(role)),
        (request_my_account_ids, request_my_account_ids.set(frozenset(accounts) if accounts else None)),
    ]
    try:
        yield
    finally:
        for var, token in tokens:
            var.reset(token)


def _timeout_error() -> DBAPIError:
    return DBAPIError("select 1", {}, SimpleNamespace(sqlstate="57014"))


@contextlib.contextmanager
def _aged_list(monkeypatch, result=None):
    """The aged endpoint with its database work replaced by a counter."""
    calls: list[dict] = []

    def fake(session, **kw):
        import time

        calls.append(kw)
        time.sleep(0.05)
        if isinstance(result, Exception):
            raise result
        return {"items": [], "total": len(calls)}

    monkeypatch.setattr(ci, "load_cst_read_model", fake)
    monkeypatch.setattr(ci, "SessionLocal", lambda: contextlib.nullcontext())
    yield calls


ARGS = dict(
    customer_id=None, product_id=None, site_label=None, as_of=None, page=1, page_size=5,
    min_observed_weeks=4, aged_lookback_weeks=8, aged_only=True,
)


def _aged(tenant="t1", **over):
    return ci.get_channel_intelligence(**{**ARGS, **over}, user={"tenant_id": tenant})


def test_two_identical_aged_requests_at_once_run_once(monkeypatch) -> None:
    async def run():
        return await asyncio.gather(_aged(), _aged())

    with _aged_list(monkeypatch) as calls, _scope():
        first, second = asyncio.run(run())
    assert len(calls) == 1
    assert first == second


def test_people_with_different_access_never_share_an_aged_list(monkeypatch) -> None:
    scopes = [
        ("t1", dict()),
        ("t2", dict()),
        ("t1", dict(role="viewer")),
        ("t1", dict(lines=("NB",))),
        ("t1", dict(lines=("NB", "LCD"))),
        ("t1", dict(accounts=(7,))),
        ("t1", dict(accounts=(7, 8))),
    ]

    async def one(tenant, kw):
        with _scope(**kw):
            return (await _aged(tenant))["total"]

    async def run():
        together = await asyncio.gather(*(asyncio.create_task(one(t, kw)) for t, kw in scopes))
        again = [await one(t, kw) for t, kw in scopes]
        return together, again

    with _aged_list(monkeypatch) as calls:
        together, again = asyncio.run(run())
    assert len(calls) == len(scopes)
    assert sorted(together) != [1] * len(scopes)
    assert len(again) == len(scopes) and len(calls) == len(scopes)  # each scope found its own answer again


def test_a_new_import_shows_within_five_minutes(monkeypatch) -> None:
    now = [0.0]
    monkeypatch.setattr(shared_reads._SHARED_LONG, "_clock", lambda: now[0])

    async def at(t):
        now[0] = t
        return (await _aged())["total"]

    async def run():
        return [await at(t) for t in (0.0, 299.0, 300.0)]

    with _aged_list(monkeypatch), _scope():
        assert asyncio.run(run()) == [1, 1, 2]
    assert shared_reads.LONG_TTL_SECONDS == 300


def test_a_statement_timeout_is_not_run_again_at_once_and_reads_plainly(monkeypatch) -> None:
    with _aged_list(monkeypatch, _timeout_error()) as calls, _scope():
        with pytest.raises(Exception) as caught:
            asyncio.run(_aged())
    assert len(calls) == 1
    assert caught.value.status_code == 503
    assert caught.value.detail["message"] == "This took too long to load. Try again in a moment."
    assert "error" not in caught.value.detail


def test_a_tile_timeout_is_a_503_in_plain_words_and_other_errors_stay_errors() -> None:
    request = SimpleNamespace(method="POST", url=SimpleNamespace(path="/api/v1/query/v2/execute"))
    res = asyncio.run(statement_timeout_in_plain_words(request, _timeout_error()))
    assert res.status_code == 503
    assert b"too long" in res.body
    other = DBAPIError("select 1", {}, SimpleNamespace(sqlstate="42P01"))
    with pytest.raises(DBAPIError):
        asyncio.run(statement_timeout_in_plain_words(request, other))


def test_two_identical_tile_requests_at_once_run_once(monkeypatch) -> None:
    calls = 0

    async def fake(*_a, **_kw):
        nonlocal calls
        calls += 1
        n = calls
        await asyncio.sleep(0.02)
        return {"ok": True, "n": n}

    monkeypatch.setattr(execute, "_run_compiled", fake)
    monkeypatch.setattr(execute, "get_cached", lambda _key: None)

    class Db:
        async def execute(self, *_a, **_kw):
            raise AssertionError("no statement expected")

    req = V2Request(measures=["cst_sellthrough.units"], breakdowns=[], filters={}, period_grain=None)

    async def as_role(role):
        with _scope(role=role):
            return await execute.run_v2(Db(), req, tenant_id="t-sharing-test")

    async def run():
        same = await asyncio.gather(as_role("admin"), as_role("admin"))
        apart = await asyncio.gather(asyncio.create_task(as_role("admin")), asyncio.create_task(as_role("viewer")))
        return same, apart

    same, apart = asyncio.run(run())
    assert same[0] == same[1] and same[0]["n"] == 1
    assert apart[0]["n"] != apart[1]["n"]


def test_attention_counts_are_kept_per_product_lines_and_role(monkeypatch) -> None:
    keys = []

    class Spy:
        async def get(self, key, _load):
            keys.append(key)
            return 0

    monkeypatch.setattr(brief_signals, "_ATTENTION_CACHE", Spy())
    monkeypatch.setattr(brief_signals, "_PROMO_CACHE", Spy())
    user = {"tenant_id": "t1"}

    async def both():
        await brief_signals._sell_through_attention(user)
        await brief_signals._promo_not_activated_count(user)

    for kw in (dict(), dict(role="viewer"), dict(lines=("NB",)), dict(accounts=(7,))):
        with _scope(**kw):
            asyncio.run(both())
    assert len(set(keys)) == 4 and len(keys) == 8


def test_expired_answers_are_freed() -> None:
    now = [0.0]
    cache = StaleWhileRevalidate(fresh_seconds=10, stale_seconds=10, clock=lambda: now[0])

    async def value():
        return 1

    async def run():
        await cache.get("a", value)
        now[0] = 11
        await cache.get("b", value)

    asyncio.run(run())
    assert list(cache._store) == ["b"]


# ------------------------------------------------------------------------------------- log durations


def test_every_access_line_says_how_long_the_request_took() -> None:
    from uvicorn.logging import AccessFormatter

    logger = logging.getLogger("uvicorn.access")
    lines: list[str] = []

    class Keep(logging.Handler):
        def emit(self, record):
            lines.append(self.format(record))

    handler = Keep()
    handler.setFormatter(AccessFormatter('%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False))
    logger.addHandler(handler)
    level = logger.level
    logger.setLevel(logging.INFO)
    try:
        assert configure_access_log_duration() >= 1
        assert configure_access_log_duration() == 0  # once

        async def inner(_scope, _receive, _send):
            await asyncio.sleep(0.03)
            logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", "/api/v1/brief/signals", "1.1", 200)

        asyncio.run(RequestTimer(inner)({"type": "http"}, None, None))
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
    line = lines[-1]
    assert line.startswith('INFO:     127.0.0.1:1 - "GET /api/v1/brief/signals HTTP/1.1" 200 OK ')
    parsed = LineParser("api", "api.log").parse(line)  # the Logs page still reads it
    assert parsed is not None and (parsed.level, parsed.logger) == ("INFO", "uvicorn.access")
    assert line.endswith("ms") and int(line.rsplit(" ", 1)[1][:-2]) >= 25


def test_the_timer_wraps_the_whole_app() -> None:
    assert app.user_middleware[0].cls is RequestTimer

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.get("/health")

    assert asyncio.run(run()).status_code == 200
