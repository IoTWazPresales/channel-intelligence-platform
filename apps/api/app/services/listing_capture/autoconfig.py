"""Fill empty listing-site configuration from each reporting customer's own data.

On the customer's own site (the general HTML reader), discovery writes that customer's
name as the first-party seller when the site does not already name one. An existing
first-party name is kept and becomes the seller identity, so own stock stays Own.
It is not typed on Sites & sellers. A buy-box site keeps whatever seller names the seed already has.
A customer's stored seller identity is never re-derived. Each customer's identity comes from
that customer only: on a site where another customer already has one, the site-wide
first-party name is neither reused nor filled.

A reporting customer is ``customer_report_config.reports_expected`` and not merged away
(``app.services.customer_reporting``). The site key is
``feed_profile_json.listing_seed.marketplace`` when that seed names one, otherwise each
distinct ``customer_listing.marketplace`` for that customer. Nothing here names a site.
Steward-filled columns are left as they are. The beat task and the steward endpoint pass
an HTTP getter; callers that pass none do not fetch. The beat runs this daily at 05:20 UTC.
The listing-capture poll runs every 30 minutes.

A customer whose adapter is still unconfigured and who also has no seller names or ids is
reported with both ``needs_details_pattern`` and ``no_seller_data`` (in both buckets).

Seed shape (all optional, all data)::

    feed_profile_json.listing_seed = {
        "marketplace": "<site key>",
        "seller_names": ["<seller>"],
        "seller_ids": ["<id>"],
        "seller": {"names": ["<seller>"], "ids": ["<id>"]},
        "site": {
            "domain": "<host, no scheme>",
            "example_urls": ["https://host/p/1"],
            "adapter_key": "html_page" | "rest_buybox_json",
            "product_url_pattern": "https://host/p/{page_id}",
            "page_id_pattern": "...one capture group...",
            "search_url_pattern": "https://host/s?q={query}",
            "details_url_pattern": "https://host/d/{page_id}",
            "first_party_seller": "<seller>",
            "rate_limit_seconds": 5,
            "display_name": "<label used only when the site row is created>"
        }
    }

``domain`` and ``example_urls`` are recorded by the steward onboarding path. They are
not site columns. A pattern is copied into an empty column; a filled column is left.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Callable

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, selectinload

from app.models.customer_report_config import CustomerReportConfig
from app.models.cst_listing_seed import CstListingSeed
from app.models.dimensions import DimCustomer, DimProduct
from app.models.listing_capture import CustomerListing
from app.models.listing_site import ListingSite
from app.services.customer_reporting import reporting_customer_clauses
from app.services.listing_capture.adapters import SiteConfig, configured_adapter
from app.services.listing_capture.adapters.html_page import ADAPTER_KEY as HTML_PAGE_ADAPTER
from app.services.listing_capture.identity import corroboration, page_facts_from_html
from app.services.listing_capture.registry import POLLED_LISTING_STATUSES, not_configured_reason
from app.services.listing_capture.site_pause import (
    RUN_AUTOCONFIGURE,
    RUN_POLL,
    load_run_state,
    save_run_state,
    try_load_run_state,
)
from app.services.listing_capture.sites import (
    INFERRED_SELLER_ACTOR,
    create_site,
    set_site_seller,
    site_config_from_row,
    update_site,
)
from app.services.listing_capture.url_pattern import derive_listing_url_pattern

logger = logging.getLogger(__name__)

AUTOCONFIG_ACTOR = "listing-autoconfigure"
LOCK_NAMESPACE = "listing_capture.autoconfigure_sites"
REASON_NO_SITE_KEY = "no_site_key"
REASON_NO_SELLER = "no_seller_data"
REASON_NEEDS_PATTERN = "needs_details_pattern"
REASON_SELLER_SEED = "seller_seed_invalid"
REASON_FAILED = "autoconfigure_failed"
OUTCOME_CONFIGURED = "configured"
OUTCOME_EXCLUDED = "excluded"
OUTCOME_NEEDS_PATTERN = "needs_pattern"
NOT_POLLED_NO_READER = "no_reader_configured"

_FILLABLE = (
    "adapter_key",
    "product_url_pattern",
    "page_id_pattern",
    "search_url_pattern",
    "details_url_pattern",
    "first_party_seller",
    "rate_limit_seconds",
)
_HttpGet = Callable[[str], tuple[int, str]]


def _next_start_tenant(order: list[str], cut_short: list[str]) -> str:
    """Where the next scheduled run starts, given this run's tenant order and the tenants
    whose discovery the shared budget cut short (in run order).

    Nothing cut short: no saved start. Otherwise the first cut-short tenant after this run's
    starting tenant; when only the starting tenant was cut short, the tenant after it. The
    start therefore moves forward round the tenant cycle on every interrupted run.
    """
    if not cut_short or not order:
        return ""
    later = [tid for tid in order[1:] if tid in cut_short]
    if later:
        return later[0]
    return order[1] if len(order) > 1 else order[0]


def autoconfigure_sites(
    session: Session,
    *,
    tenant_id: str | None = None,
    tenant_ids: list[str] | None = None,
    http_get: _HttpGet | None = None,
    run_store=None,
    time_limit_seconds: float | None = None,
    customer_id: int | None = None,
    site_key: str | None = None,
    product_limit: int = 25,
) -> dict[str, Any]:
    """Discover product pages and fill listing sites under one advisory lock.

    ``tenant_id`` limits the run to one tenant. The beat task passes none and walks every
    tenant that has a reporting customer, filtering every read and write by that tenant.

    ``run.sites`` in the report is the per-site state after the run (listings the poll will skip
    as not configured, the empty columns, each probe's outcome). A site that still has no
    reader and has due listings is logged at WARNING, and the summary is kept as the
    tenant's latest autoconfigure run for capture health.
    Both the scheduled job and the steward POST use this service. Discovery only
    proposes listings; registration still requires a steward's confirmation.

    Every request (discovery and the reader probe) goes through the shared per-site fetch
    policy: site spacing across customers, the 403/429 pause, and a time budget per phase
    (``time_limit_seconds``; default the 10-minute run budget, the steward POST passes a
    short one). Work cut short resumes on the next run. ``customer_id`` and ``site_key``
    limit a confirm run to that pair, which then keeps the whole budget.
    """
    from app.services.listing_capture import discovery as discovery_module

    from app.services.listing_capture.discovery import discover_reporting_customers
    from app.services.listing_capture.observation import listing_live_fetch_enabled
    live = listing_live_fetch_enabled()
    fetch_get = http_get if live else None
    policy = discovery_module.default_fetch_policy() if fetch_get is not None else None
    if policy is not None and time_limit_seconds is not None:
        policy.time_limit_seconds = float(time_limit_seconds)
    _advisory_lock(session)
    entries: list[dict[str, Any]] = []
    tenants = (
        [str(t) for t in tenant_ids] if tenant_ids is not None else _tenant_ids(session, tenant_id)
    )
    # A scheduled run (every tenant) shares one discovery budget, so the tenants rotate:
    # the next run starts at the first tenant after this run's starting tenant whose
    # discovery the budget cut short. If only the starting tenant was cut short, the next
    # run still moves on one tenant, so a tenant that is cut short on every run cannot keep
    # the first place; its own customer/site rotation resumes when its turn comes round.
    rotate_tenants = tenant_id is None and policy is not None
    order = list(tenants)
    if rotate_tenants:
        start = str(
            (load_run_state(TENANT_ROTATION_KEY, store=run_store) or {}).get("tenant_id") or ""
        )
        if start in order:
            at = order.index(start)
            order = order[at:] + order[:at]
    found_by_tenant: dict[str, list[dict[str, Any]]] = {}
    entries_by_tenant: dict[str, list[dict[str, Any]]] = {}
    cut_short: list[str] = []
    scheduled_discovery = tenant_ids is not None
    if scheduled_discovery:
        # Each tenant's saved debounce is measured from this moment
        # (autoconfig_schedule.run_startup_autoconfigure reads the same record).
        from app.services.listing_capture.autoconfig_schedule import note_scheduled_run
    for tid in order:
        if scheduled_discovery:
            note_scheduled_run(tenant_id=tid, store=run_store)
        if scheduled_discovery and live:
            # The scheduled step rolls back its read-only preview and commits its own Apply. Save
            # what the previous tenant in this run already wrote first (a rollback would discard
            # it), and take the advisory lock again afterwards (ending the transaction releases it).
            session.commit()
            try:
                from app.services.listing_capture.web_discovery import scheduled as wd_scheduled

                wd_scheduled.run_scheduled_reporting_discovery(session, tenant_id=tid)
            except Exception:
                logger.exception(
                    "listing autoconfigure: scheduled web discovery failed for %s", tid
                )
                session.rollback()
            _advisory_lock(session)
        found = discover_reporting_customers(
            session,
            tenant_id=tid,
            http_get=fetch_get,
            run_store=run_store,
            fetch_policy=policy,
            only_customer_id=customer_id,
            only_site_key=site_key,
            **({} if product_limit == 25 else {"product_limit": product_limit}),
        )
        found_by_tenant[tid] = found["customers"]
        if any(discovery_module._time_limited(row) for row in found["customers"]):
            cut_short.append(tid)
        probe_policy = policy.fork() if policy is not None else None
        entries_by_tenant[tid] = _configure_tenant(
            session,
            tid,
            http_get=fetch_get,
            policy=probe_policy,
            run_store=run_store,
            only_customer_id=customer_id,
            only_site_key=site_key,
        )
    if rotate_tenants:
        save_run_state(
            TENANT_ROTATION_KEY,
            {"tenant_id": _next_start_tenant(order, cut_short)},
            store=run_store,
        )
    discovery: list[dict[str, Any]] = []
    for tid in tenants:
        discovery.extend(found_by_tenant.get(tid, []))
        entries.extend(entries_by_tenant.get(tid, []))
    report = _bucket(entries)
    report["discovery"] = {"customers": discovery}
    report["live_fetch_disabled"] = not live
    # A dict, not a top-level list: the top-level lists are the customer buckets.
    report["run"] = {"sites": []}
    for tid in tenants:
        summary = _site_run_summary(session, tid, entries, found_by_tenant.get(tid, []))
        merged = _merge_site_run_summary(tid, summary, entries, found_by_tenant.get(tid, []), run_store)
        report["run"]["sites"].extend(merged if merged is not None else summary)
        _warn_unconfigured(summary)
        if merged is None:
            logger.warning(
                "listing autoconfigure: kept the previous run records for tenant %s because they could not be read",
                tid,
            )
            continue
        saved_pairs = _save_pair_setup(
            tid, summary, entries, found_by_tenant.get(tid, []), run_store, session=session
        )
        if not saved_pairs:
            logger.warning(
                "listing autoconfigure: kept the previous pair setup records for tenant %s because they could not be read",
                tid,
            )
            continue
        save_run_state(
            run_state_key_autoconfigure(tid),
            {
                "finished_at": datetime.now(UTC).isoformat(),
                "tenant_id": tid,
                "live_fetch_disabled": not live,
                "sites": merged,
            },
            store=run_store,
        )
    return report


TENANT_ROTATION_KEY = "discovery:tenant-rotation"


def run_state_key_autoconfigure(tenant_id: str) -> str:
    return f"{RUN_AUTOCONFIGURE}:{tenant_id}"


SETUP_REASON = {
    "no_search_url": "No search page found",
    "no_site_key": "No site key for this customer",
    "not_found_on_site": "No product pages found",
    "no_barcode_or_model_match": "Page did not match the product",
    "site_paused": "Site blocks automated checks",
    "http_status_not_200": "Site blocks automated checks",
    "no_listing_with_product_and_url": "Listings are not linked to products",
    "no_catalogue_products": "No stocked products to search",
    "no_live_fetch": "Live page reads are off",
    "reader_not_configured": "Page reader is not set yet",
    "capture_incomplete": "Page read but no price",
    "no_price": "Page read but no price",
    "ambiguous": "More than one product page matched",
    "no_barcode_or_model": "Product has no barcode or model to search",
    "time_limit": "The search ran out of time",
    "robots_blocked": "robots.txt blocks this path",
    "fetch_error": "The page could not be read",
    "empty_body": "The page could not be read",
    "product_not_found": "The linked product is missing",
    "no_seller_data": "No seller is saved for this site",
    "needs_details_pattern": "The page reader still needs a details pattern",
    "seller_seed_invalid": "The saved seller could not be read",
    "discovery_failed": "The site search failed",
    "rendered_page_only": "The rendered page matched, but prices need details JSON the reader can poll",
    "details_json_unreadable": "The details JSON could not be read by the buy-box reader",
    "details_json_not_on_two_listings": "Details JSON did not match two listings",
    "details_json_ambiguous": "More than one details JSON pattern matched",
    "needs_browser": "A browser is needed to read this site's product pages",
    "bot_check": "This site asks for a human check",
    "script_page": "Product pages arrive without the product",
    "reader_setup_not_run": "Reader setup has not run yet",
    "links_need_confirm": "Product pages found. Confirm the links to start reading prices.",
    "shared_review_pending": "A product-page review is already pending for this shared site",
    "previously_decided": "A previous review decision prevents this link",
    "seller_seed_invalid": "The saved seller could not be read",
}

SETUP_NEXT_ACTION = {
    "no_search_url": "Set up the reader again, or add listing URLs for this site.",
    "no_site_key": "Confirm a site for this customer.",
    "not_found_on_site": "Set up the reader again, or add the product page URL by hand.",
    "no_barcode_or_model_match": "Open the listing and check that the page is the right product.",
    "site_paused": "Wait until the pause ends, then set up the reader again.",
    "http_status_not_200": "Wait until the site answers again, then set up the reader again.",
    "no_listing_with_product_and_url": "Link each listing to a product, then set up the reader again.",
    "no_catalogue_products": "Load stock for this customer, then set up the reader again.",
    "no_live_fetch": "Turn live page reads on, then set up the reader again.",
    "reader_not_configured": "Set up the reader.",
    "capture_incomplete": "Open the product page and check that price, seller and stock are shown.",
    "no_price": "Open the product page and check that a price is shown.",
    "ambiguous": "Review the matching product pages and keep one.",
    "no_barcode_or_model": "Add a barcode or model on the product, then set up the reader again.",
    "time_limit": "Set up the reader again so the search can continue.",
    "robots_blocked": "robots.txt blocks the path CIP needs. CIP will not fetch it.",
    "fetch_error": "Set up the reader again after the page can be read.",
    "empty_body": "Set up the reader again after the page can be read.",
    "product_not_found": "Link the listing to a product that is still in the catalogue.",
    "no_seller_data": "Save the seller for this site, then set up the reader again.",
    "needs_details_pattern": "Set up the reader again so the details pattern can be learned.",
    "seller_seed_invalid": "Correct the saved seller, then set up the reader again.",
    "discovery_failed": "Set up the reader again.",
    "rendered_page_only": "This site needs a details feed the reader can poll. CIP cannot poll a rendered page.",
    "details_json_unreadable": "Set up the reader again after the details JSON can be read.",
    "details_json_not_on_two_listings": "Link a second listing, then set up the reader again.",
    "details_json_ambiguous": "Review the details JSON matches and keep one pattern.",
    "needs_browser": "A browser is needed to read this site. Set up the reader again on a host that can render pages.",
    "bot_check": "CIP will not complete a human check. Set up the reader again after the site serves product pages.",
    "script_page": "CIP cannot read price, seller or stock from these pages. Set up the reader again after the site serves the product.",
    "reader_setup_not_run": "Set up the reader.",
    "links_need_confirm": "Confirm the product-page links to start reading prices.",
    "shared_review_pending": "Resolve the existing link review, then run discovery again for this customer and site.",
    "previously_decided": "Review the existing decision before retrying this link.",
}


def setup_reason_text(code: str | None) -> str | None:
    if not code:
        return None
    return SETUP_REASON.get(str(code), str(code).replace("_", " "))


def setup_next_action(code: str | None) -> str | None:
    if not code:
        return None
    return SETUP_NEXT_ACTION.get(str(code), "Set up the reader again.")


def pair_setup_index_key(tenant_id: str) -> str:
    return f"{run_state_key_autoconfigure(tenant_id)}:pairs"


def pair_setup_id(customer_id: int, site_key: str) -> str:
    return f"{int(customer_id)}:{site_key}"


def _site_run_summary(
    session: Session,
    tenant_id: str,
    entries: list[dict[str, Any]],
    discovery: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Per site after this run: configured, unpolled listings, missing columns, probe outcomes."""
    probes: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        if entry.get("tenant_id") != tenant_id or not entry.get("site_key"):
            continue
        if entry.get("probe") is None:
            continue
        found = {"customer_id": entry["customer_id"], **entry["probe"]}
        probes.setdefault(str(entry["site_key"]), []).append(found)
    discovery_reasons: dict[str, list[str]] = {}
    proposed: dict[str, int] = {}
    for customer in discovery or []:
        for site in customer.get("sites") or []:
            key = str(site.get("site_key") or "")
            if not key:
                continue
            if site.get("reason"):
                discovery_reasons.setdefault(key, []).append(str(site["reason"]))
            proposed[key] = proposed.get(key, 0) + int(site.get("proposed_listings") or 0)
    rows = []
    touched = set(probes) | set(discovery_reasons) | set(proposed)
    for entry in entries:
        if entry.get("tenant_id") == tenant_id and entry.get("site_key"):
            touched.add(str(entry["site_key"]))
    for customer in discovery or []:
        for site in customer.get("sites") or []:
            key = str(site.get("site_key") or "")
            if key:
                touched.add(key)
    for row in _site_health(session, tenant_id):
        key = row["site_key"]
        ran = key in touched
        reason_code = _setup_reason_code_for(
            configured=bool(row["configured"]),
            listings_due=int(row["listings_due"]),
            discovery_reasons=discovery_reasons.get(key, []),
            probes=probes.get(key, []),
            proposed_listings=proposed.get(key, 0),
            ran=ran,
        )
        rows.append(
            {
                "tenant_id": tenant_id,
                **row,
                "probes": probes.get(key, []),
                "discovery_reasons": discovery_reasons.get(key, []),
                "proposed_listings": proposed.get(key, 0),
                "ran": ran,
                "setup_reason_code": reason_code,
                "setup_reason": setup_reason_text(reason_code) if reason_code else None,
                "next_action": setup_next_action(reason_code) if reason_code else None,
            }
        )
    return rows


def _setup_reason_code_for(
    *,
    configured: bool,
    listings_due: int,
    discovery_reasons: list[str],
    probes: list[dict[str, Any]],
    proposed_listings: int,
    ran: bool,
) -> str | None:
    if configured:
        if proposed_listings > 0 and listings_due <= 0:
            return "links_need_confirm"
        return None
    if "seller_seed_invalid" in discovery_reasons:
        return "seller_seed_invalid"
    if not ran:
        return "reader_setup_not_run"
    if proposed_listings > 0 and listings_due <= 0:
        return "links_need_confirm"
    discovery_stop = next(
        (
            str(code)
            for code in discovery_reasons
            if code and str(code) != "reader_not_configured"
        ),
        None,
    )
    probe_reasons = [
        str(probe.get("reason") or "")
        for probe in probes
        if str(probe.get("reason") or "") not in {"", "adapter_already_set", "corroborated"}
    ]
    unlinked_only = bool(probe_reasons) and all(
        reason == "no_listing_with_product_and_url" for reason in probe_reasons
    )
    # Listing URLs already exist. A missing search page is not the step a person must take.
    if listings_due > 0 and unlinked_only:
        return "no_listing_with_product_and_url"
    if discovery_stop and not probe_reasons:
        return discovery_stop
    if listings_due > 0:
        for reason in probe_reasons:
            return reason
    for code in discovery_reasons:
        if code == "reader_not_configured" and listings_due > 0:
            continue
        if code:
            return str(code)
    for probe in probes:
        reason = str(probe.get("reason") or "")
        if reason and reason not in {"adapter_already_set", "corroborated"}:
            return reason
    if listings_due <= 0:
        return "not_found_on_site"
    return "reader_not_configured"


def _setup_reason_for(
    *,
    configured: bool,
    listings_due: int,
    discovery_reasons: list[str],
    probes: list[dict[str, Any]],
    proposed_listings: int,
    ran: bool,
) -> str | None:
    code = _setup_reason_code_for(
        configured=configured,
        listings_due=listings_due,
        discovery_reasons=discovery_reasons,
        probes=probes,
        proposed_listings=proposed_listings,
        ran=ran,
    )
    return setup_reason_text(code) if code else None


def _first_probe_reason(probes: list[dict[str, Any]]) -> str | None:
    for probe in probes:
        reason = str(probe.get("reason") or "")
        if reason and reason not in {"adapter_already_set", "corroborated"}:
            return setup_reason_text(reason)
    return None


def _probe_text(probe: dict[str, Any]) -> str:
    status = probe.get("status")
    suffix = f" (HTTP {status})" if status else ""
    return f"customer {probe.get('customer_id')}: {probe.get('reason')}{suffix}"


def _warn_unconfigured(summary: list[dict[str, Any]]) -> None:
    for site in summary:
        if site["configured"] or int(site["skipped_not_configured"]) <= 0:
            continue
        logger.warning(
            "listing autoconfigure: site %s (tenant %s) still has no reader: "
            "%s listings not polled (missing: %s; probe: %s)",
            site["site_key"],
            site["tenant_id"],
            site["skipped_not_configured"],
            ", ".join(site["missing_fields"]) or "unknown",
            "; ".join(_probe_text(p) for p in site["probes"]) or "not run",
        )


def capture_health(session: Session, *, tenant_id: str, run_store=None) -> dict[str, Any]:
    """Read-only capture posture for one tenant. Does not fetch and does not write.

    ``not_polled`` lists each site whose due listings the poll skips because it has no
    reader (with the empty columns and the latest probe outcome). ``last_poll_run`` and
    ``last_autoconfigure_run`` are the latest run records for this tenant (None when no run
    has been kept yet).
    """
    tid = str(tenant_id)
    entries = _configure_tenant(session, tid, http_get=None, apply=False)
    sites = _site_health(session, tid)
    from app.services.listing_capture.coverage import customer_coverage

    coverage = customer_coverage(session, tid)
    skipped = {
        row["site_key"]: row["skipped_not_configured"]
        for row in sites
        if int(row["skipped_not_configured"]) > 0
    }
    last_poll = _last_poll_run(tid, run_store)
    last_auto = _last_autoconfigure_run(tid, run_store)
    from app.core.product_line_scope import ALL_PRODUCT_LINES, request_product_lines

    scope = request_product_lines.get()
    restricted = scope is not None and scope != ALL_PRODUCT_LINES
    queryable = isinstance(session, Session) or (
        callable(getattr(session, "execute", None)) and callable(getattr(session, "scalars", None))
    )
    pair_listing_ids, due_by_pair, proposed_by_pair, dead_by_pair = (
        _visible_pair_work(session, tid) if queryable else ({}, {}, {}, {})
    )
    if restricted:
        # Historical site-wide summaries have no listing denominator from which
        # caller-visible counts can be recovered. Do not publish their totals.
        if last_poll:
            last_poll = {"finished_at": last_poll.get("finished_at"), "listings_not_polled": None}
        if last_auto:
            last_auto = {"tenant_id": tid, "finished_at": last_auto.get("finished_at"), "sites": []}
    last_sites = {s["site_key"]: s for s in (last_auto or {}).get("sites") or []}
    loaded_pairs = _load_pair_setup(tid, run_store)
    pair_setup = dict(loaded_pairs or {})
    from app.services.listing_capture.activation import pending_activations

    pending_by_pair: dict[str, int] = {}
    for item in pending_activations(session, tid):
        key = pair_setup_id(item["customer_id"], item["site_key"])
        row = pair_setup.setdefault(key, {"tenant_id": tid, "customer_id": item["customer_id"],
                                         "site_key": item["site_key"]})
        pending_by_pair[key] = pending_by_pair.get(key, 0) + 1
    if queryable:
        for key in set(due_by_pair) | set(proposed_by_pair):
            customer_id, site_key = key.split(":", 1)
            pair_setup.setdefault(key, {"tenant_id": tid, "customer_id": int(customer_id), "site_key": site_key})
        if restricted:
            visible_keys = set(pair_listing_ids) | set(due_by_pair) | set(proposed_by_pair) | set(pending_by_pair)
            pair_setup = {
                key: _project_pair_setup(pair, pair_listing_ids.get(key, set()), due_by_pair.get(key, 0), proposed_by_pair.get(key, 0))
                for key, pair in pair_setup.items()
                if key in visible_keys
            }
            pending_by_pair = {key: count for key, count in pending_by_pair.items() if key in visible_keys}
    pair_setup, continuation_unavailable = _merge_pair_continuations(
        tid, pair_setup, run_store,
        visible_ids=pair_listing_ids if restricted else None,
        visible_due=due_by_pair,
        visible_pending=pending_by_pair if queryable else None,
    )
    if restricted and queryable:
        visible_keys = set(pair_listing_ids) | set(due_by_pair) | set(proposed_by_pair) | set(pending_by_pair)
        pair_setup = {key: pair for key, pair in pair_setup.items() if key in visible_keys}
    probes = {key: site.get("probes") or [] for key, site in last_sites.items()}
    sites = [
        _health_site_setup(
            row,
            last_site=last_sites.get(row["site_key"]),
            last_auto=last_auto,
            probes=probes.get(row["site_key"], []),
        )
        for row in sites
    ]
    not_polled = [
        {
            "site_key": row["site_key"],
            "site_id": row["site_id"],
            "listings": row["skipped_not_configured"],
            "reason": NOT_POLLED_NO_READER,
            "missing_fields": row["missing_fields"],
            "last_probes": probes.get(row["site_key"], []),
        }
        for row in sites
        if int(row["skipped_not_configured"]) > 0
    ]
    return _public_capture_health({
        "tenant_id": tid,
        "data_unavailable": False,
        "sites": sites,
        "listings_due": sum(int(row["listings_due"]) for row in sites),
        "skipped_not_configured": skipped,
        "not_polled": not_polled,
        "last_poll_run": last_poll,
        "last_autoconfigure_run": last_auto,
        "pair_setup": [
            _pair_health_row(
                {
                    **pair,
                    "proposed_listings": proposed_by_pair.get(key, 0) if queryable else int(pair.get("proposed_listings") or 0),
                    "listings_due": due_by_pair.get(key, 0) if queryable else int(pair.get("listings_due") or 0),
                    "pending_activation_count": pending_by_pair.get(key, 0) if queryable else int(pair.get("pending_activation_count") or 0),
                    "dead_listing_count": dead_by_pair.get(key, 0) if queryable else int(pair.get("dead_listing_count") or 0),
                },
                sites,
            )
            for key, pair in pair_setup.items()
        ],
        "pair_setup_unavailable": loaded_pairs is None,
        "continuation_unavailable": continuation_unavailable,
        "exclusions": [entry for entry in entries if entry["outcome"] != OUTCOME_CONFIGURED],
        "configured": [entry for entry in entries if entry["outcome"] == OUTCOME_CONFIGURED],
        "coverage": coverage,
    })


_HEALTH_PRIVATE_KEYS = frozenset({
    "listing_id",
    "listing_ids",
    "observed_ids",
    "failed_ids",
    "remaining_ids",
    "observed_markers",
    "outcomes",
    "pending_operations",
    "marker",
    "observed_marker",
    "activation_listing_ids",
})


def _public_capture_health(value: Any) -> Any:
    """Drop worker listing IDs and activation markers from the Health response."""
    if isinstance(value, dict):
        return {
            key: _public_capture_health(item)
            for key, item in value.items()
            if key not in _HEALTH_PRIVATE_KEYS
        }
    if isinstance(value, list):
        return [_public_capture_health(item) for item in value]
    return value


def _visible_pair_work(session: Session, tenant_id: str) -> tuple[dict, dict, dict, dict]:
    from app.services.listing_capture.access import listing_scope_conditions, product_scope_conditions

    ids: dict[str, set[int]] = {}
    due: dict[str, int] = {}
    dead: dict[str, int] = {}
    for listing_id, customer_id, site_key, status in session.execute(
        select(CustomerListing.id, CustomerListing.customer_id, CustomerListing.marketplace, CustomerListing.status)
        .where(*listing_scope_conditions(tenant_id))
    ).all():
        key = pair_setup_id(customer_id, site_key)
        ids.setdefault(key, set()).add(int(listing_id))
        if status in POLLED_LISTING_STATUSES:
            due[key] = due.get(key, 0) + 1
        if str(status or "").strip().lower() == "dead_link":
            dead[key] = dead.get(key, 0) + 1
    site_key = func.lower(func.trim(CstListingSeed.marketplace))
    proposed = {
        pair_setup_id(customer_id, key): int(count)
        for customer_id, key, count in session.execute(
            select(CstListingSeed.customer_id, site_key, func.count(CstListingSeed.id))
            .join(DimCustomer, DimCustomer.id == CstListingSeed.customer_id)
            .where(
                DimCustomer.tenant_id == tenant_id, DimCustomer.merged_into_customer_id.is_(None),
                CstListingSeed.status == "proposed", CstListingSeed.raw_json["url"].astext != "",
                CstListingSeed.product_id.in_(select(DimProduct.id).where(*product_scope_conditions(tenant_id))),
            ).group_by(CstListingSeed.customer_id, site_key)
        ).all()
    }
    return ids, due, proposed, dead


def _project_pair_setup(pair: dict[str, Any], visible_ids: set[int], due: int, proposed: int) -> dict[str, Any]:
    probes = [
        {key: probe[key] for key in ("reason", "status", "corroborated") if key in probe}
        for probe in pair.get("probes") or [] if probe.get("listing_id") in visible_ids
    ]
    # Work-specific discovery history cannot be attributed to caller-visible
    # products. Retain only restrictions applying to the whole site.
    reasons = [reason for reason in pair.get("discovery_reasons") or []
               if reason in {"site_paused", "robots_blocked", "bot_check", "seller_seed_invalid", "time_limit"}]
    code = _setup_reason_code_for(configured=bool(pair.get("configured")), listings_due=due,
                                  discovery_reasons=reasons, probes=probes, proposed_listings=proposed,
                                  ran=bool(pair.get("finished_at")))
    return {**{key: pair.get(key) for key in ("tenant_id", "customer_id", "site_key", "configured", "finished_at")},
            "probes": probes, "discovery_reasons": reasons, "setup_reason_code": code,
            "setup_reason": setup_reason_text(code) if code else None,
            "next_action": setup_next_action(code) if code else None}


def _last_poll_run(tenant_id: str, run_store) -> dict[str, Any] | None:
    """The latest poll run, cut to this tenant (the poll covers every tenant)."""
    record = load_run_state(RUN_POLL, store=run_store)
    if not record:
        return None
    mine = [e for e in record.get("not_configured_sites") or [] if e.get("tenant_id") == tenant_id]
    return {
        "finished_at": record.get("finished_at"),
        "stopped_reason": record.get("stopped_reason"),
        "not_configured_sites": mine,
        "listings_not_polled": sum(int(e.get("listings") or 0) for e in mine),
    }


def _last_autoconfigure_run(tenant_id: str, run_store) -> dict[str, Any] | None:
    record = load_run_state(run_state_key_autoconfigure(tenant_id), store=run_store)
    if not record or record.get("tenant_id") != tenant_id:
        return None
    return record


CONTINUATION_HEALTH = {
    "queued": (
        "Reader setup is queued",
        "Wait for reader setup to finish.",
    ),
    "running": (
        "Reader setup is running",
        "Wait for reader setup to finish.",
    ),
    "enqueue_failed": (
        "Reader setup could not be queued",
        "Set up the reader.",
    ),
    "interrupted": (
        "Reader setup was interrupted",
        "Set up the reader.",
    ),
}

POLL_HEALTH = {
    "failed": (
        "Price check could not be queued",
        "Set up the reader to retry the price check.",
    ),
    "read_failed": (
        "Price check could not read some listings",
        "Set up the reader to retry the listings that were not read.",
    ),
    "partial": (
        "Price check did not finish every listing",
        "Set up the reader to retry the listings that are still outstanding.",
    ),
    "blocked": (
        "Price check is blocked",
        "Review the restriction, then set up the reader.",
    ),
    "queued": (
        "Price check is queued",
        "Wait for the price check. A queued check is not an observation yet.",
    ),
    "running": (
        "Price check is running",
        "Wait for the price check. A running check is not an observation yet.",
    ),
    "skipped": (
        "Price check skipped some listings",
        "Set up the reader to retry the listings that were skipped.",
    ),
    "lost": (
        "Price check was lost before it finished",
        "Set up the reader to retry the price check.",
    ),
}


def _poll_health_overlay(poll: dict[str, Any], pair: dict[str, Any]) -> tuple[str, str] | None:
    status = poll.get("status")
    if status in {"running", "queued"}:
        return POLL_HEALTH[status]
    reason = poll.get("reason")
    if status == "partial" and reason == "enqueue_failed":
        return (
            "Price check could not queue every listing",
            "Set up the reader to retry the listings that are still outstanding.",
        )
    if reason == "reader_not_configured" and pair.get("setup_reason") and pair.get("next_action"):
        return pair["setup_reason"], pair["next_action"]
    specific = {
        "reader_not_configured": (
            "Price check needs a configured reader", "Set up the reader.",
        ),
        "live_fetch_not_enabled": (
            "Price check is blocked because live fetching is off",
            "Turn live fetching on, then set up the reader.",
        ),
        "listing_read_failed": (
            "Price check could not determine eligible listings",
            "Set up the reader to retry the eligibility check.",
        ),
        "registration_failed": (
            "Price check could not register its work",
            "Set up the reader to retry the price check.",
        ),
        "publication_unknown": (
            "Price check publication could not be verified",
            "Set up the reader to retry outstanding listings.",
        ),
        "listings_ineligible": (
            "Some intended listings are no longer eligible",
            "Review the listings and their product links, then set up the reader "
            "to recheck eligibility.",
        ),
        "refused": (
            "Price check was refused by the site",
            "Review the site restriction and wait for any pause to end before retrying.",
        ),
    }
    overlay = specific.get(reason) or POLL_HEALTH.get(reason) or POLL_HEALTH.get(status)
    if overlay and reason in {"refused", "read_failed", "blocked", "lost"}:
        publication = poll.get("publication_reason")
        if publication == "enqueue_failed":
            return f"{overlay[0]}. Some other listings could not be queued.", overlay[1]
        if publication == "publication_unknown":
            return f"{overlay[0]}. Publication of other listings could not be verified.", overlay[1]
    return overlay


def _merge_pair_continuations(
    tenant_id: str, pair_setup: dict[str, dict[str, Any]], run_store,
    *, visible_ids: dict[str, set[int]] | None = None,
    visible_due: dict[str, int] | None = None, visible_pending: dict[str, int] | None = None,
) -> tuple[dict[str, dict[str, Any]], bool]:
    from app.services.listing_capture.autoconfig_schedule import try_list_pair_continuations

    merged = dict(pair_setup)
    listed, unavailable = try_list_pair_continuations(tenant_id, store=run_store)
    if unavailable:
        return merged, True
    for key, continuation in listed.items():
        row = dict(merged.get(key) or {})
        customer_id = continuation.get("customer_id")
        site_key = continuation.get("site_key")
        if customer_id is None or not site_key:
            continue
        pair_finished = str(row.get("finished_at") or "")
        cont_finished = str(continuation.get("finished_at") or continuation.get("queued_at") or "")
        poll = continuation.get("poll") if isinstance(continuation.get("poll"), dict) else None
        if (
            pair_finished
            and cont_finished
            and pair_finished > cont_finished
            and str(continuation.get("status") or "") == "finished"
            and not continuation.get("pending_operations")
            and (not poll or poll.get("status") in {"complete", "empty"})
        ):
            continue
        row.setdefault("tenant_id", tenant_id)
        row.setdefault("customer_id", int(customer_id))
        row.setdefault("site_key", str(site_key))
        row.setdefault("configured", False)
        status = str(continuation.get("status") or "")
        pending_count = (visible_pending.get(key, 0) if visible_pending is not None
                         else len(continuation.get("pending_operations") or {}))
        due = (visible_due or {}).get(key, 0)
        if poll:
            allowed = (
                visible_ids.get(key, set()) if visible_ids is not None
                else _poll_listing_ids(poll)
            )
            projected = _project_pair_poll(
                poll, allowed, due if visible_ids is not None else max(due, len(allowed))
            )
            if projected is None and visible_ids is not None:
                merged[key] = row
                continue
            poll = projected or {
                "status": poll.get("status"),
                "reason": poll.get("reason"),
                "publication_reason": poll.get("publication_reason"),
            }
        elif visible_ids is not None and not due and not pending_count:
            merged[key] = row
            continue
        row["continuation_status"] = status or None
        row["pending_activation_count"] = pending_count
        if poll:
            row["poll_status"] = poll.get("status")
        row["continuation"] = {
            "status": status or None,
            "queued_at": continuation.get("queued_at"),
            "run_at": continuation.get("run_at"),
            "started_at": continuation.get("started_at"),
            "finished_at": continuation.get("finished_at"),
            "poll": poll,
            "pending_activation_count": pending_count,
        }
        overlay = CONTINUATION_HEALTH.get(status)
        if overlay:
            row["setup_reason"] = overlay[0]
            row["next_action"] = overlay[1]
        elif status == "finished" and poll:
            poll_overlay = _poll_health_overlay(poll, row)
            if poll_overlay:
                row["setup_reason"] = poll_overlay[0]
                row["next_action"] = poll_overlay[1]
                row["poll_status"] = poll.get("status")
        if pending_count and status == "finished" and (not poll or poll.get("status") not in {"queued", "running"}):
            previous_reason = row.get("setup_reason")
            row["setup_reason"] = f"New listing activation is outstanding. {previous_reason or ''}".strip()
            row["next_action"] = row.get("next_action") if poll and poll.get("reason") in {"refused", "blocked"} else "Set up the reader to resume outstanding listing activation."
        merged[key] = row
    return merged, False


def _poll_listing_ids(poll: dict[str, Any]) -> set[int]:
    ids: set[int] = set()
    for item in poll.get("listing_ids") or []:
        try:
            ids.add(int(item))
        except (TypeError, ValueError):
            continue
    for batch in poll.get("batches") or []:
        if not isinstance(batch, dict):
            continue
        for item in batch.get("listing_ids") or []:
            try:
                ids.add(int(item))
            except (TypeError, ValueError):
                continue
    return ids


def _project_pair_poll(poll: dict[str, Any], visible_ids: set[int], due: int) -> dict[str, Any] | None:
    """Derive visible progress without exposing worker IDs, markers or retry history."""
    from app.services.listing_capture.autoconfig_schedule import _poll_state, _finalize_poll_status

    try:
        state = _poll_state(poll)
        intended = [item for item in state["listing_ids"] if item in visible_ids]
        if not intended and (state["listing_ids"] or not due):
            return None
        batches = []
        for batch in state["batches"]:
            ids = [item for item in batch["listing_ids"] if item in visible_ids]
            if ids:
                batches.append({"listing_ids": ids, "status": batch["status"], "reason": batch.get("reason")})
        projected = _finalize_poll_status({
            "listing_ids": intended,
            "outcomes": {str(item): state["outcomes"][str(item)] for item in intended if str(item) in state["outcomes"]},
            "batches": batches,
            "scope_established": state["scope_established"],
            "eligibility_reason": state.get("eligibility_reason"),
            # Registration and unknown publication can prevent a visible intended
            # ID from ever getting a batch. A fully observed subset still wins.
            "publication_reason": state.get("publication_reason") if not state["listing_ids"] or any(
                item not in state["outcomes"] and not any(item in batch["listing_ids"] and batch["status"] in {"queued", "running"} for batch in batches)
                for item in intended
            ) else None,
        })
    except (KeyError, TypeError, ValueError):
        return None
    return {"status": projected["status"], "reason": projected["reason"],
            "publication_reason": projected.get("publication_reason"),
            "intended_count": len(intended),
            "observed_count": len(projected["observed_ids"]) + len(projected["unchanged_ids"]),
            "outstanding_count": len(intended) - len(projected["observed_ids"]) - len(projected["unchanged_ids"])}


def _load_pair_setup(tenant_id: str, run_store) -> dict[str, dict[str, Any]] | None:
    ok, record = try_load_run_state(pair_setup_index_key(tenant_id), store=run_store)
    if not ok:
        return None
    pairs = record.get("pairs") if isinstance(record, dict) else None
    if not isinstance(pairs, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, value in pairs.items():
        if isinstance(value, dict):
            out[str(key)] = value
    return out


def _touched_site_keys(
    tenant_id: str,
    entries: list[dict[str, Any]],
    discovery: list[dict[str, Any]] | None,
) -> set[str]:
    touched: set[str] = set()
    for entry in entries:
        if entry.get("tenant_id") == tenant_id and entry.get("site_key"):
            touched.add(str(entry["site_key"]))
    for customer in discovery or []:
        if customer.get("tenant_id") not in (None, tenant_id):
            continue
        for site in customer.get("sites") or []:
            key = str(site.get("site_key") or "")
            if key:
                touched.add(key)
    return touched


def _merge_site_run_summary(
    tenant_id: str,
    summary: list[dict[str, Any]],
    entries: list[dict[str, Any]],
    discovery: list[dict[str, Any]] | None,
    run_store,
) -> list[dict[str, Any]] | None:
    ok, previous_record = try_load_run_state(
        run_state_key_autoconfigure(tenant_id), store=run_store
    )
    if not ok:
        return None
    if previous_record and previous_record.get("tenant_id") != tenant_id:
        previous_record = None
    previous = {
        str(site.get("site_key")): site
        for site in ((previous_record or {}).get("sites") or [])
        if site.get("site_key")
    }
    touched = _touched_site_keys(tenant_id, entries, discovery)
    live_fields = (
        "tenant_id",
        "site_key",
        "site_id",
        "configured",
        "listings_due",
        "skipped_not_configured",
        "missing_fields",
        "newest_observation",
    )
    merged: list[dict[str, Any]] = []
    for site in summary:
        key = str(site.get("site_key") or "")
        if key in touched or key not in previous:
            merged.append(site)
            continue
        kept = dict(previous[key])
        for field in live_fields:
            if field in site:
                kept[field] = site[field]
        if kept.get("configured"):
            kept["setup_reason_code"] = None
            kept["setup_reason"] = None
            kept["next_action"] = None
        merged.append(kept)
    return merged


def _pair_health_row(pair: dict[str, Any], sites: list[dict[str, Any]]) -> dict[str, Any]:
    configured = bool(
        next(
            (row["configured"] for row in sites if row["site_key"] == pair.get("site_key")),
            pair.get("configured"),
        )
    )
    row = {**pair, "configured": configured}
    continuation = str(pair.get("continuation_status") or "")
    if continuation in CONTINUATION_HEALTH:
        row["setup_reason"] = CONTINUATION_HEALTH[continuation][0]
        row["next_action"] = CONTINUATION_HEALTH[continuation][1]
        return row
    poll_status = str(pair.get("poll_status") or "")
    if continuation == "finished" and poll_status in POLL_HEALTH:
        poll = (pair.get("continuation") or {}).get("poll") or {"status": poll_status}
        overlay = _poll_health_overlay(poll, row)
        if overlay:
            row["setup_reason"], row["next_action"] = overlay
            return row
    if pair.get("pending_activation_count") and poll_status not in {"queued", "running"}:
        row["setup_reason"] = "A committed listing activation is awaiting a successful price check."
        row["next_action"] = "Set up the reader to resume outstanding listing activation."
        return row
    if configured:
        proposed = int(pair.get("proposed_listings") or 0)
        if proposed > 0:
            row["setup_reason_code"] = "links_need_confirm"
            row["setup_reason"] = setup_reason_text("links_need_confirm")
            row["next_action"] = setup_next_action("links_need_confirm")
        else:
            row["setup_reason_code"] = None
            row["setup_reason"] = None
            row["next_action"] = None
    return row


def _pair_listings_due(
    session: Session | None, *, tenant_id: str, customer_id: int, site_key: str, fallback: int
) -> int:
    if session is None:
        return fallback
    status_params = {
        f"status_{index}": status for index, status in enumerate(POLLED_LISTING_STATUSES)
    }
    status_sql = ", ".join(f":status_{index}" for index in range(len(POLLED_LISTING_STATUSES)))
    count = session.execute(
        text(
            f"""
            SELECT count(*)
            FROM customer_listing l
            JOIN dim_customer c ON c.id = l.customer_id
            WHERE c.tenant_id = :tenant_id
              AND l.customer_id = :customer_id
              AND lower(trim(l.marketplace)) = :site_key
              AND l.status IN ({status_sql})
            """
            + _LISTING_LINE_VISIBLE_SQL
        ),
        {
            "tenant_id": tenant_id,
            "customer_id": int(customer_id),
            "site_key": site_key,
            **status_params,
        },
    ).scalar()
    return int(count or 0)


def _pair_proposed_listings(
    session: Session | None, *, customer_id: int, site_key: str, fallback: int
) -> int:
    """Live proposed product-page seeds for one customer and site.

    A later discovery run counts only the pages it proposed in that run. The
    Discover row must keep showing pages that are still waiting for confirm.
    """
    if session is None or not callable(getattr(session, "execute", None)):
        return fallback
    try:
        count = session.execute(
            text(
                """
                SELECT count(*)
                FROM cst_listing_seed
                WHERE customer_id = :customer_id
                  AND lower(trim(marketplace)) = :site_key
                  AND status = 'proposed'
                  AND coalesce(raw_json->>'url', '') <> ''
                """
            ),
            {
                "customer_id": int(customer_id),
                "site_key": str(site_key).strip().lower(),
            },
        ).scalar()
    except Exception:
        return fallback
    return int(count or 0)


def _save_pair_setup(
    tenant_id: str,
    summary: list[dict[str, Any]],
    entries: list[dict[str, Any]],
    discovery: list[dict[str, Any]] | None,
    run_store,
    session: Session | None = None,
) -> bool:
    pairs = _load_pair_setup(tenant_id, run_store)
    if pairs is None:
        return False
    by_site = {str(site.get("site_key")): site for site in summary if site.get("site_key")}
    finished = datetime.now(UTC).isoformat()
    customers_by_site: dict[str, set[int]] = {}
    for entry in entries:
        if entry.get("tenant_id") != tenant_id or not entry.get("site_key"):
            continue
        customers_by_site.setdefault(str(entry["site_key"]), set()).add(int(entry["customer_id"]))
    for customer in discovery or []:
        customer_id = customer.get("customer_id")
        if customer_id is None:
            continue
        for site in customer.get("sites") or []:
            key = str(site.get("site_key") or "")
            if key:
                customers_by_site.setdefault(key, set()).add(int(customer_id))
    for site_key, customer_ids in customers_by_site.items():
        site = by_site.get(site_key) or {}
        for customer_id in customer_ids:
            discovery_reasons = []
            proposed = 0
            for entry in entries:
                if (
                    entry.get("tenant_id") == tenant_id
                    and int(entry.get("customer_id") or 0) == int(customer_id)
                    and str(entry.get("site_key") or "") == site_key
                    and entry.get("reason")
                ):
                    discovery_reasons.append(str(entry["reason"]))
            for customer in discovery or []:
                if int(customer.get("customer_id") or 0) != int(customer_id):
                    continue
                for row in customer.get("sites") or []:
                    if str(row.get("site_key") or "") != site_key:
                        continue
                    if row.get("reason"):
                        discovery_reasons.append(str(row["reason"]))
                    proposed += int(row.get("proposed_listings") or 0)
            probes = [
                probe
                for probe in (site.get("probes") or [])
                if int(probe.get("customer_id") or 0) in (0, int(customer_id))
            ]
            listings_due = _pair_listings_due(
                session,
                tenant_id=tenant_id,
                customer_id=int(customer_id),
                site_key=site_key,
                fallback=int(site.get("listings_due") or 0),
            )
            proposed = _pair_proposed_listings(
                session,
                customer_id=int(customer_id),
                site_key=site_key,
                fallback=proposed,
            )
            reason_code = _setup_reason_code_for(
                configured=bool(site.get("configured")),
                listings_due=listings_due,
                discovery_reasons=discovery_reasons,
                probes=probes,
                proposed_listings=proposed,
                ran=True,
            )
            pairs[pair_setup_id(customer_id, site_key)] = {
                "tenant_id": tenant_id,
                "customer_id": int(customer_id),
                "site_key": site_key,
                "finished_at": finished,
                "configured": bool(site.get("configured")),
                "listings_due": listings_due,
                "discovery_reasons": discovery_reasons,
                "probes": probes,
                "proposed_listings": proposed,
                "setup_reason_code": reason_code,
                "setup_reason": setup_reason_text(reason_code) if reason_code else None,
                "next_action": setup_next_action(reason_code) if reason_code else None,
            }
    save_run_state(
        pair_setup_index_key(tenant_id),
        {"tenant_id": tenant_id, "pairs": pairs},
        store=run_store,
    )
    return True


def _health_site_setup(
    row: dict[str, Any],
    *,
    last_site: dict[str, Any] | None,
    last_auto: dict[str, Any] | None,
    probes: list[dict[str, Any]],
) -> dict[str, Any]:
    if bool(row["configured"]):
        if int(row.get("proposed_listings") or 0) > 0 and int(row.get("listings_due") or 0) <= 0:
            return {
                **row,
                "setup_reason_code": "links_need_confirm",
                "setup_reason": setup_reason_text("links_need_confirm"),
                "next_action": setup_next_action("links_need_confirm"),
            }
        return {**row, "setup_reason_code": None, "setup_reason": None, "next_action": None}
    if last_auto is None or last_site is None or last_site.get("ran") is False:
        reason_code = "reader_setup_not_run"
        return {
            **row,
            "setup_reason_code": reason_code,
            "setup_reason": setup_reason_text(reason_code),
            "next_action": setup_next_action(reason_code),
        }
    stored = last_site.get("setup_reason_code")
    reason_code = str(stored) if stored else _setup_reason_code_for(
        configured=False,
        listings_due=int(row["listings_due"]),
        discovery_reasons=list(last_site.get("discovery_reasons") or []),
        probes=probes,
        proposed_listings=int(last_site.get("proposed_listings") or 0),
        ran=True,
    )
    return {
        **row,
        "setup_reason_code": reason_code,
        "setup_reason": last_site.get("setup_reason") or setup_reason_text(reason_code),
        "next_action": last_site.get("next_action") or setup_next_action(reason_code),
    }


def site_keys_for_customer(session: Session, *, tenant_id: str, customer_id: int) -> list[str]:
    """Site keys autoconfigure would walk for one reporting customer. Empty when unknown."""
    for config, customer in _reporting_customers(session, tenant_id):
        if int(customer.id) != int(customer_id):
            continue
        seed = _seed(config)
        try:
            _seed_seller(seed)
        except SellerSeedError:
            pass
        return _site_keys(
            session, tenant_id=tenant_id, customer_id=int(customer.id), seed=seed
        )
    return []


def _advisory_lock(session: Session) -> None:
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:namespace), 0)"),
        {"namespace": LOCK_NAMESPACE},
    )


def _tenant_ids(session: Session, tenant_id: str | None) -> list[str]:
    if tenant_id is not None:
        return [str(tenant_id)]
    rows = session.scalars(
        select(DimCustomer.tenant_id)
        .join(CustomerReportConfig, CustomerReportConfig.customer_id == DimCustomer.id)
        .where(*reporting_customer_clauses())
        .distinct()
    ).all()
    return sorted({str(row) for row in rows if row})


def _configure_tenant(
    session: Session,
    tenant_id: str,
    *,
    http_get: _HttpGet | None,
    apply: bool = True,
    policy: Any = None,
    run_store: Any = None,
    only_customer_id: int | None = None,
    only_site_key: str | None = None,
) -> list[dict[str, Any]]:
    from app.services.listing_capture.discovery import (
        _ROBOTS,
        _ROBOTS_BLOCKED,
        _pair_floor_seconds,
        _pair_share_seconds,
    )

    entries: list[dict[str, Any]] = []
    robots_token = _ROBOTS.set({})
    blocked_token = _ROBOTS_BLOCKED.set({"blocked": False})
    try:
        scoped = only_customer_id is not None or bool(only_site_key)
        pairs: list[tuple[DimCustomer, dict[str, Any], str]] = []
        for config, customer in _reporting_customers(session, tenant_id):
            if str(customer.tenant_id) != tenant_id:
                continue
            if only_customer_id is not None and int(customer.id) != int(only_customer_id):
                continue
            seed: dict[str, Any] | None = None
            try:
                seed = _seed(config)
                keys = _site_keys(
                    session, tenant_id=tenant_id, customer_id=int(customer.id), seed=seed
                )
            except SellerSeedError as exc:
                logger.info(
                    "listing autoconfigure: customer %s rejected seller seed: %s", customer.id, exc
                )
                keys = []
                if isinstance(seed, dict):
                    try:
                        keys = _site_keys(
                            session, tenant_id=tenant_id, customer_id=int(customer.id), seed=seed
                        )
                    except Exception:
                        keys = []
                if only_site_key:
                    keys = [key for key in keys if key == only_site_key]
                if not keys:
                    entries.append(
                        _entry(
                            customer_id=int(customer.id),
                            tenant_id=tenant_id,
                            site_key=None,
                            outcome=OUTCOME_EXCLUDED,
                            reason=REASON_SELLER_SEED,
                            reasons=[REASON_SELLER_SEED],
                        )
                    )
                else:
                    for key in keys:
                        entries.append(
                            _entry(
                                customer_id=int(customer.id),
                                tenant_id=tenant_id,
                                site_key=key,
                                outcome=OUTCOME_EXCLUDED,
                                reason=REASON_SELLER_SEED,
                                reasons=[REASON_SELLER_SEED],
                            )
                        )
                continue
            except Exception:
                logger.exception("listing autoconfigure: customer %s failed", customer.id)
                entries.append(
                    _entry(
                        customer_id=int(customer.id),
                        tenant_id=tenant_id,
                        site_key=None,
                        outcome=OUTCOME_EXCLUDED,
                        reason=REASON_FAILED,
                        reasons=[REASON_FAILED],
                    )
                )
                continue
            if only_site_key:
                keys = [key for key in keys if key == only_site_key]
            if not keys:
                entries.append(
                    _entry(
                        customer_id=int(customer.id),
                        tenant_id=tenant_id,
                        site_key=None,
                        outcome=OUTCOME_EXCLUDED,
                        reason=REASON_NO_SITE_KEY,
                        reasons=[REASON_NO_SITE_KEY],
                    )
                )
                continue
            pairs.extend((customer, seed, key) for key in keys)
        rotate = apply and policy is not None and not scoped and bool(pairs)
        rotation_key = f"autoconfig:{tenant_id}:probe-rotation"
        if rotate:
            pairs = _rotate_probe_pairs(
                pairs, load_run_state(rotation_key, store=run_store) or {}
            )
        unreached: dict[str, Any] | None = None
        cut_short: dict[str, Any] | None = None
        started: tuple[int, str] | None = None
        for position, (customer, seed, key) in enumerate(pairs):
            if started is None:
                started = (int(customer.id), key)
            pair_policy = policy
            share = None
            floor = None
            if policy is not None and not scoped:
                remaining_keys = [later_key for _customer, _seed, later_key in pairs[position:]]
                share = _pair_share_seconds(
                    policy,
                    remaining_keys=remaining_keys,
                    session=session,
                    tenant_id=tenant_id,
                )
                floor = _pair_floor_seconds(session, tenant_id, key)
                pair_policy = policy.fork()
                pair_policy.time_limit_seconds = share
            try:
                with session.begin_nested():
                    entry = _configure_site(
                        session,
                        tenant_id=tenant_id,
                        customer=customer,
                        site_key=key,
                        seed=seed,
                        http_get=http_get,
                        apply=apply,
                        policy=pair_policy,
                    )
            except SellerSeedError as exc:
                logger.info(
                    "listing autoconfigure: customer %s rejected seller seed: %s", customer.id, exc
                )
                entries.append(
                    _entry(
                        customer_id=int(customer.id),
                        tenant_id=tenant_id,
                        site_key=key,
                        outcome=OUTCOME_EXCLUDED,
                        reason=REASON_SELLER_SEED,
                        reasons=[REASON_SELLER_SEED],
                    )
                )
                continue
            except Exception:
                logger.exception("listing autoconfigure: customer %s failed", customer.id)
                entries.append(
                    _entry(
                        customer_id=int(customer.id),
                        tenant_id=tenant_id,
                        site_key=key,
                        outcome=OUTCOME_EXCLUDED,
                        reason=REASON_FAILED,
                        reasons=[REASON_FAILED],
                    )
                )
                continue
            entries.append(entry)
            probe = entry.get("probe") if isinstance(entry.get("probe"), dict) else {}
            timed = str(probe.get("reason") or "") == PROBE_TIME_LIMIT
            underserved = share is not None and floor is not None and share < floor
            if unreached is None and (underserved or (timed and share == 0)):
                unreached = {"customer_id": int(customer.id), "site_key": key}
            elif cut_short is None and timed:
                cut_short = {"customer_id": int(customer.id), "site_key": key}
        if rotate:
            save_run_state(
                rotation_key,
                _next_probe_rotation(pairs, started, unreached, cut_short),
                store=run_store,
            )
        return entries
    finally:
        _ROBOTS.reset(robots_token)
        _ROBOTS_BLOCKED.reset(blocked_token)


def _rotate_probe_pairs(
    pairs: list[tuple[DimCustomer, dict[str, Any], str]], state: dict[str, Any]
) -> list[tuple[DimCustomer, dict[str, Any], str]]:
    start_customer = int(state.get("customer_id") or 0)
    start_key = str(state.get("site_key") or "")
    if start_customer <= 0 or not pairs:
        return pairs
    for position, (customer, _seed, key) in enumerate(pairs):
        if int(customer.id) == start_customer and key == start_key:
            return pairs[position:] + pairs[:position]
    for position, (customer, _seed, _key) in enumerate(pairs):
        if int(customer.id) > start_customer:
            return pairs[position:] + pairs[:position]
    return pairs


def _next_probe_rotation(
    pairs: list[tuple[DimCustomer, dict[str, Any], str]],
    started: tuple[int, str] | None,
    unreached: dict[str, Any] | None,
    cut_short: dict[str, Any] | None,
) -> dict[str, Any]:
    chosen = unreached or cut_short
    if chosen is None or started is None:
        return {"customer_id": 0, "site_key": ""}
    if (
        int(chosen["customer_id"]) == started[0]
        and str(chosen["site_key"]) == started[1]
        and len(pairs) > 1
    ):
        customer, _seed, key = pairs[1]
        return {"customer_id": int(customer.id), "site_key": key}
    return chosen


def _reporting_customers(session: Session, tenant_id: str) -> list[tuple[CustomerReportConfig, DimCustomer]]:
    rows = session.execute(
        select(CustomerReportConfig, DimCustomer)
        .join(DimCustomer, DimCustomer.id == CustomerReportConfig.customer_id)
        .where(
            *reporting_customer_clauses(),
            DimCustomer.tenant_id == tenant_id,
        )
        .order_by(DimCustomer.id)
    ).all()
    return [(cfg, cust) for cfg, cust in rows if isinstance(cust, DimCustomer)]


def _configure_site(
    session: Session,
    *,
    tenant_id: str,
    customer: DimCustomer,
    site_key: str,
    seed: dict[str, Any],
    http_get: _HttpGet | None,
    apply: bool,
    policy: Any = None,
) -> dict[str, Any]:
    listings = _listings(session, tenant_id=tenant_id, customer_id=int(customer.id), site_key=site_key)
    urls = [str(row.url).strip() for row in listings if str(row.url or "").strip()]
    derived = derive_listing_url_pattern(urls) if urls else None
    if derived is not None:
        pattern_status = "derived"
    elif len(urls) >= 2:
        pattern_status = "mixed"
    else:
        pattern_status = "none"
    row = _load_site(session, tenant_id, site_key)
    probe: dict[str, Any] | None = None
    # The seller saved for this exact pair is authoritative. Only validate seed
    # fields when they are actually needed, before probing or making site writes.
    if not _seller_present(row, int(customer.id)):
        _seed_seller(seed)

    if apply:
        if row is None:
            display = _display_name(seed, site_key)
            try:
                row = create_site(
                    session,
                    tenant_id=tenant_id,
                    site_key=site_key,
                    fields={"display_name": display},
                    actor=AUTOCONFIG_ACTOR,
                )
            except ValueError as exc:
                if "already exists" not in str(exc):
                    raise
                row = _load_site(session, tenant_id, site_key)
        if row is not None:
            probe = _gated_probe(
                session,
                tenant_id=tenant_id,
                site_key=site_key,
                row=row,
                listings=listings,
                http_get=http_get,
                policy=policy,
            )
            probe_ok = bool(probe["corroborated"])
            fill_get = http_get
            if http_get is not None and policy is not None:
                from app.services.listing_capture.site_fetch import SiteFetchGate, site_spacing_seconds

                fill_gate = SiteFetchGate(
                    site_key=site_key,
                    spacing_seconds=site_spacing_seconds(getattr(row, "rate_limit_seconds", None)),
                    policy=policy,
                )
                fill_get = fill_gate.bind(http_get)
            fill = _fill_fields(
                row, seed=seed, derived=derived, probe_ok=probe_ok, http_get=fill_get, probe=probe
            )
            _apply_fill(session, row, fill)
            _ensure_seller(session, row, customer=customer, seed=seed)
            session.refresh(row)

    seller_known = _seller_known(row, customer, seed)
    configured = bool(row is not None and row.is_active and configured_adapter(site_config_from_row(row)) is not None)
    reasons: list[str] = []
    if not configured:
        reasons.append(REASON_NEEDS_PATTERN)
    if not seller_known:
        reasons.append(REASON_NO_SELLER)
    if not reasons:
        outcome, reason = OUTCOME_CONFIGURED, None
    elif reasons == [REASON_NO_SELLER]:
        outcome, reason = OUTCOME_EXCLUDED, REASON_NO_SELLER
    elif reasons == [REASON_NEEDS_PATTERN]:
        outcome, reason = OUTCOME_NEEDS_PATTERN, REASON_NEEDS_PATTERN
    else:
        # Both gaps. ``reason`` stays unset so one field cannot hide the other.
        outcome, reason = OUTCOME_NEEDS_PATTERN, None
    return _entry(
        customer_id=int(customer.id),
        tenant_id=tenant_id,
        site_key=site_key,
        outcome=outcome,
        reason=reason,
        reasons=reasons,
        site_id=int(row.id) if row is not None and row.id is not None else None,
        pattern_status=pattern_status,
        probe=probe,
    )


def _site_keys(session: Session, *, tenant_id: str, customer_id: int, seed: dict[str, Any]) -> list[str]:
    from app.services.listing_capture.discovery import _site_keys as discovery_site_keys

    return discovery_site_keys(session, tenant_id=tenant_id, customer_id=customer_id, seed=seed)


def _listings(session: Session, *, tenant_id: str, customer_id: int, site_key: str) -> list[CustomerListing]:
    rows = session.scalars(
        select(CustomerListing)
        .join(DimCustomer, DimCustomer.id == CustomerListing.customer_id)
        .where(
            DimCustomer.tenant_id == tenant_id,
            CustomerListing.customer_id == int(customer_id),
            func.lower(func.trim(CustomerListing.marketplace)) == site_key,
        )
        .order_by(CustomerListing.id)
    ).all()
    return [row for row in rows if isinstance(row, CustomerListing)]


def _load_site(session: Session, tenant_id: str, site_key: str) -> ListingSite | None:
    row = session.scalar(
        select(ListingSite)
        .where(ListingSite.tenant_id == tenant_id, ListingSite.site_key == site_key)
        .options(selectinload(ListingSite.sellers))
    )
    return row if isinstance(row, ListingSite) else None


PROBE_CORROBORATED = "corroborated"
PROBE_NOT_NEEDED = "adapter_already_set"
PROBE_NO_FETCH = "no_live_fetch"
PROBE_NO_LISTING = "no_listing_with_product_and_url"
PROBE_NO_PRODUCT = "product_not_found"
PROBE_FETCH_ERROR = "fetch_error"
PROBE_HTTP_STATUS = "http_status_not_200"
PROBE_EMPTY_BODY = "empty_body"
PROBE_NO_MATCH = "no_barcode_or_model_match"
PROBE_SITE_PAUSED = "site_paused"
PROBE_TIME_LIMIT = "time_limit"
PROBE_ROBOTS = "robots_blocked"
PROBE_RENDERED_ONLY = "rendered_page_only"
PROBE_JSON_UNREADABLE = "details_json_unreadable"
PROBE_JSON_NOT_TWO = "details_json_not_on_two_listings"
PROBE_JSON_AMBIGUOUS = "details_json_ambiguous"
PROBE_NEEDS_BROWSER = "needs_browser"


def _gated_probe(
    session: Session,
    *,
    tenant_id: str,
    site_key: str,
    row: ListingSite,
    listings: list[CustomerListing],
    http_get: _HttpGet | None,
    policy: Any = None,
) -> dict[str, Any]:
    """The reader probe, sent through the shared per-site fetch policy.

    A paused site gets no request; a 403/429 pauses the site (same store and key as the
    poll and discovery); spacing and the phase budget apply. Without a policy (no live
    fetch) the probe behaves as before.
    """
    from app.services.listing_capture.site_fetch import (
        STOP_PAUSED,
        SiteFetchGate,
        site_spacing_seconds,
    )

    adapter_blank = _is_blank(row.adapter_key)
    if http_get is None or policy is None:
        probe = _html_probe(
            session,
            tenant_id=tenant_id,
            listings=listings,
            http_get=http_get,
            adapter_blank=adapter_blank,
        )
        if probe.get("reason") == PROBE_NO_MATCH:
            return _json_details_probe(
                session,
                tenant_id=tenant_id,
                row=row,
                listings=listings,
                http_get=http_get,
                html_probe=probe,
            )
        return probe
    gate = SiteFetchGate(
        site_key=site_key,
        spacing_seconds=site_spacing_seconds(getattr(row, "rate_limit_seconds", None)),
        policy=policy,
    )
    bound = gate.bind(http_get)
    probe = _html_probe(
        session,
        tenant_id=tenant_id,
        listings=listings,
        http_get=bound,
        adapter_blank=adapter_blank,
    )
    if probe.get("reason") == PROBE_NO_MATCH:
        probe = _json_details_probe(
            session,
            tenant_id=tenant_id,
            row=row,
            listings=listings,
            http_get=bound,
            html_probe=probe,
        )
    if gate.stopped == STOP_PAUSED:
        # A 403/429 on robots.txt or the listing pauses the site. Report the status the
        # site returned, the same way a refused listing read did before robots ran first.
        if gate.refused_status:
            return _probe(
                PROBE_HTTP_STATUS,
                status=gate.refused_status,
                listing_id=probe.get("listing_id"),
            )
        return _probe(PROBE_SITE_PAUSED, status=gate.refused_status, listing_id=probe.get("listing_id"))
    if gate.stopped is not None and not probe.get("corroborated"):
        return _probe(PROBE_TIME_LIMIT, status=gate.refused_status, listing_id=probe.get("listing_id"))
    return probe


def _probe(
    reason: str,
    *,
    status: int | None = None,
    listing_id: int | None = None,
    detail: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "corroborated": reason == PROBE_CORROBORATED,
        "reason": reason,
        "status": status,
        "listing_id": listing_id,
    }
    if detail:
        out["detail"] = detail[:200]
    if extra:
        out.update(extra)
    return out


def _html_probe(
    session: Session,
    *,
    tenant_id: str,
    listings: list[CustomerListing],
    http_get: _HttpGet | None,
    adapter_blank: bool,
) -> dict[str, Any]:
    """One stored-URL read plus the same identity corroboration the link learner uses.

    A page corroborates when its gtin/mpn/model equals the product. A stock code does not.
    Returns the outcome (``corroborated``, ``reason``, HTTP ``status``) so a site that stays
    unconfigured says why.
    """
    from app.services.listing_capture.observation import listing_live_fetch_enabled

    if not adapter_blank:
        return _probe(PROBE_NOT_NEEDED)
    if http_get is None or not listing_live_fetch_enabled():
        return _probe(PROBE_NO_FETCH)
    listing = next((row for row in listings if row.product_id and str(row.url or "").strip()), None)
    if listing is None:
        return _probe(PROBE_NO_LISTING)
    lid = int(listing.id) if listing.id is not None else None
    product = session.scalar(
        select(DimProduct).where(
            DimProduct.id == int(listing.product_id),
            DimProduct.tenant_id == tenant_id,
        )
    )
    if not isinstance(product, DimProduct):
        return _probe(PROBE_NO_PRODUCT, listing_id=lid)
    from app.services.listing_capture.discovery import (
        _FETCH_CUT_SHORT,
        _ROBOTS_BLOCKED,
        fetch_with_robots,
    )

    _ROBOTS_BLOCKED.set({"blocked": False})
    _FETCH_CUT_SHORT.set({"cut": False})
    try:
        status, body = fetch_with_robots(http_get, str(listing.url))
    except (OSError, ValueError, RuntimeError) as exc:
        return _probe(PROBE_FETCH_ERROR, listing_id=lid, detail=type(exc).__name__)
    code = int(status or 0)
    from app.services.listing_capture.discovery import _robots_were_blocked

    if code != 200:
        if _robots_were_blocked():
            return _probe(PROBE_ROBOTS, status=code, listing_id=lid)
        return _probe(PROBE_HTTP_STATUS, status=code, listing_id=lid)
    if not body:
        return _probe(PROBE_EMPTY_BODY, status=code, listing_id=lid)
    facts = page_facts_from_html(body)
    if corroboration(facts, product) in {"barcode", "model"}:
        return _probe(PROBE_CORROBORATED, status=code, listing_id=lid)
    from app.services.listing_capture.adapters.html_page import parse as parse_html
    from app.services.listing_capture.web_discovery.matching import code_confirms_product

    # The customer's own code names the product. In the URL alone it says nothing about the page,
    # so the reader must also find a price there before it is set.
    scope = {
        "tenant_id": tenant_id,
        "customer_id": getattr(listing, "customer_id", None),
        "product": product,
        "facts": facts,
    }
    probe_site = SiteConfig(site_key="probe", display_name="probe")
    if code_confirms_product(session, **scope) or (
        code_confirms_product(session, **scope, url=str(listing.url))
        and parse_html(body, site=probe_site, parser_version="probe").price is not None
    ):
        return _probe(PROBE_CORROBORATED, status=code, listing_id=lid)
    return _probe(PROBE_NO_MATCH, status=code, listing_id=lid)


def render_listing_page(url: str, http_get: _HttpGet) -> Any:
    """Render one listing through the same robots-checked getter the probe uses."""
    from app.services.listing_capture.discovery import _robots_were_blocked, fetch_with_robots
    from app.services.listing_capture.web_discovery import crawl
    from app.services.listing_capture.web_discovery.polite import Fetched

    class _Getter:
        policy = None

        def get(self, target: str, *, gate_key: str, spacing: float | None = None) -> Any:
            del gate_key, spacing
            status, body = fetch_with_robots(http_get, target)
            refused = "robots" if int(status or 0) == 0 and _robots_were_blocked() else None
            return Fetched(int(status or 0), body or "", target, refused=refused)

    if not crawl.browser_available():
        return None
    pages = crawl.render_pages([url], _Getter(), gate_key_for=lambda _u: "autoconfig")
    return pages.get(url)


def _product_for_listing(session: Session, tenant_id: str, listing: CustomerListing) -> DimProduct | None:
    if not listing.product_id:
        return None
    product = session.scalar(
        select(DimProduct).where(
            DimProduct.id == int(listing.product_id),
            DimProduct.tenant_id == tenant_id,
        )
    )
    return product if isinstance(product, DimProduct) else None


def _json_details_probe(
    session: Session,
    *,
    tenant_id: str,
    row: ListingSite,
    listings: list[CustomerListing],
    http_get: _HttpGet | None,
    html_probe: dict[str, Any],
) -> dict[str, Any]:
    """When raw HTML has no identity, render one listing and learn a details JSON pattern."""
    from app.services.listing_capture.adapters.rest_buybox import ADAPTER_KEY as REST_ADAPTER
    from app.services.listing_capture.details_json import (
        REASON_AMBIGUOUS,
        REASON_UNREADABLE,
        details_body_ok,
        fill_details_url,
        learn_details_pattern,
        listings_sharing_page_ids,
        page_id_for,
    )
    from app.services.listing_capture.discovery import (
        _FETCH_CUT_SHORT,
        _ROBOTS_BLOCKED,
        _pattern_blocked_by_robots,
        _robots_were_blocked,
        fetch_with_robots,
    )
    from app.services.listing_capture.identity import corroboration, page_facts_from_html
    from app.services.listing_capture.web_discovery import crawl

    lid = html_probe.get("listing_id")
    status = html_probe.get("status")
    stored_page_id = getattr(row, "page_id_pattern", None)
    linked, derived = listings_sharing_page_ids(listings, stored_page_id)
    if http_get is None or len(linked) < 2:
        return html_probe
    ordered = list(linked)
    if lid is not None:
        ordered.sort(key=lambda item: 0 if int(getattr(item, "id", 0) or 0) == int(lid) else 1)
    first = ordered[0]
    if first.id is not None:
        lid = int(first.id)
    first_id = page_id_for(str(first.url), derived, stored_page_id)
    second = None
    second_id = None
    for item in ordered[1:]:
        candidate_id = page_id_for(str(item.url), derived, stored_page_id)
        if candidate_id and first_id and candidate_id != first_id:
            second = item
            second_id = candidate_id
            break
    if not first_id or not second_id or second is None or (derived is None and not str(stored_page_id or "").strip()):
        return html_probe
    first_product = _product_for_listing(session, tenant_id, first)
    second_product = _product_for_listing(session, tenant_id, second)
    if first_product is None or second_product is None:
        return html_probe
    _ROBOTS_BLOCKED.set({"blocked": False})
    _FETCH_CUT_SHORT.set({"cut": False})
    rendered = render_listing_page(str(first.url), http_get)
    if rendered is None:
        if not crawl.browser_available():
            return _probe(PROBE_NEEDS_BROWSER, status=status, listing_id=lid)
        return html_probe
    if getattr(rendered, "refused", None) in {"robots", "robots_after_redirect"} or _robots_were_blocked():
        return _probe(PROBE_ROBOTS, status=status, listing_id=lid)
    captures = tuple(getattr(rendered, "json_captures", ()) or ())
    learned = learn_details_pattern(captures, page_id=first_id, product=first_product)
    rendered_html_ok = corroboration(
        page_facts_from_html(getattr(rendered, "body", "") or ""), first_product
    ) in {"barcode", "model"}
    if learned.get("reason") == REASON_UNREADABLE:
        return _probe(PROBE_JSON_UNREADABLE, status=status, listing_id=lid)
    if learned.get("reason") == REASON_AMBIGUOUS:
        return _probe(PROBE_JSON_AMBIGUOUS, status=status, listing_id=lid)
    pattern = learned.get("pattern")
    if not pattern:
        if rendered_html_ok:
            return _probe(PROBE_RENDERED_ONLY, status=status, listing_id=lid)
        return html_probe
    if _pattern_blocked_by_robots(http_get, pattern):
        return _probe(PROBE_ROBOTS, status=status, listing_id=lid)

    def _read(page_id: str, product: DimProduct) -> bool:
        _ROBOTS_BLOCKED.set({"blocked": False})
        _FETCH_CUT_SHORT.set({"cut": False})
        try:
            code, body = fetch_with_robots(http_get, fill_details_url(pattern, page_id))
        except (OSError, ValueError, RuntimeError):
            return False
        if int(code or 0) != 200 or not body:
            return False
        return details_body_ok(body, product)

    if not _read(first_id, first_product):
        if _robots_were_blocked():
            return _probe(PROBE_ROBOTS, status=status, listing_id=lid)
        return _probe(PROBE_JSON_NOT_TWO, status=status, listing_id=lid)
    if not _read(second_id, second_product):
        if _robots_were_blocked():
            return _probe(PROBE_ROBOTS, status=status, listing_id=lid)
        return _probe(PROBE_JSON_NOT_TWO, status=status, listing_id=lid)
    return _probe(
        PROBE_CORROBORATED,
        status=status,
        listing_id=lid,
        extra={"adapter_key": REST_ADAPTER, "details_url_pattern": pattern},
    )


def _fill_fields(
    row: ListingSite,
    *,
    seed: dict[str, Any],
    derived: Any,
    probe_ok: bool,
    http_get: _HttpGet | None = None,
    probe: dict[str, Any] | None = None,
) -> dict[str, Any]:
    curated = seed.get("site") if isinstance(seed.get("site"), dict) else {}
    fill: dict[str, Any] = {}

    def take(name: str, value: Any) -> None:
        if name in fill or name not in _FILLABLE or not _is_blank(getattr(row, name)):
            return
        if value is None or (isinstance(value, str) and not value.strip()):
            return
        if (
            http_get is not None
            and name in ("search_url_pattern", "product_url_pattern", "details_url_pattern")
        ):
            from app.services.listing_capture.discovery import _pattern_blocked_by_robots

            if _pattern_blocked_by_robots(http_get, str(value)):
                from app.services.listing_capture.discovery import (
                    _fetch_cut_short,
                    _mark_robots_blocked,
                )

                if not _fetch_cut_short():
                    _mark_robots_blocked()
                return
        fill[name] = value.strip() if isinstance(value, str) else value

    for name in _FILLABLE:
        if name == "adapter_key":
            continue
        if name in curated:
            take(name, curated.get(name))
    if derived is not None:
        take("product_url_pattern", derived.product_url_pattern)
        take("page_id_pattern", derived.page_id_pattern)
    learned_details = None
    learned_adapter = None
    if isinstance(probe, dict):
        learned_details = probe.get("details_url_pattern")
        learned_adapter = probe.get("adapter_key")
    if learned_details:
        take("details_url_pattern", learned_details)
    if _is_blank(row.adapter_key):
        if probe_ok and learned_adapter:
            stored_details = fill.get("details_url_pattern")
            if stored_details is None:
                stored_details = getattr(row, "details_url_pattern", None)
            # The JSON reader may be set only on the address this probe checked.
            if (
                learned_details
                and str(stored_details or "").strip() == str(learned_details).strip()
            ):
                trial = dict(fill)
                trial["adapter_key"] = str(learned_adapter).strip()
                if _configured_after(row, trial):
                    take("adapter_key", learned_adapter)
        elif probe_ok:
            take("adapter_key", HTML_PAGE_ADAPTER)
        else:
            curated_adapter = curated.get("adapter_key")
            if isinstance(curated_adapter, str) and curated_adapter.strip():
                trial = dict(fill)
                trial["adapter_key"] = curated_adapter.strip()
                if _configured_after(row, trial):
                    take("adapter_key", curated_adapter)
    return fill


def _configured_after(row: ListingSite, fill: dict[str, Any]) -> bool:
    def pick(name: str) -> Any:
        if name in fill:
            return fill[name]
        return getattr(row, name)

    rate = pick("rate_limit_seconds")
    try:
        rate_value = float(rate) if rate is not None and str(rate).strip() != "" else None
    except (TypeError, ValueError):
        rate_value = None
    config = SiteConfig(
        site_key=str(row.site_key),
        display_name=str(pick("display_name") or row.site_key),
        adapter_key=(str(pick("adapter_key")).strip() or None) if pick("adapter_key") else None,
        product_url_pattern=_text_or_none(pick("product_url_pattern")),
        page_id_pattern=_text_or_none(pick("page_id_pattern")),
        search_url_pattern=_text_or_none(pick("search_url_pattern")),
        details_url_pattern=_text_or_none(pick("details_url_pattern")),
        first_party_seller=_text_or_none(pick("first_party_seller")),
        rate_limit_seconds=rate_value,
        is_active=bool(row.is_active),
        id=int(row.id) if row.id is not None else None,
        tenant_id=str(row.tenant_id or ""),
    )
    return configured_adapter(config) is not None


def _apply_fill(session: Session, row: ListingSite, fill: dict[str, Any]) -> None:
    if not fill:
        return
    try:
        update_site(session, row, fields=fill, actor=AUTOCONFIG_ACTOR)
        return
    except ValueError:
        logger.info("listing autoconfigure: site %s rejected a combined fill", row.site_key)
    for name, value in fill.items():
        if name == "adapter_key" or not _is_blank(getattr(row, name)):
            continue
        try:
            update_site(session, row, fields={name: value}, actor=AUTOCONFIG_ACTOR)
        except ValueError:
            continue
    if "adapter_key" in fill and _is_blank(row.adapter_key) and _configured_after(row, {"adapter_key": fill["adapter_key"]}):
        try:
            update_site(session, row, fields={"adapter_key": fill["adapter_key"]}, actor=AUTOCONFIG_ACTOR)
        except ValueError:
            return


def _site_adapter(row: ListingSite | None, seed: dict[str, Any]) -> str:
    if row is not None and not _is_blank(row.adapter_key):
        return str(row.adapter_key).strip()
    site = seed.get("site") if isinstance(seed.get("site"), dict) else {}
    raw = site.get("adapter_key")
    return str(raw).strip() if isinstance(raw, str) else ""


def _is_customer_own_site(row: ListingSite | None, seed: dict[str, Any]) -> bool:
    """The general HTML reader is the customer's own site. A buy-box site is not."""
    return _site_adapter(row, seed) == HTML_PAGE_ADAPTER


def _seller_names_for_customer(
    customer: DimCustomer,
    row: ListingSite | None,
    seed: dict[str, Any],
) -> tuple[list[str], list[str], bool]:
    """Seed names win. An existing first-party name wins over the inferred customer name,
    unless another customer already has a seller identity on the site (the first-party name
    is site-wide and may be that customer's)."""
    names, ids = _seed_seller(seed)
    if names or ids:
        return names, ids, False
    if _is_customer_own_site(row, seed):
        existing = str(getattr(row, "first_party_seller", "") or "").strip() if row is not None else ""
        if existing and not _other_seller_present(row, int(customer.id)):
            return [existing], [], False
        name = str(getattr(customer, "name", "") or "").strip()
        if name:
            return [name], [], True
    return [], [], False


def _ensure_seller(session: Session, row: ListingSite, *, customer: DimCustomer, seed: dict[str, Any]) -> None:
    """A stored seller identity for this customer is kept: the seed is not read and nothing
    is inferred or written. The customer name fills a blank first-party name only when no
    other customer has a seller identity on the site."""
    if _seller_present(row, int(customer.id)):
        return
    names, ids, from_customer = _seller_names_for_customer(customer, row, seed)
    if not names and not ids:
        return
    set_site_seller(
        session,
        row,
        customer_id=int(customer.id),
        seller_names=names,
        seller_ids=ids,
        actor=INFERRED_SELLER_ACTOR if from_customer else AUTOCONFIG_ACTOR,
    )
    shared = _other_seller_present(row, int(customer.id))
    if from_customer and _is_blank(row.first_party_seller) and not shared:
        try:
            update_site(session, row, fields={"first_party_seller": names[0]}, actor=AUTOCONFIG_ACTOR)
        except ValueError:
            logger.info("listing autoconfigure: site %s rejected the discovered seller", row.site_key)


def _seller_known(row: ListingSite | None, customer: DimCustomer, seed: dict[str, Any]) -> bool:
    """Stored seller row, seed names, or the customer's own name on their site."""
    if _seller_present(row, int(customer.id)):
        return True
    names, ids, _from_customer = _seller_names_for_customer(customer, row, seed)
    return any(str(value or "").strip() for value in names) or any(str(value or "").strip() for value in ids)


def _seller_present(row: ListingSite | None, customer_id: int) -> bool:
    if row is None:
        return False
    for seller in row.sellers or []:
        if int(seller.customer_id) != int(customer_id):
            continue
        names = [str(value).strip() for value in (seller.seller_names or []) if str(value or "").strip()]
        ids = [str(value).strip() for value in (seller.seller_ids or []) if str(value or "").strip()]
        if names or ids:
            return True
    return False


def _other_seller_present(row: ListingSite | None, customer_id: int) -> bool:
    """Another customer has a seller name or id on this site."""
    if row is None:
        return False
    others = {int(s.customer_id) for s in (row.sellers or [])} - {int(customer_id)}
    return any(_seller_present(row, other) for other in others)


def _seed(config: CustomerReportConfig) -> dict[str, Any]:
    profile = config.feed_profile_json if isinstance(config.feed_profile_json, dict) else {}
    seed = profile.get("listing_seed")
    return dict(seed) if isinstance(seed, dict) else {}


class SellerSeedError(ValueError):
    """Seller names or ids are not a string or a list of strings."""


def _seller_values(value: Any) -> list[str]:
    """A string is one seller value. Lists are stripped. Empty values are dropped."""
    if value is None:
        return []
    if isinstance(value, str):
        items: list[Any] = [value]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise SellerSeedError("seller field must be a string or a list")
    cleaned: list[str] = []
    for item in items:
        if item is None:
            continue
        if not isinstance(item, str):
            raise SellerSeedError("seller field must be a string or a list")
        text = item.strip()
        if text:
            cleaned.append(text)
    return cleaned


def _seed_seller(seed: dict[str, Any]) -> tuple[list[str], list[str]]:
    block = seed.get("seller") if isinstance(seed.get("seller"), dict) else {}
    site = seed.get("site") if isinstance(seed.get("site"), dict) else {}
    names = seed.get("seller_names")
    if names is None:
        names = block.get("names", block.get("seller_names"))
    if names is None:
        names = site.get("seller_names")
    ids = seed.get("seller_ids")
    if ids is None:
        ids = block.get("ids", block.get("seller_ids"))
    if ids is None:
        ids = site.get("seller_ids")
    return _seller_values(names), _seller_values(ids)


def _display_name(seed: dict[str, Any], site_key: str) -> str:
    site = seed.get("site") if isinstance(seed.get("site"), dict) else {}
    label = site.get("display_name")
    if isinstance(label, str) and label.strip():
        return label.strip()[:128]
    return site_key


# Same rule as the product-keyed row policy (20261007_0025). Stated in the SQL because a
# superuser or BYPASSRLS role never consults that policy, and these counts must still follow
# cip.product_lines. Unset, '' and '*' stay open; '!' is no lines.
_LISTING_LINE_VISIBLE_SQL = """
  AND (
    l.product_id IS NULL
    OR coalesce(current_setting('cip.product_lines', true), '') IN ('', '*')
    OR l.product_id IN (
      SELECT p.id FROM dim_product p WHERE cip_product_line_visible(p.product_line)
    )
  )
"""


def _site_health(session: Session, tenant_id: str) -> list[dict[str, Any]]:
    site_rows = list(
        session.scalars(
            select(ListingSite)
            .where(ListingSite.tenant_id == tenant_id)
            .options(selectinload(ListingSite.sellers))
            .order_by(ListingSite.site_key)
        ).all()
    )
    site_rows = [row for row in site_rows if isinstance(row, ListingSite)]
    status_params = {f"status_{index}": status for index, status in enumerate(POLLED_LISTING_STATUSES)}
    status_sql = ", ".join(f":status_{index}" for index in range(len(POLLED_LISTING_STATUSES)))
    due_by_key = {
        str(key): int(count or 0)
        for key, count in session.execute(
            text(
                f"""
                SELECT lower(trim(l.marketplace)) AS site_key,
                       count(*) FILTER (WHERE l.status IN ({status_sql})) AS due
                FROM customer_listing l
                JOIN dim_customer c ON c.id = l.customer_id
                WHERE c.tenant_id = :tenant_id
                """
                + _LISTING_LINE_VISIBLE_SQL
                + """
                GROUP BY 1
                """
            ),
            {"tenant_id": tenant_id, **status_params},
        ).all()
        if key
    }
    newest_by_key: dict[str, Any] = {}
    for key, fetched_at, status, price in session.execute(
        text(
            """
            SELECT DISTINCT ON (lower(trim(l.marketplace)))
                   lower(trim(l.marketplace)) AS site_key,
                   o.fetched_at,
                   o.parse_status,
                   o.extracted_price
            FROM listing_observation o
            JOIN customer_listing l ON l.id = o.listing_id
            JOIN dim_customer c ON c.id = l.customer_id
            WHERE c.tenant_id = :tenant_id
            """
            + _LISTING_LINE_VISIBLE_SQL
            + """
            ORDER BY lower(trim(l.marketplace)), o.fetched_at DESC
            """
        ),
        {"tenant_id": tenant_id},
    ).all():
        if not key:
            continue
        newest_by_key[str(key)] = {
            "fetched_at": fetched_at.isoformat() if fetched_at is not None else None,
            "status": status,
            "price": float(price) if price is not None else None,
        }
    keys = sorted(set(due_by_key) | {row.site_key for row in site_rows} | set(newest_by_key))
    by_key = {row.site_key: row for row in site_rows}
    out: list[dict[str, Any]] = []
    for key in keys:
        row = by_key.get(key)
        config = site_config_from_row(row) if row is not None else None
        configured = bool(
            row is not None and row.is_active and configured_adapter(config) is not None
        )
        due = int(due_by_key.get(key, 0))
        out.append(
            {
                "site_id": int(row.id) if row is not None else None,
                "site_key": key,
                "configured": configured,
                "missing_fields": [] if configured else not_configured_reason(config),
                "newest_observation": newest_by_key.get(key),
                "listings_due": due,
                "skipped_not_configured": 0 if configured else due,
            }
        )
    return out


def _entry(
    *,
    customer_id: int,
    tenant_id: str,
    site_key: str | None,
    outcome: str,
    reason: str | None,
    reasons: list[str] | None = None,
    site_id: int | None = None,
    pattern_status: str | None = None,
    probe: dict[str, Any] | None = None,
) -> dict[str, Any]:
    listed = list(reasons) if reasons is not None else ([reason] if reason else [])
    return {
        "customer_id": customer_id,
        "tenant_id": tenant_id,
        "site_key": site_key,
        "site_id": site_id,
        "outcome": outcome,
        "reason": reason,
        "reasons": listed,
        "pattern_status": pattern_status,
        "probe": probe,
    }


def _bucket(entries: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    ordered = sorted(entries, key=lambda entry: (entry["tenant_id"], entry["customer_id"], entry["site_key"] or ""))
    configured: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    needs_pattern: list[dict[str, Any]] = []
    for entry in ordered:
        reasons = entry.get("reasons") or []
        if entry["outcome"] == OUTCOME_CONFIGURED and not reasons:
            configured.append(entry)
            continue
        if REASON_NO_SELLER in reasons or entry["outcome"] == OUTCOME_EXCLUDED:
            excluded.append(entry)
        if REASON_NEEDS_PATTERN in reasons or entry["outcome"] == OUTCOME_NEEDS_PATTERN:
            needs_pattern.append(entry)
    return {
        "configured": configured,
        "excluded": excluded,
        "needs_pattern": needs_pattern,
    }


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def _text_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text_value = str(value).strip()
    return text_value or None
