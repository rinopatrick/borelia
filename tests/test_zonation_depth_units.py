"""Regression tests for mixing native log depths with field-unit thicknesses."""

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.main import SessionLocal, app
from backend.models import CurveData, LogRun

client = TestClient(app)
HEADERS = {"X-User-Role": "interpreter"}


@pytest.mark.parametrize(("unit", "scale"), [("M", 1.0), ("FT", 1.0 / 0.3048)])
@pytest.mark.parametrize("descending", [False, True])
def test_auto_zone_uses_feet_for_thickness_and_gap_not_native_bounds(make_well, unit, scale, descending):
    # Two 2-metre intervals separated by a non-pay station; a 3-foot gap
    # threshold cannot bridge the physical 2 m from one pay sample to the next.
    depth = np.arange(1000.0, 1007.0) * scale
    if descending:
        depth = depth[::-1]
    wid = make_well("UNIT-ZONE", {
        "DEPT": depth, "VSH": [.1, .1, .1, .9, .1, .1, .1],
        "PHIE": [.2] * 7, "SW": [.3] * 7,
    })
    with SessionLocal() as db:
        depth_curve = db.query(CurveData).join(LogRun).filter(LogRun.well_id == wid, CurveData.mnemonic == "DEPT").one()
        depth_curve.unit = unit
        db.commit()
    response = client.post(f"/api/wells/{wid}/auto-zone", json={"gap_merge_ft": 3}, headers=HEADERS)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["depth_unit"] == unit.lower()
    assert len(data["zones"]) == 2
    assert data["zones"][0]["top_depth"] == pytest.approx(depth[0])
    assert data["zones"][0]["bottom_depth"] == pytest.approx(depth[2])
    assert data["summary"]["total_gross_ft"] == pytest.approx(4.0 / 0.3048)
    assert data["summary"]["total_net_pay_ft"] == pytest.approx(4.0 / 0.3048)


def test_auto_zone_does_not_label_unknown_axis_as_feet(make_well):
    wid = make_well("UNKNOWN-AXIS", {"DEPT": [1., 2.], "GR": [20., 30.]})
    with SessionLocal() as db:
        depth_curve = db.query(CurveData).join(LogRun).filter(LogRun.well_id == wid, CurveData.mnemonic == "DEPT").one()
        depth_curve.unit = "ms"
        db.commit()
    response = client.post(f"/api/wells/{wid}/auto-zone", json={}, headers=HEADERS)
    assert response.status_code == 400
    assert "thickness in feet" in response.json()["detail"]
