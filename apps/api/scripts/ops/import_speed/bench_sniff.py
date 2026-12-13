"""Header sniff / preview timing per engine (D-069 amendment a), plus the CPOR opener's full read.

Usage: bench_sniff.py <job_id> [--sheet=Data] [--cpor]
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common  # noqa: E402

common.pin("cip_ro")
sys.path.insert(0, str(common.OUT / "pylib"))
common.check()

from sqlalchemy import text  # noqa: E402

from app.db.session_sync import SessionLocal  # noqa: E402
from app.services.imports import workbook_reader as R  # noqa: E402


def storage_keys(job_id: int) -> list[str]:
    with SessionLocal() as db:
        keys = [r[0] for r in db.execute(text("select storage_key from raw_file_metadata where job_id=:j order by id"), {"j": job_id})]
        db.rollback()
    return keys


def read_cpor_stream(data: bytes) -> int:
    """CPOR historical's opener + iter_rows over every sheet (values only); returns the cell count."""
    from app.services.cpor.historical_import.parser import _load_workbook

    wb = _load_workbook(data)
    n = 0
    try:
        for ws in wb.worksheets:
            ws.reset_dimensions()
            for row in ws.iter_rows(values_only=True):
                n += len(row)
    finally:
        wb.close()
    return n


def timed(label: str, fn) -> object:
    t0 = time.perf_counter()
    out = fn()
    print(f"  {label:44s} {time.perf_counter() - t0:8.2f} s", flush=True)
    return out


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    sheet = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--sheet=")), None)
    for job_id in map(int, args):
        for key in storage_keys(job_id):
            data = (common.LIVE_STORAGE / key).read_bytes()
            print(f"== job {job_id} {key} {len(data):,} bytes, sheet={sheet}", flush=True)
            for eng in ("openpyxl", None):
                name = eng or "calamine"
                timed(f"{name}: sheet list", lambda: R.sheet_names(data, "b.xlsx", xlsx_engine=eng))
                a = timed(f"{name}: sniff 10 rows, {sheet or 'all sheets'}",
                          lambda: R.read_sheets(data, "b.xlsx", max_rows=10, sheet_name=sheet, xlsx_engine=eng))
                timed(f"{name}: sniff 200 rows, all sheets",
                      lambda: R.read_sheets(data, "b.xlsx", max_rows=200, xlsx_engine=eng))

                def preview():
                    heads, rest, close = R.open_head_and_rows(data, "b.xlsx", 200, sheet_name=sheet, xlsx_engine=eng)
                    n = 0
                    for _row in rest(heads[0][0]):
                        n += 1
                        if n >= 2000:
                            break
                    close()
                    return heads

                timed(f"{name}: preview head 200 + stream 2000", preview)
                print("    sniff10 shapes", [(n, d.shape) for n, d in a], flush=True)
            if "--cpor" in sys.argv:
                timed("cpor_stream: full read, all sheets", lambda: read_cpor_stream(data))


if __name__ == "__main__":
    main()
