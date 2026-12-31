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

## Opt-in external-well top localization: Astero 35/11-13

Download the exact [organizer's Astero LAS from the pinned FORCE Git revision](https://github.com/bolgebrygg/Force-2020-Machine-Learning-competition/blob/c8d01ee92c1c8e1ecba36f96cca6ea7b689338a1/lithology_competition/data/las_files_Lithostrat_data/35_11-13.las)
to a local directory outside this repository. Keep the data subject to its
source terms; neither the LAS nor report scans are vendored. After installing
development requirements:

```bash
python scripts/benchmark_astero_tops.py /path/to/35_11-13.las > astero-top-report.json
```

The script checks its SHA-256 and reconstructs an anonymous LAS with only
measured depth and measured GR. It uses the published wireline interval
**2925–3268 m MD RKB**, the existing API’s **1.5** threshold, and its default
**20 ft** minimum spacing converted to **6.096 m** on the uploaded raw axis.
The method flags GR changes; it does not identify formation names.

Only after picking, the script checks the original LAS vertical-coordinate
curve against three local MD/RKB-to-TVD/MSL anchors in the
[Hydro completion report, pp. 43–44](https://factpages.sodir.no/pbl/wellbore_documents/5063_35_11_13_COMPLETION_REPORT.pdf#page=43).
The [completion log](https://factpages.sodir.no/pbl/wellbore_documents/5063_35_11_13_COMPLETION_LOG.pdf#page=1)
documents the wireline registration and 25 m RKB elevation. This is a local
numeric tie, not a datum declared in the LAS header. The externally published
[reference tops](https://factpages.sodir.no/en/wellbore/PageView/With/WellLogs/5063)
are then scored one-to-one within **±1.5 m**: maximize the number of matches,
then minimize summed absolute offsets. Neither the official tops nor the
original lithology, confidence or coordinate curves are sent to the picker.

Observed with this fixed protocol: **2,257 GR samples accepted, none missing;
48 anonymous picks; 0/3 reference tops matched** (3013, 3096 and 3206 m MD).
The closest picks were 1.7, 2.4 and 3.3 m away respectively. The three datum
anchors agreed within 0.020 m. Error for matched picks is undefined because
none matched. The unconfirmed picks may include valid log breaks not named
in the published reference. This is a result for one selected well with no
refitting, not a claim about other wells or commercial-tool equivalence.

## Experimental GR step picks: Fensfjord development comparison

The `auto-pick-tops` endpoint retains its legacy default. The opt-in
`method: "robust_step"` uses adjacent physical GR windows, penalizes their
median contrast by within-window variability, rejects poorly sampled/gapped
windows, and ranks the strongest separated candidates first. The imported
depth unit must be explicit (feet or metres); `window_ft` and `min_gap_ft`
are always physical feet, and returned depths stay in the imported unit.
`score` is a heuristic signal-to-noise ratio, not a probability or a formation
identification. It is not the legacy derivative response's `z_score`.

Use the exact local Fensfjord LAS from the [pinned FORCE organizer revision](https://github.com/bolgebrygg/Force-2020-Machine-Learning-competition/blob/c8d01ee92c1c8e1ecba36f96cca6ea7b689338a1/lithology_competition/data/las_files_Lithostrat_data/35_11-10.las),
subject to source terms. It is not vendored or fetched by the script:

```bash
python scripts/check_robust_tops_development.py /path/to/35_11-10.las
```

Fixed development setup: Fensfjord 35/11-10, 2640–2840 m MD RKB;
six [published formation markers](https://factpages.sodir.no/en/wellbore/pageview/exploration/with/pressureplots/3042)
scored one-to-one within ±1.5 m. Before comparing to the markers, the
original LAS coordinate is checked against the local Hydro pressure
worksheet datum, but coordinates and reference labels are kept out of all
prediction requests. Robust settings were a 5 ft window on each side,
20 ft spacing and minimum score 3; legacy used its threshold 1.5 and the
same spacing converted to 6.096 raw metres. All 1,315 GR samples were valid.

| Method | Candidates | Published markers matched | MAE on each method's matches |
|---|---:|---:|---:|
| Legacy gradient | 24 | 4 / 6 | 0.800 m |
| Robust step | 13 | 4 / 6 | 0.384 m |

This is a development result, not independent evidence of broader
performance. The matched subsets may differ; a published subset is not an
exhaustive inventory of geological breaks. Astero was not used to choose,
test, or adjust this prototype and its frozen benchmark is unchanged.

### Frozen external-well check on Astero

After freezing the Fensfjord-developed prototype, the same opt-in Astero
file, GR-only input, window, published markers and ±1.5 m one-to-one scorer
from the original benchmark were reused. No parameters were changed in
response to Astero. The archived legacy prediction list replayed exactly.
All 2,257 samples were retained without missing GR and the largest datum
anchor discrepancy was under 0.020 m.

| Method | Boundary candidates | Published markers matched | Matched MAE |
|---|---:|---:|---:|
| Legacy gradient | 48 | 0 / 3 | N/A |
| Frozen robust step | 21 | 2 / 3 | 0.642 m |

Precision against the published subset is 2/21 (9.5%) for the robust
method; recall of those three markers is 2/3. The other 19 candidates
are unconfirmed, not established false geological boundaries. These numbers
are one external-well result with a previously observed legacy baseline,
not a blind validation, population accuracy, or evidence of commercial
equivalence. Robust mode remains opt-in.

From the reviewed revision, run an aggregate-only comparison with the same
local pinned LAS (no download by the harness):

```bash
python scripts/compare_robust_tops_on_astero.py /path/to/35_11-13.las
```

Optionally supply `--baseline-report /path/to/astero-top-report.json` to
verify that the legacy candidate list exactly matches the archived report.

## Opt-in cross-well projection check: Troll West 31/2-7 ↔ 31/2-9

Download the exact pinned [31/2-7 LAS](https://github.com/bolgebrygg/Force-2020-Machine-Learning-competition/blob/c8d01ee92c1c8e1ecba36f96cca6ea7b689338a1/lithology_competition/data/las_files_Lithostrat_data/31_2-7.las)
and [31/2-9 LAS](https://github.com/bolgebrygg/Force-2020-Machine-Learning-competition/blob/c8d01ee92c1c8e1ecba36f96cca6ea7b689338a1/lithology_competition/data/las_files_Lithostrat_data/31_2-9.las)
from the same FORCE Git revision to a local directory outside this repository
(neither LAS file nor report scan is vendored or downloaded by the script):

```bash
python scripts/benchmark_crosswell_troll.py /path/to/31_2-7.las /path/to/31_2-9.las > troll-crosswell-report.json
```

The harness verifies the frozen SHA-256 hashes of
`backend/crosswell_top_projection.py` and `backend/routers/correlation.py`
alongside both LAS sizes, SHA-256 hashes, and Git blobs. It uploads only
`(DEPT, GR)` across **1230–1655 m MD** (`2,796` samples per well, zero missing
GR, zero stored formation tops) into a disposable SQLite database and calls
`POST /api/correlation/project-tops-preview` in both directions over one
predeclared blind search window (**1235.0–1620.0 m TVDSS**, 385 m span).

Each well's `(md, -Z_LOC)` Reference Survey stations are checked against
minimum-curvature TVDSS computed from the independent A/S Norske Shell
Completion Report Table 4.4 directional surveys
([31/2-7, p. 39](https://factpages.sodir.no/pbl/wellbore_documents/70_01_31_2_7_Completion_Report_and_Completion_log.pdf#page=39),
[31/2-9, p. 33](https://factpages.sodir.no/pbl/wellbore_documents/88_01_31_2_9_Completion_Report_and_Completion_log.pdf#page=33),
both 25.0 m RKB) across five stations ≥ 1100 m MD, failing closed above
0.05 m. Observed max datum residuals were **0.0056 m** (31/2-7) and
**0.0207 m** (31/2-9).

Only after predictions return are the eight shared externally published
[SODIR FactPages tops](https://factpages.sodir.no/en/wellbore/PageView/With/WellLogs/70)
(`BALDER FM`, `SELE FM`, `LISTA FM`, `VÅLE FM`, `CROMER KNOLL GP`,
`DRAUPNE FM`, `SOGNEFJORD FM`, `HEATHER FM`) converted to target TVDSS and
scored within **±1.5 m** across four explicit buckets (`matched`,
`mismatched`, `abstained`, `not_in_target_reference`):

| Direction | Scorable tops | Candidates | Matched (±1.5 m) | Mismatched (>1.5 m) | Abstained | Matched MAE |
|---|---:|---:|---:|---:|---:|---:|
| Forward `31/2-7 → 31/2-9` | 8 | 2 | 1 | 1 | 6 | 0.440 m |
| Reverse `31/2-9 → 31/2-7` | 8 | 1 | 0 | 1 | 7 | N/A |

- **Forward match:** `LISTA FM` (`1376.50` vs `1376.94 m TVDSS`, signed error
  `−0.440 m`, similarity `0.8585`).
- **High-similarity mismatches:** Forward `DRAUPNE FM` projected to
  `1574.50 m` vs reference `1518.88 m` (`+55.62 m`, similarity `0.9621`,
  landing on `31/2-9` `HEATHER FM` at `1574.84 m`). Reverse `HEATHER FM`
  projected to `1510.00 m` vs reference `1575.94 m` (`−65.94 m`, similarity
  `0.9641`, landing on `31/2-7` `DRAUPNE FM` at `1509.94 m`).
- **Abstentions:** Forward: 4 `no_similar_target_gr`, 2 `ambiguous_peaks`.
  Reverse: 5 `no_similar_target_gr`, 2 `ambiguous_peaks`.

This frozen check shows `gr_shape_tvdss_v1` is **not** reliable for blind
wide-window cross-well correlation on Troll West: a `±4 m` de-meaned single-GR
step window conflates distinct sand-to-shale transitions (`DRAUPNE FM` and
`HEATHER FM`) with >0.96 correlation while abstaining on 13 of 16 projections.
The endpoint remains strictly read-only and preview-only; offline harness
contract tests live in `tests/test_benchmark_crosswell_troll.py`.
