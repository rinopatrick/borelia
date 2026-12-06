"""Version consistency.

There were two hardcoded "2.0.0" strings (the FastAPI app version and the health
payload) and no git tags at all, so nothing tied a release to the code it
described. backend/version.py is now the single source, and this keeps it in step
with the git tag.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.main import app
import json

from backend.version import __api_version__, __version__

REPO_ROOT = Path(__file__).resolve().parents[1]
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def test_version_is_semver():
    assert SEMVER.match(__version__), f"not a semver string: {__version__!r}"


def test_version_semver_major_is_non_negative():
    """Major version must be a valid non-negative semver integer (0.x or >=1.0)."""
    major = int(__version__.split(".")[0])
    assert major >= 0, f"invalid semver major component in {__version__!r}"


def test_fastapi_app_version_matches_the_module():
    assert app.version == __version__


def test_health_endpoint_reports_the_module_version():
    client = TestClient(app)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["version"] == __version__


def test_version_endpoint_and_header_match_module_version():
    client = TestClient(app)
    resp = client.get("/api/version")
    assert resp.status_code == 200
    body = resp.json()
    assert body["version"] == __version__
    assert resp.headers.get("X-API-Version") == __api_version__


def test_npm_manifests_match_module_version():
    pkg = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    assert pkg["name"] == "borelia-app"
    assert pkg["version"] == __version__

    lock = json.loads((REPO_ROOT / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["name"] == "borelia-app"
    assert lock["version"] == __version__
    assert lock["packages"][""]["version"] == __version__


def test_no_stale_hardcoded_version_strings():
    """Guard against a version literal being reintroduced next to the constant."""
    source = (REPO_ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    # LAS file versions are legitimately "2.0" and unrelated to the app version.
    occurrences = [
        line for line in source.splitlines()
        if "2.0.0" in line and "las_version" not in line
    ]
    assert occurrences == [], (
        f"hardcoded app version string(s) in backend/main.py: {occurrences}"
    )


def test_git_tag_matches_the_module_version():
    """Skip when git is unavailable or the checkout has no tags (shallow clone, tarball)."""
    try:
        proc = subprocess.run(
            ["git", "describe", "--tags", "--exact-match"],
            cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=30,
        )
    except FileNotFoundError:
        pytest.skip("git executable not found")
    if proc.returncode != 0:
        pytest.skip("HEAD is not an exact tag, so there is nothing to compare")

    tag = proc.stdout.strip()
    assert tag == f"v{__version__}", (
        f"HEAD is tagged {tag} but backend/version.py says {__version__}"
    )


def test_changelog_has_an_entry_for_the_current_version():
    changelog = REPO_ROOT / "CHANGELOG.md"
    assert changelog.exists(), "CHANGELOG.md is missing"
    text = changelog.read_text(encoding="utf-8")
    assert "## [Unreleased]" in text, "CHANGELOG.md is missing ## [Unreleased]"
    version_headings = [line.strip() for line in text.splitlines() if line.startswith("## [") and line.strip() != "## [Unreleased]"]
    assert version_headings, "CHANGELOG.md has no versioned sections"
    assert version_headings[0].startswith(f"## [{__version__}]"), (
        f"Top changelog section is {version_headings[0]!r}, expected ## [{__version__}]"
    )
    expected_link = f"[Unreleased]: https://github.com/rinopatrick/borelia/compare/v{__version__}...HEAD"
    assert expected_link in text, f"CHANGELOG.md missing link: {expected_link}"
