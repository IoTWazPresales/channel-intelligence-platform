"""P3-2 query result cache — process-local TTL + optional Redis."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 60

_lock = threading.Lock()
_store: dict[str, tuple[float, dict[str, Any]]] = {}
_redis_client: Any | None = None
_redis_checked = False


def _try_redis() -> Any | None:
    """Best-effort Redis; never required for local in-process topology."""
    global _redis_client, _redis_checked
    if _redis_checked:
        return _redis_client
    _redis_checked = True
    try:
        from app.core.config import settings

        import redis

        client = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=0.5)
        client.ping()
        _redis_client = client
    except Exception:
        logger.debug("query cache: Redis unavailable; using process-local only", exc_info=True)
        _redis_client = None
    return _redis_client


def _my_account_ids() -> list[int] | None:
    from app.core.my_accounts import request_my_account_ids

    ids = request_my_account_ids.get()
    if not ids:
        return None
    return sorted(ids)


def _tenant_rules(tenant_id: str) -> dict[str, Any]:
    """Tenant settings that change a figure. Part of every key: the store is shared between processes,
    so clearing it in the process that saves a setting is not enough."""
    from app.services.commercial_tenant_profile import claims_back_negative_support

    return {"claim_back_negative_support": claims_back_negative_support(tenant_id)}


def cache_key(
    *,
    tenant_id: str,
    metric: str,
    grains: list[str],
    filters: dict[str, Any],
    catalog_version: int,
    period_grain: str | None = None,
) -> str:
    from app.core.product_line_scope import request_product_lines, request_role, scope_csv

    canonical = {
        "tenant_id": tenant_id,
        "metric": (metric or "").strip().lower(),
        "grains": sorted(str(g).strip().lower() for g in grains if str(g).strip()),
        "filters": _canonicalize_filters(filters),
        "catalog_version": int(catalog_version),
        "period_grain": (str(period_grain).strip().lower() if period_grain else None),
        # Row security filters the facts by the request's product lines and role (D-0056), so a
        # result cached under one scope (an admin, an unscoped schedule run) must never serve another.
        "product_lines": scope_csv(request_product_lines.get()),
        "role": request_role.get(),
        "my_account_ids": _my_account_ids(),
        "tenant_rules": _tenant_rules(tenant_id),
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"cip:query:v3:{digest}"


def cache_key_v2(*, tenant_id: str, request: dict[str, Any], catalog_version: str, calendar: dict[str, Any] | None = None) -> str:
    """Key for a v2 (model compiler) query: the WHOLE canonical request plus tenant, model and
    catalog version, product-line scope and role. Distinct prefix, so it never meets a v1 key."""
    from app.core.product_line_scope import request_product_lines, request_role, scope_csv

    canonical = {
        "tenant_id": tenant_id,
        "request": request,
        "catalog_version": str(catalog_version),
        "product_lines": scope_csv(request_product_lines.get()),
        "role": request_role.get(),
        "my_account_ids": _my_account_ids(),
        "tenant_rules": _tenant_rules(tenant_id),
    }
    if calendar is not None:
        canonical["calendar"] = calendar
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"cip:query:model:v1:{digest}"


def _canonicalize_filters(filters: dict[str, Any] | None) -> dict[str, Any]:
    if not filters:
        return {}
    out: dict[str, Any] = {}
    for k in sorted(filters.keys()):
        v = filters[k]
        # Blank/null inputs may be invalid for a handler. Keeping them distinct
        # prevents a warmed unfiltered result from bypassing that refusal.
        out[str(k)] = v
    return out


def get_cached(key: str) -> dict[str, Any] | None:
    now = time.monotonic()
    with _lock:
        entry = _store.get(key)
        if entry is not None:
            expires_at, payload = entry
            if expires_at > now:
                return dict(payload)
            _store.pop(key, None)

    client = _try_redis()
    if client is None:
        return None
    try:
        raw = client.get(key)
        if not raw:
            return None
        payload = json.loads(raw)
        if isinstance(payload, dict):
            # Warm local from Redis
            with _lock:
                _store[key] = (now + DEFAULT_TTL_SECONDS, dict(payload))
            return payload
    except Exception:
        logger.debug("query cache redis get failed", exc_info=True)
    return None


def set_cached(key: str, payload: dict[str, Any], *, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> None:
    expires_at = time.monotonic() + max(1, int(ttl_seconds))
    with _lock:
        _store[key] = (expires_at, dict(payload))

    client = _try_redis()
    if client is None:
        return
    try:
        client.setex(key, max(1, int(ttl_seconds)), json.dumps(payload, default=str))
    except Exception:
        logger.debug("query cache redis set failed", exc_info=True)


def clear_query_cache() -> None:
    """Test helper."""
    with _lock:
        _store.clear()
    from app.query.shared_reads import clear_shared_reads

    clear_shared_reads()
    global _redis_checked, _redis_client
    _redis_checked = False
    _redis_client = None
