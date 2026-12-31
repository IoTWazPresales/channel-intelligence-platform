"""Customer sell-through: open rows of loaded files that would get a product now.

The product comes from the import's own ``resolve_line_product``; what is stored comes from the
import's own load step, for only these rows. That step adds them to what the same file already loaded
on the same figure, and never lets an older file replace a newer one.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import Integer, any_, column, func, literal, or_, select, table, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from app.models.customer_stock_position import CustomerStockPosition
from app.models.dimensions import DimCustomer
from app.models.fact_customer_sellthrough import FactCustomerSellthrough as Fact
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine as Line
from app.models.import_distributor_si import ImportEntityMappingCandidate as Candidate
from app.models.ingestion import ImportJob
from app.services.imports.cst_d1 import load_customer_article_aliases, normalize_article_token
from app.services.imports.cst_feed_customers import scoped_key
from app.services.imports.cst_mapping_candidates import CST_PRODUCT_ENTITY
from app.services.imports.customer_sell_through import job_year_pending, line_primary_token, resolve_line_product
from app.services.imports.customer_sell_through_apply import (
    ApplySummary,
    apply_customer_sellthrough_staging,
    group_with_loaded_lines,
    load_held_back_figures,
)
from app.services.imports.customer_sell_through_supersede import carried_figures, figure_jobs
from app.services.imports.distributor_sales_inventory import _product_token_key
from app.services.imports.product_resolution_index_cache import get_product_resolution_index
from app.services.imports.product_resolution_standard import (
    SLOT_BARCODE,
    SLOT_CUSTOMER_CODE,
    SLOT_PART_NUMBER,
    SLOT_SALES_MODEL,
)
from app.services.imports.stored_row_fill.base import (
    CHANGED_SINCE,
    IGNORED,
    MATCHED_BY_PERSON,
    HELD,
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
from app.services.imports.upload_date_rule import upload_day

#: Rows a newer figure moved aside. No model: only the load step writes it.
SUPERSEDED = table(
    "fact_customer_sellthrough_superseded",
    *(column(c) for c in ("id", "tenant_id", "customer_id", "product_id")),
)
_TOKENS = (
    "raw_product_token", "raw_part_number_token", "raw_barcode_token", "raw_sales_model_token", "raw_article_token",
)
_STEP = {
    "barcode": "Barcode", "ean": "Barcode", "upc": "Barcode", "ean_upc": "Barcode", "barcode_override": "Barcode",
    "part_number": "Part number", "sku": "Part number", "sales_model_name": "Model name", "model_name": "Model name",
    "customer_alias": "The customer's own code", "steward_alias": "Saved link",
    SLOT_BARCODE: "Barcode", SLOT_PART_NUMBER: "Part number", SLOT_SALES_MODEL: "Model name",
    SLOT_CUSTOMER_CODE: "The customer's own code",
}


def ids_in(column: Any, ids: Any) -> Any:
    """One array parameter, however many ids there are."""
    return column == any_(literal(sorted({int(i) for i in ids}), ARRAY(Integer)))


def step_label(tier: str | None, evidence: dict[str, Any] | None = None) -> str:
    if tier in _STEP:
        return _STEP[tier]
    for outcome in (evidence or {}).get("outcomes") or ():
        if outcome.get("status") == "unique":
            return _STEP.get(outcome.get("tier"), _STEP.get(outcome.get("slot"), "Product code"))
    return "Product code"


@dataclass
class _Context:
    jobs: dict[int, ImportJob]
    lines: dict[int, Line] = field(default_factory=dict)
    #: line id -> product, tier, evidence
    matches: dict[int, tuple[int, str | None, dict[str, Any] | None]] = field(default_factory=dict)
    #: code key -> (job, candidate key)
    candidates: dict[str, set[tuple[int, str]]] = field(default_factory=lambda: defaultdict(set))


def loaded_jobs(db: Session, tenant_id: str) -> dict[int, ImportJob]:
    jobs = db.scalars(
        select(ImportJob).where(
            ImportJob.tenant_id == tenant_id,
            ImportJob.template_slug == "customer_sell_through",
            ImportJob.stage == "loaded",
            ImportJob.status != "running",
        )
    )
    return {int(j.id): j for j in jobs if not job_year_pending(j)}


def open_line_where() -> tuple[Any, ...]:
    return (
        Line.resolved_product_id.is_(None),
        Line.apply_status.is_(None),
        Line.fact_sellthrough_row_id.is_(None),
        Line.resolution_status == "unresolved",
    )


def matcher(db: Session, tenant_id: str):
    """``match(customer_id, line-like)`` -> product, tier, evidence, from the import's own matcher.

    The date of a row only chooses between products, or between the dated links of the customer. Codes
    that name no product and have no link are therefore asked once, not once per week.
    """
    index = get_product_resolution_index(db, tenant_id=tenant_id)
    aliases: dict[int | None, Any] = {None: {}}
    caches: dict[int | None, dict[Any, Any]] = defaultdict(dict)
    names_nothing: set[tuple[Any, ...]] = set()

    def match(customer_id: int | None, line: dict[str, Any]) -> tuple[int | None, str | None, dict[str, Any] | None]:
        codes = (customer_id, *(line[t] for t in _TOKENS))
        if codes in names_nothing and line["raw_row_payload"] is None:
            return None, None, None
        if customer_id not in aliases:
            aliases[customer_id] = load_customer_article_aliases(db, customer_id=customer_id)
        product, tier, evidence = resolve_line_product(
            index, line, session=db if customer_id is not None else None, customer_id=customer_id,
            alias_cache=caches[customer_id], article_aliases=aliases[customer_id],
        )
        if (
            product is None
            and line["raw_row_payload"] is None
            and not any(o.get("product_ids") for o in (evidence or {}).get("outcomes") or ())
            and not any(normalize_article_token(t) in aliases[customer_id] for t in codes[1:] if t)
        ):
            names_nothing.add(codes)
        return product, tier, evidence

    match.names_nothing = lambda customer_id, line: (customer_id, *(line[t] for t in _TOKENS)) in names_nothing
    return match


class SellThrough:
    key = "customer_sell_through"
    label = "Customer sell-through"

    def find(self, db: Session, tenant_id: str) -> Found:
        jobs = loaded_jobs(db, tenant_id)
        context = _Context(jobs)
        if not jobs:
            return Found([], context=context)
        columns = [Line.import_job_id, Line.resolved_customer_id, Line.raw_customer_token, *(getattr(Line, t) for t in _TOKENS)]
        groups = db.execute(
            select(
                *columns, func.array_agg(Line.id).label("ids"), func.array_agg(Line.period_start_date).label("days"),
            )
            .where(ids_in(Line.import_job_id, jobs), *open_line_where())
            .group_by(*columns)
        ).all()
        decided = {
            (int(j), key): status
            for j, key, status in db.execute(
                select(Candidate.import_job_id, Candidate.normalized_key, Candidate.status).where(
                    ids_in(Candidate.import_job_id, jobs),
                    Candidate.entity_type == CST_PRODUCT_ENTITY,
                    Candidate.status.in_(("resolved", "ignored")),
                )
            )
        }
        left_out: Counter[str] = Counter()
        match = matcher(db, tenant_id)
        payloads = self._older_payloads(db, groups)
        code_of: dict[int, tuple[str, str, int]] = {}
        for g in groups:
            tokens = {t: getattr(g, t) for t in _TOKENS}
            older = not any(tokens[t] for t in _TOKENS[1:4])
            base = {**tokens, "period_start_date": None, "raw_row_payload": None}
            of_day: dict[date | None, list[int]] = defaultdict(list)
            for i, day in zip(g.ids, g.days, strict=True):
                of_day[day].append(i)
            each = [
                (day, ids, payloads.get(ids[0]))
                for day, same_day in of_day.items()
                for ids in ([[i] for i in same_day] if older else [same_day])
            ]
            for day, ids, payload in each:
                if payload is None and match.names_nothing(g.resolved_customer_id, tokens):
                    continue
                product, tier, evidence = match(
                    g.resolved_customer_id, {**base, "period_start_date": day, "raw_row_payload": payload}
                )
                if product is None:
                    continue
                shown = line_primary_token(base) or ""
                primary = _product_token_key(shown)
                names = [(int(g.import_job_id), k) for k in (primary, scoped_key(g.raw_customer_token, primary))]
                status = next((decided[n] for n in names if n in decided), None)
                if status is not None:
                    left_out[IGNORED if status == "ignored" else MATCHED_BY_PERSON] += len(ids)
                    continue
                if g.resolved_customer_id is None or day is None:
                    left_out[NOTHING_TO_LOAD] += len(ids)
                    continue
                for i in ids:
                    context.matches[int(i)] = (int(product), tier, evidence)
                    code_of[int(i)] = (primary, shown, int(g.resolved_customer_id))
        for chunk in in_chunks(context.matches):
            context.lines.update({int(ln.id): ln for ln in db.scalars(select(Line).where(ids_in(Line.id, chunk)))})
        codes_found = self._group(db, tenant_id, context, code_of, left_out)
        return Found(codes_found, dict(left_out), sum(len(g.ids) for g in groups), context)

    @staticmethod
    def _older_payloads(db: Session, groups: list[Any]) -> dict[int, Any]:
        """The source row of older layouts, whose other columns can hold a code too."""
        ids = [i for g in groups if not any(getattr(g, t) for t in _TOKENS[1:4]) for i in g.ids]
        out: dict[int, Any] = {}
        for chunk in in_chunks(ids):
            out.update((int(i), p) for i, p in db.execute(select(Line.id, Line.raw_row_payload).where(ids_in(Line.id, chunk))))
        return out

    def account_names(self, db: Session, ids: set[int]) -> dict[int, str]:
        return dict(db.execute(select(DimCustomer.id, DimCustomer.name).where(ids_in(DimCustomer.id, ids))).all())

    def others(self, db: Session, tenant_id: str) -> Iterator[Other]:
        jobs = loaded_jobs(db, tenant_id)
        by_person = set(
            db.execute(
                select(Candidate.import_job_id, Candidate.normalized_key).where(
                    ids_in(Candidate.import_job_id, jobs), Candidate.entity_type == CST_PRODUCT_ENTITY,
                    Candidate.status == "resolved",
                )
            ).tuples()
        )
        columns = [Line.import_job_id, Line.resolved_customer_id, Line.raw_customer_token, *(getattr(Line, t) for t in _TOKENS)]
        groups = db.execute(
            select(*columns, Line.period_start_date, Line.resolved_product_id, func.count().label("rows"),
                   func.min(Line.id).label("one"))
            .where(
                ids_in(Line.import_job_id, jobs), Line.resolved_product_id.is_not(None),
                Line.product_match_tier.is_distinct_from("steward"),
            )
            .group_by(*columns, Line.period_start_date, Line.resolved_product_id)
        ).all()
        # An older layout: one of the equal rows tells what its other columns hold.
        older = [g.one for g in groups if not any(getattr(g, t) for t in _TOKENS[1:4])]
        payloads: dict[int, Any] = {}
        for chunk in in_chunks(older):
            payloads.update(
                (int(i), p) for i, p in db.execute(select(Line.id, Line.raw_row_payload).where(ids_in(Line.id, chunk)))
            )
        match = matcher(db, tenant_id)
        for g in groups:
            base = {t: getattr(g, t) for t in _TOKENS}
            base |= {"period_start_date": g.period_start_date, "raw_row_payload": payloads.get(g.one)}
            product, _tier, _evidence = match(g.resolved_customer_id, base)
            if product is None or product == g.resolved_product_id:
                continue
            shown = line_primary_token(base) or ""
            primary = _product_token_key(shown)
            if {(g.import_job_id, primary), (g.import_job_id, scoped_key(g.raw_customer_token, primary))} & by_person:
                continue
            yield Other(shown, int(g.resolved_product_id), int(product), int(g.rows), int(g.import_job_id), g.resolved_customer_id)

    def _group(
        self, db: Session, tenant_id: str, context: _Context, code_of: dict[int, tuple[str, str, int]],
        left_out: Counter[str],
    ) -> list[CodeFill]:
        by_job: dict[int, list[Line]] = defaultdict(list)
        for line in context.lines.values():
            by_job[int(line.import_job_id)].append(line)
        fills: dict[str, CodeFill] = {}
        names = self.account_names(db, {c for _k, _c, c in code_of.values()})
        products = {i: m[0] for i, m in context.matches.items()}
        for job_id, lines in sorted(by_job.items(), key=lambda kv: (context.jobs[kv[0]].created_at, kv[0])):
            lines.sort(key=lambda ln: (ln.source_row_number, ln.id))
            groups, _behind = group_with_loaded_lines(
                db, lines, job_id=job_id, tid=tenant_id, uploaded_on=upload_day(context.jobs[job_id]),
                summary=ApplySummary(), resolved_product_ids=products,
            )
            stored = {
                f.source_key: f
                for chunk in in_chunks(groups)
                for f in db.scalars(select(Fact).where(Fact.source_key.in_(chunk)))
            }
            chosen = {int(ln.id) for ln in lines}
            kept: set[int] = set()
            for source_key, group in groups.items():
                members = [ln for ln in (*group["lines"], *group["duplicates"]) if int(ln.id) in chosen]
                fact = stored.get(source_key)
                # This file wrote the stored figure, but which of its rows made it is not known.
                unclear = (
                    fact is not None
                    and job_id in {fact.import_job_id, *figure_jobs(fact).values()}
                    and len(members) == len(group["lines"]) + len(group["duplicates"])
                )
                if unclear or not carried_figures(group["values"]):
                    left_out[HELD if unclear else REPLACED] += len(members)
                    kept |= {int(ln.id) for ln in members}
                    continue
                duplicates = {int(ln.id) for ln in group["duplicates"]}
                for ln in members:
                    i = int(ln.id)
                    kept.add(i)
                    token, shown, customer = code_of[i]
                    product, tier, evidence = context.matches[i]
                    key = f"{customer}|{token}|{product}"
                    fill = fills.get(key)
                    if fill is None:
                        fill = fills[key] = CodeFill(
                            key=key, code=shown, step=step_label(tier, evidence), product_id=product,
                            account=names.get(customer),
                        )
                    fill.line_ids.append(i)
                    fill.job_ids.add(job_id)
                    if i not in duplicates:
                        fill.units += float(ln.units_sold or 0)
                    (fill.facts_changed if fact is not None else fill.facts_new).add(source_key)
                    scoped = scoped_key(ln.raw_customer_token, token)
                    context.candidates[key] |= {(job_id, token), (job_id, scoped)}
            left_out[NOTHING_TO_LOAD] += len(chosen - kept)
        return list(fills.values())

    # ------------------------------------------------------------------ filling

    @staticmethod
    def _figures_of(context: _Context, picked: list[CodeFill]) -> dict[int, tuple[set[int], date, date]]:
        """Customer -> the products and the period this step can touch."""
        out: dict[int, tuple[set[int], date, date]] = {}
        for fill in picked:
            for i in fill.line_ids:
                line = context.lines[i]
                day, customer = line.period_start_date, int(line.resolved_customer_id)
                products, first, last = out.get(customer, (set(), day, day))
                out[customer] = (products | {fill.product_id}, min(first, day), max(last, day))
        return out

    def scopes(self, db: Session, found: Found, picked: list[CodeFill], tenant_id: str) -> list[Scope]:
        context: _Context = found.context
        figures = self._figures_of(context, picked)
        near = timedelta(days=62)  # a month that overlaps the first or the last period

        def touched(c: Any, *, dated: bool = True) -> Any:
            return or_(
                *(
                    (c.tenant_id == tenant_id)
                    & (c.customer_id == customer)
                    & ids_in(c.product_id, products)
                    & (c.period_start_date.between(first - near, last + near) if dated else true())
                    for customer, (products, first, last) in figures.items()
                )
            )

        facts = touched(Fact.__table__.c)
        # A row a newer figure moves aside loses its link on the rows that loaded it.
        lines = set(db.scalars(select(Line.id).join(Fact, Fact.id == Line.fact_sellthrough_row_id).where(facts)))
        lines |= {i for fill in picked for i in fill.line_ids}
        keys = {k for fill in picked for k in context.candidates[fill.key]}
        return [
            Scope(Fact.__table__, (facts,)),
            Scope(SUPERSEDED, (touched(SUPERSEDED.c, dated=False),)),
            Scope(Line.__table__, (ids_in(Line.id, lines),)),
            candidate_scope(CST_PRODUCT_ENTITY, keys),
            Scope(CustomerStockPosition.__table__, (touched(CustomerStockPosition.__table__.c, dated=False),), derived=True),
        ]

    def fill(self, db: Session, found: Found, picked: list[CodeFill], tenant_id: str) -> None:
        context: _Context = found.context
        chosen = {i for fill in picked for i in fill.line_ids}
        by_job: dict[int, set[int]] = defaultdict(set)
        for i in chosen:
            by_job[int(context.lines[i].import_job_id)].add(i)
        # An import of the same file waits for this step, and this step for it.
        held = {
            int(j.id): j
            for j in db.scalars(
                select(ImportJob).where(ids_in(ImportJob.id, by_job)).order_by(ImportJob.id).with_for_update()
                .execution_options(populate_existing=True)
            )
        }
        still_open = set(
            db.scalars(select(Line.id).where(ids_in(Line.id, chosen), *open_line_where()).with_for_update())
        )
        if still_open != chosen or any(j.stage != "loaded" or j.status == "running" for j in held.values()):
            raise FillError(CHANGED_SINCE)
        for i in chosen:
            line = context.lines[i]
            product, tier, evidence = context.matches[i]
            line.resolved_product_id = product
            line.product_match_tier = tier
            line.product_identifier_check = evidence
            line.resolution_status = "resolved"
        db.flush()
        # Oldest file first: a newer file then replaces the older figure, as it does when files are loaded in order.
        for job_id in sorted(by_job, key=lambda j: (context.jobs[j].created_at, j)):
            summary = apply_customer_sellthrough_staging(db, job_id, only_line_ids=by_job[job_id])
            if summary.errors:
                raise FillError("The figures could not be stored: " + " · ".join(summary.errors)[:400])
            if summary.applied + summary.duplicate_lines != len(by_job[job_id]):
                raise FillError(CHANGED_SINCE)
        filled: dict[tuple[int, str], list[Any]] = defaultdict(list)
        for fill in picked:
            token = fill.key.split("|", 1)[1].rsplit("|", 1)[0]
            for i in fill.line_ids:
                line = context.lines[i]
                for name in (token, scoped_key(line.raw_customer_token, token)):
                    filled[(int(line.import_job_id), name)].append(line.units_sold)
        close_candidates(db, CST_PRODUCT_ENTITY, filled)

    def after_undo(self, db: Session, tenant_id: str, gone: dict[str, list[dict[str, Any]]]) -> list[dict[str, int]]:
        """An older file loaded since had given way to a filled row: its figures come in now."""
        facts = gone.get(Fact.__tablename__) or []
        touched = load_held_back_figures(
            db, tenant_id=tenant_id, gone=facts, gone_jobs={j for f in facts for j in figure_jobs(f).values()}
        )
        return [{"customer_id": c, "product_id": p} for c, p in sorted(touched)]

    def rework_derived(self, db: Session, tenant_id: str, touched: list[dict[str, int]]) -> None:
        from app.services.channel_intelligence.customer_stock_gap import recompute_customer_stock_positions

        products: dict[int, set[int]] = defaultdict(set)
        for t in touched:
            products[t["customer_id"]].add(t["product_id"])
        for customer, ids in products.items():
            recompute_customer_stock_positions(db, tenant_id=tenant_id, customer_id=customer, product_ids=sorted(ids))
