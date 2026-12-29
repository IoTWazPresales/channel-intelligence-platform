"""N-0102: product URL patterns come from confirmed listing URLs.

The URLs and the 63 seeds are fixed copies of the confirmed rows (fixtures/listing_confirmed_urls.json,
copied on 30 Dec 2026). They were read from live cip before, so the test failed when a retailer
changed its addresses. Evetech did: the addresses this was built on are below, today's are in the file and
have no pattern (BACKLOG-345). Pattern writes run only on cip_test and roll back.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.sync_url import sqlalchemy_sync_engine_url
from app.models.listing_site import ListingSite
from app.services.listing_capture.url_pattern import (
    NO_PATTERN,
    PATTERN_ACTOR,
    WRITE_DATABASE,
    derive_listing_url_pattern,
    page_for_external_id,
    write_listing_url_pattern,
)

_SLASH = chr(47)
PROOF_MARKET = "evetech"
_ROWS = json.loads((Path(__file__).parent / "fixtures" / "listing_confirmed_urls.json").read_text(encoding="utf-8"))
# market: confirmed URLs, product pattern, page id of the first URL
CONFIRMED = {
    "amazon": (_ROWS["amazon"], "https://www.amazon.co.za/dp/{page_id}", "B08B9WQFTL"),
    "evetech": (
        [
            "https://www.evetech.co.za/asus-laptops/laptops-for-sale/40354",
            "https://www.evetech.co.za/asus-laptops/laptops-for-sale/40394",
            "https://www.evetech.co.za/asus-laptops/laptops-for-sale/42030",
        ],
        "https://www.evetech.co.za/asus-laptops/laptops-for-sale/{page_id}",
        "40354",
    ),
    "takealot": (_ROWS["takealot"], "https://www.takealot.com/{slug}/PLID{page_id}", "100947350"),
}
# Proposed seeds of the proof market: model names, not page ids.
SEEDS = _ROWS["evetech_seeds"]


def test_the_fixed_rows_are_complete() -> None:
    assert {name: len(rows) for name, rows in _ROWS.items()} == {
        "amazon": 51, "takealot": 36, "evetech_2026_12": 55, "evetech_seeds": 63,
    }


def test_todays_evetech_addresses_have_no_pattern_and_give_no_page() -> None:
    """The name before the page number changes per product. Known gap (BACKLOG-345): no pattern, and so no
    guessed page for any seed. A change that finds a pattern must reproduce all 55 addresses."""
    derived = derive_listing_url_pattern(_ROWS["evetech_2026_12"])
    assert derived is None
    assert {page_for_external_id(derived, seed) for seed in SEEDS} == {NO_PATTERN}


@pytest.mark.parametrize("market", sorted(CONFIRMED))
def test_confirmed_urls_give_one_pattern_that_reproduces_them(market: str) -> None:
    urls, product_url_pattern, first_page_id = CONFIRMED[market]
    derived = derive_listing_url_pattern(urls)
    assert derived is not None, market + " " + NO_PATTERN
    assert derived.product_url_pattern == product_url_pattern
    assert derived.page_id(urls[0]) == first_page_id
    assert all(derived.reproduces(url) for url in urls)


def test_a_seed_that_is_not_a_page_id_gets_no_page() -> None:
    urls, _product, page_id = CONFIRMED[PROOF_MARKET]
    derived = derive_listing_url_pattern(urls)
    assert [page_for_external_id(derived, seed) for seed in SEEDS] == [NO_PATTERN] * len(SEEDS)
    # The same call does fill a real page id, so the answer above is not simply always "no".
    assert page_for_external_id(derived, page_id) == urls[0]


@pytest.fixture
def session():
    engine = create_engine(sqlalchemy_sync_engine_url(get_settings().database_url_sync))
    with engine.connect() as conn:
        database = conn.execute(text("select current_database()")).scalar()
        print("write_current_database()=" + str(database))
        if database != WRITE_DATABASE:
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


def _proof_row(db: Session, site_key: str) -> ListingSite:
    row = ListingSite(
        tenant_id="default",
        site_key=site_key,
        display_name="N0102 pattern proof",
        is_active=True,
    )
    db.add(row)
    db.flush()
    return row


def test_write_pattern_on_cip_test_rolls_back(session: Session) -> None:
    urls = CONFIRMED[PROOF_MARKET][0]
    row = _proof_row(session, "n0102pat")
    result = write_listing_url_pattern(session, row, urls)
    assert result["written"] is True
    assert result["database"] == WRITE_DATABASE
    assert row.product_url_pattern == result["product_url_pattern"]
    assert row.page_id_pattern == result["page_id_pattern"]
    assert row.adapter_key is None
    assert row.updated_by == PATTERN_ACTOR
    print("cip_test product_url_pattern=" + str(row.product_url_pattern))
    print("cip_test page_id_pattern=" + str(row.page_id_pattern))


def _sample_url(host: str, *segments: str) -> str:
    return "https" + chr(58) + _SLASH + _SLASH + host + _SLASH + _SLASH.join(segments)


def test_mismatch_does_not_write(session: Session) -> None:
    row = _proof_row(session, "n0102miss")
    urls = [
        _sample_url("one.example.test", "dp", "111"),
        _sample_url("two.example.test", "dp", "222"),
    ]
    result = write_listing_url_pattern(session, row, urls)
    assert result["written"] is False
    assert result["reason"] == NO_PATTERN
    assert result["database"] == WRITE_DATABASE
    assert row.product_url_pattern is None
    assert row.page_id_pattern is None


class _CipDatabase:
    def scalar(self):
        return "cip"


class _CipSession:
    def execute(self, statement):
        del statement
        return _CipDatabase()


def test_refuses_database_named_cip() -> None:
    result = write_listing_url_pattern(_CipSession(), None, [])
    assert result["written"] is False
    assert result["database"] == "cip"
    assert result["reason"] == "refusing write on cip"