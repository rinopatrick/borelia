#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-python}"

# The critical security/ACL/audit/report path is exercised by these targeted suites.
"${PYTHON}" -m coverage erase
"${PYTHON}" -m coverage run --source=backend -m pytest \
  tests/test_rbac_roles.py \
  tests/test_reports_zones.py \
  tests/test_rock_source_report.py \
  tests/test_report_templates.py \
  tests/test_auth_token.py \
  tests/test_project_acl.py \
  tests/test_security_controls.py \
  -q
"${PYTHON}" -m coverage report -m \
  --include='backend/security.py,backend/routers/reports.py,backend/acl.py,backend/audit.py' \
  --fail-under=80
