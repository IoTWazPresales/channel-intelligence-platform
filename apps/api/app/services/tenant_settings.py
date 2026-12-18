"""Tenant settings: one row per tenant and key, written only by a user in the app.

There are no seeded defaults. A key with no row reads as the caller's ``default`` (for the
discovery schedule that is "off"). Keys are registered here with a validator, so a typo or
an unknown key is refused rather than stored.

Reads that gate an automatic run (``tenants_with_true``) fail closed: any error, including a
database that has not had migration 20261120_0064 applied, reads as "no tenant enabled".
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

KEY_DISCOVERY_SCHEDULE = "discovery.schedule_enabled"
KEY_MAP_TILEJSON = "map.tilejson_url"
KEY_MAP_GLYPHS = "map.glyphs_url"
KEY_MAP_ATTRIBUTION = "map.attribution"
KEY_TENANT_COUNTRY = "tenant.country"
KEY_TENANT_DOMAIN_ENDINGS = "tenant.domain_endings"
KEY_DISCOVERY_SEARCH_PROVIDERS = "discovery.search_providers"
KEY_DISCOVERY_SEARCH_OPTIONS = "discovery.search_options"
KEY_DISCOVERY_SEARXNG_URL = "discovery.searxng_url"
KEY_DISCOVERY_EXCLUDED_DOMAINS = "discovery.excluded_domains"
KEY_DISCOVERY_BROWSER_FALLBACK = "discovery.browser_fallback_enabled"
# How long after a scheduled run before another one may start. Required when the schedule is on.
KEY_DISCOVERY_RUN_DEBOUNCE_HOURS = "discovery.scheduled_run_debounce_hours"
# How long confirmations wait so one run covers a burst. Required when the schedule is on.
KEY_DISCOVERY_CONFIRM_COALESCE_SECONDS = "discovery.confirm_coalesce_seconds"
# Customers a steward added on the price matrix who are not reporting customers.
KEY_DISCOVERY_MATRIX_CUSTOMERS = "discovery.matrix_customer_ids"
# Optional language tag for Babel price parsing. Unset means price-parser, not a guessed locale.
KEY_TENANT_LOCALE = "tenant.locale"
KEY_LISTING_SCOPE = "listing_scope.settings"
KEY_DASHBOARD_JOB_DEFAULTS = "dashboard.job_defaults"
# Absent until a steward saves it. No weights, brands, or class tokens are seeded.
KEY_COMPETITION_COMPARABILITY = "competition.comparability"

# Keep ddg_lite readable for existing configurations. The adapter reports it unsupported:
# ddgs has one DuckDuckGo HTML backend, not an independent Lite fallback.
SEARCH_PROVIDER_IDS: tuple[str, ...] = ("ddg_html", "ddg_lite", "searxng", "ddgs_auto")
MAX_SEARCH_RESULTS = 10
# Country-language search region as ddgs uses it: za-en, us-en, wt-wt.
_SEARCH_REGION = re.compile(r"[A-Za-z]+-[A-Za-z]+")
MAX_DOMAIN_ENDINGS = 20
MAX_EXCLUDED_DOMAINS = 200
# Caps against a typo, not the value used when the tenant has not saved one.
MAX_DEBOUNCE_HOURS = 24 * 366
MAX_COALESCE_SECONDS = 24 * 60 * 60
MAX_MATRIX_CUSTOMERS = 200

_COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")
_DOMAIN_ENDING = re.compile(r"^\.[a-z0-9-]+(\.[a-z0-9-]+)*$")


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    raise ValueError("value must be true or false")


def _optional_text(value: Any, *, limit: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("value must be text or null")
    clean = value.strip()
    if not clean:
        return None
    if len(clean) > limit or any(ord(char) < 32 for char in clean):
        raise ValueError(f"value must be at most {limit} characters without control characters")
    return clean


def _map_url(value: Any) -> str | None:
    """Validate stored configuration only; the API never fetches these URLs."""
    clean = _optional_text(value, limit=2048)
    if clean is None:
        return None
    try:
        parsed = urlsplit(clean)
        valid = (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not parsed.fragment
            and not any(char.isspace() for char in clean)
        )
        # Accessing port also validates malformed/out-of-range ports.
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("use an absolute HTTP(S) URL without credentials or a fragment") from exc
    if not valid:
        raise ValueError("use an absolute HTTP(S) URL without credentials or a fragment")
    return clean


def _map_glyphs_url(value: Any) -> str | None:
    clean = _map_url(value)
    if clean is not None and ("{fontstack}" not in clean or "{range}" not in clean):
        raise ValueError("glyph URL must contain {fontstack} and {range}")
    return clean


def _map_attribution(value: Any) -> str | None:
    clean = _optional_text(value, limit=1000)
    if clean is not None and ("<" in clean or ">" in clean):
        raise ValueError("attribution must be plain text, without HTML")
    return clean


def _as_country(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != {"code", "name"}:
        raise ValueError('country must be an object with "code" and "name"')
    code = value["code"]
    name = value["name"]
    if not isinstance(code, str) or not _COUNTRY_CODE.fullmatch(code.strip()):
        raise ValueError("country code must be two capital letters")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64:
        raise ValueError("country name must be 1 to 64 characters")
    return {"code": code.strip(), "name": name.strip()}


def _as_domain_endings(value: Any) -> list[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_DOMAIN_ENDINGS:
        raise ValueError(f"give 1 to {MAX_DOMAIN_ENDINGS} domain endings")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("each domain ending must be text")
        ending = item.strip().lower()
        if not _DOMAIN_ENDING.fullmatch(ending):
            raise ValueError(f"domain ending {item!r} must start with a dot, for example .example")
        if ending not in out:
            out.append(ending)
    return out


def _as_search_providers(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > len(SEARCH_PROVIDER_IDS):
        raise ValueError(f"give at most {len(SEARCH_PROVIDER_IDS)} search providers")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or item.strip() not in SEARCH_PROVIDER_IDS:
            raise ValueError(f"search provider must be one of {', '.join(SEARCH_PROVIDER_IDS)}")
        if item.strip() not in out:
            out.append(item.strip())
    return out


def _as_search_options(value: Any) -> dict[str, Any]:
    """Explicit search policy; no seeded interval, timeout, result count or country.

    ``min_interval_seconds`` is the tenant's conservative minimum between guarded calls,
    including robots requests. A robots Crawl-delay may increase it. ddgs owns its internal
    requests, so this interval is enforced once at the library-call boundary.

    Only supported ddgs options are exposed. Transport internals, headers, impersonation
    and automatic backend selection cannot be overridden here.
    """
    required = {"min_interval_seconds", "max_results", "timeout_seconds"}
    allowed = required | {"region"}
    if not isinstance(value, dict) or not required <= set(value) or set(value) - allowed:
        raise ValueError(
            "search options require min_interval_seconds, max_results and timeout_seconds; "
            "region is optional"
        )

    interval = value["min_interval_seconds"]
    if (
        isinstance(interval, bool)
        or not isinstance(interval, (int, float))
        or not math.isfinite(interval)
        or interval <= 0
    ):
        raise ValueError("min_interval_seconds must be a finite positive number")

    maximum = value["max_results"]
    if (
        isinstance(maximum, bool)
        or not isinstance(maximum, int)
        or not 1 <= maximum <= MAX_SEARCH_RESULTS
    ):
        raise ValueError(f"max_results must be an integer from 1 to {MAX_SEARCH_RESULTS}")

    timeout = value["timeout_seconds"]
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise ValueError("timeout_seconds must be a positive integer")

    clean: dict[str, Any] = {
        "min_interval_seconds": float(interval),
        "max_results": maximum,
        "timeout_seconds": timeout,
    }
    if "region" in value:
        region = value["region"]
        if (
            not isinstance(region, str)
            or not region.strip()
            or len(region.strip()) > 64
            or any(character.isspace() for character in region.strip())
        ):
            raise ValueError("region must be a non-empty search-region code without whitespace")
        # ddgs engines split the region on "-" into country and language (brave, mojeek,
        # startpage, wikipedia); a bare "za" fails inside every one of them.
        if not _SEARCH_REGION.fullmatch(region.strip()):
            raise ValueError("region must be country-language, for example za-en")
        clean["region"] = region.strip().lower()  # ddgs google does not lowercase it
    return clean


def _as_https_base_url(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("the SearXNG address must be an https:// URL")
    text_value = value.strip()
    parts = urlsplit(text_value)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.query
        or parts.fragment
        or parts.username
    ):
        raise ValueError("the SearXNG address must be an https:// URL with no query string")
    return text_value.rstrip("/")


def _as_excluded_domains(value: Any) -> list[str]:
    from app.services.listing_capture.site_onboarding import normalize_domain

    if not isinstance(value, list) or len(value) > MAX_EXCLUDED_DOMAINS:
        raise ValueError(f"give at most {MAX_EXCLUDED_DOMAINS} excluded domains")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("each excluded domain must be text")
        host = normalize_domain(item)
        if host not in out:
            out.append(host)
    return out


LISTING_SCOPE_FIELDS = ("enabled", "recent_window_days", "recent_interval_days", "absent_days")
MAX_SCOPE_DAYS = 3650


def _scope_days(value: Any, name: str, low: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{name} must be a whole number of days")
    try:
        number = float(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a whole number of days") from exc
    if number != int(number) or not low <= int(number) <= MAX_SCOPE_DAYS:
        raise ValueError(f"{name} must be a whole number from {low} to {MAX_SCOPE_DAYS}")
    return int(number)


def _as_listing_scope(value: Any) -> dict[str, Any]:
    """All four fields are required: nothing is filled in for the tenant."""
    if not isinstance(value, dict):
        raise ValueError("listing scope must be an object")
    if set(value) != set(LISTING_SCOPE_FIELDS):
        raise ValueError(f"listing scope needs exactly: {', '.join(LISTING_SCOPE_FIELDS)}")
    clean = {
        "enabled": _as_bool(value["enabled"]),
        "recent_window_days": _scope_days(value["recent_window_days"], "recent_window_days", 1),
        "recent_interval_days": _scope_days(value["recent_interval_days"], "recent_interval_days", 1),
        "absent_days": _scope_days(value["absent_days"], "absent_days", 0),
    }
    if clean["absent_days"] >= clean["recent_window_days"]:
        raise ValueError("absent_days must be shorter than recent_window_days")
    return clean


def _as_debounce_hours(value: Any) -> float:
    """Hours between scheduled discovery runs. No default: unset stays unset."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or not 0 < float(value) <= MAX_DEBOUNCE_HOURS
    ):
        raise ValueError(
            f"hours between runs must be a number above 0 and at most {MAX_DEBOUNCE_HOURS}"
        )
    return float(value)


def _as_coalesce_seconds(value: Any) -> int:
    """Whole seconds to wait after a site confirm. No default: unset stays unset."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("confirm wait must be a whole number of seconds")
    if float(value) != int(value) or not 1 <= int(value) <= MAX_COALESCE_SECONDS:
        raise ValueError(f"confirm wait must be a whole number from 1 to {MAX_COALESCE_SECONDS}")
    return int(value)


def _as_matrix_customer_ids(value: Any) -> list[int]:
    if not isinstance(value, list) or len(value) > MAX_MATRIX_CUSTOMERS:
        raise ValueError(f"give at most {MAX_MATRIX_CUSTOMERS} customer ids")
    out: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
            raise ValueError("each customer id must be a positive integer")
        if item not in out:
            out.append(item)
    return out


def _as_locale(value: Any) -> str:
    """A Babel language tag the tenant saved. Nothing is assumed when this is unset."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("locale must be a known language tag")
    tag = value.strip().replace("-", "_")
    from babel import Locale
    from babel.core import UnknownLocaleError

    try:
        parsed = Locale.parse(tag)
    except (UnknownLocaleError, ValueError) as exc:
        raise ValueError("locale must be a known language tag") from exc
    return str(parsed)


def _as_dashboard_job_defaults(value: Any) -> dict[str, str]:
    """Job -> starter template key (Dashboard V2 "reset to my job default"). Only what the tenant chose."""
    from app.core.user_job import JOBS
    from app.services.dashboard_templates import TEMPLATE_BY_KEY

    if not isinstance(value, dict):
        raise ValueError("job defaults must be an object of job -> starter dashboard")
    clean: dict[str, str] = {}
    for job, key in value.items():
        if job not in JOBS:
            raise ValueError(f"unknown job: {job}")
        if not isinstance(key, str) or key not in TEMPLATE_BY_KEY:
            raise ValueError(f"unknown starter dashboard for {job}: {key}")
        clean[job] = key
    return clean


def _validate_competition_comparability(value: Any) -> Any:
    from app.services.competition.comparability import validate_comparability

    return validate_comparability(value)


# No map defaults or provider URLs are stored or supplied here.
# PMTiles is deliberately not registered until a client protocol implementation exists.
SETTING_VALIDATORS: dict[str, Callable[[Any], Any]] = {
    KEY_DISCOVERY_SCHEDULE: _as_bool,
    KEY_MAP_TILEJSON: _map_url,
    KEY_MAP_GLYPHS: _map_glyphs_url,
    KEY_MAP_ATTRIBUTION: _map_attribution,
    KEY_TENANT_COUNTRY: _as_country,
    KEY_TENANT_DOMAIN_ENDINGS: _as_domain_endings,
    KEY_DISCOVERY_SEARCH_PROVIDERS: _as_search_providers,
    KEY_DISCOVERY_SEARCH_OPTIONS: _as_search_options,
    KEY_DISCOVERY_SEARXNG_URL: _as_https_base_url,
    KEY_DISCOVERY_EXCLUDED_DOMAINS: _as_excluded_domains,
    KEY_DISCOVERY_BROWSER_FALLBACK: _as_bool,
    KEY_DISCOVERY_RUN_DEBOUNCE_HOURS: _as_debounce_hours,
    KEY_DISCOVERY_CONFIRM_COALESCE_SECONDS: _as_coalesce_seconds,
    KEY_DISCOVERY_MATRIX_CUSTOMERS: _as_matrix_customer_ids,
    KEY_TENANT_LOCALE: _as_locale,
    KEY_LISTING_SCOPE: _as_listing_scope,
    KEY_DASHBOARD_JOB_DEFAULTS: _as_dashboard_job_defaults,
    KEY_COMPETITION_COMPARABILITY: _validate_competition_comparability,
}


def _check_searxng_url_present(session: Session, tenant_id: str, clean: Any) -> None:
    if "searxng" in clean and get_setting(session, tenant_id, KEY_DISCOVERY_SEARXNG_URL) is None:
        raise ValueError(f"set {KEY_DISCOVERY_SEARXNG_URL} before adding searxng to the providers")


def _check_schedule_timings(session: Session, tenant_id: str, clean: Any) -> None:
    """Scheduled discovery cannot turn on until both timings are saved. No code fallback."""
    if clean is not True:
        return
    missing = [
        key
        for key in (KEY_DISCOVERY_RUN_DEBOUNCE_HOURS, KEY_DISCOVERY_CONFIRM_COALESCE_SECONDS)
        if get_setting(session, tenant_id, key) is None
    ]
    if missing:
        raise ValueError("set " + " and ".join(missing) + " before turning scheduled discovery on")


# key -> check that needs the tenant's other settings. Runs after the value validates.
CROSS_CHECKS: dict[str, Callable[[Session, str, Any], None]] = {
    KEY_DISCOVERY_SEARCH_PROVIDERS: _check_searxng_url_present,
    KEY_DISCOVERY_SCHEDULE: _check_schedule_timings,
}


def register_setting(key: str, validator: Callable[[Any], Any]) -> None:
    SETTING_VALIDATORS[key] = validator


def get_setting(session: Session, tenant_id: str, key: str, default: Any = None) -> Any:
    row = session.execute(
        text("SELECT value FROM tenant_setting WHERE tenant_id = :t AND key = :k"),
        {"t": tenant_id, "k": key},
    ).first()
    return default if row is None else row[0]


def list_settings(session: Session, tenant_id: str) -> dict[str, Any]:
    rows = session.execute(
        text("SELECT key, value FROM tenant_setting WHERE tenant_id = :t ORDER BY key"),
        {"t": tenant_id},
    ).all()
    return {str(r[0]): r[1] for r in rows}


def set_setting(session: Session, tenant_id: str, key: str, value: Any, *, actor: str | None) -> Any:
    validator = SETTING_VALIDATORS.get(key)
    if validator is None:
        raise ValueError(f"unknown setting: {key}")
    clean = validator(value)
    cross_check = CROSS_CHECKS.get(key)
    if cross_check is not None:
        cross_check(session, tenant_id, clean)
    session.execute(
        text(
            "INSERT INTO tenant_setting (tenant_id, key, value, updated_by) "
            "VALUES (:t, :k, CAST(:v AS jsonb), :a) "
            "ON CONFLICT (tenant_id, key) DO UPDATE "
            "SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()"
        ),
        {"t": tenant_id, "k": key, "v": json.dumps(clean), "a": actor},
    )
    return clean


def tenants_with_true(session: Session, key: str) -> list[str]:
    """Tenants whose setting ``key`` is exactly true. Fails closed: any error gives no tenants."""
    try:
        with session.begin_nested():
            rows = session.execute(
                text(
                    "SELECT tenant_id FROM tenant_setting "
                    "WHERE key = :k AND value = 'true'::jsonb ORDER BY tenant_id"
                ),
                {"k": key},
            ).all()
        return [str(r[0]) for r in rows]
    except Exception:
        logger.exception("tenant setting %s unreadable; treating it as off for every tenant", key)
        return []
