"""An order that is not sent yet does not count as received (Warren, 28 Oct and 30 Dec 2026).

Every step that asks what a distributor received: the month of the row, the receipts, the stock period
and the evidence of a product version. cip_test only, and every test rolls back.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import text

from app.models.import_distributor_si import ImportDistributorSiStagingLine
from app.services.imports import dsi_shipment_corroboration as corroboration
from app.services.imports import product_version_evidence
from app.services.imports.dsi_distributor_receipt_disambiguation import (
    DistributorReceiptProductIndex,
    _misassign_candidate_sql,
)
from app.services.imports.dsi_product_shipment_tiebreak import (
    product_received_in_month,
    try_shipment_tiebreak_product_id,
)
from app.services.imports.dsi_shipment_corroboration import GlobalProductIdentityIndex
from app.services.imports.dsi_temporal_supersession import ProductShipmentWindowIndex
from app.services.imports.received_products import ReceivedProducts
from tests.test_cpor_product_versions_db import env  # noqa: F401
from tests.test_cpor_received_versions_db import _distributor, _received  # noqa: F401

DAY = date(2026, 10, 7)


def _ordered(env, product, planned, **more):  # noqa: F811
    """An order with a planned ship date and no ship confirm date."""
    line = _received(env, product, None)
    line.schedule_ship_date = line.promise_date = planned
    for key, value in {"line_state": "open_order", "product_resolution_status": "resolved_unique", **more}.items():
        setattr(line, key, value)
    env.db.flush()
    return line


def _sent(env, product, day):  # noqa: F811
    line = _received(env, product, day)
    line.product_resolution_status = "resolved_unique"
    env.db.flush()
    return line


def _in_month(env, day=DAY, cache=False):  # noqa: F811
    corr = corroboration.ShipmentCorroborationCache.load(env.db, {day.strftime("%Y-%m")}) if cache else None
    return product_received_in_month(env.db, env.distributor, day, env.name, [env.old, env.new], corr_cache=corr)[0]


def test_an_order_planned_for_the_month_is_not_received_in_it(env):  # noqa: F811
    _ordered(env, env.new, date(2026, 10, 26))
    assert (_in_month(env), _in_month(env, cache=True)) == (None, None)
    _sent(env, env.old, date(2026, 10, 2))
    assert (_in_month(env), _in_month(env, cache=True)) == (env.old, env.old)


def test_the_month_is_the_one_it_was_sent_in_not_the_planned_one(env):  # noqa: F811
    line = _sent(env, env.new, date(2026, 9, 28))
    line.schedule_ship_date = DAY
    env.db.flush()
    assert (_in_month(env), _in_month(env, cache=True)) == (None, None)
    assert _in_month(env, date(2026, 9, 30)) == _in_month(env, date(2026, 9, 30), cache=True) == env.new


def test_a_line_called_shipped_without_a_ship_confirm_date_is_no_receipt(env):  # noqa: F811
    _ordered(env, env.new, date(2026, 10, 1), line_state="shipped", pod_date=date(2026, 10, 3))
    names = {env.distributor: uuid4().hex}
    receipts = DistributorReceiptProductIndex.load(env.db, names)
    windows = ProductShipmentWindowIndex.load(env.db, names)
    assert receipts.receipt_product_ids(names[env.distributor], env.name.lower()) == set()
    assert windows.distributor_window(names[env.distributor], env.new) is None
    lines, read = product_version_evidence.load_shipments_and_receipts(env.db, env.job.tenant_id)
    assert env.distributor not in {x[0] for x in [*lines, *read]}
    assert env.distributor not in {x[0] for x in product_version_evidence.load_shipments(env.db, env.job.tenant_id)}


def test_line_ups_forecasts_and_cases_choose_by_what_was_sent(env):  # noqa: F811
    _ordered(env, env.new, date(2026, 10, 1), line_state="shipped")
    choose = ReceivedProducts(env.db).tie_break(env.distributor, DAY)
    assert choose((env.old, env.new), (env.name,)) is None
    _sent(env, env.old, date(2026, 9, 2))
    choose = ReceivedProducts(env.db).tie_break(env.distributor, DAY)
    assert choose((env.old, env.new), (env.name,)).product_id == env.old


def test_what_was_saved_when_an_order_still_counted_is_asked_again(env):  # noqa: F811
    _ordered(env, env.new, date(2026, 10, 26))
    ask = dict(
        eligible_product_ids=[env.old, env.new], raw_token=env.name, distributor_id=env.distributor,
        evidence_date=DAY, stored_distinct_product_ids=(env.new,),
    )
    assert try_shipment_tiebreak_product_id(env.db, **ask) == (None, None)
    _sent(env, env.new, date(2026, 10, 5))
    assert try_shipment_tiebreak_product_id(env.db, **ask) == (env.new, "stored_context")


def test_a_saved_product_does_not_win_when_both_were_received(env):  # noqa: F811
    ask = dict(
        eligible_product_ids=[env.old, env.new], raw_token=env.name, distributor_id=env.distributor,
        evidence_date=DAY,
    )
    _sent(env, env.old, date(2026, 10, 2))
    _sent(env, env.new, date(2026, 10, 5))
    assert try_shipment_tiebreak_product_id(env.db, **ask) == (None, None)
    assert try_shipment_tiebreak_product_id(env.db, **ask, stored_distinct_product_ids=(env.new,)) == (None, None)


def test_the_only_product_ever_shipped_under_a_name_was_sent(env):  # noqa: F811
    """The company-wide rule of the resolution plan, which speaks when the distributor's month does not."""
    ask = dict(
        eligible_product_ids=[env.old, env.new], raw_token=env.name, distributor_id=env.distributor,
        evidence_date=date(2025, 1, 1),
    )
    _ordered(env, env.new, date(2026, 10, 26))
    everywhere = GlobalProductIdentityIndex.load(env.db)
    assert try_shipment_tiebreak_product_id(env.db, **ask, global_product_identity=everywhere) == (None, None)
    # The same for a product saved on a candidate that names no month any more.
    saved = {**ask, "distributor_id": None, "evidence_date": None, "stored_distinct_product_ids": (env.new,)}
    assert try_shipment_tiebreak_product_id(env.db, **saved, global_product_identity=everywhere) == (None, None)
    _sent(env, env.new, date(2026, 10, 5))
    everywhere = GlobalProductIdentityIndex.load(env.db)
    found = try_shipment_tiebreak_product_id(env.db, **ask, global_product_identity=everywhere)
    assert found == (env.new, "shipment_global_identity")


def test_a_saved_product_without_a_month_stays_only_when_no_other_was_sent(env):  # noqa: F811
    ask = dict(
        eligible_product_ids=[env.old, env.new], raw_token=env.name, distributor_id=None, evidence_date=None,
        stored_distinct_product_ids=(env.new,),
    )
    _sent(env, env.new, date(2026, 10, 5))
    everywhere = GlobalProductIdentityIndex.load(env.db)
    found = try_shipment_tiebreak_product_id(env.db, **ask, global_product_identity=everywhere)
    assert found == (env.new, "stored_context")
    _sent(env, env.old, date(2026, 10, 2))
    everywhere = GlobalProductIdentityIndex.load(env.db)
    assert try_shipment_tiebreak_product_id(env.db, **ask, global_product_identity=everywhere) == (None, None)


def test_an_open_order_does_not_hide_a_row_with_a_product_only_others_received(env):  # noqa: F811
    """The correction scripts: the row has a product its distributor only ordered."""
    line = ImportDistributorSiStagingLine(
        import_job_id=env.job.id, source_row_number=1, raw_product_token=env.name, resolved_product_id=env.new,
        resolved_distributor_id=env.distributor, transaction_date=DAY, quantity_sold=Decimal("1"),
        resolution_status="ready_sellout",
    )
    env.db.add(line)
    env.db.flush()

    def to_correct():
        return [r[0] for r in env.db.execute(text(_misassign_candidate_sql()), {"jid": env.job.id})]

    _ordered(env, env.new, date(2026, 10, 26))
    assert to_correct() == []  # nobody received it
    _received(env, env.new, date(2026, 9, 1), distributor=_distributor(env))
    assert to_correct() == [line.id]
    _sent(env, env.new, date(2026, 10, 5))
    assert to_correct() == []
