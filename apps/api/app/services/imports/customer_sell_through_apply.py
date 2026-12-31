"""Apply resolved customer sell-through staging lines to fact_customer_sellthrough."""

from __future__ import annotations

import hashlib
import json
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Callable, Iterable, Iterator

from sqlalchemy import Integer, and_, any_, bindparam, func, not_, or_, select, text, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.fact_customer_sellthrough import FactCustomerSellthrough
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine
from app.services.imports.upload_date_rule import dated_after, upload_day

_T = "fact_customer_sellthrough"


def _figure_update(fig: str) -> Any:
    """A figure is replaced only when the incoming row carries it (N-0111)."""
    return text(f"CASE WHEN EXCLUDED.figure_import_jobs ? '{fig}' THEN EXCLUDED.{fig} ELSE {_T}.{fig} END")


# Rows stored before N-0111 have an empty map: units and each non-empty stock figure came from
# import_job_id. The upsert spells that out before laying the incoming map over it.
_STORED_FIGURE_JOBS = (
    f"COALESCE(NULLIF({_T}.figure_import_jobs, '{{}}'::jsonb), jsonb_strip_nulls(jsonb_build_object("
    f"'units_sold', {_T}.import_job_id, "
    f"'reported_soh', CASE WHEN {_T}.reported_soh IS NOT NULL THEN {_T}.import_job_id END, "
    f"'in_transit_units', CASE WHEN {_T}.in_transit_units IS NOT NULL THEN {_T}.import_job_id END, "
    f"'on_order_units', CASE WHEN {_T}.on_order_units IS NOT NULL THEN {_T}.import_job_id END)))"
)

# Conflict-update column set (one statement per chunk). N-0111: units sold, on-hand, in-transit
# and on-order are each replaced only when the incoming row carries them, so a stock-only load
# never wipes sales and a sales-only load never wipes stock. Prices keep the stored value when
# the incoming row has none.
_CONFLICT_SET = {
    "units_sold": _figure_update("units_sold"),
    "raw_mtd_units": text(f"COALESCE(EXCLUDED.raw_mtd_units, {_T}.raw_mtd_units)"),
    "is_mtd_estimate": text(
        f"CASE WHEN EXCLUDED.figure_import_jobs ? 'units_sold' THEN EXCLUDED.is_mtd_estimate ELSE {_T}.is_mtd_estimate END"
    ),
    "unit_sell_price": text(f"COALESCE(EXCLUDED.unit_sell_price, {_T}.unit_sell_price)"),
    "unit_cost": text(f"COALESCE(EXCLUDED.unit_cost, {_T}.unit_cost)"),
    "unit_mac": text(f"COALESCE(EXCLUDED.unit_mac, {_T}.unit_mac)"),
    # Promo (Warren 2026-12-04), kept like the prices when the incoming row has none.
    "unit_promo_price": text(f"COALESCE(EXCLUDED.unit_promo_price, {_T}.unit_promo_price)"),
    "realised_unit_price": text(f"COALESCE(EXCLUDED.realised_unit_price, {_T}.realised_unit_price)"),
    "on_promo": text(f"COALESCE(EXCLUDED.on_promo, {_T}.on_promo)"),
    "reported_soh": _figure_update("reported_soh"),
    "figure_import_jobs": text(f"{_STORED_FIGURE_JOBS} || EXCLUDED.figure_import_jobs"),
    "period_grain": text("EXCLUDED.period_grain"),
    "period_week": text("EXCLUDED.period_week"),
    "period_year": text("EXCLUDED.period_year"),
    "week_start_date": text("EXCLUDED.week_start_date"),
    "in_transit_units": _figure_update("in_transit_units"),
    "on_order_units": _figure_update("on_order_units"),
    "site_label": text("EXCLUDED.site_label"),
    "vat_basis": text("EXCLUDED.vat_basis"),
    "import_job_id": text("EXCLUDED.import_job_id"),
    "raw_source_row": text("EXCLUDED.raw_source_row"),
    "tenant_id": text("EXCLUDED.tenant_id"),
    "updated_at": text("EXCLUDED.updated_at"),
}

# The stored row already holds a figure of a newer load: this older load writes only the figures it was
# left with (``withhold_newer_figures``). Prices fill a gap; whose row it is does not change.
_CONFLICT_SET_BEHIND_NEWER = {
    **{
        col: _CONFLICT_SET[col]
        for col in ("units_sold", "is_mtd_estimate", "reported_soh", "in_transit_units", "on_order_units",
                    "figure_import_jobs", "updated_at")
    },
    **{
        col: text(f"COALESCE({_T}.{col}, EXCLUDED.{col})")
        for col in ("raw_mtd_units", "unit_sell_price", "unit_cost", "unit_mac", "unit_promo_price",
                    "realised_unit_price", "on_promo")
    },
}

_APPLY_CHUNK_SIZE = 500

# N-0118 review NB1: psycopg3 sends at most 65,535 bind parameters in one statement, and an
# ``IN (...)`` list binds one per value. Lookups by a list of fact ids or source keys read the list
# in chunks of this many values (read at call time, so a test can lower it).
_LOOKUP_CHUNK_SIZE = 5000

# N-0118 review NB3: every character Python's ``str.strip()`` removes (``str.isspace()``). SQL
# ``btrim`` with this set strips exactly what Python strips, so the SQL and Python tests of
# "this row names a site" agree on tab, non-breaking space and other Unicode whitespace.
_PY_WHITESPACE = (
    "\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)


def _chunks(values: Iterable[Any]) -> Iterator[list[Any]]:
    """Distinct ``values``, sorted, in lists of at most ``_LOOKUP_CHUNK_SIZE`` (NB1)."""
    size = max(1, int(_LOOKUP_CHUNK_SIZE))
    items = sorted(set(values))
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _site_text_present(column: Any) -> Any:
    """SQL twin of ``bool(str(value or "").strip())`` (NB3)."""
    return func.length(func.btrim(func.coalesce(column, ""), _PY_WHITESPACE)) > 0


# Flows summed over differing source rows of one key (D-0091).
_SUMMED_FIELDS = ("units_sold", "raw_mtd_units")
# Stock snapshots: a value every differing row repeats is one snapshot and is kept once (a week
# split over two months repeats the week's on-hand on each line); values that differ are separate
# holdings and are summed.
_STOCK_FIELDS = ("reported_soh", "in_transit_units", "on_order_units")


def _source_identity(line: ImportCustomerSellthroughStagingLine) -> str:
    """Every source column of a row (``_`` keys are CIP's own notes), plus what was parsed from it."""
    payload = line.raw_row_payload if isinstance(line.raw_row_payload, dict) else {}
    source = {k: v for k, v in payload.items() if not str(k).startswith("_")}
    parsed = [getattr(line, k, None) for k in ("raw_period_ref", "units_sold", "reported_soh", "period_start_date")]
    return hashlib.sha256(json.dumps([source, parsed], sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _merge_into(group: dict[str, Any], values: dict[str, Any]) -> None:
    """Add a differing source row of the same key to its group (D-0091)."""
    merged = group["values"]
    for key in _SUMMED_FIELDS:
        if values.get(key) is not None:
            merged[key] = (float(merged[key]) if merged.get(key) is not None else 0.0) + float(values[key])
    merged["is_mtd_estimate"] = bool(merged.get("is_mtd_estimate")) or bool(values.get("is_mtd_estimate"))
    for key in _STOCK_FIELDS:
        group["stock"][key].append(values.get(key))
        seen = [float(v) for v in group["stock"][key] if v is not None]
        if not seen:
            merged[key] = None
        elif len(set(seen)) == 1:
            merged[key] = seen[0]
        else:
            merged[key] = sum(seen)
    # Prices and the source payload: the later row's, as before. Promo: the later row's prices; the
    # key is on promo when any of its rows was.
    for key in ("unit_sell_price", "unit_cost", "unit_mac", "unit_promo_price", "realised_unit_price", "raw_source_row"):
        if values.get(key) is not None:
            merged[key] = values[key]
    if values.get("on_promo") is not None:
        merged["on_promo"] = bool(merged.get("on_promo")) or bool(values["on_promo"])

logger = logging.getLogger(__name__)


def _skipped_on_apply(line: ImportCustomerSellthroughStagingLine, uploaded_on: Any) -> bool:
    """True when the apply loop would leave this staged line out (missing fields, or dated after upload)."""
    if (
        line.resolved_customer_id is None
        or line.resolved_product_id is None
        or line.period_start_date is None
        or (line.units_sold is None and all(getattr(line, k, None) is None for k in _STOCK_FIELDS))
    ):
        return True
    return bool(dated_after(line.period_start_date, uploaded_on))


def _line_site_label(line: ImportCustomerSellthroughStagingLine) -> str | None:
    """Site label the apply writes: the staging column, else the raw location token (verbatim).

    A blank (whitespace-only) label falls back to the token too, matching ``site_named``.
    """
    site_label = getattr(line, "site_label", None)
    if (site_label is None or not str(site_label).strip()) and line.raw_location_token:
        site_label = str(line.raw_location_token).strip() or None
    return site_label


def _line_names_site(line: ImportCustomerSellthroughStagingLine) -> bool:
    """Python twin of the ``site_named`` SQL test."""
    return bool(
        str(getattr(line, "site_label", None) or "").strip()
        or str(getattr(line, "raw_location_token", None) or "").strip()
        or getattr(line, "resolved_location_id", None) is not None
    )


def _owned_by(row: Any, job_id: int) -> bool:
    """True when the fact row and every figure on it were set by ``job_id`` (N-0118 review B1)."""
    from app.services.imports.customer_sell_through_supersede import figure_jobs

    raw = getattr(row, "figure_import_jobs", None)
    if not isinstance(raw, dict):
        return False
    if row.import_job_id is None or int(row.import_job_id) != int(job_id):
        return False
    try:
        return all(int(v) == int(job_id) for v in figure_jobs(row).values())
    except (TypeError, ValueError):
        return False


def _claimed_by_other_jobs(db: Session, fact_ids: set[int], job_id: int) -> set[int]:
    """Facts another job has a claim on: a staging line of another job points at the fact, or
    another job superseded or replaced a figure on it (a kept copy names that job)."""
    if not fact_ids:
        return set()
    ids = sorted(int(i) for i in fact_ids)
    claimed: set[int] = set()
    for chunk in _chunks(ids):
        claimed |= {
            int(fid)
            for fid in db.scalars(
                select(ImportCustomerSellthroughStagingLine.fact_sellthrough_row_id)
                .where(ImportCustomerSellthroughStagingLine.fact_sellthrough_row_id.in_(chunk))
                .where(ImportCustomerSellthroughStagingLine.import_job_id != int(job_id))
                .distinct()
            ).all()
            if fid is not None
        }
    claimed |= {
        int(fid)
        for fid in db.execute(
            text(
                "SELECT DISTINCT s.fact_id FROM fact_customer_sellthrough_superseded s "
                "WHERE s.fact_id = ANY(:ids) AND s.superseded_by_import_job_id IS DISTINCT FROM :job"
            ),
            {"ids": ids, "job": int(job_id)},
        ).scalars().all()
        if fid is not None
    }
    return claimed


@dataclass
class ApplySummary:
    applied: int = 0
    skipped_unresolved: int = 0
    errors: list[str] = field(default_factory=list)
    # N-0110 (D-0090) and N-0118: older rows for the same customer, product and period, and a
    # chain-level row this load had already written while the staged rows name a site, moved aside.
    superseded_rows: int = 0
    superseded_units: float = 0.0
    # N-0110 (D-0091): extra copies of a source row identical in every source column.
    duplicate_lines: int = 0
    # N-0111: figures superseded on their own (rows that kept their other figures, and how many
    # figures of each kind were superseded, same key or not).
    superseded_partial_rows: int = 0
    superseded_figures: dict[str, int] = field(default_factory=dict)
    # N-0113: rows whose period starts after the upload day, left staged (load report: check the year).
    skipped_dated_after_upload: int = 0


def group_cst_fact_rows(
    lines: Iterable[ImportCustomerSellthroughStagingLine],
    *,
    job_id: int,
    tid: str,
    uploaded_on: Any,
    summary: ApplySummary,
    resolved_product_ids: dict[int, int] | None = None,
    stored_keys: dict[int, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Group eligible staging lines for apply or a read-only residual preview.

    ``stored_keys``: the key a loaded line's figures are stored under, by line id. It counts there,
    whatever key it would get today (a line that names a site can sit on a chain-level row).
    """
    from app.services.imports.customer_sell_through import customer_sellthrough_source_key

    now = datetime.now(timezone.utc)
    # Group by source_key (D-0091): differing lines are summed, identical copies count once. Every
    # line in the group is remembered so it is marked and pointed at the resulting fact id.
    grouped: dict[str, dict[str, Any]] = {}
    for line in lines:
        product_id = (
            line.resolved_product_id
            if resolved_product_ids is None
            else resolved_product_ids.get(line.id, line.resolved_product_id)
        )
        if (
            line.resolved_customer_id is None
            or product_id is None
            or line.period_start_date is None
            or (line.units_sold is None and all(getattr(line, k, None) is None for k in _STOCK_FIELDS))
        ):
            summary.skipped_unresolved += 1
            continue
        if dated_after(line.period_start_date, uploaded_on):
            summary.skipped_dated_after_upload += 1
            continue
        cust_id = int(line.resolved_customer_id)
        prod_id = int(product_id)
        loc_id = int(line.resolved_location_id) if line.resolved_location_id is not None else None
        period = line.period_start_date
        # site_label: prefer explicit staging column; fall back to raw location token (verbatim).
        site_label = _line_site_label(line)
        sk = customer_sellthrough_source_key(
            customer_id=cust_id,
            customer_location_id=loc_id,
            product_id=prod_id,
            period_start_date=period,
            site_label=site_label,
        )
        stored_key = (stored_keys or {}).get(line.id)
        if stored_key is not None and stored_key != sk:
            sk, loc_id, site_label = stored_key, None, None
        values = {
            "source_key": sk,
            "customer_id": cust_id,
            "customer_location_id": loc_id,
            "product_id": prod_id,
            "period_start_date": period,
            "period_type": line.period_type or "weekly",
            "units_sold": float(line.units_sold) if line.units_sold is not None else None,
            "raw_mtd_units": line.raw_mtd_units,
            "is_mtd_estimate": bool(line.is_mtd_estimate),
            "unit_sell_price": line.unit_sell_price,
            "unit_cost": line.unit_cost,
            "unit_mac": getattr(line, "unit_mac", None),
            "unit_promo_price": getattr(line, "unit_promo_price", None),
            "realised_unit_price": getattr(line, "realised_unit_price", None),
            "on_promo": getattr(line, "on_promo", None),
            "reported_soh": line.reported_soh,
            "period_grain": getattr(line, "period_grain", None),
            "period_week": getattr(line, "period_week", None),
            "period_year": getattr(line, "period_year", None),
            "week_start_date": getattr(line, "week_start_date", None),
            "in_transit_units": getattr(line, "in_transit_units", None),
            "on_order_units": getattr(line, "on_order_units", None),
            "site_label": site_label,
            "vat_basis": getattr(line, "vat_basis", None) or "ex_vat",
            "import_job_id": job_id,
            "raw_source_row": line.raw_row_payload,
            "tenant_id": tid,
            "updated_at": now,
        }
        ident = _source_identity(line)
        if sk in grouped:
            group = grouped[sk]
            if ident in group["idents"]:
                group["duplicates"].append(line)
            else:
                group["idents"].add(ident)
                _merge_into(group, values)
                group["lines"].append(line)
        else:
            grouped[sk] = {
                "values": values,
                "lines": [line],
                "duplicates": [],
                "idents": {ident},
                "stock": {k: [values[k]] for k in _STOCK_FIELDS},
            }
    return grouped


def group_with_loaded_lines(
    db: Session,
    lines: list[ImportCustomerSellthroughStagingLine],
    *,
    job_id: int,
    tid: str,
    uploaded_on: Any,
    summary: ApplySummary,
    resolved_product_ids: dict[int, int] | None = None,
) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """Group ``lines`` together with the lines this job already loaded onto the same keys.

    The upsert replaces a figure, so a figure must always be the sum of every line of the file that
    belongs to its key: also when one code was matched and applied first and another code of the same
    product later. The result is the same in whatever order the codes are matched. Figures a newer load
    reports are then taken out (``withhold_newer_figures``). Returns the groups and the keys whose
    stored row holds a newer figure.
    """
    from app.services.imports.customer_sell_through_supersede import withhold_newer_figures

    grouped = group_cst_fact_rows(
        lines, job_id=job_id, tid=tid, uploaded_on=uploaded_on, summary=summary,
        resolved_product_ids=resolved_product_ids,
    )
    loaded, stored_keys = _loaded_lines_on(db, job_id=job_id, grouped=grouped, selected={int(ln.id) for ln in lines})
    if loaded:
        together = group_cst_fact_rows(
            sorted([*lines, *loaded], key=lambda ln: (ln.source_row_number, ln.id)),
            job_id=job_id, tid=tid, uploaded_on=uploaded_on, summary=ApplySummary(),
            resolved_product_ids=resolved_product_ids, stored_keys=stored_keys,
        )
        grouped = {key: together[key] for key in grouped}
    behind = withhold_newer_figures(db, job_id=int(job_id), tenant_id=tid, groups=grouped)
    return grouped, behind


def _loaded_lines_on(
    db: Session, *, job_id: int, grouped: dict[str, dict[str, Any]], selected: set[int]
) -> tuple[list[ImportCustomerSellthroughStagingLine], dict[int, str]]:
    """This job's loaded lines whose figures belong to the keys in ``grouped``, and the key each is on."""
    stg = ImportCustomerSellthroughStagingLine
    fact = FactCustomerSellthrough
    loaded = (stg.import_job_id == int(job_id), stg.apply_status.in_(("applied", "duplicate")))
    # Cheap count first: a first apply has nothing loaded yet.
    if not grouped or not int(db.scalar(select(func.count()).select_from(stg).where(*loaded)) or 0):
        return [], {}
    found: dict[int, ImportCustomerSellthroughStagingLine] = {}
    stored_keys: dict[int, str] = {}
    for chunk in _chunks(grouped):
        for line, key in db.execute(
            select(stg, fact.source_key)
            .join(fact, fact.id == stg.fact_sellthrough_row_id)
            .where(*loaded, fact.source_key.in_(chunk))
        ):
            found[int(line.id)], stored_keys[int(line.id)] = line, key
    # A newer load moved the row aside: the line still belongs to its own key.
    customers = sorted({int(g["values"]["customer_id"]) for g in grouped.values()})
    products = sorted({int(g["values"]["product_id"]) for g in grouped.values()})
    for line in db.scalars(
        select(stg).where(
            *loaded,
            stg.fact_sellthrough_row_id.is_(None),
            stg.resolved_customer_id == any_(bindparam("cst_loaded_customers", value=customers, type_=ARRAY(Integer))),
            stg.resolved_product_id == any_(bindparam("cst_loaded_products", value=products, type_=ARRAY(Integer))),
        )
    ):
        found[int(line.id)] = line
    # A line that is applied again now goes to the key it gets today, not to the one it was on.
    return (
        [line for lid, line in found.items() if lid not in selected],
        {lid: key for lid, key in stored_keys.items() if lid not in selected},
    )


def load_held_back_figures(
    db: Session, *, tenant_id: str, gone: Iterable[dict[str, Any]], gone_jobs: Iterable[int]
) -> set[tuple[int, int]]:
    """Load the figures that gave way to rows that are no longer there. Returns the (customer, product) touched.

    An older load gives way to a newer one (``withhold_newer_figures``) and its lines are marked as
    loaded. When the newer figure goes, because its import is deleted or a filling step is undone, those
    lines are applied again by the normal route, so what is right now is stored. ``gone``: the removed or
    changed facts (customer, product and period fields); ``gone_jobs``: the loads that had set them. Only
    lines of older loads in the same periods are looked at, and only when their figure is neither stored
    nor kept in the record of replaced figures: that record has its own way back.
    """
    from app.models.ingestion import ImportJob
    from app.services.imports.customer_sell_through import customer_sellthrough_source_key
    from app.services.imports.customer_sell_through_supersede import FIGURES, _range, carried_figures, figure_jobs

    skip = {int(j) for j in gone_jobs}
    periods: dict[tuple[int, int], set[tuple[Any, Any]]] = defaultdict(set)
    for row in gone:
        start = row.get("period_start_date")
        if start is None or row.get("customer_id") is None or row.get("product_id") is None:
            continue
        values = {**row, "period_start_date": date.fromisoformat(start[:10]) if isinstance(start, str) else start}
        periods[(int(row["customer_id"]), int(row["product_id"]))].add(_range(values))
    newest = db.scalar(select(func.max(ImportJob.created_at)).where(ImportJob.id.in_(skip))) if skip else None
    if not periods or newest is None:
        return set()
    jobs = {
        int(i): created
        for i, created in db.execute(
            select(ImportJob.id, ImportJob.created_at).where(
                ImportJob.tenant_id == tenant_id, ImportJob.template_slug == "customer_sell_through",
                ImportJob.id.not_in(skip), ImportJob.created_at < newest,
            )
        )
    }
    stg, f = ImportCustomerSellthroughStagingLine, FactCustomerSellthrough
    customers, products = (sorted({pair[i] for pair in periods}) for i in (0, 1))

    def among(column: Any, values: list[int]) -> Any:
        return column == any_(bindparam(None, value=values, type_=ARRAY(Integer), unique=True))

    lines = [
        ln
        for ln in db.execute(
            select(
                stg.id, stg.import_job_id, stg.fact_sellthrough_row_id, stg.resolved_customer_id, stg.resolved_product_id,
                stg.resolved_location_id, stg.site_label, stg.raw_location_token, stg.period_start_date,
                stg.period_grain, stg.period_type, *[getattr(stg, fig) for fig in FIGURES],
            ).where(
                among(stg.import_job_id, sorted(jobs)), among(stg.resolved_customer_id, customers),
                among(stg.resolved_product_id, products), stg.resolution_status == "resolved",
                stg.apply_status.in_(("applied", "duplicate")),
            )
        )
        if ln.period_start_date is not None and _overlaps(
            _range(ln._mapping), periods.get((int(ln.resolved_customer_id), int(ln.resolved_product_id)), ())
        )
    ]
    if not lines:
        return set()
    known: set[tuple[str, str, int]] = set()
    key_of: dict[int, str] = {}
    for row in db.execute(
        select(f.id, f.source_key, f.import_job_id, f.figure_import_jobs, *[getattr(f, fig) for fig in FIGURES]).where(
            f.tenant_id == tenant_id, among(f.customer_id, customers), among(f.product_id, products)
        )
    ):
        key_of[int(row.id)] = row.source_key
        known |= {(row.source_key, fig, job) for fig, job in figure_jobs(row._mapping).items()}
    for key, state in db.execute(
        text(
            "SELECT source_key, row_json FROM fact_customer_sellthrough_superseded "
            "WHERE tenant_id = :t AND customer_id = ANY(:c) AND product_id = ANY(:p)"
        ),
        {"t": tenant_id, "c": customers, "p": products},
    ):
        known |= {(key, fig, job) for fig, job in figure_jobs(state or {}).items()}

    again: dict[int, set[int]] = defaultdict(set)
    touched: set[tuple[int, int]] = set()
    for ln in lines:
        own = customer_sellthrough_source_key(
            customer_id=int(ln.resolved_customer_id), product_id=int(ln.resolved_product_id),
            customer_location_id=None if ln.resolved_location_id is None else int(ln.resolved_location_id),
            period_start_date=ln.period_start_date, site_label=_line_site_label(ln),
        )
        stored_on = key_of.get(int(ln.fact_sellthrough_row_id or 0), own)
        # A line that still counts on another row (an older chain-level one) stays there.
        if stored_on == own and any((own, fig, int(ln.import_job_id)) not in known for fig in carried_figures(ln._mapping)):
            again[int(ln.import_job_id)].add(int(ln.id))
            touched.add((int(ln.resolved_customer_id), int(ln.resolved_product_id)))
    for job_id in sorted(again, key=lambda j: (jobs[j], j)):
        ids = again[job_id]
        db.execute(update(stg).where(among(stg.id, sorted(ids))).values(apply_status=None))
        db.expire_all()
        out = apply_customer_sellthrough_staging(db, job_id, only_line_ids=ids, recompute_stock_gap=False)
        if out.errors:
            raise RuntimeError(f"held back figures of import {job_id}: {out.errors[0]}")
        db.flush()
    return touched


def _overlaps(period: tuple[Any, Any], others: Iterable[tuple[Any, Any]]) -> bool:
    return any(period[0] <= end and start <= period[1] for start, end in others)


def _retire_rewritten_chain_facts(
    db: Session,
    *,
    job_id: int,
    chain_fact_lines: dict[int, set[int]],
    rewritten_line_ids: set[int],
    line_model: type,
    site_named,
) -> Any:
    """Move a chain-level fact aside once every staged row that pointed at it was re-keyed.

    ``supersede_restated_rows`` leaves a row this same job wrote. N-0118 is that row: the site
    key is a different fact, and the chain-level fact must not stay beside it.

    A **partial** re-key (some rows still chain-only, no site token) must not delete the chain
    row: retirement runs only when every staging line for this job that pointed at the fact was
    rewritten **and** every one of those lines names a site or location (nothing left on the
    chain key for that job).
    """
    from app.services.imports.customer_sell_through_supersede import (
        REASON_RESTATED,
        SupersedeSummary,
        figure_jobs,
        move_to_superseded,
    )

    ln = line_model
    ready: list[int] = []
    for fid, ids in chain_fact_lines.items():
        if not ids or not ids <= rewritten_line_ids:
            continue
        # Any chain-only line still applied to this fact blocks retirement.
        still_chain_only = db.scalar(
            select(func.count())
            .select_from(ln)
            .where(ln.import_job_id == int(job_id))
            .where(ln.fact_sellthrough_row_id == int(fid))
            .where(not_(site_named))
        ) or 0
        if int(still_chain_only) == 0:
            ready.append(int(fid))
    if not ready:
        return SupersedeSummary()
    # A newer load's figure is never moved aside by an older one: skip a fact any other job set,
    # superseded or replaced a figure on, or still points a staging line at.
    claimed = _claimed_by_other_jobs(db, set(ready), int(job_id))
    stored = [
        row
        for chunk in _chunks(ready)
        for row in db.scalars(select(FactCustomerSellthrough).where(FactCustomerSellthrough.id.in_(chunk))).all()
        if int(row.id) not in claimed and _owned_by(row, int(job_id))
    ]
    if not stored:
        return SupersedeSummary()
    figures = {int(row.id): list(figure_jobs(row)) for row in stored}
    summary = move_to_superseded(
        db, figures, by_job_id=int(job_id), reason=REASON_RESTATED, figures=figures
    )
    if summary.rows == len(figures):
        for figs in figures.values():
            for fig in figs:
                summary.figures[fig] = summary.figures.get(fig, 0) + 1
    return summary


def apply_customer_sellthrough_staging(
    db: Session,
    job_id: int,
    *,
    on_progress: Callable[[int, int], None] | None = None,
    chunk_size: int = _APPLY_CHUNK_SIZE,
    recompute_stock_gap: bool = True,
    only_line_ids: set[int] | None = None,
) -> ApplySummary:
    """Upsert fact rows for resolved staging lines.

    A line not yet applied is written. A line already applied onto a chain-level fact row
    (source key ``ct:{customer}:0:{product}:{period}``) is selected again: site-named rows are
    re-written at site grain (N-0118); chain-only rows re-upsert the chain key so totals match
    only the lines still on that key (partial re-key). The chain-level fact moves aside only when
    every staging line for this job that pointed at it has moved to site grain. A line already
    applied onto a site key is left as it is, so a second apply changes nothing.

    Batched: lines are grouped by ``source_key`` and upserted in chunked multi-row
    ``INSERT … ON CONFLICT DO UPDATE`` statements rather than one round-trip per row. The conflict
    target/columns are unchanged. Dedup-by-source_key within a chunk is required: Postgres rejects an
    ``ON CONFLICT DO UPDATE`` that touches the same key twice in one statement.
    ``on_progress(current, total)`` reports per chunk (optional). ``recompute_stock_gap`` (N-0110)
    refreshes the expected stock position for the customers and products this load touched.

    Source rows sharing one key (N-0110, D-0091): rows that differ are separate lines and their
    units are summed; a row identical in every source column to one already counted is kept once
    and its copies are marked ``apply_status = "duplicate"`` (see ``_merge_into``).

    A line matched after an earlier apply is added to the lines this job already loaded onto the same
    key (``group_with_loaded_lines``); a figure a newer load reports is left as it is.

    A newer load supersedes the figures it carries in older rows for the same customer, product
    and period, whatever their site or day grain (N-0110 D-0090, N-0111; see
    ``customer_sell_through_supersede``). A figure the source line leaves empty is not carried.

    N-0111: a job whose files carry week numbers without a year applies nothing until the
    uploader confirms the year.

    N-0113: a row whose period starts after the day the file was uploaded is not loaded
    (``upload_date_rule``); it stays staged and the load report counts it.
    """
    from app.models.ingestion import ImportJob
    from app.services.imports.customer_sell_through import (
        CHAIN_LEVEL_SELLTHROUGH_SOURCE_KEY_SQL,
        YEAR_PENDING_APPLY_MESSAGE,
        customer_sellthrough_source_key,
        job_year_pending,
    )
    from app.services.imports.customer_sell_through_supersede import (
        carried_figures,
        record_same_key_replacements,
    )

    summary = ApplySummary()
    tbl = FactCustomerSellthrough.__table__
    job = db.get(ImportJob, int(job_id))
    tid = (getattr(job, "tenant_id", None) or "default").strip() or "default" if job else "default"
    if job is not None and job_year_pending(job):
        summary.errors.append(YEAR_PENDING_APPLY_MESSAGE)
        return summary

    stg = ImportCustomerSellthroughStagingLine
    # Same test as ``_line_names_site``: blank means empty after Python's ``strip()`` (NB3).
    site_named = or_(
        _site_text_present(stg.site_label),
        _site_text_present(stg.raw_location_token),
        stg.resolved_location_id.is_not(None),
    )
    uploaded_on = upload_day(job) if job is not None else None
    # N-0118: a chain-level fact (``ct:{customer}:0:{product}:{period}``) is re-keyed per fact, and
    # only when all of this holds:
    # - this job still owns the fact: its row and every figure on it were set by this job, so an
    #   older job never overwrites or retires a newer load's figures (same rule as supersede);
    # - at least one resolved staged row of this job on that fact names a site or location;
    # - every staged row of this job on that fact will be rewritten in this run (none unresolved,
    #   none skipped), so the chain total and its site rows never both hold the same units.
    # Then all of this job's rows on the fact are selected again: site-named rows move to site
    # keys and chain-only rows re-state the chain key with only the units still on it (partial
    # re-key). Once nothing is left to re-key nothing is selected, so a second apply changes nothing.
    already_applied = stg.apply_status.in_(("applied", "duplicate"))
    owned_by_job = and_(
        FactCustomerSellthrough.import_job_id == int(job_id),
        text(
            "jsonb_typeof(COALESCE(fact_customer_sellthrough.figure_import_jobs, '{}'::jsonb)) = 'object' "
            "AND NOT EXISTS (SELECT 1 FROM jsonb_each_text("
            "COALESCE(fact_customer_sellthrough.figure_import_jobs, '{}'::jsonb)) AS n0118_fj "
            "WHERE n0118_fj.value <> :n0118_job_id) "
            "AND NOT EXISTS (SELECT 1 FROM fact_customer_sellthrough_superseded n0118_s "
            "WHERE n0118_s.fact_id = fact_customer_sellthrough.id "
            "AND n0118_s.superseded_by_import_job_id IS DISTINCT FROM :n0118_job_int) "
            "AND NOT EXISTS (SELECT 1 FROM import_customer_sellthrough_staging_line n0118_o "
            "WHERE n0118_o.fact_sellthrough_row_id = fact_customer_sellthrough.id "
            "AND n0118_o.import_job_id IS DISTINCT FROM :n0118_job_int)"
        ).bindparams(n0118_job_id=str(int(job_id)), n0118_job_int=int(job_id)),
    )
    candidate_select = (
        select(FactCustomerSellthrough.id)
        .join(stg, stg.fact_sellthrough_row_id == FactCustomerSellthrough.id)
        .where(stg.import_job_id == job_id)
        .where(stg.resolution_status == "resolved")
        .where(already_applied)
        .where(site_named)
        .where(FactCustomerSellthrough.source_key.op("~")(CHAIN_LEVEL_SELLTHROUGH_SOURCE_KEY_SQL))
        .where(owned_by_job)
        .distinct()
    )
    candidate_fact_ids: set[int] = set()
    # Cheap count first: a first apply (nothing stored yet) never runs the id read.
    if only_line_ids is None and int(db.scalar(select(func.count()).select_from(candidate_select.subquery())) or 0):
        candidate_fact_ids = {int(fid) for fid in db.scalars(candidate_select).all()}
    # Every staging line for *this job* that points at those facts, including one this run will
    # not select. The fact moves aside only when this run rewrote all of them for this job (other
    # jobs' staging must not widen the set or retire the fact early).
    chain_fact_lines: dict[int, set[int]] = defaultdict(set)
    rekey_fact_ids: set[int] = set()
    if candidate_fact_ids:
        from app.services.imports.customer_sell_through_supersede import FIGURES, figure_jobs

        blocked: set[int] = set()
        facts = {
            int(f.id): f
            for chunk in _chunks(candidate_fact_ids)
            for f in db.scalars(
                select(FactCustomerSellthrough).where(FactCustomerSellthrough.id.in_(chunk))
            ).all()
        }
        blocked |= {fid for fid in candidate_fact_ids if fid not in facts or not _owned_by(facts[fid], int(job_id))}
        blocked |= _claimed_by_other_jobs(db, candidate_fact_ids, int(job_id))
        target_keys: dict[str, set[int]] = defaultdict(set)
        chain_only_figures: dict[int, set[str]] = defaultdict(set)
        has_chain_only: set[int] = set()
        candidate_rows = [
            row
            for chunk in _chunks(candidate_fact_ids)
            for row in db.scalars(
                select(stg)
                .where(stg.import_job_id == job_id)
                .where(stg.fact_sellthrough_row_id.in_(chunk))
            ).all()
        ]
        for row in candidate_rows:
            fid = int(row.fact_sellthrough_row_id)
            chain_fact_lines[fid].add(int(row.id))
            if (
                row.resolution_status != "resolved"
                or row.apply_status not in ("applied", "duplicate")
                or _skipped_on_apply(row, uploaded_on)
            ):
                blocked.add(fid)
                continue
            if _line_names_site(row):
                target_keys[
                    customer_sellthrough_source_key(
                        customer_id=int(row.resolved_customer_id),
                        customer_location_id=(
                            int(row.resolved_location_id) if row.resolved_location_id is not None else None
                        ),
                        product_id=int(row.resolved_product_id),
                        period_start_date=row.period_start_date,
                        site_label=_line_site_label(row),
                    )
                ].add(fid)
            else:
                has_chain_only.add(fid)
                chain_only_figures[fid] |= {f for f in FIGURES if getattr(row, f, None) is not None}
        # The site key a row moves to must not hold a figure another job set or claimed: the
        # re-key would write this job's older figure over it.
        if target_keys:
            # One store-grain file can name more sites than one statement may bind (NB1).
            existing = [
                f
                for chunk in _chunks(target_keys)
                for f in db.scalars(
                    select(FactCustomerSellthrough).where(FactCustomerSellthrough.source_key.in_(chunk))
                ).all()
            ]
            foreign = _claimed_by_other_jobs(db, {int(f.id) for f in existing}, int(job_id))
            for f in existing:
                if int(f.id) in foreign or not _owned_by(f, int(job_id)):
                    blocked |= target_keys[f.source_key]
        # Review N8: chain-only rows re-state the chain key, and a figure none of them carries
        # would keep its stored value (units that moved to a site row would stay on the chain
        # row too). Such a fact is left as it is.
        for fid in has_chain_only:
            if fid in facts and not set(figure_jobs(facts[fid])) <= chain_only_figures[fid]:
                blocked.add(fid)
        rekey_fact_ids = candidate_fact_ids - blocked
        for fid in blocked:
            chain_fact_lines.pop(fid, None)
    pending_filter = stg.apply_status.is_(None)
    if rekey_fact_ids:
        pending_filter = or_(
            pending_filter,
            # One array parameter, however many facts are re-keyed (NB1).
            and_(
                already_applied,
                stg.fact_sellthrough_row_id
                == any_(bindparam("n0118_rekey_ids", value=sorted(rekey_fact_ids), type_=ARRAY(Integer))),
            ),
        )
    rows = (
        select(stg)
        .where(stg.import_job_id == job_id)
        .where(stg.resolution_status == "resolved")
        .where(pending_filter)
        .order_by(stg.source_row_number, stg.id)
    )
    if only_line_ids is not None:
        rows = rows.where(
            stg.id == any_(bindparam("cst_confirmed_line_ids", value=sorted(only_line_ids), type_=ARRAY(Integer)))
        )
    lines = list(db.scalars(rows).all())

    summary.skipped_unresolved = int(
        db.scalar(
            select(func.count())
            .select_from(ImportCustomerSellthroughStagingLine)
            .where(ImportCustomerSellthroughStagingLine.import_job_id == job_id)
            .where(ImportCustomerSellthroughStagingLine.resolution_status != "resolved")
        )
        or 0
    )

    grouped, behind_newer = group_with_loaded_lines(
        db, lines, job_id=int(job_id), tid=tid, uploaded_on=uploaded_on, summary=summary
    )
    order = list(grouped)
    selected_ids = {int(line.id) for line in lines}

    def _row_for_insert(values: dict[str, Any]) -> dict[str, Any]:
        # N-0111: the figures this row carries, and which load set them. Units not carried are
        # stored as 0 (the column is required) and are not marked as set by this load.
        row = dict(values)
        row["figure_import_jobs"] = {f: int(job_id) for f in carried_figures(values)}
        if row["units_sold"] is None:
            row["units_sold"] = 0.0
        return row

    total = len(order)
    written_keys: set[str] = set()
    rewritten_line_ids: set[int] = set()
    for start in range(0, total, chunk_size):
        chunk_sks = order[start : start + chunk_size]
        rows = {sk: _row_for_insert(grouped[sk]["values"]) for sk in chunk_sks}
        try:
            # The kept copies of replaced figures and the upsert land together or not at all.
            with db.begin_nested():
                kept = record_same_key_replacements(
                    db, job_id=int(job_id), incoming={sk: grouped[sk]["values"] for sk in chunk_sks}
                )
                id_by_sk: dict[str, int] = {}
                # A row with no figure left (a newer load reports them all) is not written.
                for behind, conflict_set in ((False, _CONFLICT_SET), (True, _CONFLICT_SET_BEHIND_NEWER)):
                    batch = [r for sk, r in rows.items() if r["figure_import_jobs"] and (sk in behind_newer) == behind]
                    if not batch:
                        continue
                    stmt = (
                        pg_insert(tbl)
                        .values(batch)
                        .on_conflict_do_update(
                            constraint="uq_fact_customer_sellthrough_source_key",
                            set_=conflict_set,
                        )
                        .returning(tbl.c.id, tbl.c.source_key)
                    )
                    id_by_sk.update({r.source_key: int(r.id) for r in db.execute(stmt).all()})
                unwritten = [sk for sk in chunk_sks if not rows[sk]["figure_import_jobs"]]
                if unwritten:
                    stored = db.execute(select(tbl.c.source_key, tbl.c.id).where(tbl.c.source_key.in_(unwritten)))
                    kept_ids = {key: int(fid) for key, fid in stored}
            summary.superseded_partial_rows += kept.partial_rows
            for fig, n in kept.figures.items():
                summary.superseded_figures[fig] = summary.superseded_figures.get(fig, 0) + n
            written_keys.update(id_by_sk)
            if unwritten:
                id_by_sk.update(kept_ids)
            for sk in chunk_sks:
                fid = id_by_sk.get(sk)
                for line in grouped[sk]["lines"]:
                    line.apply_status = "applied"
                    if fid is not None:
                        line.fact_sellthrough_row_id = fid
                    db.add(line)
                    if int(line.id) in selected_ids:
                        rewritten_line_ids.add(int(line.id))
                        summary.applied += 1
                for line in grouped[sk]["duplicates"]:
                    line.apply_status = "duplicate"
                    if fid is not None:
                        line.fact_sellthrough_row_id = fid
                    db.add(line)
                    if int(line.id) in selected_ids:
                        rewritten_line_ids.add(int(line.id))
                        summary.duplicate_lines += 1
        except Exception as exc:  # noqa: BLE001
            for sk in chunk_sks:
                for line in grouped[sk]["lines"]:
                    summary.errors.append(f"line {line.id}: {exc}")
        if on_progress is not None:
            on_progress(min(start + chunk_size, total), total)

    # N-0110: recompute the expected stock position for what this load touched.
    # A failure is logged and recorded on the summary; it never undoes the load.
    touched: dict[int, set[int]] = {}
    for sk in order:
        vals = grouped[sk]["values"]
        touched.setdefault(int(vals["customer_id"]), set()).add(int(vals["product_id"]))

    # N-0110 (D-0090): this newer load supersedes older rows for the same customer, product and
    # period stored under other keys. Skipped when any chunk failed, so a partial load never moves
    # old rows aside.
    if touched and written_keys and not summary.errors:
        from app.services.imports.customer_sell_through_supersede import supersede_restated_rows

        restated = [grouped[sk]["values"] for sk in order]
        try:
            with db.begin_nested():
                moved = supersede_restated_rows(
                    db, job_id=int(job_id), tenant_id=tid, written_keys=written_keys, restated=restated
                )
                db.flush()
                collapsed = _retire_rewritten_chain_facts(
                    db,
                    job_id=int(job_id),
                    chain_fact_lines=chain_fact_lines,
                    rewritten_line_ids=rewritten_line_ids,
                    line_model=stg,
                    site_named=site_named,
                )
            summary.superseded_rows = moved.rows + collapsed.rows
            summary.superseded_units = moved.units + collapsed.units
            summary.superseded_partial_rows += moved.partial_rows
            for fig, n in moved.figures.items():
                summary.superseded_figures[fig] = summary.superseded_figures.get(fig, 0) + n
            for fig, n in collapsed.figures.items():
                summary.superseded_figures[fig] = summary.superseded_figures.get(fig, 0) + n
        except Exception as exc:  # noqa: BLE001
            logger.warning("customer sell-through supersede failed job_id=%s: %s", job_id, exc)
            summary.errors.append(f"supersede of re-uploaded rows: {exc}")
    if recompute_stock_gap and touched and summary.applied:
        from app.services.channel_intelligence.customer_stock_gap import recompute_customer_stock_positions

        for cust_id, product_ids in touched.items():
            try:
                with db.begin_nested():
                    recompute_customer_stock_positions(
                        db, tenant_id=tid, customer_id=cust_id, product_ids=sorted(product_ids)
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("customer stock gap recompute failed customer_id=%s: %s", cust_id, exc)
                summary.errors.append(f"stock gap recompute customer {cust_id}: {exc}")

    return summary
