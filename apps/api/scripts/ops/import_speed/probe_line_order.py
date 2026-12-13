"""cip_test read: the first lines feeding one product candidate, in physical (heap) order and in id order.
Usage: probe_line_order.py <normalized key> <job>..."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

common.pin("cip_test")
common.check()
from sqlalchemy import select  # noqa: E402

from app.db.session_sync import SessionLocal  # noqa: E402
from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine as L  # noqa: E402
from app.services.imports import cst_mapping_candidates as c  # noqa: E402

key = sys.argv[1]
with SessionLocal() as db:
    for j in sys.argv[2:]:
        for label, q in (
            ("heap", select(L).where(L.import_job_id == int(j))),
            ("id", select(L).where(L.import_job_id == int(j)).order_by(L.id)),
        ):
            first = []
            for line in db.scalars(q):
                p = c.line_primary_token(line)
                if p and line.resolved_product_id is None and c._product_token_key(p) == key:
                    ids = c.line_identifier_tokens(line)
                    if len(ids) > 1:
                        first.append((line.id, line.source_row_number, tuple(ids)))
                        if len(first) == 3:
                            break
            print(f"job {j} {label:4s} order: first identifier rows (id, source row, identifiers) = {first}")
        db.expunge_all()
    db.rollback()
