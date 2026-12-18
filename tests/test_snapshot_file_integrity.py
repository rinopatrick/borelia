"""Unreadable file-backed snapshot storage must not be reset on a write."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import well_state
from backend.main import app

client = TestClient(app)
HEADERS = {"X-User-Role": "interpreter"}
UNAVAILABLE = "Snapshot history is unavailable"


@pytest.fixture
def snapshot_file(make_well, tmp_path, monkeypatch):
    wid = make_well("Snapshot history fixture", {"DEPT": [1000., 1001.]})
    monkeypatch.setenv("BORELIA_STATE_BACKEND", "file")
    monkeypatch.setattr(well_state, "SNAPSHOT_DIR", str(tmp_path))
    return wid, Path(well_state.snapshot_path(wid))


@pytest.mark.parametrize("original", [
    b'[{"snapshot_id":"approved-old","approved":true},',
    b'{"snapshots":[{"snapshot_id":"approved-old","approved":true}]}',
    b'[{"snapshot_id":"approved-old","approved":true},null]',
    b'\xff',
])
def test_unreadable_snapshot_history_is_not_overwritten(snapshot_file, original):
    wid, path = snapshot_file
    path.write_bytes(original)
    base = f"/api/wells/{wid}/snapshots"

    created = client.post(base, json={"label": "New interpretation"}, headers=HEADERS)
    assert created.status_code == 503
    assert UNAVAILABLE in created.json()["detail"]
    assert path.read_bytes() == original

    for url in (base, f"{base}/approved-old", f"{base}/approved-old/diff/new",
                f"/api/wells/{wid}/delivery-bundle"):
        result = client.get(url, headers=HEADERS)
        assert result.status_code == 503
        assert UNAVAILABLE in result.json()["detail"]

    approved = client.post(f"{base}/approved-old/approve", json={}, headers=HEADERS)
    assert approved.status_code == 503
    assert UNAVAILABLE in approved.json()["detail"]
    assert path.read_bytes() == original
    assert not well_state.get_well_lock(wid)["locked"]


@pytest.mark.parametrize("create_empty_file", [False, True])
def test_empty_snapshot_history_can_create_and_append(snapshot_file, create_empty_file):
    wid, path = snapshot_file
    if create_empty_file:
        path.write_bytes(b"[]")
    base = f"/api/wells/{wid}/snapshots"

    listed = client.get(base, headers=HEADERS)
    assert listed.status_code == 200
    assert listed.json() == {"count": 0, "snapshots": []}

    for label in ("Initial interpretation", "Follow-up interpretation"):
        response = client.post(base, json={"label": label}, headers=HEADERS)
        assert response.status_code == 201
    listed = client.get(base, headers=HEADERS)
    assert listed.status_code == 200
    assert [row["label"] for row in listed.json()["snapshots"]] == [
        "Initial interpretation", "Follow-up interpretation",
    ]


def test_snapshot_read_failure_preserves_valid_history(snapshot_file, monkeypatch):
    wid, path = snapshot_file
    original = b'[{"snapshot_id":"prior","approved":true}]'
    path.write_bytes(original)

    def deny_read(*args, **kwargs):
        raise PermissionError("simulated snapshot storage read failure")

    monkeypatch.setattr(well_state, "open", deny_read, raising=False)
    response = client.post(f"/api/wells/{wid}/snapshots", json={}, headers=HEADERS)
    assert response.status_code == 503
    assert UNAVAILABLE in response.json()["detail"]
    assert path.read_bytes() == original
