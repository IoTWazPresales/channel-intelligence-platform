"""Workbook engine benchmark (D-069 amendment a): same bytes, three engines, cell-by-cell identity.

Engines, each reading every sheet whole as the raw grid sell-through callers use today
(``header=None, dtype=object`` DataFrame):

* ``pandas_openpyxl``: today's CST read (``pd.read_excel(engine="openpyxl")``).
* ``cpor_stream``: CPOR historical's streaming opener (openpyxl read-only, no stylesheet) +
  ``iter_rows(values_only=True)``, framed as the same DataFrame.
* ``calamine``: ``pd.read_excel(engine="calamine")`` (python-calamine).

Workbooks are read from live storage (read-only file reads); their storage keys come from cip
(read-only transaction). Usage: bench_engines.py <job_id> [<job_id> ...]
"""
from __future__ import annotations

import gc
import io
import json
import math
import sys
import time
from datetime import date, datetime, time as dtime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common  # noqa: E402

common.pin("cip_ro")
sys.path.insert(0, str(common.OUT / "pylib"))
common.check()

import pandas as pd  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db.session_sync import SessionLocal  # noqa: E402


def storage_keys(job_id: int) -> list[str]:
    with SessionLocal() as db:
        keys = [r[0] for r in db.execute(text("select storage_key from raw_file_metadata where job_id=:j order by id"), {"j": job_id})]
        db.rollback()
    return keys


def read_pandas(data: bytes, engine: str) -> dict[str, pd.DataFrame]:
    with pd.ExcelFile(io.BytesIO(data), engine=engine) as book:
        return {n: pd.read_excel(book, sheet_name=n, header=None, dtype=object) for n in book.sheet_names}


def read_cpor_stream(data: bytes) -> dict[str, pd.DataFrame]:
    from app.services.cpor.historical_import.parser import _load_workbook

    wb = _load_workbook(data)
    try:
        out = {}
        for ws in wb.worksheets:
            ws.reset_dimensions()
            rows = list(ws.iter_rows(values_only=True))
            # Trim trailing empty rows (pandas does), keep the rest as-is.
            while rows and all(v is None for v in rows[-1]):
                rows.pop()
            out[ws.title] = pd.DataFrame(rows, dtype=object)
        return out
    finally:
        wb.close()


def norm(v):
    """Cell value as a comparable token: empty (None/NaN/'') is one value; ints and integral floats
    compare by number; datetimes by isoformat. The type is kept separately."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ("empty",)
    if isinstance(v, pd.Timestamp):
        v = v.to_pydatetime()
    if isinstance(v, datetime):
        return ("dt", v.isoformat())
    if isinstance(v, date):
        return ("dt", datetime(v.year, v.month, v.day).isoformat())
    if isinstance(v, dtime):
        return ("t", v.isoformat())
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", float(v))
    return ("s", str(v))


def compare(a: dict[str, pd.DataFrame], b: dict[str, pd.DataFrame]) -> dict:
    res = {"sheets_a": list(a), "sheets_b": list(b), "cells": 0, "value_diffs": 0, "type_diffs": 0, "shape_diffs": [], "examples": []}
    for name in a:
        if name not in b:
            res["shape_diffs"].append((name, "missing"))
            continue
        da, dbf = a[name], b[name]
        if da.shape != dbf.shape:
            res["shape_diffs"].append((name, da.shape, dbf.shape))
        rows = max(da.shape[0], dbf.shape[0])
        cols = max(da.shape[1], dbf.shape[1])
        va, vb = da.values, dbf.values
        for i in range(rows):
            for j in range(cols):
                x = va[i, j] if i < va.shape[0] and j < va.shape[1] else None
                y = vb[i, j] if i < vb.shape[0] and j < vb.shape[1] else None
                res["cells"] += 1
                nx, ny = norm(x), norm(y)
                if nx != ny:
                    res["value_diffs"] += 1
                    if len(res["examples"]) < 12:
                        res["examples"].append((name, i, j, repr(x), repr(y)))
                elif type(x) is not type(y) and nx != ("empty",):
                    res["type_diffs"] += 1
                    if len(res["examples"]) < 24:
                        res["examples"].append(("TYPE", name, i, j, f"{type(x).__name__}:{x!r}", f"{type(y).__name__}:{y!r}"))
    return res


def read_shared(data: bytes, xlsx_engine: str | None) -> dict[str, pd.DataFrame]:
    from app.services.imports.workbook_reader import read_sheets

    return dict(read_sheets(data, "book.xlsx", xlsx_engine=xlsx_engine))


ENGINES = {
    "shared_calamine": lambda data: read_shared(data, None),
    "shared_openpyxl": lambda data: read_shared(data, "openpyxl"),
    "pandas_calamine": lambda data: read_pandas(data, "calamine"),
    "cpor_stream": read_cpor_stream,
    "pandas_openpyxl": lambda data: read_pandas(data, "openpyxl"),
}


def main() -> None:
    from importlib.metadata import version

    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = [a for a in sys.argv[1:] if a.startswith("--engines=")]
    engines = flags[0].split("=", 1)[1].split(",") if flags else list(ENGINES)
    base_label = "pandas_openpyxl" if "pandas_openpyxl" in engines else engines[-1]

    print("python-calamine", version("python-calamine"), "pandas", pd.__version__, flush=True)
    report = {}
    for job_id in [int(a) for a in args]:
        for key in storage_keys(job_id):
            data = (common.LIVE_STORAGE / key).read_bytes()
            print(f"\n== job {job_id} {key} {len(data):,} bytes", flush=True)
            grids, times = {}, {}
            for label in engines:
                gc.collect()
                t0 = time.perf_counter()
                grids[label] = ENGINES[label](data)
                times[label] = round(time.perf_counter() - t0, 2)
                shapes = {n: d.shape for n, d in grids[label].items()}
                print(f"  {label:16s} {times[label]:8.2f} s  sheets/shapes {shapes}", flush=True)
            base = grids[base_label]
            cmp = {lab: compare(base, grids[lab]) for lab in engines if lab != base_label}
            for lab, c in cmp.items():
                print(f"  identity {base_label} vs {lab}: cells={c['cells']:,} value_diffs={c['value_diffs']} "
                      f"type_diffs={c['type_diffs']} shape_diffs={c['shape_diffs']}", flush=True)
                for ex in c["examples"][:24]:
                    print("     ", ex)
            report[f"{job_id}:{key}"] = {"bytes": len(data), "seconds": times, "identity": cmp}
            del grids
    out = common.OUT / f"bench_engines_{'_'.join(args)}_{'_'.join(engines)}.json"
    out.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    print("wrote", out)


if __name__ == "__main__":
    main()
