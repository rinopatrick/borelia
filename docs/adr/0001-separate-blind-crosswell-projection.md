# Separate blind cross-well projection from legacy auto-correlate

`POST /api/correlation/project-tops-preview` stays permanently separate from `POST /api/correlation/auto-correlate` instead of being merged behind a mode flag. Legacy `auto-correlate` reads existing target `FormationTop` rows, matches on raw measured depth, and applies a formation-name bonus; `project-tops-preview` must remain read-only, blind to target picks, and strictly gated on a shared vertical datum and verified measured-depth registration.

## Considered Options

- **Unified endpoint with a mode parameter**: Rejected because sharing request parsing, curve loading, and permission flows with a stateful top-to-top matcher makes accidental leakage of target picks or fallback to unverified measured depth easy to introduce during routine edits.

## Consequences

- Both endpoints live in `backend/routers/correlation.py` with independent schemas, loaders, and test contracts; changes to legacy `auto-correlate` must never implicitly alter `project-tops-preview`.
