"""A distributor sale counts once: a distributor's own file goes before a combined file (Warren, 31 Dec 2026).

The same sale can arrive in the distributor's own file, with an invoice number, and in a combined file
with several distributors, without one. Their fact keys never meet, so both would count. The rule:

- Each distributor in a file has a **kind**: own file, combined file, or own file without customer
  names (every sale on the reserved Open Channel customer). It is kept per distributor on the job
  (``staged_metadata.dsi_file_kinds``), because one upload can hold the own files of two distributors.
- A stored row gives way when a file of a higher kind covers it. A file covers the days from its first
  to its last sale of that distributor, for the products it holds. Own goes before combined, combined
  goes before own without customer names. Files of one kind never cover each other.
- A row that gives way moves, whole, to ``fact_distributor_line_superseded`` with a reason and the file
  it gave way to. It is not in the fact tables any more, so no reader has to know the rule.

What counts is worked out from the loaded files and their kinds alone, never from the order of events:
``settle`` compares that with what is stored and moves only the difference. Loading, deleting and
changing a kind all first bring back the rows they can touch, do their own work as if there were no
rule, and settle again. A loaded job without a stored kind is left alone.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.ingestion import ImportJob
from app.services.commercial_tenant_profile import reporting_timezone
from app.services.imports.dsi_line_supersede import RETURNS, SELLOUT, SOURCE_FILE_KEY
from app.services.imports.upload_date_rule import UPLOAD_DAY_SQL

logger = logging.getLogger(__name__)

OWN = "own"
COMBINED = "combined"
NO_CUSTOMER_NAMES = "own_without_customer_names"
RANK = {OWN: 1, COMBINED: 2, NO_CUSTOMER_NAMES: 3}
KIND_LABELS = {
    OWN: "Own file",
    COMBINED: "Combined file",
    NO_CUSTOMER_NAMES: "Own file without customer names",
}
META_KEY = "dsi_file_kinds"
TEMPLATE = "distributor_inventory"
_REASON = {1: "own_file", 2: "combined_file"}

_JOB = {SELLOUT: "source_import_job_id", RETURNS: "import_job_id"}
_UNITS = {SELLOUT: "units", RETURNS: "return_quantity"}
TABLES = (SELLOUT, RETURNS)
#: A record of this rule; the other records of that table are figures a reload replaced in place.
_ASIDE = "jsonb_exists(a.figures, 'reason')"
_INVOICE = "coalesce(nullif(btrim(l.invoice_no), ''), nullif(btrim(l.mapped_canonical ->> 'invoice_no'), ''))"
#: A staged line that is a sale or a return with a distributor and a usable date.
_SALE_LINE = f"""
    coalesce(l.quantity_sold, 0) <> 0 AND l.transaction_date IS NOT NULL AND l.resolved_distributor_id IS NOT NULL
    AND NOT coalesce(l.transaction_date > {UPLOAD_DAY_SQL} OR l.snapshot_date > {UPLOAD_DAY_SQL}, false)
"""


class FileKindError(ValueError):
    """The change cannot be made as asked; the message is for the person."""


# ---------------------------------------------------------------------- kinds


@dataclass
class DistributorInFile:
    """The sales of one distributor in one job, as staged."""

    distributor_id: int
    rows: int
    with_invoice: int
    on_open_channel: int
    first: date
    last: date
    products: int
    units: float
    return_units: float
    open_customer_rows: int
    open_customer_units: float

    @property
    def suggested(self) -> str:
        if self.on_open_channel == self.rows:
            return NO_CUSTOMER_NAMES
        return OWN if self.with_invoice * 2 >= self.rows else COMBINED


def is_stored(job: ImportJob) -> bool:
    """The job's rows are in the fact tables, also while it is being loaded again."""
    meta = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    return job.stage == "loaded" or bool((meta.get("distributor_si") or {}).get("applied"))


def _tenant(job: ImportJob) -> str:
    return (getattr(job, "tenant_id", None) or "default").strip() or "default"


def _open_channel_ids(db: Session) -> list[int]:
    from app.services.imports.distributor_sales_inventory import _open_channel_customer_id
    from app.services.merge_redirect import follow_customer_merge_redirect_sync

    found = _open_channel_customer_id(db)
    if found is None:
        return []
    return list({int(found), int(follow_customer_merge_redirect_sync(db, int(found)) or found)})


def distributors_in_file(db: Session, job: ImportJob) -> dict[int, DistributorInFile]:
    rows = db.execute(
        text(
            f"""
            SELECT l.resolved_distributor_id, count(*), count({_INVOICE}),
                   count(*) FILTER (WHERE l.resolved_customer_id = ANY(:open_channel)),
                   min(l.transaction_date), max(l.transaction_date), count(DISTINCT l.resolved_product_id),
                   coalesce(sum(l.quantity_sold) FILTER (WHERE l.quantity_sold > 0), 0),
                   coalesce(-sum(l.quantity_sold) FILTER (WHERE l.quantity_sold < 0), 0),
                   count(*) FILTER (WHERE {OPEN_CUSTOMER_SQL}),
                   coalesce(sum(abs(l.quantity_sold)) FILTER (WHERE {OPEN_CUSTOMER_SQL}), 0)
            FROM import_distributor_si_staging_line l JOIN import_job j ON j.id = l.import_job_id
            WHERE l.import_job_id = :job AND {_SALE_LINE}
            GROUP BY 1
            """
        ),
        {"job": int(job.id), "open_channel": _open_channel_ids(db), "reporting_tz": reporting_timezone(_tenant(job))},
    ).all()
    return {
        int(r[0]): DistributorInFile(int(r[0]), *(int(v) for v in r[1:4]), r[4], r[5], int(r[6]),
                                     float(r[7]), float(r[8]), int(r[9]), float(r[10]))
        for r in rows
    }


#: A sale or return that waits only for its customer: everything else on the row is known. Its stock, if
#: it gives one, is loaded; a row a person or the import left out (``staged_only``) does not wait.
OPEN_CUSTOMER_SQL = (
    "l.resolution_status <> 'staged_only' AND l.resolved_customer_id IS NULL AND l.resolved_product_id IS NOT NULL "
    "AND l.resolved_distributor_id IS NOT NULL AND l.transaction_date IS NOT NULL "
    "AND jsonb_exists(coalesce(l.diagnostic_codes, '[]'::jsonb), 'sellout_blocked_missing_customer')"
)


def open_customer_rows(db: Session, job_id: int, *, blocked_only: bool = False) -> tuple[int, float]:
    """Rows and units of one job that wait for a customer."""
    only = " AND l.resolution_status = 'blocked'" if blocked_only else ""
    rows, units = db.execute(
        text(
            f"SELECT count(*), coalesce(sum(abs(l.quantity_sold)), 0) FROM import_distributor_si_staging_line l "
            f"WHERE l.import_job_id = :job AND {OPEN_CUSTOMER_SQL}{only}"
        ),
        {"job": int(job_id)},
    ).one()
    return int(rows), float(units)


def stored_kinds(meta: Any) -> dict[int, str]:
    """distributor id -> kind, from the value kept on a job."""
    out: dict[int, str] = {}
    for key, entry in (meta or {}).items() if isinstance(meta, dict) else ():
        kind = entry.get("kind") if isinstance(entry, dict) else None
        if kind in RANK and str(key).isdigit():
            out[int(key)] = kind
    return out


def kinds_of(db: Session, job: ImportJob) -> dict[int, str]:
    """The kinds a job keeps, by the distributors as they are now."""
    kept = stored_kinds((job.staged_metadata or {}).get(META_KEY))
    now = _distributors_now(db, kept)
    return {now[d]: kind for d, kind in kept.items()}


def _chosen_kinds(db: Session, job: ImportJob) -> dict[int, str]:
    """The kinds a person chose. A kind that was only suggested follows the content: a customer matched
    later can make it another one."""
    kept = (job.staged_metadata or {}).get(META_KEY)
    by_person = {k: v for k, v in (kept or {}).items() if isinstance(v, dict) and v.get("set_by")} if isinstance(kept, dict) else {}
    chosen = stored_kinds(by_person)
    now = _distributors_now(db, chosen)
    return {now[d]: kind for d, kind in chosen.items()}


def _keep_kinds(job: ImportJob, kinds: Mapping[int, str], *, by: str | None) -> None:
    meta = dict(job.staged_metadata or {})
    entries = dict(meta.get(META_KEY) or {})
    for dist, kind in kinds.items():
        entries[str(int(dist))] = {"kind": kind, "set_by": by, "set_at": datetime.now(timezone.utc).isoformat()}
    meta[META_KEY] = entries
    job.staged_metadata = meta


def keep_suggested_kinds(db: Session, job: ImportJob) -> dict[int, str]:
    """The kinds this job is loaded with: what a person chose, else what its content says. Kept on the job."""
    chosen = _chosen_kinds(db, job)
    kept = kinds_of(db, job)
    found = distributors_in_file(db, job)
    missing = {d: f.suggested for d, f in found.items() if d not in chosen}
    if any(kept.get(d) != kind for d, kind in missing.items()):
        _keep_kinds(job, missing, by=None)
        db.add(job)
    return {d: chosen.get(d) or missing[d] for d in found}


# ---------------------------------------------------------------------- what covers what


@dataclass
class _Plan:
    """Who covers what for one distributor, ready to hand to the database."""

    distributor_ids: list[int]
    args: dict[str, Any] = field(default_factory=dict)
    covers: bool = False


def _same_distributor(db: Session, distributor_id: int) -> list[int]:
    """The distributor and every one merged into it: older kinds and kept rows can still name those."""
    return [
        int(i)
        for i in db.scalars(
            text(
                """
                WITH RECURSIVE same(id) AS (
                    SELECT CAST(:d AS int)
                    UNION SELECT x.id FROM dim_distributor x JOIN same s ON x.merged_into_distributor_id = s.id
                ) SELECT id FROM same
                """
            ),
            {"d": int(distributor_id)},
        )
    ]


def _plan(
    db: Session,
    distributor_id: int,
    *,
    tenant_id: str,
    kinds: Mapping[int, Mapping[int, str]] | None = None,
    including: int | None = None,
    without: Iterable[int] = (),
) -> _Plan:
    """``kinds``: job -> distributor -> kind, used instead of what the job keeps. ``including``: a job that is
    being loaded. ``without``: jobs that are being deleted."""
    ids = _same_distributor(db, distributor_id)
    instead = {int(j): {int(d): k for d, k in by.items()} for j, by in (kinds or {}).items()}
    jobs: list[tuple[int, str]] = []
    for job_id, kept in db.execute(
        text(
            f"""
            SELECT j.id, j.staged_metadata -> '{META_KEY}' FROM import_job j
            WHERE j.tenant_id = :tenant AND j.template_slug = '{TEMPLATE}'
              AND (j.stage = 'loaded' OR j.staged_metadata -> 'distributor_si' ->> 'applied' = 'true' OR j.id = :including)
              AND NOT (j.id = ANY(:without))
              AND (jsonb_exists(j.staged_metadata, '{META_KEY}') OR j.id = ANY(:instead))
            ORDER BY j.created_at, j.id
            """
        ),
        {"tenant": tenant_id, "including": including or 0, "without": sorted({int(j) for j in without}),
         "instead": list(instead)},
    ).all():
        by = {**stored_kinds(kept), **instead.get(int(job_id), {})}
        kind = next((by[d] for d in ids if d in by), None)
        if kind is not None:
            jobs.append((int(job_id), kind))
    plan = _Plan(ids)
    kinds_here = {k for _j, k in jobs}
    # Only a file of a higher kind than some other file can cover anything.
    lowest = max((RANK[k] for k in kinds_here), default=0)
    covering = {j: n for n, (j, k) in enumerate(jobs) if RANK[k] < lowest}
    rank_of = {j: RANK[k] for j, k in jobs}
    cover: list[tuple[int, int, date, date, int, int, int]] = []
    if covering:
        # Each file of an upload covers its own days and products: a gap between two files is not covered.
        # A row that is left out never counts, so it covers nothing.
        parts: dict[tuple[int, str | None], list[Any]] = defaultdict(list)
        for row in db.execute(
            text(
                f"""
                SELECT l.import_job_id, l.resolved_product_id, min(l.transaction_date), max(l.transaction_date), min(l.id),
                       l.raw_row_payload ->> '{SOURCE_FILE_KEY}'
                FROM import_distributor_si_staging_line l JOIN import_job j ON j.id = l.import_job_id
                WHERE l.import_job_id = ANY(:jobs) AND l.resolved_distributor_id = ANY(:dists) AND {_SALE_LINE}
                  AND NOT (l.resolution_status = 'staged_only' AND l.resolved_customer_id IS NULL)
                GROUP BY 1, 2, 6
                """
            ),
            {"jobs": list(covering), "dists": ids, "reporting_tz": reporting_timezone(tenant_id)},
        ).all():
            parts[(int(row[0]), row[5])].append(row)
        for (job_id, _file), rows in parts.items():
            first, last = min(r[2] for r in rows), max(r[3] for r in rows)
            cover += [
                (job_id, rank_of[job_id], first, last, int(r[1]), int(r[4]), covering[job_id])
                for r in rows
                if r[1] is not None
            ]
    plan.covers = bool(cover)
    columns = list(zip(*cover)) if cover else [()] * 7
    plan.args = {
        **{name: list(values) for name, values in zip(("c_job", "c_rank", "c_first", "c_last", "c_product", "c_line", "c_nth"), columns)},
        "k_job": [j for j, _k in jobs], "k_rank": [RANK[k] for _j, k in jobs],
        "dists": ids, "tenant": tenant_id,
    }
    return plan


_COVER = """
    cover AS MATERIALIZED (
        SELECT * FROM unnest(CAST(:c_job AS int[]), CAST(:c_rank AS int[]), CAST(:c_first AS date[]), CAST(:c_last AS date[]),
                             CAST(:c_product AS int[]), CAST(:c_line AS int[]), CAST(:c_nth AS int[]))
            AS c(job, rank, first, last, product_id, line_id, nth)
    ),
    kind AS MATERIALIZED (SELECT * FROM unnest(CAST(:k_job AS int[]), CAST(:k_rank AS int[])) AS k(job, rank))
"""


def _gives_way(table: str) -> str:
    """Stored rows that a file of a higher kind covers, with the highest and then newest file that does."""
    return f"""
        SELECT DISTINCT ON (f.id) f.id, c.job AS by_job, c.line_id AS by_line, c.rank AS by_rank
        FROM {table} f
        JOIN kind k ON k.job = f.{_JOB[table]}
        JOIN cover c ON c.product_id = f.product_id AND f.transaction_date BETWEEN c.first AND c.last AND c.rank < k.rank
        WHERE f.distributor_id = ANY(:dists)
        ORDER BY f.id, c.rank, c.nth DESC
    """


#: Kept rows that the file they gave way to does not cover any more.
_COUNTS_AGAIN = f"""
    SELECT a.id FROM fact_distributor_line_superseded a
    LEFT JOIN kind k ON k.job = a.previous_import_job_id
    WHERE a.tenant_id = :tenant AND a.distributor_id = ANY(:dists) AND {_ASIDE}
      AND NOT EXISTS (
        SELECT 1 FROM cover c
        WHERE c.job = a.superseded_by_import_job_id AND c.product_id = a.product_id
          AND a.transaction_date BETWEEN c.first AND c.last AND c.rank < k.rank)
"""


# ---------------------------------------------------------------------- moving rows


def lock_distributors(db: Session, distributor_ids: Iterable[int]) -> None:
    """One load, delete or change at a time per distributor, always taken in the same order."""
    for dist in sorted({int(d) for d in distributor_ids}):
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('dsi_own_file_rule'), CAST(:d AS int))"), {"d": dist})


def _bring_back(db: Session, record_ids: list[int]) -> int:
    """Put kept rows back in the fact tables, with the ids they had.

    A customer or distributor that was merged since is followed. A row whose key was stored again, or
    whose product is gone, stays kept.
    """
    if not record_ids:
        return 0
    done = 0
    for table in TABLES:
        columns = db.scalars(
            text(
                "SELECT quote_ident(attname) FROM pg_attribute WHERE attrelid = CAST(:t AS regclass) "
                "AND attnum > 0 AND NOT attisdropped ORDER BY attnum"
            ),
            {"t": table},
        ).all()
        done += int(
            db.execute(
                text(
                    f"""
                    WITH RECURSIVE pick AS (
                        SELECT DISTINCT ON (a.source_key) a.id, a.customer_id, a.distributor_id, a.row_json
                        FROM fact_distributor_line_superseded a
                        WHERE a.id = ANY(:ids) AND a.fact_table = '{table}'
                          AND NOT EXISTS (SELECT 1 FROM {table} f WHERE f.source_key = a.source_key)
                          AND EXISTS (SELECT 1 FROM dim_product p WHERE p.id = a.product_id)
                          AND EXISTS (SELECT 1 FROM dim_customer c WHERE c.id = a.customer_id)
                          AND EXISTS (SELECT 1 FROM dim_distributor d WHERE d.id = a.distributor_id)
                        ORDER BY a.source_key, a.id DESC
                    ),
                    customer(was, now, hops) AS (
                        SELECT DISTINCT customer_id, customer_id, 0 FROM pick
                        UNION ALL SELECT m.was, d.merged_into_customer_id, m.hops + 1
                        FROM customer m JOIN dim_customer d ON d.id = m.now
                        WHERE d.merged_into_customer_id IS NOT NULL AND m.hops < 32
                    ),
                    distributor(was, now, hops) AS (
                        SELECT DISTINCT distributor_id, distributor_id, 0 FROM pick
                        UNION ALL SELECT m.was, d.merged_into_distributor_id, m.hops + 1
                        FROM distributor m JOIN dim_distributor d ON d.id = m.now
                        WHERE d.merged_into_distributor_id IS NOT NULL AND m.hops < 32
                    ),
                    gone AS (DELETE FROM fact_distributor_line_superseded x USING pick WHERE x.id = pick.id RETURNING x.id)
                    INSERT INTO {table} ({", ".join(columns)})
                    SELECT {", ".join(f"r.{c}" for c in columns)}
                    FROM pick
                    JOIN gone ON gone.id = pick.id
                    CROSS JOIN LATERAL jsonb_populate_record(NULL::{table}, pick.row_json || jsonb_build_object(
                        'customer_id', (SELECT m.now FROM customer m WHERE m.was = pick.customer_id ORDER BY m.hops DESC LIMIT 1),
                        'distributor_id', (SELECT m.now FROM distributor m WHERE m.was = pick.distributor_id ORDER BY m.hops DESC LIMIT 1),
                        'staging_line_id', (SELECT l.id FROM import_distributor_si_staging_line l
                                            WHERE l.id = CAST(pick.row_json ->> 'staging_line_id' AS int)),
                        '{_JOB[table]}', (SELECT j.id FROM import_job j
                                          WHERE j.id = CAST(pick.row_json ->> '{_JOB[table]}' AS int))
                    )) r
                    """
                ),
                {"ids": record_ids},
            ).rowcount
            or 0
        )
    return done


def ranks_of_jobs(db: Session, job_ids: Iterable[int]) -> dict[tuple[int, int], int]:
    """(job, distributor as it is now) -> rank, for the jobs that keep kinds."""
    kept = {
        int(j): stored_kinds(meta)
        for j, meta in db.execute(
            text(f"SELECT id, staged_metadata -> '{META_KEY}' FROM import_job WHERE id = ANY(:ids)"),
            {"ids": sorted({int(j) for j in job_ids})},
        ).all()
    }
    now = _distributors_now(db, {d for kinds in kept.values() for d in kinds})
    return {(j, now.get(d, d)): RANK[k] for j, kinds in kept.items() for d, k in kinds.items()}


def _distributors_now(db: Session, ids: Iterable[int]) -> dict[int, int]:
    """Each distributor id -> the distributor it was merged into, or itself."""
    now = {int(i): int(i) for i in ids}
    for _hop in range(32):
        merged = dict(
            db.execute(
                text("SELECT id, merged_into_distributor_id FROM dim_distributor WHERE id = ANY(:ids) AND merged_into_distributor_id IS NOT NULL"),
                {"ids": sorted(set(now.values()))},
            ).all()
        )
        if not merged:
            break
        now = {was: int(merged.get(d, d)) for was, d in now.items()}
    return now


def make_way(db: Session, job: ImportJob, kinds: Mapping[int, str], keys: Mapping[str, Mapping[str, tuple[int, int]]]) -> None:
    """Before a load writes its rows. ``keys``: table -> source key -> (distributor, line that writes it).

    Files of different kinds can hold the very same key, such as a sale without an invoice number in
    both. They must not overwrite each other: a stored row of another kind is moved aside first, and
    ``settle`` decides which of the two counts. A kept row of this kind comes back, so that the load
    replaces its figures as it does for any stored row.
    """
    for table, lines in keys.items():
        wanted = sorted(lines)
        for start in range(0, len(wanted), 5000):
            chunk = {"keys": wanted[start : start + 5000]}
            stored = db.execute(
                text(f"SELECT id, source_key, {_JOB[table]} FROM {table} WHERE source_key = ANY(:keys)"), chunk
            ).all()
            kept = db.execute(
                text(
                    f"SELECT a.id, a.source_key, a.previous_import_job_id FROM fact_distributor_line_superseded a "
                    f"WHERE a.fact_table = '{table}' AND a.source_key = ANY(:keys) AND {_ASIDE}"
                ),
                chunk,
            ).all()
            others = {int(r[2]) for r in (*stored, *kept) if r[2] is not None and int(r[2]) != int(job.id)}
            if not others and not kept:
                continue
            ranks = ranks_of_jobs(db, others)

            def _other_kind(row: Any) -> bool:
                dist = lines[row[1]][0]
                rank = ranks.get((int(row[2] or 0), dist))
                return rank is not None and dist in kinds and rank != RANK[kinds[dist]]

            aside = [(int(r[0]), lines[r[1]][1], RANK[kinds[lines[r[1]][0]]]) for r in stored if _other_kind(r)]
            if aside:
                ids, by_line, by_rank = (list(v) for v in zip(*aside))
                db.execute(
                    text(
                        "WITH hit AS (SELECT u.id, CAST(:job AS int) AS by_job, u.by_line, u.by_rank FROM "
                        "unnest(CAST(:ids AS int[]), CAST(:by_line AS int[]), CAST(:by_rank AS int[])) AS u(id, by_line, by_rank)), "
                        + _aside_of_hit(table)
                    ),
                    {"job": int(job.id), "ids": ids, "by_line": by_line, "by_rank": by_rank, "tenant": _tenant(job)},
                )
            _bring_back(db, [int(r[0]) for r in kept if not _other_kind(r)])


def bring_back_all(db: Session, distributor_ids: Iterable[int]) -> int:
    """Every kept row of these distributors comes back. The caller settles again afterwards."""
    ids = {i for d in distributor_ids for i in _same_distributor(db, d)}
    if not ids:
        return 0
    return _bring_back(
        db,
        [
            int(i)
            for i in db.scalars(
                text(f"SELECT a.id FROM fact_distributor_line_superseded a WHERE a.distributor_id = ANY(:d) AND {_ASIDE}"),
                {"d": sorted(ids)},
            )
        ],
    )


def bring_back_for_delete(db: Session, job_ids: Iterable[int]) -> None:
    """Before jobs are deleted: kept rows the delete has to work on are put back, and it goes on as if
    there were no rule. Those are rows a deleted job loaded, and rows whose replaced figures it holds.
    Rows that gave way to a deleted job come back when the caller settles."""
    _bring_back(
        db,
        [
            int(i)
            for i in db.scalars(
                text(
                    f"""
                    SELECT a.id FROM fact_distributor_line_superseded a
                    WHERE {_ASIDE} AND (a.previous_import_job_id = ANY(:d) OR EXISTS (
                        SELECT 1 FROM fact_distributor_line_superseded o
                        WHERE o.fact_table = a.fact_table AND o.source_key = a.source_key AND NOT jsonb_exists(o.figures, 'reason')
                          AND (o.previous_import_job_id = ANY(:d) OR o.superseded_by_import_job_id = ANY(:d))))
                    """
                ),
                {"d": sorted({int(j) for j in job_ids})},
            )
        ],
    )


def settle(
    db: Session,
    distributor_ids: Iterable[int],
    *,
    tenant_id: str,
    including: int | None = None,
    without: Iterable[int] = (),
) -> set[int]:
    """Make the stored rows follow the rule. Returns the distributors for which a row moved."""
    moved: set[int] = set()
    without = list(without)
    for dist in sorted({int(d) for d in distributor_ids}):
        plan = _plan(db, dist, tenant_id=tenant_id, including=including, without=without)
        back = [int(i) for i in db.scalars(text(f"WITH {_COVER} {_COUNTS_AGAIN}"), plan.args)]
        n = _bring_back(db, back)
        if plan.covers:
            for table in TABLES:
                move = f"WITH {_COVER}, hit AS ({_gives_way(table)}), {_aside_of_hit(table)}"
                n += int(db.execute(text(move), plan.args).rowcount or 0)
            # A row whose key was held by a row that gave way just now.
            n += _bring_back(db, back)
        if n:
            moved.add(dist)
    return moved


def _aside_of_hit(table: str) -> str:
    """Move the rows named by ``hit`` (id, by_job, by_line, by_rank) out of the fact table, whole."""
    units = _UNITS[table]
    return f"""
        gone AS (
            DELETE FROM {table} f USING hit WHERE f.id = hit.id
            RETURNING f.*, to_jsonb(f) AS row_json, hit.by_job, hit.by_line, hit.by_rank
        )
        INSERT INTO fact_distributor_line_superseded (
            tenant_id, fact_table, fact_id, source_key, distributor_id, customer_id, product_id, transaction_date,
            invoice_no, previous_staging_line_id, previous_import_job_id, superseded_by_staging_line_id,
            superseded_by_import_job_id, figures, row_json
        )
        SELECT :tenant, '{table}', g.id, g.source_key, g.distributor_id, g.customer_id, g.product_id, g.transaction_date,
               g.invoice_no, g.staging_line_id, g.{_JOB[table]},
               -- One record per row and line: a figure this very line replaced earlier keeps its own record.
               CASE WHEN EXISTS (
                   SELECT 1 FROM fact_distributor_line_superseded x
                   WHERE x.fact_table = '{table}' AND x.source_key = g.source_key
                     AND coalesce(x.previous_staging_line_id, 0) = coalesce(g.staging_line_id, 0)
                     AND x.superseded_by_staging_line_id = g.by_line
               ) THEN -g.by_line ELSE g.by_line END,
               g.by_job,
               jsonb_build_object('reason', CASE g.by_rank WHEN 1 THEN '{_REASON[1]}' ELSE '{_REASON[2]}' END,
                                  '{units}', jsonb_build_object('old', g.{units}, 'new', NULL)),
               g.row_json
        FROM gone g
    """


# ---------------------------------------------------------------------- what a person sees


def _names(db: Session, ids: Iterable[int]) -> dict[int, str]:
    return {
        int(i): n
        for i, n in db.execute(text("SELECT id, name FROM dim_distributor WHERE id = ANY(:ids)"), {"ids": sorted(set(ids))}).all()
    }


def _moved_by_file(db: Session, job_id: int, *, mine: str, other: str) -> dict[int, list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for dist, job, name, reason, rows, units, back in db.execute(
        text(
            f"""
            SELECT a.distributor_id, a.{other}, j.file_name, min(a.figures ->> 'reason'), count(*),
                   coalesce(sum(CAST(a.row_json ->> 'units' AS numeric)) FILTER (WHERE a.fact_table = '{SELLOUT}'), 0),
                   coalesce(sum(CAST(a.row_json ->> 'return_quantity' AS numeric)) FILTER (WHERE a.fact_table = '{RETURNS}'), 0)
            FROM fact_distributor_line_superseded a LEFT JOIN import_job j ON j.id = a.{other}
            WHERE a.{mine} = :job AND {_ASIDE}
            GROUP BY 1, 2, 3 ORDER BY 1, 2
            """
        ),
        {"job": int(job_id)},
    ).all():
        out[int(dist)].append(
            {"job_id": int(job), "file_name": name, "reason": reason, "rows": int(rows), "units": float(units), "return_units": float(back)}
        )
    return out


def job_file_kinds(db: Session, job: ImportJob) -> dict[str, Any]:
    """Each distributor with sales in the job: its kind, what the content suggests, its days and products,
    what stopped counting for which file, and what still waits for a customer."""
    found = distributors_in_file(db, job)
    kept = (job.staged_metadata or {}).get(META_KEY) if isinstance(job.staged_metadata, dict) else None
    kinds = kinds_of(db, job)
    gave = _moved_by_file(db, int(job.id), mine="previous_import_job_id", other="superseded_by_import_job_id")
    took = _moved_by_file(db, int(job.id), mine="superseded_by_import_job_id", other="previous_import_job_id")
    names = _names(db, found)
    loaded = is_stored(job)
    two_kinds = _with_files_of_two_kinds(db, job)
    return {
        "job_id": int(job.id),
        "loaded": loaded,
        "kinds": [{"value": k, "label": label} for k, label in KIND_LABELS.items()],
        "distributors": [
            {
                "distributor_id": d,
                "distributor_name": names.get(d),
                "kind": kinds.get(d) or (None if loaded else f.suggested),
                "suggested": f.suggested,
                "chosen_by": ((kept or {}).get(str(d)) or {}).get("set_by"),
                "rows": f.rows,
                "units": f.units,
                "return_units": f.return_units,
                "products": f.products,
                "first_date": f.first.isoformat(),
                "last_date": f.last.isoformat(),
                "open_customer_rows": f.open_customer_rows,
                "open_customer_units": f.open_customer_units,
                "files_of_two_kinds": d in two_kinds,
                "gave_way_to": gave.get(d, []),
                "took_over_from": took.get(d, []),
            }
            for d, f in sorted(found.items(), key=lambda kv: (names.get(kv[0]) or "", kv[0]))
        ],
    }


def _with_files_of_two_kinds(db: Session, job: ImportJob) -> set[int]:
    """Distributors of which this upload holds one file with invoice numbers and one without. They share one
    kind, so a sale that is in both would count twice; the files have to be loaded apart."""
    rows = db.execute(
        text(
            f"""
            SELECT l.resolved_distributor_id, l.raw_row_payload ->> '{SOURCE_FILE_KEY}', 2 * count({_INVOICE}) >= count(*)
            FROM import_distributor_si_staging_line l JOIN import_job j ON j.id = l.import_job_id
            WHERE l.import_job_id = :job AND {_SALE_LINE} GROUP BY 1, 2
            """
        ),
        {"job": int(job.id), "reporting_tz": reporting_timezone(_tenant(job))},
    ).all()
    seen: dict[int, set[bool]] = defaultdict(set)
    for dist, _file, with_invoices in rows:
        seen[int(dist)].add(bool(with_invoices))
    return {d for d, kinds in seen.items() if len(kinds) > 1}


def _wanted(db: Session, job: ImportJob, found: Mapping[int, DistributorInFile], kinds: Mapping[int, str]) -> dict[int, str]:
    """The kinds the job would have: the given ones, else the kept ones, else (not loaded yet) the suggested ones."""
    for dist, kind in kinds.items():
        if kind not in RANK:
            raise FileKindError("This file kind is not known.")
        if int(dist) not in found:
            raise FileKindError("This distributor has no sales in the file.")
    kept = kinds_of(db, job)
    suggested = {} if is_stored(job) else {d: f.suggested for d, f in found.items()}
    return {**suggested, **{d: k for d, k in kept.items() if d in found}, **{int(d): k for d, k in kinds.items()}}


def preview_kinds(db: Session, job: ImportJob, kinds: Mapping[int, str]) -> list[dict[str, Any]]:
    """What changes when the job has these kinds, per distributor. Reads only.

    For a job that is not loaded yet this is what loading it will do: the stored rows of other files that
    stop counting, and its own rows that will not count.
    """
    found = distributors_in_file(db, job)
    wanted = _wanted(db, job, found, kinds)
    tenant = _tenant(job)
    names = _names(db, found)
    out = []
    for dist in sorted(found, key=lambda d: (names.get(d) or "", d)):
        plan = _plan(db, dist, tenant_id=tenant, kinds={int(job.id): wanted}, including=int(job.id))
        row: dict[str, Any] = {
            "distributor_id": dist, "distributor_name": names.get(dist), "kind": wanted.get(dist),
            "rows_stop": 0, "units_stop": 0.0, "return_units_stop": 0.0,
            "rows_back": 0, "units_back": 0.0, "return_units_back": 0.0,
            "own_rows_not_counted": 0, "own_units_not_counted": 0.0, "own_return_units_not_counted": 0.0,
            "files": [],
        }
        by_file: dict[tuple[int, int], list[float]] = defaultdict(lambda: [0, 0.0, 0.0])
        for n, table in enumerate(TABLES):
            if not plan.covers:
                break
            for from_job, by_job, rows, units in db.execute(
                text(
                    f"WITH {_COVER}, hit AS ({_gives_way(table)}) SELECT f.{_JOB[table]}, hit.by_job, count(*), sum(f.{_UNITS[table]}) "
                    f"FROM hit JOIN {table} f ON f.id = hit.id GROUP BY 1, 2"
                ),
                plan.args,
            ).all():
                entry = by_file[(int(from_job), int(by_job))]
                entry[0] += int(rows)
                entry[1 + n] += float(units)
                row["rows_stop"] += int(rows)
                row[("units_stop", "return_units_stop")[n]] += float(units)
        # A kept row that only changes the file it gives way to neither stops nor starts counting.
        for table, rows, units in db.execute(
            text(
                f"""
                WITH {_COVER}
                SELECT a.fact_table, count(*), sum(CAST(a.row_json ->> CASE a.fact_table WHEN '{SELLOUT}' THEN 'units' ELSE 'return_quantity' END AS numeric))
                FROM fact_distributor_line_superseded a LEFT JOIN kind k ON k.job = a.previous_import_job_id
                WHERE a.tenant_id = :tenant AND a.distributor_id = ANY(:dists) AND {_ASIDE}
                  AND NOT EXISTS (SELECT 1 FROM cover c WHERE c.product_id = a.product_id
                                  AND a.transaction_date BETWEEN c.first AND c.last AND c.rank < k.rank)
                GROUP BY 1
                """
            ),
            plan.args,
        ).all():
            row["rows_back"] += int(rows)
            row["units_back" if table == SELLOUT else "return_units_back"] += float(units)
        if not is_stored(job) and plan.covers:
            rows, units, back = db.execute(
                text(
                    f"""
                    WITH {_COVER}
                    SELECT count(*), coalesce(sum(l.quantity_sold) FILTER (WHERE l.quantity_sold > 0), 0),
                           coalesce(-sum(l.quantity_sold) FILTER (WHERE l.quantity_sold < 0), 0)
                    FROM import_distributor_si_staging_line l JOIN import_job j ON j.id = l.import_job_id
                    WHERE l.import_job_id = :job AND l.resolved_distributor_id = ANY(:dists) AND {_SALE_LINE}
                      AND l.resolved_customer_id IS NOT NULL
                      AND EXISTS (SELECT 1 FROM cover c JOIN kind k ON k.job = l.import_job_id
                                  WHERE c.product_id = l.resolved_product_id AND c.rank < k.rank
                                    AND l.transaction_date BETWEEN c.first AND c.last)
                    """
                ),
                {**plan.args, "job": int(job.id), "reporting_tz": reporting_timezone(tenant)},
            ).one()
            row["own_rows_not_counted"], row["own_units_not_counted"], row["own_return_units_not_counted"] = int(rows), float(units), float(back)
        file_names = dict(
            db.execute(text("SELECT id, file_name FROM import_job WHERE id = ANY(:ids)"), {"ids": sorted({j for k in by_file for j in k})}).all()
        )
        row["files"] = [
            {"from_job_id": a, "from_file": file_names.get(a), "to_job_id": b, "to_file": file_names.get(b),
             "rows": int(n), "units": u, "return_units": r}
            for (a, b), (n, u, r) in sorted(by_file.items())
        ]
        out.append(row)
    return out


def set_kinds(db: Session, job: ImportJob, kinds: Mapping[int, str], *, user: str | None) -> set[int]:
    """Keep the kinds a person chose. On a loaded job the stored rows follow at once.

    Returns the distributors whose figures changed; the caller commits and has what is derived from them
    worked out again.
    """
    found = distributors_in_file(db, job)
    _wanted(db, job, found, kinds)
    if not is_stored(job):
        _keep_kinds(job, {int(d): k for d, k in kinds.items()}, by=user or "user")
        db.add(job)
        db.flush()
        return set()
    lock_distributors(db, kinds)
    db.refresh(job)
    _keep_kinds(job, {int(d): k for d, k in kinds.items()}, by=user or "user")
    db.add(job)
    db.flush()
    return settle(db, kinds, tenant_id=_tenant(job))


__all__ = [
    "COMBINED", "KIND_LABELS", "META_KEY", "NO_CUSTOMER_NAMES", "OPEN_CUSTOMER_SQL", "OWN", "FileKindError", "is_stored", "kinds_of",
    "bring_back_all", "bring_back_for_delete", "distributors_in_file", "job_file_kinds", "keep_suggested_kinds",
    "lock_distributors", "make_way", "open_customer_rows", "preview_kinds", "ranks_of_jobs", "set_kinds", "settle", "stored_kinds",
]
