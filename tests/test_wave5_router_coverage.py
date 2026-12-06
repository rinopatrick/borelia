"""Wave 5 router coverage & structural regression suite."""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
from contextlib import contextmanager

import numpy as np
import pytest
import yaml
from fastapi.testclient import TestClient

from backend import interop as interop_mod
from backend.database import SessionLocal
from backend.main import app
from backend.models import CurveAlias, LogRun

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURE_DIR = REPO_ROOT / "test_data" / "dlisio"
ADMIN_HEADERS = {"X-User-Role": "admin"}
VIEWER_HEADERS = {"X-User-Role": "viewer"}


def _clean_env() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("BORELIA_DATABASE_URL", None)
    return env


@contextmanager
def _temp_well(client: TestClient, name_prefix: str = "W5-Well"):
    proj = client.post("/api/projects/", json={"name": f"{name_prefix}-Proj"}, headers=ADMIN_HEADERS)
    assert proj.status_code == 201, proj.text
    pid = proj.json()["id"]
    wid = None
    try:
        well = client.post(
            "/api/wells/",
            json={"project_id": pid, "name": name_prefix, "uwi": f"UWI-{pid}", "depth_unit": "FT"},
            headers=ADMIN_HEADERS,
        )
        assert well.status_code == 201, well.text
        wid = well.json()["id"]
        yield pid, wid
    finally:
        if wid is not None:
            client.post(f"/api/wells/{wid}/template-unlock", json={}, headers=ADMIN_HEADERS)
            client.post(f"/api/wells/{wid}/unlock", json={}, headers=ADMIN_HEADERS)
            client.delete(f"/api/wells/{wid}", headers=ADMIN_HEADERS)
        client.delete(f"/api/projects/{pid}", headers=ADMIN_HEADERS)


def _upload_synthetic_las(client: TestClient, wid: int, *, include_rxo: bool = True) -> int:
    depths = np.arange(3000.0, 3050.0, 1.0)
    lines = [
        "~VERSION INFORMATION",
        " VERS.                 2.0 : CWLS LOG ASCII STANDARD - VERSION 2.0",
        " WRAP.                  NO : ONE LINE PER DEPTH STEP",
        "~WELL INFORMATION",
        " STRT.FT           3000.00 : START DEPTH",
        " STOP.FT           3049.00 : STOP DEPTH",
        " STEP.FT              1.00 : STEP",
        " NULL.             -999.25 : NULL VALUE",
        "~CURVE INFORMATION",
        " DEPT.FT                   : DEPTH",
        " GR.GAPI                   : GAMMA RAY",
        " RT.OHMM                   : DEEP RESISTIVITY",
        " RILD.OHMM                 : ALIAS DEEP RESISTIVITY",
        " ZDEN.G/C3                 : DENSITY ALIAS",
        " NPHI.V/V                  : NEUTRON POROSITY",
        " RHOB.G/C3                 : BULK DENSITY",
        " DT.US/F                   : SONIC",
    ]
    if include_rxo:
        lines.append(" RXO.OHMM                  : SHALLOW RESISTIVITY")
    lines.append(" UNK.                      : UNKNOWN UNIT CURVE")
    lines.append("~ASCII")
    for i, d in enumerate(depths):
        gr = 25.0 + (i % 10) * 6.0
        rt = 12.0 + (i % 8) * 3.5
        rild = rt * 0.95
        zden = 2.32 + (i % 6) * 0.03
        nphi = 0.14 + (i % 5) * 0.02
        rhob = 2.30 + (i % 6) * 0.03
        dt = 78.0 + (i % 7) * 2.0
        unk = float(i + 1)
        row = f"{d:8.2f} {gr:7.2f} {rt:7.2f} {rild:7.2f} {zden:7.3f} {nphi:7.3f} {rhob:7.3f} {dt:7.2f}"
        if include_rxo:
            rxo = 2.0 + (i % 5) * 0.5
            row += f" {rxo:7.2f}"
        row += f" {unk:7.2f}"
        lines.append(row)
    payload = "\n".join(lines).encode("utf-8")
    resp = client.post(
        f"/api/wells/{wid}/upload-las",
        files={"file": ("synthetic.las", payload, "application/octet-stream")},
        headers=ADMIN_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["log_run_id"]


def test_templates_router_full_lifecycle():
    client = TestClient(app)
    r_list = client.get("/api/templates", headers=ADMIN_HEADERS)
    assert r_list.status_code == 200
    assert len(r_list.json()["templates"]) >= 6

    r_get = client.get("/api/templates/Sandstone-Standard", headers=ADMIN_HEADERS)
    assert r_get.status_code == 200
    assert r_get.json()["name"] == "Sandstone Standard"
    assert client.get("/api/templates/does-not-exist", headers=ADMIN_HEADERS).status_code == 404

    with _temp_well(client, "W5-Tpl") as (_pid, wid):
        assert (
            client.post("/api/wells/9999999/apply-template", json={"template_name": "Sandstone Standard"}, headers=ADMIN_HEADERS).status_code
            == 404
        )
        assert (
            client.post(f"/api/wells/{wid}/apply-template", json={"template_name": 123}, headers=ADMIN_HEADERS).status_code
            == 400
        )

        # Comparison before PetroParams exists
        comp_empty = client.get(f"/api/wells/{wid}/template-comparison", headers=ADMIN_HEADERS)
        assert comp_empty.status_code == 200
        assert comp_empty.json()["current"] is None

        # Preview before applying
        assert (
            client.post(f"/api/wells/{wid}/template-preview", json={"template_name": "unknown"}, headers=ADMIN_HEADERS).status_code
            == 400
        )
        prev = client.post(
            f"/api/wells/{wid}/template-preview",
            json={"template_name": "Carbonate"},
            headers=ADMIN_HEADERS,
        )
        assert prev.status_code == 200
        assert len(prev.json()["changes"]) > 0

        # Apply twice (create + update existing PetroParams)
        app1 = client.post(
            f"/api/wells/{wid}/apply-template",
            json={"template_name": "Sandstone Standard"},
            headers=ADMIN_HEADERS,
        )
        assert app1.status_code == 200
        assert app1.json()["applied_template"] == "Sandstone Standard"

        app2 = client.post(
            f"/api/wells/{wid}/apply-template",
            json={"name": "Carbonate"},
            headers=ADMIN_HEADERS,
        )
        assert app2.status_code == 200
        assert app2.json()["applied_template"] == "Carbonate"

        prev_after = client.post(
            f"/api/wells/{wid}/template-preview",
            json={"template_name": "Shale Gas"},
            headers=ADMIN_HEADERS,
        )
        assert prev_after.status_code == 200
        assert prev_after.json()["current"]["template"] == "Carbonate"

        comp = client.get(f"/api/wells/{wid}/template-comparison", headers=ADMIN_HEADERS)
        assert comp.status_code == 200
        assert any(c["is_current"] for c in comp.json()["comparisons"])

        # Lock -> 423 -> Unlock -> 200
        assert client.post(f"/api/wells/{wid}/template-lock", json={"reason": "QA"}, headers=ADMIN_HEADERS).status_code == 200
        locked = client.post(
            f"/api/wells/{wid}/apply-template",
            json={"template_name": "Shaly Sand"},
            headers=ADMIN_HEADERS,
        )
        assert locked.status_code == 423
        assert client.post(f"/api/wells/{wid}/template-unlock", json={}, headers=ADMIN_HEADERS).status_code == 200


def test_units_router_map_normalize_and_aliases():
    client = TestClient(app)
    r_conv = client.get("/api/unit-conversions", headers=ADMIN_HEADERS)
    assert r_conv.status_code == 200
    assert "canonical_aliases" in r_conv.json()

    with _temp_well(client, "W5-Units") as (_pid, wid):
        assert client.get(f"/api/wells/{wid}/unit-map", headers=ADMIN_HEADERS).status_code == 404
        assert client.post("/api/wells/9999999/normalize-units", json={"target": "si"}, headers=ADMIN_HEADERS).status_code == 404
        assert client.post(f"/api/wells/{wid}/normalize-units", json={"target": "si"}, headers=ADMIN_HEADERS).status_code == 404
        assert client.post(f"/api/wells/{wid}/resolve-aliases", json={"auto": False}, headers=ADMIN_HEADERS).status_code == 404

        lr_id = _upload_synthetic_las(client, wid)

        umap = client.get(f"/api/wells/{wid}/unit-map", headers=ADMIN_HEADERS)
        assert umap.status_code == 200
        by_mn = {c["mnemonic"]: c for c in umap.json()["curves"]}
        assert by_mn["RILD"]["canonical"] == "RT"
        assert "DEPT" in by_mn and "UNK" in by_mn

        # Bad target
        assert client.post(f"/api/wells/{wid}/normalize-units", json={"target": "metric"}, headers=ADMIN_HEADERS).status_code == 400

        # Dry run
        dry = client.post(f"/api/wells/{wid}/normalize-units", json={"target": "si", "apply": False}, headers=ADMIN_HEADERS)
        assert dry.status_code == 200
        assert dry.json()["applied"] is False
        assert len(dry.json()["conversions"]) > 0

        # Apply SI conversion (ft -> m, us/ft -> us/m, g/cc -> kg/m3, v/v)
        applied = client.post(f"/api/wells/{wid}/normalize-units", json={"target": "si", "apply": True}, headers=ADMIN_HEADERS)
        assert applied.status_code == 200
        assert applied.json()["applied"] is True
        actions = {c["mnemonic"]: c["action"] for c in applied.json()["conversions"]}
        assert actions.get("DEPT") == "converted"
        assert actions.get("RHOB") == "converted"

        db = SessionLocal()
        try:
            lr = db.query(LogRun).filter(LogRun.id == lr_id).first()
            assert lr is not None
            assert lr.start_depth == pytest.approx(3000.0 * 0.3048, rel=1e-4)
        finally:
            db.close()

        # Resolve aliases dry + auto-save + idempotent repeat
        res_dry = client.post(f"/api/wells/{wid}/resolve-aliases", json={"auto": False}, headers=ADMIN_HEADERS)
        assert res_dry.status_code == 200
        assert res_dry.json()["alias_count"] >= 2

        res_auto = client.post(f"/api/wells/{wid}/resolve-aliases", json={"auto": True}, headers=ADMIN_HEADERS)
        assert res_auto.status_code == 200
        res_repeat = client.post(f"/api/wells/{wid}/resolve-aliases", json={"auto": True}, headers=ADMIN_HEADERS)
        assert res_repeat.status_code == 200

        db = SessionLocal()
        try:
            aliases = db.query(CurveAlias).filter(CurveAlias.well_id == wid).all()
            assert any(a.original_mnemonic == "RILD" and a.alias_mnemonic == "RT" for a in aliases)
        finally:
            db.close()


def test_wells_uploads_router_paths(monkeypatch):
    from backend.routers import wells_uploads as uploads_router

    client = TestClient(app)
    dlis_bytes = (FIXTURE_DIR / "206_05a-_3_DWL_DWL_WIRE_258276498.DLIS").read_bytes()
    lis_bytes = (FIXTURE_DIR / "MUD_LOG_1.LIS").read_bytes()

    with _temp_well(client, "W5-Upload") as (_pid, wid):
        # DLIS validation & real fixture
        assert (
            client.post("/api/wells/9999999/upload-dlis", files={"file": ("a.dlis", b"x")}, headers=ADMIN_HEADERS).status_code
            == 404
        )
        assert (
            client.post(f"/api/wells/{wid}/upload-dlis", files={"file": ("empty.dlis", b"")}, headers=ADMIN_HEADERS).status_code
            == 400
        )
        assert (
            client.post(f"/api/wells/{wid}/upload-dlis", files={"file": ("bad.dlis", b"not-a-dlis")}, headers=ADMIN_HEADERS).status_code
            == 400
        )
        r_dlis = client.post(
            f"/api/wells/{wid}/upload-dlis",
            files={"file": ("sample.dlis", dlis_bytes, "application/octet-stream")},
            headers=ADMIN_HEADERS,
        )
        assert r_dlis.status_code == 200, r_dlis.text
        assert r_dlis.json()["source_format"] == "DLIS"
        assert r_dlis.json()["runs_created"] >= 1

        # LIS validation & real fixture
        assert (
            client.post("/api/wells/9999999/upload-lis", files={"file": ("a.lis", b"x")}, headers=ADMIN_HEADERS).status_code
            == 404
        )
        assert (
            client.post(f"/api/wells/{wid}/upload-lis", files={"file": ("empty.lis", b"")}, headers=ADMIN_HEADERS).status_code
            == 400
        )
        assert (
            client.post(f"/api/wells/{wid}/upload-lis", files={"file": ("bad.lis", b"not-a-lis")}, headers=ADMIN_HEADERS).status_code
            == 400
        )
        r_lis = client.post(
            f"/api/wells/{wid}/upload-lis",
            files={"file": ("sample.lis", lis_bytes, "application/octet-stream")},
            headers=ADMIN_HEADERS,
        )
        assert r_lis.status_code == 200, r_lis.text
        assert r_lis.json()["source_format"] == "LIS"

        # Bulk upload
        valid_las = (
            "~VERSION\n VERS. 2.0 : V2\n~WELL\n STRT.FT 100.0 : S\n STOP.FT 102.0 : E\n STEP.FT 1.0 : ST\n NULL. -999.25 : N\n"
            "~CURVE\n DEPT.FT : D\n GR.GAPI : G\n~ASCII\n 100 40\n 101 50\n 102 60\n"
        ).encode("utf-8")
        assert (
            client.post("/api/wells/9999999/bulk-upload", files=[("files", ("a.las", valid_las))], headers=ADMIN_HEADERS).status_code
            == 404
        )
        orig_parse_string = uploads_router.LASParser.parse_string

        def _flaky_parse(text: str):
            if "TRIGGER_LAS_ERROR" in text:
                raise ValueError("corrupt LAS structure")
            return orig_parse_string(text)

        monkeypatch.setattr(uploads_router.LASParser, "parse_string", staticmethod(_flaky_parse))
        r_bulk = client.post(
            f"/api/wells/{wid}/bulk-upload",
            files=[
                ("files", ("empty.las", b"")),
                ("files", ("ok.las", valid_las)),
                ("files", ("bad.las", b"TRIGGER_LAS_ERROR")),
            ],
            headers=ADMIN_HEADERS,
        )
        assert r_bulk.status_code == 200
        statuses = {item["filename"]: item["status"] for item in r_bulk.json()["results"]}
        assert statuses["empty.las"] == "skipped"
        assert statuses["ok.las"] == "ok"
        assert statuses["bad.las"] == "error"

        # CSV log upload
        assert (
            client.post("/api/wells/9999999/upload-csv", files={"file": ("a.csv", b"DEPT,GR\n1,2\n")}, headers=ADMIN_HEADERS).status_code
            == 404
        )
        assert (
            client.post(f"/api/wells/{wid}/upload-csv", files={"file": ("empty.csv", b"")}, headers=ADMIN_HEADERS).status_code
            == 400
        )
        assert (
            client.post(f"/api/wells/{wid}/upload-csv", files={"file": ("short.csv", b"DEPT,GR\n")}, headers=ADMIN_HEADERS).status_code
            == 400
        )
        assert (
            client.post(f"/api/wells/{wid}/upload-csv", files={"file": ("nan.csv", b"DEPT,GR\na,b\n")}, headers=ADMIN_HEADERS).status_code
            == 400
        )
        r_csv = client.post(
            f"/api/wells/{wid}/upload-csv",
            files={"file": ("log.csv", b"DEPT,GR,RT\n3000,45,20\n3001,55,25\n")},
            headers=ADMIN_HEADERS,
        )
        assert r_csv.status_code == 200
        assert r_csv.json()["points"] == 2

        # Completion, RFT, Production CSV uploads
        comp_csv = (
            "component_type,depth_top,depth_base,size,description,notes\n"
            "casing,3050,3000,9.625,Surface Casing,swapped bounds\n"
            "invalid_type,3000,3010,7,skip,bad\n"
            "perforation,bad,3020,4,skip,non-numeric\n"
        ).encode("utf-8")
        r_comp = client.post(f"/api/wells/{wid}/completion/upload-csv", files={"file": ("comp.csv", comp_csv)}, headers=ADMIN_HEADERS)
        assert r_comp.status_code == 200 and r_comp.json()["inserted"] == 1

        rft_csv = b"depth,pressure,mobility,fluid_type\n3010,4200,12.5,oil\n3020,bad,1.0,water\n"
        r_rft = client.post(f"/api/wells/{wid}/rft/upload-csv", files={"file": ("rft.csv", rft_csv)}, headers=ADMIN_HEADERS)
        assert r_rft.status_code == 200 and r_rft.json()["inserted"] == 1

        prod_csv = b"date,oil_rate,gas_rate,water_rate\n2026-01-15,500,1200,40\nbad-date,100,200,10\n"
        r_prod = client.post(f"/api/wells/{wid}/production/upload-csv", files={"file": ("prod.csv", prod_csv)}, headers=ADMIN_HEADERS)
        assert r_prod.status_code == 200 and r_prod.json()["inserted"] == 1

        # Tops import CSV
        assert client.post("/api/wells/9999999/tops-import", json={"csv_data": "formation_name,depth\nTop,100\n"}, headers=ADMIN_HEADERS).status_code == 404
        assert client.post(f"/api/wells/{wid}/tops-import", json={}, headers=ADMIN_HEADERS).status_code == 400
        tops_csv = (
            "well_name,uwi,formation_name,depth,top_depth,base_depth,color,lithology\n"
            "OTHER,UWI-WRONG,SkipWell,3010,,,#fff,Sand\n"
            "W5-Upload,UWI-OTHER,SkipUWI,3010,,,#fff,Sand\n"
            "W5-Upload,,MissingName, ,3010,3020,#fff,Sand\n"
            "W5-Upload,,NoNameHere,,,,#fff,Sand\n"
            ",,,3015,,,,Shale\n"
            "W5-Upload,,ValidTop,3020,3020,3040,#00ff00,Sandstone\n"
        )
        r_tops = client.post(f"/api/wells/{wid}/tops-import", json={"csv_data": tops_csv}, headers=ADMIN_HEADERS)
        assert r_tops.status_code == 200
        assert r_tops.json()["imported"] == 1
        assert r_tops.json()["skipped"] >= 4


def test_wells_analytics_endpoints_coverage():
    client = TestClient(app)
    with _temp_well(client, "W5-Analytics") as (_pid, wid):
        assert client.post("/api/wells/9999999/sensitivity", json={}, headers=ADMIN_HEADERS).status_code == 404
        assert client.post(f"/api/wells/{wid}/dip-plot", json={}, headers=ADMIN_HEADERS).status_code == 404

        _upload_synthetic_las(client, wid, include_rxo=True)

        # Dip plot vertical fallback (no DeviationSurvey)
        dip_vert = client.post(f"/api/wells/{wid}/dip-plot", json={}, headers=ADMIN_HEADERS)
        assert dip_vert.status_code == 200
        assert dip_vert.json()["dip_type"] == "borehole_trajectory"

        # Save trajectory and call dip-plot again
        traj = client.post(
            f"/api/wells/{wid}/trajectory",
            json={"md": [0.0, 1000.0, 2000.0], "inc": [0.0, 15.0, 30.0], "azi": [0.0, 45.0, 90.0]},
            headers=ADMIN_HEADERS,
        )
        assert traj.status_code == 200
        dip_dev = client.post(f"/api/wells/{wid}/dip-plot", json={}, headers=ADMIN_HEADERS)
        assert dip_dev.status_code == 200
        assert len(dip_dev.json()["borehole_plunge"]) == 3

        # Sensitivity (simandoux + depth range + custom variation)
        sens = client.post(
            f"/api/wells/{wid}/sensitivity",
            json={
                "iterations": 60,
                "saturation_model": "simandoux",
                "start_depth": 3005.0,
                "stop_depth": 3040.0,
                "rw_variation_pct": 25.0,
                "rsh_variation_pct": 0.0,
            },
            headers=ADMIN_HEADERS,
        )
        assert sens.status_code == 200
        assert sens.json()["iterations"] == 60
        assert "drivers" in sens.json()

        # Tornado + QC Autofix + Electrofacies
        torn = client.post(f"/api/wells/{wid}/tornado", json={"variation_pct": 15}, headers=ADMIN_HEADERS)
        assert torn.status_code == 200
        assert len(torn.json()["tornado"]) == 7

        qc = client.post(f"/api/wells/{wid}/qc-autofix", json={}, headers=ADMIN_HEADERS)
        assert qc.status_code == 200
        assert "grade" in qc.json()

        ef = client.post(f"/api/wells/{wid}/electrofacies", json={"n_clusters": 3}, headers=ADMIN_HEADERS)
        assert ef.status_code == 200
        assert len(ef.json()["summary"]) == 3

        # Probability plot (depth filter + empty filter + missing curve)
        prob = client.post(
            f"/api/wells/{wid}/probability-plot",
            json={"curve": "RT", "n_bins": 10, "start_depth": 3005.0, "stop_depth": 3040.0},
            headers=ADMIN_HEADERS,
        )
        assert prob.status_code == 200 and prob.json()["n"] > 0
        prob_empty = client.post(
            f"/api/wells/{wid}/probability-plot",
            json={"curve": "RT", "start_depth": 9999.0, "stop_depth": 10000.0},
            headers=ADMIN_HEADERS,
        )
        assert prob_empty.status_code == 200 and prob_empty.json()["n"] == 0
        assert (
            client.post(f"/api/wells/{wid}/probability-plot", json={"curve": "NOPE"}, headers=ADMIN_HEADERS).status_code
            == 404
        )

        # Moveable oil (uses RXO, plus invalid rw=0)
        assert (
            client.post(f"/api/wells/{wid}/moveable-oil", json={"rw": 0}, headers=ADMIN_HEADERS).status_code
            == 400
        )
        moi = client.post(f"/api/wells/{wid}/moveable-oil", json={"rw": 0.1, "rmf": 0.5}, headers=ADMIN_HEADERS)
        assert moi.status_code == 200 and moi.json()["stats"]["mean"] is not None

        # Buckles without SW (falls back to Archie via RT) + Hingle log=False and log=True
        buckles = client.post(f"/api/wells/{wid}/buckles", json={}, headers=ADMIN_HEADERS)
        assert buckles.status_code == 200 and buckles.json()["stats"]["mean_bvw"] is not None

        h1 = client.post(f"/api/wells/{wid}/hingle", json={"log": False}, headers=ADMIN_HEADERS)
        assert h1.status_code == 200
        h2 = client.post(f"/api/wells/{wid}/hingle", json={"log": True, "x_curve": "NPHI"}, headers=ADMIN_HEADERS)
        assert h2.status_code == 200


def test_interop_router_errors_and_mocked_flows(monkeypatch):
    client = TestClient(app)
    for var in ("BORELIA_WITSML_URL", "BORELIA_OSDU_URL"):
        monkeypatch.delenv(var, raising=False)

    cfg = client.get("/api/interop/config", headers=ADMIN_HEADERS)
    assert cfg.status_code == 200
    assert cfg.json()["witsml"]["configured"] is False
    assert cfg.json()["osdu"]["configured"] is False

    # Viewer forbidden on admin interop endpoints
    assert client.get("/api/interop/config", headers=VIEWER_HEADERS).status_code == 403
    assert client.post("/api/interop/witsml/test", headers=VIEWER_HEADERS).status_code == 403
    assert client.post("/api/interop/osdu/test", headers=VIEWER_HEADERS).status_code == 403

    # Unconfigured -> 400
    assert client.post("/api/interop/witsml/test", headers=ADMIN_HEADERS).status_code == 400
    assert client.post("/api/interop/osdu/test", headers=ADMIN_HEADERS).status_code == 400

    with _temp_well(client, "W5-Interop") as (pid, wid):
        assert client.post(f"/api/interop/witsml/pull?project_id={pid}&object_type=bad", headers=ADMIN_HEADERS).status_code == 400
        assert client.post(f"/api/interop/witsml/pull?project_id={pid}&well_id=9999999", headers=ADMIN_HEADERS).status_code == 404
        assert client.post(f"/api/interop/witsml/pull?project_id={pid}", headers=ADMIN_HEADERS).status_code == 400
        assert client.post(f"/api/interop/osdu/pull?project_id={pid}", headers=ADMIN_HEADERS).status_code == 400
        assert client.post("/api/interop/osdu/pull-logs?well_id=9999999", headers=ADMIN_HEADERS).status_code == 404
        assert client.post(f"/api/interop/osdu/pull-logs?well_id={wid}&wellbore_id=wb-1", headers=ADMIN_HEADERS).status_code == 400
        assert client.post(f"/api/interop/osdu/push/wells/{wid}", headers=ADMIN_HEADERS).status_code == 400
        assert client.post("/api/interop/osdu/push/wells/9999999", headers=ADMIN_HEADERS).status_code == 404

        # Clear UWI check via missing UWI well
        w_no_uwi = client.post(
            "/api/wells/",
            json={"project_id": pid, "name": "NoUWI"},
            headers=ADMIN_HEADERS,
        ).json()["id"]
        try:
            assert client.post(f"/api/interop/osdu/pull-logs?well_id={w_no_uwi}", headers=ADMIN_HEADERS).status_code == 400
        finally:
            client.delete(f"/api/wells/{w_no_uwi}", headers=ADMIN_HEADERS)

        # Mocked transport paths
        monkeypatch.setenv("BORELIA_WITSML_URL", "https://witsml.example.com/store")
        monkeypatch.setenv("BORELIA_OSDU_URL", "https://osdu.example.com")
        monkeypatch.setattr(interop_mod, "witsml_test", lambda cfg=None: {"status": 200, "ok": True, "response": "<Result>1</Result>"})
        monkeypatch.setattr(
            interop_mod,
            "witsml_query",
            lambda kind, name="", cfg=None: (
                '<wells><well><name>W5-Interop</name><uwi>UWI-X</uwi></well></wells>'
                if kind == "well"
                else '<logs><log><name>L1</name><wellName>W5-Interop</wellName>'
                     '<logCurveInfo><mnemonic>DEPT</mnemonic><unit>M</unit></logCurveInfo>'
                     '<logCurveInfo><mnemonic>GR</mnemonic><unit>GAPI</unit></logCurveInfo>'
                     '<logData><data>100,45\n101,55</data></logData></log></logs>'
            ),
        )
        monkeypatch.setattr(interop_mod, "osdu_test", lambda cfg=None: {"status": 200, "ok": True, "sample": {}})
        monkeypatch.setattr(interop_mod, "osdu_pull_wells", lambda db, p, lim=100, cfg=None: {"status": 200, "created": 1})
        monkeypatch.setattr(interop_mod, "osdu_pull_logs", lambda db, w, ident, lim=100, cfg=None: {"status": 200, "logs": []})
        monkeypatch.setattr(interop_mod, "osdu_push_well", lambda db, w, cfg=None: {"status": 200, "ok": True})

        assert client.get("/api/interop/config", headers=ADMIN_HEADERS).json()["witsml"]["configured"] is True
        assert client.post("/api/interop/witsml/test", headers=ADMIN_HEADERS).json()["ok"] is True
        pull = client.post(f"/api/interop/witsml/pull?project_id={pid}&object_type=both&well_id={wid}", headers=ADMIN_HEADERS)
        assert pull.status_code == 200
        assert len(pull.json()["wells"]) == 1
        assert len(pull.json()["logs"]) == 1
        assert client.post("/api/interop/osdu/test", headers=ADMIN_HEADERS).json()["ok"] is True
        assert client.post(f"/api/interop/osdu/pull?project_id={pid}", headers=ADMIN_HEADERS).json()["status"] == 200
        assert client.post(f"/api/interop/osdu/pull-logs?well_id={wid}&wellbore_id=wb-1", headers=ADMIN_HEADERS).json()["status"] == 200
        assert client.post(f"/api/interop/osdu/push/wells/{wid}", headers=ADMIN_HEADERS).json()["ok"] is True


def test_pg_offline_sql_contains_borelia_trigger_and_fk_indexes():
    import sys

    env = _clean_env()
    env["BORELIA_DATABASE_URL"] = "postgresql+psycopg://borelia:borelia@127.0.0.1:5432/borelia"
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    sql = proc.stdout
    assert "borelia_audit_log_immutable" in sql
    assert "ix_curve_data_log_run_mnemonic" in sql
    assert "ix_wells_project_id" in sql


def test_no_stray_geolog_identifiers_outside_allowlist():
    try:
        proc = subprocess.run(
            ["git", "ls-files"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
    except FileNotFoundError:
        pytest.skip("git executable not found")

    allowlist = {
        "backend/main.py",
        "docs/UPGRADE_1_0.md",
        "CHANGELOG.md",
        "backend/migrations/versions/20261014_1233_4b064cf3e9be_baseline_schema.py",
        "backend/migrations/versions/20261206_1800_b2c3d4e5f6a7_fk_indexes_and_audit_trigger_rename.py",
        "tests/test_hardening_1_0.py",
        "tests/test_wave2_ops_db.py",
        "tests/test_wave5_router_coverage.py",
    }
    pattern = re.compile(r"geolog[a-z0-9_-]*", re.IGNORECASE)
    allowed_words = {"geologica", "geology", "geologic", "geological", "geologist", "geologists"}
    offenders: list[tuple[str, int, str]] = []

    for rel in proc.stdout.splitlines():
        rel_norm = rel.replace("\\", "/")
        if rel_norm in allowlist:
            continue
        p = REPO_ROOT / rel
        if not p.is_file():
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            for match in pattern.finditer(line):
                token = match.group(0).lower()
                if token in allowed_words:
                    continue
                offenders.append((rel_norm, lineno, token))
    assert offenders == [], f"Stray brand references found: {offenders[:20]}"


def test_github_workflows_pin_actions_and_have_timeouts():
    wf_dir = REPO_ROOT / ".github" / "workflows"
    sha_re = re.compile(r"@([0-9a-f]{40})$")
    files = sorted(wf_dir.glob("*.yml"))
    assert len(files) == 8
    for wf_path in files:
        doc = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        assert isinstance(doc, dict), f"Invalid YAML mapping in {wf_path.name}"
        jobs = doc.get("jobs") or {}
        assert jobs, f"No jobs in {wf_path.name}"
        for job_id, job in jobs.items():
            assert "timeout-minutes" in job and int(job["timeout-minutes"]) > 0, (
                f"{wf_path.name}:{job_id} missing timeout-minutes"
            )
            for idx, step in enumerate(job.get("steps") or []):
                uses = step.get("uses")
                if not uses:
                    continue
                if uses.startswith("./"):
                    continue
                assert sha_re.search(uses), f"{wf_path.name}:{job_id}[{idx}] unpinned action: {uses}"
