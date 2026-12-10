"""Prove a group sell-through workbook end to end on cip_test (D1-D5, BACKLOG-300).

Drives the real HTTP endpoints: create a feed whose files carry the customer, list worksheets,
preview the chosen sheet, upload (one job per file), read the three steward tabs after the first
Validate, map customers, and Apply. The broker is made unreachable, so the shared dispatcher runs
the worker code inline (its documented fallback): the same ``process_import_job_sync`` and
``run_cst_apply_sync`` the worker runs.

Refuses any database but ``cip_test``. Usage (from apps/api, all DB URLs pointed at cip_test)::

    python scripts/ops/prove_cst_group_feed_upload.py <workbook> --sheet Data \
        --customer-column Sub-chain --map IC=5785 --map HIFI=5784
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

os.environ.setdefault("CIP_AUTH_MODE", "stub")

from sqlalchemy import func, select, text  # noqa: E402

from app.db.session_sync import SessionLocal  # noqa: E402

API = "/api/v1/imports"
ADMIN = {"X-User-Role": "admin"}

# The Pepkor workbook's columns (job 1711's confirmed mapping) plus its customer column.
PEPKOR_MAPPING = {
    "Barcode": "raw_barcode_token",
    "On Order": "on_order_units",
    "Qty Sold": "units_sold",
    "Cost Price": "unit_cost_ex_vat",
    "In Transit": "in_transit_units",
    "Product ID": "raw_article_token",
    "Store Name": "raw_location_token",
    "Inventory Qty": "reported_soh",
    "Week Start (Mon)": "raw_period_ref",
    "Model Name/Number": "raw_sales_model_token",
    "Weighted Avg Cost": "unit_mac_ex_vat",
    "Avg Price Sold Incl VAT": "unit_sell_price_inc_vat",
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook")
    parser.add_argument("--sheet", default="Data")
    parser.add_argument("--customer-column", default="Sub-chain")
    parser.add_argument("--map", action="append", default=[], help="TOKEN=customer_id (repeatable)")
    parser.add_argument("--no-apply", action="store_true")
    parser.add_argument("--job-id", type=int, help="continue with a job already validated by this proof")
    parser.add_argument("--map-products", type=int, default=0,
                        help="TEST-ONLY: map each mapped customer's N largest product candidates to cip_test products")
    args = parser.parse_args()

    with SessionLocal() as db:
        name = db.execute(text("select current_database()")).scalar()
    print("current_database() =", name, flush=True)
    if name != "cip_test":
        print("refusing: this proof writes and runs only on cip_test")
        return 2

    from fastapi.testclient import TestClient

    from app.main import app
    from app.models.fact_customer_sellthrough import FactCustomerSellthrough
    from app.models.import_customer_sellthrough_staging import ImportCustomerSellthroughStagingLine as Line
    from app.models.dimensions import DimProduct
    from app.models.ingestion import ImportJob
    from app.worker.celery_app import celery_app

    def _no_broker(*_a, **_k):
        raise ConnectionError("proof: broker unreachable, run the worker code inline")

    celery_app.send_task = _no_broker
    client = TestClient(app)
    blob = open(args.workbook, "rb").read()
    fname = os.path.basename(args.workbook)
    t0 = time.time()

    def call(label: str, resp):
        print(f"[{time.time() - t0:7.1f}s] {label}: HTTP {resp.status_code}", flush=True)
        if resp.status_code >= 400:
            print(resp.text[:2000])
            raise SystemExit(1)
        return resp.json()

    def upload() -> int:
        feed = call("create feed", client.post(f"{API}/cst/feeds", headers=ADMIN, json={
            "name": f"Group feed proof {int(t0)}", "shared_article_numbers": False}))
        print("feed", feed)
        sheets = call("worksheets", client.post(f"{API}/cst/worksheets", headers=ADMIN,
                                                files=[("files", (fname, blob))]))
        print("sheets", sheets["sheets"])
        form = {"source_id": str(feed["id"]), "sheet": args.sheet}
        prop = call(f"batch-propose (sheet {args.sheet})", client.post(
            f"{API}/cst/batch-propose", headers=ADMIN, data=form, files=[("files", (fname, blob))]))
        info = prop["files"][0]
        print("propose: readable", info.get("readable"), "columns", len(info.get("columns") or []),
              "saved layout", info.get("layout"), "detected customer column",
              [h for h, t in (info.get("detected_mapping") or {}).items() if t == "raw_customer_token"])
        mapping = {**PEPKOR_MAPPING, args.customer_column: "raw_customer_token"}
        layouts = [{"signature": info["layout_signature"], "name": f"{args.sheet} layout", "field_mapping": mapping}]
        made = call("batch-jobs (first Validate runs inline)", client.post(
            f"{API}/cst/batch-jobs", headers=ADMIN, data={**form, "layouts": json.dumps(layouts)},
            files=[("files", (fname, blob))]))
        print("jobs", [(j.get("outcome"), j.get("import_job_id"), j.get("status"), j.get("stage"), j.get("error"))
                       for j in made["jobs"]])
        if len(made["jobs"]) != 1 or made["jobs"][0].get("outcome") != "created":
            print("expected exactly one created job for one file")
            raise SystemExit(1)
        return int(made["jobs"][0]["import_job_id"])

    job_id = int(args.job_id) if args.job_id is not None else upload()

    def report(label: str) -> None:
        with SessionLocal() as db:
            job = db.get(ImportJob, job_id)
            print(f"== {label}: job {job_id} status={job.status} stage={job.stage} "
                  f"error={str(job.error_summary or '')[:300]}")
            cols = (Line.raw_customer_token, Line.resolved_customer_id, Line.resolution_status)
            rows = db.execute(
                select(*cols, func.count()).where(Line.import_job_id == job_id).group_by(*cols).order_by(*cols)
            ).all()
            for row in rows:
                print("   staging", tuple(row))
            fact_customer = FactCustomerSellthrough.customer_id
            facts = db.execute(
                select(fact_customer, func.count(), func.sum(FactCustomerSellthrough.units_sold))
                .where(FactCustomerSellthrough.import_job_id == job_id).group_by(fact_customer).order_by(fact_customer)
            ).all()
            print("   facts per customer", [tuple(f) for f in facts] or "none")

    def tabs() -> dict:
        out = {}
        for entity in ("customer", "product", "location"):
            page = call(f"tab {entity}", client.get(f"{API}/jobs/{job_id}/cst-candidates", headers=ADMIN,
                                                    params={"entity": entity, "limit": 1000}))
            statuses: dict[str, int] = {}
            for item in page["items"]:
                statuses[item["status"]] = statuses.get(item["status"], 0) + 1
            print(f"   {entity}: total={page['total']} statuses(first page)={statuses}")
            out[entity] = page
        return out

    report("after the first Validate")
    first = tabs()
    targets = {}
    for spec in args.map:
        token, _, cid = spec.partition("=")
        targets[" ".join(token.split()).casefold()] = int(cid)
    for item in first["customer"]["items"]:
        key = " ".join(str(item["normalized_key"] or "").split()).casefold()
        if key in targets and item["status"] != "resolved":
            call(f"map customer {item['normalized_key']!r} -> {targets[key]}", client.post(
                f"{API}/jobs/{job_id}/cst-candidates/{item['id']}/resolve", headers=ADMIN,
                json={"entity_id": targets[key]}))
    blocked = client.post(f"{API}/jobs/{job_id}/cst-load", headers=ADMIN, json={})
    print("Apply before Validate assigned rows:", blocked.status_code, blocked.text[:200])
    again = call("Validate assigned rows (cst-revalidate, inline)", client.post(
        f"{API}/jobs/{job_id}/cst-revalidate", headers=ADMIN, json={}))
    print("revalidate", {k: again.get(k) for k in ("outcome", "status", "stage", "error")})
    report("after mapping customers and Validate assigned rows")
    mapped = tabs()
    if args.map_products:
        # cip_test has no catalogue for this workbook. These are TEST-ONLY steward mappings, one per call,
        # to the first active cip_test products, so that Apply has rows to load for each mapped customer.
        with SessionLocal() as db:
            pool = list(db.scalars(select(DimProduct.id).where(DimProduct.is_active.is_(True))
                                   .order_by(DimProduct.id).limit(args.map_products)))
        wanted = set(targets.values())
        for cid in sorted(wanted):
            mine = sorted((p for p in mapped["product"]["items"]
                           if p.get("customer_id") == cid and p["status"] == "needs_review"),
                          key=lambda p: -int(p.get("row_count") or 0))[:len(pool)]
            for cand, pid in zip(mine, pool):
                call(f"TEST-ONLY map product {cand['normalized_key'][-24:]!r} ({cand.get('row_count')} rows, "
                     f"customer {cid}) -> {pid}",
                     client.post(f"{API}/jobs/{job_id}/cst-candidates/{cand['id']}/resolve", headers=ADMIN,
                                 json={"entity_id": pid}))
        report("after TEST-ONLY product mappings")
    if args.no_apply:
        return 0
    load = call("Apply (cst-load)", client.post(f"{API}/jobs/{job_id}/cst-load", headers=ADMIN, json={}))
    print("apply", {k: load.get(k) for k in ("outcome", "status", "stage", "async", "error")})
    report("after Apply")
    print("JOB_ID", job_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
