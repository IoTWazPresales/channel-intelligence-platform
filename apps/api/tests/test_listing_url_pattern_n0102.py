"""N-0102: product URL patterns come from confirmed listing URLs.

The URLs and seeds are fixed samples of the confirmed rows this was built on (Nov 2026).
They were read from live cip before, so the test failed when a retailer changed its
addresses. Pattern writes run only on cip_test and roll back.
"""

from __future__ import annotations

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
# market: confirmed URLs, product pattern, page id of the first URL
CONFIRMED = {
    "amazon": (
        [
            "https://www.amazon.co.za/dp/B0DGGBSFZR",
            "https://www.amazon.co.za/dp/B0C6CWMX2F",
            "https://www.amazon.co.za/dp/B0CND6Z887",
        ],
        "https://www.amazon.co.za/dp/{page_id}",
        "B0DGGBSFZR",
    ),
    "evetech": (
        [
            "https://www.evetech.co.za/asus-laptops/laptops-for-sale/40354",
            "https://www.evetech.co.za/asus-laptops/laptops-for-sale/40394",
            "https://www.evetech.co.za/asus-laptops/laptops-for-sale/42030",
        ],
        "https://www.evetech.co.za/asus-laptops/laptops-for-sale/{page_id}",
        "40354",
    ),
    "takealot": (
        [
            "https://www.takealot.com/asus-zenscreen-mb169ck-15-6-inch-fhd-ips-portable-monitor/PLID98174082",
            "https://www.takealot.com/asus-rog-xbox-ally-x-amd-ryzen-z2-extr-24gb-ram-1tb-handheld-gam/PLID99667176",
            "https://www.takealot.com/asus-expertbook-p1-pm1503cda-15-6-fhd-amd-ryzen-5-8gb-ddr5-512gb/PLID100617233",
        ],
        "https://www.takealot.com/{slug}/PLID{page_id}",
        "98174082",
    ),
}
# Proposed seeds of the proof market: model names, not page ids.
SEEDS = (
    "X1504VA-I38512BL2W",
    "X1504VA-I78512BL0W-P",
    "M1502YA-58512S2W",
    "P1503CVA-I58512G0X",
    "FA506NCG-78512B0W",
    "PM1503CDA-R716512G0X",
)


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