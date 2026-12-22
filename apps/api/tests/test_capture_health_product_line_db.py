"""Capture-health counts follow the caller's product-line scope. cip_test only.

GET /listing-capture/capture-health opens SessionLocal, the same factory as the other
listing reads. The router binds cip.product_lines for a numeric app_user, and the
session listener applies it. The site counts also state cip_product_line_visible, so a
role that bypasses row security still counts only the caller's lines.

Fails (does not skip) unless current_database() is cip_test. A missing product-line
scope fails the listings_due assertions. Do not point it at cip.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db.session_sync import SessionLocal
from app.main import app
from app.models.dimensions import DimCustomer, DimProduct
from app.models.iam import AppUser, Tenant
from app.models.listing_capture import CustomerListing, ListingObservation
from app.models.product_line_access import UserProductLineAccess

# Stub auth resolves the user by id and does not check this column. It is not a credential.
_UNUSED_AUTH_COLUMN = "unused"


def _database_name() -> str:
    with SessionLocal() as session:
        return str(session.execute(text("select current_database()")).scalar_one())


_HEALTH_PRIVATE = (
    "listing_id",
    "listing_ids",
    "observed_ids",
    "failed_ids",
    "remaining_ids",
    "observed_markers",
    "activation_listing_ids",
)


def _walk_health(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _walk_health(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_health(item)


def _assert_health_omits_listing_evidence(body: dict, listing_ids: list[int], markers: list[str]) -> None:
    dumped = str(body)
    for marker in markers:
        assert marker not in dumped
    for node in _walk_health(body):
        for key in _HEALTH_PRIVATE:
            assert key not in node
        assert "secret-marker" not in str(node.get("marker") or "")


def test_capture_health_counts_honour_the_callers_product_line(monkeypatch) -> None:
    try:
        db_name = _database_name()
    except Exception as exc:  # pragma: no cover - environment
        pytest.fail(f"no database: {type(exc).__name__}", pytrace=False)
    print("current_database()", db_name)
    if db_name != "cip_test":
        pytest.fail(
            f"capture-health product-line test runs on cip_test only (current_database()={db_name})",
            pytrace=False,
        )

    tag = uuid.uuid4().hex[:10]
    tenant_id = f"health-{tag}"
    line_in = f"line-in-{tag}"
    line_out = f"line-out-{tag}"
    marketplace = f"shop-{tag}"
    viewer_id = admin_id = empty_id = customer_id = None
    listing_ids: list[int] = []
    product_ids: list[int] = []
    markers: list[str] = []

    with SessionLocal() as session:
        session.add(Tenant(id=tenant_id, name=f"Health {tag}"))
        session.flush()
        viewer = AppUser(
            tenant_id=tenant_id,
            email=f"viewer-{tag}@example.invalid",
            password_hash=_UNUSED_AUTH_COLUMN,
            display_name=f"Viewer {tag}",
            role="viewer",
        )
        admin = AppUser(
            tenant_id=tenant_id,
            email=f"admin-{tag}@example.invalid",
            password_hash=_UNUSED_AUTH_COLUMN,
            display_name=f"Admin {tag}",
            role="admin",
        )
        empty = AppUser(
            tenant_id=tenant_id,
            email=f"empty-{tag}@example.invalid",
            password_hash=_UNUSED_AUTH_COLUMN,
            display_name=f"Empty {tag}",
            role="viewer",
        )
        session.add_all([viewer, admin, empty])
        session.flush()
        viewer_id, admin_id, empty_id = int(viewer.id), int(admin.id), int(empty.id)
        session.add(
            UserProductLineAccess(
                tenant_id=tenant_id, user_id=viewer_id, product_line=line_in, can_edit=False
            )
        )
        customer = DimCustomer(
            code=f"hc-{tag}",
            name=f"Health customer {tag}",
            customer_status="active",
            is_key_account=False,
            tenant_id=tenant_id,
        )
        in_scope = DimProduct(
            tenant_id=tenant_id,
            sku=f"in-{tag}",
            name=f"In scope {tag}",
            product_line=line_in,
            is_active=True,
        )
        out_scope = DimProduct(
            tenant_id=tenant_id,
            sku=f"out-{tag}",
            name=f"Out of scope {tag}",
            product_line=line_out,
            is_active=True,
        )
        session.add_all([customer, in_scope, out_scope])
        session.flush()
        customer_id = int(customer.id)
        product_ids = [int(in_scope.id), int(out_scope.id)]
        older = datetime.now(UTC) - timedelta(days=2)
        newer = datetime.now(UTC) - timedelta(hours=1)
        in_listing = CustomerListing(
            customer_id=customer_id,
            product_id=in_scope.id,
            url=f"https://shop.example.test/{tag}/in",
            marketplace=marketplace,
            status="active",
            source="manual",
        )
        out_listing = CustomerListing(
            customer_id=customer_id,
            product_id=out_scope.id,
            url=f"https://shop.example.test/{tag}/out",
            marketplace=marketplace,
            status="active",
            source="manual",
        )
        session.add_all([in_listing, out_listing])
        session.flush()
        from app.services.listing_capture.activation import stamp_activation

        for listing in (in_listing, out_listing):
            stamped = stamp_activation(listing, operation="health-leak")
            markers.extend(item["marker"] for item in stamped)
        listing_ids = [int(in_listing.id), int(out_listing.id)]
        session.add_all(
            [
                ListingObservation(
                    listing_id=in_listing.id,
                    fetched_at=older,
                    extracted_price=111,
                    parser_version="t",
                    parse_status="ok",
                ),
                ListingObservation(
                    listing_id=out_listing.id,
                    fetched_at=newer,
                    extracted_price=222,
                    parser_version="t",
                    parse_status="ok",
                ),
            ]
        )
        session.commit()

    from app.services.listing_capture import autoconfig_schedule as schedule
    from app.services.listing_capture.site_pause import MemorySitePauseStore

    store = MemorySitePauseStore()
    monkeypatch.setattr(schedule, "default_continuation_store", lambda: store)
    schedule.save_pair_continuation(
        tenant_id,
        customer_id,
        marketplace,
        {
            "status": "finished",
            "poll": {
                "status": "partial",
                "listing_ids": listing_ids,
                "observed_ids": [listing_ids[0]],
                "failed_ids": [listing_ids[1]],
                "remaining_ids": [listing_ids[1]],
                "observed_markers": {str(listing_ids[0]): "secret-marker"},
                "batches": [
                    {"listing_ids": [listing_ids[0]], "status": "complete"},
                    {"listing_ids": [listing_ids[1]], "status": "failed"},
                ],
                "outcomes": {
                    str(listing_ids[0]): "observed",
                    str(listing_ids[1]): "error",
                },
            },
            "pending_operations": {str(listing_ids[1]): {"status": "queued"}},
        },
        store=store,
    )

    try:
        client = TestClient(app)
        empty = client.get(
            "/api/v1/listing-capture/capture-health",
            headers={"X-User-Id": str(empty_id)},
        )
        assert empty.status_code == 200, empty.text
        empty_body = empty.json()
        assert empty_body.get("data_unavailable") is not True
        assert empty_body["listings_due"] == 0
        _assert_health_omits_listing_evidence(empty_body, listing_ids, markers)
        empty_pairs = [
            row for row in empty_body.get("pair_setup") or [] if row.get("site_key") == marketplace
        ]
        assert empty_pairs == []

        scoped = client.get(
            "/api/v1/listing-capture/capture-health",
            headers={"X-User-Id": str(viewer_id)},
        )
        assert scoped.status_code == 200, scoped.text
        scoped_body = scoped.json()
        assert scoped_body.get("data_unavailable") is not True
        assert scoped_body["listings_due"] == 1
        scoped_site = next(row for row in scoped_body["sites"] if row["site_key"] == marketplace)
        assert scoped_site["listings_due"] == 1
        assert scoped_site["newest_observation"]["price"] == 111
        _assert_health_omits_listing_evidence(scoped_body, listing_ids, markers)
        scoped_pair = next(
            row for row in scoped_body["pair_setup"] if row.get("site_key") == marketplace
        )
        assert scoped_pair["pending_activation_count"] == 1
        assert scoped_pair["continuation"]["poll"]["intended_count"] == 1
        assert scoped_pair["continuation"]["poll"]["outstanding_count"] == 0

        wide = client.get(
            "/api/v1/listing-capture/capture-health",
            headers={"X-User-Id": str(admin_id)},
        )
        assert wide.status_code == 200, wide.text
        wide_body = wide.json()
        assert wide_body["listings_due"] == 2
        wide_site = next(row for row in wide_body["sites"] if row["site_key"] == marketplace)
        assert wide_site["listings_due"] == 2
        # The newer reading belongs to the other product line, so only the admin sees it.
        assert wide_site["newest_observation"]["price"] == 222
        _assert_health_omits_listing_evidence(wide_body, listing_ids, markers)
        wide_pair = next(row for row in wide_body["pair_setup"] if row.get("site_key") == marketplace)
        assert wide_pair["pending_activation_count"] == 2
        assert wide_pair["continuation"]["poll"]["intended_count"] == 2
        assert wide_pair["continuation"]["poll"]["outstanding_count"] == 1
    finally:
        with SessionLocal() as session:
            if listing_ids:
                session.execute(
                    text("delete from listing_observation where listing_id = any(:ids)"),
                    {"ids": listing_ids},
                )
                session.execute(
                    text("delete from customer_listing where id = any(:ids)"),
                    {"ids": listing_ids},
                )
            if product_ids:
                session.execute(text("delete from dim_product where id = any(:ids)"), {"ids": product_ids})
            if customer_id is not None:
                session.execute(text("delete from dim_customer where id = :id"), {"id": customer_id})
            session.execute(
                text("delete from user_product_line_access where tenant_id = :tid"),
                {"tid": tenant_id},
            )
            session.execute(text("delete from app_user where tenant_id = :tid"), {"tid": tenant_id})
            session.execute(text("delete from tenant where id = :tid"), {"tid": tenant_id})
            session.commit()
