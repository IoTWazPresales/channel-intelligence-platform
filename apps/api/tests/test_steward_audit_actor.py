"""Steward audit: who did it, and what the list shows."""

import pytest

from app.services.steward_audit import _actor_fields


def test_actor_fields_session_user():
    uid, actor, tenant = _actor_fields(
        {"id": "12", "email": "a@b.co", "display_name": "Ann", "tenant_id": "default"}
    )
    assert uid == 12
    assert actor == "Ann"
    assert tenant == "default"


def test_actor_fields_stub_demo_user():
    uid, actor, tenant = _actor_fields({"id": "demo-user", "role": "admin", "tenant_id": "default"})
    assert uid is None
    assert actor == "demo-user"
    assert tenant == "default"


def test_actor_fields_none():
    uid, actor, tenant = _actor_fields(None)
    assert uid is None
    assert actor == "anonymous"
    assert tenant == "default"


@pytest.mark.anyio
async def test_the_audit_list_answers_without_the_rows_kept_for_an_undo() -> None:
    """Through the driver the API uses; reads cip_test only inside a rolled-back transaction."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.api.v1.endpoints.steward_audit import list_steward_audit
    from app.db.session import engine
    from app.models.steward_audit import StewardAuditEvent
    from app.services.imports.stored_row_fill.base import FILL, IMAGES

    async with engine.connect() as conn:
        outer = await conn.begin()
        try:
            if (await conn.execute(text("select current_database()"))).scalar_one() != "cip_test":
                pytest.skip("cip_test only")
            db = AsyncSession(bind=conn, expire_on_commit=False)
            db.add(StewardAuditEvent(
                tenant_id="default", actor="Someone", action=FILL, importer="shipments",
                payload_json={"summary": {"rows": 1}, IMAGES: [{"table": "x"}]},
            ))
            await db.flush()
            out = await list_steward_audit(
                db=db, user={"tenant_id": "default"}, importer=None, import_job_id=None, action=FILL, limit=1
            )
            assert out["events"][0]["payload_json"] == {"summary": {"rows": 1}}
            await db.close()
        finally:
            await outer.rollback()
    await engine.dispose()
