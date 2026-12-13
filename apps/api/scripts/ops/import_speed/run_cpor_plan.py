"""Time (and profile) the CPOR historical resolution plan of one cip job, READ-ONLY on cip.

  run_cpor_plan.py --code-root <apps/api of the code to run> --job 1714 --label base_1714 [--profile]

The session is read-only (connect-event SET default_transaction_read_only), so a missing token
surrogate (an INSERT) fails instead of writing; all of 1714's surrogates exist. Writes
OUT/cpor_<label>.json (timings, SQL counts, plan) and OUT/cpor_<label>.prof.
"""
import argparse
import cProfile
import json
import pstats
import sys
import time
from collections import Counter
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--code-root", required=True)
ap.add_argument("--job", type=int, required=True)
ap.add_argument("--label", required=True)
ap.add_argument("--profile", action="store_true")
args = ap.parse_args()

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

common.pin("cip_ro")
sys.path.insert(0, str(Path(args.code_root).resolve()))
for m in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
    del sys.modules[m]
common.check()

import app  # noqa: E402

assert Path(app.__file__).resolve().is_relative_to(Path(args.code_root).resolve()), app.__file__
print("code:", Path(app.__file__).parent, flush=True)

from sqlalchemy import event  # noqa: E402

from app.db.session_sync import SessionLocal, sync_engine  # noqa: E402
from app.services.cpor.historical_import.resolution_plan import build_cpor_historical_resolution_plan_sync  # noqa: E402

sql = Counter()


@event.listens_for(sync_engine, "before_cursor_execute")
def _count(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
    words = statement.split()
    verb = words[0].lower() if words else "?"
    table = "?"
    low = [w.lower() for w in words]
    for kw in ("from", "into", "update"):
        if kw in low:
            i = low.index(kw)
            if i + 1 < len(words):
                table = words[i + 1].strip('"(')
                break
    sql[f"{verb} {table}"] += 1


with SessionLocal() as db:
    prof = cProfile.Profile() if args.profile else None
    t0 = time.perf_counter()
    if prof:
        prof.enable()
    plan = build_cpor_historical_resolution_plan_sync(db, args.job)
    if prof:
        prof.disable()
    elapsed = time.perf_counter() - t0
    db.rollback()

out = {
    "label": args.label,
    "job": args.job,
    "build_s": round(elapsed, 3),
    "summary": plan["summary"],
    "sql": dict(sql.most_common()),
    "plan_classes": dict(Counter(f"{r['entity']}|{r['plan_class']}|ready={r['ready']}" for r in plan["rows"]).most_common()),
    "rows": plan["rows"],
}
(common.OUT / f"cpor_{args.label}.json").write_text(json.dumps(out, indent=1, default=str))
print(json.dumps({k: v for k, v in out.items() if k != "rows"}, indent=1, default=str))
if prof:
    prof.dump_stats(str(common.OUT / f"cpor_{args.label}.prof"))
    pstats.Stats(prof).sort_stats("cumulative").print_stats(25)
