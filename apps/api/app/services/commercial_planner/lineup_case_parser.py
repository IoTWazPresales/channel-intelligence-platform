"""Parser for current working lineup files uploaded to CommercialLineupCase.

Populates CommercialLineupLine rows from CSV or XLSX.
Creates an ImportJob audit record for every parse run.

Hard constraints (never violate):
- dap_evidence_local is stored as evidence only — never written to controlled_cost_amount.
- Never auto-creates products, customers, or distributors.
- Never touches HistoricalLineupImportLine.
"""
from __future__ import annotations

import io
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from collections.abc import Callable
from typing import Any

import pandas as pd
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenant_scope import request_tenant_id
from app.models.commercial_lineup import CommercialLineupCase, CommercialLineupLine
from app.models.commercial_planner import (
    CommercialCustomerTerm,
    CommercialDistributorTerm,
)
from app.models.dimensions import DimCustomer, DimDistributor, DimProduct
from app.models.ingestion import ImportJob, ImportTemplate, SourceDefinition
from app.services.catalog.product_lines import sellable_line_codes
from app.services.commercial_tenant_profile import vat_rate_for_data
from app.services.commercial_planner.lineup_business_unit_resolution import PRODUCT_MATCH_KEY, lineup_row_product
from app.services.commercial_planner.lineup_commercial_month_split import (
    HALF_YEAR_SPLIT_REQUIRES_MONTH_COLUMNS,
    HalfYearSplitRequiresMonthColumnsError,
    apply_month_derived_half_to_row_dict,
    attach_month_split_json_to_row_dict,
)
from app.services.commercial_planner.lineup_period_inference import (
    infer_case_product_line,
    infer_period_start,
)
from app.services.commercial_planner.lineup_pricing_resolution import (
    LineupTradeTermDefaults,
    resolve_lineup_pricing,
    sanitize_pct_evidence,
)
from app.services.commercial_planner.quarter_values import (
    ProductValues,
    load_values_async,
    quarter_of,
)
from app.services.commercial_planner.lineup_case_supersession import (
    decide_replacement_supersession,
    soft_supersede_lineup_case,
)
from app.services.imports.distributor_sales_inventory import ProductResolutionIndex
from app.services.imports.product_code_lookup import load_catalogue_async
from app.services.imports.product_resolution_standard import FLAG_PART_NUMBER_OVER_MODEL, match_note
from app.services.imports.received_products import ReceivedProducts
from app.services.imports.tenant_mapping_scope import effective_tenant_id
from app.services.lineup.new_customer_proposal import reporting_customer_ids
from app.services.lineup.reporting_gate import (
    cap_refused_rows,
    refusal_warning,
    split_rows_by_reporting,
)

_PCT_EVIDENCE_FIELDS = (
    "rebate_pct_evidence",
    "dealer_margin_pct_evidence",
    "distributor_margin_pct_evidence",
    "import_tax_pct_evidence",
    "vat_pct_evidence",
)

from app.services.commercial_planner.current_lineup_seed import (
    CurrentLineupSourceNotConfiguredError,
    ensure_lineup_import_seed,
)
from app.services.commercial_planner.lineup_customer_alias_resolution import (
    load_approved_customer_alias_id_by_token_async,
    resolve_lineup_customer_id_from_token,
)
from app.services.commercial_planner.lineup_header_mapping import build_commercial_lineup_column_map
from app.services.commercial_planner.lineup_open_channel import (
    CHANNEL_ROUTE_UPLOADED_CELL_KEY,
    STAGING_OPEN_CHANNEL_KEY,
    extract_distributor_name_from_channel_customer_cell,
)

# ── Header detection (row scan) ─────────────────────────────────────────────────

_HEADER_TOKENS = {"sku", "model", "part", "qty", "quantity", "units", "msrp", "srp", "dap", "promo"}


@dataclass
class ParseResult:
    case_id: int
    import_job_id: int
    total_rows: int
    resolved_products: int
    unresolved_products: int
    line_count: int
    warnings: list[str] = field(default_factory=list)
    # Rows for customers that are not reporting (reports expected off): refused, never written.
    # ``refused_rows`` is capped for size; ``refused_count`` is exact.
    refused_count: int = 0
    refused_rows: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class LineupParsePreview:
    """In-memory parse result (no DB writes)."""

    total_rows: int
    resolved_products: int
    unresolved_products: int
    unknown_customer_rows: int
    unknown_distributor_rows: int
    warnings: list[str]
    can_apply: bool
    rows: list[dict[str, Any]] = field(default_factory=list)
    # Rows an apply would refuse because their customer is not reporting.
    refused_not_reporting_rows: int = 0


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
        return None if pd.isna(f) else f
    except (TypeError, ValueError):
        return None


def _safe_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    return s if s and s.lower() not in ("nan", "none") else None


def _find_header_row(df: pd.DataFrame) -> int | None:
    """Scan first 12 rows for a header containing at least 2 of the known tokens."""
    for i in range(min(12, len(df))):
        row_vals = " ".join(str(v).lower() for v in df.iloc[i].values if pd.notna(v))
        hits = sum(1 for t in _HEADER_TOKENS if t in row_vals)
        if hits >= 2:
            return i
    return None


def _load_df(filename: str, file_bytes: bytes, *, sheet_name: str | None = None) -> pd.DataFrame:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext in ("xlsx", "xlsm"):
        xl = pd.ExcelFile(io.BytesIO(file_bytes))
        sheets = xl.sheet_names
        if sheet_name and sheet_name in sheets:
            chosen = sheet_name
        else:
            chosen = sheets[0]
            for name in sheets:
                sample = xl.parse(name, header=None, nrows=15)
                vals = " ".join(str(v).lower() for v in sample.values.flatten() if pd.notna(v))
                if "sku" in vals or "model" in vals:
                    chosen = name
                    break
        return xl.parse(chosen, header=None)
    return pd.read_csv(io.BytesIO(file_bytes), header=None, dtype=str)


def _build_customer_map(customers: list[DimCustomer]) -> dict[str, DimCustomer]:
    from app.services.merge_redirect import index_by_code_and_name

    return index_by_code_and_name(customers, merged_into_attr="merged_into_customer_id")


def _build_distributor_map(distributors: list[DimDistributor]) -> dict[str, DimDistributor]:
    from app.services.merge_redirect import index_by_code_and_name

    return index_by_code_and_name(distributors, merged_into_attr="merged_into_distributor_id")


def _resolve_pricing_for_row_dict(
    rd: dict[str, Any],
    *,
    sku_values: Callable[[int | None, int | None], ProductValues | None],
    customer_terms: dict[int, CommercialCustomerTerm],
    distributor_terms: dict[int, CommercialDistributorTerm],
    fallback_vat_rate_pct: float | None = None,
) -> tuple[float | None, float | None, dict[str, Any] | None, list[str]]:
    """Run the backwards SRP -> DAP calculator for one parsed row.

    ``sku_values(product_id, customer_id)``: the product's values for the line-up's quarter.
    Uses file evidence first, then trade-term / sku-assumption fallbacks. VAT with neither a file
    nor a SKU rate takes ``fallback_vat_rate_pct`` (the case country's rate, or the tenant rate
    when the case names no country); with none of these the row is not priced. Returns
    (calc_dap_cost_currency, calc_profit_total, pricing_chain_json, pricing_flags).
    No-op (all None) when there is no SRP to price from.
    """
    srp = rd.get("msrp_local")
    if srp is None:
        return None, None, None, []

    product_id = rd.get("product_id")
    customer_id = rd.get("customer_id")
    distributor_id = rd.get("distributor_id")

    values = sku_values(product_id, customer_id)
    cust_term = customer_terms.get(customer_id) if customer_id is not None else None
    dist_term = distributor_terms.get(distributor_id) if distributor_id is not None else None

    defaults = LineupTradeTermDefaults(
        dealer_margin_pct=float(cust_term.customer_margin_pct) if cust_term else None,
        rebate_pct=float(cust_term.customer_rebate_pct) if cust_term else None,
        distributor_margin_pct=float(dist_term.distributor_margin_pct) if dist_term else None,
        vat_rate_pct=(
            values.vat_rate_pct
            if values is not None and values.vat_rate_pct is not None
            else fallback_vat_rate_pct
        ),
        roe_local_per_cost_currency=values.fx_plan_currency_per_cost_currency if values else None,
        controlled_cost_amount=values.controlled_cost_amount if values else None,
    )

    resolution = resolve_lineup_pricing(
        srp_inc_vat_local=srp,
        quantity_units=rd.get("quantity_units"),
        file_vat_pct=rd.get("vat_pct_evidence"),
        file_dealer_margin_pct=rd.get("dealer_margin_pct_evidence"),
        file_rebate_pct=rd.get("rebate_pct_evidence"),
        file_distributor_margin_pct=rd.get("distributor_margin_pct_evidence"),
        file_import_tax_pct=rd.get("import_tax_pct_evidence"),
        file_roe=rd.get("roe_evidence"),
        defaults=defaults,
        evidence={
            "actual_dap_evidence_local": rd.get("actual_dap_evidence_local"),
            "dap_evidence_local": rd.get("dap_evidence_local"),
            "dealer_price_evidence_local": rd.get("dealer_price_evidence_local"),
            "net_price_evidence_local": rd.get("net_price_evidence_local"),
            "disti_cost_evidence_local": rd.get("disti_cost_evidence_local"),
            "old_srp_local": rd.get("old_srp_local"),
        },
    )
    return (
        resolution.result.calc_dap_cost_currency,
        resolution.result.calc_profit_total,
        resolution.pricing_chain,
        resolution.flags,
    )


async def _load_product_index(db: AsyncSession, tenant_id: str | None = None) -> ProductResolutionIndex:
    return await load_catalogue_async(db, tenant_id)


def _parse_file_to_row_dicts(
    filename: str,
    file_bytes: bytes,
    *,
    product_index: ProductResolutionIndex,
    customer_map: dict[str, DimCustomer],
    distributor_map: dict[str, DimDistributor],
    customer_alias_map: dict[str, int] | None = None,
    customers_by_id: dict[int, DimCustomer] | None = None,
    row_limit: int | None = None,
    sheet_name: str | None = None,
    period_label: str | None = None,
    period_start: date | None = None,
    received: ReceivedProducts | None = None,
) -> tuple[list[dict[str, Any]], list[str], int, int, int, int, int, list[str]]:
    """Parse tabular file into serialisable row dicts. Returns rows, warnings, counts, header.

    The period dates the rows for the product matcher: ``period_start``, else what the label and
    the month columns say.
    """
    warnings: list[str] = []
    raw_df = _load_df(filename, file_bytes, sheet_name=sheet_name)
    header_row = _find_header_row(raw_df)
    if header_row is None:
        header_row = 0
        warnings.append("Could not detect header row; using row 0 as header.")

    header = [str(v).strip() for v in raw_df.iloc[header_row].values]
    data_df = raw_df.iloc[header_row + 1 :].copy()
    data_df.columns = header  # type: ignore[assignment]
    data_df = data_df.reset_index(drop=True)
    col_map = build_commercial_lineup_column_map(header)
    if not col_map:
        warnings.append("No recognisable columns found in file; no lines would be written.")

    out: list[dict[str, Any]] = []
    total_rows = 0
    resolved_products = 0
    unresolved_products = 0
    unknown_customer_rows = 0
    unknown_distributor_rows = 0
    as_of = period_start or infer_period_start(period_label, header)[0]
    alias_map = customer_alias_map or {}
    cust_by_id = customers_by_id or {}

    for row_idx, row in data_df.iterrows():
        if row_limit is not None and len(out) >= row_limit:
            break
        raw: dict[str, Any] = {}
        for dest_field, src_col in col_map.items():
            raw[dest_field] = row.get(src_col)

        all_empty = all(_safe_str(v) is None for v in raw.values())
        if all_empty:
            continue

        total_rows += 1
        diag: list[str] = []

        sku_raw = _safe_str(raw.get("sku_raw"))
        part_number_raw = _safe_str(raw.get("part_number_raw"))
        model_raw = _safe_str(raw.get("model_raw"))
        customer_token_val = _safe_str(raw.get("customer_token"))
        distributor_token_val = _safe_str(raw.get("distributor_token"))
        base_unit_raw = _safe_str(raw.get("base_unit_raw"))

        channel_dist_hint = extract_distributor_name_from_channel_customer_cell(customer_token_val)
        open_channel_row = channel_dist_hint is not None
        channel_uploaded_cell = customer_token_val if open_channel_row else None
        if open_channel_row:
            customer_token_val = None

        resolved_customer: DimCustomer | None = None
        if customer_token_val:
            resolved_cid = resolve_lineup_customer_id_from_token(
                customer_token_val,
                customer_map=customer_map,
                customer_alias_map=alias_map,
                customers_by_id=cust_by_id,
            )
            if resolved_cid is not None:
                resolved_customer = cust_by_id.get(resolved_cid)
            if resolved_customer is None:
                diag.append("unknown_customer")
                unknown_customer_rows += 1

        resolved_distributor: DimDistributor | None = None
        if distributor_token_val:
            resolved_distributor = distributor_map.get(distributor_token_val.lower())
            if resolved_distributor is None:
                diag.append("unknown_distributor")
                unknown_distributor_rows += 1
        elif open_channel_row and channel_dist_hint:
            resolved_distributor = distributor_map.get(channel_dist_hint.lower())
            if resolved_distributor is None:
                diag.append("unknown_distributor")
                unknown_distributor_rows += 1

        # After the distributor: what it received comes before the catalogue dates (D-068).
        match = lineup_row_product(
            product_index,
            sku=sku_raw,
            part_number=part_number_raw,
            model=model_raw,
            as_of=as_of,
            tie_break=received.tie_break(resolved_distributor.id, as_of)
            if received is not None and resolved_distributor is not None
            else None,
        )
        resolved_product = product_index.products_by_id[match.product_id] if match.product_id is not None else None
        product_note = match_note(match, product_index)
        if any(f.get("code") == FLAG_PART_NUMBER_OVER_MODEL for f in match.flags):
            diag.append(FLAG_PART_NUMBER_OVER_MODEL)

        if resolved_product is None:
            diag.append("unresolved_product")
            unresolved_products += 1
        else:
            resolved_products += 1

        uploaded_by_header: dict[str, str] = {}
        for col in data_df.columns:
            cell = _safe_str(row.get(col))
            if cell:
                uploaded_by_header[str(col).strip()] = cell

        payload_keys = {
            "sku_raw",
            "part_number_raw",
            "model_raw",
            "customer_token",
            "distributor_token",
            "quantity_units",
            "msrp_local",
            "old_srp_local",
            "promo_price_evidence_local",
            "dap_evidence_local",
            "actual_dap_evidence_local",
            "dealer_price_evidence_local",
            "net_price_evidence_local",
            "disti_cost_evidence_local",
            "rebate_pct_evidence",
            "dealer_margin_pct_evidence",
            "distributor_margin_pct_evidence",
            "import_tax_pct_evidence",
            "roe_evidence",
            "vat_pct_evidence",
            "base_unit_raw",
        }
        raw_row_payload: dict[str, Any] = {
            dest: _safe_str(val) for dest, val in raw.items() if dest in payload_keys and val is not None
        }
        raw_row_payload["uploaded"] = uploaded_by_header
        if match.outcomes:
            raw_row_payload[PRODUCT_MATCH_KEY] = {"decided_by": match.decided_by, "result": match.result, "note": product_note}
        if open_channel_row:
            raw_row_payload[STAGING_OPEN_CHANNEL_KEY] = True
            if channel_uploaded_cell:
                raw_row_payload[CHANNEL_ROUTE_UPLOADED_CELL_KEY] = channel_uploaded_cell
                raw_row_payload["customer_token"] = channel_uploaded_cell

        msrp_local = _safe_float(raw.get("msrp_local"))
        pct_evidence: dict[str, float | None] = {}
        for field in _PCT_EVIDENCE_FIELDS:
            raw_pct = _safe_float(raw.get(field))
            clean_pct = sanitize_pct_evidence(raw_pct, reference_price=msrp_local)
            if raw_pct is not None and clean_pct is None and "pct_evidence_out_of_range" not in diag:
                diag.append("pct_evidence_out_of_range")
            pct_evidence[field] = clean_pct

        out.append(
            {
                "source_row_number": int(row_idx) + 1,
                "product_id": resolved_product.id if resolved_product else None,
                "product_sku": resolved_product.sku if resolved_product else None,
                "customer_id": resolved_customer.id if resolved_customer else None,
                "customer_token": customer_token_val,
                "distributor_id": resolved_distributor.id if resolved_distributor else None,
                "sku_raw": sku_raw,
                "part_number_raw": part_number_raw,
                "model_raw": model_raw,
                "base_unit_raw": base_unit_raw,
                "quantity_units": _safe_float(raw.get("quantity_units")),
                "msrp_local": msrp_local,
                "old_srp_local": _safe_float(raw.get("old_srp_local")),
                "promo_price_evidence_local": _safe_float(raw.get("promo_price_evidence_local")),
                "dap_evidence_local": _safe_float(raw.get("dap_evidence_local")),
                "actual_dap_evidence_local": _safe_float(raw.get("actual_dap_evidence_local")),
                "dealer_price_evidence_local": _safe_float(raw.get("dealer_price_evidence_local")),
                "net_price_evidence_local": _safe_float(raw.get("net_price_evidence_local")),
                "disti_cost_evidence_local": _safe_float(raw.get("disti_cost_evidence_local")),
                "rebate_pct_evidence": pct_evidence["rebate_pct_evidence"],
                "dealer_margin_pct_evidence": pct_evidence["dealer_margin_pct_evidence"],
                "distributor_margin_pct_evidence": pct_evidence["distributor_margin_pct_evidence"],
                "import_tax_pct_evidence": pct_evidence["import_tax_pct_evidence"],
                "roe_evidence": _safe_float(raw.get("roe_evidence")),
                "vat_pct_evidence": pct_evidence["vat_pct_evidence"],
                "diagnostic_codes": diag,
                "row_status": "resolved" if resolved_product else "unresolved",
                "raw_row_payload": raw_row_payload,
            }
        )

    return (
        out,
        warnings,
        total_rows,
        resolved_products,
        unresolved_products,
        unknown_customer_rows,
        unknown_distributor_rows,
        list(data_df.columns),
    )


async def preview_current_lineup_file(
    db: AsyncSession,
    filename: str,
    file_bytes: bytes,
    *,
    sample_limit: int = 150,
) -> LineupParsePreview:
    """Parse file without writing lineup lines (preview before apply)."""
    customers = (await db.execute(select(DimCustomer))).scalars().all()
    distributors = (await db.execute(select(DimDistributor))).scalars().all()
    product_index = await _load_product_index(db)
    customer_map = _build_customer_map(list(customers))
    customers_by_id = {int(c.id): c for c in customers}
    customer_alias_map = await load_approved_customer_alias_id_by_token_async(db)
    distributor_map = _build_distributor_map(list(distributors))

    rows, warnings, total_rows, resolved_products, unresolved_products, unk_cust, unk_dist, _header = (
        _parse_file_to_row_dicts(
            filename,
            file_bytes,
            product_index=product_index,
            customer_map=customer_map,
            distributor_map=distributor_map,
            customer_alias_map=customer_alias_map,
            customers_by_id=customers_by_id,
            row_limit=sample_limit,
            received=ReceivedProducts(),
        )
    )
    refused_n = 0
    if any(r.get("customer_id") is not None for r in rows):
        _kept, refused = split_rows_by_reporting(rows, await reporting_customer_ids(db))
        refused_n = len(refused)
        refused_numbers = {r["source_row_number"] for r in refused}
        for r in rows:
            if r.get("source_row_number") in refused_numbers:
                codes = list(r.get("diagnostic_codes") or [])
                r["diagnostic_codes"] = [*codes, "customer_not_reporting"]
        if refused_n:
            warnings.append(refusal_warning(refused_n))
    return LineupParsePreview(
        total_rows=total_rows,
        resolved_products=resolved_products,
        unresolved_products=unresolved_products,
        unknown_customer_rows=unk_cust,
        unknown_distributor_rows=unk_dist,
        warnings=warnings,
        can_apply=total_rows > 0 and resolved_products > 0,
        rows=rows,
        refused_not_reporting_rows=refused_n,
    )


async def parse_current_lineup_file(
    db: AsyncSession,
    case_id: int,
    filename: str,
    file_bytes: bytes,
    *,
    existing_import_job_id: int | None = None,
    template_slug: str = "current_lineup",
    source_code: str = "current_lineup_system",
    sheet_name: str | None = None,
    folder_path: str | None = None,
) -> ParseResult:
    """Parse an uploaded lineup file and write CommercialLineupLine rows.

    Creates an ImportJob audit record tagged ``template_slug`` (default ``current_lineup``; the
    unified Import-Centre path passes ``unified_lineup``).
    dap_evidence_local is stored as evidence only — never written to controlled_cost_amount.
    """
    now = datetime.now(tz=timezone.utc)

    case = await db.get(CommercialLineupCase, case_id)
    if case is None:
        raise ValueError(f"CommercialLineupCase id={case_id} not found")

    # Idempotent seed: upsert template + insert the system source if missing.
    await ensure_lineup_import_seed(db, template_slug=template_slug, source_code=source_code)

    # Resolve source_definition for the lineup template (required FK).
    source = await db.scalar(
        select(SourceDefinition)
        .join(ImportTemplate, ImportTemplate.id == SourceDefinition.import_template_id)
        .where(ImportTemplate.slug == template_slug, SourceDefinition.code == source_code)
        .limit(1)
    )
    if source is None:
        tpl = await db.scalar(select(ImportTemplate).where(ImportTemplate.slug == template_slug))
        remediation = (
            "From the apps/api directory run: alembic upgrade head "
            "(current_lineup seed 20260428_0021 / unified_lineup seed 20260628_0056 or later). "
            "If developing locally, ensure PYTHONPATH includes the app package."
        )
        if tpl is None:
            raise CurrentLineupSourceNotConfiguredError(
                f"Import template {template_slug!r} is missing after seed attempt.",
                remediation=remediation,
            )
        raise CurrentLineupSourceNotConfiguredError(
            f"SourceDefinition {source_code!r} is missing after seed attempt.",
            remediation=remediation,
        )
    source_id = source.id

    if existing_import_job_id is not None:
        job = await db.get(ImportJob, existing_import_job_id)
        if job is None:
            raise ValueError(f"ImportJob id={existing_import_job_id} not found for lineup parse")
        job.status = "running"
        job.file_name = filename
        job.error_summary = None
        job.started_at = now
        job.completed_at = None
    else:
        job = ImportJob(
            tenant_id=effective_tenant_id(request_tenant_id.get()),
            source_id=source_id,
            template_slug=template_slug,
            import_mode="apply",
            status="running",
            file_name=filename,
            started_at=now,
        )
        db.add(job)
    await db.flush()

    parse_opts: dict[str, Any] = {}
    if isinstance(job.staged_metadata, dict):
        raw_opts = job.staged_metadata.get("lineup_parse_options")
        if isinstance(raw_opts, dict):
            parse_opts = raw_opts
    effective_sheet = sheet_name or parse_opts.get("sheet_name")
    effective_folder = folder_path or parse_opts.get("folder_path")

    try:
        # Everything the rows are matched against belongs to the tenant of the job.
        tenant_id = effective_tenant_id(getattr(job, "tenant_id", None))
        customers = (await db.execute(select(DimCustomer).where(DimCustomer.tenant_id == tenant_id))).scalars().all()
        distributors = (
            await db.execute(select(DimDistributor).where(DimDistributor.tenant_id == tenant_id))
        ).scalars().all()
        product_index = await _load_product_index(db, tenant_id)
        customer_map = _build_customer_map(list(customers))
        customers_by_id = {int(c.id): c for c in customers}
        customer_alias_map = await load_approved_customer_alias_id_by_token_async(db, tenant_id)
        distributor_map = _build_distributor_map(list(distributors))

        received = ReceivedProducts()
        row_dicts, warnings, total_rows, resolved_products, unresolved_products, _, _, header_cols = (
            _parse_file_to_row_dicts(
                filename,
                file_bytes,
                product_index=product_index,
                customer_map=customer_map,
                distributor_map=distributor_map,
                customer_alias_map=customer_alias_map,
                customers_by_id=customers_by_id,
                row_limit=None,
                sheet_name=effective_sheet,
                period_label=case.period_label,
                period_start=case.inferred_period_start,
                received=received,
            )
        )

        slice_source_rows = parse_opts.get("slice_source_rows")
        if isinstance(slice_source_rows, list) and slice_source_rows:
            from app.services.commercial_planner.lineup_bulk_slice_rows import filter_row_dicts_to_slice

            expected_slice_len = len(slice_source_rows)
            row_dicts = filter_row_dicts_to_slice(row_dicts, [int(x) for x in slice_source_rows])

        half_alloc = parse_opts.get("half_year_allocation_half")
        if half_alloc in ("q1", "q2"):
            # Warren locked: month columns → derive half; no months → refuse (never uniform_half).
            # allocate_uniform_half / apply_half_year_allocation_to_row_dict are unreachable here.
            from app.services.commercial_planner.lineup_commercial_month_split import (
                workbook_has_month_columns,
            )

            uploaded_rows = [
                (rd.get("raw_row_payload") or {}).get("uploaded")
                if isinstance(rd.get("raw_row_payload"), dict)
                else None
                for rd in row_dicts
            ]
            file_has_months = workbook_has_month_columns(uploaded_rows)
            try:
                if not file_has_months:
                    raise HalfYearSplitRequiresMonthColumnsError(
                        f"{HALF_YEAR_SPLIT_REQUIRES_MONTH_COLUMNS}: "
                        "1H split requires month phasing columns; refusing uniform_half fabrication"
                    )
                row_dicts = [
                    apply_month_derived_half_to_row_dict(
                        rd, half=str(half_alloc), file_has_month_columns=True  # type: ignore[arg-type]
                    )
                    for rd in row_dicts
                ]
            except HalfYearSplitRequiresMonthColumnsError as exc:
                warnings.append(HALF_YEAR_SPLIT_REQUIRES_MONTH_COLUMNS)
                meta = dict(job.staged_metadata) if isinstance(job.staged_metadata, dict) else {}
                meta["needs_attention"] = True
                reasons = list(meta.get("attention_reasons") or [])
                if HALF_YEAR_SPLIT_REQUIRES_MONTH_COLUMNS not in reasons:
                    reasons.append(HALF_YEAR_SPLIT_REQUIRES_MONTH_COLUMNS)
                meta["attention_reasons"] = reasons
                job.staged_metadata = meta
                raise HalfYearSplitRequiresMonthColumnsError(str(exc)) from exc
        else:
            row_dicts = [attach_month_split_json_to_row_dict(rd) for rd in row_dicts]

        # One reporting-only rule (Warren 2026-11-19): rows for a customer that is not reporting are
        # refused and reported back, never written and never dropped silently. A row with no
        # resolved customer keeps its existing handling.
        refused_all: list[dict[str, Any]] = []
        if any(rd.get("customer_id") is not None for rd in row_dicts):
            reporting_ids = await reporting_customer_ids(db)
            row_dicts, refused_all = split_rows_by_reporting(row_dicts, reporting_ids)
        if refused_all:
            warnings.append(refusal_warning(len(refused_all)))
            meta = dict(job.staged_metadata) if isinstance(job.staged_metadata, dict) else {}
            meta["lineup_refused_rows"] = {
                "count": len(refused_all),
                "reason": refused_all[0]["reason"],
                "rows": cap_refused_rows(refused_all),
            }
            job.staged_metadata = meta

        # Idempotent re-parse for draft cases: replace lines only (never touches case_po).
        if getattr(case, "commercial_status", None) == "draft_imported":
            await db.execute(
                delete(CommercialLineupLine).where(CommercialLineupLine.case_id == case_id)
            )
            await db.flush()

        # Reporting period (label x month columns); also says which quarter's values apply.
        inferred_start, period_flags = infer_period_start(case.period_label, header_cols)
        quarter = quarter_of(case.period_label, case.inferred_period_start or inferred_start)
        # Trade-term / cost and reserve fallbacks for backwards pricing (one query each).
        book = await load_values_async(
            db,
            {rd.get("product_id") for rd in row_dicts},
            customer_ids={rd.get("customer_id") for rd in row_dicts},
        )
        customer_terms = {
            t.customer_id: t for t in (await db.execute(select(CommercialCustomerTerm))).scalars().all()
        }
        distributor_terms = {
            t.distributor_id: t for t in (await db.execute(select(CommercialDistributorTerm))).scalars().all()
        }
        # Lineup cases carry no tenant id; the planner reads the default tenant profile.
        case_vat_rate_pct = vat_rate_for_data("default", getattr(case, "country_code", None))

        lines_to_add: list[CommercialLineupLine] = []
        for rd in row_dicts:
            diag = list(rd.get("diagnostic_codes") or [])
            calc_dap, calc_profit, pricing_chain, pricing_flags = _resolve_pricing_for_row_dict(
                rd,
                sku_values=lambda product_id, customer_id: book.get(product_id, quarter, customer_id),
                customer_terms=customer_terms,
                distributor_terms=distributor_terms,
                fallback_vat_rate_pct=case_vat_rate_pct,
            )
            for flag in pricing_flags:
                if flag not in diag:
                    diag.append(flag)
            line = CommercialLineupLine(
                case_id=case_id,
                source_row_number=rd["source_row_number"],
                product_id=rd.get("product_id"),
                customer_id=rd.get("customer_id"),
                distributor_id=rd.get("distributor_id"),
                customer_token=rd.get("customer_token"),
                sku_raw=rd.get("sku_raw"),
                part_number_raw=rd.get("part_number_raw"),
                model_raw=rd.get("model_raw"),
                base_unit_raw=rd.get("base_unit_raw"),
                quantity_units=rd.get("quantity_units"),
                month_split_json=(
                    rd.get("month_split_json")
                    if isinstance(rd.get("month_split_json"), dict) and rd.get("month_split_json")
                    else None
                ),
                msrp_local=rd.get("msrp_local"),
                promo_price_evidence_local=rd.get("promo_price_evidence_local"),
                dap_evidence_local=rd.get("dap_evidence_local"),
                rebate_pct_evidence=rd.get("rebate_pct_evidence"),
                distributor_margin_pct_evidence=rd.get("distributor_margin_pct_evidence"),
                vat_pct_evidence=rd.get("vat_pct_evidence"),
                raw_row_payload=rd.get("raw_row_payload"),
                row_status=rd.get("row_status") or "imported",
                diagnostic_codes=diag if diag else None,
                pricing_chain_json=pricing_chain,
                calc_dap_cost_currency=calc_dap,
                calc_profit_total=calc_profit,
            )
            db.add(line)
            lines_to_add.append(line)

        if isinstance(slice_source_rows, list) and slice_source_rows:
            expected = len(slice_source_rows)
            # Refused rows are accounted for, not lost.
            actual = len(lines_to_add) + len(refused_all)
            if actual != expected:
                raise ValueError(
                    f"lineup slice row count mismatch: slice_source_rows={expected} persisted_lines={actual}"
                )

        await db.flush()

        # Reporting period and product line (catalogue majority, filename fallback); never
        # overwrite a value a steward already set on the case.
        if inferred_start is not None and case.inferred_period_start is None:
            case.inferred_period_start = inferred_start
        if period_flags:
            for f in period_flags:
                if f not in warnings:
                    warnings.append(f)
        if case.product_line is None and lines_to_add:
            resolved_pids = sorted({int(l.product_id) for l in lines_to_add if l.product_id})
            pline_by_id: dict[int, str | None] = {}
            if resolved_pids:
                cat_rows = (
                    await db.execute(
                        select(DimProduct.id, DimProduct.product_line).where(
                            DimProduct.id.in_(resolved_pids)
                        )
                    )
                ).all()
                pline_by_id = {int(r[0]): r[1] for r in cat_rows}
            resolved_plines: list[str] = []
            for line in lines_to_add:
                if not line.product_id:
                    continue
                pl = pline_by_id.get(int(line.product_id))
                if pl and str(pl).strip():
                    resolved_plines.append(str(pl).strip())
            inferred_line = infer_case_product_line(
                filename=filename,
                total_rows=len(lines_to_add),
                resolved_product_lines=resolved_plines,
                line_codes=await sellable_line_codes(db),
            )
            if inferred_line:
                case.product_line = inferred_line

        folder_bu = parse_opts.get("business_unit")
        if folder_bu and str(folder_bu).strip():
            case.business_unit = str(folder_bu).strip()
            case.product_line = str(folder_bu).strip()
        elif case.business_unit:
            case.product_line = case.business_unit

        if case.business_unit is None and lines_to_add:
            from app.services.commercial_planner.lineup_business_unit_resolution import (
                LineupRowProductTokens,
                load_business_unit_by_product_id,
                resolve_lineup_business_unit,
            )

            bu_by_pid = await load_business_unit_by_product_id(db)
            token_rows = [
                LineupRowProductTokens(
                    sku_raw=ln.sku_raw,
                    part_number_raw=ln.part_number_raw,
                    model_raw=ln.model_raw,
                    distributor_id=ln.distributor_id,
                )
                for ln in lines_to_add
            ]
            bu_report = resolve_lineup_business_unit(
                rows=token_rows,
                product_index=product_index,
                business_unit_by_product_id=bu_by_pid,
                sheet_name=effective_sheet,
                folder_path=effective_folder,
                manual_business_unit=parse_opts.get("business_unit"),
                tenant_bu_codes=await sellable_line_codes(db),
                as_of=case.inferred_period_start or inferred_start,
                received=received,
            )
            if bu_report.business_unit:
                case.business_unit = bu_report.business_unit
                # Archive folder BU is the card product-line code — keep product_line aligned.
                case.product_line = bu_report.business_unit
            for flag in bu_report.flags:
                if flag not in warnings:
                    warnings.append(flag)
            meta = dict(job.staged_metadata) if isinstance(job.staged_metadata, dict) else {}
            meta["lineup_bu_resolution"] = bu_report.to_dict()
            job.staged_metadata = meta

        # An import that replaces an existing case (bulk backfill) retires it here, in the same
        # transaction as the lines, and only when this parse kept at least one row. A replacement
        # whose rows were all refused (or that is empty) leaves the existing case and its PO
        # links untouched, and says why (PR #122 round 1, B1).
        replaces_raw = parse_opts.get("replaces_case_id")
        if replaces_raw is not None:
            replaces_id = int(replaces_raw)
            decision = decide_replacement_supersession(
                eligible_line_count=len(lines_to_add), refused_count=len(refused_all)
            )
            superseded = bool(decision["supersede"])
            reason = decision["reason"]
            if superseded:
                try:
                    await db.run_sync(
                        lambda s: soft_supersede_lineup_case(
                            s, loser_case_id=replaces_id, winner_case_id=int(case_id)
                        )
                    )
                except ValueError:
                    superseded, reason = False, "existing_case_not_found"
            if not superseded:
                warnings.append(
                    f"existing case #{replaces_id} was kept: {reason} "
                    f"({len(refused_all)} row(s) refused, {len(lines_to_add)} kept)"
                )
            meta = dict(job.staged_metadata) if isinstance(job.staged_metadata, dict) else {}
            meta["lineup_replacement"] = {
                "existing_case_id": replaces_id,
                "superseded": superseded,
                "reason": reason,
                "refused_count": len(refused_all),
            }
            job.staged_metadata = meta

        job.status = "completed"
        job.completed_at = datetime.now(tz=timezone.utc)
        job.stage = "loaded"
        case.import_job_id = job.id
        case.file_name = filename

        await db.commit()

        return ParseResult(
            case_id=case_id,
            import_job_id=job.id,
            total_rows=total_rows,
            resolved_products=resolved_products,
            unresolved_products=unresolved_products,
            line_count=len(lines_to_add),
            warnings=warnings,
            refused_count=len(refused_all),
            refused_rows=cap_refused_rows(refused_all),
        )

    except Exception as exc:
        await db.rollback()
        job.status = "failed"
        job.error_summary = str(exc)
        job.completed_at = datetime.now(tz=timezone.utc)
        db.add(job)
        await db.commit()
        raise
