"""cip_test read: print one candidate's columns for two jobs side by side. Usage: diff_candidate.py <job a> <job b> <normalized_key>"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

common.pin("cip_test")
common.check()
from sqlalchemy import text  # noqa: E402

from app.db.session_sync import SessionLocal  # noqa: E402

a, b, key = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
with SessionLocal() as db:
    got = {}
    for j in (a, b):
        r = db.execute(
            text("select to_jsonb(c) - 'id' - 'import_job_id' - 'created_at' - 'updated_at' from import_entity_mapping_candidate c"
                 " where import_job_id=:j and normalized_key=:k"), {"j": j, "k": key}).scalar()
        got[j] = r
    db.rollback()


def flat(d, p=""):
    if isinstance(d, dict):
        for k, v in d.items():
            yield from flat(v, f"{p}.{k}" if p else k)
    elif isinstance(d, list):
        for i, v in enumerate(d):
            yield from flat(v, f"{p}[{i}]")
    else:
        yield p, d


fa, fb = dict(flat(got[a])), dict(flat(got[b]))
for k in sorted(set(fa) | set(fb)):
    if fa.get(k) != fb.get(k):
        print(f"{k}:\n   {a}: {json.dumps(fa.get(k))[:300]}\n   {b}: {json.dumps(fb.get(k))[:300]}")
