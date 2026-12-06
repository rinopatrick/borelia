#!/usr/bin/env python3
"""RBAC runtime gate: verify role enforcement and authorized compute reads."""

from __future__ import annotations

import argparse
import json
import os
import sys

import requests


def _headers(role: str, token: str | None = None) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    else:
        headers["X-User-Role"] = role
    return headers


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Borelia RBAC enforcement against a live API.")
    parser.add_argument(
        "--base-url",
        default=os.getenv("BORELIA_BASE_URL") or os.getenv("BASE_URL") or "http://127.0.0.1:8000",
    )
    parser.add_argument("--token", default=os.getenv("BORELIA_AUTH_TOKEN"))
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    token = args.token

    failures: list[tuple[str, int | str, str]] = []
    checked = 0

    try:
        wells_resp = requests.get(
            f"{base}/api/wells/",
            headers=_headers("admin", token),
            timeout=30,
        )
        if wells_resp.status_code != 200:
            failures.append(("GET /api/wells/ (admin)", wells_resp.status_code, wells_resp.text[:160]))
            print(json.dumps({"checked": 1, "failed": len(failures), "failures": failures}, indent=2))
            return 1
        wells = wells_resp.json()
        if not isinstance(wells, list) or not wells:
            failures.append(("GET /api/wells/", wells_resp.status_code, "No wells found in seeded database"))
            print(json.dumps({"checked": 1, "failed": len(failures), "failures": failures}, indent=2))
            return 1
        wid = wells[0]["id"]
    except requests.RequestException as exc:
        print(json.dumps({"checked": 0, "failed": 1, "error": str(exc)}, indent=2))
        return 1

    checks = [
        ("GET", "/api/wells/", "viewer", None, None, {200}),
        ("POST", f"/api/wells/{wid}/compute-sw", "viewer", None, {"rw": 0.1, "a": 1, "m": 2, "n": 2}, {401, 403}),
        ("POST", f"/api/wells/{wid}/multimineral", "viewer", None, {}, {401, 403}),
        ("POST", f"/api/wells/{wid}/permeability-multi", "viewer", None, {"rw": 0.1}, {401, 403}),
        ("POST", f"/api/wells/{wid}/vcl-enhanced", "viewer", None, {}, {401, 403}),
        ("POST", f"/api/wells/{wid}/dual-water", "viewer", None, {"rw": 0.1}, {401, 403}),
        ("GET", "/api/users/", "interpreter", None, None, {401, 403}),
        ("GET", "/api/ops/security-evidence-status", "interpreter", None, None, {401, 403}),
        ("POST", f"/api/wells/{wid}/compute-sw", "interpreter", None, {"rw": 0.1, "a": 1, "m": 2, "n": 2}, {200}),
    ]

    for method, path, role, role_token, body, expected_codes in checks:
        checked += 1
        eff_token = role_token if role_token is not None else (token if role == "admin" else None)
        try:
            resp = requests.request(
                method,
                base + path,
                headers=_headers(role, eff_token),
                json=body,
                timeout=30,
            )
            if resp.status_code not in expected_codes:
                failures.append((f"{method} {path} [{role}]", resp.status_code, resp.text[:160]))
        except requests.RequestException as exc:
            failures.append((f"{method} {path} [{role}]", "exception", str(exc)[:160]))

    summary = {"base_url": base, "well_id": wid, "checked": checked, "failed": len(failures)}
    if failures:
        summary["failures"] = failures
    print(json.dumps(summary, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
