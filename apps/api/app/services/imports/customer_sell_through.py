"""Customer sell-through import pipeline (Phase 0 skeleton — parsers in Phase 1)."""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import date, datetime, timedelta, timezone
from collections.abc import Callable, Iterable
from typing import Any

import pandas as pd
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.models.customer_article_alias import CustomerArticleAlias
from app.models.customer_report_config import CustomerReportConfig
from app.models.dimensions import CustomerLocation, DimCustomer
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine
from app.models.ingestion import ImportJob, ImportTemplate, RawFileMetadata
from app.services.imports.distributor_sales_inventory import (
    ProductResolutionIndex,
    _load_product_resolution_index,
    _product_token_key,
)
from app.services.imports.product_identifier_keys import is_restricted_circulation_barcode
from app.services.imports.product_resolution_standard import (
    FLAG_BARCODE_MISSING,
    FLAG_DISAGREES_WITH_BARCODE,
    FLAG_PART_NUMBER_OVER_MODEL,
    MATCH_CUSTOMER_ALIAS,
    TIER_LIFECYCLE,
    SLOT_ANY,
    SLOT_BARCODE,
    SLOT_CUSTOMER_CODE,
    SLOT_PART_NUMBER,
    SLOT_SALES_MODEL,
    apply_customer_memory,
    resolve_product_by_identifiers,
)
from app.services.imports.cst_d1 import (
    DEFAULT_VAT_BASIS,
    apply_listing_seed_fields,
    corroborate_period,
    feed_profile_vat_basis,
    load_customer_article_aliases,
    mark_cst_report_slot_received,
    monday_of_week,
    propose_customer_article_alias,
    resolve_customer_article_alias,
    upsert_cst_listing_seed,
)
from app.core.config import get_settings
from app.services.imports.ai_import_resolver import detect_format_drift
from app.services.imports.ai_resolver_wiring import (
    stash_ai_suggestion_on_payload,
    try_ai_token_resolution,
)
from app.services.imports.parsers.customer_sell_through_flat import (
    EXPECTED_COLUMNS_META_KEY,
    parse_flat_report,
)
from app.services.imports.parsers.customer_sell_through_measures import finalize_cst_money
from app.services.imports.parsers.customer_sell_through_mtd_delta import (
    parse_mtd_delta_report,
)
from app.services.imports.parsers.customer_sell_through_multi_sheet import (
    parse_multi_sheet_report,
)
from app.services.imports.parsers.customer_sell_through_pivoted import (
    parse_pivoted_report,
)
from app.services.imports.parsers.customer_sell_through_wide_extract import (
    parse_wide_extract_report,
)
from app.services.imports.row_batch_writer import RowBatchWriter
from app.storage.local import get_storage_backend
from app.utils.json_safe import to_jsonable

logger = logging.getLogger(__name__)

# Matches ``STAGE_FAILED`` in ``app.ingestion.pipeline`` (avoid circular import).
_STAGE_FAILED = "failed"

STRUCTURE_FLAT = "flat"
STRUCTURE_PIVOTED = "pivoted"
STRUCTURE_MULTI_SHEET = "multi_sheet"
STRUCTURE_MTD_DELTA = "mtd_delta"
STRUCTURE_WIDE_EXTRACT = "wide_extract"

_SITE_LABEL_KEY_RE = re.compile(r"[^A-Z0-9]+")
# ``sl:{norm}`` is kept only for labels that are *already* plain ASCII alphanumerics (no spaces,
# punctuation, or non-Latin). Anything else uses ``slh:`` over the raw UTF-8 bytes so two different
# labels (``A-1`` vs ``A 1``, ``店-A1`` vs ``A1``) never collide just because they share the same
# folded ``norm``.
_RAW_SITE_LABEL_SL_NORM_RE = re.compile(r"^[A-Za-z0-9]+$")


def _site_label_source_key_token(*, raw: str, norm: str) -> str:
    """Stable site token for the source key when there is no location FK.

    **Canonical** (ASCII letters and digits only): ``sl:{norm}`` with ``norm == raw.upper()`` —
    unchanged from historical rows, including long labels digested to ``sl:{sha1_12}``.

    **Non-canonical** (any separator, space, or non-ASCII): ``slh:{sha1_12}`` over the full raw
    string so normalization is never used as an unintentional alias key.

    Empty ``norm`` (punctuation-only scripts) still uses ``slh:`` over ``raw``.
    """
    if not norm:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
        return f"slh:{digest}"
    if _RAW_SITE_LABEL_SL_NORM_RE.fullmatch(raw) and raw.upper() == norm:
        if len(norm) > 80:
            digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]
            return f"sl:{digest}"
        return f"sl:{norm}"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
    return f"slh:{digest}"


def _source_key_site_part(
    *,
    customer_location_id: int | None,
    site_label: str | None,
) -> str:
    """Store grain: mapped location id, else verbatim site_label, else chain-level 0.

    Unmapped Game (and similar) site codes must not share loc=0 — that last-write-wins
    the week down to one store. FLAG ≠ BLOCK: we do not auto-create customer_location.

    A non-empty site label whose alphanumeric normalization is empty (punctuation-only,
    non-Latin scripts, etc.) must not use ``0`` — that would collide with the chain-level key
    and a re-apply would overwrite the wrong fact.
    """
    if customer_location_id is not None:
        return str(int(customer_location_id))
    raw = str(site_label or "").strip()
    if not raw:
        return "0"
    norm = _SITE_LABEL_KEY_RE.sub("_", raw.upper()).strip("_")
    return _site_label_source_key_token(raw=raw, norm=norm)


def customer_sellthrough_source_key(
    *,
    customer_id: int,
    customer_location_id: int | None,
    product_id: int,
    period_start_date: date,
    site_label: str | None = None,
) -> str:
    """Natural upsert key: ``ct:{customer}:{loc|sl|slh|0}:{product}:{period}``.

    Siteless reports (Amazon ASIN) stay ``…:0:…``. Site-named reports (Game G007)
    persist one fact per site×product×week without requiring a location master.
    """
    loc_part = _source_key_site_part(
        customer_location_id=customer_location_id,
        site_label=site_label,
    )
    return f"ct:{customer_id}:{loc_part}:{product_id}:{period_start_date.isoformat()}"


# ``ct:{customer}:0:{product}:{period}`` — no location id and no site label in the key.
_CHAIN_LEVEL_SELLTHROUGH_SOURCE_KEY = re.compile(
    r"^ct:[0-9]+:0:[0-9]+:[0-9]{4}-[0-9]{2}-[0-9]{2}$"
)
CHAIN_LEVEL_SELLTHROUGH_SOURCE_KEY_SQL = _CHAIN_LEVEL_SELLTHROUGH_SOURCE_KEY.pattern


def is_chain_level_sellthrough_source_key(source_key: str | None) -> bool:
    """True when the fact key is customer, product and period with no site."""
    return bool(source_key and _CHAIN_LEVEL_SELLTHROUGH_SOURCE_KEY.fullmatch(source_key))


def new_customer_sellthrough_staging_line(
    *,
    import_job_id: int,
    source_row_number: int,
    raw_row_payload: dict[str, Any] | None = None,
) -> ImportCustomerSellthroughStagingLine:
    """Create a pending staging row (resolution applied in Phase 1)."""
    return ImportCustomerSellthroughStagingLine(
        import_job_id=import_job_id,
        source_row_number=source_row_number,
        raw_row_payload=raw_row_payload or {},
        resolution_status="pending",
    )


_STAGING_TABLE = ImportCustomerSellthroughStagingLine.__table__
# (column, None is a value): JSON columns store an explicit None as JSON null, as the ORM does.
_STAGING_COLUMNS = tuple(
    (c.name, bool(getattr(c.type, "should_evaluate_none", False))) for c in _STAGING_TABLE.columns
)
STAGING_BATCH_ROWS = 2000


def staging_insert_row(line: ImportCustomerSellthroughStagingLine) -> dict[str, Any]:
    """The values an ORM flush of the transient ``line`` would insert (SQLAlchemy 2.0
    ``persistence._collect_insert_commands``): the columns set on it, minus an explicit None on a
    column whose type does not store None as a value (that column then takes its default)."""
    state = line.__dict__
    out: dict[str, Any] = {}
    for name, none_is_value in _STAGING_COLUMNS:
        if name in state:
            value = state[name]
            if value is None and not none_is_value:
                continue
            if hasattr(value, "__clause_element__"):
                raise ValueError(f"staging column {name} holds a SQL expression")
            out[name] = value
    return out


def staging_writer(db: Session) -> RowBatchWriter:
    """The shared staging write (D-069) for sell-through staging lines: COPY in 2,000-row batches
    inside the job's one transaction (no checkpoint commits)."""
    return RowBatchWriter(db, _STAGING_TABLE, batch_size=STAGING_BATCH_ROWS, method="copy")


def customer_report_config_defaults(*, customer_id: int) -> CustomerReportConfig:
    """In-memory config row with Phase 0 defaults (not persisted)."""
    return CustomerReportConfig(
        customer_id=customer_id,
        reports_expected=False,
        expected_cadence="weekly",
        overdue_threshold_days=10,
    )


def _parser_not_implemented_message(structure_type: str) -> str:
    return f"Parser not yet implemented for structure type: {structure_type}"


def _write_parse_failed(job: ImportJob, message: str) -> None:
    meta = dict(job.staged_metadata or {}) if isinstance(job.staged_metadata, dict) else {}
    meta["customer_sellthrough_error"] = {
        "reason": "parse_failed",
        "message": message,
    }
    job.staged_metadata = to_jsonable(meta)
    job.stage = _STAGE_FAILED
    job.status = "completed_with_errors"
    job.error_summary = message[:500]


def resolve_customer_id_for_job(db: Session, job: ImportJob) -> int | None:
    """Resolve anchor customer for this import job (source-scoped, not row-derived)."""
    from app.services.merge_redirect import follow_customer_merge_redirect_sync

    meta = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    if "raw_customer_token" in (job.field_mapping or {}).values():
        return None
    fixed = getattr(job.source, "cst_fixed_customer_id", None)
    raw = fixed if fixed is not None else meta.get("customer_id")
    if raw is not None:
        try:
            return follow_customer_merge_redirect_sync(db, int(raw))
        except (TypeError, ValueError):
            pass

    source = job.source
    if source and isinstance(source.expected_template, dict):
        cid = source.expected_template.get("customer_id")
        if cid is not None:
            try:
                return follow_customer_merge_redirect_sync(db, int(cid))
            except (TypeError, ValueError):
                pass

    if source and source.code:
        found = db.scalar(select(DimCustomer.id).where(DimCustomer.code == source.code.strip()))
        if found is not None:
            return follow_customer_merge_redirect_sync(db, int(found))

    return None


# Extra product identifiers often present beside the mapped primary column.
# Order is preference among *tokens* (each token still runs full PM single-match tiers).
# Sales-model / SKU before barcode so feeds without EAN (and polluted EAN masters) still resolve.
_CST_PAYLOAD_PRODUCT_HEADER_PREFERENCE: tuple[str, ...] = (
    "supplier code",
    "sales model name",
    "sales model",
    "sales_model_name",
    "sku",
    "item code",
    "item_code",
    "product code",
    "product_code",
    "article",
    "model name",
    "model_name",
    "barcode",
    "ean",
    "upc",
)


def collect_cst_product_lookup_tokens(
    *,
    primary: str | None,
    article_token: str | None = None,
    raw_row_payload: dict[str, Any] | None = None,
) -> list[str]:
    """Deduped product lookup tokens for one CST line (primary + article + payload IDs).

    Not every retailer ships barcodes — payload may only have sales model / SKU / article.
    """
    ordered: list[str] = []
    seen: set[str] = set()

    def _add(raw: Any) -> None:
        if raw is None:
            return
        text = str(raw).strip()
        if not text or text.lower() == "nan":
            return
        key = _product_token_key(text)
        if not key or key in seen:
            return
        seen.add(key)
        ordered.append(text)

    _add(primary)
    _add(article_token)

    if isinstance(raw_row_payload, dict) and raw_row_payload:
        by_fold: dict[str, Any] = {}
        for hdr, val in raw_row_payload.items():
            fold = str(hdr).strip().lower().replace("_", " ")
            if fold and fold not in by_fold:
                by_fold[fold] = val
        for pref in _CST_PAYLOAD_PRODUCT_HEADER_PREFERENCE:
            fold = pref.replace("_", " ")
            if fold in by_fold:
                _add(by_fold[fold])
            underscored = pref.replace(" ", "_")
            if underscored in raw_row_payload:
                _add(raw_row_payload[underscored])

    return ordered


def _customer_alias_lookup(
    session: Session | None,
    customer_id: int | None,
    as_of: date | None,
    *,
    aliases: dict[str, list[CustomerArticleAlias]] | None = None,
    cache: dict[tuple[str, date | None], int | None] | None = None,
):
    """The row customer's confirmed, dated article alias for a token (D4), cached per customer, key
    and date.

    The customer's aliases are loaded at most once per ``cache`` (pass ``aliases`` to preload them
    per job), so no query runs per row.
    """
    memo: dict[Any, Any] = cache if cache is not None else {}

    def lookup(token: str) -> int | None:
        if session is None or customer_id is None:
            return None
        key = (customer_id, _product_token_key(token), as_of)
        if key not in memo:
            loaded_key = ("aliases", customer_id)
            if aliases is not None:
                loaded = aliases
            elif loaded_key in memo:
                loaded = memo[loaded_key]
            else:
                loaded = memo[loaded_key] = load_customer_article_aliases(session, customer_id=customer_id)
            memo[key] = resolve_customer_article_alias(
                session, customer_id=customer_id, article_token=token, as_of=as_of, aliases=loaded
            )
        return memo[key]

    return lookup


def older_column_identifiers(
    token: str | None,
    *,
    article_token: str | None = None,
    raw_row_payload: dict[str, Any] | None = None,
) -> list[tuple[str, str]]:
    """An older layout's identifiers for the standard matcher: every lookup token (mapped column,
    article and the payload's product columns). A value the payload holds under a Barcode, EAN or
    UPC header is a barcode (D-068 steps 3-5 apply to it), whichever column it was read from;
    every other token is an any-identifier."""
    tokens = collect_cst_product_lookup_tokens(
        primary=token, article_token=article_token, raw_row_payload=raw_row_payload
    )
    barcode_keys: set[str] = set()
    if isinstance(raw_row_payload, dict):
        for hdr, val in raw_row_payload.items():
            if str(hdr).strip().lower() in _PAYLOAD_BARCODE_HEADERS and val is not None:
                key = _product_token_key(str(val).strip())
                if key and key != "nan":
                    barcode_keys.add(key)
    return [(SLOT_BARCODE if _product_token_key(t) in barcode_keys else SLOT_ANY, t) for t in tokens]


def _payload_values(raw_row_payload: dict[str, Any] | None, header: str) -> list[str]:
    if not isinstance(raw_row_payload, dict):
        return []
    return [str(v).strip() for h, v in raw_row_payload.items() if v is not None and str(h).strip().lower() == header]


#: Older-layout payload headers whose value is a barcode.
_PAYLOAD_BARCODE_HEADERS = frozenset({"barcode", "ean", "upc"})


def older_column_match(
    idx: ProductResolutionIndex,
    token: str | None,
    *,
    article_token: str | None,
    raw_row_payload: dict[str, Any] | None,
    customer_alias: Callable[[str], int | None],
    as_of: date | None,
) -> tuple[int | None, dict[str, Any]]:
    """``(product_id, per-identifier check)`` for an older single-column row.

    Memory is unchanged (D-068 step 7): Product Master first through the standard matcher, then the
    customer's confirmed article aliases (as of the row date) for a row the catalogue leaves open,
    only narrowed among twins by lifecycle, or bound by a tenant-wide steward alias (the customer's
    own memory is the more specific).
    """
    identifiers = older_column_identifiers(token, article_token=article_token, raw_row_payload=raw_row_payload)
    match = resolve_product_by_identifiers(idx, identifiers, as_of=as_of)
    # The article is the customer's own column: it consults memory even when it repeats the barcode.
    return apply_customer_memory(
        idx, match, [t for _slot, t in identifiers], customer_alias, as_of=as_of,
        independent=[article_token] if article_token else (),
        articles=[t for t in (article_token, *_payload_values(raw_row_payload, "article")) if t],
    )


#: Row tier when the product came from a steward's mapping of the job's candidate.
STEWARD_MAPPING_TIER = "steward"


def record_steward_mapping(check: dict[str, Any] | None, product_id: int) -> dict[str, Any]:
    """The row's check once a steward's candidate mapping supplied the product, so the stored
    decision describes what loaded; the matcher's own result is kept under ``steward_mapping``."""
    out = dict(check or {})
    out["steward_mapping"] = {
        "product_id": int(product_id),
        "catalogue_result": out.get("result"),
        "catalogue_tier": out.get("tier"),
    }
    out.update(result="resolved", product_id=int(product_id), tier=STEWARD_MAPPING_TIER)
    out.pop("suggested_product_ids", None)
    out.pop("suggestion_reason", None)
    return out


def _older_layout_tier(pid: int | None, check: dict[str, Any]) -> str | None:
    """An older layout's row tier: "any_identifier" for a direct catalogue match (load report,
    steward labels; the field that matched is in the check); the check's own tier when the product
    was chosen another way (customer memory, lifecycle narrowing), so row and check agree."""
    tier = check.get("tier")
    if pid is None or tier in (MATCH_CUSTOMER_ALIAS, TIER_LIFECYCLE):
        return tier
    return SLOT_ANY


def resolve_product_id_for_sellthrough(
    idx: ProductResolutionIndex,
    token: str | None,
    *,
    session: Session | None = None,
    customer_id: int | None = None,
    article_token: str | None = None,
    raw_row_payload: dict[str, Any] | None = None,
    as_of: date | None = None,
    article_aliases: dict[str, list[CustomerArticleAlias]] | None = None,
    alias_cache: dict[tuple[str, date | None], int | None] | None = None,
) -> int | None:
    """An older single-column row's product through the product resolution standard (D-068).

    Candidate tokens = mapped primary + article + common payload product columns, matched against
    Product Master; then the customer's confirmed article aliases as of ``as_of``.
    """
    pid, _check = older_column_match(
        idx,
        token,
        article_token=article_token,
        raw_row_payload=raw_row_payload,
        customer_alias=_customer_alias_lookup(
            session, customer_id, as_of, aliases=article_aliases, cache=alias_cache
        ),
        as_of=as_of,
    )
    return pid


def _one_steward_product(resolved_products: dict[str, int], tokens: Iterable[str | None]) -> int | None:
    """The product a person chose for the row's codes; None when they chose different products for
    different codes: the row then stays with a person."""
    chosen = {
        int(resolved_products[key]) for t in tokens if (key := _product_token_key(t)) and key in resolved_products
    }
    return chosen.pop() if len(chosen) == 1 else None


def _steward_resolved_product_id(
    resolved_products: dict[str, int],
    *,
    primary: str | None,
    article_token: str | None = None,
    raw_row_payload: dict[str, Any] | None = None,
) -> int | None:
    return _one_steward_product(
        resolved_products,
        collect_cst_product_lookup_tokens(
            primary=primary, article_token=article_token, raw_row_payload=raw_row_payload
        ),
    )


# ---------------------------------------------------------------- identifier slots (N-0111, 2026-10-19)

# A row's product identifiers, by resolver slot, and the staging column each is stored in.
IDENTIFIER_STAGING_ATTRS: tuple[tuple[str, str], ...] = (
    (SLOT_PART_NUMBER, "raw_part_number_token"),
    (SLOT_BARCODE, "raw_barcode_token"),
    (SLOT_SALES_MODEL, "raw_sales_model_token"),
    (SLOT_ANY, "raw_product_token"),
    (SLOT_CUSTOMER_CODE, "raw_article_token"),
)
_NEW_SLOT_ATTRS = ("raw_part_number_token", "raw_barcode_token", "raw_sales_model_token")


def _line_value(line: Any, attr: str) -> str | None:
    value = line.get(attr) if isinstance(line, dict) else getattr(line, attr, None)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def line_uses_identifier_slots(line: Any) -> bool:
    """True when the row is resolved from its own identifier columns.

    A row from an older layout (the single product column, no part number / barcode / sales model
    column) keeps the former resolution exactly; so does any row from a structure that has no slots.
    """
    return any(_line_value(line, a) for a in _NEW_SLOT_ATTRS) or not _line_value(line, "raw_product_token")


def line_identifier_tokens(line: Any) -> dict[str, str]:
    """Every identifier the row carried, by slot (blank ones left out)."""
    out: dict[str, str] = {}
    for slot, attr in IDENTIFIER_STAGING_ATTRS:
        value = _line_value(line, attr)
        if value:
            out[slot] = value
    return out


def line_product_identifiers(line: Any) -> list[tuple[str, str]]:
    """The row's codes as ``resolve_line_product`` gives them to the matcher, for both layouts."""
    if line_uses_identifier_slots(line):
        return list(line_identifier_tokens(line).items())
    payload = line.get("raw_row_payload") if isinstance(line, dict) else getattr(line, "raw_row_payload", None)
    return older_column_identifiers(
        _line_value(line, "raw_product_token"),
        article_token=_line_value(line, "raw_article_token"),
        raw_row_payload=payload if isinstance(payload, dict) else None,
    )


def line_primary_token(line: Any) -> str | None:
    """The token a steward candidate is keyed by: the older single column, else the first identifier
    in the platform order (part number, barcode, sales model), else the customer's product code.
    A restricted-circulation barcode (a retailer's in-store code) is no barcode and keys nothing."""
    for attr in ("raw_product_token", "raw_part_number_token", "raw_barcode_token", "raw_sales_model_token", "raw_article_token"):
        value = _line_value(line, attr)
        if value and attr == "raw_barcode_token" and is_restricted_circulation_barcode(value):
            continue
        if value:
            return value
    return None


def resolve_line_product(
    idx: ProductResolutionIndex,
    line: Any,
    *,
    session: Session | None,
    customer_id: int | None,
    alias_cache: dict[tuple[str, date | None], int | None] | None = None,
    article_aliases: dict[str, list[CustomerArticleAlias]] | None = None,
) -> tuple[int | None, str | None, dict[str, Any] | None]:
    """``(product_id, match tier, per-identifier check)`` for a staged row.

    Both layouts go through the product resolution standard (D-068): separate identifier columns by
    slot, an older layout's single column as any-identifier. The row date is the as-of date.
    """
    as_of = line.get("period_start_date") if isinstance(line, dict) else getattr(line, "period_start_date", None)
    payload = line.get("raw_row_payload") if isinstance(line, dict) else getattr(line, "raw_row_payload", None)
    customer_alias = _customer_alias_lookup(
        session, customer_id, as_of, aliases=article_aliases, cache=alias_cache if alias_cache is not None else {}
    )
    if not line_uses_identifier_slots(line):
        pid, check = older_column_match(
            idx,
            _line_value(line, "raw_product_token"),
            article_token=_line_value(line, "raw_article_token"),
            raw_row_payload=payload if isinstance(payload, dict) else None,
            customer_alias=customer_alias,
            as_of=as_of,
        )
        # The older layout's tier stays "any_identifier" (load report, steward labels); the field
        # that matched is in the per-identifier check.
        return pid, _older_layout_tier(pid, check), check

    identifiers = line_identifier_tokens(line)
    match = resolve_product_by_identifiers(idx, identifiers, customer_code_alias=customer_alias, as_of=as_of)
    # Steward memory (Warren 2026-12-04, D-068 step 7): a token the steward mapped is this
    # customer's confirmed alias (exact key, as of the row's period). The standard decides when it
    # applies (never over a barcode); a row whose identifiers disagree stays with the steward.
    primary = line_primary_token(line)
    # Each non-barcode slot is its own column, so it consults memory even when it repeats the barcode.
    own = [t for slot, t in identifiers.items() if slot != SLOT_BARCODE and t]
    pid, check = apply_customer_memory(
        idx, match, [primary] if primary else [], customer_alias, as_of=as_of, independent=own,
        articles=[t for slot, t in identifiers.items() if slot == SLOT_CUSTOMER_CODE],
    )
    return pid, check.get("tier"), check


#: Job metadata key: the job's Product Master flags from matching (D-068), read by the Product Master
#: worklist. Barcode missing in the catalogue, identifier disagreeing with the barcode, and a part number
#: that decided over a model name.
CST_PRODUCT_FLAGS_KEY = "cst_product_flags"
_WORKLIST_FLAGS = (FLAG_BARCODE_MISSING, FLAG_DISAGREES_WITH_BARCODE, FLAG_PART_NUMBER_OVER_MODEL)


def tally_product_flags(
    tally: dict[tuple, dict[str, Any]], check: dict[str, Any] | None, *, customer_id: int | None
) -> None:
    """Count one row's worklist flags by (flag, identifier, product)."""
    for flag in (check or {}).get("flags") or ():
        code = flag.get("code")
        if code not in _WORKLIST_FLAGS:
            continue
        if code == FLAG_BARCODE_MISSING:
            key = (code, str(flag.get("barcode")), flag.get("product_id"))
            entry = {"code": code, "barcode": flag.get("barcode"), "product_id": flag.get("product_id"),
                     "catalogue_barcodes": flag.get("catalogue_barcodes") or []}
        else:
            key = (code, flag.get("slot"), str(flag.get("token")), (check or {}).get("product_id"))
            entry = {"code": code, "slot": flag.get("slot"), "token": flag.get("token"),
                     "barcode": flag.get("barcode"), "product_id": (check or {}).get("product_id"),
                     "identifier_product_ids": flag.get("product_ids") or []}
            if code == FLAG_PART_NUMBER_OVER_MODEL:
                key = (*key, str(flag.get("part_number")))
                entry["part_number"] = flag.get("part_number")
        held = tally.setdefault(key, {**entry, "rows": 0, "customer_ids": []})
        held["rows"] += 1
        if customer_id is not None and customer_id not in held["customer_ids"] and len(held["customer_ids"]) < 20:
            held["customer_ids"].append(int(customer_id))


def product_flag_summary(tally: dict[tuple, dict[str, Any]]) -> dict[str, Any]:
    """Every flag on the job (one entry per flag, identifier and product), most rows first, with
    totals per flag. Not capped: the Product Master worklist reads every entry. ``notes`` are no
    work: the row is matched, and a person can see why."""
    totals: dict[str, int] = {}
    for entry in tally.values():
        totals[entry["code"]] = totals.get(entry["code"], 0) + int(entry["rows"])
    entries = sorted(tally.values(), key=lambda e: (-int(e["rows"]), str(e.get("barcode") or e.get("token"))))
    note = FLAG_PART_NUMBER_OVER_MODEL
    return {
        "totals": totals,
        "entries": [e for e in entries if e["code"] != note],
        "notes": [e for e in entries if e["code"] == note],
    }


def _steward_resolved_product_id_for_line(resolved_products: dict[str, int], line: Any) -> int | None:
    """A steward-resolved candidate for any identifier the row carries."""
    if not line_uses_identifier_slots(line):
        payload = line.get("raw_row_payload") if isinstance(line, dict) else getattr(line, "raw_row_payload", None)
        return _steward_resolved_product_id(
            resolved_products,
            primary=_line_value(line, "raw_product_token"),
            article_token=_line_value(line, "raw_article_token"),
            raw_row_payload=payload if isinstance(payload, dict) else None,
        )
    return _one_steward_product(resolved_products, line_identifier_tokens(line).values())


def _upsert_customer_report_config(
    db: Session,
    *,
    customer_id: int,
    period_start_date: date | None,
    report_structure_type: str,
) -> None:
    cfg = db.scalar(
        select(CustomerReportConfig)
        .where(CustomerReportConfig.customer_id == customer_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if cfg is None:
        cfg = customer_report_config_defaults(customer_id=customer_id)
        cfg.report_structure_type = report_structure_type
        db.add(cfg)
    if period_start_date is not None and (
        cfg.last_report_received is None or period_start_date > cfg.last_report_received
    ):
        cfg.last_report_received = period_start_date
    if not cfg.report_structure_type:
        cfg.report_structure_type = report_structure_type
    db.add(cfg)


def _build_parse_mapping(
    db: Session,
    job: ImportJob,
    mapping: dict[str, str],
    template: ImportTemplate | None,
    *,
    customer_basis: str | None = None,
) -> tuple[dict, dict[str, Any]]:
    """``(parse mapping, money spec)``: money targets with the VAT basis in the name are split into
    the basis-less field each parser reads plus the basis it is on (``split_money_mapping``)."""
    from app.ingestion.pipeline import effective_mapping_template
    from app.services.imports.parsers.customer_sell_through_flat import normalize_cst_expected_columns
    from app.services.imports.parsers.customer_sell_through_measures import split_money_mapping

    expected = effective_mapping_template(job.source) if job.source else {}
    if template and template.expected_columns:
        for k, v in template.expected_columns.items():
            if isinstance(v, dict):
                expected.setdefault(k, {"aliases": list(v.get("aliases", []))})

    parse_mapping, money_spec = split_money_mapping(dict(mapping or {}), customer_basis or DEFAULT_VAT_BASIS)
    parse_mapping[EXPECTED_COLUMNS_META_KEY] = normalize_cst_expected_columns(expected)
    return parse_mapping, money_spec


def cst_vat_rate_for_customer(db: Session, customer_id: int, job: ImportJob | None = None) -> float | None:
    """The tenant VAT rate for a customer's data (the customer's country rate, else the tenant rate).

    None when not configured: money on the other basis is then never converted.
    """
    from app.services import commercial_tenant_profile

    cust = db.get(DimCustomer, int(customer_id))
    tenant = getattr(job, "tenant_id", None) or getattr(cust, "tenant_id", None) or "default"
    return commercial_tenant_profile.vat_rate_for_data(str(tenant), getattr(cust, "country_code", None))


def _money_flag_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    from app.services.imports.parsers.customer_sell_through_measures import MONEY_AUDIT_KEY

    counts: dict[str, int] = {}
    for row in rows:
        payload = row.get("raw_row_payload") if isinstance(row, dict) else None
        audit = payload.get(MONEY_AUDIT_KEY) if isinstance(payload, dict) else None
        for flag in (audit or {}).get("flags") or []:
            counts[flag] = counts.get(flag, 0) + 1
        if row.get("on_promo"):
            counts["on_promo"] = counts.get("on_promo", 0) + 1
    return counts


def _sniff_file_headers(file_bytes: bytes, filename: str, sheet_name: str | None = None) -> list[str]:
    from app.services.imports.parsers.customer_sell_through_flat import _normalize_text, _read_workbook_sheets

    try:
        for _name, raw in _read_workbook_sheets(file_bytes, filename, max_rows=10, sheet_name=sheet_name):
            if raw is not None and not raw.empty:
                return [str(_normalize_text(c) or "").strip() for c in raw.iloc[0].tolist()]
    except ValueError:
        return []
    return []


def _format_drift_warnings(job: ImportJob, current_headers: list[str]) -> list[str]:
    if not job.source or not isinstance(job.source.column_mapping_memory, dict):
        return []
    stored = job.source.column_mapping_memory
    stored_headers = list((stored.get("by_header_norm") or {}).keys())
    drift = detect_format_drift(current_headers, stored_headers, stored)
    if not drift or not drift.has_drift:
        return []
    return [
        f"Format drift detected: new={drift.new_columns} missing={drift.missing_columns}"
    ]


def _list_job_raw_files(db: Session, job: ImportJob) -> list[RawFileMetadata]:
    from app.services.imports.cst_batch import list_raw_files_for_job

    files = list_raw_files_for_job(db, int(job.id))
    group = (job.staged_metadata or {}).get("cst_group_upload")
    if group:
        return [raw for raw in files if raw.storage_key != group["original_storage_key"]]
    return files


def _raw_display_name(raw: RawFileMetadata) -> str:
    from app.services.imports.dsi_workbook import raw_file_display_name

    return raw_file_display_name(raw.storage_key)


def _load_job_file_bytes(db: Session, job: ImportJob) -> tuple[bytes | None, str | None]:
    raws = _list_job_raw_files(db, job)
    if not raws:
        return None, "No raw file metadata for this import job."
    storage = get_storage_backend()
    return storage.read(raws[0].storage_key), None


def _product_candidates(idx: ProductResolutionIndex, token: str, limit: int = 10) -> list[dict[str, Any]]:
    key = _product_token_key(token)
    out: list[dict[str, Any]] = []
    if key:
        for sku, pid in idx.sku_to_id.items():
            if key in sku or sku in key:
                out.append({"id": int(pid), "sku": sku})
                if len(out) >= limit:
                    return out
    for sku, pid in list(idx.sku_to_id.items())[:limit]:
        out.append({"id": int(pid), "sku": sku})
    return out[:limit]


def _location_candidates(db: Session, customer_id: int, token: str, limit: int = 10) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(CustomerLocation).where(CustomerLocation.customer_id == customer_id).limit(limit * 3)
    ).all()
    key = (token or "").strip().lower()
    out: list[dict[str, Any]] = []
    for loc in rows:
        code = (loc.location_code or "").strip().lower()
        name = (loc.location_name or "").strip().lower()
        if not key or key in code or key in name or code in key:
            out.append(
                {
                    "id": int(loc.id),
                    "location_code": loc.location_code,
                    "location_name": loc.location_name,
                }
            )
        if len(out) >= limit:
            break
    if not out:
        for loc in rows[:limit]:
            out.append(
                {
                    "id": int(loc.id),
                    "location_code": loc.location_code,
                    "location_name": loc.location_name,
                }
            )
    return out[:limit]


def _apply_ai_resolution_to_line(
    db: Session,
    *,
    line: ImportCustomerSellthroughStagingLine,
    customer_id: int,
    prod_idx: ProductResolutionIndex,
    ai_assist_used: list[bool],
) -> tuple[bool, bool]:
    product_ok = line.resolved_product_id is not None
    job_id = int(getattr(line, "import_job_id", 0) or 0)

    # Deterministic-first is already done by the caller (resolved_product_id set on exact match);
    # this runs only on miss, and goes through the SHARED resolver wrapper (deterministic→AI≥0.90),
    # same as DSI / shipment — not the bespoke direct call. Wrapper no-ops when AI is disabled.
    if not product_ok and line.raw_product_token:
        ai_id, ai_tag, suggestion = try_ai_token_resolution(
            raw_token=line.raw_product_token,
            token_type="product",
            candidates=_product_candidates(prod_idx, line.raw_product_token),
            import_type="customer_sell_through",
            job_id=job_id,
            extra_context={"customer_id": customer_id},
        )
        if suggestion is not None:
            ai_assist_used[0] = True
            line.raw_row_payload = stash_ai_suggestion_on_payload(
                line.raw_row_payload, token_type="product", suggestion=suggestion
            )
            if ai_id is not None and ai_tag == "ai_auto_resolved":
                line.resolved_product_id = int(ai_id)
                line.resolution_status = "ai_auto_resolved"
                product_ok = True
            else:
                line.resolution_status = "ai_suggested"

    location_ok = True
    if line.raw_location_token:
        loc_id = db.scalar(
            select(CustomerLocation.id).where(
                CustomerLocation.customer_id == customer_id,
                CustomerLocation.location_code == line.raw_location_token,
            )
        )
        if loc_id is not None:
            line.resolved_location_id = int(loc_id)
        else:
            ai_id, ai_tag, suggestion = try_ai_token_resolution(
                raw_token=line.raw_location_token,
                token_type="location",
                candidates=_location_candidates(db, customer_id, line.raw_location_token),
                import_type="customer_sell_through",
                job_id=job_id,
                extra_context={"customer_id": customer_id},
            )
            if suggestion is not None:
                ai_assist_used[0] = True
                line.raw_row_payload = stash_ai_suggestion_on_payload(
                    line.raw_row_payload, token_type="location", suggestion=suggestion
                )
                if ai_id is not None and ai_tag == "ai_auto_resolved":
                    line.resolved_location_id = int(ai_id)
                else:
                    location_ok = False
                    if line.resolution_status == "pending":
                        line.resolution_status = "ai_suggested"
            else:
                location_ok = False

    return product_ok, location_ok


NO_ON_HAND_MESSAGE = (
    "This file has units sold and no on-hand column. Upload it again marked Sales-only to load "
    "the units without stock, or add the customer's on-hand column."
)


NO_UNITS_MESSAGE = (
    "This file has on-hand and no units sold column. Upload it again marked Stock only to load "
    "the on-hand without touching sales, or add the customer's units sold column."
)


YEAR_PENDING_APPLY_MESSAGE = (
    "Not applied: this load has week or month numbers without a year. Confirm the year first."
)


def year_required_message(suggested: int | None) -> str:
    hint = f" The file name or folder suggests {suggested}." if suggested else ""
    return (
        "This file has week or month numbers without a year. Enter the year of the week numbers "
        f"and tick Year confirmed; nothing from this file loads until then.{hint}"
    )


def job_is_sales_only(job: ImportJob) -> bool:
    """N-0110: the operator marked this upload as sales-only (units, no stock position)."""
    meta = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    return bool(meta.get("cst_sales_only"))


def job_is_stock_only(job: ImportJob) -> bool:
    """N-0111: the operator marked this upload as stock-only (on-hand, no units sold)."""
    meta = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    return bool(meta.get("cst_stock_only"))


def job_confirmed_year(job: ImportJob) -> int | None:
    """N-0111: the year the uploader confirmed for week or month numbers without a year."""
    meta = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    try:
        year = int(meta.get("cst_confirmed_year") or 0)
    except (TypeError, ValueError):
        return None
    return year if 2000 <= year <= 2099 else None


def job_year_pending(job: ImportJob) -> bool:
    """N-0111: the job's files carry week numbers without a year and no year is confirmed yet."""
    meta = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    return bool(meta.get("cst_year_required")) and job_confirmed_year(job) is None


def _mark_year_required(job: ImportJob, entries: list[dict[str, Any]]) -> None:
    meta = dict(job.staged_metadata or {}) if isinstance(job.staged_metadata, dict) else {}
    meta["cst_year_required"] = to_jsonable(entries)
    job.staged_metadata = to_jsonable(meta)


def _store_load_parse(job: ImportJob, load_parse: dict[str, Any]) -> None:
    """Rows the parser could not stage and files it refused (N-0111 repair; see ``import_load_report``)."""
    meta = dict(job.staged_metadata or {}) if isinstance(job.staged_metadata, dict) else {}
    meta["cst_load_parse"] = to_jsonable(load_parse)
    job.staged_metadata = to_jsonable(meta)


def _job_feed_profile(cfg: CustomerReportConfig | None, job: ImportJob) -> dict[str, Any]:
    """The customer's feed profile with the tenant default week calendar (N-0111)."""
    from app.services.imports.parsers.customer_sell_through_grain import with_tenant_week_calendar

    raw = cfg.feed_profile_json if cfg and isinstance(cfg.feed_profile_json, dict) else None
    return with_tenant_week_calendar(raw, getattr(job, "tenant_id", None))


def rows_carry_on_hand(rows: list[dict[str, Any]] | None) -> bool:
    return any(isinstance(r, dict) and r.get("reported_soh") is not None for r in (rows or []))


def rows_carry_units(rows: list[dict[str, Any]] | None) -> bool:
    return any(isinstance(r, dict) and r.get("units_sold") is not None for r in (rows or []))


def _period_fields_for(grain: str | None, eff: date, week_calendar: dict[str, Any] | None) -> dict[str, Any]:
    """Grain fields when a steward-declared period replaces the file's period."""
    from app.services.imports.parsers.customer_sell_through_grain import day_fields, month_fields, week_fields

    if grain == "day":
        return day_fields(eff)
    if grain == "month":
        return month_fields(eff.year, eff.month) or {}
    iso = eff.isocalendar()
    fields = week_fields(iso[0], iso[1], week_calendar=week_calendar) or {}
    if fields.get("week_start_date") is None:
        fields["period_start_date"] = eff
    return fields


def _reported_weeks(rows: list[dict[str, Any]]) -> set[date]:
    return {
        monday_of_week(row["period_start_date"])
        for row in rows
        if row.get("period_start_date") is not None and row.get("period_grain") != "month"
    }


def _ingest_parse_result(
    db: Session,
    job: ImportJob,
    *,
    customer_id: int,
    result: Any,
    structure_type: str,
    summary_key: str,
    drift_warnings: list[str] | None = None,
    on_progress: Any = None,
    money_spec: dict[str, Any] | None = None,
) -> int:
    if result.error:
        _write_parse_failed(job, result.error)
        return 1
    if result.rows and not rows_carry_on_hand(result.rows) and not job_is_sales_only(job):
        _write_parse_failed(job, NO_ON_HAND_MESSAGE)
        return 1
    if result.rows and not rows_carry_units(result.rows) and not job_is_stock_only(job):
        _write_parse_failed(job, NO_UNITS_MESSAGE)
        return 1
    from app.services.imports.parsers.customer_sell_through_grain import (
        current_year_guesses,
        suggest_year_from_names,
    )

    # N-0111: week or month numbers without a year wait for the uploader to confirm the year.
    if current_year_guesses() and job_confirmed_year(job) is None:
        fname = getattr(job, "file_name", None)
        suggested = suggest_year_from_names(fname)
        _mark_year_required(job, [{"filename": fname, "suggested_year": suggested}])
        _write_parse_failed(job, year_required_message(suggested))
        return 1

    db.execute(
        delete(ImportCustomerSellthroughStagingLine).where(
            ImportCustomerSellthroughStagingLine.import_job_id == job.id
        )
    )
    db.flush()

    from app.services.imports.cst_mapping_candidates import (
        load_resolved_cst_candidates,
        upsert_cst_mapping_candidates,
    )

    resolved_products, resolved_locations = load_resolved_cst_candidates(db, job.id)
    prod_idx = _load_product_resolution_index(db, tenant_id=job.tenant_id)
    cfg = db.scalar(select(CustomerReportConfig).where(CustomerReportConfig.customer_id == customer_id))
    vat_basis = feed_profile_vat_basis(cfg)
    feed_profile = _job_feed_profile(cfg, job)
    from app.services.imports.parsers.customer_sell_through_grain import (
        stamp_period_grain,
        week_calendar_from_feed_profile,
    )

    week_calendar = week_calendar_from_feed_profile(feed_profile)
    resolved_n = 0
    unresolved_n = 0
    ai_assist_used = [False]
    total_rows = len(result.rows or [])
    if on_progress is not None:
        on_progress("resolving_tokens", "Resolving CST tokens", 0, total_rows or 1)

    vat_rate = cst_vat_rate_for_customer(db, customer_id, job)
    # Preloaded once: product matching makes no query per row (D-068).
    article_aliases = load_customer_article_aliases(db, customer_id=customer_id)
    alias_cache: dict[Any, Any] = {}
    product_flags: dict[tuple, dict[str, Any]] = {}
    writer = staging_writer(db)
    for idx, row in enumerate(result.rows):
        if isinstance(row, dict):
            apply_listing_seed_fields(row, feed_profile, session=db, customer_id=customer_id)
            stamp_period_grain(row, week_calendar)
            finalize_cst_money(row, money_spec=money_spec or {"customer_basis": vat_basis}, vat_rate=vat_rate)
        line = ImportCustomerSellthroughStagingLine(**row)
        line.resolved_customer_id = customer_id
        # D1: site_label first-class (verbatim); siteless reports stay NULL.
        if not getattr(line, "site_label", None) and line.raw_location_token:
            line.site_label = str(line.raw_location_token).strip() or None
        if not getattr(line, "vat_basis", None):
            line.vat_basis = vat_basis

        article_tok = getattr(line, "raw_article_token", None)
        payload = line.raw_row_payload if isinstance(line.raw_row_payload, dict) else None
        matched_pid: int | None = None
        if line.raw_product_token or payload or article_tok:
            # D-068 step 8: the row keeps its per-identifier evidence on this path too.
            as_of_row = getattr(line, "period_start_date", None)
            matched_pid, check = older_column_match(
                prod_idx,
                line.raw_product_token,
                article_token=article_tok,
                raw_row_payload=payload,
                customer_alias=_customer_alias_lookup(
                    db, customer_id, as_of_row, aliases=article_aliases, cache=alias_cache
                ),
                as_of=as_of_row,
            )
            line.product_identifier_check = check
            line.product_match_tier = _older_layout_tier(matched_pid, check)
            tally_product_flags(product_flags, check, customer_id=customer_id)
            if matched_pid is not None:
                line.resolved_product_id = matched_pid

        product_ok, location_ok = _apply_ai_resolution_to_line(
            db,
            line=line,
            customer_id=customer_id,
            prod_idx=prod_idx,
            ai_assist_used=ai_assist_used,
        )

        if not product_ok and matched_pid is not None:
            line.resolved_product_id = matched_pid
            product_ok = True

        # Candidate resolution fallback (steward-resolved tokens from a prior validate pass)
        if not product_ok:
            pid = _steward_resolved_product_id(
                resolved_products,
                primary=line.raw_product_token,
                article_token=article_tok,
                raw_row_payload=payload,
            )
            if pid is not None:
                line.resolved_product_id = pid
                product_ok = True
                line.product_match_tier = STEWARD_MAPPING_TIER
                line.product_identifier_check = record_steward_mapping(line.product_identifier_check, pid)
        if not location_ok and line.raw_location_token:
            loc_key = (line.raw_location_token or "").strip().lower()
            if loc_key and loc_key in resolved_locations:
                line.resolved_location_id = resolved_locations[loc_key]
                location_ok = True

        # FLAG ≠ BLOCK for unmapped sites: product alone is enough to resolve for apply.
        # Unmapped location stays on worklist via cst_location_token; site_label still carried.
        if product_ok and line.resolution_status in ("pending", "unresolved", "ai_auto_resolved"):
            line.resolution_status = "resolved"

        if product_ok:
            if line.resolution_status == "resolved":
                resolved_n += 1
            else:
                unresolved_n += 1
            # Learn article alias on co-occurrence (proposed only — steward confirms later).
            if article_tok and line.resolved_product_id is not None:
                propose_customer_article_alias(
                    db,
                    customer_id=customer_id,
                    article_token=article_tok,
                    product_id=int(line.resolved_product_id),
                    evidence={
                        "co_occurred_with": line.raw_product_token,
                        "import_job_id": job.id,
                    },
                )
        else:
            if line.resolution_status == "pending":
                line.resolution_status = "unresolved"
            unresolved_n += 1

        # Listing seed side-channel (LC-U1) — emit whenever marketplace+external_id present.
        upsert_cst_listing_seed(
            db,
            customer_id=customer_id,
            marketplace=getattr(line, "listing_marketplace", None),
            external_id=getattr(line, "listing_external_id", None),
            product_id=int(line.resolved_product_id) if line.resolved_product_id else None,
            import_job_id=job.id,
            raw=line.raw_row_payload if isinstance(line.raw_row_payload, dict) else None,
        )

        writer.add(staging_insert_row(line))
        if on_progress is not None and total_rows and ((idx + 1) % 50 == 0 or (idx + 1) == total_rows):
            on_progress("resolving_tokens", "Resolving CST tokens", idx + 1, total_rows)

    writer.flush()
    db.flush()
    if on_progress is not None:
        on_progress("building_candidates", "Building CST mapping candidates", total_rows or 1, total_rows or 1)
    upsert_cst_mapping_candidates(db, job.id)

    warnings = list(result.warnings or [])
    if drift_warnings:
        warnings = drift_warnings + warnings

    # Period: steward-declared (staged_metadata) + file-corroborated.
    meta = dict(job.staged_metadata or {}) if isinstance(job.staged_metadata, dict) else {}
    steward_period = None
    raw_declared = meta.get("declared_period_start") or meta.get("steward_period_start")
    if isinstance(raw_declared, str) and raw_declared.strip():
        try:
            steward_period = date.fromisoformat(raw_declared.strip()[:10])
        except ValueError:
            warnings.append(f"invalid declared_period_start={raw_declared!r}")
    period_report = corroborate_period(
        steward_declared=steward_period,
        file_inferred=result.period_start_date,
        filename=getattr(job, "original_filename", None),
    )
    report_weeks = _reported_weeks(result.rows)
    multi_week = len(report_weeks) >= 2
    if not multi_week and period_report["flags"]:
        warnings.extend(period_report["flags"])
    if period_report["period_start_date"] is not None:
        # Prefer corroborated/steward choice for config last_report_received.
        effective_period = period_report["period_start_date"]
    else:
        effective_period = result.period_start_date

    # Stamp steward/corroborated period onto staging lines.
    # Preserve pivoted / wide-week multi-period dates; overwrite single-period
    # file_inferred (a week-only filename takes the latest such week received by then) when steward wins.
    if effective_period is not None:
        distinct_periods = db.scalar(
            select(func.count(func.distinct(ImportCustomerSellthroughStagingLine.period_start_date))).where(
                ImportCustomerSellthroughStagingLine.import_job_id == job.id,
                ImportCustomerSellthroughStagingLine.period_start_date.is_not(None),
            )
        )
        if distinct_periods is None or int(distinct_periods) <= 1:
            first = next((r for r in result.rows if isinstance(r, dict) and r.get("period_grain")), None)
            fields: dict[str, Any] = {"period_start_date": effective_period}
            if first is not None and first.get("period_start_date") != effective_period:
                fields = _period_fields_for(first.get("period_grain"), effective_period, week_calendar)
                fields["period_start_date"] = fields.get("period_start_date") or effective_period
            db.execute(
                update(ImportCustomerSellthroughStagingLine)
                .where(ImportCustomerSellthroughStagingLine.import_job_id == job.id)
                .values(**fields)
            )
        else:
            db.execute(
                update(ImportCustomerSellthroughStagingLine)
                .where(
                    ImportCustomerSellthroughStagingLine.import_job_id == job.id,
                    ImportCustomerSellthroughStagingLine.period_start_date.is_(None),
                )
                .values(period_start_date=effective_period)
            )
        db.flush()

    report_period = max(report_weeks) if multi_week else effective_period
    if multi_week:
        period_report.update(
            period_start_date=report_period,
            file_inferred=report_period.isoformat(),
            source="row_periods",
            flags=[],
        )
    summary: dict[str, Any] = {
        "period_start_date": report_period.isoformat() if report_period else None,
        "period_corroboration": to_jsonable(period_report),
        "total_rows": len(result.rows),
        "resolved": resolved_n,
        "unresolved": unresolved_n,
        "warnings": warnings,
        "vat_basis": vat_basis,
        "money_flags": _money_flag_counts([r for r in result.rows if isinstance(r, dict)]),
        "vat_rate_configured": vat_rate is not None,
    }
    if ai_assist_used[0]:
        summary["ai_assist_used"] = True
    meta["cst_load_parse"] = to_jsonable(
        {"rows_not_staged": dict(getattr(result, "skipped_rows", None) or {}), "file_rows_refused": {},
         "files_not_read": [], "files_excluded": 0}
    )
    meta[summary_key] = to_jsonable(summary)
    meta[CST_PRODUCT_FLAGS_KEY] = to_jsonable(product_flag_summary(product_flags))
    job.staged_metadata = to_jsonable(meta)

    _upsert_customer_report_config(
        db,
        customer_id=customer_id,
        period_start_date=report_period,
        report_structure_type=structure_type,
    )
    for report_week in sorted(report_weeks) if multi_week else [report_period]:
        mark_cst_report_slot_received(
            db, customer_id=customer_id, period_start_date=report_week, import_job_id=job.id
        )

    if (job.import_mode or "").strip().lower() == "apply":
        from app.services.imports.customer_sell_through_apply import apply_customer_sellthrough_staging

        apply_customer_sellthrough_staging(db, job.id)

    return 0 if result.rows else 0


def _run_structure_handler(
    db: Session,
    job: ImportJob,
    mapping: dict[str, str],
    template: ImportTemplate | None,
    *,
    structure_type: str,
    summary_key: str,
    parse_fn,
    needs_db: bool = False,
    on_progress: Any = None,
) -> int:
    customer_id = resolve_customer_id_for_job(db, job)
    if customer_id is None:
        _write_parse_failed(
            job,
            "Could not resolve customer_id for this import job (set staged_metadata.customer_id or source customer).",
        )
        return 1

    if on_progress is not None:
        on_progress("parsing", f"Parsing CST ({structure_type})", 0, 1)

    raws = _list_job_raw_files(db, job)
    if not raws:
        _write_parse_failed(job, "No raw file metadata for this import job.")
        return 1
    storage_key = raws[0].storage_key
    cfg = db.scalar(select(CustomerReportConfig).where(CustomerReportConfig.customer_id == customer_id))
    parse_mapping, money_spec = _build_parse_mapping(
        db, job, mapping, template, customer_basis=feed_profile_vat_basis(cfg)
    )
    if structure_type == STRUCTURE_MTD_DELTA:
        parse_mapping["__customer_id__"] = customer_id

    fname = job.file_name or "upload"
    jid = int(job.id)
    sheet = (job.staged_metadata or {}).get("cst_worksheet")
    db.commit()
    file_bytes = get_storage_backend().read(storage_key)
    headers = _sniff_file_headers(file_bytes, fname, sheet)
    if needs_db:
        result = parse_fn(file_bytes, fname, parse_mapping, jid, db)
    else:
        result = parse_fn(file_bytes, fname, parse_mapping, jid)

    db.refresh(job)
    drift_warnings = _format_drift_warnings(job, headers)
    return _ingest_parse_result(
        db,
        job,
        customer_id=customer_id,
        result=result,
        structure_type=structure_type,
        summary_key=summary_key,
        drift_warnings=drift_warnings,
        on_progress=on_progress,
        money_spec=money_spec,
    )


def _handle_flat(
    db: Session,
    job: ImportJob,
    df: pd.DataFrame,
    mapping: dict[str, str],
    template: ImportTemplate | None,
    on_progress: Any = None,
) -> int:
    del df  # flat parser reads raw bytes (multi-sheet / header detection)

    customer_id = resolve_customer_id_for_job(db, job)
    fixed_customer_id = customer_id
    variable_customer = "raw_customer_token" in mapping.values()
    if customer_id is None and not variable_customer:
        _write_parse_failed(
            job,
            "Could not resolve customer_id for this import job (set staged_metadata.customer_id or source customer).",
        )
        return 1

    if on_progress is not None:
        on_progress("parsing", "Parsing CST flat report(s)", 0, 1)

    raws = _list_job_raw_files(db, job)
    if not raws:
        _write_parse_failed(job, "No raw file metadata for this import job.")
        return 1

    from app.services.imports.cst_batch import (
        GROUP_SOURCE_ROW_COLUMN,
        get_cst_excluded_filenames,
        get_cst_file_period_stamps,
    )

    excluded = get_cst_excluded_filenames(job)
    period_stamps = get_cst_file_period_stamps(job)
    storage = get_storage_backend()
    cfg = db.scalar(select(CustomerReportConfig).where(CustomerReportConfig.customer_id == customer_id))
    feed_profile = _job_feed_profile(cfg, job)
    group = (job.staged_metadata or {}).get("cst_group_upload")
    if group:
        # The uploaded detail sheet and customer allocation have already been selected.
        for key in ("row_filters", "preferred_sheet_names", "sales_sheet_names", "dual_header_merge"):
            feed_profile.pop(key, None)
    vat_basis = feed_profile_vat_basis(cfg)
    parse_mapping, money_spec = _build_parse_mapping(db, job, mapping, template, customer_basis=vat_basis)
    vat_rate = cst_vat_rate_for_customer(db, customer_id, job) if customer_id else None
    money_flags: dict[str, int] = {}
    product_flags: dict[tuple, dict[str, Any]] = {}
    from app.services.imports.parsers.customer_sell_through_grain import (
        stamp_period_grain,
        suggest_year_from_names,
        week_calendar_from_feed_profile,
        year_guess_log,
    )

    week_calendar = week_calendar_from_feed_profile(feed_profile)
    sales_only = job_is_sales_only(job)
    stock_only = job_is_stock_only(job)
    year_confirmed = job_confirmed_year(job) is not None
    year_required: list[dict[str, Any]] = []

    # Job-level steward declare (fallback when a file has no inference).
    meta = dict(job.staged_metadata or {}) if isinstance(job.staged_metadata, dict) else {}
    job_steward_period: date | None = None
    raw_declared = meta.get("declared_period_start") or meta.get("steward_period_start")
    if isinstance(raw_declared, str) and raw_declared.strip():
        try:
            job_steward_period = date.fromisoformat(raw_declared.strip()[:10])
        except ValueError:
            pass

    from app.services.imports.cst_feed_customers import approved_customer_ids, customer_token, scoped_key

    # Snapshot scalar input before releasing the connection. ORM access while parsing
    # would start a fresh transaction through SQLAlchemy's implicit refresh.
    jid = int(job.id)
    sheet = meta.get("cst_worksheet")
    if sheet:
        feed_profile["selected_sheet"] = sheet
    descriptors = [(_raw_display_name(r), r.storage_key) for r in raws]
    db.commit()
    parsed_files = []
    for parse_filename, storage_key in descriptors:
        fname = group["filename"] if group else parse_filename
        result = headers = None
        with year_guess_log() as guessed:
            if fname not in excluded:
                file_bytes = storage.read(storage_key)
                result = parse_flat_report(file_bytes, parse_filename, parse_mapping, jid, feed_profile=feed_profile)
                headers = _sniff_file_headers(file_bytes, parse_filename, sheet)
        parsed_files.append((fname, result, headers, bool(guessed)))

    db.refresh(job)
    approved = approved_customer_ids(db, job) if variable_customer else {}
    if variable_customer:
        from app.services.imports.cst_mapping_candidates import job_customer_decisions

        # This job's steward decisions win over the feed's aliases: ignored tokens stay held.
        for token, decided in job_customer_decisions(db, job.id).items():
            if decided is None:
                approved.pop(token, None)
            else:
                approved[token] = decided
        approved.pop("", None)  # a blank customer cell is never a customer (BACKLOG-300 group totals)
    customer_state = {}
    periods_by_customer = {}
    seeds_kept: set[tuple[int, str, str]] = set()
    db.execute(
        delete(ImportCustomerSellthroughStagingLine).where(
            ImportCustomerSellthroughStagingLine.import_job_id == job.id
        )
    )
    db.flush()

    from app.services.imports.cst_mapping_candidates import (
        load_resolved_cst_candidates,
        upsert_cst_mapping_candidates,
    )

    resolved_products, resolved_locations = load_resolved_cst_candidates(db, job.id)
    prod_idx = _load_product_resolution_index(db, tenant_id=job.tenant_id)
    alias_cache: dict[Any, Any] = {}
    article_aliases = load_customer_article_aliases(db, customer_id=customer_id) if customer_id else {}
    location_ids: dict[str, int | None] = {}
    resolved_n = 0
    unresolved_n = 0
    all_warnings: list[str] = []
    file_period_reports: list[dict[str, Any]] = []
    total_rows = 0
    periods_marked: set[date] = set()
    parse_errors: list[str] = []
    # N-0111 repair: what the parser could not stage, so the job reports every row it read.
    load_parse: dict[str, Any] = {"rows_not_staged": {}, "file_rows_refused": {}, "files_not_read": [], "files_excluded": 0}

    writer = staging_writer(db)

    def _refuse(reason: str, rows: int) -> None:
        refused = load_parse["file_rows_refused"]
        refused[reason] = int(refused.get(reason, 0)) + int(rows)

    for file_idx, (fname, result, headers, guessed) in enumerate(parsed_files):
        if fname in excluded:
            load_parse["files_excluded"] += 1
            file_period_reports.append(
                {
                    "filename": fname,
                    "excluded": True,
                    "period_start_date": None,
                    "flags": ["excluded"],
                }
            )
            continue

        if result.error:
            parse_errors.append(f"{fname}: {result.error}")
            load_parse["files_not_read"].append({"filename": fname, "reason": "parse_error", "error": result.error[:300]})
            file_period_reports.append(
                {
                    "filename": fname,
                    "excluded": False,
                    "period_start_date": None,
                    "flags": ["parse_error"],
                    "error": result.error,
                }
            )
            continue

        # N-0110: on-hand is the stock position. Units without it load only as sales-only.
        file_rows_read = len(result.rows) + sum(int(v) for v in (result.skipped_rows or {}).values())
        if result.rows and not rows_carry_on_hand(result.rows) and not sales_only:
            parse_errors.append(f"{fname}: {NO_ON_HAND_MESSAGE}")
            _refuse("no_on_hand", file_rows_read)
            file_period_reports.append(
                {
                    "filename": fname,
                    "excluded": False,
                    "period_start_date": None,
                    "flags": ["no_on_hand"],
                    "error": NO_ON_HAND_MESSAGE,
                }
            )
            continue

        # N-0111: on-hand without units loads only as stock-only, and never wipes sales.
        if result.rows and not rows_carry_units(result.rows) and not stock_only:
            parse_errors.append(f"{fname}: {NO_UNITS_MESSAGE}")
            _refuse("no_units", file_rows_read)
            file_period_reports.append(
                {
                    "filename": fname,
                    "excluded": False,
                    "period_start_date": None,
                    "flags": ["no_units"],
                    "error": NO_UNITS_MESSAGE,
                }
            )
            continue

        # N-0111: week or month numbers without a year wait for the uploader to confirm the year.
        # A steward period stamp for the file states the full date and counts as confirmed.
        if guessed and not year_confirmed and not period_stamps.get(fname) and job_steward_period is None:
            suggested = suggest_year_from_names(fname)
            message = year_required_message(suggested)
            year_required.append({"filename": fname, "suggested_year": suggested})
            parse_errors.append(f"{fname}: {message}")
            _refuse("year_required", file_rows_read)
            file_period_reports.append(
                {
                    "filename": fname,
                    "excluded": False,
                    "period_start_date": None,
                    "flags": ["year_required"],
                    "error": message,
                    "suggested_year": suggested,
                }
            )
            continue

        drift_warnings = _format_drift_warnings(job, headers)
        if drift_warnings:
            all_warnings.extend(f"{fname}: {w}" for w in drift_warnings)
        if result.warnings:
            all_warnings.extend(f"{fname}: {w}" for w in result.warnings)
        for reason, n in (result.skipped_rows or {}).items():
            not_staged = load_parse["rows_not_staged"]
            not_staged[reason] = int(not_staged.get(reason, 0)) + int(n)

        # Per-file steward stamp wins over job-level declare for corroboration.
        steward_period = job_steward_period
        stamp_raw = period_stamps.get(fname)
        if stamp_raw:
            try:
                steward_period = date.fromisoformat(stamp_raw[:10])
            except ValueError:
                all_warnings.append(f"{fname}: invalid cst_file_period_stamps={stamp_raw!r}")

        period_report = corroborate_period(
            steward_declared=steward_period,
            file_inferred=result.period_start_date,
            filename=fname,
        )
        effective_period = period_report["period_start_date"] or result.period_start_date
        row_periods = {
            r["period_start_date"] for r in result.rows if r.get("period_start_date") is not None
        }
        report_weeks = _reported_weeks(result.rows)
        multi_week = len(report_weeks) >= 2
        file_period = max(report_weeks) if multi_week else effective_period
        file_inferred = file_period if multi_week else result.period_start_date
        file_flags = [] if multi_week else list(period_report["flags"])
        all_warnings.extend(f"{fname}: {flag}" for flag in file_flags)

        file_period_reports.append(
            {
                "filename": fname,
                "excluded": False,
                "period_start_date": file_period.isoformat() if file_period else None,
                "file_inferred": file_inferred.isoformat() if file_inferred else None,
                "source": "row_periods" if multi_week else period_report.get("source"),
                "flags": file_flags,
            }
        )

        # Wide-week unpivot emits multiple period dates — keep them. Single-period
        # files guess a week's year from the receive date; steward/corroborated wins.
        is_wide_week = len(row_periods) >= 2

        for row in result.rows:
            # Keep source_row_number unique across files in one job.
            row["source_row_number"] = int(file_idx) * 1_000_000 + int(row["source_row_number"])
            payload = dict(row.get("raw_row_payload") or {})
            payload["_cst_source_file"] = fname
            row["raw_row_payload"] = payload
            if effective_period is not None:
                if is_wide_week:
                    if row.get("period_start_date") is None:
                        row["period_start_date"] = effective_period
                elif row.get("period_start_date") is None or (
                    steward_period is not None and row.get("period_start_date") != effective_period
                ):
                    # A steward-declared period replaces the file's; otherwise the row keeps
                    # its own period (the file-level guess is Monday-snapped).
                    row.update(_period_fields_for(row.get("period_grain"), effective_period, week_calendar))
                    row["period_start_date"] = row.get("period_start_date") or effective_period
            stamp_period_grain(row, week_calendar)
            if variable_customer:
                customer_id = approved.get(customer_token(row.get("raw_customer_token")))
                if customer_id not in customer_state:
                    row_cfg = db.scalar(select(CustomerReportConfig).where(CustomerReportConfig.customer_id == customer_id)) if customer_id else None
                    customer_state[customer_id] = (
                        load_customer_article_aliases(db, customer_id=customer_id) if customer_id else {},
                        {}, {}, feed_profile_vat_basis(row_cfg),
                        cst_vat_rate_for_customer(db, customer_id, job) if customer_id else None,
                    )
                article_aliases, alias_cache, location_ids, vat_basis, vat_rate = customer_state[customer_id]
            if customer_id is not None:
                apply_listing_seed_fields(row, feed_profile, session=db, customer_id=customer_id)
            if sheet:
                row["raw_row_payload"]["_cst_source_sheet"] = sheet
            finalize_cst_money(row, money_spec=money_spec, vat_rate=vat_rate)
            for flag, n in _money_flag_counts([row]).items():
                money_flags[flag] = money_flags.get(flag, 0) + n

            if group:
                payload = row["raw_row_payload"]
                row["source_row_number"] = int(payload.pop(GROUP_SOURCE_ROW_COLUMN))
                row["raw_customer_token"] = str(payload[group["customer_column"]])[:256]
                payload["_cst_source_sheet"] = group["sheet"]
            line = ImportCustomerSellthroughStagingLine(**row)
            line.resolved_customer_id = customer_id
            if not getattr(line, "site_label", None) and line.raw_location_token:
                line.site_label = str(line.raw_location_token).strip() or None
            if not getattr(line, "vat_basis", None):
                line.vat_basis = vat_basis

            product_ok = False
            article_tok = getattr(line, "raw_article_token", None)
            payload_dict = line.raw_row_payload if isinstance(line.raw_row_payload, dict) else None
            if line.raw_product_token or payload_dict or line_identifier_tokens(line):
                pid, tier, check = resolve_line_product(
                    prod_idx,
                    line,
                    session=db,
                    customer_id=customer_id,
                    alias_cache=alias_cache,
                    article_aliases=article_aliases,
                )
                line.product_identifier_check = check
                tally_product_flags(product_flags, check, customer_id=customer_id)
                if pid is None:
                    if variable_customer:
                        token = _product_token_key(line_primary_token(line))
                        pid = resolved_products.get(scoped_key(line.raw_customer_token, token))
                    else:
                        pid = _steward_resolved_product_id_for_line(resolved_products, line)
                    if pid is not None:
                        tier = STEWARD_MAPPING_TIER
                        line.product_identifier_check = record_steward_mapping(check, pid)
                if pid is not None:
                    line.resolved_product_id = pid
                    product_ok = True
                line.product_match_tier = tier

            if customer_id is not None and (token := line.raw_location_token):
                if token not in location_ids:
                    loc_id = db.scalar(
                        select(CustomerLocation.id).where(
                            CustomerLocation.customer_id == customer_id,
                            CustomerLocation.location_code == token,
                        )
                    )
                    location_key = token.strip().lower()
                    if variable_customer:
                        location_key = scoped_key(line.raw_customer_token, location_key)
                    location_ids[token] = int(loc_id) if loc_id is not None else resolved_locations.get(location_key)
                line.resolved_location_id = location_ids[token]

            if product_ok and customer_id is not None:
                line.resolution_status = "resolved"
                resolved_n += 1
                article_disagreed = any(
                    o["slot"] == SLOT_CUSTOMER_CODE
                    for o in (line.product_identifier_check or {}).get("overridden_slots", ())
                )
                if (
                    article_tok
                    and line.resolved_product_id is not None
                    and line.product_match_tier != "customer_alias"
                    and not article_disagreed
                ):
                    propose_customer_article_alias(
                        db,
                        customer_id=customer_id,
                        article_token=article_tok,
                        product_id=int(line.resolved_product_id),
                        evidence={
                            "co_occurred_with": line.raw_product_token or line_primary_token(line),
                            "import_job_id": job.id,
                        },
                        aliases=article_aliases,
                    )
            else:
                line.resolution_status = "unresolved"
                unresolved_n += 1

            # Listing seed side-channel even when product unresolved (proposed, product_id null).
            if customer_id is not None:
                seed = upsert_cst_listing_seed(
                    db,
                    customer_id=customer_id,
                    marketplace=getattr(line, "listing_marketplace", None),
                    external_id=getattr(line, "listing_external_id", None),
                    product_id=int(line.resolved_product_id) if line.resolved_product_id else None,
                    import_job_id=job.id,
                    raw=line.raw_row_payload if isinstance(line.raw_row_payload, dict) else None,
                )
                if seed is not None:
                    seeds_kept.add((int(seed.customer_id), seed.marketplace, seed.external_id))

                if line.period_start_date is not None:
                    periods_by_customer.setdefault(customer_id, set()).add(monday_of_week(line.period_start_date))

            writer.add(staging_insert_row(line))
            total_rows += 1
            if on_progress is not None and total_rows % 50 == 0:
                on_progress("resolving_tokens", "Resolving CST tokens", total_rows, max(total_rows, 1))

        if multi_week:
            periods_marked.update(report_weeks)
        elif effective_period is not None:
            periods_marked.add(monday_of_week(effective_period))

    writer.flush()
    if year_required:
        _mark_year_required(job, year_required)
    _store_load_parse(job, load_parse)
    if parse_errors and total_rows == 0:
        _write_parse_failed(job, "; ".join(parse_errors))
        return 1

    db.flush()
    upsert_cst_mapping_candidates(db, job.id)

    # Primary period for config last_report = latest file period (or sole).
    primary_period: date | None = None
    dated = [date.fromisoformat(r["period_start_date"]) for r in file_period_reports if r.get("period_start_date")]
    if dated:
        primary_period = max(dated)

    meta = dict(job.staged_metadata or {}) if isinstance(job.staged_metadata, dict) else {}
    meta.pop("customer_sellthrough_error", None)
    meta.pop("cst_customer_decisions_pending", None)
    meta["customer_sellthrough_flat"] = to_jsonable(
        {
            "period_start_date": str(primary_period) if primary_period else None,
            "total_rows": total_rows,
            "resolved": resolved_n,
            "unresolved": unresolved_n,
            "warnings": all_warnings + ([f"file_errors: {parse_errors}"] if parse_errors else []),
            "vat_basis": vat_basis,
            "money_flags": money_flags,
            "vat_rate_configured": vat_rate is not None,
            "file_count": len(raws),
        }
    )
    meta["cst_file_periods"] = to_jsonable(file_period_reports)
    meta[CST_PRODUCT_FLAGS_KEY] = to_jsonable(product_flag_summary(product_flags))
    meta["cst_multi_file"] = len(raws) > 1
    job.staged_metadata = to_jsonable(meta)
    # Drop stale parse-failed banner from a prior attempt once rows staged.
    if total_rows > 0:
        job.error_summary = None

    receipt_periods = periods_by_customer if variable_customer else {fixed_customer_id: periods_marked}
    for cid, weeks in receipt_periods.items():
        _upsert_customer_report_config(
            db, customer_id=cid, period_start_date=max(weeks, default=None) if variable_customer else primary_period,
            report_structure_type=STRUCTURE_FLAT,
        )
        for report_week in sorted(weeks):
            mark_cst_report_slot_received(db, customer_id=cid, period_start_date=report_week, import_job_id=job.id)
    if variable_customer:
        _withdraw_receipts_not_in(db, job.id, receipt_periods, seeds_kept)

    if (job.import_mode or "").strip().lower() == "apply":
        from app.services.imports.customer_sell_through_apply import apply_customer_sellthrough_staging

        apply_customer_sellthrough_staging(db, job.id)

    return 0 if total_rows else 0


_DEAD_JOB_STATUSES = ("failed", "cancelled", "canceled", "discarded")


def _withdraw_receipts_not_in(
    db: Session, job_id: int, kept: dict[int, set[date]], seeds_kept: set[tuple[int, str, str]] | None = None
) -> int:
    """A re-validated group job no longer reports some customer-weeks (a token was ignored or moved
    to another customer): what this job recorded for them is withdrawn.

    * Report slot: handed to another live (validated/loaded) file of that customer and week if one
      exists; otherwise a slot only this receipt made is removed, and a scheduled slot gets back the
      status its own dates give (due, late or missing).
    * Listing seeds this job proposed for a customer it no longer carries are removed, unless another
      live file still carries that customer.
    * ``last_report_received`` this job set for a customer it no longer carries is recomputed from
      the customer's received slots and its other live files.

    Lock order matches Validate (report config, then slot), so two Validates cannot deadlock.
    """
    from app.ingestion.pipeline import STAGE_LOADED, STAGE_VALIDATED
    from app.models.cst_listing_seed import CstListingSeed
    from app.models.customer_cst_report_slot import CustomerCstReportSlot

    Line = ImportCustomerSellthroughStagingLine
    Slot = CustomerCstReportSlot
    live = (ImportJob.stage.in_((STAGE_VALIDATED, STAGE_LOADED)), ImportJob.status.not_in(_DEAD_JOB_STATUSES))

    def other_live(customer_id: int, start: date | None = None, end: date | None = None):
        q = (select(Line.import_job_id).join(ImportJob, ImportJob.id == Line.import_job_id)
             .where(Line.import_job_id != job_id, Line.resolved_customer_id == customer_id, *live))
        if start is not None:
            q = q.where(Line.period_start_date >= start, Line.period_start_date < end)
        return db.scalar(q.order_by(Line.import_job_id.desc()).limit(1))

    slot_customers = sorted({int(c) for c in db.scalars(select(Slot.customer_id).where(Slot.import_job_id == job_id))})
    configs = {
        int(cfg.customer_id): cfg
        for cfg in db.scalars(
            select(CustomerReportConfig).where(CustomerReportConfig.customer_id.in_(slot_customers))
            .order_by(CustomerReportConfig.customer_id).with_for_update()
        )
    } if slot_customers else {}

    withdrawn = 0
    lost: dict[int, list[date]] = {}
    today = datetime.now(timezone.utc).date()
    for slot in db.scalars(select(Slot).where(Slot.import_job_id == job_id).order_by(Slot.id).with_for_update()).all():
        cid = int(slot.customer_id)
        if slot.week_start_date in kept.get(cid, set()):
            continue
        withdrawn += 1
        week_end = slot.week_start_date + timedelta(days=7)
        other = other_live(cid, slot.week_start_date, week_end)
        if other is not None:
            slot.import_job_id = int(other)
            continue
        lost.setdefault(cid, []).append(slot.week_start_date)
        if slot.due_at is None:
            db.delete(slot)
            continue
        # The scheduler's own rule (due Monday, late Tuesday, missing after): it only revisits last week.
        late_day = slot.due_at.date() + timedelta(days=1)
        slot.status = "missing" if today > late_day else "late" if today >= late_day else "due"
        slot.late_at = (datetime(late_day.year, late_day.month, late_day.day, tzinfo=timezone.utc)
                        if slot.status != "due" else None)
        slot.received_at = None
        slot.import_job_id = None

    if seeds_kept is not None:
        for seed in db.scalars(
            select(CstListingSeed).where(CstListingSeed.import_job_id == job_id, CstListingSeed.status == "proposed")
        ).all():
            key = (int(seed.customer_id), seed.marketplace, seed.external_id)
            if key in seeds_kept:
                continue
            other = other_live(int(seed.customer_id))
            if other is not None:
                seed.import_job_id = int(other)  # another live file of this customer still stands behind it
            else:
                db.delete(seed)
            withdrawn += 1

    db.flush()
    for cid, weeks in lost.items():
        cfg = configs.get(cid)
        last = cfg.last_report_received if cfg is not None else None
        if last is None or not any(w <= last < w + timedelta(days=7) for w in weeks):
            continue  # this job did not set it
        latest_slot = db.scalar(select(func.max(Slot.week_start_date)).where(Slot.customer_id == cid, Slot.status == "received"))
        latest_line = db.scalar(
            select(func.max(Line.period_start_date)).join(ImportJob, ImportJob.id == Line.import_job_id)
            .where(Line.import_job_id != job_id, Line.resolved_customer_id == cid, *live)
        )
        cfg.last_report_received = max((d for d in (latest_slot, latest_line) if d is not None), default=None)
        db.add(cfg)
    return withdrawn


def _handle_pivoted(
    db: Session,
    job: ImportJob,
    df: pd.DataFrame,
    mapping: dict[str, str],
    template: ImportTemplate | None,
    on_progress: Any = None,
) -> int:
    del df
    return _run_structure_handler(
        db,
        job,
        mapping,
        template,
        structure_type=STRUCTURE_PIVOTED,
        summary_key="customer_sellthrough_pivoted",
        parse_fn=parse_pivoted_report,
        on_progress=on_progress,
    )


def _handle_multi_sheet(
    db: Session,
    job: ImportJob,
    df: pd.DataFrame,
    mapping: dict[str, str],
    template: ImportTemplate | None,
    on_progress: Any = None,
) -> int:
    del df
    return _run_structure_handler(
        db,
        job,
        mapping,
        template,
        structure_type=STRUCTURE_MULTI_SHEET,
        summary_key="customer_sellthrough_multi_sheet",
        parse_fn=parse_multi_sheet_report,
        on_progress=on_progress,
    )


def _handle_mtd_delta(
    db: Session,
    job: ImportJob,
    df: pd.DataFrame,
    mapping: dict[str, str],
    template: ImportTemplate | None,
    on_progress: Any = None,
) -> int:
    del df
    return _run_structure_handler(
        db,
        job,
        mapping,
        template,
        structure_type=STRUCTURE_MTD_DELTA,
        summary_key="customer_sellthrough_mtd_delta",
        parse_fn=parse_mtd_delta_report,
        needs_db=True,
        on_progress=on_progress,
    )


def _handle_wide_extract(
    db: Session,
    job: ImportJob,
    df: pd.DataFrame,
    mapping: dict[str, str],
    template: ImportTemplate | None,
    on_progress: Any = None,
) -> int:
    del df
    return _run_structure_handler(
        db,
        job,
        mapping,
        template,
        structure_type=STRUCTURE_WIDE_EXTRACT,
        summary_key="customer_sellthrough_wide_extract",
        parse_fn=parse_wide_extract_report,
        on_progress=on_progress,
    )


def _write_parser_not_implemented(job: ImportJob, structure_type: str, message: str) -> None:
    meta = dict(job.staged_metadata or {}) if isinstance(job.staged_metadata, dict) else {}
    meta["customer_sellthrough_error"] = {
        "reason": "parser_not_implemented",
        "structure_type": structure_type,
        "message": message,
    }
    job.staged_metadata = to_jsonable(meta)
    job.stage = _STAGE_FAILED
    job.status = "completed_with_errors"
    job.error_summary = message[:500]


def job_received_on(job: ImportJob) -> date | None:
    """The day a job's file was received: ``staged_metadata.received_on`` (a replay of an
    older load keeps that load's day), else the day the job was created (N-0110)."""
    meta = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    raw = meta.get("received_on")
    if isinstance(raw, str) and raw.strip():
        try:
            return date.fromisoformat(raw.strip()[:10])
        except ValueError:
            pass
    created = getattr(job, "created_at", None)
    return created.date() if created is not None else None


def process_customer_sell_through(
    db: Session,
    job: ImportJob,
    df: pd.DataFrame,
    mapping: dict[str, str],
    template: ImportTemplate | None = None,
    on_progress: Any = None,
) -> int:
    """Dispatch on report structure type; Phase 0 handlers are not implemented yet.

    ``df`` is the parsed tabular file from the import pipeline (equivalent to decoded file bytes).
    Returns blocking error count (0 success path, 1 when parser skeleton stops the job).
    """
    meta = dict(job.staged_metadata or {}) if isinstance(job.staged_metadata, dict) else {}
    structure_type = meta.get("report_structure_type")
    if not isinstance(structure_type, str) or not structure_type.strip():
        structure_type = STRUCTURE_FLAT
        logger.warning(
            "customer_sell_through job_id=%s missing report_structure_type; defaulting to flat",
            job.id,
        )
    structure_type = structure_type.strip()

    handlers = {
        STRUCTURE_FLAT: _handle_flat,
        STRUCTURE_PIVOTED: _handle_pivoted,
        STRUCTURE_MULTI_SHEET: _handle_multi_sheet,
        STRUCTURE_MTD_DELTA: _handle_mtd_delta,
        STRUCTURE_WIDE_EXTRACT: _handle_wide_extract,
    }
    handler = handlers.get(structure_type)
    if handler is None:
        msg = f"Unknown structure type: {structure_type}"
        _write_parser_not_implemented(job, structure_type, msg)
        return 1

    from app.services.imports.parsers.customer_sell_through_grain import (
        confirmed_year,
        received_on_date,
        year_guess_log,
    )

    try:
        with received_on_date(job_received_on(job)), confirmed_year(job_confirmed_year(job)), year_guess_log():
            return handler(db, job, df, mapping, template, on_progress=on_progress)
    except NotImplementedError as exc:
        _write_parser_not_implemented(job, structure_type, str(exc))
        return 1
