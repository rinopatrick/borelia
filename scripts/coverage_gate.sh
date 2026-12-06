#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-python}"

"${PYTHON}" -m coverage erase
"${PYTHON}" -m coverage run --source=backend -m pytest tests/ -q
"${PYTHON}" -m coverage report --fail-under=78

# Critical security, ACL, audit & governance paths
"${PYTHON}" -m coverage report \
  --include='backend/security.py,backend/routers/reports.py' \
  --fail-under=80
"${PYTHON}" -m coverage report \
  --include='backend/security.py,backend/routers/reports.py,backend/routers/correlation.py,backend/routers/zonation.py' \
  --fail-under=80

# Physics & quantitative kernels ship with pinned regression tests
"${PYTHON}" -m coverage report \
  --include='backend/cell_maps.py,backend/allocation.py,backend/anomaly.py,backend/petro_calibration.py,backend/core_validation.py,backend/wedge.py,backend/wavelet.py' \
  --fail-under=80

# Core well CRUD router floor (raised after Wave 5 router coverage hardening)
"${PYTHON}" -m coverage report \
  --include='backend/routers/wells.py' \
  --fail-under=72

# Domain router regression floors (combined and per-module)
"${PYTHON}" -m coverage report \
  --include='backend/routers/wells_uploads.py,backend/routers/templates.py,backend/routers/units.py,backend/routers/wells_analytics.py,backend/routers/interop.py,backend/routers/wells_compute.py' \
  --fail-under=80
"${PYTHON}" -m coverage report --include='backend/routers/wells_uploads.py' --fail-under=85
"${PYTHON}" -m coverage report --include='backend/routers/templates.py' --fail-under=85
"${PYTHON}" -m coverage report --include='backend/routers/units.py' --fail-under=80
"${PYTHON}" -m coverage report --include='backend/routers/wells_analytics.py' --fail-under=85
"${PYTHON}" -m coverage report --include='backend/routers/interop.py' --fail-under=75
"${PYTHON}" -m coverage report --include='backend/routers/wells_compute.py' --fail-under=75
