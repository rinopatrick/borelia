"""Analytic toy strata, independent of Astero and real-world pick labels."""

import numpy as np
import pytest

from backend.robust_top_picker import robust_step_picks


def _steps():
    dt = np.arange(0, 200.25, 0.25)
    gr = np.piecewise(dt, [dt < 50, (50 <= dt) & (dt < 105), dt >= 105], [30.0, 90.0, 42.0])
    return dt, gr


def test_noisy_steps_localize_up_and_down_and_reject_single_sample_spikes():
    depth, gr = _steps()
    rng = np.random.default_rng(62041)
    gr += rng.normal(0, 1.5, gr.size)
    gr[[80, 250, 600]] += [90, -85, 160]
    result = robust_step_picks(depth, gr, depth_unit="ft")
    assert [p["depth"] for p in result] == pytest.approx([50, 105], abs=0.5)
    assert result[0]["gr_change"] > 0 and result[1]["gr_change"] < 0


def test_same_physical_windows_in_metres_and_descending_runs():
    depth, gr = _steps()
    ft = robust_step_picks(depth, gr, depth_unit="F")
    metre = robust_step_picks(depth[::-1] * 0.3048, gr[::-1], depth_unit="M")
    assert [p["depth"] for p in metre] == pytest.approx([p["depth"] * 0.3048 for p in ft])
    assert [p["score"] for p in metre] == pytest.approx([p["score"] for p in ft])


def test_missing_interval_cannot_be_reported_as_a_contact():
    depth, gr = _steps()
    gr[(depth >= 46) & (depth < 55)] = np.nan
    assert [p["depth"] for p in robust_step_picks(depth, gr, depth_unit="ft")] == pytest.approx(
        [105.0], abs=0.5
    )


def test_linear_gr_drift_is_not_a_sharp_contact():
    depth = np.arange(0, 100, 0.25)
    assert robust_step_picks(depth, 15 + depth, depth_unit="ft") == []


def test_ranked_suppression_prefers_larger_nearby_step():
    depth = np.arange(0, 100, 0.25)
    gr = np.piecewise(depth, [depth < 40, (40 <= depth) & (depth < 49), depth >= 49], [23, 33, 83])
    picks = robust_step_picks(depth, gr, depth_unit="ft")
    assert [p["depth"] for p in picks] == pytest.approx([49.0], abs=0.5)


@pytest.mark.parametrize("bad_unit", ["", "furlong"])
def test_unknown_depth_unit_is_not_silently_assumed(bad_unit):
    depth, gr = _steps()
    with pytest.raises(ValueError, match="depth unit"):
        robust_step_picks(depth, gr, depth_unit=bad_unit)


def test_robust_method_is_opt_in_and_does_not_change_legacy_response(make_well):
    from fastapi.testclient import TestClient
    from backend.main import app

    wid = make_well("synthetic GR picker", {"DEPT": [0.0]})
    depth, gr = _steps()
    las = (
        "~V\nVERS. 2.0 : version\nWRAP. NO : wrapping\n"
        "~W\nSTRT.M 0 : start\nSTOP.M 61 : stop\nSTEP.M 0.0762 : step\n"
        "~C\nDEPT.M : depth\nGR.GAPI : measured gamma ray\n~A\n"
        + "".join(f"{d * 0.3048:.9g} {v}\n" for d, v in zip(depth, gr, strict=True))
    )
    client = TestClient(app, headers={"X-User-Role": "interpreter"})
    response = client.post(f"/api/wells/{wid}/upload-las", files={"file": ("steps.las", las, "text/plain")})
    assert response.is_success, response.text
    params = {"log_run_id": response.json()["log_run_id"], "curve": "GR"}
    path = f"/api/wells/{wid}/auto-pick-tops"

    legacy = client.post(path, json=params)
    assert legacy.is_success, legacy.text
    assert "method" not in legacy.json()
    assert legacy.json()["picks"] and "z_score" in legacy.json()["picks"][0]

    robust = client.post(path, json={**params, "method": "robust_step"})
    assert robust.is_success, robust.text
    output = robust.json()
    assert output["depth_unit"] == "M"
    assert output["window_ft"] == 5.0 and output["min_gap_ft"] == 20.0
    assert [p["depth"] for p in output["picks"]] == pytest.approx([50 * 0.3048, 105 * 0.3048], abs=0.15)
    assert client.post(path, json={**params, "method": "robust_step", "min_snr": 0}).status_code == 400
