"""BACKLOG-342: a price comes from what the page shows for its own product. Old misreadings are marked.

The two pages are cut from saved pages of a shop without structured price data.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.core.config import get_settings
from app.db.sync_url import sqlalchemy_sync_engine_url
from app.models.dimensions import DimCustomer
from app.models.listing_capture import CustomerListing, ListingObservation
from app.services.listing_capture.observation import compress_snapshot, parse_snapshot_text
from scripts.ops.mark_misread_listing_prices import find, mark, undo
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

PAGES = Path(__file__).parent / "fixtures" / "web_discovery"
OWN = (PAGES / "saved_page_own_price.html").read_text(encoding="utf-8")
NONE = (PAGES / "saved_page_no_own_price.html").read_text(encoding="utf-8")


def read(page: str):
    return parse_snapshot_text(page, marketplace="shop")


def test_a_saved_page_gives_the_shown_price_not_the_digits_of_a_picture_address():
    assert "SR116,116" in OWN  # what the old reader stored as R116,116
    assert (read(OWN).parse_status, read(OWN).price) == ("ok", 369.0)


def test_a_saved_page_without_its_own_price_does_not_take_another_products():
    assert "R 23 867.00" in NONE.replace("\xa0", " ")  # the newer model's price
    found = read(NONE)
    assert (found.parse_status, found.price) == ("parse_failed", None)
    assert found.flags["reason"] == "no_price_found"


@pytest.mark.parametrize(
    ("page", "price"),
    [
        ("<p>R12 999.00</p>", 12999.0),
        ("<p>R599</p>", 599.0),
        ("<b>R1 696</b><span>R1 696.75</span>", 1696.75),
        ("<h1>AMD R5-7520U 8GB</h1><p>R 7,499</p>", 7499.0),
        ('<a href="/x">Chairs under R4000</a><p>Ask in store</p>', None),
        ('<script>{"text":"Chairs under R4000"}</script><p>2026 model</p>', None),
        ('<div data-token="aR3520911266375">Sold out</div>', None),
    ],
)
def test_only_a_shown_amount_is_a_price(page, price):
    assert read(page).price == price


@pytest.fixture
def session():
    engine = create_engine(sqlalchemy_sync_engine_url(get_settings().database_url_sync))
    with engine.connect() as conn:
        if conn.execute(text("select current_database()")).scalar() != "cip_test":
            pytest.skip("cip_test only")
        conn.rollback()
        outer = conn.begin()
        db = Session(bind=conn, join_transaction_mode="create_savepoint")
        try:
            yield db
        finally:
            db.close()
            outer.rollback()
    engine.dispose()


def test_misreadings_are_marked_and_can_be_put_back(session):
    shop = DimCustomer(code="MISREAD-T", name="MISREAD-T")
    session.add(shop)
    session.flush()
    start = datetime(2026, 10, 1, tzinfo=UTC)
    rows = {}

    def reading(name, listing, price, page=None, method="html_zar", **flags):
        rows[name] = ListingObservation(
            listing_id=listing.id,
            fetched_at=start + timedelta(hours=len(rows)),
            http_status=200,
            raw_snapshot=compress_snapshot(page) if page else None,
            parser_version="old",
            extracted_price=price,
            parse_status="ok",
            parse_flags={"method": method, **flags},
        )

    listings = [
        CustomerListing(customer_id=shop.id, marketplace="misread-shop", url=f"https://shop.test/{n}", status="active")
        for n in range(2)
    ]
    session.add_all(listings)
    session.flush()
    one, two = listings
    reading("picture", one, 116116, OWN)
    reading("picture, unchanged", one, 116116, snapshot_skipped="unchanged")
    reading("right", one, 369, OWN)
    reading("right, unchanged", one, 369, snapshot_skipped="unchanged")
    reading("other product", two, 23867, NONE)
    reading("no page to check", two, 555, snapshot_skipped="unchanged")
    reading("too small", two, 19, method="html_regex", snapshot_cleared={"reason": "retention"})
    reading("structured", two, 116116, NONE, method="structured_data")
    session.add_all(rows.values())
    session.flush()
    name_of = {row.id: name for name, row in rows.items()}
    before = {name: (row.extracted_price, row.parse_status, dict(row.parse_flags)) for name, row in rows.items()}

    found = find(session, "misread-shop")
    wrong = {"picture", "picture, unchanged", "other product", "too small"}
    assert {name_of[i] for i in found.misread} == wrong
    assert {name_of[i] for i in found.kept} == {"right", "right, unchanged"}
    assert [name_of[i] for i in found.unknown] == ["no page to check"]

    assert mark(session, found, actor="test") == 4
    session.expire_all()
    for name, row in rows.items():
        assert (row.parse_status, row.extracted_price is None) == (("parse_failed", True) if name in wrong else ("ok", False))
    assert rows["picture"].parse_flags["misread_price"]["price"].startswith("116116")
    assert find(session, "misread-shop").misread == {}

    assert undo(session, "misread-shop") == 4
    session.expire_all()
    assert {n: (r.extracted_price, r.parse_status, dict(r.parse_flags)) for n, r in rows.items()} == before
