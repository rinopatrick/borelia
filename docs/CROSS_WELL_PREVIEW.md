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
