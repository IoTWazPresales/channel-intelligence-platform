"""The one-time correction of files that were loaded before the own file rule. cip_test only, rolled back."""

from __future__ import annotations

from sqlalchemy import text

from app.services.imports import dsi_own_file_correction as fix
from app.services.imports import dsi_own_file_rule as rule
from tests.test_dsi_own_file_rule_db import World, w  # noqa: F401


def _as_loaded_before(w: World, job) -> None:
    """What the load step left until December 2026: no kind, and of repeated rows only the last one counted."""
    meta = dict(job.staged_metadata or {})
    meta.pop(rule.META_KEY, None)
    job.staged_metadata = meta
    last = "(SELECT DISTINCT ON ({key}) {key} AS k, {value} AS v FROM import_distributor_si_staging_line l WHERE l.import_job_id = :j AND {which} ORDER BY {key}, l.source_row_number DESC)"
    w.db.execute(text("UPDATE fact_sales_sellout f SET units = x.v FROM " + last.format(
        key="l.fact_sellout_row_id", value="l.quantity_sold", which="l.quantity_sold > 0") + " x WHERE f.id = x.k"), {"j": job.id})
    w.db.execute(text("UPDATE fact_returns f SET return_quantity = -x.v FROM " + last.format(
        key="l.resolved_product_id", value="l.quantity_sold", which="l.quantity_sold < 0") + " x WHERE f.import_job_id = :j AND f.product_id = x.k"), {"j": job.id})
    w.db.execute(text("UPDATE fact_inventory_distributor f SET on_hand_units = x.v FROM " + last.format(
        key="l.fact_inventory_row_id", value="l.stock_on_hand", which="l.stock_on_hand IS NOT NULL") + " x WHERE f.id = x.k"), {"j": job.id})
    w.db.flush()
    w.db.expire_all()


def _stock(w: World, product: int, units: float, token: str) -> dict:
    return w.sale(product, 2, 0, stock_on_hand=units, snapshot_date=w.sale(0, 2)["transaction_date"], raw_product_token=token,
                  raw_row_payload={"Model": token, "SOH": units})


def _stock_units(w: World) -> float:
    return float(w.db.scalar(text("SELECT coalesce(sum(on_hand_units), 0) FROM fact_inventory_distributor WHERE distributor_id = ANY(:d)"), {"d": w.dist}))


def test_old_files_are_put_right_and_a_second_run_changes_nothing(w: World) -> None:  # noqa: F811
    lines = (
        [w.sale(0, 1, 2)] * 3 + [w.sale(1, 1, 5)] + [w.sale(2, 1, -1)] * 4 + [w.sale(3, 1, 7)] * 2
        + [_stock(w, 4, 10, "P4"), _stock(w, 4, 3, "P4-SALE"), _stock(w, 4, 3, "P4-SALE")]
    )
    combined = w.load(lines)
    own = w.load([w.sale(0, 0, 6, "A"), w.sale(1, 2, 5, "B")])
    after_a_new_load = (w.units(), w.units(returns=True), _stock_units(w), w.kept())
    assert after_a_new_load == (25.0, 4.0, 13.0, 11.0)
    rule.bring_back_all(w.db, w.dist)
    _as_loaded_before(w, combined)
    _as_loaded_before(w, own)
    assert (w.units(), w.units(returns=True), _stock_units(w)) == (25.0, 1.0, 3.0)

    jobs = fix.loaded_files(w.db, w.tenant)
    found = [r for j in jobs for r in fix.repeated_sales(w.db, j)]
    before = w.state()
    seen = fix.preview(w.db, w.tenant, repeated=found)
    sales = [m for m in seen["months"] if m["table"] == "fact_sales_sellout"]
    assert [(m["now"], m["added"], m["stop"], m["left"]) for m in sales] == [(25.0, 11.0, 11.0, 25.0)]
    assert w.state() == before

    first = fix.correct(w.db, w.tenant)
    w.db.expire_all()
    assert (w.units(), w.units(returns=True), _stock_units(w), w.kept()) == after_a_new_load
    assert first["kinds"] == {combined.id: {w.dist[0]: rule.COMBINED}, own.id: {w.dist[0]: rule.OWN}}
    assert first["distributor_ids"] == [w.dist[0]]
    done = w.state()
    second = fix.correct(w.db, w.tenant)
    assert (second["kinds"], second["changed"], w.state()) == ({}, [], done)


def test_a_chosen_kind_goes_before_the_suggestion_and_stock_can_stay(w: World) -> None:  # noqa: F811
    combined = w.load([w.sale(0, 1, 2), _stock(w, 4, 10, "P4"), _stock(w, 4, 3, "P4-SALE")])
    w.load([w.sale(0, 1, 2, "A")])
    rule.bring_back_all(w.db, w.dist)
    for job in fix.loaded_files(w.db, w.tenant):
        _as_loaded_before(w, job)
    out = fix.correct(w.db, w.tenant, chosen={combined.id: {w.dist[0]: rule.OWN}}, stock=False)
    w.db.expire_all()
    assert out["kinds"][combined.id] == {w.dist[0]: rule.OWN}
    assert (w.units(), w.kept(), _stock_units(w)) == (4.0, 0.0, 3.0)
