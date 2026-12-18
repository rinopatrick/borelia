# Physics validation

Run:

```bash
python scripts/validate_physics.py
```

The script has no API or database dependency. It checks:

| Check | Expected |
|---|---|
| IBM float | `0x41100000` = 1.0, `0xC1100000` = -1.0 |
| Constant depth | 2000 ms at 2500 m/s = 2500 m |
| Layer depth | 1500 ms through 2000/3000 m/s layers = 1750 m |
| GRV base | 50 m column over 4 × 25 × 25 m cells = 125,000 m³ |
| Fault geometry | 8 ms TWT throw at 2500 m/s = 10 m; 10 m/25 m = 21.801° |
| Shaly sand | Clean-sand Simandoux and Indonesian equal Archie |
| Field LAS | TWT integral matches DT-depth integration on Hawkins and KGS fixtures |
| GRV contract | Trace labels never scale area; `[0, 25]` m and `[100, 101]` labels both give 625 m² cells |
| Kriging | Exact at sample nodes with zero nugget; all three variogram models |
| Kirchhoff | Per-voxel fold; aperture-cut and dead traces carry zero fold |
| Wedge tuning | Narrowband recovers λ/4 exactly; Ricker 30 Hz pinned at 19 m |
| Wavelet recovery | Blind extraction on Hawkins/KGS within 25% of true freq |
| Wedge misfit | Blind round-trip 0.93 vs 0.99 true-wavelet control |

The field checks validate units, TWT integration and finite synthetic traces.
They are **not** a substitute for checkshot-calibrated field ties or reserves
audit. The fixtures are public LAS files; no confidential field data is stored.

The same checks are in `tests/test_physics_benchmarks.py`, so CI runs them.

## Offline ingest → QC → reference VSH benchmark

Install the development requirements, then run:

```bash
python scripts/benchmark_volve_vsh.py > volve-vsh-report.json
```

The harness checks the SHA-256 of both existing [Volve F-1 fixtures](../test_data/volve_f1/NOTICE.md).
It projects measured depth and gamma ray from the input CSV into a two-curve
LAS, then uses Borelia's actual upload, Advanced QC and Vclay endpoints
in-process against a disposable SQLite database. It does not start a server,
download data, or use a configured database. The comparison joins exact
measured depths in metres, without interpolation, and reports coverage,
missing or unmatched rows, MAE, RMSE, signed bias and worst absolute error.
The command exits non-zero if sample/QC completeness or the calibrated
MAE check fails.

| IGR configuration | Reference rows scored | MAE (percentage points) | Worst error (percentage points) |
|---|---:|---:|---:|
| API defaults: GR endpoints 20 / 120 | 200 / 200 | 1.5049 | 3.9800 |
| Endpoints 15 / 135 calibrated against this interval | 200 / 200 | 0.00315 | 0.0100 |

The reference is a professional interpretation, not an independent lab
measurement. The calibrated endpoints were derived from this same interval,
so this is an end-to-end agreement check on one well interval, not a blind
validation or evidence of equivalence with another interpretation package.
PHIF, SW, permeability, and other wells are outside this benchmark.

Data: [Equinor Volve data sharing](https://www.equinor.com/energy/volve-data-sharing),
credited to Equinor, ExxonMobil Exploration & Production Norway AS, and
Bayerngas Norge AS under the [Volve licence terms](https://cdn.equinor.com/files/h61q9gi9/global/de6532f6134b9a953f6c41bac47a0c055a3712d3.pdf).
The committed fixture and its existing notices are unchanged.
