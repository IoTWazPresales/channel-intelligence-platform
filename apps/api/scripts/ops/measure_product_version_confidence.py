"""Measure how often the product version chosen from history is right (BACKLOG-307). Read only.

  python scripts/ops/measure_product_version_confidence.py --out <folder>

Takes sell-through rows whose barcode proves the product and whose model name several products
share, hides them, and asks ``product_version_evidence.decide_version`` for the version. Names are
split into two halves: cut-offs are chosen on one and reported on the other, so rows of one name
never sit in both. Two settings are measured:

- ``row hidden``: everything the customer reported for that period is left out, not only the row.
- ``customer hidden``: the customer reports nothing at all, like most customers of a CPOR file.
  This is what the distributor sources are worth on their own.

``distributor rows`` repeats the second setting on distributor sales that carry a part number: more
customers, but a distributor's part number is weaker proof than a barcode.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

API_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(API_DIR))

TARGET = 0.98
MIN_CASES, MIN_NAMES = 100, 10  # fewer than this proves nothing about 98%


def half(name: str) -> str:
    return "tune" if hashlib.sha256(name.encode()).digest()[0] % 2 == 0 else "report"


class Tally:
    def __init__(self) -> None:
        self.n = self.right = 0
        self.names: set = set()
        self.pairs: dict[tuple, bool] = {}
        self.wrong: Counter = Counter()

    def add(self, name: str, customer: int, right: bool) -> None:
        self.n += 1
        self.right += right
        self.names.add(name)
        key = (name, customer)
        self.pairs[key] = self.pairs.get(key, True) and right
        if not right:
            self.wrong[name] += 1

    def json(self) -> dict:
        return {
            "cases": self.n,
            "right": self.right,
            "accuracy": round(self.right / self.n, 4) if self.n else None,
            "names": len(self.names),
            "name_customer_pairs": len(self.pairs),
            "pairs_always_right": sum(self.pairs.values()),
            "wrong_names": self.wrong.most_common(5),
        }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True)
    p.add_argument("--tenant", default="default")
    args = p.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    os.chdir(API_DIR)

    from app.core.config import get_settings
    from app.db.sync_url import sqlalchemy_sync_engine_url
    from app.services.cpor.historical_import.resolve import _product_exact_ids
    from app.services.imports import product_version_evidence as pv
    from app.services.imports.product_resolution_index_cache import get_product_resolution_index
    from scripts.db_on import _swap_db
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    started = time.time()
    engine = create_engine(
        sqlalchemy_sync_engine_url(_swap_db(get_settings().database_url_sync, "cip")),
        connect_args={"options": "-c default_transaction_read_only=on"},
    )
    with Session(engine) as db:
        name, ro = db.execute(text("select current_database(), current_setting('transaction_read_only')")).one()
        print("database:", name, "| read only:", ro)
        if (name, ro) != ("cip", "on"):
            return 2
        index = get_product_resolution_index(db, tenant_id=args.tenant)
        own = {i: (r.sales_model_name or "").strip() for i, r in index.products_by_id.items()}
        versions = {}
        for n in set(own.values()) - {""}:
            ids, _ = _product_exact_ids(index, n)
            if len(ids) > 1:
                versions[n] = ids
        pids = {i for ids in versions.values() for i in ids}
        ev = pv.load_version_evidence(
            db, tenant_id=args.tenant, product_ids=pids, names_product=pv.exact_namer(index)
        )
        barcode = set(
            db.execute(
                text(
                    "select s.customer_id, s.product_id, s.period_start_date from fact_customer_sellthrough s"
                    " join import_customer_sellthrough_staging_line l on l.fact_sellthrough_row_id = s.id"
                    " where s.product_id = any(:p) and s.units_sold > 0 and s.tenant_id = :t group by s.id"
                    " having bool_and(coalesce(l.product_match_tier, '') in ('ean','upc','ean_upc','barcode_override'))"
                ),
                {"p": list(pids), "t": args.tenant},
            ).tuples()
        )
        sold_by = defaultdict(Counter)
        for c, d, u in db.execute(
            text(
                "select customer_id, distributor_id, sum(units) from fact_sales_sellout"
                " where units > 0 and distributor_id is not null and tenant_id = :t group by 1, 2"
            ),
            {"t": args.tenant},
        ):
            sold_by[c][d] += float(u)
    print(f"read in {time.time() - started:.0f}s")

    main_dist = {c: v.most_common(1)[0][0] for c, v in sold_by.items()}
    cases = {}  # (customer, name, period, version) once, however many sites reported it
    for (c, i), records in ev.customer_sold.items():
        for r in records:
            if r.units > 0 and (c, i, r.start) in barcode and own[i] in versions:
                cases[c, own[i], r.start, r.end, i] = True
    dist_cases = {}
    for (d, c, i), records in ev.distributor_sold.items():
        for r in records:
            if r.units > 0 and own[i] in versions:
                dist_cases[c, own[i], d, r.end, i] = True

    # What each setting leaves visible does not depend on the cut-offs.
    hidden = {c: pv.hide_customer(ev, c) for c in {k[0] for k in cases} | {k[0] for k in dist_cases}}

    def run(cut: pv.Cutoffs, which: str, only: str | None = None):
        rows = dist_cases if which == "distributor rows" else cases
        for key in rows:
            c, n = key[0], key[1]
            if only and half(n) != only:
                continue
            ids = versions[n]
            if which == "distributor rows":
                _, _, d, end, truth = key
                # The sale under test goes; what else this distributor sold this customer stays.
                e = replace(
                    hidden[c],
                    distributor_sold={
                        (d, c, i): [r for r in ev.distributor_sold.get((d, c, i), ()) if r.end != end] for i in ids
                    },
                )
            else:
                _, _, start, end, truth = key
                d = main_dist.get(c)
                e = pv.hide_period(ev, c, ids, start, end) if which == "row hidden" else hidden[c]
            start, end = pv.promotion_ending(end)
            yield n, c, truth, pv.decide_version(ids, pv.Scope(c, d, start, end), e, cut)

    everything = replace(pv.CUTOFFS, high_sources=pv.SOURCES)

    # 1. Cut-offs, on the tuning half. Prefer the most cases among settings that reach the target.
    grid = []
    for hl in (30, 60, 90):
        for share in (0.8, 0.9, 0.95):
            for units in (1.0, 3.0, 5.0):
                cut = replace(everything, half_life_days=hl, high_share=share, min_units=units)
                t = Tally()
                for n, c, truth, got in run(cut, "row hidden", "tune"):
                    if got.level == pv.HIGH and got.source == pv.CUSTOMER:
                        t.add(n, c, got.product_id == truth)
                grid.append({"half_life": hl, "share": share, "min_units": units, **t.json()})

    # 1b. How old may the newest record be? Hide everything the customer reported in the last N days.
    # The version may have changed since, so this is where a stale history would show.
    gaps = []
    for days in (30, 60, 90, 120, 180, 270, 360):
        for part in ("tune", "report"):
            t = Tally()
            for (c, n, _start, end, truth) in cases:
                if half(n) != part:
                    continue
                first_day, last_day = pv.promotion_ending(end)
                e = pv.hide_period(ev, c, versions[n], first_day - timedelta(days=days), date.max)
                cut = replace(everything, high_max_age_days=10_000, half_life_days=pv.CUTOFFS.half_life_days)
                got = pv.decide_version(versions[n], pv.Scope(c, main_dist.get(c), first_day, last_day), e, cut)
                if got.level == pv.HIGH and got.source == pv.CUSTOMER:
                    t.add(n, c, got.product_id == truth)
            gaps.append({"nothing_newer_than_days": days, "half": part, **t.json()})

    # 2. The chosen cut-offs on both halves, by source and level.
    table = []
    for which in ("row hidden", "customer hidden", "distributor rows"):
        for part in ("tune", "report"):
            tallies: dict[tuple[str, str], Tally] = defaultdict(Tally)
            seen = 0
            for n, c, truth, got in run(everything, which, part):
                seen += 1
                if got.product_id is not None:
                    tallies[got.source, got.level].add(n, c, got.product_id == truth)
            for (source, level), t in sorted(tallies.items()):
                table.append({"setting": which, "half": part, "source": source, "level": level, "of": seen, **t.json()})

    # 2b. The levels exactly as the import uses them.
    used = []
    for which in ("row hidden", "customer hidden", "distributor rows"):
        for part in ("tune", "report"):
            levels: dict[str, Tally] = defaultdict(Tally)
            for n, c, truth, got in run(pv.CUTOFFS, which, part):
                if got.level != pv.LOW:
                    levels[got.level].add(n, c, got.product_id == truth)
                if got.level == pv.HIGH and got.versions[0].score < 3:
                    levels["high, under 3 units"].add(n, c, got.product_id == truth)
            used += [{"setting": which, "half": part, "level": lv, **t.json()} for lv, t in sorted(levels.items())]

    # 3. Could shipments alone reach the target if no other version is on record anywhere?
    sole = []
    first: dict[int, dict[tuple, date]] = defaultdict(dict)
    for kind, target in (("c", ev.customer_sold), ("s", ev.distributor_sold), ("l", ev.landed)):
        for key, records in target.items():
            owner = ("customer", key[0]) if kind == "c" else ("customer", key[1]) if kind == "s" else ("distributor", key[0])
            day = min((r.end for r in records if r.units > 0), default=None)
            if day:
                held = first[key[-1]].get((kind, *owner))
                first[key[-1]][(kind, *owner)] = min(day, held or day)
    for which, rows in (("customer hidden", cases), ("distributor rows", dist_cases)):
        for part in ("tune", "report"):
            t = Tally()
            for key in rows:
                c, n = key[0], key[1]
                d, end, truth = (key[2], key[3], key[4]) if which == "distributor rows" else (main_dist.get(c), key[3], key[4])
                if half(n) != part:
                    continue
                known = [
                    i for i in versions[n]
                    if any(day <= end and owner[1:] != ("customer", c) for owner, day in first[i].items())
                ]
                here = [i for i in versions[n] if any(r.end <= end for r in ev.landed.get((d, i), ()))]
                if len(known) == 1 and here == known:
                    t.add(n, c, known[0] == truth)
            sole.append({"setting": which, "half": part, **t.json()})

    report = {
        "target": TARGET,
        "cutoffs": {k: getattr(pv.CUTOFFS, k) for k in pv.CUTOFFS.__dataclass_fields__},
        "cases": len(cases), "names": len({k[1] for k in cases}), "customers": len({k[0] for k in cases}),
        "names_with_more_than_one_version_sold": sum(
            len({k[4] for k in cases if k[1] == n}) > 1 for n in {k[1] for k in cases}
        ),
        "grid_tuning_half": grid, "newest_record_age": gaps, "by_source": table, "as_used": used, "only_version_on_record": sole,
        "seconds": round(time.time() - started),
    }
    (out / "accuracy.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")

    def line(r: dict) -> str:
        return f"{r['right']}/{r['cases']} = {r['accuracy']}  names {r['names']}  name+customer {r['pairs_always_right']}/{r['name_customer_pairs']}"

    print(f"{report['cases']} proven cases, {report['names']} names, {report['customers']} customers")
    print("cut-offs on the tuning half (customer source):")
    for g in grid:
        print(f"  half-life {g['half_life']} share {g['share']} units {g['min_units']:.0f}: {line(g)}")
    print("customer source when nothing newer than N days is known:")
    for g in gaps:
        print(f"  {g['nothing_newer_than_days']:>4} days {g['half']:<7}{line(g)} {g['wrong_names'][:3]}")
    print("by source, chosen cut-offs, every source allowed to say high:")
    for r in table:
        print(f"  {r['setting']:<17}{r['half']:<7}{r['source']:<18}{r['level']:<7}{line(r)} of {r['of']} {r['wrong_names'][:3]}")
    print("levels as the import uses them:")
    for r in used:
        print(f"  {r['setting']:<17}{r['half']:<7}{r['level']:<21}{line(r)}")
    print("only version on record anywhere, landed at this distributor:")
    for r in sole:
        print(f"  {r['setting']:<17}{r['half']:<7}{line(r)} {r['wrong_names'][:3]}")
    for source in pv.SOURCES:
        got = next((r for r in table if r["setting"] == ("row hidden" if source == pv.CUSTOMER else "customer hidden")
                    and r["half"] == "report" and r["source"] == source and r["level"] == pv.HIGH), None)
        ok = bool(got) and got["accuracy"] >= TARGET and got["cases"] >= MIN_CASES and got["names"] >= MIN_NAMES
        print(f"high allowed for {source}: {ok} (in use: {source in pv.CUTOFFS.high_sources})")
    print(f"total {report['seconds']}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
