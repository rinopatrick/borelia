# Upgrade to Borelia 1.0

Breaking rename from GeoLog. Three lines, no aliases.

## 1. Env vars

Rename every `GEOLOG_*` to `BORELIA_*`:

```bash
env | grep '^GEOLOG_' || true
```

Startup aborts with `Stale GEOLOG_ env vars present` until all are renamed.
There is no backward compat alias.

## 2. DB file

Default moved from `geolog.db` to `borelia.db` (local default: `backend/borelia.db`; Compose container path: `/app/backend/data/borelia.db`).

```bash
cp backend/geolog.db backend/borelia.db
```

Or point `BORELIA_DB_PATH` at the old file. Fresh installs write `backend/borelia.db`.

## 3. Compose volume

Volume `geolog-data` was renamed to `borelia-data` in Compose (prefixed by your Compose project name unless declared `external: true`):

```bash
# Example preserving existing data from <project>_geolog-data into <project>_borelia-data:
docker volume create <project>_borelia-data
docker run --rm -v <project>_geolog-data:/src:ro -v <project>_borelia-data:/dst alpine \
  sh -c 'cp -a /src/. /dst/'
```

## Verify before cutover

Run the restore drill directly against the DB (the script uses SQLite's online
backup API, which is WAL-safe without copying raw `.db` files) with
`BACKUP_DRILL_SIGNING_KEY` exported so the report is signed:

```bash
export BACKUP_DRILL_SIGNING_KEY="$(openssl rand -hex 32)"
bash scripts/backup_restore_drill.sh "$BORELIA_DB_PATH" "$BORELIA_ARTIFACT_DIR"
```

The drill copies through the SQLite backup API, restores into scratch, and
verifies `PRAGMA integrity_check` plus every manifest hash and row count.
Cut over only when the signed report passes.
