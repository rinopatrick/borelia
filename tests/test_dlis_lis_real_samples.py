"""Real DLIS / LIS parser verification against committed fixtures.

Committed real binary samples live in ``test_data/dlisio/``. Optional
``BORELIA_DLIS_SAMPLE`` and ``BORELIA_LIS_SAMPLE`` environment variables allow
validating additional operator files alongside the committed fixtures.
"""
from __future__ import annotations

import os
import pathlib

import numpy as np

from backend.dlis_lis_parser import dlis_mod, lis_mod, parse_dlis_content, parse_lis_content

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "test_data" / "dlisio"
COMMITTED_DLIS = FIXTURE_DIR / "206_05a-_3_DWL_DWL_WIRE_258276498.DLIS"
COMMITTED_LIS = FIXTURE_DIR / "MUD_LOG_1.LIS"


def _assert_valid_parsed_runs(parsed, expected_format: str, *, require_monotonic: bool = False) -> None:
    assert parsed.source_format == expected_format
    assert parsed.warnings == [], f"Unexpected parser warnings: {parsed.warnings}"
    assert parsed.runs, f"Expected at least one parsed {expected_format} run"
    has_nonempty_finite_curve = False
    for run in parsed.runs:
        depth = np.asarray(run.depth, dtype=np.float64)
        assert depth.size >= 2, f"Run {run.run_name} depth has fewer than 2 points"
        assert np.all(np.isfinite(depth)), f"Run {run.run_name} contains non-finite depths"
        assert float(np.ptp(depth)) > 0, f"Run {run.run_name} depth has zero span"
        if require_monotonic:
            diffs = np.diff(depth)
            assert bool(np.all(diffs > 0)) or bool(np.all(diffs < 0)), (
                f"Run {run.run_name} depths are not strictly monotonic"
            )
        assert len(run.curves) > 0, f"Run {run.run_name} has no curves"
        assert len(run.curves) == len(run.data), f"Run {run.run_name} curve/data count mismatch"
        for curve in run.curves:
            arr = run.data.get(curve.mnemonic)
            if arr is not None and np.any(np.isfinite(arr)):
                has_nonempty_finite_curve = True
                break
    assert has_nonempty_finite_curve, f"No curve with finite values in {expected_format} runs"


def test_real_dlis_file_uses_dlisio():
    assert dlis_mod is not None, "dlisio.dlis must be installed"
    assert COMMITTED_DLIS.is_file(), f"Committed DLIS fixture missing: {COMMITTED_DLIS}"
    parsed = parse_dlis_content(COMMITTED_DLIS.read_bytes(), COMMITTED_DLIS.name)
    _assert_valid_parsed_runs(parsed, "DLIS", require_monotonic=False)

    override = os.getenv("BORELIA_DLIS_SAMPLE")
    if override:
        override_path = pathlib.Path(override)
        if override_path.resolve() != COMMITTED_DLIS.resolve():
            assert override_path.is_file(), f"Override DLIS sample missing: {override_path}"
            override_parsed = parse_dlis_content(override_path.read_bytes(), override_path.name)
            _assert_valid_parsed_runs(override_parsed, "DLIS", require_monotonic=False)


def test_real_lis_file_uses_dlisio():
    assert lis_mod is not None, "dlisio.lis must be installed"
    assert COMMITTED_LIS.is_file(), f"Committed LIS fixture missing: {COMMITTED_LIS}"
    parsed = parse_lis_content(COMMITTED_LIS.read_bytes(), COMMITTED_LIS.name)
    _assert_valid_parsed_runs(parsed, "LIS", require_monotonic=True)

    override = os.getenv("BORELIA_LIS_SAMPLE")
    if override:
        override_path = pathlib.Path(override)
        if override_path.resolve() != COMMITTED_LIS.resolve():
            assert override_path.is_file(), f"Override LIS sample missing: {override_path}"
            override_parsed = parse_lis_content(override_path.read_bytes(), override_path.name)
            _assert_valid_parsed_runs(override_parsed, "LIS", require_monotonic=True)
