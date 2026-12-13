"""cip_test only: recompute one job's CST candidates from its own staged rows with this worktree's
code, then write OUT/cst_<label>_hashes.json in run_cst_timing.py's format (compare_hashes.py).

  recompute_candidates.py <cip_test job id> <label>

Used to show that a base run's candidates, recomputed from its identical staged rows in insertion
order, equal the new run's: the remaining base-vs-new difference is the old read order only.
"""
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

common.pin("cip_test")
common.check()
from sqlalchemy import text  # noqa: E402

from app.db.session_sync import SessionLocal  # noqa: E402
from app.services.imports.cst_mapping_candidates import upsert_cst_mapping_candidates  # noqa: E402

job_id, label = int(sys.argv[1]), sys.argv[2]
with SessionLocal() as db:
    assert db.scalar(text("select current_database()")) == "cip_test"
    upsert_cst_mapping_candidates(db, job_id)
    db.commit()
with SessionLocal() as db:
    rows = db.execute(text(
        "select source_row_number, md5((to_jsonb(s) - 'id' - 'import_job_id' - 'created_at' - 'updated_at')::text) "
        "from import_customer_sellthrough_staging_line s where import_job_id=:j order by source_row_number"),
        {"j": job_id}).all()
    cands = db.execute(text(
        "select entity_type, normalized_key, coalesce(dealer_group_token,''), "
        "md5((to_jsonb(c) - 'id' - 'import_job_id' - 'created_at' - 'updated_at')::text), "
        "(to_jsonb(c) - 'id' - 'import_job_id' - 'created_at' - 'updated_at')::text "
        "from import_entity_mapping_candidate c where import_job_id=:j order by 1,2,3"), {"j": job_id}).all()
    status = db.execute(text(
        "select resolution_status, count(*) from import_customer_sellthrough_staging_line where import_job_id=:j"
        " group by 1 order by 1"), {"j": job_id}).all()
    db.rollback()
out = {
    "rows": {str(r[0]): r[1] for r in rows},
    "duplicate_row_numbers": len([k for k, n in Counter(r[0] for r in rows).items() if n > 1]),
    "candidates": {f"{c[0]}|{c[1]}|{c[2]}": c[3] for c in cands},
    "candidate_json": {f"{c[0]}|{c[1]}|{c[2]}": c[4] for c in cands},
    "status": [list(s) for s in status],
}
(common.OUT / f"cst_{label}_hashes.json").write_text(json.dumps(out), encoding="utf-8")
print("wrote", label, len(out["rows"]), "rows", len(out["candidates"]), "candidates")
