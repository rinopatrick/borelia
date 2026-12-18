"""One-time comparison using the published Astero harness and preregistered Fensfjord settings."""

import argparse
import hashlib
import json
import os
import runpy
import sys
import tempfile
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("local_las", type=Path, help="local pinned Astero LAS; never downloaded")
parser.add_argument("--baseline-report", type=Path, help="optional original Astero JSON to verify exact legacy replay")
args = parser.parse_args()

PROTOTYPE = Path(__file__).resolve().parents[1]
ASTERO_SCRIPT = PROTOTYPE / "scripts/benchmark_astero_tops.py"
HASHES = {
    PROTOTYPE / "backend/robust_top_picker.py": "0b06947c04fae986f8e900b14c07d00800ad77ea037923ffa097a36e012e220f",
    PROTOTYPE / "backend/routers/wells_compute.py": "eebee130c24ab8cbabb295ab35df472249790734e83cacb4f62cd7871d9ccfeb",
    PROTOTYPE / "scripts/check_robust_tops_development.py": "f0a5b9c393eff8d46c9fa86b1d521ff7a2af1a41226478dbf4f33b08240fe3ba",
    ASTERO_SCRIPT: "79e1bf65b16b8c37deac956a2b6424218681e80568d32499a6fde74b71452f4c",
}
for f, expected in HASHES.items():
    if hashlib.sha256(f.read_bytes()).hexdigest() != expected:
        raise SystemExit(f"Freeze hash mismatch for {f.name}")

protocol = runpy.run_path(str(ASTERO_SCRIPT))
dev = runpy.run_path(str(PROTOTYPE / "scripts/check_robust_tops_development.py"))
settings = dev["SETTINGS"]["robust_step"]
if (settings != {"method": "robust_step", "window_ft": 5.0, "min_gap_ft": 20.0, "min_snr": 3.0}
        or (protocol["WINDOW_M"], protocol["TOLERANCE_M"], protocol["THRESHOLD"], protocol["MIN_GAP_M"])
        != ((2925.0, 3268.0), 1.5, 1.5, 6.096)):
    raise ValueError("Settings differ from the frozen protocol")
with args.local_las.open("rb") as source_file:
    raw = source_file.read(6_000_001)
if len(raw) > 6_000_000 or hashlib.sha256(raw).hexdigest() != protocol["SOURCE_SHA256"]:
    raise ValueError("Expected the exact pinned Astero LAS")
source = raw.decode("utf-8-sig")
gr_rows = protocol["project_columns"](source, [("DEPT", "M"), ("GR", "GAPI")])


class Capture:
    def __init__(self, client):
        self.client = client

    def post(self, path, **kwargs):
        if path.endswith("/auto-pick-tops"):
            self.pick_path = path
            self.log_run = kwargs["json"]["log_run_id"]
            if kwargs["json"] != {
                "log_run_id": self.log_run, "curve": "GR", "threshold": 1.5, "min_gap": 6.096,
            }:
                raise ValueError("Legacy comparison settings changed")
        return self.client.post(path, **kwargs)

    def get(self, path):
        return self.client.get(path)


sys.path.insert(0, str(PROTOTYPE))
with tempfile.TemporaryDirectory(prefix="borelia-astero-frozen-") as tmp:
    for key in list(os.environ):
        if key.startswith(("BORELIA_", "AUTH_", "OTEL_")):
            del os.environ[key]
    os.environ.update({
        "BORELIA_DB_PATH": str(Path(tmp) / "eval.db"),
        "BORELIA_ARTIFACT_DIR": str(Path(tmp) / "artifacts"),
        "BORELIA_ENV": "test", "AUTH_MODE": "header",
    })
    from fastapi.testclient import TestClient
    from backend.database import engine
    from backend.main import app

    try:
        with TestClient(app, headers={"X-User-Role": "admin"}) as client:
            capture = Capture(client)
            qc, legacy = protocol["predict"](capture, gr_rows)
            received = protocol["checked"](client.post(capture.pick_path, json={
                "log_run_id": capture.log_run, "curve": "GR", **settings,
            }), "experimental frozen picker")
            if received["depth_unit"] != "M":
                raise ValueError("Expected raw metre depths")
            robust = [x["depth"] for x in received["picks"]]
    finally:
        engine.dispose()

# Reference-derived checks are deliberately deferred until both methods have predicted.
baseline_replay = None
if args.baseline_report:
    original = json.loads(args.baseline_report.read_text(encoding="utf-8"))
    baseline_replay = qc == original["import_qc"] and legacy == original["picks_m_md"]
    if not baseline_replay:
        raise ValueError("Legacy replay differs from its archived benchmark")
datum = protocol["datum_residuals"](
    protocol["project_columns"](source, [("DEPT", "M"), ("Z_LOC", None)]), protocol["DATUM_ANCHORS"]
)
if any(abs(row["difference_m"]) > 0.03 for row in datum):
    raise ValueError("Astero datum tie failed")


def summary(picks):
    score = protocol["score_boundaries"](picks, protocol["REFERENCE"])
    return {k: score[k] for k in (
        "predictions", "reference_boundaries", "matches", "precision_vs_published_subset",
        "recall", "f1_vs_published_subset", "matched_mae_m",
    )}


print(json.dumps({
    "scope": "single external Astero well; frozen Fensfjord-developed method, no parameter feedback",
    "window_m_md_rkb": protocol["WINDOW_M"], "tolerance_m": protocol["TOLERANCE_M"],
    "legacy_settings": dev["SETTINGS"]["legacy_gradient"], "robust_settings": settings,
    "input_hashes": {f.name: value for f, value in HASHES.items()},
    "las_sha256": protocol["SOURCE_SHA256"],
    "baseline_replay_identical": baseline_replay, "import_qc": qc,
    "max_datum_anchor_difference_m": max(abs(row["difference_m"]) for row in datum),
    "legacy": summary(legacy), "robust": summary(robust),
    "interpretation": "Anonymous candidates only; unconfirmed picks are not necessarily false geology.",
}, indent=2, allow_nan=False))
