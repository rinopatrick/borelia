"""Wave 1 (#208) security, auth, ACL/IDOR, middleware, outbound & export regression tests."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import jwt
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import main as main_mod
from backend.main import SessionLocal, app
from backend.models import User

client = TestClient(app)
SECRET = "wave1-jwt-test-secret-0123456789abcdef"


def _make_jwt(payload: dict, secret: str = SECRET) -> str:
    return jwt.encode(payload, secret, algorithm="HS256")


@pytest.fixture
def jwt_mode(monkeypatch):
    old = (
        main_mod.AUTH_CONFIG.mode,
        main_mod.AUTH_CONFIG.jwt_secret,
        main_mod.AUTH_CONFIG.jwt_algorithms,
        main_mod.AUTH_CONFIG.jwt_issuer,
        main_mod.AUTH_CONFIG.jwt_audience,
    )
    main_mod.AUTH_CONFIG.mode = "jwt"
    main_mod.AUTH_CONFIG.jwt_secret = SECRET
    main_mod.AUTH_CONFIG.jwt_algorithms = ("HS256",)
    main_mod.AUTH_CONFIG.jwt_issuer = None
    main_mod.AUTH_CONFIG.jwt_audience = None
    monkeypatch.setenv("AUTH_JWT_SECRET", SECRET)
    try:
        yield
    finally:
        (
            main_mod.AUTH_CONFIG.mode,
            main_mod.AUTH_CONFIG.jwt_secret,
            main_mod.AUTH_CONFIG.jwt_algorithms,
            main_mod.AUTH_CONFIG.jwt_issuer,
            main_mod.AUTH_CONFIG.jwt_audience,
        ) = old


# ─── Slice 1.1: Authentication, JWT Lifecycle, PBKDF2 & WebSockets ──────


def test_refresh_token_rejected_as_bearer_access_token(jwt_mode):
    from backend.security import create_refresh_token

    refresh = create_refresh_token("alice", "admin", main_mod.AUTH_CONFIG)
    r = client.get("/api/wells", headers={"Authorization": f"Bearer {refresh}"})
    assert r.status_code == 401


def test_jwt_without_exp_or_sub_is_rejected_and_401_redacts_detail(jwt_mode):
    no_exp = _make_jwt({"sub": "alice", "role": "viewer"})
    r1 = client.get("/api/wells", headers={"Authorization": f"Bearer {no_exp}"})
    assert r1.status_code == 401
    assert "Signature" not in r1.text and "exp" not in r1.text.lower()

    no_sub = _make_jwt({"role": "admin", "exp": int(time.time()) + 3600})
    r2 = client.get("/api/wells", headers={"Authorization": f"Bearer {no_sub}"})
    assert r2.status_code == 401


def test_request_subject_never_falls_back_to_local_in_jwt_mode():
    from types import SimpleNamespace

    from backend.http_utils import request_subject

    req = SimpleNamespace(state=SimpleNamespace(auth_subject="", auth_source="jwt"))
    assert request_subject(req) == ""


def test_oidc_roles_array_selects_highest_role(jwt_mode):
    token = _make_jwt(
        {
            "sub": "multi-role-user",
            "roles": ["viewer", "admin", "interpreter"],
            "exp": int(time.time()) + 3600,
        }
    )
    r = client.get("/api/users", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200


def test_user_demotion_rotation_and_deletion_invalidate_existing_jwt(jwt_mode):
    name = "w1_lifecycle_user"
    db = SessionLocal()
    try:
        db.query(User).filter(User.username == name).delete()
        db.commit()
    finally:
        db.close()

    admin_hdr = {
        "Authorization": f"Bearer {_make_jwt({'sub': 'w1_admin', 'role': 'admin', 'exp': int(time.time()) + 3600})}"
    }
    created = client.post(
        "/api/users",
        json={"username": name, "role": "interpreter"},
        headers=admin_hdr,
    )
    assert created.status_code == 201, created.text
    uid = created.json()["id"]
    secret1 = created.json()["token"]

    login1 = client.post("/api/users/token", json={"username": name, "token": secret1})
    assert login1.status_code == 200, login1.text
    tok1 = login1.json()["access_token"]
    assert client.get("/api/wells", headers={"Authorization": f"Bearer {tok1}"}).status_code == 200

    # Demote role -> old token must be invalidated
    demote = client.put(f"/api/users/{uid}", json={"role": "viewer"}, headers=admin_hdr)
    assert demote.status_code == 200
    assert client.get("/api/wells", headers={"Authorization": f"Bearer {tok1}"}).status_code == 401

    # Fresh login after demotion works
    login2 = client.post("/api/users/token", json={"username": name, "token": secret1})
    assert login2.status_code == 200, login2.text
    tok2 = login2.json()["access_token"]
    assert client.get("/api/wells", headers={"Authorization": f"Bearer {tok2}"}).status_code == 200

    # Rotate secret -> old token must be invalidated
    rot = client.post(f"/api/users/{uid}/rotate-token", headers=admin_hdr)
    assert rot.status_code == 200
    assert client.get("/api/wells", headers={"Authorization": f"Bearer {tok2}"}).status_code == 401

    # Login with new secret, then delete user -> token invalidated
    login3 = client.post("/api/users/token", json={"username": name, "token": rot.json()["token"]})
    assert login3.status_code == 200, login3.text
    tok3 = login3.json()["access_token"]
    assert client.delete(f"/api/users/{uid}", headers=admin_hdr).status_code == 204
    assert client.get("/api/wells", headers={"Authorization": f"Bearer {tok3}"}).status_code == 401


def test_refresh_rotation_reuse_revokes_session_and_is_rate_limited(jwt_mode, monkeypatch):
    name = "w1_refresh_reuse"
    db = SessionLocal()
    try:
        db.query(User).filter(User.username == name).delete()
        db.commit()
    finally:
        db.close()

    admin_hdr = {
        "Authorization": f"Bearer {_make_jwt({'sub': 'w1_admin2', 'role': 'admin', 'exp': int(time.time()) + 3600})}"
    }
    created = client.post("/api/users", json={"username": name, "role": "viewer"}, headers=admin_hdr)
    assert created.status_code == 201
    login = client.post("/api/users/token", json={"username": name, "token": created.json()["token"]})
    assert login.status_code == 200
    access = login.json()["access_token"]
    refresh = login.json()["refresh_token"]

    # Concurrent refresh: at most one succeeds
    def _do_refresh():
        return client.post("/api/users/refresh", json={"refresh_token": refresh}).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(lambda _: _do_refresh(), range(4)))
    assert statuses.count(200) == 1
    assert statuses.count(401) == 3

    # Reuse detection revoked the subject's prior access token too
    assert client.get("/api/wells", headers={"Authorization": f"Bearer {access}"}).status_code == 401

    # Refresh IP rate limit triggers 429
    monkeypatch.setenv("BORELIA_AUTH_IP_LIMIT", "2")
    monkeypatch.setenv("BORELIA_AUTH_IP_WINDOW_SECONDS", "60")
    for _ in range(2):
        client.post("/api/users/refresh", json={"refresh_token": "bad.tok.val"})
    limited = client.post("/api/users/refresh", json={"refresh_token": "bad.tok.val"})
    assert limited.status_code == 429


def test_password_pbkdf2_hardening():
    from backend.passwords import DEFAULT_ITERATIONS, verify_secret

    assert DEFAULT_ITERATIONS >= 600_000
    assert verify_secret("x", "pbkdf2_sha256$0$AA==$AA==") is False
    assert verify_secret("x", "pbkdf2_sha256$-5$AA==$AA==") is False
    assert verify_secret("x", "pbkdf2_sha256$99999999$AA==$AA==") is False


def test_websocket_collab_ticket_revocation_and_security(jwt_mode, make_well):
    wid = make_well("WS-SEC", {"DEPT": [1000.0, 1001.0], "GR": [10.0, 20.0]})
    access = _make_jwt({"sub": "ws-user", "role": "viewer", "jti": "ws-jti-1", "exp": int(time.time()) + 3600})

    # Raw token in query string must be rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/collab/{wid}?token={access}") as ws:
            ws.receive_json()

    # Non-existent well must be rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/ws/collab/99999999",
            headers={"Authorization": f"Bearer {access}"},
        ) as ws:
            ws.receive_json()

    # Single-use WS ticket flow works once and cannot be replayed
    t_resp = client.post("/api/users/ws-ticket", headers={"Authorization": f"Bearer {access}"})
    assert t_resp.status_code == 200, t_resp.text
    ticket = t_resp.json()["ticket"]

    with client.websocket_connect(f"/ws/collab/{wid}?ticket={ticket}") as ws:
        peers = ws.receive_json()
        assert peers["type"] == "peers"

    # Replaying same ticket fails
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/collab/{wid}?ticket={ticket}") as ws:
            ws.receive_json()

    # Revoked JWT via Authorization header is rejected
    rev = client.post(
        "/api/users/revoke",
        json={"token": access},
        headers={"Authorization": f"Bearer {access}"},
    )
    assert rev.status_code == 200
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            f"/ws/collab/{wid}",
            headers={"Authorization": f"Bearer {access}"},
        ) as ws:
            ws.receive_json()


# ─── Slice 1.2: Cross-Well IDOR, Direct ACLs, Well-ACL, Locks & Ops RBAC ──


def _jwt_hdr(subject: str, role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {_make_jwt({'sub': subject, 'role': role, 'exp': int(time.time()) + 3600})}"}


def _seed_two_projects_for_acl():
    """Create two projects with one well+run each: P_open/A and P_secret/B."""
    import numpy as np
    from backend.models import CurveData, LogRun, Project, ProjectMember, Well

    db = SessionLocal()
    try:
        p_open = Project(name="W1-OpenProj")
        p_priv = Project(name="W1-PrivProj")
        db.add_all([p_open, p_priv])
        db.flush()
        db.add(ProjectMember(project_id=p_open.id, subject="attacker", role="interpreter"))
        db.add(ProjectMember(project_id=p_open.id, subject="proj_admin", role="admin"))
        db.add(ProjectMember(project_id=p_priv.id, subject="priv_owner", role="admin"))

        w_open = Well(project_id=p_open.id, name="W1-OpenWell", depth_unit="FT")
        w_priv = Well(project_id=p_priv.id, name="W1-PrivWell", depth_unit="FT")
        db.add_all([w_open, w_priv])
        db.flush()

        def _add_run(wid, gr_base):
            lr = LogRun(well_id=wid, run_number=1, filename="r.las", start_depth=1000.0, stop_depth=1060.0, step=1.0, num_points=61)
            db.add(lr)
            db.flush()
            dept = np.arange(1000.0, 1061.0)
            gr = gr_base + np.sin(dept / 5.0) * 15.0
            rt = np.full(61, 20.0)
            nphi = np.full(61, 0.20)
            rhob = np.full(61, 2.35)
            dt = np.full(61, 80.0)
            for mn, arr in [("DEPT", dept), ("GR", gr), ("RT", rt), ("NPHI", nphi), ("RHOB", rhob), ("DT", dt)]:
                db.add(CurveData(log_run_id=lr.id, mnemonic=mn, unit="", num_points=61, data_binary=arr.tobytes()))
            return lr.id

        lr_open = _add_run(w_open.id, 50.0)
        lr_priv = _add_run(w_priv.id, 90.0)
        db.commit()
        return p_open.id, p_priv.id, w_open.id, w_priv.id, lr_open, lr_priv
    finally:
        db.close()


def test_cross_well_log_run_idor_blocked_across_all_endpoints(jwt_mode):
    _, _, w_open, _, lr_open, lr_priv = _seed_two_projects_for_acl()
    hdr = _jwt_hdr("attacker", "interpreter")

    cases = [
        ("splice", {"source_runs": [lr_open, lr_priv], "intervals": [{"start": 1005.0, "end": 1020.0, "source_lr_id": lr_priv}], "mnemonic": "GR"}),
        ("strat-normalize", {"reference_formation": "Formation A", "log_run_id": lr_priv, "curve": "GR"}),
        ("image-log", {"log_run_id": lr_priv, "curve": "RT"}),
        ("petro-uncertainty", {"log_run_id": lr_priv, "iterations": 20}),
        ("synthetic-seismogram", {"log_run_id": lr_priv}),
        ("synthetic-seismogram-async", {"log_run_id": lr_priv}),
        ("sensitivity", {"log_run_id": lr_priv, "iterations": 50}),
        ("electrofacies", {"log_run_id": lr_priv, "n_clusters": 2, "curves": ["GR", "RT"]}),
        ("electrofacies-async", {"log_run_id": lr_priv, "n_clusters": 2, "curves": ["GR", "RT"]}),
        ("tornado", {"log_run_id": lr_priv}),
        ("qc-autofix", {"log_run_id": lr_priv}),
        ("depth-match", {"run_a": lr_open, "run_b": lr_priv, "mnemonic": "GR"}),
        ("auto-pick-tops", {"log_run_id": lr_priv, "curve": "GR"}),
        ("dual-water", {"log_run_id": lr_priv}),
        ("vcl-models", {"log_run_id": lr_priv}),
        ("lithology", {"log_run_id": lr_priv}),
        ("core-calibration", {"log_run_id": lr_priv, "core_depth": [1000.0, 1005.0], "core_phi": [0.2, 0.21], "log_curve": "NPHI"}),
    ]
    # Add a top on w_open so strat-normalize reaches the log_run lookup
    client.post(f"/api/wells/{w_open}/tops", json={"formation_name": "Formation A", "depth": 1020.0}, headers=hdr)

    for endpoint, body in cases:
        resp = client.post(f"/api/wells/{w_open}/{endpoint}", json=body, headers=hdr)
        assert resp.status_code == 404, f"{endpoint} leaked foreign log_run ({resp.status_code}): {resp.text[:200]}"


def test_direct_route_acls_and_secondary_fks_enforced(jwt_mode, monkeypatch):
    from backend import interop
    from backend.models import Contact, FormationTop, RockType, Zone

    p_open, p_priv, w_open, w_priv, lr_open, lr_priv = _seed_two_projects_for_acl()
    attacker = _jwt_hdr("attacker", "interpreter")
    owner = _jwt_hdr("priv_owner", "interpreter")

    # Seed top, rock_type, contact, zone on private well
    db = SessionLocal()
    try:
        top = FormationTop(well_id=w_priv, formation_name="SecretTop", depth=1010.0)
        rt = RockType(well_id=w_priv, name="SecretRT")
        contact = Contact(well_id=w_priv, contact_type="FWL", depth=1050.0)
        zone = Zone(well_id=w_priv, name="SecretZone", top_depth=1000.0, bottom_depth=1030.0)
        db.add_all([top, rt, contact, zone])
        db.commit()
        tid, rtid, cid, zid = top.id, rt.id, contact.id, zone.id
    finally:
        db.close()

    # 1. GET /api/well-compare
    assert client.get(f"/api/well-compare?ids={w_open},{w_priv}", headers=attacker).status_code == 403
    # 2. PUT /api/tops/{tid}
    assert client.put(f"/api/tops/{tid}", json={"depth": 1015.0}, headers=attacker).status_code == 403
    assert client.put(f"/api/tops/{tid}", json={"depth": 1015.0}, headers=owner).status_code == 200
    # 3. POST /api/log-runs/diff
    assert client.post("/api/log-runs/diff", json={"log_run_a_id": lr_open, "log_run_b_id": lr_priv}, headers=attacker).status_code == 403
    # 4. Interop WITSML pull & OSDU push
    monkeypatch.setattr(interop, "witsml_query", lambda kind, name="": "<wells/>")
    assert client.post(f"/api/interop/witsml/pull?project_id={p_priv}&object_type=well", headers=attacker).status_code == 403
    monkeypatch.setenv("BORELIA_OSDU_URL", "https://osdu.example")
    monkeypatch.setattr(interop, "osdu_request", lambda *a, **kw: (200, {"id": "1"}))
    assert client.post(f"/api/interop/osdu/push/wells/{w_priv}", headers=attacker).status_code == 403
    assert client.post(f"/api/interop/osdu/push/wells/{w_priv}", headers=owner).status_code == 200
    # 5. Cross-well secondary FKs in core & geomechanics
    assert client.post(f"/api/wells/{w_open}/core/plugs", json={"plug_name": "P1", "depth_md": 1010.0, "rock_type_id": rtid}, headers=attacker).status_code == 404
    assert client.post(f"/api/wells/{w_open}/core/contacts", json={"contact_type": "FWL", "depth": 1040.0, "zone_id": zid}, headers=attacker).status_code == 404
    assert client.post(f"/api/wells/{w_open}/geomechanics/models", json={"zone_id": zid}, headers=attacker).status_code == 404
    assert client.post(f"/api/wells/{w_open}/core/saturation-height/fit", json={"model_type": "j_function", "contact_id": cid}, headers=attacker).status_code == 404


def test_project_routes_filter_well_members_and_allow_viewer_reads_and_delegated_delete(jwt_mode):
    from backend.models import PetroParams, ProjectMember, Well, WellMember

    p_open, _, w_open, _, lr_open, _ = _seed_two_projects_for_acl()
    # Add a second well in p_open restricted via WellMember to only "well_vip"
    db = SessionLocal()
    try:
        w_secret = Well(project_id=p_open, name="SecretSubWell", depth_unit="FT", latitude=10.0, longitude=20.0)
        db.add(w_secret)
        db.flush()
        db.add(WellMember(well_id=w_secret.id, subject="well_vip", role="admin"))
        db.add(ProjectMember(project_id=p_open, subject="proj_viewer", role="viewer"))
        db.commit()
        ws_id = w_secret.id
    finally:
        db.close()

    proj_interp = _jwt_hdr("attacker", "interpreter")
    proj_viewer = _jwt_hdr("proj_viewer", "viewer")
    proj_admin_interp = _jwt_hdr("proj_admin", "interpreter")

    # Project viewer CAN read log-run curve POST endpoints
    r_data = client.post(f"/api/log-runs/{lr_open}/data", json={"curve_mnemonics": ["GR"]}, headers=proj_viewer)
    assert r_data.status_code == 200, r_data.text

    # Project member CANNOT see SecretSubWell via project routes or mutate it via batch-petro
    comp = client.get(f"/api/projects/{p_open}/well-comparison", headers=proj_interp)
    assert comp.status_code == 200
    assert ws_id not in {w["well_id"] for w in comp.json()["wells"]}

    locs = client.get(f"/api/projects/{p_open}/well-locations", headers=proj_interp)
    assert ws_id not in {w["id"] for w in locs.json()["wells"]}

    pmap = client.get(f"/api/projects/{p_open}/map", headers=proj_interp)
    assert ws_id not in {w["id"] for w in pmap.json()["wells"]}

    batch = client.post(f"/api/projects/{p_open}/batch-petro", json={"a": 3.21}, headers=proj_interp)
    assert batch.status_code == 200
    assert "SecretSubWell" not in batch.json()["wells"]
    db = SessionLocal()
    try:
        assert db.query(PetroParams).filter(PetroParams.well_id == ws_id).first() is None
    finally:
        db.close()

    # Delegated project admin (interpreter global role) CAN delete project/well members
    del_pm = client.delete(f"/api/projects/{p_open}/members/proj_viewer", headers=proj_admin_interp)
    assert del_pm.status_code == 204, del_pm.text


def test_well_lock_actor_derivation_and_ops_admin_rbac(jwt_mode):
    from backend.models import FormationTop

    p_open, _, w_open, _, lr_open, _ = _seed_two_projects_for_acl()
    interp = _jwt_hdr("real_interp", "interpreter")
    admin = _jwt_hdr("real_admin", "admin")

    # Add real_interp as interpreter on p_open
    client.post(f"/api/projects/{p_open}/members", json={"subject": "real_interp", "role": "interpreter"}, headers=admin)

    # Actor spoofing ignored on template-lock and snapshot approve
    tl = client.post(f"/api/wells/{w_open}/template-lock", json={"actor": "spoofed_actor"}, headers=interp)
    assert tl.status_code == 200
    assert tl.json()["locked_by"] == "real_interp"
    client.post(f"/api/wells/{w_open}/template-unlock", json={"actor": "spoofed"}, headers=admin)

    snap = client.post(f"/api/wells/{w_open}/snapshots", json={"label": "lock-snap"}, headers=interp)
    assert snap.status_code == 201
    sid = snap.json()["snapshot_id"]
    app_snap = client.post(f"/api/wells/{w_open}/snapshots/{sid}/approve", json={"approved_by": "spoofed"}, headers=interp)
    assert app_snap.status_code == 200
    assert app_snap.json()["approved_by"] == "real_interp"

    # Non-admin blocked (423) on log-run writes, PUT /tops, correlation writes while locked
    assert client.post(f"/api/log-runs/{lr_open}/depth-shift", json={"shift": 1.0}, headers=interp).status_code == 423
    db = SessionLocal()
    try:
        top = FormationTop(well_id=w_open, formation_name="LockTop", depth=1010.0)
        db.add(top)
        db.commit()
        tid = top.id
    finally:
        db.close()
    assert client.put(f"/api/tops/{tid}", json={"depth": 1020.0}, headers=interp).status_code == 423
    assert client.post("/api/correlation-markers", json={"well_a_id": w_open, "well_b_id": w_open, "markers": []}, headers=interp).status_code == 423
    assert client.post("/api/correlation-profile", json={"well_a_id": w_open, "well_b_id": w_open, "depth_shift": 1.0}, headers=interp).status_code == 423
    assert client.post(f"/api/projects/{p_open}/batch-petro", json={"a": 2.5}, headers=interp).status_code == 423

    # Unlock well for cleanup
    client.post(f"/api/wells/{w_open}/unlock", headers=admin)

    # Ops, audit export signing, and interop config/test require admin
    viewer = _jwt_hdr("plain_viewer", "viewer")
    for path in (
        "/api/ops/metrics/recent",
        "/api/ops/evidence-status",
        "/api/ops/security-evidence-status",
        "/api/ops/security-evidence/manifest",
        "/api/ops/contracts?sign=true",
        "/api/audit-log/verify/export?sign=true",
        "/api/interop/config",
    ):
        assert client.get(path, headers=viewer).status_code == 403, f"expected 403 for viewer on {path}"
    assert client.post("/api/interop/witsml/test", headers=interp).status_code == 403
    assert client.post("/api/interop/osdu/test", headers=interp).status_code == 403
    assert client.get("/api/interop/config", headers=admin).status_code == 200
    assert client.get("/api/ops/metrics/recent", headers=admin).status_code == 200


# ─── Slice 1.3: Middleware Ordering, Streaming Body Limit, Bulk Upload Caps, CSP & CORS ───


def test_chunked_streaming_request_over_limit_rejected_413(monkeypatch):
    monkeypatch.setenv("BORELIA_MAX_BODY_BYTES", "512")

    def _chunked_json():
        yield b'{"name": "'
        yield b"A" * 2048
        yield b'"}'

    resp = client.post(
        "/api/projects/",
        content=_chunked_json(),
        headers={"Content-Type": "application/json", "X-User-Role": "admin"},
    )
    assert resp.status_code == 413, f"expected 413 for chunked body > limit, got {resp.status_code}: {resp.text}"


def test_bulk_upload_enforces_aggregate_size_cap(monkeypatch, make_well):
    monkeypatch.setenv("BORELIA_MAX_UPLOAD_BYTES", "4096")
    monkeypatch.setenv("BORELIA_MAX_BULK_UPLOAD_BYTES", "700")
    wid = make_well("W1-BulkCap", {"DEPT": [1000.0, 1001.0], "GR": [50.0, 55.0]})
    payload = b"~Version\nVERS. 2.0:\n~Ascii\n1000 50\n" + (b"# " + b"X" * 350 + b"\n")
    assert len(payload) < 512
    files = [
        ("files", ("a.las", payload, "text/plain")),
        ("files", ("b.las", payload, "text/plain")),
        ("files", ("c.las", payload, "text/plain")),
    ]
    resp = client.post(f"/api/wells/{wid}/bulk-upload", files=files, headers={"X-User-Role": "admin"})
    assert resp.status_code == 413, f"expected 413 when aggregate > 700 bytes, got {resp.status_code}: {resp.text}"


def test_spa_routes_carry_security_headers_and_strict_csp():
    for path in ("/", "/wells/1/petrophysics"):
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} returned {resp.status_code}"
        csp = resp.headers.get("content-security-policy", "")
        assert "default-src 'self'" in csp
        assert "ws:" not in csp and "wss:" not in csp, f"CSP connect-src too permissive: {csp}"
        assert "connect-src 'self'" in csp
        assert resp.headers.get("x-frame-options") == "DENY"
        assert resp.headers.get("x-request-id")


def test_cors_headers_on_error_responses_and_wildcard_rejected(monkeypatch):
    from backend import main as main_mod

    monkeypatch.setenv("BORELIA_CORS_ORIGINS", "https://app.example")
    # 413 from BodySizeLimitMiddleware
    monkeypatch.setenv("BORELIA_MAX_BODY_BYTES", "64")
    r_413 = client.post(
        "/api/projects/",
        content=b"X" * 512,
        headers={"Origin": "https://app.example", "Content-Type": "application/json", "X-User-Role": "admin"},
    )
    assert r_413.status_code == 413
    assert r_413.headers.get("access-control-allow-origin") == "https://app.example"

    # 403 from RBACWriteGuardMiddleware
    r_403 = client.post(
        "/api/projects/",
        json={"name": "Nope"},
        headers={"Origin": "https://app.example", "X-User-Role": "viewer"},
    )
    assert r_403.status_code == 403
    assert r_403.headers.get("access-control-allow-origin") == "https://app.example"

    # Wildcard rejected at startup
    monkeypatch.setenv("BORELIA_CORS_ORIGINS", "*")
    with pytest.raises(RuntimeError, match="wildcard"):
        main_mod._startup_security_guards()


def test_https_redirect_rejects_untrusted_host_header(monkeypatch):
    monkeypatch.setenv("BORELIA_REQUIRE_HTTPS", "true")
    monkeypatch.setenv("BORELIA_ALLOWED_HOSTS", "app.example")
    r_bad = client.get("/api/projects/", headers={"Host": "evil.attacker"}, follow_redirects=False)
    assert r_bad.status_code == 400
    r_good = client.get("/api/projects/", headers={"Host": "app.example"}, follow_redirects=False)
    assert r_good.status_code == 308
    assert r_good.headers.get("location", "").startswith("https://app.example/")


# ─── Slice 1.4: Outbound SSRF/XML, Export Sanitization & Path Containment ───


def test_validate_outbound_url_blocks_ssrf_targets():
    from backend.http_utils import validate_outbound_url

    bad_urls = [
        "file:///etc/passwd",
        "http://127.0.0.1:8000/api/health",
        "http://[::1]:8000/api/health",
        "http://localhost/admin",
        "http://10.0.0.5/internal",
        "http://192.168.1.10/internal",
        "http://169.254.169.254/latest/meta-data/",
    ]
    for url in bad_urls:
        with pytest.raises(ValueError):
            validate_outbound_url(url, resolve_dns=False)

    assert validate_outbound_url("https://93.184.216.34/api", resolve_dns=False) == "https://93.184.216.34/api"


def test_interop_xxe_rejected_and_wellbore_id_encoded(monkeypatch, make_well):
    from backend import interop
    from backend.models import Well

    xxe = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        "<wells><well><name>&xxe;</name></well></wells>"
    )
    with pytest.raises(Exception):  # noqa: B017 - defusedxml raises specific DTDForbidden / EntitiesForbidden
        interop.parse_witsml_wells(xxe)

    wid = make_well("W1-OSDU-ESC", {"DEPT": [1000.0, 1001.0], "GR": [40.0, 45.0]})
    captured = {}

    def _fake_osdu(cfg, method, path, body=None):
        captured["path"] = path
        return 200, {"results": []}

    monkeypatch.setenv("BORELIA_OSDU_URL", "https://osdu.example")
    monkeypatch.setattr(interop, "osdu_request", _fake_osdu)
    db = SessionLocal()
    try:
        well = db.query(Well).filter(Well.id == wid).first()
        interop.osdu_pull_logs(db, well, "../../secret?admin=1")
    finally:
        db.close()

    assert "../" not in captured["path"]
    assert "%2F" in captured["path"] and "%3F" in captured["path"]


def test_exports_sanitize_csv_pdf_and_zip_filenames(make_well):
    import csv
    import io
    import zipfile
    from backend.models import FormationTop, Zone

    wid = make_well("=Evil../<script>&<b>", {"DEPT": [1000.0, 1001.0], "GR": [50.0, 55.0]})
    db = SessionLocal()
    try:
        db.add(FormationTop(well_id=wid, formation_name="=1+1", depth=-10.5, notes="@SUM(A1)"))
        db.add(Zone(well_id=wid, name="@SUM(1,1)", top_depth=-20.0, bottom_depth=-10.0))
        db.commit()
    finally:
        db.close()

    hdr = {"X-User-Role": "interpreter"}

    # CSV formula injection escaped while negative numbers stay intact
    r_petrel = client.get(f"/api/wells/{wid}/tops-petrel", headers=hdr)
    assert r_petrel.status_code == 200
    rows = list(csv.reader(io.StringIO(r_petrel.text)))
    data_row = rows[1]
    assert data_row[0].startswith("'"), f"expected leading '=' formula prefix escaped: {data_row[0]!r}"
    assert data_row[2].startswith("'="), f"expected '=1+1 escaped: {data_row[2]!r}"
    assert data_row[3] == "-10.5", f"negative depth should remain numeric: {data_row[3]!r}"
    assert data_row[9].startswith("'@"), f"expected '@SUM' escaped: {data_row[9]!r}"

    # ReportLab XML chars in well/zone names must render valid PDF without crashing or injecting tags
    for pdf_path in (
        f"/api/wells/{wid}/report-pdf",
        f"/api/wells/{wid}/report/rock-source.pdf",
        f"/api/wells/{wid}/zone-report/pdf",
    ):
        r_pdf = client.get(pdf_path, headers=hdr)
        assert r_pdf.status_code == 200, f"{pdf_path} failed ({r_pdf.status_code}): {r_pdf.text[:200]}"
        assert r_pdf.content.startswith(b"%PDF")

    # Export ZIP strips traversal from archive entries, sanitizes Content-Disposition, and escapes CSVs
    r_zip = client.get(f"/api/wells/{wid}/export-bundle", headers=hdr)
    assert r_zip.status_code == 200
    disp = r_zip.headers.get("content-disposition", "")
    assert ".." not in disp and "<" not in disp and "/" not in disp.split("filename=")[-1]
    with zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
        for entry in zf.namelist():
            assert ".." not in entry and not entry.startswith("/") and "/" not in entry, entry
        tops_csv = zf.read("tops.csv").decode("utf-8")
        assert "'=1+1" in tops_csv
        zones_csv = zf.read("zones.csv").decode("utf-8")
        assert "'@SUM(1,1)" in zones_csv


def test_artifact_path_containment_and_error_scrubbing(tmp_path, make_well):
    from backend.models import ImageAsset, SeismicLine

    wid = make_well("W1-Paths", {"DEPT": [1000.0, 1001.0], "GR": [40.0, 45.0]})
    hdr = {"X-User-Role": "interpreter"}

    r_plug = client.post(f"/api/wells/{wid}/core/plugs", json={"plug_name": "P1", "depth_md": 1000.5}, headers=hdr)
    assert r_plug.status_code == 201, r_plug.text
    pid = r_plug.json()["id"]

    outside_file = tmp_path / "secret-outside.png"
    outside_file.write_bytes(b"keep-me")

    for bad_path in ("../../etc/passwd", str(outside_file)):
        assert client.post(f"/api/wells/{wid}/core/plugs/{pid}/photos", json={"file_path": bad_path}, headers=hdr).status_code == 400
        assert client.post(f"/api/wells/{wid}/core/plugs/{pid}/thin-sections", json={"file_path": bad_path}, headers=hdr).status_code == 400

    assert client.post(f"/api/wells/{wid}/core/plugs/{pid}/photos", json={"file_path": "core/1/P1.jpg"}, headers=hdr).status_code == 201

    secret_segy = tmp_path / "private_bucket_dir" / "secret_survey.sgy"
    db = SessionLocal()
    try:
        asset = ImageAsset(well_id=wid, file_path=str(outside_file), depth_top=1000.0, depth_bottom=1010.0)
        line = SeismicLine(project_id=1, name="S1", file_path=str(secret_segy))
        db.add_all([asset, line])
        db.commit()
        aid, lid = asset.id, line.id
    finally:
        db.close()

    r_del = client.delete(f"/api/wells/{wid}/image-assets/{aid}", headers={"X-User-Role": "admin"})
    assert r_del.status_code == 204
    assert outside_file.exists(), "delete_asset must not unlink files outside ARTIFACT_DIR"

    r_sec = client.get(f"/api/seismic/{lid}/section", headers=hdr)
    assert r_sec.status_code == 500
    detail = r_sec.json().get("detail", "")
    assert "private_bucket_dir" not in detail and "secret_survey.sgy" not in detail, detail


# ─── Slice 1.5: Rate Limiting Proxy IP/Pruning & Compute Caps ───


def test_client_ip_uses_rightmost_trusted_hop(monkeypatch):
    from starlette.requests import Request
    from backend.http_utils import client_ip

    def _make_req(xff: str) -> Request:
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/health",
            "headers": [(b"x-forwarded-for", xff.encode("latin-1"))],
            "client": ("10.0.0.99", 12345),
        }
        return Request(scope)

    monkeypatch.delenv("BORELIA_TRUST_PROXY", raising=False)
    monkeypatch.delenv("BORELIA_TRUST_PROXY_HEADERS", raising=False)
    assert client_ip(_make_req("1.1.1.1, 2.2.2.2")) == "10.0.0.99"

    monkeypatch.setenv("BORELIA_TRUST_PROXY_HEADERS", "1")
    monkeypatch.setenv("BORELIA_TRUSTED_PROXY_HOPS", "1")
    assert client_ip(_make_req("1.1.1.1, 2.2.2.2")) == "2.2.2.2"

    monkeypatch.setenv("BORELIA_TRUSTED_PROXY_HOPS", "2")
    assert client_ip(_make_req("1.1.1.1, 2.2.2.2, 3.3.3.3")) == "2.2.2.2"


def test_ratelimit_prune_isolates_bad_entries_and_keeps_active_buckets(monkeypatch, tmp_path):
    import json
    from backend import ratelimit

    monkeypatch.setenv("BORELIA_STATE_BACKEND", "file")
    rl_file = tmp_path / "rate_limits.json"
    monkeypatch.setattr(ratelimit, "RATE_LIMIT_FILE", str(rl_file))
    monkeypatch.setattr(ratelimit, "_MAX_KEYS", 5)
    future = ratelimit._now() + 300.0
    state = {
        "buckets": {
            "corrupt": "not-a-dict",
            "bad_ts": {"count": 3, "reset_at": "NaN-ish"},
            "expired": {"count": 1, "reset_at": ratelimit._now() - 10.0},
            "oldest_valid": {"count": 1, "reset_at": ratelimit._now() + 10.0},
            "active_victim": {"count": 999, "reset_at": future},
            "k1": {"count": 1, "reset_at": future - 5},
            "k2": {"count": 1, "reset_at": future - 4},
            "k3": {"count": 1, "reset_at": future - 3},
            "k4": {"count": 1, "reset_at": future - 2},
        },
        "locks": {"corrupt_lock": 12345},
    }
    rl_file.write_text(json.dumps(state), encoding="utf-8")

    # Hitting an unrelated bucket must prune bad/expired entries and oldest key without wiping active_victim
    assert ratelimit.hit("other-client", 5, 60) == 0
    saved = json.loads(rl_file.read_text(encoding="utf-8"))
    assert "active_victim" in saved["buckets"]
    assert saved["buckets"]["active_victim"]["count"] == 999
    assert "corrupt" not in saved["buckets"] and "bad_ts" not in saved["buckets"]
    assert "expired" not in saved["buckets"] and "oldest_valid" not in saved["buckets"]


def test_compute_endpoints_enforce_resource_caps(make_well):
    import numpy as np
    from backend.geostat import krige_grid
    from backend.models import CurveData, LogRun

    wid = make_well("W1-Caps", {"DEPT": [1000.0, 1001.0], "GR": [40.0, 45.0]})
    hdr = {"X-User-Role": "interpreter"}

    # Seed a 5005-pt run on wid for depth-match/probability-plot/data-table caps
    db = SessionLocal()
    try:
        lr = LogRun(well_id=wid, run_number=2, filename="big.las", start_depth=1000.0, stop_depth=6004.0, step=1.0, num_points=5005)
        db.add(lr)
        db.flush()
        dept = np.arange(1000.0, 6005.0)
        gr = 50.0 + np.sin(dept / 10.0) * 15.0
        rt = np.full(5005, 25.0)
        e1 = np.full(5005, 0.2)
        e2 = np.full(5005, 0.1)
        for mn, arr in [("DEPT", dept), ("GR", gr), ("RT", rt), ("E1", e1), ("E2", e2)]:
            db.add(CurveData(log_run_id=lr.id, mnemonic=mn, unit="", num_points=5005, data_binary=arr.tobytes()))
        db.commit()
        big_lr_id = lr.id
    finally:
        db.close()

    # 1. curve-calc protects DEPT/DEPTH and bounds exponent magnitude
    assert client.post(f"/api/wells/{wid}/curve-calc", json={"expression": "GR * 2", "output_name": "DEPT"}, headers=hdr).status_code == 400
    assert client.post(f"/api/wells/{wid}/curve-calc", json={"expression": "GR * 2", "output_name": "depth"}, headers=hdr).status_code == 400
    assert client.post(f"/api/wells/{wid}/curve-calc", json={"expression": "GR ** 1000", "output_name": "XOUT"}, headers=hdr).status_code == 400
    assert client.post(f"/api/wells/{wid}/curve-calc", json={"expression": "power(GR, 1000)", "output_name": "XOUT"}, headers=hdr).status_code == 400

    # 2. depth-match caps max_shift <= 500
    r_dm = client.post(
        f"/api/wells/{wid}/depth-match",
        json={"run_a": big_lr_id, "run_b": big_lr_id, "mnemonic": "GR", "max_shift": 550.0},
        headers=hdr,
    )
    assert r_dm.status_code == 200
    max_corr_shift = max(abs(c["shift_ft"]) for c in r_dm.json()["correlations"])
    assert max_corr_shift <= 500.0, f"depth-match did not cap shift: {max_corr_shift}"

    # 3. probability-plot caps n_bins <= 200
    r_pp = client.post(f"/api/wells/{wid}/probability-plot", json={"curve": "RT", "n_bins": 5000}, headers=hdr)
    assert r_pp.status_code == 200
    assert len(r_pp.json()["percentiles"]) <= 200

    # 4. data-table caps limit <= 5000
    r_dt = client.get(f"/api/wells/{wid}/data-table?limit=99999", headers=hdr)
    assert r_dt.status_code == 200
    assert r_dt.json()["total_points"] == 5005
    assert r_dt.json()["shown_points"] <= 5000

    # 5. cross-section rejects >20 unique wells
    ids_csv = ",".join(str(i) for i in range(1, 22))
    assert client.get(f"/api/correlation/cross-section?well_ids={ids_csv}", headers=hdr).status_code == 400

    # 6. krige_grid clamps max_neighbors <= 64
    pts = np.column_stack([np.arange(100, dtype=float), np.arange(100, dtype=float), np.linspace(1.0, 5.0, 100)])
    _, meta = krige_grid(pts, [10.0, 20.0], [10.0, 20.0], max_neighbors=500)
    assert meta["max_neighbors"] <= 64

    # 7. nmr/invert-async caps n_bins <= 128
    r_nmr = client.post(
        f"/api/wells/{wid}/nmr/invert-async",
        json={"echo_mnemonics": ["GR", "GR"], "te_ms": [1.0, 2.0], "n_bins": 5000},
        headers=hdr,
    )
    if r_nmr.status_code == 202:
        job_id = r_nmr.json()["job_id"]
        for _ in range(40):
            jr = client.get(f"/api/jobs/{job_id}", headers=hdr)
            if jr.status_code == 200 and jr.json().get("status") in ("done", "failed"):
                break
            time.sleep(0.1)
        invs = client.get(f"/api/wells/{wid}/nmr/inversions", headers=hdr)
        assert invs.status_code == 200
        assert invs.json(), "expected NMR inversion record"
        assert invs.json()[0]["n_bins"] <= 128
    elif r_nmr.status_code == 503:
        pass
    else:
        pytest.fail(f"unexpected nmr status {r_nmr.status_code}: {r_nmr.text}")




