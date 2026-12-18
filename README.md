# Borelia

**Interpret well logs in the browser.** Borelia gives petrophysicists and subsurface teams a depth-aligned view of well logs, formation tops, and calculated properties. Start with a LAS file, compare gamma ray with resistivity and porosity, then tie the interval to a second well or export it for review.

[Run the demo](#run-the-demo) · [Try a well correlation](#try-a-well-correlation) · [Interpretation guides](#interpretation-guides) · [Deployment](docs/DEPLOYMENT.md)

![Well log viewer with a well list, depth ruler, and parallel curve tracks](screenshot.png)

*The bundled log viewer preview shows the project's earlier GeoLog name.*

## Run the demo

You need Git and Python 3.11 or newer. On macOS or Linux, run:

```bash
git clone https://github.com/rinopatrick/borelia.git
cd borelia
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
BORELIA_ENABLE_DEMO_SEED=true python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Open [Borelia](http://127.0.0.1:8000). On an empty database, the demo creates **Demo Field Study** with two wells and three formation tops per well. You do not need to upload a file or start a separate frontend server. The [interactive API reference](http://127.0.0.1:8000/docs) is served by the same process.

Keep this demo on localhost: development mode trusts role headers. For Docker, prerequisites, and troubleshooting, see the [installation guide](docs/INSTALL.md). For a shared installation, use the [production runbook](docs/DEPLOYMENT.md) instead.

## Try a well correlation

1. In **Demo Field Study**, select **MELANIE-1** and open **Core → Log Viewer**. Scroll to zoom, then hover over a curve to read its value at depth.
2. Open **Petrophysics → QC** to check the curves for missing values and outliers. In **Petrophysics → Petrophysics**, select **Calculate** to see shale volume, effective porosity, and water saturation.
3. Open **Interpretation → Correlation** and compare **MELANIE-1** with **DEMO-02**. The second well is an offset copy of the first, so you can practice matching formation tops without needing a second field file.

For your own data, choose **Upload LAS** in an active well. Borelia reads LAS 2.0 and supports DLIS/LIS import; it does not implement full LAS 3.0 multi-section semantics. See the [data semantics guide](docs/DATA_SEMANTICS.md) before comparing logs with different units or depth references.

## Interpretation guides

| Task | Where to start |
| --- | --- |
| Interpret reservoir properties | [Model inputs](docs/KNOWN_PREREQS.md), [petrophysics workbench](docs/PETROPHYSICS_UI.md), [petrophysical uncertainty](docs/PETRO_UNCERTAINTY.md) |
| Compare log measurements with core or image data | [Core and SCAL](docs/CORE_SCAL.md), [NMR](docs/NMR.md), [borehole images](docs/IMAGE_LOGS.md) |
| Extend the interpretation across wells | [Maps and fences](docs/MAP_FENCES.md), [seismic interpretation](docs/SEISMIC.md), [structural surfaces](docs/STRUCTURE.md) |
| Assess a prospect or compile results | [Volumetrics](docs/VOLUMETRICS.md), [production economics](docs/PRODUCTION_ECONOMICS.md), [report builder](docs/REPORT_BUILDER.md) |

The [physics validation guide](docs/VALIDATION.md) explains which calculations are checked against analytical examples or public fixtures, and what those checks do **not** establish.

## Architecture and operating limits

The [FastAPI backend](backend/main.py) serves the API and the [JavaScript frontend](frontend/), which draws well logs on Canvas. SQLite is the default database; Alembic manages the schema. A local install stores its database in `backend/borelia.db` and its file artifacts in `backend/artifacts/`.

Borelia is a **0.x release candidate for a single team on one host**, not a turnkey multi-tenant service. For a multi-host setup, review [PostgreSQL and shared storage](docs/POSTGRES.md) and the [hardening checklist](docs/PRODUCTION_HARDENING.md). Operators can also consult the [configuration and audit reference](docs/OPERATOR_REFERENCE.md), [project access controls](docs/PROJECT_ACL.md), and [API versioning policy](docs/API_VERSIONING.md).

## Development

From the repository root, with the virtual environment active:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q tests/test_parser.py   # parser and upload API smoke tests
python -m pytest -q tests/                # full Python suite
```

For frontend lint and browser checks, follow [Contributing](CONTRIBUTING.md). See the [changelog](CHANGELOG.md) for release history and the [security policy](SECURITY.md) for reporting vulnerabilities.

[MIT license](LICENSE) · Support development: [Saweria](https://saweria.co/rinopatrick) or [Ko-fi](https://ko-fi.com/rinopatrick)
