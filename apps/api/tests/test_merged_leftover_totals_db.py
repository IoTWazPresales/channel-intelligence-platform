"""The leftover totals after an import equal a count per merged id, with leftovers in several tables.

cip_test only. One transaction, always rolled back, at REPEATABLE READ so that rows other tests
commit meanwhile do not change the totals. It runs as a role that is subject to row security.

Before, the totals ran one count per merged id per column (335 customers x 49 columns), which took
about 19 minutes after every import. The per-id count is still the reference here, for the merged
ids this test adds.
"""

from __future__ import annotations

import uuid
from collections import Counter

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool
from tests._rls_role import engage_nonsuperuser_role, release_nonsuperuser_role

_CALENDAR_TENANT = "cip.customer_calendar_tenant_id"


@pytest.fixture()
def conn():
    from app.core.config import get_settings

    get_settings.cache_clear()
    url = get_settings().database_url_sync.replace("postgresql://", "postgresql+psycopg://", 1)
    eng = create_engine(url, poolclass=NullPool, isolation_level="REPEATABLE READ")
    connection = eng.connect()
    try:
        db = connection.execute(text("select current_database()")).scalar_one()
        print("current_database:", db)
        if db != "cip_test":
            pytest.skip(f"runs on cip_test only (current_database()={db})")
        connection.rollback()
        tx = connection.begin()
        engaged = engage_nonsuperuser_role(connection)
        try:
            yield connection
        finally:
            release_nonsuperuser_role(connection, engaged)
            tx.rollback()
    finally:
        connection.close()
        eng.dispose()


def _add(conn, table: str, **values) -> int:
    names = ", ".join(values)
    marks = ", ".join(f":{name}" for name in values)
    return int(conn.execute(text(f"insert into {table} ({names}) values ({marks}) returning id"), values).scalar_one())


def _customer(conn, tenant: str, code: str, status: str, merged_into: int | None = None) -> int:
    return _add(conn, "dim_customer", tenant_id=tenant, code=code, name=code, customer_status=status,
                is_key_account=False, merged_into_customer_id=merged_into)


def _distributor(conn, code: str, status: str, merged_into: int | None = None) -> int:
    return _add(conn, "dim_distributor", code=code, name=code, distributor_status=status,
                merged_into_distributor_id=merged_into)


def _shipment(conn, key: str, **ids) -> None:
    _add(conn, "fact_inbound_shipment", source_key=key, source_row_number=1, report_type="t", line_state="t",
         raw_source_row="{}", product_resolution_status="t", distributor_resolution_status="t", status="t", **ids)


def _calendar_event(conn, tenant: str, customer_id: int, name: str) -> None:
    conn.execute(text("select set_config(:g, :t, true)"), {"g": _CALENDAR_TENANT, "t": tenant})
    _add(conn, "customer_calendar_event", tenant_id=tenant, customer_id=customer_id, name=name, kind="campaign",
         start_date="2026-03-01", end_date="2026-03-10", upload_id=name)
    conn.execute(text("select set_config(:g, '', true)"), {"g": _CALENDAR_TENANT})


def _tables_read(conn, count) -> tuple[int, Counter]:
    """The total, and how often each table was counted."""
    seen: Counter = Counter()

    def note(_conn, _cursor, statement, _parameters, _context, _many):  # noqa: ANN001
        if statement.lstrip().startswith("SELECT count("):
            seen[statement.rsplit(" FROM ", 1)[1].split()[0]] += 1

    event.listen(conn, "before_cursor_execute", note)
    try:
        return count(), seen
    finally:
        event.remove(conn, "before_cursor_execute", note)


def test_customer_total_equals_the_count_per_merged_customer_in_two_tenants(conn) -> None:
    from app.services.customer_leftover_repair import (
        leftover_fk_counts,
        leftover_row_total_across_merged_losers,
        list_merged_losers,
    )

    tag = uuid.uuid4().hex[:8]
    one, two = f"lo-1-{tag}", f"lo-2-{tag}"
    session = Session(bind=conn, join_transaction_mode="create_savepoint")
    before = leftover_row_total_across_merged_losers(session)

    keeper = _customer(conn, one, f"LO-{tag}-keep", "active")
    pointer = _customer(conn, one, f"LO-{tag}-ptr", "active", keeper)  # merged by its pointer only
    status = _customer(conn, one, f"LO-{tag}-sts", "Merged")  # merged by its status only
    other = _customer(conn, two, f"LO-{tag}-two", "merged")
    clean = _customer(conn, two, f"LO-{tag}-cln", "merged")
    for n, customer_id in enumerate((keeper, pointer, pointer, status, other)):
        _add(conn, "customer_source_token_alias", customer_id=customer_id, raw_token=f"{tag}-{n}",
             normalized_token=f"{tag}-{n}", status="approved")
        _add(conn, "customer_location", customer_id=customer_id, location_code=f"{tag}-{n}", location_name="x",
             location_type="store", is_active=True)
    _shipment(conn, f"{tag}-both", customer_id=pointer, resolved_customer_id=pointer)  # one row, two references
    _shipment(conn, f"{tag}-mixed", customer_id=keeper, resolved_customer_id=other)
    _calendar_event(conn, one, keeper, f"{tag}-k")
    _calendar_event(conn, one, pointer, f"{tag}-p")
    _calendar_event(conn, two, other, f"{tag}-o1")
    _calendar_event(conn, two, other, f"{tag}-o2")
    # Forced row security really hides the calendar rows while no tenant is bound.
    hidden = text("select count(*) from customer_calendar_event where customer_id = :c")
    assert conn.execute(hidden, {"c": other}).scalar_one() == 0

    per_customer = {cid: leftover_fk_counts(session, cid) for cid in (pointer, status, other, clean)}
    assert per_customer[pointer] == {
        "customer_source_token_alias.customer_id": 2,
        "customer_location.customer_id": 2,
        "fact_inbound_shipment.customer_id": 1,
        "fact_inbound_shipment.resolved_customer_id": 1,
        "customer_calendar_event.customer_id": 1,
    }
    assert per_customer[other]["customer_calendar_event.customer_id"] == 2
    assert per_customer[clean] == {}
    expected = sum(sum(counts.values()) for counts in per_customer.values())
    assert expected == 14

    total, seen = _tables_read(conn, lambda: leftover_row_total_across_merged_losers(session))
    assert total - before == expected
    assert conn.execute(text("select current_setting(:g, true)"), {"g": _CALENDAR_TENANT}).scalar() in (None, "")

    # The number of reads does not grow with the number of merged customers.
    tenants = conn.execute(
        text("select count(distinct tenant_id) from dim_customer where id = any(:ids)"),
        {"ids": [row[0] for row in list_merged_losers(session)]},
    ).scalar_one()
    assert seen.pop("customer_calendar_event") == tenants
    assert len(seen) > 20 and set(seen.values()) == {1}, seen
    session.close()


def test_distributor_total_equals_the_count_per_merged_distributor(conn) -> None:
    from app.services.distributor_fk_discovery import discover_distributor_fk_columns
    from app.services.imports.merged_id_leftover_check import distributor_leftover_row_total

    tag = uuid.uuid4().hex[:8]
    session = Session(bind=conn, join_transaction_mode="create_savepoint")
    before = distributor_leftover_row_total(session)

    keeper = _distributor(conn, f"LO-{tag}-keep", "active")
    pointer = _distributor(conn, f"LO-{tag}-ptr", "active", keeper)
    status = _distributor(conn, f"LO-{tag}-sts", "Merged")
    customer = _customer(conn, f"lo-{tag}", f"LO-{tag}-cust", "active")
    conn.execute(text("update dim_customer set preferred_distributor_id = :d where id = :c"),
                 {"d": status, "c": customer})
    for n, distributor_id in enumerate((keeper, pointer, pointer, status)):
        _add(conn, "distributor_source_token_alias", distributor_id=distributor_id, raw_token=f"{tag}-{n}",
             normalized_token=f"{tag}-{n}", status="approved")
        _add(conn, "distributor_location", distributor_id=distributor_id, location_code=f"{tag}-{n}",
             location_name="x", location_type="hub", is_active=True)
    _shipment(conn, f"{tag}-both", distributor_id=pointer, resolved_distributor_id=pointer)
    _shipment(conn, f"{tag}-mixed", distributor_id=keeper, resolved_distributor_id=status)

    expected = 0
    for table, column in discover_distributor_fk_columns(session):
        if (table, column) != ("dim_distributor", "merged_into_distributor_id"):
            for distributor_id in (pointer, status):
                expected += conn.execute(
                    text(f"SELECT count(*) FROM {table} WHERE {column} = :d"), {"d": distributor_id}
                ).scalar_one()
    assert expected == 10

    total, seen = _tables_read(conn, lambda: distributor_leftover_row_total(session))
    assert total - before == expected
    assert len(seen) > 10 and set(seen.values()) == {1}, seen
    session.close()
