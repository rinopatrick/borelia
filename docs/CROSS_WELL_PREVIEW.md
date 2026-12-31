# Cross-well top projection: synthetic prototype

This pure function tests whether a source top's local measured gamma-ray pattern
can be located at a distinct target depth. It does not use target formation tops,
read or write a database, or change the existing auto-correlation workflow.
Candidates require geological review; no field accuracy or formation identity
has been established.

## Version 1 input and scoring contract

- For each well: measured GR in gAPI on a strictly increasing MD grid, and an
  independently verified, versioned survey mapping its MD to TVDSS (metres
  positive down). GR must use the same MD origin, unit and registration as its
  survey. Trajectories use metres or international feet for MD, and both surveys
  must identify the same specific vertical datum. The function checks IDs and
  numerical consistency, not external survey provenance. It does not infer
  vertical depth from MD, a well-head elevation, a log mnemonic, or a datum guess.
- Supply source marker IDs and MDs, plus one bounded target TVDSS interval
  declared from independent geological context. No target marker names or depths
  are accepted. No extrapolation; a target gap or missing sample anywhere in the
  interval plus the matching window blocks the preview, even if part of the log
  matches. A source gap or flat local GR blocks that individual marker.
- The fixed comparison uses ±4 m shape, a 0.5 m TVDSS grid, normalized
  correlation of de-meaned GR, and a 1 gAPI minimum variation (RMS). Do not
  bridge raw MD spacing above 1.5 m. A score below 0.85, a search-boundary best
  score, or a competing peak at least 3 m away within 0.08 correlation points
  does not produce a candidate. Reused, crossing, or less than 3 m apart
  winning depths are withheld rather than assigned weaker alternatives.
- A successful preview emits target TVDSS and corresponding target survey MD
  (with unit), source marker ID, and similarity, not a probability. An abstained
  marker has a status and no depth. Provenance identifiers are included in every
  successful preview (including one that yields no usable candidate).

Run the synthetic test contract:

```sh
python -m pytest -q tests/test_crosswell_top_projection.py
```

A field benchmark is separate: verify compatible surveyed depths and GR
coverage in independently documented wells, pin exact data and run inputs,
declare a search region and scoring tolerance before revealing target markers,
freeze the predictions, then score the matched, missed, and unconfirmed depths.
MD numbers from different wells and labels already present in inputs are not
independent reference data.

An initial frozen field check on Troll West (`31/2-7 ↔ 31/2-9`,
`scripts/benchmark_crosswell_troll.py`, documented in
[VALIDATION.md](VALIDATION.md)) scored **1/8 matched, 1/8 mismatched (+55.6 m),
6/8 abstained** forward and **0/8 matched, 1/8 mismatched (−65.9 m), 7/8
abstained** in reverse over a 385 m blind search window — demonstrating that a
`±4 m` de-meaned single-GR shape window can emit >0.96-similarity false matches
between distinct shale steps (`DRAUPNE FM` ↔ `HEATHER FM`). Keep this endpoint
read-only and preview-only until multi-scale or multi-curve correlation
evidence supports stronger claims.

## Read-only API preview

`POST /api/correlation/project-tops-preview` accepts JSON and requires read
access to both wells. It is separate from the existing auto-correlator. It does
not save picks, profiles, caller-supplied station data, or an interpretation
change. Each `source` and `target` contains:

- `well_id` and that well's explicitly selected `log_run_id`.
- `md_mnemonic` (`DEPT` by default; `DEPTH` or `MD` also supported). The
  saved selected curve must have the indicated MD unit and the run must have a
  saved `GR` in API/gAPI. Missing or inconsistent logged curves are not replaced
  with synthetic depth or derived GR. The preview accepts up to 250,000 samples
  in each run.
- `survey`: versioned `survey_id`, `vertical_datum_id`, `md_unit` (`m`
  or `ft`), `md_registration_verified: true` and 2–4,096 paired
  `stations` (`[md, tvdss_m]`). Existing stored deviation points are not
  presumed to share this datum or registration. Station provenance is supplied
  by the caller, not independently verified by this endpoint.

The request also contains `source_tops` (1–64 items, each with `marker_id`
and `source_md` in the source MD unit) and `target_search_tvdss_m` (one
predeclared `[lower, upper]` pair). No target picks are accepted or read.

The response includes `preview_only: true`, `survey_provenance:
"caller_supplied"`, both selected run IDs, and `projection`. Candidate depths
are returned as metres TVDSS plus the target run's native measured depth and
unit; abstentions explicitly return the reason as a status and a null depth.
The browser workflow below does not establish field accuracy.

### Browser: preview a prepared request

Open **Interpretation → Project tops (preview)** in the workbench. Choose a
JSON file matching the API contract above (maximum 1 MiB), or download
the blank template and fill it with the selected runs and your own verified
survey stations. The template intentionally contains no assumed datum,
station values, marker names or registration confirmation. Selection reads
the file locally. Before sending, check the displayed source and target well
and run IDs, survey identifiers and units, common vertical datum, search
interval and marker count; confirm only after verifying MD registration for
both logs. **Preview candidates** sends the request to the same read-only API
as the signed-in user. This form never reads target picks and provides no save
action. Withheld markers show a reason and no depth. Close the dialog to clear
the request and results. An independently validated survey is still required;
a successful API or browser response is not evidence of field accuracy.

Synthetic browser/API check (with dev requirements and Playwright Chromium
installed): `BORELIA_BROWSER_E2E=1 python -m pytest -q tests/test_crosswell_preview_browser.py`.
