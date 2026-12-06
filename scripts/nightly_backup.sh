#!/usr/bin/env bash
# Nightly backup + restore verification for a production Borelia host.
# Usage (cron): 15 2 * * * /srv/borelia/scripts/nightly_backup.sh >> /var/log/borelia-backup.log 2>&1
# Requires: BORELIA_DB_PATH or BORELIA_DATABASE_URL, BORELIA_ARTIFACT_DIR, BACKUP_DIR,
#           and BACKUP_DRILL_SIGNING_KEY (or BACKUP_DRILL_SIGNING_KEY_FILE).
set -euo pipefail

: "${BORELIA_ARTIFACT_DIR:?set BORELIA_ARTIFACT_DIR}"
: "${BACKUP_DIR:?set BACKUP_DIR}"
if [ -z "${BORELIA_DB_PATH:-}" ] && [ -z "${BORELIA_DATABASE_URL:-}" ]; then
  echo "set BORELIA_DB_PATH or BORELIA_DATABASE_URL" >&2
  exit 1
fi
if [ -z "${BACKUP_DRILL_SIGNING_KEY:-}" ] && [ -z "${BACKUP_DRILL_SIGNING_KEY_FILE:-}" ]; then
  echo "set BACKUP_DRILL_SIGNING_KEY or BACKUP_DRILL_SIGNING_KEY_FILE" >&2
  exit 1
fi

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="$BACKUP_DIR/$STAMP"
mkdir -p "$DEST/drill"
cd "$(dirname "$0")/.."

echo "[backup] drill at $STAMP"
if [ -n "${BORELIA_DATABASE_URL:-}" ] && [ -z "${BORELIA_DB_PATH:-}" ]; then
  bash scripts/backup_restore_drill.sh "" "$BORELIA_ARTIFACT_DIR" --database-url "$BORELIA_DATABASE_URL"
else
  bash scripts/backup_restore_drill.sh "$BORELIA_DB_PATH" "$BORELIA_ARTIFACT_DIR"
fi

LATEST=$(ls -dt artifacts/backup-drill/*/ | head -1)
for item in borelia.db.backup borelia.pg.dump artifacts.backup manifest.json report.json report.signature.json; do
  if [ -e "${LATEST}${item}" ]; then
    cp -r "${LATEST}${item}" "$DEST/drill/"
  fi
done
rm -rf "${LATEST}restore"

echo "[backup] pruning drills older than 30 days"
find artifacts/backup-drill -mindepth 1 -maxdepth 1 -type d -mtime +30 -print -exec rm -rf {} + || true
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -mtime +30 -print -exec rm -rf {} + || true

echo "[backup] OK $STAMP"
