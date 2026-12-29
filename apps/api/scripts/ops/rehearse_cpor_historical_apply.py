"""Rehearse the apply of one historical CPOR job on cip_test, twice, and report what it would do.

  python scripts/ops/rehearse_cpor_historical_apply.py --job 1714 --out <folder>

Live (``cip``) is only read, in READ ONLY transactions. The job's staged rows, the cases they touch
and the masters they need are copied into cip_test inside ONE transaction that is always rolled
back, so nothing stays there. Writes ``rehearsal.json`` and ``case_changes.csv`` to ``--out``.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

API_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(API_DIR))

STAGING = "import_cpor_historical_staging_line"
SURROGATE = "import_cpor_historical_token_surrogate"
CASE_FIELDS = ("status", "window_start", "window_end", "roe_snapshot")
TOTALS = ("estimate_qty", "result_qty", "ttl_support", "ttl_support_usd", "ttl_result", "ttl_result_usd")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--job", type=int, required=True)
    p.add_argument("--out", required=True)
    p.add_argument(
        "--stand-in",
        action="store_true",
        help="give every name that is not matched yet its own stand-in master, to test the rest of the file",
    )
    args = p.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    os.chdir(API_DIR)  # the tenant settings folder is relative to it, as for the live app

    from app.core.config import get_settings
    from app.db.sync_url import sqlalchemy_sync_engine_url
    from scripts.db_on import _swap_db
    from sqlalchemy import MetaData, Table, create_engine, insert, inspect, select, text

    live = create_engine(sqlalchemy_sync_engine_url(_swap_db(get_settings().database_url_sync, "cip")))
    for key in ("DATABASE_URL", "DATABASE_URL_SYNC"):
        os.environ[key] = _swap_db(getattr(get_settings(), key.lower()), "cip_test")
    get_settings.cache_clear()

    from app.db.session_sync import SessionLocal
    from app.models.cpor_historical import ImportCporHistoricalStagingLine
    from app.models.ingestion import ImportJob
    from app.services.cpor.historical_import import apply_sync
    from app.services.cpor.historical_import.case_state import check_cases
    from sqlalchemy.orm import Session

    started = time.time()
    report: dict[str, Any] = {"job": args.job}
    lc = live.connect()
    lc.execute(text("SET TRANSACTION READ ONLY"))
    root = SessionLocal()
    tc = root.connection()
    names = [c.scalar(text("select current_database()")) for c in (lc, tc)]
    print("read only:", names[0], "| rehearsal, rolled back:", names[1])
    if names != ["cip", "cip_test"]:
        print("ABORT: wrong database", file=sys.stderr)
        return 2

    tables: dict[str, Table] = {}

    def table(name: str) -> Table:
        if name not in tables:
            tables[name] = Table(name, MetaData(), autoload_with=tc, resolve_fks=False)
        return tables[name]

    def rows(sql: str, **params: Any) -> list[dict[str, Any]]:
        return [dict(r._mapping) for r in lc.execute(text(sql), params)]

    def add(name: str, data: list[dict[str, Any]]) -> None:
        for i in range(0, len(data), 500):
            tc.execute(insert(table(name)), data[i : i + 500])

    try:
        # What the new checks hold on live today. Nothing is written.
        with Session(bind=lc) as db:
            job = db.get(ImportJob, args.job)
            staged_live = list(
                db.scalars(
                    select(ImportCporHistoricalStagingLine).where(
                        ImportCporHistoricalStagingLine.import_job_id == args.job
                    )
                )
            )
            live_held = {c: k.blockers for c, k in check_cases(db, job, staged_live).items() if k.blockers}
            job_meta, live_count = job.staged_metadata, len(staged_live)
            db.expunge_all()

        # --- copy into the transaction ---
        staged = rows(f"select * from {STAGING} where import_job_id = :j order by id", j=args.job)
        codes = sorted({r["case_code"] for r in staged})
        cases = rows("select * from cpor_case where case_code = any(:c) order by id", c=codes)
        case_ids = [c["id"] for c in cases]
        lines = rows("select * from cpor_case_line where case_id = any(:i) order by id", i=case_ids)
        events = rows("select * from cpor_case_event where case_id = any(:i) order by id", i=case_ids)
        need = {
            "dim_customer": {r["resolved_customer_id"] for r in staged}
            | {c["customer_id"] for c in cases}
            | {x.get("customer_id") for x in lines},
            "dim_distributor": {r["resolved_distributor_id"] for r in staged} | {x["distributor_id"] for x in lines},
            "dim_product": {r["resolved_product_id"] for r in staged} | {x["product_id"] for x in lines},
        }
        for name, ids in need.items():
            t = table(name)
            have = set(tc.scalars(select(t.c.id)))
            missing = sorted(i for i in ids if i is not None and i not in have)
            data = rows(f"select * from {name} where id = any(:i)", i=missing)
            fks = {c for fk in inspect(tc).get_foreign_keys(name) for c in fk["constrained_columns"]}
            unique = {
                c
                for u in inspect(tc).get_indexes(name) + inspect(tc).get_unique_constraints(name)
                if u.get("unique", True)
                for c in u["column_names"]
                if c and str(t.c[c].type).startswith(("VARCHAR", "TEXT")) and c != "tenant_id"
            }
            for row in data:
                for c in fks - {"tenant_id"}:
                    if t.c[c].nullable:
                        row[c] = None
                for c in unique:
                    if row[c] and tc.scalar(select(t.c.id).where(t.c[c] == row[c]).limit(1)):
                        row[c] = f"{row[c]}~{row['id']}"
            add(name, data)
            print(f"  {name}: {len(data)} copied")

        if args.stand_in:
            for entity, token in (("customer", "customer_token"), ("distributor", "distributor_token"), ("product", "sales_model_token")):
                t, field = table(f"dim_{entity}"), f"resolved_{entity}_id"
                if entity == "product":  # cip_test has too few: borrow more from live
                    have = set(tc.scalars(select(t.c.id)))
                    extra = rows("select * from dim_product where not (id = any(:h)) order by id limit 1500", h=list(have))
                    for row in extra:
                        row.update({c: None for c in ("ean", "upc") if c in row}, sku=f"stand-in-{row['id']}")
                    add("dim_product", extra)
                used = {r[field] for r in staged}
                free = iter([i for i in tc.scalars(select(t.c.id).order_by(t.c.id)) if i not in used])
                given: dict[str, int] = {}
                for r in staged:
                    name = (r[token] or "").strip().upper()
                    if name and r[field] is None:
                        r[field] = given.setdefault(name, 0) or given.update({name: next(free)}) or given[name]
                print(f"  {len(given)} stand-in {entity} masters")
                if entity == "product":
                    stand_ins = given

        # The same workbook was tested here before: move those keys aside inside the transaction.
        tc.execute(
            text(f"update {STAGING} set source_key = 'rehearsal-' || id where source_key = any(:k)"),
            {"k": [r["source_key"] for r in staged]},
        )
        tc.execute(text("update cpor_case set case_code = 'rehearsal-' || id where case_code = any(:c)"), {"c": codes})
        source_id = tc.scalar(
            text(
                "select s.id from source_definition s join import_template t on t.id = s.import_template_id "
                "where t.slug = 'cpor_historical_cases' order by s.id limit 1"
            )
        )
        session = lambda: Session(bind=tc, join_transaction_mode="create_savepoint")  # noqa: E731
        with session() as db:
            copy = ImportJob(
                source_id=source_id,
                tenant_id="default",
                template_slug="cpor_historical_cases",
                stage="validated",
                status="completed",
                file_name="rehearsal.xlsx",
                staged_metadata=job_meta,
            )
            db.add(copy)
            db.commit()
            job_id = int(copy.id)
        for r in staged:
            r.pop("id")
            r["import_job_id"] = job_id
        add(STAGING, staged)
        surrogates = rows(f"select entity, token from {SURROGATE} where import_job_id = :j", j=args.job)
        add(SURROGATE, [{**s, "import_job_id": job_id} for s in surrogates])
        audits = rows("select * from steward_audit_event where import_job_id = :j and importer = 'cpor'", j=args.job)
        for a in audits:
            a.pop("id")
            a.update(import_job_id=job_id, actor_user_id=None)
        add("steward_audit_event", audits)
        if args.stand_in:  # what the Resolve screen records when a person maps a product
            spelled = {(r["sales_model_token"] or "").strip() for r in staged}
            add(
                "steward_audit_event",
                [
                    {
                        "tenant_id": "default", "actor": "rehearsal", "action": "map", "importer": "cpor",
                        "entity_type": "product", "entity_token": name, "import_job_id": job_id,
                        "target_dim": "product", "target_id": stand_ins[name.upper()],
                    }
                    for name in sorted(spelled)
                    if name.upper() in stand_ins
                ],
            )

        new_case: dict[int, int] = {}
        for c in cases:
            old = c.pop("id")
            c["superseded_by_case_id"] = None
            new_case[old] = tc.scalar(insert(table("cpor_case")).values(c).returning(table("cpor_case").c.id))
        live_line: dict[int, int] = {}
        for x in lines:
            old = x.pop("id")
            x["case_id"] = new_case[x["case_id"]]
            live_line[tc.scalar(insert(table("cpor_case_line")).values(x).returning(table("cpor_case_line").c.id))] = old
        for e in events:
            e.pop("id")
            e["case_id"] = new_case[e["case_id"]]
        add("cpor_case_event", events)
        print(f"  {len(staged)} rows, {len(cases)} cases, {len(lines)} lines, {len(events)} events copied")

        def snapshot(name: str, key: str) -> dict[Any, dict[str, Any]]:
            t = table(name)
            cond = t.c.case_code.in_(codes) if name == "cpor_case" else t.c.case_id.in_(
                select(table("cpor_case").c.id).where(table("cpor_case").c.case_code.in_(codes))
            )
            return {r[key]: dict(r) for r in tc.execute(select(t).where(cond)).mappings()}

        before, before_lines = snapshot("cpor_case", "case_code"), snapshot("cpor_case_line", "id")

        # --- apply twice ---
        apply_sync.SessionLocal = session
        runs = []
        for n in (1, 2):
            t0 = time.time()
            result = apply_sync.run_cpor_historical_apply_sync(job_id, actor="rehearsal")
            runs.append(result)
            print(
                f"run {n} ({time.time() - t0:.0f}s): applied {result['applied_cases']}, held {result['blocked_cases']},"
                f" {result['outcomes']}\n   held by reason {result['held_by_reason']}"
            )
            if n == 1:
                after, after_lines = snapshot("cpor_case", "case_code"), snapshot("cpor_case_line", "id")
                n_events = tc.scalar(select(text("count(*)")).select_from(table("cpor_case_event")))
        again, again_lines = snapshot("cpor_case", "case_code"), snapshot("cpor_case_line", "id")
        same = (
            again == after
            and again_lines == after_lines
            and n_events == tc.scalar(select(text("count(*)")).select_from(table("cpor_case_event")))
        )
        print("second run left every case, line and event exactly as they were:", same)

        # --- totals, counted from the two tables and not from the apply's own report ---
        held = runs[0]["blocked_detail"]
        applied = {c for c in {r["case_code"].strip() for r in staged if not r["skip_apply"]} if c not in held}
        surplus = {i for ids in runs[0]["lines_not_in_file"].values() for i in ids}
        ids_applied = {after[c]["id"] for c in applied}
        totals = {}
        for f in TOTALS:
            file_total = sum((r[f] or Decimal(0) for r in staged if r["case_code"].strip() in applied and not r["skip_apply"]), Decimal(0))
            loaded = sum((x[f] or Decimal(0) for i, x in after_lines.items() if x["case_id"] in ids_applied and i not in surplus and not x["voided_at"]), Decimal(0))
            totals[f] = {"file": float(file_total), "loaded": float(loaded), "difference": float(loaded - file_total)}
            print(f"  {f:16} file {file_total:>18,.4f}  loaded {loaded:>18,.4f}  difference {loaded - file_total}")

        # Every figure of every line, to compare two rehearsals: ids and times differ, nothing else may.
        code_of = {v["id"]: c for c, v in after.items()}
        skip = {"id", "case_id", "created_at", "updated_at"}
        figures = sorted(
            json.dumps([code_of[x["case_id"]], {k: plain(v) for k, v in x.items() if k not in skip}], sort_keys=True)
            for x in after_lines.values()
        )
        lines_digest = hashlib.sha256("\n".join(figures).encode()).hexdigest()
        statuses = {c: v["status"] for c, v in sorted(after.items())}
        print(f"{len(figures)} lines after the apply, digest {lines_digest[:16]}")

        # --- can the event put every changed case back? ---
        ev = table("cpor_case_event")
        bad = 0
        for e in tc.execute(select(ev).where(ev.c.actor == "rehearsal")).mappings():
            saved = e["payload_json"]["before"]
            if saved["case"] is None:
                continue
            code = next(c for c, v in after.items() if v["id"] == e["case_id"])
            bad += any(plain(before[code][k]) != plain(v) for k, v in saved["case"].items())
            touched = {x["id"]: x for x in saved["lines"]}
            for i, x in before_lines.items():
                if x["case_id"] != e["case_id"]:
                    continue
                then = touched.get(i) or {k: after_lines[i][k] for k in ("srp", "window_start", "window_end", "estimate_qty")}
                bad += any(plain(x[k]) != plain(v) for k, v in then.items() if k != "id")
        print("saved old values that do not match the original:", bad)

        changes = []
        for code, old in sorted(before.items()):
            new = after[code]
            diff = [f for f in CASE_FIELDS if plain(old[f]) != plain(new[f])]
            if diff:
                changes.append({"case_code": code, "changed": " ".join(diff), **{f"{f}_{w}": plain(v[f]) for f in CASE_FIELDS for w, v in (("before", old), ("after", new))}})
        with (out / "case_changes.csv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=["case_code", "changed", *(f"{f}_{x}" for f in CASE_FIELDS for x in ("before", "after"))])
            w.writeheader()
            w.writerows(changes)
        print("existing cases whose status, dates or rate change:", len(changes), dict(Counter(f for c in changes for f in c["changed"].split())))
        print("cases to review:", len(runs[0]["review"]), "| new cases by status:", dict(Counter(after[c]["status"] for c in applied if c not in before)))
        print("lines not in the file (live ids):", {c: [live_line.get(i, i) for i in ids] for c, ids in runs[0]["lines_not_in_file"].items()})

        test_held = {c: r for c, r in held.items()}
        differ = sorted(c for c in set(live_held) | set(test_held) if live_held.get(c) != test_held.get(c))
        print(f"held on live by the same checks: {len(live_held)}; held here but not there, or for another reason: {len(differ)} {differ[:10]}")
        # --- the cases the last live apply held ---
        was_held = set(((job_meta.get("cpor_historical") or {}).get("apply") or {}).get("blocked_detail") or {})
        now = {c for c in applied if c in was_held}
        ids_now = {after[c]["id"]: c for c in now}
        by_case = Counter(ids_now[x["case_id"]] for x in after_lines.values() if x["case_id"] in ids_now)
        customers = {i: {x["customer_id"] for x in after_lines.values() if x["case_id"] == i} for i in ids_now}
        held_before = {
            "were_held": len(was_held),
            "load_now": len(now),
            "still_held": {c: held[c] for c in sorted(was_held) if c in held},
            "lines": sum(by_case.values()),
            "separate_lines": sum(1 for x in after_lines.values() if x["case_id"] in ids_now and x["split_no"]),
            "cases_with_several_customers": sum(len(v) > 1 for v in customers.values()),
            "cases_by_status": dict(Counter(after[c]["status"] for c in now)),
            "totals": {
                f: {
                    "file": float(sum((r[f] or Decimal(0) for r in staged if r["case_code"].strip() in now and not r["skip_apply"]), Decimal(0))),
                    "loaded": float(sum((x[f] or Decimal(0) for x in after_lines.values() if x["case_id"] in ids_now), Decimal(0))),
                }
                for f in TOTALS
            },
        }
        print("cases held by the last live apply:", json.dumps(held_before, indent=1))
        old_lines = {i: x for i, x in before_lines.items() if x["case_id"] not in ids_now}
        moved = [live_line[i] for i, x in old_lines.items() if any(plain(x[k]) != plain(after_lines[i][k]) for k in x if k != "updated_at")]
        print("lines of the cases loaded before that this apply changes (live ids):", moved)
        report.update(
            held_before=held_before,
            loaded_lines_changed=moved,
            rows=live_count, runs=runs, second_run_identical=same, totals=totals, unrestorable=bad,
            lines_digest=lines_digest, statuses=statuses,
            changes=changes, live_held=live_held, held_difference=differ,
        )
        (out / "rehearsal.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
        return 0 if same and not bad and all(v["difference"] == 0 for v in totals.values()) else 1
    finally:
        root.rollback()
        root.close()
        lc.rollback()
        lc.close()
        print(f"rolled back. {time.time() - started:.0f}s")



def plain(value: Any) -> str:
    if isinstance(value, (Decimal, float, int)) and not isinstance(value, bool):
        return f"{Decimal(str(value)).normalize():f}"
    return json.dumps(value, sort_keys=True, default=str).strip('"')


if __name__ == "__main__":
    raise SystemExit(main())
