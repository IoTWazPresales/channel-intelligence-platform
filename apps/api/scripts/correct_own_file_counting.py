"""One time: count each distributor sale once in the files that are loaded already.

    python -m scripts.correct_own_file_counting                       preview, reads only
    python -m scripts.correct_own_file_counting --apply cip           does it; the name must be the database it is connected to
    python -m scripts.correct_own_file_counting --recompute cip 21 29 works out again what is derived from sales

``--kind JOB:DISTRIBUTOR:KIND`` sets a kind other than the suggested one (own, combined,
own_without_customer_names). Make a backup first; the old figures are also kept in the steward audit.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402


def _engine(read_only: bool):
    from app.core.config import get_settings
    from app.db.sync_url import sqlalchemy_sync_engine_url

    options = "-c statement_timeout=280000" + (" -c default_transaction_read_only=on" if read_only else "")
    return create_engine(sqlalchemy_sync_engine_url(get_settings().database_url_sync), connect_args={"options": options})


def _show(out: dict, repeated: list[dict]) -> None:
    print("\nFile kinds")
    for k in out["kinds"]:
        print(f"  job {k['job_id']:>5}  {k['kind']:<27} {k['distributor']}  ({k['file']})")
    for j in out["without_sales"]:
        print(f"  job {j['job_id']:>5}  no sales, no kind needed     ({j['file']})")
    for table, what in (("fact_sales_sellout", "sales"), ("fact_returns", "returns")):
        print(f"\nUnits, {what}\n  {'distributor':<28}{'month':<9}{'now':>12}{'repeated rows':>15}{'stop counting':>15}{'left':>12}")
        total: dict[str, list[float]] = defaultdict(lambda: [0.0] * 4)
        for m in out["months"]:
            if m["table"] != table:
                continue
            row = [m["now"], m["added"], m["stop"], m["left"]]
            total[m["distributor"]] = [a + b for a, b in zip(total[m["distributor"]], row)]
            if m["added"] or m["stop"]:
                print(f"  {m['distributor'][:27]:<28}{m['month']:%Y-%m}  " + "".join(f"{v:>{w},.0f}" for v, w in zip(row, (12, 15, 15, 12))))
        for name, row in sorted(total.items()):
            print(f"  {name[:27]:<28}{'all':<9}" + "".join(f"{v:>{w},.0f}" for v, w in zip(row, (12, 15, 15, 12))))
    stock = defaultdict(lambda: [0, 0.0])
    for r in repeated:
        if r["table"] == "fact_inventory_distributor":
            stock[r["distributor_id"]][0] += 1
            stock[r["distributor_id"]][1] += r["more"]
    names = {k["distributor_id"]: k["distributor"] for k in out["kinds"]}
    print("\nStock figures that were only the last of several lines")
    for d, (n, more) in sorted(stock.items()):
        print(f"  {names.get(d, d)}: {n} figures, {more:,.0f} units more")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tenant", default="default")
    p.add_argument("--apply", metavar="DATABASE")
    p.add_argument("--recompute", nargs="+", metavar=("DATABASE", "DISTRIBUTOR"))
    p.add_argument("--kind", action="append", default=[], metavar="JOB:DISTRIBUTOR:KIND")
    p.add_argument("--without-stock", action="store_true", help="leave stored stock figures as they are")
    args = p.parse_args()
    if args.apply and args.recompute:
        p.error("--apply and --recompute are two steps")
    from app.services.imports import dsi_own_file_correction as fix
    from app.services.imports.dsi_own_file_rule import RANK

    chosen: dict[int, dict[int, str]] = defaultdict(dict)
    for item in args.kind:
        job, dist, kind = item.split(":")
        if kind not in RANK:
            p.error(f"kind {kind} is not one of {', '.join(RANK)}")
        chosen[int(job)][int(dist)] = kind

    started = time.monotonic()
    with Session(_engine(read_only=not (args.apply or args.recompute))) as db:
        name, read_only = db.execute(text("SELECT current_database(), current_setting('transaction_read_only')")).one()
        print(f"database: {name}   read only: {read_only}   {time.strftime('%Y-%m-%d %H:%M')}", flush=True)
        target = args.apply or (args.recompute[0] if args.recompute else None)
        if target and target != name:
            sys.exit(f"Connected to {name}, not to {target}. Nothing was changed.")
        if args.recompute:
            from app.services.imports.dsi_follow_up import recompute_distributor

            for dist in map(int, args.recompute[1:]):
                t = time.monotonic()
                recompute_distributor(db, dist, tenant_id=args.tenant, every_period=True)
                db.commit()
                print(f"distributor {dist}: worked out again in {time.monotonic() - t:.1f} s", flush=True)
            return
        if not args.apply:
            jobs = fix.loaded_files(db, args.tenant)
            todo = fix.kinds_to_set(db, jobs, chosen)
            repeated = [r for j in jobs if int(j.id) in todo for r in fix.repeated_sales(db, j) + ([] if args.without_stock else fix.repeated_stock(db, j))]
            _show(fix.preview(db, args.tenant, chosen=chosen, repeated=repeated), repeated)
            print(f"\n{time.monotonic() - started:.1f} s. Nothing was changed.")
            return
        out = fix.correct(db, args.tenant, chosen=chosen, stock=not args.without_stock, by=os.environ.get("USERNAME") or "correction")
        from app.services.steward_audit import record_steward_audit_sync
        from app.utils.json_safe import to_jsonable

        record_steward_audit_sync(
            {"tenant_id": args.tenant}, action="count_each_sale_once", importer="dsi", entity_type="sale", target_dim="distributor_sales",
            payload=to_jsonable({"kinds": out["kinds"], "changed": [{k: r[k] for k in ("table", "id", "job_id", "old")} for r in out["changed"]]}), db=db,
        )
        db.commit()
        print(f"kinds set on {len(out['kinds'])} files, {len(out['changed'])} figures with repeated rows corrected, {time.monotonic() - started:.1f} s")
        print(f"Now work out again what is derived:  --recompute {name} " + " ".join(map(str, out["distributor_ids"])))


if __name__ == "__main__":
    main()
