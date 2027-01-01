"""One time: bring files that were loaded before the own file rule in line with it.

Three things, for the distributor files of one tenant that are loaded:

1. Each distributor in a file without a kind gets the one its content suggests (``dsi_own_file_rule``).
2. Sales, returns and stock of such a file are stored again as the load step adds them up today: until
   December 2026 the last of several identical or repeated rows replaced the others.
3. The stored rows are settled: what an own file covers stops counting and is kept.

``preview`` only reads. ``correct`` does the work in the caller's transaction and returns what it did,
with the old figures of every row it changed.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import date
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models.ingestion import ImportJob
from app.services.imports import dsi_own_file_rule as rule
from app.services.imports.dsi_line_supersede import _IDENTITY_COLUMNS, FIGURES, RETURNS, SELLOUT, RepeatedLines, _same, stock_on_hand

Kinds = dict[int, dict[int, str]]


def loaded_files(db: Session, tenant_id: str) -> list[ImportJob]:
    return list(
        db.scalars(
            select(ImportJob)
            .where(ImportJob.tenant_id == tenant_id, ImportJob.template_slug == rule.TEMPLATE, ImportJob.stage == "loaded")
            .order_by(ImportJob.created_at, ImportJob.id)
        )
    )


def kinds_to_set(db: Session, jobs: Iterable[ImportJob], chosen: Mapping[int, Mapping[int, str]] | None = None) -> Kinds:
    """job -> distributor -> kind, for the distributors of a file that have none. ``chosen`` goes before the suggestion."""
    out: Kinds = {}
    for job in jobs:
        kept = rule.kinds_of(db, job)
        wanted = (chosen or {}).get(int(job.id), {})
        found = {d: wanted.get(d) or f.suggested for d, f in rule.distributors_in_file(db, job).items() if d in wanted or d not in kept}
        if found:
            out[int(job.id)] = found
    return out


# ---------------------------------------------------------------------- repeated rows


def _lines(db: Session, job_id: int, where: str, extra: str = "") -> list[Any]:
    """Only the columns the load step looks at; whole rows of a large file take minutes."""
    return list(
        db.execute(
            text(
                f"""
                SELECT l.id, l.raw_row_payload, l.mapped_canonical, l.resolved_distributor_id, l.resolved_customer_id,
                       l.resolved_product_id, {", ".join("l." + c for c in _IDENTITY_COLUMNS)}, l.fact_sellout_row_id,
                       l.fact_inventory_row_id{extra}
                FROM import_distributor_si_staging_line l WHERE l.import_job_id = :job AND {where}
                ORDER BY l.source_row_number, l.id
                """
            ),
            {"job": int(job_id)},
        ).all()
    )


def repeated_sales(db: Session, job: ImportJob) -> list[dict[str, Any]]:
    """Stored sales and returns of a file whose figures are not the sum of its rows: what they are and should be.

    A sale is found by the link its rows keep. A return has none, so it is found by distributor,
    customer, product, day and invoice number. Two stored returns can share those after customers were
    merged; the first then takes what the others do not hold, so the total is right.
    """
    from app.services.imports.distributor_sales_inventory import _dsi_sale_target

    job_id = int(job.id)
    facts = {
        SELLOUT: {
            int(r.id): r
            for r in db.execute(text("SELECT * FROM fact_sales_sellout WHERE source_import_job_id = :j"), {"j": job_id}).all()
        },
        RETURNS: {int(r.id): r for r in db.execute(text("SELECT * FROM fact_returns WHERE import_job_id = :j"), {"j": job_id}).all()},
    }
    returns_of: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for i, r in sorted(facts[RETURNS].items()):
        returns_of[(r.distributor_id, r.customer_id, r.product_id, r.transaction_date, r.invoice_no or "")].append(i)
    repeats = RepeatedLines()
    seen: dict[tuple[str, str], list[int]] = {}
    # A sale with one row cannot hold a repeat; leaving it out makes the read of a large file short.
    repeated = (
        "l.quantity_sold <> 0 AND (l.apply_status LIKE '%sellout%' OR l.apply_status LIKE '%return%' OR l.apply_status LIKE '%duplicate%') "
        "AND (l.quantity_sold < 0 OR l.fact_sellout_row_id IN (SELECT fact_sellout_row_id FROM import_distributor_si_staging_line "
        "WHERE import_job_id = :job AND fact_sellout_row_id IS NOT NULL AND quantity_sold > 0 GROUP BY 1 HAVING count(*) > 1))"
    )
    for line in _lines(db, job_id, repeated):
        target = _dsi_sale_target(line)
        if target is None:
            continue
        table, _key, figures = target
        if table == SELLOUT:
            ids = [int(line.fact_sellout_row_id)] if line.fact_sellout_row_id in facts[SELLOUT] else []
        else:
            from app.services.imports.dsi_fact_source_keys import invoice_no_of_line

            ids = returns_of.get(
                (line.resolved_distributor_id, line.resolved_customer_id, line.resolved_product_id, line.transaction_date, invoice_no_of_line(line)), []
            )
        if not ids:
            continue
        group = str(ids[0])
        seen[(table, group)] = ids
        repeats.add(table, group, line, figures)
    out = []
    for (table, group), ids in seen.items():
        new = dict(repeats.figures(table, group, {}))
        first = facts[table][ids[0]]
        if table == RETURNS:
            new["return_quantity"] -= sum(float(facts[table][i].return_quantity) for i in ids[1:])
        old = {c: getattr(first, c) for c in FIGURES[table]}
        changed = {c: v for c, v in new.items() if c in old and not _same(old[c], v)}
        units = "units" if table == SELLOUT else "return_quantity"
        if units not in changed:
            continue  # prices of the last row stay as they are
        out.append({
            "table": table, "id": ids[0], "distributor_id": int(first.distributor_id), "product_id": int(first.product_id),
            "day": first.transaction_date, "more": float(new[units]) - float(old[units]),
            "old": {c: old[c] for c in changed}, "new": changed,
        })
    return out


def repeated_stock(db: Session, job: ImportJob) -> list[dict[str, Any]]:
    groups: dict[int, list[Any]] = defaultdict(list)
    for line in _lines(
        db, int(job.id),
        "l.stock_on_hand IS NOT NULL AND l.fact_inventory_row_id IN (SELECT fact_inventory_row_id FROM import_distributor_si_staging_line "
        "WHERE import_job_id = :job AND stock_on_hand IS NOT NULL AND fact_inventory_row_id IS NOT NULL GROUP BY 1 HAVING count(*) > 1)",
    ):
        groups[int(line.fact_inventory_row_id)].append(line)
    stored = {
        int(r.id): r
        for r in db.execute(
            text("SELECT id, distributor_id, product_id, as_of_date, on_hand_units FROM fact_inventory_distributor "
                 "WHERE source_import_job_id = :j AND id = ANY(:ids)"),
            {"j": int(job.id), "ids": sorted(groups)},
        ).all()
    }
    out = []
    for i, row in stored.items():
        units = stock_on_hand(groups[i])
        if not _same(row.on_hand_units, units):
            out.append({
                "table": "fact_inventory_distributor", "id": i, "distributor_id": int(row.distributor_id), "product_id": int(row.product_id),
                "day": row.as_of_date, "more": units - float(row.on_hand_units),
                "old": {"on_hand_units": row.on_hand_units}, "new": {"on_hand_units": units},
            })
    return out


# ---------------------------------------------------------------------- preview


def preview(
    db: Session, tenant_id: str, *, chosen: Mapping[int, Mapping[int, str]] | None = None, pooled_products: bool = False,
    repeated: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Per distributor, month and table: units stored now, units that stop counting and units left. Reads only.

    ``repeated``: what ``repeated_sales`` found; its units are then part of the figures.
    ``pooled_products``: the other reading of the rule, where a product of any own file is covered in the
    period of every own file of that distributor. Only to compare.
    """
    jobs = loaded_files(db, tenant_id)
    setting = kinds_to_set(db, jobs, chosen)
    distributors = sorted({d for j in jobs for d in (*setting.get(int(j.id), {}), *rule.kinds_of(db, j))})
    names = rule._names(db, distributors)
    more: dict[tuple[str, int], float] = {(r["table"], r["id"]): r["more"] for r in repeated or []}
    months: dict[tuple[int, date, str], dict[str, float]] = defaultdict(lambda: {"now": 0.0, "added": 0.0, "stop": 0.0})
    stops: list[dict[str, Any]] = []
    for dist in distributors:
        plan = rule._plan(db, dist, tenant_id=tenant_id, kinds=setting)
        if pooled_products:
            _pool_products(plan)
        for table in rule.TABLES:
            units = rule._UNITS[table]
            for r in db.execute(
                text(
                    f"WITH {rule._COVER}, hit AS ({rule._gives_way(table)}) "
                    f"SELECT f.id, f.product_id, f.transaction_date AS day, f.{units} AS units, f.{rule._JOB[table]} AS job, hit.by_job "
                    f"FROM {table} f LEFT JOIN hit ON hit.id = f.id WHERE f.distributor_id = ANY(:dists)"
                ),
                plan.args,
            ).all():
                m = months[(dist, r.day.replace(day=1) if r.day else date.min, table)]
                extra = more.get((table, int(r.id)), 0.0)
                m["now"] += float(r.units)
                m["added"] += extra
                if r.by_job is not None:
                    m["stop"] += float(r.units) + extra
                    stops.append({"distributor_id": dist, "table": table, "job": int(r.job), "by_job": int(r.by_job),
                                  "product_id": int(r.product_id), "day": r.day, "units": float(r.units) + extra})
    return {
        "kinds": [
            {"job_id": int(j.id), "file": j.file_name, "distributor_id": d, "distributor": names.get(d), "kind": k,
             "new": d in setting.get(int(j.id), {})}
            for j in jobs for d, k in sorted({**rule.kinds_of(db, j), **setting.get(int(j.id), {})}.items())
        ],
        "without_sales": [{"job_id": int(j.id), "file": j.file_name} for j in jobs if int(j.id) not in setting and not rule.kinds_of(db, j)],
        "months": [
            {"distributor_id": d, "distributor": names.get(d), "month": m, "table": t, **v, "left": v["now"] + v["added"] - v["stop"]}
            for (d, m, t), v in sorted(months.items())
        ],
        "stops": stops,
    }


def _pool_products(plan: Any) -> None:
    a = plan.args
    rows = list(zip(a["c_job"], a["c_rank"], a["c_first"], a["c_last"], a["c_product"], a["c_line"], a["c_nth"]))
    files = {(j, r, f, l, n) for j, r, f, l, _p, _line, n in rows}
    products: dict[int, set[int]] = defaultdict(set)
    for _j, r, _f, _l, p, _line, _n in rows:
        products[r].add(p)
    full = [(j, r, f, l, p, 0, n) for j, r, f, l, n in files for p in products[r]]
    for name, values in zip(("c_job", "c_rank", "c_first", "c_last", "c_product", "c_line", "c_nth"), zip(*full) if full else [()] * 7):
        a[name] = list(values)


# ---------------------------------------------------------------------- correct


def correct(
    db: Session, tenant_id: str, *, chosen: Mapping[int, Mapping[int, str]] | None = None, stock: bool = True, by: str = "correction",
) -> dict[str, Any]:
    """Do it, in the caller's transaction. A second run changes nothing."""
    jobs = loaded_files(db, tenant_id)
    setting = kinds_to_set(db, jobs, chosen)
    distributors = {d for j in jobs for d in (*setting.get(int(j.id), {}), *rule.kinds_of(db, j))}
    rule.lock_distributors(db, distributors)
    # Rows that gave way already are put back, so that their figures are corrected like the others.
    rule.bring_back_all(db, distributors)
    changed: list[dict[str, Any]] = []
    for job in jobs:
        if int(job.id) not in setting:
            continue
        rows = repeated_sales(db, job) + (repeated_stock(db, job) if stock else [])
        for row in rows:
            sets = ", ".join(f"{c} = :{c}" for c in row["new"])
            if row["table"] == "fact_inventory_distributor":
                sets += ", calculated_soh = NULL, soh_variance = NULL, reconciliation_status = NULL, reconciliation_run_at = NULL"
            n = db.execute(text(f"UPDATE {row['table']} SET {sets}, updated_at = now() WHERE id = :id"), {**row["new"], "id": row["id"]}).rowcount
            if n != 1:
                raise RuntimeError(f"{row['table']} {row['id']}: {n} rows changed")
            changed.append({"job_id": int(job.id), **row})
        picked = (chosen or {}).get(int(job.id), {})
        rule._keep_kinds(job, {d: k for d, k in setting[int(job.id)].items() if d not in picked}, by=None)
        rule._keep_kinds(job, {d: k for d, k in setting[int(job.id)].items() if d in picked}, by=by)
        db.add(job)
    db.flush()
    moved = rule.settle(db, distributors, tenant_id=tenant_id)
    return {
        "kinds": setting, "changed": changed,
        "distributor_ids": sorted(moved | {r["distributor_id"] for r in changed}),
    }


__all__ = ["correct", "kinds_to_set", "loaded_files", "preview", "repeated_sales", "repeated_stock"]
