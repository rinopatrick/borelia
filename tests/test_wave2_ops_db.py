"""Wave 2 (#209) regression tests: deploy proxy, PG parity, audit chain, backups, jobs."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from backend import main as main_mod
from backend.main import app

ROOT = Path(__file__).resolve().parents[1]
client = TestClient(app)


# ─── Slice 2.1: Production Proxy, Compose, Ops Diagnostics & Startup ────────


def test_dockerfile_enables_proxy_headers_for_uvicorn():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "--proxy-headers" in dockerfile
    assert "--forwarded-allow-ips" in dockerfile


def test_caddyfile_allows_auto_https_and_does_not_pass_raw_xff():
    caddyfile = (ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    assert "auto_https off" not in caddyfile
    assert "{http.request.header.X-Forwarded-For}" not in caddyfile


def test_prod_compose_single_image_and_no_mandatory_hmac_secret():
    raw = (ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    non_comment = "\n".join(
        line for line in raw.splitlines() if not line.lstrip().startswith("#")
    )
    # Single shared image across borelia & migrate; only one `build: .`
    assert non_comment.count("build:") == 1
    assert "image:" in non_comment
    assert "BORELIA_FORWARDED_ALLOW_IPS" in non_comment
    assert "AUTH_JWT_SECRET_FILE" not in non_comment
    assert "\nsecrets:\n" not in non_comment


def test_ops_otel_status_honors_borelia_otel_env_vars(monkeypatch):
    for key in (
        "BORELIA_OTEL_ENABLED",
        "BORELIA_OTEL_ENDPOINT",
        "BORELIA_OTEL_SERVICE_NAME",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_SERVICE_NAME",
    ):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setenv("BORELIA_OTEL_ENABLED", "true")
    monkeypatch.setenv("BORELIA_OTEL_ENDPOINT", "http://otel:4318/v1/traces")
    monkeypatch.setenv("BORELIA_OTEL_SERVICE_NAME", "borelia-prod")

    r = client.get("/api/ops/otel-status", headers={"X-User-Role": "viewer"})
    assert r.status_code == 200
    data = r.json()
    assert data["enabled"] is True
    assert data["exporter_otlp_endpoint_set"] is True
    assert data["service_name"] == "borelia-prod"

    r_obs = client.get("/api/ops/observability-status", headers={"X-User-Role": "viewer"})
    assert r_obs.status_code == 200
    assert r_obs.json()["otel_enabled"] is True


def test_ops_security_posture_reads_https_real_uid_and_works_without_repo_docs(tmp_path, monkeypatch):
    monkeypatch.setenv("BORELIA_SECRETS_SOURCE", "docker-secrets")
    monkeypatch.delenv("BORELIA_REQUIRE_TLS", raising=False)
    monkeypatch.setenv("BORELIA_REQUIRE_HTTPS", "false")

    # When HTTPS enforcement is disabled, tls_required must be False even without BORELIA_REQUIRE_TLS.
    r_false = client.get("/api/ops/security-posture-status", headers={"X-User-Role": "viewer"})
    assert r_false.status_code == 200
    assert r_false.json()["tls_required"] is False
    assert r_false.json()["ok"] is False

    # Enable BORELIA_REQUIRE_HTTPS and simulate a container image workdir without .github/scripts/docs.
    monkeypatch.setenv("BORELIA_REQUIRE_HTTPS", "true")
    monkeypatch.chdir(tmp_path)
    r_container = client.get("/api/ops/security-posture-status", headers={"X-User-Role": "viewer"})
    assert r_container.status_code == 200
    body = r_container.json()
    assert body["tls_required"] is True
    assert body["ci_security_gates_enabled"] is False
    assert body["ok"] is True

    # Simulate root UID (0) on POSIX platforms -> container_non_root must reflect real UID!
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    r_root = client.get("/api/ops/security-posture-status", headers={"X-User-Role": "viewer"})
    assert r_root.status_code == 200
    assert r_root.json()["container_non_root"] is False
    assert r_root.json()["ok"] is False


def test_enforce_rename_policy_runs_before_bootstrap_schema(tmp_path):
    db_file = tmp_path / "should_not_exist.db"
    env = dict(os.environ)
    env.pop("BORELIA_DATABASE_URL", None)
    env["GEOLOG_DB_PATH"] = str(db_file)
    env["BORELIA_DB_PATH"] = str(db_file)
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.run(
        [sys.executable, "-c", "import backend.main"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode != 0
    assert "GEOLOG_" in proc.stderr
    assert not db_file.exists(), "bootstrap_schema ran before _enforce_rename_policy()"


def test_secrets_source_policy_treats_ci_like_dev(monkeypatch):
    monkeypatch.setenv("BORELIA_ENV", "ci")
    monkeypatch.delenv("BORELIA_SECRETS_SOURCE", raising=False)
    monkeypatch.setenv("BORELIA_ENFORCE_SECRETS_SOURCE", "true")
    main_mod._enforce_secrets_source_policy()


def test_wells_non_package_imports_include_well_member():
    src = (ROOT / "backend" / "routers" / "wells.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported_per_block: list[set[str]] = []
    for node in tree.body:
        if isinstance(node, ast.Try):
            block_names = set()
            for stmt in node.body:
                if isinstance(stmt, ast.ImportFrom) and stmt.module == "models":
                    block_names.update(alias.name for alias in stmt.names)
            if block_names:
                imported_per_block.append(block_names)
    assert imported_per_block, "Expected `try: from models import ...` block in wells.py"
    assert "WellMember" in imported_per_block[0]


# ─── Slice 2.2: Database, FK Cascades, Alembic PG Parity, pg_tools, Schema ──


def test_sqlite_enables_foreign_keys_pragma():
    import pytest
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError
    from backend.database import SessionLocal, engine

    if engine.dialect.name == "sqlite":
        with engine.connect() as conn:
            assert int(conn.exec_driver_sql("PRAGMA foreign_keys").scalar()) == 1

    db = SessionLocal()
    try:
        with pytest.raises(IntegrityError):
            db.execute(
                text(
                    "INSERT INTO formation_tops (well_id, formation_name, depth) "
                    "VALUES (987654321, 'OrphanTop', 1000.0)"
                )
            )
            db.commit()
    finally:
        db.rollback()
        db.close()


def test_database_url_normalizes_postgres_schemes():
    from backend import database

    assert (
        database.normalize_database_url("postgres://user:pw@db.internal:5432/borelia")
        == "postgresql+psycopg://user:pw@db.internal:5432/borelia"
    )
    assert (
        database.normalize_database_url("postgresql://user:pw@db.internal:5432/borelia")
        == "postgresql+psycopg://user:pw@db.internal:5432/borelia"
    )
    assert (
        database.normalize_database_url("postgresql+psycopg2://user:pw@db/b")
        == "postgresql+psycopg2://user:pw@db/b"
    )


def test_delete_well_cascades_all_children_preserves_audit_and_keeps_state_on_rollback(monkeypatch):
    from backend import well_state
    from backend.audit import append_audit_entry
    from backend.database import SessionLocal
    from backend.models import (
        AuditLog,
        CoreDataset,
        CoreDepthMatch,
        CorePlug,
        CurveData,
        DepthControlPoint,
        DipPick,
        FlowUnit,
        Contact,
        GeomechanicsModel,
        GeomechanicsRun,
        ImageAsset,
        LogRun,
        NmrDistribution,
        NmrInversion,
        Project,
        RockType,
        SaturationHeightModel,
        SeismicLine,
        SourceRockAnalysis,
        Well,
        WellMember,
        WellSeismicTie,
        Zone,
    )

    h = {"X-User-Role": "admin"}
    db = SessionLocal()
    try:
        proj = Project(name="CascadeProj")
        db.add(proj)
        db.flush()
        well = Well(project_id=proj.id, name="CascadeWell", depth_unit="FT")
        db.add(well)
        db.flush()
        zone = Zone(well_id=well.id, name="ZoneA", top_depth=100.0, bottom_depth=200.0)
        db.add(zone)
        db.flush()
        lr = LogRun(well_id=well.id, run_number=1, filename="test.las", num_points=2)
        db.add(lr)
        db.flush()
        db.add(CurveData(log_run_id=lr.id, mnemonic="DEPT", num_points=2, data_binary=b"\x00" * 16))
        db.add(DepthControlPoint(log_run_id=lr.id, md=100.0, corrected_depth=101.0))
        inv = NmrInversion(well_id=well.id, log_run_id=lr.id)
        db.add(inv)
        db.flush()
        db.add(NmrDistribution(inversion_id=inv.id, n_depth=1, n_bins=2))
        rt = RockType(well_id=well.id, name="RT1")
        db.add(rt)
        db.flush()
        db.add(FlowUnit(well_id=well.id, cluster_index=0, rock_type_id=rt.id))
        contact = Contact(well_id=well.id, zone_id=zone.id, depth=150.0)
        db.add(contact)
        db.flush()
        db.add(
            SaturationHeightModel(
                well_id=well.id, rock_type_id=rt.id, contact_id=contact.id, model_type="j"
            )
        )
        ds = CoreDataset(well_id=well.id, source="Core1")
        db.add(ds)
        db.flush()
        plug = CorePlug(dataset_id=ds.id, well_id=well.id, plug_name="P1", depth_md=120.0, rock_type_id=rt.id)
        db.add(plug)
        db.flush()
        db.add(CoreDepthMatch(well_id=well.id, plug_id=plug.id, log_run_id=lr.id, core_md=120.0, log_md=120.5))
        gm = GeomechanicsModel(well_id=well.id, zone_id=zone.id)
        db.add(gm)
        db.flush()
        db.add(GeomechanicsRun(model_id=gm.id, log_run_id=lr.id))
        img = ImageAsset(well_id=well.id, log_run_id=lr.id, file_path="nonexistent.png", depth_top=100.0, depth_bottom=200.0)
        db.add(img)
        db.flush()
        db.add(DipPick(asset_id=img.id, depth=110.0, dip_angle=15.0, dip_azimuth=90.0))
        db.add(SourceRockAnalysis(well_id=well.id, log_run_id=lr.id))
        line = SeismicLine(project_id=proj.id, name="Line1", file_path="line.sgy")
        db.add(line)
        db.flush()
        db.add(WellSeismicTie(well_id=well.id, line_id=line.id, name="Tie1", inline=1, crossline=1))
        db.add(WellMember(well_id=well.id, subject="alice", role="interpreter"))
        db.commit()
        wid = well.id
        pid = proj.id
    finally:
        db.close()

    well_state.set_well_lock(wid, True, actor="qa")
    well_state.save_snapshots(wid, [{"id": "snap-before-del"}])

    db_audit = SessionLocal()
    try:
        append_audit_entry(
            db_audit,
            action="test:well_ref",
            entity_type="well",
            entity_id=wid,
            well_id=wid,
            project_id=pid,
        )
    finally:
        db_audit.close()

    # If commit fails during well deletion, state files must remain intact.
    import backend.routers.wells as wells_router

    orig_delete = wells_router._delete_well_data

    def _boom_after_delete(session, well_id):
        orig_delete(session, well_id)
        session.flush()
        raise RuntimeError("simulated db commit failure")

    monkeypatch.setattr(wells_router, "_delete_well_data", _boom_after_delete)
    try:
        try:
            client.delete(f"/api/wells/{wid}", headers=h)
        except RuntimeError:
            pass
    finally:
        monkeypatch.setattr(wells_router, "_delete_well_data", orig_delete)

    assert well_state.get_well_lock(wid)["locked"] is True, "well state was deleted before DB commit"
    assert len(well_state.load_snapshots(wid)) == 1

    # Unlock so real DELETE succeeds cleanly
    well_state.set_well_lock(wid, False, actor="qa")
    r_del = client.delete(f"/api/wells/{wid}", headers=h)
    assert r_del.status_code == 204, r_del.text

    assert well_state.load_snapshots(wid) == []
    db2 = SessionLocal()
    try:
        assert db2.query(Well).filter(Well.id == wid).first() is None
        assert db2.query(AuditLog).filter(AuditLog.well_id == wid).count() >= 1
        assert db2.query(LogRun).filter(LogRun.well_id == wid).count() == 0
        assert db2.query(SourceRockAnalysis).filter(SourceRockAnalysis.well_id == wid).count() == 0
        assert db2.query(WellMember).filter(WellMember.well_id == wid).count() == 0
    finally:
        db2.close()


def test_delete_project_and_log_run_and_velocity_model_clean_fks():
    from backend.audit import append_audit_entry
    from backend.database import SessionLocal
    from backend.models import (
        AuditLog,
        FaultSurface,
        ImageAsset,
        LogRun,
        Project,
        ProjectMember,
        Prospect,
        ProspectPortfolio,
        SeismicFaultLink,
        SeismicHorizon,
        SeismicLine,
        SeismicMigration,
        SeismicSurface,
        SourceRockAnalysis,
        VelocityModel,
        Well,
    )

    h = {"X-User-Role": "admin"}
    db = SessionLocal()
    try:
        proj = Project(name="FullProjDel")
        db.add(proj)
        db.flush()
        well = Well(project_id=proj.id, name="ProjWell")
        db.add(well)
        db.flush()
        lr = LogRun(well_id=well.id, run_number=1, filename="r.las")
        db.add(lr)
        db.flush()
        img = ImageAsset(well_id=well.id, log_run_id=lr.id, file_path="img.png", depth_top=10.0, depth_bottom=20.0)
        db.add(img)
        db.add(SourceRockAnalysis(well_id=well.id, log_run_id=lr.id))
        vm = VelocityModel(project_id=proj.id, name="VM1", velocity_m_s=2500.0)
        db.add(vm)
        db.flush()
        line = SeismicLine(project_id=proj.id, name="SL1", file_path="s.sgy")
        db.add(line)
        db.flush()
        db.add(SeismicHorizon(line_id=line.id, name="H1"))
        link = SeismicFaultLink(line_id=line.id, name="L1")
        db.add(link)
        db.flush()
        surf = SeismicSurface(line_id=line.id, name="S1", velocity_model_id=vm.id)
        db.add(surf)
        db.flush()
        fsurf = FaultSurface(line_id=line.id, link_id=link.id, name="FS1", velocity_model_id=vm.id)
        db.add(fsurf)
        db.add(
            SeismicMigration(
                line_id=line.id,
                name="Mig1",
                velocity_m_s=2500.0,
                inline_spacing_m=25.0,
                crossline_spacing_m=25.0,
                file_path="mig.npz",
            )
        )
        db.add(Prospect(project_id=proj.id, line_id=line.id, surface_id=surf.id, name="Pros1"))
        db.add(ProspectPortfolio(project_id=proj.id, name="Port1"))
        db.add(ProjectMember(project_id=proj.id, subject="alice", role="interpreter"))
        db.commit()
        pid, lr_id, vm_id, img_id, fsurf_id, surf_id = proj.id, lr.id, vm.id, img.id, fsurf.id, surf.id
    finally:
        db.close()

    # 1. Delete LogRun -> nulls ImageAsset.log_run_id and deletes SourceRockAnalysis
    r_lr = client.delete(f"/api/log-runs/{lr_id}", headers=h)
    assert r_lr.status_code == 204, r_lr.text
    db_chk = SessionLocal()
    try:
        assert db_chk.query(LogRun).filter(LogRun.id == lr_id).first() is None
        assert db_chk.query(ImageAsset).filter(ImageAsset.id == img_id).first().log_run_id is None
    finally:
        db_chk.close()

    # 2. Delete VelocityModel -> nulls FaultSurface & SeismicSurface velocity_model_id
    r_vm = client.delete(f"/api/projects/{pid}/velocity-models/{vm_id}", headers=h)
    assert r_vm.status_code == 204, r_vm.text
    db_chk2 = SessionLocal()
    try:
        assert db_chk2.query(VelocityModel).filter(VelocityModel.id == vm_id).first() is None
        assert db_chk2.query(FaultSurface).filter(FaultSurface.id == fsurf_id).first().velocity_model_id is None
        assert db_chk2.query(SeismicSurface).filter(SeismicSurface.id == surf_id).first().velocity_model_id is None
    finally:
        db_chk2.close()

    # 3. Record audit row referencing project, then delete project
    db_a = SessionLocal()
    try:
        append_audit_entry(db_a, action="test:proj_ref", entity_type="project", entity_id=pid, project_id=pid)
    finally:
        db_a.close()

    r_proj = client.delete(f"/api/projects/{pid}", headers=h)
    assert r_proj.status_code == 204, r_proj.text
    db_chk3 = SessionLocal()
    try:
        assert db_chk3.query(Project).filter(Project.id == pid).first() is None
        assert db_chk3.query(AuditLog).filter(AuditLog.project_id == pid).count() >= 1
    finally:
        db_chk3.close()


def test_alembic_postgres_offline_sql_upgrade_and_downgrade():
    env = dict(os.environ)
    env["BORELIA_DATABASE_URL"] = "postgresql+psycopg://postgres:postgres@localhost:5432/borelia"
    env["BORELIA_ENV"] = "prod"
    env["PYTHONPATH"] = str(ROOT)

    up = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert up.returncode == 0, f"PG offline upgrade failed:\n{up.stderr}"
    assert "ON DELETE CASCADE" in up.stdout
    assert "DROP CONSTRAINT" in up.stdout

    down = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "head:base", "--sql"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert down.returncode == 0, f"PG offline downgrade failed:\n{down.stderr}"
    assert "DROP TRIGGER IF EXISTS trg_audit_log_no_delete ON audit_log" in down.stdout
    assert "DROP TRIGGER IF EXISTS trg_audit_log_no_update ON audit_log" in down.stdout
    assert "DROP FUNCTION IF EXISTS geolog_audit_log_immutable()" in down.stdout


def test_unversioned_incomplete_db_refuses_blind_head_stamp(tmp_path):
    import sqlite3

    db_path = tmp_path / "incomplete_legacy.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT)")
        conn.commit()
    finally:
        conn.close()

    env = dict(os.environ)
    env.pop("BORELIA_DATABASE_URL", None)
    env["BORELIA_DB_PATH"] = str(db_path)
    env["BORELIA_ENV"] = "test"
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.run(
        [sys.executable, "-c", "from backend.schema import run_migrations; run_migrations()"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode != 0
    conn2 = sqlite3.connect(db_path)
    try:
        tables = {r[0] for r in conn2.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn2.close()
    assert "alembic_version" not in tables


def test_pg_tools_copy_runs_alembic_preserves_triggers_and_rollback(tmp_path):
    import sqlite3
    from sqlalchemy import create_engine, text
    from backend.pg_tools import copy_database, rollback

    src_db = tmp_path / "pg_src.db"
    dst_db = tmp_path / "pg_dst.db"

    env = dict(os.environ)
    env.pop("BORELIA_DATABASE_URL", None)
    env["BORELIA_DB_PATH"] = str(src_db)
    env["BORELIA_ENV"] = "test"
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr

    src_url = f"sqlite:///{src_db}"
    dst_url = f"sqlite:///{dst_db}"
    eng = create_engine(src_url)
    with eng.begin() as conn:
        conn.execute(text("INSERT INTO projects (name) VALUES ('CopyProj')"))
        conn.execute(
            text(
                "INSERT INTO audit_log (action, entity_type, details, prev_hash, entry_hash) "
                "VALUES ('test:copy', 'project', 'd', '', 'abc')"
            )
        )

    report = copy_database(src_url, dst_url, batch_size=2)
    assert report["ok"] is True

    conn = sqlite3.connect(dst_db)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        triggers = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        rev = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    finally:
        conn.close()
    assert "alembic_version" in tables and rev
    assert "trg_audit_log_no_update" in triggers
    assert "trg_audit_log_no_delete" in triggers

    rb = rollback(dst_url, confirm=True)
    assert rb["ok"] is True


# ─── Slice 2.3: Audit Trail Hardening & Observability Deduplication ─────────


def test_audit_truncates_oversize_request_id_and_path_and_verifies(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.audit import append_audit_entry, compute_audit_chain_report
    from backend.database import SessionLocal
    from backend.models import AuditLog

    long_rid = "req-" + ("x" * 120) + "\r\ninjected"
    r = client.post(
        "/api/projects/",
        json={"name": "AuditTruncProj"},
        headers={"X-User-Role": "admin", "X-Request-ID": long_rid},
    )
    assert r.status_code in (200, 201), r.text
    assert len(r.headers.get("X-Request-ID", "")) <= 64
    assert "\r" not in r.headers.get("X-Request-ID", "")
    assert "\n" not in r.headers.get("X-Request-ID", "")

    shared_db = SessionLocal()
    try:
        mw_row = shared_db.query(AuditLog).order_by(AuditLog.id.desc()).first()
        assert mw_row is not None
        assert len(mw_row.request_id) <= 64
    finally:
        shared_db.close()

    eng = create_engine(f"sqlite:///{tmp_path / 'audit_trunc.db'}")
    AuditLog.__table__.create(eng)
    IsolatedSession = sessionmaker(bind=eng)
    db = IsolatedSession()
    try:
        long_path = "/api/wells/1/" + ("a" * 320)
        h = append_audit_entry(
            db,
            action="act:" + ("z" * 130),
            entity_type="ent:" + ("t" * 80),
            details="detail payload",
            request_id="r" * 120,
            subject="subj:" + ("s" * 150),
            role="interpreter_" + ("r" * 70),
            method="PATCHCUSTOM",
            path=long_path,
            status_code=200,
            payload_hash="a" * 90,
        )
        row = db.query(AuditLog).filter(AuditLog.entry_hash == h).first()
        assert row is not None
        assert len(row.request_id) <= 64
        assert len(row.route_path) <= 255
        assert len(row.action) <= 100
        assert len(row.entity_type) <= 50
        assert len(row.auth_subject) <= 120
        assert len(row.auth_role) <= 50
        assert len(row.method) <= 10
        assert len(row.payload_hash) <= 64
        report = compute_audit_chain_report(0, db)
        assert report["ok"] is True, report["issues"][:3]
    finally:
        db.close()
        eng.dispose()


def test_audit_write_failure_logged_counted_and_flagged(monkeypatch, caplog):
    import logging
    from backend import main as main_mod
    from backend import observability

    before = observability.audit_write_failures()

    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated audit db failure")

    monkeypatch.setattr(main_mod, "append_audit_entry", _boom)
    with caplog.at_level(logging.ERROR, logger="borelia"):
        r = client.post(
            "/api/projects/",
            json={"name": "AuditFailFlagProj"},
            headers={"X-User-Role": "admin"},
        )
    assert r.status_code in (200, 201), r.text
    assert r.headers.get("X-Audit-Status") == "failed"
    assert observability.audit_write_failures() == before + 1
    assert any("audit" in rec.message.lower() for rec in caplog.records if rec.levelno >= logging.ERROR)


def test_audit_canonical_hash_covers_action_details_timestamp_and_accepts_v1_rows(tmp_path):
    import datetime
    import hashlib
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker
    from backend.audit import _canonical_payload_v1, append_audit_entry, compute_audit_chain_report
    from backend.models import AuditLog

    db_file = tmp_path / "audit_v1_v2.db"
    eng = create_engine(f"sqlite:///{db_file}")
    AuditLog.__table__.create(eng)
    LocalSession = sessionmaker(bind=eng)
    db = LocalSession()
    try:
        # Insert a legacy v1 row directly
        v1_canon = _canonical_payload_v1(
            request_id="legacy-req",
            subject="alice",
            role="interpreter",
            method="POST",
            path="/api/wells/",
            status_code=200,
            payload_hash="",
            prev_hash="",
            well_id=None,
            project_id=1,
        )
        v1_hash = hashlib.sha256(v1_canon.encode("utf-8")).hexdigest()
        db.add(
            AuditLog(
                project_id=1,
                action="legacy:write",
                entity_type="well",
                details="legacy detail",
                user_label="local",
                request_id="legacy-req",
                auth_subject="alice",
                auth_role="interpreter",
                route_path="/api/wells/",
                method="POST",
                status_code=200,
                payload_hash="",
                prev_hash="",
                entry_hash=v1_hash,
                created_at=datetime.datetime(2026, 1, 1, 0, 0, 0),
            )
        )
        db.commit()

        # Append a v2 chained entry onto it
        h2 = append_audit_entry(
            db,
            action="write:post",
            entity_type="top",
            entity_id=42,
            well_id=7,
            project_id=1,
            details="/api/wells/7/tops",
            request_id="req-v2",
            subject="bob",
            role="admin",
            method="POST",
            path="/api/wells/7/tops",
            status_code=200,
            payload_hash="deadbeef",
        )
        assert compute_audit_chain_report(0, db)["ok"] is True

        # Tampering with action or details on the v2 row MUST be detected!
        db.execute(text("UPDATE audit_log SET action = 'tampered:action' WHERE entry_hash = :h"), {"h": h2})
        db.commit()
        rep = compute_audit_chain_report(0, db)
        assert rep["ok"] is False
        assert any(issue["type"] == "entry_hash_mismatch" for issue in rep["issues"])
    finally:
        db.close()
        eng.dispose()


def test_well_scoped_audit_populates_project_id():
    from backend.database import SessionLocal
    from backend.models import AuditLog, Project, Well

    db = SessionLocal()
    try:
        proj = Project(name="AuditWellProj")
        db.add(proj)
        db.flush()
        well = Well(project_id=proj.id, name="AuditWell1", depth_unit="FT")
        db.add(well)
        db.commit()
        pid, wid = proj.id, well.id
    finally:
        db.close()

    r = client.post(
        f"/api/wells/{wid}/tops",
        json={"formation_name": "TopAudit", "depth": 1200.0},
        headers={"X-User-Role": "interpreter"},
    )
    assert r.status_code in (200, 201), r.text

    db2 = SessionLocal()
    try:
        row = (
            db2.query(AuditLog)
            .filter(AuditLog.well_id == wid, AuditLog.route_path == f"/api/wells/{wid}/tops")
            .order_by(AuditLog.id.desc())
            .first()
        )
        assert row is not None
        assert row.project_id == pid
    finally:
        db2.close()


def test_audit_export_signature_accepts_uppercase_hex(monkeypatch):
    import hashlib
    import hmac
    from backend.audit import verify_audit_export_signature_payload
    from backend.validation import canonical_json

    monkeypatch.setenv("AUDIT_EXPORT_HMAC_KEY", "case-test-secret")
    monkeypatch.delenv("AUDIT_EXPORT_HMAC_KEYS_JSON", raising=False)
    monkeypatch.delenv("AUDIT_EXPORT_HMAC_ACTIVE_KID", raising=False)
    payload = {"ok": True, "verified_entries": 5}
    sig_lower = hmac.new(
        b"case-test-secret", canonical_json(payload).encode("utf-8"), hashlib.sha256
    ).hexdigest()
    res = verify_audit_export_signature_payload(payload, sig_lower.upper())
    assert res["ok"] is True
    assert res["reason_code"] == "SIGNATURE_VALID"


def test_audit_chain_verification_exceeds_10000_limit(tmp_path):
    import datetime
    import hashlib
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.audit import _canonical_payload, _format_audit_ts, compute_audit_chain_report
    from backend.models import AuditLog

    db_file = tmp_path / "audit_10k.db"
    eng = create_engine(f"sqlite:///{db_file}")
    AuditLog.__table__.create(eng)

    total_rows = 10005
    ts = datetime.datetime(2026, 1, 1, 0, 0, 0)
    ts_str = _format_audit_ts(ts)
    prev = ""
    rows = []
    for idx in range(total_rows):
        canon = _canonical_payload(
            request_id=f"r{idx}",
            subject="qa",
            role="viewer",
            method="POST",
            path="/api/test",
            status_code=200,
            payload_hash="",
            prev_hash=prev,
            well_id=None,
            project_id=None,
            action="write:post",
            entity_type="api",
            entity_id=None,
            details="/api/test",
            user_label="local",
            created_at=ts_str,
        )
        eh = hashlib.sha256(canon.encode("utf-8")).hexdigest()
        rows.append(
            {
                "action": "write:post",
                "entity_type": "api",
                "details": "/api/test",
                "user_label": "local",
                "request_id": f"r{idx}",
                "auth_subject": "qa",
                "auth_role": "viewer",
                "route_path": "/api/test",
                "method": "POST",
                "status_code": 200,
                "payload_hash": "",
                "prev_hash": prev,
                "entry_hash": eh,
                "created_at": ts,
            }
        )
        prev = eh

    with eng.begin() as conn:
        conn.execute(AuditLog.__table__.insert(), rows)

    LocalSession = sessionmaker(bind=eng)
    db = LocalSession()
    try:
        rep_all = compute_audit_chain_report(0, db, chunk_size=2500)
        assert rep_all["ok"] is True, rep_all["issues"][:3]
        assert rep_all["verified_entries"] == total_rows

        rep_explicit = compute_audit_chain_report(total_rows, db, chunk_size=2500)
        assert rep_explicit["ok"] is True
        assert rep_explicit["verified_entries"] == total_rows
    finally:
        db.close()
        eng.dispose()


def test_audit_immutability_status_queries_pg_trigger_for_postgres(monkeypatch):
    from backend.routers import audit as audit_router

    executed_sql: list[str] = []

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, stmt):
            executed_sql.append(str(stmt))

            class FakeRes:
                def fetchall(self):
                    return [("trg_audit_log_no_update",), ("trg_audit_log_no_delete",)]

            return FakeRes()

    class FakeDialect:
        name = "postgresql"

    class FakeEngine:
        dialect = FakeDialect()

        def connect(self):
            return FakeConn()

    monkeypatch.setattr(audit_router, "engine", FakeEngine())
    r = client.get("/api/audit-log/immutability-status", headers={"X-User-Role": "viewer"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["append_only_enforced"] is True
    assert any("pg_trigger" in sql and "tgenabled" in sql for sql in executed_sql)


def test_observability_buckets_nonstandard_methods_and_ops_summary_refreshes_once(monkeypatch):
    from backend import observability
    from backend.routers import ops as ops_router

    observability.record_request("PROPFIND", "/api/weird", 405, 2.0)
    observability.record_request("BOGUS_METHOD", "/api/weird2", 405, 3.0)
    with observability.OBS_METRICS_LOCK:
        by_method = dict(observability._LOCAL_METRICS.get("requests_by_method", {}))
    assert "PROPFIND" not in by_method
    assert "BOGUS_METHOD" not in by_method
    assert by_method.get("OTHER", 0) >= 2

    refresh_calls = 0
    orig_refresh = ops_router.refresh_metrics

    def _counted_refresh():
        nonlocal refresh_calls
        refresh_calls += 1
        return orig_refresh()

    monkeypatch.setattr(ops_router, "refresh_metrics", _counted_refresh)
    r = client.get("/api/ops/summary", headers={"X-User-Role": "viewer"})
    assert r.status_code == 200
    assert refresh_calls == 1, f"Expected ops_summary to refresh metrics once, got {refresh_calls}"


# ─── Slice 2.4: Backup/Restore Drill, Security Evidence & Attestation ───────


def _load_script_module(name: str, rel_path: str):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_backup_drill_with_file_backed_key_passes_all_ops_evidence_endpoints(tmp_path, monkeypatch):
    import json
    import sqlite3

    monkeypatch.chdir(tmp_path)
    db_path = tmp_path / "src.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO items (name) VALUES ('one'), ('two')")
        conn.commit()
    finally:
        conn.close()

    artifacts = tmp_path / "artifacts-src"
    (artifacts / "snapshots").mkdir(parents=True)
    (artifacts / "snapshots" / "w1.json").write_text('{"ok":true}', encoding="utf-8")

    key_file = tmp_path / "backup_signing_key"
    key_file.write_text("file-backed-drill-secret\n", encoding="utf-8")
    monkeypatch.delenv("BACKUP_DRILL_SIGNING_KEY", raising=False)
    monkeypatch.setenv("BACKUP_DRILL_SIGNING_KEY_FILE", str(key_file))

    drill = _load_script_module("backup_restore_drill", "scripts/backup_restore_drill.py")
    report = drill.run_drill(db_path, artifacts)
    assert report["ok"] is True

    report_file = Path(report["backup_db"]).parent / "report.json"
    raw_report = report_file.read_text(encoding="utf-8")
    assert raw_report == json.dumps(
        json.loads(raw_report), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )

    monkeypatch.setenv("BORELIA_BACKUP_DRILL_ARTIFACT_DIR", str(tmp_path / "artifacts" / "backup-drill"))

    r_status = client.get("/api/ops/security-evidence-status", headers={"X-User-Role": "admin"})
    assert r_status.status_code == 200
    s = r_status.json()
    assert s["ok"] is True
    assert s["report_sha256_matches_signature"] is True
    assert s["hmac_signature_valid"] is True

    r_man = client.get("/api/ops/security-evidence/manifest", headers={"X-User-Role": "admin"})
    assert r_man.status_code == 200
    assert r_man.json()["ok"] is True

    r_att = client.get("/api/ops/security-evidence/attest/latest", headers={"X-User-Role": "viewer"})
    assert r_att.status_code == 200
    assert r_att.json()["ok"] is True
    assert r_att.json()["reason_code"] == "ATTEST_VALID"

    r_gate = client.get("/api/ops/security-evidence/gate", headers={"X-User-Role": "viewer"})
    assert r_gate.status_code == 200
    assert r_gate.json()["ok"] is True
    assert r_gate.json()["gate_reason_code"] == "GATE_PASS"


def test_backup_drill_compares_restored_counts_against_backup_snapshot(tmp_path, monkeypatch):
    import sqlite3

    monkeypatch.chdir(tmp_path)
    db_path = tmp_path / "live.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO items (name) VALUES ('initial')")
        conn.commit()
    finally:
        conn.close()

    drill = _load_script_module("backup_restore_drill", "scripts/backup_restore_drill.py")
    orig_backup = drill.backup_sqlite

    def _backup_then_mutate_live(src: Path, dst: Path) -> None:
        orig_backup(src, dst)
        c2 = sqlite3.connect(src)
        try:
            c2.execute("INSERT INTO items (name) VALUES ('concurrent_write')")
            c2.commit()
        finally:
            c2.close()

    monkeypatch.setattr(drill, "backup_sqlite", _backup_then_mutate_live)
    report = drill.run_drill(db_path, None)
    assert report["ok"] is True
    assert report["row_counts"]["original"] == {"items": 1}
    assert report["row_counts"]["restore"] == {"items": 1}
    assert report["row_counts"]["match"] is True
    assert report["row_counts"].get("snapshot_source") == "backup"


def test_security_evidence_attest_cli_supports_bearer_token_and_file(tmp_path, monkeypatch):
    import urllib.request

    (tmp_path / "report.json").write_text('{"ok":true}', encoding="utf-8")
    (tmp_path / "report.signature.json").write_text('{"report_sha256":"' + ("a" * 64) + '"}', encoding="utf-8")

    tok_file = tmp_path / "auth_token"
    tok_file.write_text("file-bearer-jwt\n", encoding="utf-8")
    monkeypatch.delenv("BORELIA_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("BORELIA_AUTH_TOKEN_FILE", str(tok_file))

    attest_mod = _load_script_module("security_evidence_attest", "scripts/security_evidence_attest.py")
    captured: list[urllib.request.Request] = []

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"ok": true}'

    def _fake_urlopen(req, timeout=10):
        captured.append(req)
        return FakeResp()

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    monkeypatch.setattr(
        sys,
        "argv",
        ["security_evidence_attest.py", "--base-url", "http://127.0.0.1:8000", "--artifact-dir", str(tmp_path)],
    )
    rc = attest_mod.main()
    assert rc == 0
    assert len(captured) == 1
    headers = {k.lower(): v for k, v in captured[0].header_items()}
    assert headers.get("authorization") == "Bearer file-bearer-jwt"
    assert "x-user-role" not in headers


def test_backup_drill_pg_path_invokes_pg_dump_and_pg_restore_and_passes_ops(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace

    monkeypatch.chdir(tmp_path)
    key_file = tmp_path / "pg_drill_key"
    key_file.write_text("pg-drill-secret\n", encoding="utf-8")
    monkeypatch.delenv("BACKUP_DRILL_SIGNING_KEY", raising=False)
    monkeypatch.setenv("BACKUP_DRILL_SIGNING_KEY_FILE", str(key_file))

    drill = _load_script_module("backup_restore_drill", "scripts/backup_restore_drill.py")
    commands: list[list[str]] = []

    def _fake_run(cmd, capture_output=True, text=True, check=False, timeout=None):
        commands.append(list(cmd))
        exe = cmd[0]
        if exe == "pg_dump":
            idx = cmd.index("--file")
            dump_path = Path(cmd[idx + 1])
            dump_path.parent.mkdir(parents=True, exist_ok=True)
            dump_path.write_bytes(b"PGDMP_TEST_BYTES")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if exe == "pg_restore" and "--list" in cmd:
            return SimpleNamespace(
                returncode=0,
                stdout="1; 1259 16385 TABLE public projects postgres\n2; 1259 16386 TABLE public wells postgres\n",
                stderr="",
            )
        if exe == "pg_restore":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    monkeypatch.setattr(drill, "pg_table_counts", lambda url: {"projects": 2, "wells": 4})

    report = drill.run_pg_drill(
        "postgresql+psycopg://u:p@localhost:5432/borelia",
        None,
        restore_database_url="postgresql+psycopg://u:p@localhost:5432/borelia_restore",
    )
    assert report["ok"] is True
    assert report["dialect"] == "postgresql"
    assert report["row_counts"]["match"] is True
    assert any(c[0] == "pg_dump" and "postgresql://" in " ".join(c) and "+psycopg" not in " ".join(c) for c in commands)
    assert any(c[0] == "pg_restore" and "--list" in c for c in commands)
    assert any(c[0] == "pg_restore" and "--clean" in c for c in commands)

    monkeypatch.setenv("BORELIA_BACKUP_DRILL_ARTIFACT_DIR", str(tmp_path / "artifacts" / "backup-drill"))
    assert client.get("/api/ops/security-evidence-status", headers={"X-User-Role": "admin"}).json()["ok"] is True
    assert client.get("/api/ops/security-evidence/attest/latest", headers={"X-User-Role": "viewer"}).json()["ok"] is True


def test_nightly_backup_script_hardening():
    txt = (ROOT / "scripts" / "nightly_backup.sh").read_text(encoding="utf-8")
    assert "BACKUP_DRILL_SIGNING_KEY_FILE" in txt
    find_lines = [ln for ln in txt.splitlines() if ln.strip().startswith("find ")]
    assert len(find_lines) >= 2
    assert all("-mindepth 1" in ln for ln in find_lines)
    assert "cp -r \"$LATEST\" \"$DEST/drill\"" not in txt
    assert "restore" in txt


# ─── Slice 2.5: Jobs, Filelock, Well-State Retries, Retention, 304, SEG-Y ───


def test_jobs_same_worker_cannot_double_claim_non_stale_running_job(tmp_path, monkeypatch):
    from backend import jobs

    monkeypatch.setenv("BORELIA_STATE_BACKEND", "file")
    monkeypatch.setattr(jobs, "JOBS_FILE", str(tmp_path / "jobs.json"))
    jid = jobs.create_job("unit-test", {"x": 1})
    first = jobs._claim(jid)
    assert first is not None
    assert first["worker_id"] == jobs.WORKER_ID
    second = jobs._claim(jid)
    assert second is None, "Same worker must not double-claim a non-stale running job"


def test_jobs_reaper_skips_fresh_queued_and_enforces_dead_letter_max_attempts(tmp_path, monkeypatch):
    import datetime
    from backend import jobs, state_backend

    # File mode
    monkeypatch.setenv("BORELIA_STATE_BACKEND", "file")
    monkeypatch.setattr(jobs, "JOBS_FILE", str(tmp_path / "jobs_reaper.json"))
    monkeypatch.setattr(jobs, "MAX_ATTEMPTS", 3)
    jobs.register_handler("noop", lambda payload, jid: {"ok": True})

    fresh_jid = jobs.create_job("noop", {"k": 1})
    assert jobs.recover_jobs(include_fresh_queued=False) == 0
    assert jobs.get_job(fresh_jid)["status"] == "queued"

    stale_ts = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=2)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    dead_jid = jobs.create_job("noop", {"k": 2})
    jobs.update_job(dead_jid, status="running", worker_id="dead-worker", attempts=3, started_at=stale_ts)
    assert jobs.recover_jobs(include_fresh_queued=False) == 0
    assert jobs.get_job(dead_jid)["status"] == "dead_letter"

    # Database mode
    monkeypatch.setenv("BORELIA_STATE_BACKEND", "database")
    state_backend.reset_jobs()
    try:
        db_fresh = jobs.create_job("noop", {"k": 3})
        assert jobs.recover_jobs(include_fresh_queued=False) == 0
        assert jobs.get_job(db_fresh)["status"] == "queued"

        db_dead = jobs.create_job("noop", {"k": 4})
        jobs.update_job(
            db_dead,
            status="running",
            worker_id="dead-worker",
            attempts=3,
            started_at=stale_ts,
            started_epoch=1.0,
        )
        assert jobs.recover_jobs(include_fresh_queued=False) == 0
        assert jobs.get_job(db_dead)["status"] == "dead_letter"
        assert state_backend.claim_job(db_dead, "other-worker", 900, max_attempts=3) is None
    finally:
        state_backend.reset_jobs()


def test_jobs_worker_id_fencing_prevents_stale_worker_overwrite(tmp_path, monkeypatch):
    from backend import jobs, state_backend

    # File mode
    monkeypatch.setenv("BORELIA_STATE_BACKEND", "file")
    monkeypatch.setattr(jobs, "JOBS_FILE", str(tmp_path / "jobs_fence.json"))
    jid = jobs.create_job("noop", {})
    jobs.update_job(jid, status="running", worker_id="new-worker")
    jobs.update_job(jid, status="done", result={"stale": True}, expected_worker_id="stale-worker")
    cur = jobs.get_job(jid)
    assert cur["status"] == "running"
    assert cur["result"] is None

    # Database mode
    monkeypatch.setenv("BORELIA_STATE_BACKEND", "database")
    state_backend.reset_jobs()
    try:
        db_jid = jobs.create_job("noop", {})
        jobs.update_job(db_jid, status="running", worker_id="new-worker")
        jobs.update_job(db_jid, status="done", result={"stale": True}, expected_worker_id="stale-worker")
        cur_db = jobs.get_job(db_jid)
        assert cur_db["status"] == "running"
        assert cur_db["result"] is None
    finally:
        state_backend.reset_jobs()


def test_state_backend_mutate_well_state_does_not_mutate_default_and_handles_conflict(monkeypatch):
    from sqlalchemy.exc import IntegrityError
    from backend import state_backend

    monkeypatch.setenv("BORELIA_STATE_BACKEND", "database")
    state_backend.reset_well_state()
    try:
        default_obj = {"items": []}
        res = state_backend.mutate_well_state("k-deepcopy", lambda d: d["items"].append("x") or d, default=default_obj)
        assert res == {"items": ["x"]}
        assert default_obj == {"items": []}, "mutate_well_state mutated caller's default object!"

        # Simulate concurrent insert conflict on attempt 1 (row inserted between SELECT None and INSERT)
        orig_loads = state_backend._loads
        injected = {"done": False}

        def _inject_conflict_once(raw, default):
            return orig_loads(raw, default)

        from sqlalchemy.engine import Connection
        orig_execute = Connection.execute

        def _racing_execute(self, statement, parameters=None, *args, **kwargs):
            sql_txt = str(statement)
            if (
                not injected["done"]
                and "INSERT INTO shared_well_state" in sql_txt
                and isinstance(parameters, dict)
                and parameters.get("key") == "k-race"
            ):
                injected["done"] = True
                # Commit a competing row from a separate engine connection
                with state_backend.engine.begin() as c2:
                    c2.execute(
                        statement,
                        {"key": "k-race", "payload": '{"items":["winner"]}', "updated_at": 1.0},
                    )
                raise IntegrityError(sql_txt, parameters, Exception("unique violation"))
            return orig_execute(self, statement, parameters, *args, **kwargs)

        monkeypatch.setattr(Connection, "execute", _racing_execute)
        out = state_backend.mutate_well_state("k-race", lambda d: d["items"].append("second") or list(d["items"]), default={"items": []})
        assert out == ["winner", "second"]
    finally:
        state_backend.reset_well_state()


def test_filelock_timeout_does_not_unlock_unacquired_and_normalizes_paths(tmp_path, monkeypatch):
    import pytest
    from backend import filelock

    monkeypatch.setenv("BORELIA_ARTIFACT_DIR", str(tmp_path))
    p1 = tmp_path / "locks.json"
    p2 = tmp_path / "subdir" / ".." / "locks.json"
    with filelock.interprocess_lock(str(p1), timeout=1.0):
        with pytest.raises(TimeoutError):
            with filelock.interprocess_lock(str(p2), timeout=0.05):
                pass


def test_retention_sweep_purges_expired_tokens_rate_limits_jobs_metrics_and_bounds_edit_cache(tmp_path, monkeypatch):
    import datetime
    import time
    from backend import main as main_mod
    from backend import observability, state_backend
    from backend.database import SessionLocal
    from backend.models import RevokedToken
    from backend.routers import log_runs as log_runs_router

    monkeypatch.setenv("BORELIA_STATE_BACKEND", "database")
    state_backend.reset_rate_limits()
    state_backend.reset_jobs()

    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    db = SessionLocal()
    try:
        db.add(RevokedToken(jti="exp-tok-1", subject="u1", reason="logout", expires_at=now - datetime.timedelta(hours=1)))
        db.add(RevokedToken(jti="act-tok-1", subject="u1", reason="logout", expires_at=now + datetime.timedelta(hours=1)))
        db.add(RevokedToken(jti="sc:cutoff1", subject="u1", reason="cutoff_ns:123", expires_at=None))
        db.commit()
    finally:
        db.close()

    with state_backend.engine.begin() as conn:
        from sqlalchemy import text
        old_ts = time.time() - 3600
        fut_ts = time.time() + 3600
        conn.execute(text("INSERT INTO shared_rate_buckets (key, count, reset_at) VALUES ('old_b', 1, :t)"), {"t": old_ts})
        conn.execute(text("INSERT INTO shared_rate_buckets (key, count, reset_at) VALUES ('new_b', 1, :t)"), {"t": fut_ts})
        conn.execute(text("INSERT INTO shared_rate_locks (key, until, failures) VALUES ('old_l', :t, 5)"), {"t": old_ts})
        conn.execute(text("INSERT INTO shared_rate_locks (key, until, failures) VALUES ('new_l', :t, 5)"), {"t": fut_ts})
        old_epoch = time.time() - 10 * 86400
        conn.execute(
            text(
                "INSERT INTO shared_jobs (id, type, payload, status, progress, attempts, created_at, created_epoch, finished_at, finished_epoch) "
                "VALUES ('old_job', 't', '{}', 'done', 100, 1, '2026-01-01T00:00:00Z', :e, '2026-01-01T00:00:01Z', :e)"
            ),
            {"e": old_epoch},
        )
        conn.execute(
            text(
                "INSERT INTO shared_jobs (id, type, payload, status, progress, attempts, created_at, created_epoch, finished_at, finished_epoch) "
                "VALUES ('new_job', 't', '{}', 'done', 100, 1, '2026-12-06T00:00:00Z', :n, '2026-12-06T00:00:01Z', :n)"
            ),
            {"n": time.time()},
        )
        conn.execute(
            text(
                "INSERT INTO shared_metric_workers (worker_id, payload, updated_at) "
                "VALUES ('stale-db-worker', '{}', :e)"
            ),
            {"e": old_epoch},
        )

    stale_metric = Path(observability.METRICS_FILE).parent / "metrics-stale-worker-test.json"
    stale_metric.parent.mkdir(parents=True, exist_ok=True)
    stale_metric.write_text('{"requests_total":1}', encoding="utf-8")
    old_mtime = time.time() - 3 * 86400
    os.utime(stale_metric, (old_mtime, old_mtime))

    try:
        summary = main_mod.run_retention_sweep()
        assert summary["revoked_tokens"] >= 1
        assert summary["rate_limits"] >= 2
        assert summary["jobs"] >= 1
        assert summary["metric_files"] >= 2
        assert not stale_metric.exists()

        db2 = SessionLocal()
        try:
            assert db2.query(RevokedToken).filter(RevokedToken.jti == "exp-tok-1").first() is None
            assert db2.query(RevokedToken).filter(RevokedToken.jti == "act-tok-1").first() is not None
            assert db2.query(RevokedToken).filter(RevokedToken.jti == "sc:cutoff1").first() is not None
        finally:
            db2.close()

        # Verify CURVE_EDIT_ORIGINALS cache bounding
        log_runs_router.CURVE_EDIT_ORIGINALS.clear()
        for i in range(log_runs_router.MAX_CURVE_EDIT_CACHE_KEYS + 25):
            log_runs_router._record_curve_edit_original(f"{i}:GR", 0, 10.0)
        assert len(log_runs_router.CURVE_EDIT_ORIGINALS) <= log_runs_router.MAX_CURVE_EDIT_CACHE_KEYS
        assert "0:GR" not in log_runs_router.CURVE_EDIT_ORIGINALS
    finally:
        log_runs_router.CURVE_EDIT_ORIGINALS.clear()
        state_backend.reset_rate_limits()
        state_backend.reset_jobs()


def test_extract_dlis_image_closes_dlis_context_manager(monkeypatch):
    import types
    import numpy as np
    import pytest
    from backend import image_logs

    exit_calls = {"count": 0}

    class FakeFrame:
        name = "F1"

        def curves(self):
            dtype = [("DEPT", np.float64), ("IMG", np.float64, (4,))]
            arr = np.zeros(3, dtype=dtype)
            arr["DEPT"] = [100.0, 101.0, 102.0]
            arr["IMG"] = np.ones((3, 4))
            return arr

    class FakeLogical:
        frames = [FakeFrame()]

    class FakeDlisCtx:
        def __enter__(self):
            return [FakeLogical()]

        def __exit__(self, exc_type, exc, tb):
            exit_calls["count"] += 1
            return False

    fake_dlis = types.ModuleType("dlisio.dlis")
    fake_dlis.load = lambda path: FakeDlisCtx()
    fake_dlisio = types.ModuleType("dlisio")
    fake_dlisio.dlis = fake_dlis
    monkeypatch.setitem(sys.modules, "dlisio", fake_dlisio)
    monkeypatch.setitem(sys.modules, "dlisio.dlis", fake_dlis)

    out = image_logs.extract_dlis_image("fake.dlis", "IMG")
    assert out["width"] == 4
    assert exit_calls["count"] == 1

    with pytest.raises(ValueError, match="not found"):
        image_logs.extract_dlis_image("fake.dlis", "MISSING")
    assert exit_calls["count"] == 2


def test_curve_data_304_has_empty_body_and_curve_edit_updates_last_modified():
    import datetime
    import numpy as np
    from backend.database import SessionLocal
    from backend.models import CurveData, LogRun, Project, Well

    db = SessionLocal()
    try:
        proj = Project(name="Cache304Proj")
        db.add(proj)
        db.flush()
        well = Well(project_id=proj.id, name="Cache304Well", depth_unit="FT")
        db.add(well)
        db.flush()
        past = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=30)).replace(
            tzinfo=None, microsecond=0
        )
        lr = LogRun(
            well_id=well.id,
            run_number=1,
            filename="cache.las",
            num_points=4,
            uploaded_at=past,
            updated_at=past,
        )
        db.add(lr)
        db.flush()
        db.add(CurveData(log_run_id=lr.id, mnemonic="DEPT", num_points=4, data_binary=np.array([100.0, 101.0, 102.0, 103.0]).tobytes()))
        db.add(CurveData(log_run_id=lr.id, mnemonic="GR", num_points=4, data_binary=np.array([40.0, 50.0, 60.0, 70.0]).tobytes()))
        db.commit()
        lr_id = lr.id
    finally:
        db.close()

    h = {"X-User-Role": "interpreter"}
    r1 = client.post(f"/api/log-runs/{lr_id}/data", json={"curve_mnemonics": ["GR"]}, headers=h)
    assert r1.status_code == 200
    etag = r1.headers["ETag"]
    last_mod = r1.headers["Last-Modified"]

    r_304_etag = client.post(
        f"/api/log-runs/{lr_id}/data",
        json={"curve_mnemonics": ["GR"]},
        headers={**h, "If-None-Match": etag},
    )
    assert r_304_etag.status_code == 304
    assert r_304_etag.content == b""

    r_304_ims = client.post(
        f"/api/log-runs/{lr_id}/data",
        json={"curve_mnemonics": ["GR"]},
        headers={**h, "If-Modified-Since": last_mod},
    )
    assert r_304_ims.status_code == 304
    assert r_304_ims.content == b""

    d1 = client.get(f"/api/log-runs/{lr_id}/data-decimated", headers={"X-User-Role": "viewer"})
    assert d1.status_code == 200
    d_304 = client.get(
        f"/api/log-runs/{lr_id}/data-decimated",
        headers={"X-User-Role": "viewer", "If-None-Match": d1.headers["ETag"]},
    )
    assert d_304.status_code == 304
    assert d_304.content == b""

    # Curve edit must bump LogRun.updated_at so prior If-Modified-Since is invalidated!
    r_edit = client.post(
        f"/api/log-runs/{lr_id}/curve-edit",
        json={"mnemonic": "GR", "edits": [{"depth": 101.0, "new_value": 55.0}]},
        headers=h,
    )
    assert r_edit.status_code == 200
    r_after = client.post(
        f"/api/log-runs/{lr_id}/data",
        json={"curve_mnemonics": ["GR"]},
        headers={**h, "If-Modified-Since": last_mod},
    )
    assert r_after.status_code == 200
    assert r_after.json()["GR"][1] == 55.0


def test_delete_seismic_line_rbac_cascades_and_cleans_artifacts():
    from backend import well_state
    from backend.database import SessionLocal
    from backend.models import Project, SeismicLine, SeismicMigration

    art_dir = Path(well_state.ARTIFACT_DIR)
    sgy_dir = art_dir / "seismic"
    mig_dir = art_dir / "migrations"
    sgy_dir.mkdir(parents=True, exist_ok=True)
    mig_dir.mkdir(parents=True, exist_ok=True)
    sgy_file = sgy_dir / "del_test.sgy"
    idx_file = sgy_dir / "del_test.index.json"
    mig_file = mig_dir / "del_test.npz"
    sgy_file.write_bytes(b"SEGY")
    idx_file.write_text("{}", encoding="utf-8")
    mig_file.write_bytes(b"NPZ")

    db = SessionLocal()
    try:
        proj = Project(name="DelSeismicProj")
        db.add(proj)
        db.flush()
        line = SeismicLine(
            project_id=proj.id,
            name="DelLine",
            file_path=str(sgy_file),
            trace_headers_path=str(idx_file),
        )
        db.add(line)
        db.flush()
        db.add(
            SeismicMigration(
                line_id=line.id,
                name="DelMig",
                velocity_m_s=2500.0,
                inline_spacing_m=25.0,
                crossline_spacing_m=25.0,
                file_path=str(mig_file),
            )
        )
        db.commit()
        line_id = line.id
    finally:
        db.close()

    assert client.delete(f"/api/seismic/{line_id}", headers={"X-User-Role": "viewer"}).status_code == 403
    assert client.delete(f"/api/seismic/{line_id}", headers={"X-User-Role": "interpreter"}).status_code == 403
    r_del = client.delete(f"/api/seismic/{line_id}", headers={"X-User-Role": "admin"})
    assert r_del.status_code == 204, r_del.text

    assert not sgy_file.exists()
    assert not idx_file.exists()
    assert not mig_file.exists()
    db2 = SessionLocal()
    try:
        assert db2.query(SeismicLine).filter(SeismicLine.id == line_id).first() is None
        assert db2.query(SeismicMigration).filter(SeismicMigration.line_id == line_id).count() == 0
    finally:
        db2.close()


def test_app_uses_lifespan_without_on_event_handlers():
    from backend import jobs
    from backend.main import app as fastapi_app

    assert not fastapi_app.router.on_startup
    assert not fastapi_app.router.on_shutdown

    jobs.register_handler("lifespan-double", lambda payload, jid: int(payload["x"]) * 2)
    with TestClient(fastapi_app):
        pass
    with TestClient(fastapi_app):
        jid = jobs.submit_job("lifespan-double", {"x": 6})
        deadline = __import__("time").time() + 5.0
        while __import__("time").time() < deadline:
            cur = jobs.get_job(jid)
            if cur and cur["status"] in {"done", "failed"}:
                break
            __import__("time").sleep(0.02)
        assert jobs.get_job(jid)["result"] == 12




