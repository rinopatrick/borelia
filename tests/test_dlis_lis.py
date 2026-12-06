"""Tests for DLIS and LIS parsers (strict dlisio error handling and wrappers)."""

from __future__ import annotations

import numpy as np
import pytest

from backend.dlis_lis_parser import (
    _canon,
    _choose_depth_key,
    _derive_step,
    parse_dlis_content,
    parse_lis_content,
)


def test_canon_alias_mapping():
    assert _canon("DEPTH") == "DEPT"
    assert _canon("ILD") == "RILD"
    assert _canon("UNKNOWN_MNEM") == "UNKNOWN_MNEM"


def test_choose_depth_key():
    assert _choose_depth_key(["GR", "DEPTH", "RHOB"]) == "DEPTH"
    assert _choose_depth_key(["GR", "DEPT", "RHOB"]) == "DEPT"
    assert _choose_depth_key(["GR", "MD", "RHOB"]) == "MD"
    assert _choose_depth_key(["GR", "CALI"]) == "GR"
    assert _choose_depth_key([]) == "DEPT"


def test_derive_step():
    depth = np.array([100.0, 100.5, 101.0, 101.5])
    assert _derive_step(depth) == 0.5
    assert _derive_step(np.array([100.0])) == 0.0
    assert _derive_step(np.array([])) == 0.0


def test_invalid_dlis_and_lis_raise_value_error():
    """Corrupt or heuristic-ASCII bytes must raise ValueError, never fabricate curves."""
    bogus = ("SOME_BINARY_HEADER " + " ".join(str(i) for i in range(60))).encode("latin1")
    with pytest.raises(ValueError, match="Failed to parse DLIS"):
        parse_dlis_content(bogus, "invalid.dlis")
    with pytest.raises(ValueError, match="Failed to parse LIS"):
        parse_lis_content(bogus, "invalid.lis")


def test_missing_dlisio_raises_runtime_error(monkeypatch):
    import backend.dlis_lis_parser as parser

    monkeypatch.setattr(parser, "dlis_mod", None)
    monkeypatch.setattr(parser, "lis_mod", None)
    with pytest.raises(RuntimeError, match="dlisio is not installed"):
        parse_dlis_content(b"abc", "missing.dlis")
    with pytest.raises(RuntimeError, match="dlisio is not installed"):
        parse_lis_content(b"abc", "missing.lis")

def test_lis_dlisio_wrapper_calls_methods(monkeypatch):
    """LIS header/data_format_specs are methods in dlisio 1.x, not properties."""
    import backend.dlis_lis_parser as parser

    class Meta:
        def __init__(self, mnemonic, units):
            self.mnemonic = mnemonic
            self.units = units

    class Header:
        file_name = "REAL.LIS"
        well_name = ""
        well_id = ""

    class Logical:
        def header(self):
            return Header()

        def data_format_specs(self):
            return [object()]

    class Physical:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            return iter([Logical()])

    class FakeLis:
        @staticmethod
        def load(path):
            return Physical()

        @staticmethod
        def curves(logical, spec, strict=False):
            return np.array(
                [(100.0, 50.0), (100.5, 51.0)],
                dtype=[("DEPT", "f4"), ("GR", "f4")],
            )

        @staticmethod
        def curves_metadata(spec, strict=False):
            return {"DEPT": Meta("DEPT", "M"), "GR": Meta("GR", "GAPI")}

    monkeypatch.setattr(parser, "lis_mod", FakeLis)
    parsed = parser._parse_lis_dlisio(b"fake", "real.lis")

    assert parsed.well_name == "REAL.LIS"
    assert len(parsed.runs) == 1
    run = parsed.runs[0]
    assert run.depth_key == "DEPT"
    assert run.curves[0].mnemonic == "DEPT"
    assert run.curves[0].unit == "M"
    assert np.allclose(run.depth, [100.0, 100.5])
    assert np.allclose(run.data["GR"], [50.0, 51.0])
