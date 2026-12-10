"""CST upload feed selection, eligibility and layout endpoints."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

ADMIN = {"X-User-Role": "admin"}
FILE = ("files", ("a.csv", b"SKU,Units\nA1,1\n", "text/csv"))


def test_reporting_customers_and_layouts_are_listed() -> None:
    with TestClient(app) as client:
        r = client.get("/api/v1/imports/cst/reporting-customers", headers=ADMIN)
        assert r.status_code == 200
        for row in r.json():
            assert {"id", "name", "layout_count"} <= set(row)
            assert "code" not in row  # the name alone identifies a customer on screen
        assert client.get("/api/v1/imports/cst/layouts", params={"customer_id": 0}, headers=ADMIN).status_code == 404
        assert client.get("/api/v1/imports/cst/layouts", headers=ADMIN).status_code == 400


def test_unknown_layout_patch_is_404_and_a_blank_name_is_refused() -> None:
    with TestClient(app) as client:
        assert client.patch("/api/v1/imports/cst/layouts/0", json={"name": "x"}, headers=ADMIN).status_code == 404
        assert client.patch("/api/v1/imports/cst/layouts/0", json={"name": ""}, headers=ADMIN).status_code == 422


def test_upload_requires_an_active_customer_or_a_feed_and_worksheet() -> None:
    with TestClient(app) as client:
        r = client.post("/api/v1/imports/cst/batch-jobs", data={"customer_id": "0"}, files=[FILE], headers=ADMIN)
        assert r.status_code == 400 and "active customer" in r.json()["detail"]
        r = client.post("/api/v1/imports/cst/batch-propose", data={"customer_id": "0"}, files=[FILE], headers=ADMIN)
        assert r.status_code == 400 and "active customer" in r.json()["detail"]
        # A selected feed requires a worksheet.
        r = client.post("/api/v1/imports/cst/batch-jobs", data={"source_id": "1"}, files=[FILE], headers=ADMIN)
        assert r.status_code == 400 and "worksheet" in r.json()["detail"]

def test_slow_worksheet_read_releases_the_authenticated_transaction(monkeypatch):
    import asyncio
    import io

    from openpyxl import Workbook
    from sqlalchemy import text

    from app.core import security
    from app.services.imports import cst_file_preview

    auth_session = None
    held_seconds = 0.7
    reader = cst_file_preview.read_in_child
    authenticate = security._resolve_stub_app_user

    async def timed_auth(db, user_id):
        nonlocal auth_session
        database = await db.scalar(text("SELECT current_database()"))
        print(f"current_database() = {database}")
        assert database == "cip_test"
        user = await authenticate(db, user_id)
        await db.execute(text("SET LOCAL idle_in_transaction_session_timeout = '200ms'"))
        auth_session = db
        return user

    async def slow_read(fn, files, expected, *args):
        assert auth_session is not None and not auth_session.in_transaction()
        await asyncio.sleep(held_seconds)
        result = await reader(fn, files, expected, *args)
        assert await auth_session.scalar(text("SELECT current_database()")) == "cip_test"
        await auth_session.rollback()
        return result

    monkeypatch.setattr(security, "_resolve_stub_app_user", timed_auth)
    monkeypatch.setattr(cst_file_preview, "read_in_child", slow_read)
    book = Workbook()
    book.active.title = "Detail"
    book.active.append(["Barcode", "Units"])
    book.active.append(["00100", 1])
    buf = io.BytesIO()
    book.save(buf)
    with TestClient(app) as client:
        r = client.post(
            "/api/v1/imports/cst/batch-propose",
            files=[("files", ("week.xlsx", buf.getvalue(), "application/octet-stream"))],
            data={"sheet": "Detail"}, headers=ADMIN,
        )
    assert r.status_code == 200, r.text
    assert r.json()["file_count"] == 1
