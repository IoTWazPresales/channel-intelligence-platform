"""N-0038 (BACKLOG-136 / BACKLOG-141) — CPOR write role matrix and shipment steward gates.

No database access: route introspection, plus TestClient calls with get_current_user / DB
dependencies overridden. Allowed-role requests use an invalid path parameter so they stop at
422 validation (after the role check has passed) and never reach a handler or SessionLocal.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.api.deps import get_db
from app.api.v1.endpoints.cpor_payment_evidence import _sync_db
from app.core.security import Role, get_current_user
from app.main import app

_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_REQUIRE_ROLES_DEP_QUALNAME = "require_roles.<locals>._dep"

_PLANNER = frozenset({Role.PLANNER, Role.ADMIN})
_STEWARD_PLANNER = frozenset({Role.STEWARD, Role.PLANNER, Role.ADMIN})
_ADMIN = frozenset({Role.ADMIN})
_SHIPMENT_STEWARD = frozenset({Role.ADMIN, Role.STEWARD})

_P = "/api/v1/cpor"

# The role matrix (IMPL.md N-0038). Every CPOR write route must appear here with its allowed set.
_CPOR_WRITE_MATRIX: dict[tuple[str, str], frozenset[Role]] = {
    # cpor_cases.py — case lifecycle / settle / claim evidence / promo plan
    ("POST", f"{_P}/cases"): _PLANNER,
    ("PATCH", f"{_P}/cases/{{case_id}}"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/intelligence-exclude"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/supersede/preview"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/supersede"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/supersede/restore"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/lines"): _PLANNER,
    ("PATCH", f"{_P}/cases/{{case_id}}/lines/{{line_id}}"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/lines/{{line_id}}/void"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/lines/{{line_id}}/restore"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/lines/{{line_id}}/split-layers"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/recompute"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/cip-quantities"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/transition"): _PLANNER,
    ("POST", f"{_P}/intelligence/promo-plan-draft/recompute"): _PLANNER,
    ("POST", f"{_P}/intelligence/promo-plan-draft/create-case"): _PLANNER,
    ("POST", f"{_P}/intelligence/promo-plan-draft/auto-propose"): _PLANNER,
    ("POST", f"{_P}/intelligence/promo-plan-draft/aged-stock-action"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/claim-evidence/import"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/settlement/rollup"): _PLANNER,
    # case_approval.py (N-0082) — the planner sends and revokes the customer's case link
    ("POST", f"{_P}/cases/{{case_id}}/approval-link"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/approval-link/revoke"): _PLANNER,
    # cpor_exports.py
    ("POST", f"{_P}/cases/{{case_id}}/export"): _PLANNER,
    ("POST", f"{_P}/cases/{{case_id}}/export-profile"): _PLANNER,
    # cpor_fx.py
    ("POST", f"{_P}/fx/rates/fetch"): _PLANNER,
    ("POST", f"{_P}/fx/backfill-confirm"): _PLANNER,
    ("POST", f"{_P}/fx/declare-mode"): _PLANNER,
    # cpor_historical_import.py — Import Centre type: admin, steward, planner (Warren 11 Dec 2026;
    # was ADMIN-only under N-0038)
    ("PUT", f"{_P}/historical-import/jobs/{{job_id}}/field-mapping"): _STEWARD_PLANNER,
    ("POST", f"{_P}/historical-import/jobs/{{job_id}}/map-token"): _STEWARD_PLANNER,
    ("POST", f"{_P}/historical-import/jobs/{{job_id}}/steward-bulk-preview"): _STEWARD_PLANNER,
    ("POST", f"{_P}/historical-import/jobs/{{job_id}}/steward-bulk-apply"): _STEWARD_PLANNER,
    ("POST", f"{_P}/historical-import/jobs/{{job_id}}/bulk-map-token"): _STEWARD_PLANNER,
    ("POST", f"{_P}/historical-import/jobs/{{job_id}}/validate"): _STEWARD_PLANNER,
    ("POST", f"{_P}/historical-import/jobs/{{job_id}}/apply"): _STEWARD_PLANNER,
    ("POST", f"{_P}/historical-import/jobs/{{job_id}}/resolution-plan"): _STEWARD_PLANNER,
    ("POST", f"{_P}/historical-import/jobs/{{job_id}}/product-versions/choose"): _STEWARD_PLANNER,
    ("POST", f"{_P}/historical-import/jobs/{{job_id}}/product-versions/undo"): _STEWARD_PLANNER,
    ("POST", f"{_P}/historical-import/jobs/{{job_id}}/matched-names/undo-preview"): _STEWARD_PLANNER,
    ("POST", f"{_P}/historical-import/jobs/{{job_id}}/matched-names/undo"): _STEWARD_PLANNER,
    ("POST", f"{_P}/historical-import/jobs/{{job_id}}/resolution-plan/compute-async"): _STEWARD_PLANNER,
    ("POST", f"{_P}/historical-import/jobs/{{job_id}}/resolution-plan/apply-async"): _STEWARD_PLANNER,
    # cpor_payment_evidence.py — data-steward work
    ("PUT", f"{_P}/payment-evidence/jobs/{{job_id}}/field-mapping"): _STEWARD_PLANNER,
    ("POST", f"{_P}/payment-evidence/jobs/{{job_id}}/steward-bulk-preview"): _STEWARD_PLANNER,
    ("POST", f"{_P}/payment-evidence/jobs/{{job_id}}/steward-bulk-apply"): _STEWARD_PLANNER,
    ("POST", f"{_P}/payment-evidence/jobs/{{job_id}}/bulk-map-token"): _STEWARD_PLANNER,
    ("POST", f"{_P}/payment-evidence/jobs/{{job_id}}/matched-names/undo-preview"): _STEWARD_PLANNER,
    ("POST", f"{_P}/payment-evidence/jobs/{{job_id}}/matched-names/undo"): _STEWARD_PLANNER,
    ("POST", f"{_P}/payment-evidence/jobs/{{job_id}}/resolution-plan/apply-async"): _STEWARD_PLANNER,
    ("POST", f"{_P}/payment-evidence/links/apply"): _STEWARD_PLANNER,
    ("POST", f"{_P}/payment-evidence/jobs/{{job_id}}/re-resolve"): _STEWARD_PLANNER,
    ("POST", f"{_P}/payment-evidence/jobs/{{job_id}}/apply"): _STEWARD_PLANNER,
    ("POST", f"{_P}/payment-evidence/jobs/{{job_id}}/payment-checks"): _STEWARD_PLANNER,
}


def _dependant_calls(dependant) -> list:
    found: list = []
    if dependant is None:
        return found
    call = getattr(dependant, "call", None)
    if call is not None:
        found.append(call)
    for dep in getattr(dependant, "dependencies", None) or []:
        found.extend(_dependant_calls(dep))
    return found


def _allowed_roles(route: APIRoute) -> frozenset[Role] | None:
    """The allowed set captured by require_roles(...) on this route, or None when ungated."""
    for call in _dependant_calls(route.dependant):
        if getattr(call, "__qualname__", "") != _REQUIRE_ROLES_DEP_QUALNAME:
            continue
        for cell in call.__closure__ or ():
            if isinstance(cell.cell_contents, set):
                return frozenset(cell.cell_contents)
    return None


def _route_key(route: APIRoute) -> tuple[str, str]:
    methods = sorted(m for m in (route.methods or ()) if m not in {"HEAD", "OPTIONS"})
    return (methods[0] if methods else "", route.path)


def _cpor_routes() -> list[APIRoute]:
    return [r for r in app.routes if isinstance(r, APIRoute) and r.path.startswith(f"{_P}/")]


def test_every_cpor_write_route_matches_the_role_matrix():
    seen: dict[tuple[str, str], frozenset[Role] | None] = {}
    for route in _cpor_routes():
        if not (set(route.methods or ()) & _WRITE_METHODS):
            continue
        seen[_route_key(route)] = _allowed_roles(route)
    ungated = sorted(k for k, v in seen.items() if v is None)
    assert ungated == [], f"CPOR write routes without require_roles: {ungated}"
    unlisted = sorted(set(seen) - set(_CPOR_WRITE_MATRIX))
    assert unlisted == [], f"new CPOR write route missing from the N-0038 matrix: {unlisted}"
    missing = sorted(set(_CPOR_WRITE_MATRIX) - set(seen))
    assert missing == [], f"matrix routes not mounted: {missing}"
    wrong = {k: sorted(r.value for r in seen[k]) for k in seen if seen[k] != _CPOR_WRITE_MATRIX[k]}
    assert wrong == {}, f"CPOR write routes with the wrong allowed set: {wrong}"


def test_no_cpor_write_admits_viewer():
    for key, allowed in _CPOR_WRITE_MATRIX.items():
        assert Role.VIEWER not in allowed, key


# The only CPOR read that is not open to a viewer: the planner's view of a case's customer link
# (recipient email, open/expired/revoked state). N-0082. Named here so a new gated read still fails.
_PLANNER_ONLY_READS: dict[tuple[str, str], frozenset[Role]] = {
    ("GET", f"{_P}/cases/{{case_id}}/approval-link"): _PLANNER,
}


def test_cpor_reads_stay_authentication_only():
    gated_reads = {
        _route_key(r): _allowed_roles(r)
        for r in _cpor_routes()
        if "GET" in (r.methods or ()) and _allowed_roles(r) is not None
    }
    assert set(gated_reads) == set(_PLANNER_ONLY_READS), (
        f"CPOR GETs must stay readable by viewer: {sorted(set(gated_reads) - set(_PLANNER_ONLY_READS))}"
    )
    assert gated_reads == _PLANNER_ONLY_READS


def test_the_customer_approval_link_route_is_the_one_public_case_route():
    """N-0082 / D-0079: the customer opens one case with a random token and no sign-in, so the
    route carries no get_current_user and no role gate. It is allowed here by name; every other
    route under /api/v1/cpor still needs a session."""
    public = [
        r
        for r in app.routes
        if isinstance(r, APIRoute)
        and r.path == "/api/v1/case-approval"
    ]
    if not public:
        pytest.skip("commercial planner routes are not mounted in this environment")
    assert sorted(m for r in public for m in r.methods if m not in {"HEAD", "OPTIONS"}) == ["GET", "POST"]
    for route in public:
        calls = [getattr(c, "__name__", "") for c in _dependant_calls(route.dependant)]
        assert "get_current_user" not in calls
        assert _allowed_roles(route) is None
    # nothing else outside /auth is public: every other CPOR route needs get_current_user
    for route in _cpor_routes():
        names = [getattr(c, "__name__", "") for c in _dependant_calls(route.dependant)]
        assert "get_current_user" in names, route.path


def test_shipment_evidence_gates_admit_steward_and_admin():
    gated = {
        _route_key(r): _allowed_roles(r)
        for r in app.routes
        if isinstance(r, APIRoute) and r.path.startswith("/api/v1/shipment-evidence")
    }
    ungated_writes = [
        k for k, v in gated.items() if v is None and not k[0].startswith("GET")
    ]
    assert ungated_writes == [], f"shipment-evidence writes must be role-gated: {ungated_writes}"
    gated = {k: v for k, v in gated.items() if v is not None}
    assert len(gated) == 28
    wrong = {k: v for k, v in gated.items() if v != _SHIPMENT_STEWARD}
    assert wrong == {}, f"shipment steward gates must be ADMIN+STEWARD: {wrong}"


# --- behaviour through the real dependency chain ------------------------------------------------


def _mock_db():
    yield MagicMock()


@pytest.fixture
def as_role():
    role_box: dict[str, Role] = {}

    def override_user() -> dict:
        return {
            "id": f"n0038-{role_box['role'].value}",
            "role": role_box["role"],
            "email": None,
            "tenant_id": "default",
            "display_name": None,
        }

    app.dependency_overrides[get_current_user] = override_user
    app.dependency_overrides[get_db] = _mock_db
    app.dependency_overrides[_sync_db] = _mock_db
    client = TestClient(app)

    def _client(role: Role) -> TestClient:
        role_box["role"] = role
        return client

    try:
        yield _client
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(_sync_db, None)


# (method, url with an invalid int path param or body, allowed role, denied roles)
_BEHAVIOUR_CASES = [
    ("POST", f"{_P}/historical-import/jobs/not-an-int/steward-bulk-apply",
     {"action": "ignore", "candidate_ids": [1]}, Role.PLANNER, [Role.VIEWER]),
    ("POST", f"{_P}/cases/not-an-int/transition", {"action": "approve"}, Role.PLANNER, [Role.VIEWER, Role.STEWARD]),
    ("PATCH", f"{_P}/cases/not-an-int", {}, Role.PLANNER, [Role.VIEWER]),
    ("POST", f"{_P}/cases/not-an-int/export", None, Role.PLANNER, [Role.VIEWER, Role.STEWARD]),
    ("POST", f"{_P}/cases/not-an-int/settlement/rollup", None, Role.PLANNER, [Role.VIEWER]),
    ("POST", f"{_P}/fx/backfill-confirm", {"items": []}, Role.PLANNER, [Role.VIEWER, Role.STEWARD]),
    ("POST", f"{_P}/fx/declare-mode", {"case_ids": "x"}, Role.PLANNER, [Role.VIEWER]),
    ("POST", f"{_P}/historical-import/jobs/not-an-int/apply", {}, Role.PLANNER, [Role.VIEWER]),
    ("POST", f"{_P}/historical-import/jobs/not-an-int/apply", {}, Role.STEWARD, [Role.VIEWER]),
    ("PUT", f"{_P}/historical-import/jobs/not-an-int/field-mapping", {"mapping": {}}, Role.PLANNER, [Role.VIEWER]),
    ("PUT", f"{_P}/payment-evidence/jobs/not-an-int/field-mapping", {"mapping": {}}, Role.PLANNER, [Role.VIEWER]),
    ("POST", f"{_P}/payment-evidence/jobs/not-an-int/apply", {"confirm": True}, Role.STEWARD, [Role.VIEWER]),
    ("POST", f"{_P}/payment-evidence/jobs/not-an-int/steward-bulk-apply", {}, Role.PLANNER, [Role.VIEWER]),
    (
        "POST",
        "/api/v1/shipment-evidence/jobs/not-an-int/apply",
        {},
        Role.STEWARD,
        [Role.VIEWER, Role.PLANNER],
    ),
    ("GET", "/api/v1/shipment-evidence/not-an-int", None, Role.STEWARD, [Role.VIEWER, Role.PLANNER]),
]


@pytest.mark.parametrize("method,url,body,allowed,denied", _BEHAVIOUR_CASES)
def test_allowed_role_passes_gate_and_denied_role_gets_403(as_role, method, url, body, allowed, denied):
    kwargs = {"json": body} if body is not None else {}
    ok = as_role(allowed).request(method, url, **kwargs)
    # 422 = the role check passed and path/body validation stopped the request before any handler.
    assert ok.status_code == 422, (allowed, ok.status_code, ok.text)
    for role in denied:
        r = as_role(role).request(method, url, **kwargs)
        assert r.status_code == 403, (role, r.status_code, r.text)
        assert r.json()["detail"] == "Insufficient role"


def test_admin_passes_every_gate(as_role):
    r = as_role(Role.ADMIN).post(f"{_P}/cases/not-an-int/transition", json={"action": "approve"})
    assert r.status_code == 422, r.text
    r = as_role(Role.ADMIN).post(f"{_P}/payment-evidence/jobs/not-an-int/apply", json={"confirm": True})
    assert r.status_code == 422, r.text


def test_viewer_can_still_read_cpor(as_role):
    # Read route: viewer is not refused by a role gate (422 on the bad id, not 403).
    r = as_role(Role.VIEWER).get(f"{_P}/cases/not-an-int")
    assert r.status_code == 422, r.text
