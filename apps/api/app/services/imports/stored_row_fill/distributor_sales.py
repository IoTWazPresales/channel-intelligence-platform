"""Distributor sales and stock: open rows of loaded files that would get a product now.

The product comes from the import's own match and re-check of a row; what is stored comes from the
import's own load step, for only these rows. A sale, return or stock figure that a newer file stored,
and a stock figure another row already gave, are never replaced.

What is worked out from distributor sales later (speed of sale, weeks of stock) follows with the next
distributor file, as it does after any correction.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator
from typing import Any

from sqlalchemy import Integer, String, cast, column, false, func, select, table, text
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.orm import Session

from app.models.dimensions import DimDistributor
from app.models.facts import FactInventoryDistributor, FactReturns, FactSalesSellout
from app.models.import_distributor_si import ImportDistributorSiStagingLine as Line
from app.models.import_distributor_si import ImportEntityMappingCandidate as Candidate
from app.models.ingestion import ImportJob
from app.services.imports.distributor_sales_inventory import (
    _clean_str,
    _dsi_sale_target,
    _norm_key,
    build_refresh_context,
    refresh_dsi_staging_line_resolution,
    upsert_dsi_facts_for_staging_job,
)
from app.services.imports.dsi_fact_source_keys import dsi_inventory_source_key
from app.services.imports.dsi_product_match import build_dsi_product_match_context, second_product_code
from app.services.imports.dsi_product_running_change import STEWARD_IGNORED_LINE_DIAG_PREFIX
from app.services.imports.dsi_shipment_corroboration import ShipmentCorroborationCache
from app.services.imports.product_resolution_index_cache import get_product_resolution_index
from app.services.imports.product_resolution_standard import SLOT_ANY, resolve_product_by_identifiers
from app.services.imports.stored_row_fill.base import (
    CHANGED_SINCE,
    HELD,
    IGNORED,
    MATCHED_BY_PERSON,
    NOTHING_TO_LOAD,
    REPLACED,
    CodeFill,
    FillError,
    Found,
    Other,
    Scope,
    candidate_scope,
    close_candidates,
    in_chunks,
)
from app.services.imports.stored_row_fill.sell_through import ids_in
from app.services.imports.upload_date_rule import dated_after, upload_day

ENTITY = "product_identifier"
_FACTS = {
    FactSalesSellout.__table__.name: (FactSalesSellout, FactSalesSellout.source_import_job_id),
    FactReturns.__table__.name: (FactReturns, FactReturns.import_job_id),
    FactInventoryDistributor.__table__.name: (FactInventoryDistributor, FactInventoryDistributor.source_import_job_id),
}
_STOCK = FactInventoryDistributor.__table__.name
SUPERSEDED = table("fact_distributor_line_superseded", column("id", Integer), column("source_key", String))
#: The row carries the mark of a code a person left out of the job.
MARKED_IGNORED = func.coalesce(
    func.jsonb_path_exists(
        Line.diagnostic_codes, cast(f'$[*] ? (@ starts with "{STEWARD_IGNORED_LINE_DIAG_PREFIX}")', JSONPATH)
    ),
    false(),
)


def loaded_jobs(db: Session, tenant_id: str) -> dict[int, ImportJob]:
    return {
        int(j.id): j
        for j in db.scalars(
            select(ImportJob).where(
                ImportJob.tenant_id == tenant_id,
                ImportJob.template_slug == "distributor_inventory",
                ImportJob.stage == "loaded",
                ImportJob.status != "running",
            )
        )
    }


def _targets(line: Line) -> list[tuple[str, str]]:
    """The stored figures a row with a product writes: (table, source key)."""
    out = []
    sale = _dsi_sale_target(line)
    if sale is not None:
        out.append(sale[:2])
    if line.resolved_distributor_id and line.resolved_product_id and line.snapshot_date and line.stock_on_hand is not None:
        out.append((
            _STOCK,
            dsi_inventory_source_key(
                distributor_id=int(line.resolved_distributor_id), product_id=int(line.resolved_product_id),
                as_of_date=line.snapshot_date,
            ),
        ))
    return out


class DistributorSales:
    key = "distributor_sales"
    label = "Distributor sales"

    def find(self, db: Session, tenant_id: str) -> Found:
        jobs = loaded_jobs(db, tenant_id)
        left_out: Counter[str] = Counter()
        context: dict[int, dict[str, Any]] = {}
        if not jobs:
            return Found([], context=context)
        index = get_product_resolution_index(db, tenant_id=tenant_id)
        decided = {
            (int(j), key): status
            for j, key, status in db.execute(
                select(Candidate.import_job_id, Candidate.normalized_key, Candidate.status).where(
                    ids_in(Candidate.import_job_id, jobs), Candidate.entity_type == ENTITY,
                    Candidate.status.in_(("resolved", "ignored")),
                )
            )
        }
        day = func.coalesce(Line.transaction_date, Line.snapshot_date)
        columns = (
            Line.import_job_id, Line.raw_product_token,
            Line.mapped_canonical["product_identifier"].astext, Line.mapped_canonical["fallback_product_identifier"].astext,
            day, MARKED_IGNORED,
        )
        open_ids: dict[int, list[int]] = defaultdict(list)
        open_rows = 0
        for job, raw, first, second, on, ignored, ids in db.execute(
            select(*columns, func.array_agg(Line.id))
            .where(ids_in(Line.import_job_id, jobs), Line.resolved_product_id.is_(None))
            .group_by(*columns)
        ):
            open_rows += len(ids)
            status = "ignored" if ignored else decided.get((int(job), _norm_key(raw)[:512]))
            if status is None:
                open_ids[int(job)] += ids
                continue
            # Only counted: what the catalogue alone names, without asking the receipts.
            codes = [(SLOT_ANY, raw), (SLOT_ANY, second_product_code(raw, _clean_str(first), _clean_str(second)))]
            if resolve_product_by_identifiers(index, codes, as_of=on).product_id is not None:
                left_out[IGNORED if status == "ignored" else MATCHED_BY_PERSON] += len(ids)

        fills: dict[str, CodeFill] = {}
        for job_id in sorted(open_ids, key=lambda j: (jobs[j].created_at, j)):
            self._find_in_job(db, jobs, jobs[job_id], open_ids[job_id], index, context, fills, left_out)
        names = self.account_names(db, {c["distributor"] for c in context.values()})
        for fill in fills.values():
            fill.account = names.get(context[fill.line_ids[0]]["distributor"])
        return Found(list(fills.values()), dict(left_out), open_rows, context)

    def account_names(self, db: Session, ids: set[int]) -> dict[int, str]:
        return dict(db.execute(select(DimDistributor.id, DimDistributor.name).where(ids_in(DimDistributor.id, ids))).all())

    def others(self, db: Session, tenant_id: str) -> Iterator[Other]:
        jobs = loaded_jobs(db, tenant_id)
        index = get_product_resolution_index(db, tenant_id=tenant_id)
        by_person = set(
            db.execute(
                select(Candidate.import_job_id, Candidate.normalized_key).where(
                    ids_in(Candidate.import_job_id, jobs), Candidate.entity_type == ENTITY, Candidate.status == "resolved"
                )
            ).tuples()
        )
        day = func.coalesce(Line.transaction_date, Line.snapshot_date)
        columns = (
            Line.raw_product_token, Line.mapped_canonical["product_identifier"].astext,
            Line.mapped_canonical["fallback_product_identifier"].astext, Line.resolved_distributor_id, day,
            Line.quantity_sold, Line.resolved_product_id,
        )
        for job in jobs.values():
            months = {
                m for m in db.scalars(
                    select(func.to_char(day, "YYYY-MM")).where(Line.import_job_id == job.id, day.is_not(None)).distinct()
                )
            }
            match = build_dsi_product_match_context(
                db, job, index=index, corr_cache=ShipmentCorroborationCache.load(db, months)
            )
            for raw, first, second, distributor, on, quantity, stored, rows in db.execute(
                select(*columns, func.count())
                .where(Line.import_job_id == job.id, Line.resolved_product_id.is_not(None))
                .group_by(*columns)
            ):
                found = match.resolve(
                    raw, second_product_code(raw, _clean_str(first), _clean_str(second)), evidence_date=on,
                    distributor_id=distributor, qty_sold=quantity, had_product=True,
                )
                if found.product_id in (None, stored) or (job.id, _norm_key(raw)[:512]) in by_person:
                    continue
                yield Other(raw or "", int(stored), int(found.product_id), int(rows), int(job.id), distributor)

    def _find_in_job(
        self, db: Session, jobs: dict[int, ImportJob], job: ImportJob, ids: list[int], index: Any,
        context: dict[int, dict[str, Any]], fills: dict[str, CodeFill], left_out: Counter[str],
    ) -> None:
        lines = [ln for chunk in in_chunks(ids) for ln in db.scalars(select(Line).where(ids_in(Line.id, chunk)))]
        lines.sort(key=lambda ln: (ln.source_row_number, ln.id))
        lookups = build_refresh_context(db, job, lines, index)
        uploaded_on = upload_day(job)
        writes: dict[int, list[tuple[str, str]]] = {}
        after: dict[int, dict[str, Any]] = {}
        with db.no_autoflush:
            for line in lines:
                refresh_dsi_staging_line_resolution(db, job, line, index, **lookups)
                if line.resolved_product_id is not None:
                    i = int(line.id)
                    after[i] = {
                        "job": int(job.id), "code": line.raw_product_token or "", "product": int(line.resolved_product_id),
                        "distributor": int(line.resolved_distributor_id or 0), "units": float(line.quantity_sold or 0),
                    }
                    late = dated_after(line.transaction_date, uploaded_on) or dated_after(line.snapshot_date, uploaded_on)
                    writes[i] = [] if late else _targets(line)
                # Finding reads only: what the re-check would store is thrown away again.
                db.expire(line)
        stored: dict[tuple[str, str], int | None] = {}
        keys: dict[str, set[str]] = defaultdict(set)
        for targets in writes.values():
            for name, key in targets:
                keys[name].add(key)
        for name, wanted in keys.items():
            model, by_job = _FACTS[name]
            for chunk in in_chunks(wanted):
                stored.update(
                    ((name, key), by) for key, by in db.execute(select(model.source_key, by_job).where(model.source_key.in_(chunk)))
                )
        # A figure that gave way to another file is stored too: it is only kept apart.
        for name, wanted in keys.items():
            for chunk in in_chunks(wanted if name != _STOCK else ()):
                stored.update(
                    ((name, key), by) for key, by in db.execute(
                        text("SELECT source_key, previous_import_job_id FROM fact_distributor_line_superseded "
                             "WHERE fact_table = :t AND source_key = ANY(:keys) AND jsonb_exists(figures, 'reason')"),
                        {"t": name, "keys": chunk},
                    )
                    if (name, key) not in stored
                )
        this = (job.created_at, int(job.id))
        given = Counter(t for targets in writes.values() for t in targets if t[0] == _STOCK)
        for i, targets in writes.items():
            if not targets:
                left_out[NOTHING_TO_LOAD] += 1
                continue
            by = [stored[t] for t in targets if t in stored]
            if any(j in jobs and (jobs[j].created_at, j) > this for j in by):
                left_out[REPLACED] += 1
                continue
            if any(t[0] == _STOCK and (t in stored or given[t] > 1) for t in targets):
                left_out[HELD] += 1
                continue
            row = after[i]
            key = f"{row['distributor']}|{_norm_key(row['code'])}|{row['product']}"
            fill = fills.setdefault(key, CodeFill(key=key, code=row["code"], step="Product code", product_id=row["product"]))
            fill.line_ids.append(i)
            fill.job_ids.add(int(job.id))
            fill.units += row["units"]
            for target in targets:
                (fill.facts_changed if target in stored else fill.facts_new).add("|".join(target))
            context[i] = {**row, "targets": targets}

    def accounts_of(self, found: Found, picked: list[CodeFill]) -> set[int]:
        """The distributors of the picked rows."""
        return {found.context[i]["distributor"] for fill in picked for i in fill.line_ids if found.context[i]["distributor"]}

    def scopes(self, db: Session, found: Found, picked: list[CodeFill], tenant_id: str) -> list[Scope]:
        chosen = {i for fill in picked for i in fill.line_ids}
        keys: dict[str, set[str]] = defaultdict(set)
        for i in chosen:
            for name, key in found.context[i]["targets"]:
                keys[name].add(key)
        lines = set(chosen)
        jobs = {found.context[i]["job"] for i in chosen}
        products = {found.context[i]["product"] for i in chosen}
        # Other rows of the same files on the same sale are summed again with these.
        lines |= set(
            db.scalars(select(Line.id).where(ids_in(Line.import_job_id, jobs), ids_in(Line.resolved_product_id, products)))
        )
        sales = {k for name, ks in keys.items() if name != _STOCK for k in ks}
        return [
            *(Scope(_FACTS[name][0].__table__, (_FACTS[name][0].source_key.in_(ks),)) for name, ks in keys.items()),
            Scope(SUPERSEDED, (SUPERSEDED.c.source_key.in_(sales),)),
            Scope(Line.__table__, (ids_in(Line.id, lines),)),
            candidate_scope(ENTITY, {(found.context[i]["job"], _norm_key(found.context[i]["code"])[:512]) for i in chosen}),
        ]

    def fill(self, db: Session, found: Found, picked: list[CodeFill], tenant_id: str) -> None:
        by_job: dict[int, set[int]] = defaultdict(set)
        for i in {i for fill in picked for i in fill.line_ids}:
            by_job[found.context[i]["job"]].add(i)
        jobs = {
            int(j.id): j
            for j in db.scalars(
                select(ImportJob).where(ids_in(ImportJob.id, by_job)).order_by(ImportJob.id).with_for_update()
                .execution_options(populate_existing=True)
            )
        }
        index = get_product_resolution_index(db, tenant_id=tenant_id)
        filled: dict[tuple[int, str], list[Any]] = defaultdict(list)
        for job_id in sorted(by_job, key=lambda j: (jobs[j].created_at, j)):
            job, ids = jobs[job_id], by_job[job_id]
            lines = list(
                db.scalars(
                    select(Line).where(ids_in(Line.id, ids), Line.resolved_product_id.is_(None))
                    .order_by(Line.source_row_number, Line.id).with_for_update()
                )
            )
            if len(lines) != len(ids) or job.stage != "loaded" or job.status == "running":
                raise FillError(CHANGED_SINCE)
            lookups = build_refresh_context(db, job, lines, index)
            for line in lines:
                refresh_dsi_staging_line_resolution(db, job, line, index, **lookups)
                seen = found.context[int(line.id)]
                if line.resolved_product_id != seen["product"] or _targets(line) != seen["targets"]:
                    raise FillError(CHANGED_SINCE)
                filled[(job_id, _norm_key(line.raw_product_token)[:512])].append(line.quantity_sold)
            db.flush()
            *_counts, errors = upsert_dsi_facts_for_staging_job(db, job, only_line_ids=ids, settle_after=False)
            if errors:
                raise FillError("The figures could not be stored: " + " · ".join(errors)[:400])
        close_candidates(db, ENTITY, filled)

    def after_undo(self, db: Session, tenant_id: str, gone: dict[str, list[dict[str, Any]]]) -> list[dict[str, int]]:
        return []

    def rework_derived(self, db: Session, tenant_id: str, touched: list[dict[str, int]]) -> None:
        """Nothing here is kept as worked out."""
