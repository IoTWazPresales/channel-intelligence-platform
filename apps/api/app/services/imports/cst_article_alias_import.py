"""SCM / steward article-map import → customer_article_alias (proposed).

Column contract (synonyms accepted):
  Customer | Article code | Sales Model name

Resolves sales model → dim_product with the one product matcher (D-068), then stores
(customer_id, article) → product_id. Collisions (same customer+article →
multiple sales models) are reported and never auto-written. Confirmed aliases
are not overwritten. FLAG ≠ BLOCK — misses stay out of the table.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from io import BytesIO
from typing import Any, Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.tenant_scope import request_tenant_id
from app.models.customer_article_alias import CustomerArticleAlias
from app.models.dimensions import DimCustomer
from app.models.import_distributor_si import CustomerSourceTokenAlias
from app.services.imports.cst_d1 import is_alias_barred, normalize_article_token
from app.services.imports.distributor_sales_inventory import (
    ProductResolutionIndex,
    _load_product_resolution_index,
    _norm_key,
)
from app.services.imports.product_resolution_standard import (
    SLOT_SALES_MODEL,
    ProductIdentifierMatch,
    resolve_product_by_identifiers,
)
from app.services.imports.tenant_mapping_scope import effective_tenant_id, tenant_scope_predicate
from app.utils.json_safe import to_jsonable

_CUSTOMER_HEADER = frozenset({"customer", "customer name", "customer_name", "retailer"})
_ARTICLE_HEADER = frozenset(
    {"article code", "article", "article_code", "article no", "article_no", "retailer article"}
)
_MODEL_HEADER = frozenset(
    {
        "sales model name",
        "sales model",
        "sales_model_name",
        "sales_model",
        "model",
        "model name",
    }
)


@dataclass
class AliasImportSummary:
    rows_read: int = 0
    rows_deduped: int = 0
    proposed: int = 0
    updated_proposed: int = 0
    skipped_existing_confirmed: int = 0
    collisions: int = 0
    customer_unresolved: int = 0
    model_ambiguous: int = 0
    sku_twin_proposed: int = 0
    model_miss: int = 0
    blank_skipped: int = 0
    #: Restricted-circulation numbers (in-store codes) are never stored as aliases (D-068 addendum).
    restricted_barcode_skipped: int = 0
    collision_samples: list[dict[str, Any]] = field(default_factory=list)
    customer_unresolved_samples: list[str] = field(default_factory=list)
    model_miss_samples: list[str] = field(default_factory=list)
    model_ambiguous_samples: list[str] = field(default_factory=list)
    proposed_alias_ids: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _fold_header(raw: Any) -> str:
    return str(raw or "").strip().lower().replace("_", " ")


def _pick_columns(headers: Iterable[Any]) -> dict[str, str]:
    """Map logical role → original header name."""
    found: dict[str, str] = {}
    for h in headers:
        fold = _fold_header(h)
        if fold in _CUSTOMER_HEADER and "customer" not in found:
            found["customer"] = str(h)
        elif fold in _ARTICLE_HEADER and "article" not in found:
            found["article"] = str(h)
        elif fold in _MODEL_HEADER and "sales_model" not in found:
            found["sales_model"] = str(h)
    return found


def parse_article_alias_workbook(content: bytes) -> list[dict[str, str]]:
    """Parse first sheet of xlsx/xls into raw row dicts with canonical keys."""
    import openpyxl

    wb = openpyxl.load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        ws = wb[wb.sheetnames[0]]
        rows_iter = ws.iter_rows(values_only=True)
        header_row = next(rows_iter, None)
        if not header_row:
            return []
        colmap = _pick_columns(header_row)
        if len(colmap) < 3:
            raise ValueError(
                "Articles map requires Customer, Article code, and Sales Model name columns "
                f"(found headers: {[str(h) for h in header_row if h is not None][:12]})"
            )
        out: list[dict[str, str]] = []
        for raw in rows_iter:
            by_idx = {i: raw[i] if i < len(raw) else None for i in range(len(header_row))}
            header_to_val = {str(header_row[i]): by_idx.get(i) for i in range(len(header_row))}
            cust = str(header_to_val.get(colmap["customer"]) or "").strip()
            art = str(header_to_val.get(colmap["article"]) or "").strip()
            model = str(header_to_val.get(colmap["sales_model"]) or "").strip()
            if not cust and not art and not model:
                continue
            if art.lower() == "nan":
                art = ""
            if model.lower() == "nan":
                model = ""
            out.append({"customer": cust, "article": art, "sales_model": model})
        return out
    finally:
        wb.close()


def _resolve_customer_id(
    session: Session,
    scm_name: str,
    *,
    tenant_id: str | None = None,
) -> int | None:
    """Resolve a file's customer name with the platform's generic customer resolution.

    1. ``dim_customer.name`` (trimmed, case-insensitive) in the tenant.
    2. Approved ``customer_source_token_alias`` rows for the normalized name in the tenant,
       any scope, used only when they agree on one customer after merge redirect (the
       ``build_unique_approved_customer_alias_id_by_token`` rule the lineup resolver uses).

    Both follow customer merges. A redirect is refused when any customer on the
    chain is outside the import tenant. Anything else unresolved is reported by
    the caller. ``tenant_id`` None means the request tenant, else the default tenant.
    """
    from app.services.merge_redirect import follow_customer_merge_redirect_sync

    raw = (scm_name or "").strip()
    if not raw:
        return None
    tid = effective_tenant_id(tenant_id if tenant_id is not None else request_tenant_id.get())
    row = session.scalar(
        select(DimCustomer).where(
            func.lower(func.btrim(DimCustomer.name)) == raw.lower(),
            DimCustomer.tenant_id == tid,
        )
    )
    if row is not None:
        return follow_customer_merge_redirect_sync(session, int(row.id), tenant_id=tid)

    nt = _norm_key(raw)[:512]
    if not nt:
        return None
    alias_rows = list(
        session.execute(
            select(
                CustomerSourceTokenAlias.normalized_token,
                CustomerSourceTokenAlias.customer_id,
            ).where(
                CustomerSourceTokenAlias.status == "approved",
                CustomerSourceTokenAlias.normalized_token == nt,
                tenant_scope_predicate(CustomerSourceTokenAlias, tid),
            )
        ).all()
    )
    if not alias_rows:
        return None
    from app.services.imports.shipment_evidence_resolution_plan import (
        build_unique_approved_customer_alias_id_by_token,
    )

    redirect: dict[int, int] = {}
    kept: list[tuple[str, int]] = []
    for token, cid in alias_rows:
        followed = follow_customer_merge_redirect_sync(session, int(cid), tenant_id=tid)
        if followed is None:
            continue
        redirect[int(cid)] = int(followed)
        kept.append((str(token), int(cid)))
    if not kept:
        return None
    return build_unique_approved_customer_alias_id_by_token(kept, redirect=redirect).get(nt)


def alias_model_product(idx: ProductResolutionIndex, model: str) -> ProductIdentifierMatch:
    """The product a sales model names in an article list, from the one product matcher (D-068)."""
    return resolve_product_by_identifiers(idx, [(SLOT_SALES_MODEL, model)])


def import_article_alias_rows(
    session: Session,
    rows: list[dict[str, str]],
    *,
    source: str = "scm_upload",
    actor: str | None = None,
    tenant_id: str | None = None,
) -> AliasImportSummary:
    """Propose aliases from parsed rows. Does not confirm. Does not overwrite confirmed."""
    summary = AliasImportSummary(rows_read=len(rows))
    # exact-row dedupe
    seen_exact: set[tuple[str, str, str]] = set()
    cleaned: list[dict[str, str]] = []
    for r in rows:
        key = (
            (r.get("customer") or "").strip().lower(),
            (r.get("article") or "").strip().lower(),
            (r.get("sales_model") or "").strip().lower(),
        )
        if key in seen_exact:
            continue
        seen_exact.add(key)
        cleaned.append(r)
    summary.rows_deduped = len(cleaned)

    # The tenant given, else the one of the request.
    tid = effective_tenant_id(tenant_id if tenant_id is not None else request_tenant_id.get())
    idx = _load_product_resolution_index(session, tenant_id=tid)
    # Group models by (customer_id, article_key)
    grouped: dict[tuple[int, str], set[str]] = defaultdict(set)
    unresolved_customers: set[str] = set()
    customer_by_name: dict[str, int | None] = {}

    for r in cleaned:
        cust_raw = (r.get("customer") or "").strip()
        art_raw = (r.get("article") or "").strip()
        model_raw = (r.get("sales_model") or "").strip()
        if not cust_raw or not art_raw or not model_raw:
            summary.blank_skipped += 1
            continue
        if cust_raw not in customer_by_name:
            customer_by_name[cust_raw] = _resolve_customer_id(
                session, cust_raw, tenant_id=tenant_id
            )
        cid = customer_by_name[cust_raw]
        if cid is None:
            summary.customer_unresolved += 1
            unresolved_customers.add(cust_raw)
            continue
        art_key = normalize_article_token(art_raw)
        if not art_key:
            summary.blank_skipped += 1
            continue
        if is_alias_barred(art_key):
            summary.restricted_barcode_skipped += 1
            continue
        grouped[(cid, art_key)].add(model_raw)

    if unresolved_customers:
        summary.customer_unresolved_samples = sorted(unresolved_customers)[:20]

    now = datetime.now(timezone.utc).isoformat()
    for (cid, art_key), models in grouped.items():
        if len(models) > 1:
            summary.collisions += 1
            if len(summary.collision_samples) < 25:
                summary.collision_samples.append(
                    {
                        "customer_id": cid,
                        "article": art_key,
                        "sales_models": sorted(models),
                    }
                )
            continue

        model = next(iter(models))
        match = alias_model_product(idx, model)
        pid = match.product_id
        twin_pick = None
        if pid is None:
            from app.services.imports.cst_sku_twin_disambiguate import disambiguate_sales_model_sku_twins

            sm_ids = list(match.suggested_product_ids)
            if len(sm_ids) > 1:
                # Ranks the products the matcher left, for a proposed link a person confirms.
                twin_pick = disambiguate_sales_model_sku_twins(
                    session,
                    product_ids=sm_ids,
                    customer_id=cid,
                )
                if twin_pick is None:
                    summary.model_ambiguous += 1
                    if len(summary.model_ambiguous_samples) < 20:
                        summary.model_ambiguous_samples.append(model)
                    continue
                pid = int(twin_pick.product_id)
                summary.sku_twin_proposed += 1
            else:
                summary.model_miss += 1
                if len(summary.model_miss_samples) < 20:
                    summary.model_miss_samples.append(model)
                continue

        existing = session.scalar(
            select(CustomerArticleAlias).where(
                CustomerArticleAlias.customer_id == cid,
                CustomerArticleAlias.article_no_normalized == art_key,
            )
        )
        evidence = {
            "source": source,
            "sales_model_name": model,
            "imported_at": now,
            "actor": actor,
            "unique_pm_match": twin_pick is None,
        }
        if twin_pick is not None:
            evidence.update(twin_pick.as_evidence())
        if existing is None:
            row = CustomerArticleAlias(
                tenant_id=tid,
                customer_id=cid,
                article_no_normalized=art_key,
                product_id=int(pid),
                status="proposed",
                evidence_json=to_jsonable(evidence),
            )
            session.add(row)
            session.flush()
            summary.proposed += 1
            summary.proposed_alias_ids.append(int(row.id))
            continue

        if existing.status in ("confirmed", "active"):
            summary.skipped_existing_confirmed += 1
            continue

        # proposed / rejected — refresh target from SCM unique match
        existing.product_id = int(pid)
        existing.status = "proposed"
        prev = dict(existing.evidence_json or {}) if isinstance(existing.evidence_json, dict) else {}
        prev.update(evidence)
        prev["refreshed_from_import"] = True
        existing.evidence_json = to_jsonable(prev)
        session.add(existing)
        summary.updated_proposed += 1
        summary.proposed_alias_ids.append(int(existing.id))

    return summary


def confirm_scm_unique_proposed(
    session: Session,
    alias_ids: list[int],
    *,
    actor: str | None = None,
) -> dict[str, int]:
    """Confirm proposed aliases that carry SCM unique-match evidence."""
    from app.services.imports.cst_d1 import confirm_customer_article_alias

    confirmed = 0
    skipped = 0
    for aid in alias_ids:
        row = session.get(CustomerArticleAlias, int(aid))
        if row is None or row.status != "proposed":
            skipped += 1
            continue
        evidence = row.evidence_json if isinstance(row.evidence_json, dict) else {}
        if evidence.get("source") not in ("scm_upload", "scm_articles_xlsx"):
            skipped += 1
            continue
        from app.services.imports.cst_sku_twin_disambiguate import sku_twin_blocks_auto_confirm

        if sku_twin_blocks_auto_confirm(evidence):
            skipped += 1
            continue
        confirm_customer_article_alias(session, alias_id=int(aid), actor=actor or "scm_import")
        confirmed += 1
    return {"confirmed": confirmed, "skipped": skipped}
