"""One heavy read shared by the widget calls that need it.

A dashboard with six widgets sends six ``POST /query/execute`` calls at once. The query result
cache is keyed per metric, so six metrics over the same filters each re-ran the same heavy read
(the plan-vs-executed read model for every A1 metric, the portfolio roll-up for every A2 metric)
and each waited behind the others. Here the read is shared: concurrent callers wait for one load,
and a finished load is reused for the query cache's own TTL, so a result is never older than the
cached query results it feeds.

The key carries the tenant, the read's arguments and the request scope (product lines, role,
My accounts) that row security applies, so a read made under one scope never serves another.
A load that fails for one caller (its session went away) is retried once on another caller's
session, and that retry is shared too. A load that ran into the statement timeout is not retried
here: running it again at once is what makes a busy database slower.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any

from app.query.cache import DEFAULT_TTL_SECONDS, _tenant_rules
from app.services.brief_swr_cache import StaleWhileRevalidate

# No stale serving: the same freshness the query result cache already promises.
_SHARED = StaleWhileRevalidate(fresh_seconds=DEFAULT_TTL_SECONDS, stale_seconds=DEFAULT_TTL_SECONDS)
# Slow reads that move with imports, not clicks. Never older than this.
LONG_TTL_SECONDS = 300
_SHARED_LONG = StaleWhileRevalidate(fresh_seconds=LONG_TTL_SECONDS, stale_seconds=LONG_TTL_SECONDS)
# Only loads in flight: for answers that already have their own result cache.
_IN_FLIGHT = StaleWhileRevalidate(fresh_seconds=0, stale_seconds=0)


def is_statement_timeout(exc: BaseException) -> bool:
    """The database stopped the statement at its time limit (SQLSTATE 57014)."""
    orig = getattr(exc, "orig", None)
    for e in (exc, orig, getattr(orig, "__cause__", None)):
        if e is not None and "57014" in (getattr(e, "sqlstate", None), getattr(e, "pgcode", None)):
            return True
    return False


def _scope() -> dict[str, Any]:
    from app.core.my_accounts import request_my_account_ids
    from app.core.product_line_scope import request_product_lines, request_role, scope_csv

    ids = request_my_account_ids.get()
    return {
        "product_lines": scope_csv(request_product_lines.get()),
        "role": request_role.get(),
        "my_account_ids": sorted(ids) if ids else None,
    }


def request_scope_key() -> tuple[Any, ...]:
    """The request scope as a hashable key part, for caches that keep their own keys."""
    s = _scope()
    return (s["product_lines"], s["role"], tuple(s["my_account_ids"] or ()))


def _key(namespace: str, args: dict[str, Any], tenant_id: str) -> str:
    raw = json.dumps(
        {"ns": namespace, "tenant_id": tenant_id, "args": args, "scope": _scope(), "rules": _tenant_rules(tenant_id)},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def shared_read(
    namespace: str,
    args: dict[str, Any],
    tenant_id: str,
    compute: Callable[[], Awaitable[Any]],
    *,
    reuse: bool = True,
    keep: str = "short",
) -> Any:
    """Return ``compute()``, sharing one load between callers with the same tenant, scope and args.

    The result is handed to every caller as is: callers must treat it as read-only.
    ``reuse=False`` (a query that asked to skip its cache) loads again and replaces the shared
    value, so a later reader is not served the figure the recompute just replaced.
    ``keep``: ``short`` (the query cache's TTL), ``long`` (five minutes) or ``flight`` (only while it
    is being worked out, for an answer that has its own cache).
    """
    store = {"short": _SHARED, "long": _SHARED_LONG, "flight": _IN_FLIGHT}[keep]
    key = _key(namespace, args, tenant_id)
    if not reuse:
        value = await compute()
        store.put(key, value)
        return value
    try:
        return await store.get(key, compute)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - the shared load ran on another caller's session
        if is_statement_timeout(exc):
            raise
        return await store.get(key, compute)


def clear_shared_reads() -> None:
    """Test helper."""
    for store in (_SHARED, _SHARED_LONG, _IN_FLIGHT):
        store.clear()
