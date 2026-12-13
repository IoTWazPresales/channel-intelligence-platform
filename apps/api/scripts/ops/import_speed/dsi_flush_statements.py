"""No DB: print what _flush_dsi_staging_batch executes (SQL text + params) for a sample batch.
Usage: dsi_flush_statements.py <apps/api code root>   (run once per code root and diff)"""
import hashlib
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root))
import app  # noqa: E402

assert Path(app.__file__).resolve().is_relative_to(root)
from sqlalchemy.dialects import postgresql  # noqa: E402

from app.services.imports import distributor_sales_inventory as dsi  # noqa: E402


class _Capture:
    def __init__(self):
        self.out = []

    def execute(self, stmt, params=None):
        c = stmt.compile(dialect=postgresql.psycopg.dialect())
        self.out.append((str(c), repr(sorted(c.params.items(), key=lambda kv: kv[0])), repr(params)))


rows = []
for i in range(5):
    rows.append(dsi._staging_line_row_dict(
        job_id=77, source_row_number=10 + i, raw_payload={"a": i}, mapped={"distributor_token": "D1"},
        dist_raw="D1", cust_raw=None, dg_raw=None, prod_raw=f"SKU{i}", rdistributor_id=10, rcustomer_id=None,
        rpid=20 + i, tx_date=date(2024, 1, 1), invoice_no_val=None, snap_date=date(2024, 1, 1),
        qty_sold=Decimal("1"), soh=Decimal("5"), qty_ret=None, prod_check=None, fcur=None, qty_sold_raw=None,
    ) if "qty_ret" in dsi._staging_line_row_dict.__code__.co_varnames else None)
rows = [r for r in rows if r is not None]
if not rows:
    import inspect

    sig = inspect.signature(dsi._staging_line_row_dict)
    kw = {}
    for name, p in sig.parameters.items():
        kw[name] = p.default if p.default is not inspect.Parameter.empty else None
    kw.update(job_id=77, raw_payload={"a": 1}, mapped={})
    rows = [dsi._staging_line_row_dict(**{**kw, "source_row_number": 10 + i}) for i in range(5)]
cap = _Capture()
dsi._flush_dsi_staging_batch(cap, rows)
text = "\n".join("|".join(x) for x in cap.out)
print(len(cap.out), "statements; sha256", hashlib.sha256(text.encode()).hexdigest())
for s, p, _ in cap.out:
    print("  ", s[:160].replace("\n", " "), "... params", hashlib.sha256(p.encode()).hexdigest()[:16])
