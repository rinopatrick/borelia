"""HTTP contract for standalone cross-well projections with synthetic logs only."""

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.main import SessionLocal, app
from backend.models import AuditLog, CorrelationMarker, CorrelationProfile, CurveData, FormationTop, LogRun, WellMember

PATH = "/api/correlation/project-tops-preview"
VIEWER = {"X-User-Role": "viewer"}
client = TestClient(app)


def _shape(x):
    return 70 + 20 * np.exp(-(((x + 1.3) / 0.7) ** 2)) - 18 * np.exp(-(((x - 0.7) / 0.8) ** 2))


def _well(make_well, name, center, unit, offset, factor=1.0, hole=False):
    tvd = np.arange(100, 171, 0.25)
    scale = factor / (0.3048 if unit == "ft" else 1)
    points = offset + (tvd - 90) * scale
    gr = _shape(tvd - center)
    if hole:
        gr[tvd == 151] = -999.25
    wid = make_well(name, {"DEPT": points, "GR": gr})
    with SessionLocal() as session:
        lr = session.query(LogRun).filter_by(well_id=wid).one()
        for row in session.query(CurveData).filter_by(log_run_id=lr.id):
            row.unit = unit.upper() if row.mnemonic == "DEPT" else "gAPI"
        lr_id = lr.id
        session.commit()
    return {
        "well_id": wid,
        "log_run_id": lr_id,
        "survey": {
            "survey_id": name + ":v1",
            "vertical_datum_id": "SYNTHETIC:MSL:v1",
            "md_unit": unit,
            "md_registration_verified": True,
            "stations": [[offset, 90], [offset + 100 * scale, 190]],
        },
    }


def _payload(source, target):
    return {
        "source": source,
        "target": target,
        "source_tops": [{"marker_id": "source-1", "source_md": 39}],
        "target_search_tvdss_m": [115, 155],
    }


def _write_counts():
    with SessionLocal() as session:
        return tuple(session.query(model).count() for model in (FormationTop, CorrelationMarker, CorrelationProfile, AuditLog))


def test_real_viewer_handler_projects_to_native_target_md_without_saving(make_well):
    source = _well(make_well, "Projection Source", 125, "m", 4)
    target = _well(make_well, "Projection Target", 133, "ft", 20, factor=1.1)
    with SessionLocal() as session:
        # Keep the target unlabelled; only caller-supplied source markers are used.
        assert session.query(FormationTop).filter_by(well_id=target["well_id"]).count() == 0
    before = _write_counts()
    res = client.post(PATH, headers=VIEWER, json=_payload(source, target))
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["preview_only"] and body["survey_provenance"] == "caller_supplied"
    assert body["target_log_run_id"] == target["log_run_id"]
    preview = body["projection"]
    assert preview["status"] == "preview" and preview["method"] == "gr_shape_tvdss_v1"
    [candidate] = preview["markers"]
    assert candidate["status"] == "candidate" and candidate["target_md_unit"] == "ft"
    assert candidate["target_tvdss_m"] == pytest.approx(133)
    assert candidate["target_md"] == pytest.approx(20 + 43 * 1.1 / 0.3048)
    assert "formation_name" not in candidate and _write_counts() == before


def test_missing_survey_and_missing_las_sample_have_explicit_abstentions(make_well):
    source = _well(make_well, "Projection Source", 125, "m", 4)
    target = _well(make_well, "Projection Target", 133, "ft", 20, hole=True)
    res = client.post(PATH, headers=VIEWER, json=_payload(source, target))
    assert res.status_code == 200, res.text
    assert res.json()["projection"]["reason"] == "target_coverage_gap"
    assert res.json()["projection"]["markers"][0]["target_md"] is None
    target.pop("survey")
    res = client.post(PATH, headers=VIEWER, json=_payload(source, target))
    assert res.status_code == 200, res.text
    assert res.json()["projection"]["reason"] == "missing_or_invalid_trajectory"


def test_payload_requires_registration_and_rejects_extra_target_picks(make_well):
    source = _well(make_well, "Projection Source", 125, "m", 4)
    target = _well(make_well, "Projection Target", 133, "ft", 20)
    target["survey"].pop("md_registration_verified")
    res = client.post(PATH, headers=VIEWER, json=_payload(source, target))
    assert res.status_code == 422
    target["survey"]["md_registration_verified"] = True
    target["picks"] = []
    res = client.post(PATH, headers=VIEWER, json=_payload(source, target))
    assert res.status_code == 422


def test_preview_resolves_both_run_ids_under_the_selected_wells(make_well):
    source = _well(make_well, "Projection Source", 125, "m", 4)
    target = _well(make_well, "Projection Target", 133, "ft", 20)
    target["log_run_id"] = source["log_run_id"]
    res = client.post(PATH, headers=VIEWER, json=_payload(source, target))
    assert res.status_code == 404 and res.json()["detail"] == "Log run not found"


def test_target_membership_remains_required_in_preview(make_well):
    source = _well(make_well, "Projection Source", 125, "m", 4)
    target = _well(make_well, "Projection Target", 133, "ft", 20)
    with SessionLocal() as session:
        session.add(WellMember(well_id=target["well_id"], subject="fixture-member", role="viewer"))
        session.commit()
    res = client.post(PATH, headers=VIEWER, json=_payload(source, target))
    assert res.status_code == 403
    assert res.json()["detail"] == "well membership required"


def test_viewer_access_does_not_change_legacy_post_policy(make_well):
    source = _well(make_well, "Projection Source", 125, "m", 4)
    target = _well(make_well, "Projection Target", 133, "ft", 20)
    res = client.post(
        "/api/correlation/auto-correlate",
        headers=VIEWER,
        json={"well_a_id": source["well_id"], "well_b_id": target["well_id"]},
    )
    assert res.status_code == 403
