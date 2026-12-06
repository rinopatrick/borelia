"""compute-sw save=true persists SW/PHIE/VSH as curves (opt-in).

Default (no save flag) stays stateless: no CurveData rows added.
With save=true, SW/PHIE/VSH are stored on the same log run and readable via
GET /api/log-runs/{id}/curves. Re-running overwrites (one row per mnemonic).
"""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.main import SessionLocal, app
from backend.models import CurveData, LogRun, Project, Well

client = TestClient(app)
HEADERS = {"X-User-Role": "interpreter"}

N = 10
DEPTH = [1000.0 + 0.5 * i for i in range(N)]
GR = [50.0 + i for i in range(N)]
RT = [20.0 - 0.5 * i for i in range(N)]
NPHI = [0.25 - 0.005 * i for i in range(N)]
RHOB = [2.2 + 0.005 * i for i in range(N)]


@pytest.fixture
def sw_well():
    """Create a disposable well + log run and clean it up after the test."""
    db = SessionLocal()
    well_id: int | None = None
    try:
        project = db.query(Project).order_by(Project.id.asc()).first()
        assert project is not None
        well = Well(project_id=project.id, name="sw-save-well", depth_unit="FT")
        db.add(well)
        db.flush()
        well_id = well.id
        lr = LogRun(
            well_id=well.id,
            run_number=1,
            filename="sw-save-well.las",
            start_depth=DEPTH[0],
            stop_depth=DEPTH[-1],
            step=0.5,
            null_value=-999.25,
            num_points=N,
        )
        db.add(lr)
        db.flush()
        for mnemonic, vals in (("DEPT", DEPTH), ("GR", GR), ("RT", RT), ("NPHI", NPHI), ("RHOB", RHOB)):
            arr = np.asarray(vals, dtype=np.float64)
            db.add(
                CurveData(
                    log_run_id=lr.id,
                    mnemonic=mnemonic,
                    unit="",
                    description="",
                    num_points=N,
                    min_value=float(np.min(arr)),
                    max_value=float(np.max(arr)),
                    data_binary=arr.tobytes(),
                )
            )
        db.commit()
        lr_id = lr.id
    finally:
        db.close()

    try:
        yield well_id, lr_id
    finally:
        db = SessionLocal()
        try:
            row = db.query(Well).filter(Well.id == well_id).first()
            if row is not None:
                db.delete(row)
                db.commit()
        finally:
            db.close()


def _count_curves(lr_id: int) -> int:
    db = SessionLocal()
    try:
        return db.query(CurveData).filter(CurveData.log_run_id == lr_id).count()
    finally:
        db.close()


def test_compute_sw_default_is_stateless(sw_well):
    wid, lr_id = sw_well
    before = _count_curves(lr_id)
    r = client.post(f"/api/wells/{wid}/compute-sw", json={"model": "archie"}, headers=HEADERS)
    assert r.status_code == 200
    assert _count_curves(lr_id) == before


def test_compute_sw_default_response_has_no_saved_key(sw_well):
    """Story 20: opt-in save must not change the default response shape."""
    wid, _ = sw_well
    r = client.post(f"/api/wells/{wid}/compute-sw", json={"model": "archie"}, headers=HEADERS)
    assert r.status_code == 200
    assert "saved" not in r.json()


def test_compute_sw_save_persists_curves(sw_well):
    wid, lr_id = sw_well
    r = client.post(f"/api/wells/{wid}/compute-sw", json={"model": "archie", "save": True}, headers=HEADERS)
    assert r.status_code == 200
    body = r.json()
    assert body["saved"]["log_run_id"] == lr_id
    assert set(body["saved"]["mnemonics"]) == {"SW", "PHIE", "VSH"}

    curves = client.get(f"/api/log-runs/{lr_id}/curves", headers=HEADERS).json()
    by_name = {c["mnemonic"]: c for c in curves}
    assert {"SW", "PHIE", "VSH"} <= set(by_name)
    for mn in ("SW", "PHIE", "VSH"):
        assert by_name[mn]["unit"] == "v/v"

    readback = client.post(
        f"/api/log-runs/{lr_id}/data",
        json={"curve_mnemonics": ["SW", "PHIE", "VSH"], "step": 1},
        headers=HEADERS,
    )
    assert readback.status_code == 200
    data = readback.json()
    assert data["SW"] == pytest.approx(body["sw"], abs=1e-4)
    assert data["PHIE"] == pytest.approx(body["phie"], abs=1e-4)
    assert data["VSH"] == pytest.approx(body["vsh"], abs=1e-4)


def test_compute_sw_save_is_idempotent(sw_well):
    wid, lr_id = sw_well
    r1 = client.post(f"/api/wells/{wid}/compute-sw", json={"model": "archie", "rw": 0.05, "save": True}, headers=HEADERS)
    assert r1.status_code == 200
    r2 = client.post(f"/api/wells/{wid}/compute-sw", json={"model": "archie", "rw": 0.25, "save": True}, headers=HEADERS)
    assert r2.status_code == 200

    db = SessionLocal()
    try:
        for mnemonic in ("SW", "PHIE", "VSH"):
            n = db.query(CurveData).filter(
                CurveData.log_run_id == lr_id,
                CurveData.mnemonic == mnemonic,
            ).count()
            assert n == 1, mnemonic
    finally:
        db.close()

    readback = client.post(
        f"/api/log-runs/{lr_id}/data",
        json={"curve_mnemonics": ["SW"], "step": 1},
        headers=HEADERS,
    )
    assert readback.status_code == 200
    assert readback.json()["SW"] == pytest.approx(r2.json()["sw"], abs=1e-4)
    assert readback.json()["SW"][0] != pytest.approx(r1.json()["sw"][0], abs=1e-2)


def test_compute_sw_save_rejects_viewer(sw_well):
    wid, _ = sw_well
    r = client.post(
        f"/api/wells/{wid}/compute-sw",
        json={"model": "archie", "save": True},
        headers={"X-User-Role": "viewer"},
    )
    assert r.status_code == 403
