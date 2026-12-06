# Production deployment runbook

Target: single host, Docker Compose, Caddy TLS, SQLite on a persistent
volume. For multi-host, see `docs/POSTGRES.md`.

## 1. Prerequisites

- Host with Docker + Compose plugin, public DNS pointing at it.
- `AUTH_JWT_ISSUER`, `AUTH_JWT_AUDIENCE`, `AUTH_JWT_JWKS_URL` from the IdP.
- Optional `./secrets/auth_jwt_secret` (0600 perms) if opting into HS256 with a bind-mounted secret file (`AUTH_JWT_SECRET_FILE`; add a `secrets:` block to an override Compose file).
- Replace `borelia.example.com` in `deploy/Caddyfile` with the real hostname.

## 2. First deploy

```bash
export AUTH_JWT_ISSUER=https://idp.example.com/
export AUTH_JWT_AUDIENCE=borelia-api
export AUTH_JWT_JWKS_URL=https://idp.example.com/.well-known/jwks.json
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml ps
curl -sf https://HOSTNAME/api/health
```

Order matters: the `migrate` service runs `alembic upgrade head` once and
must complete before `borelia` starts (Compose `depends_on` enforces this).
Never run the app container with a pending migration — startup fails fast
by design.

## 3. Updates

```bash
git pull
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml exec borelia python -m alembic upgrade head  # safety: no-op if migrate ran
curl -sf https://HOSTNAME/api/version
```

Checklist (mirrors `docs/PRODUCTION_HARDENING.md` release checklist): auth
mode jwt, TLS live, secrets supplied via secret store / override file, docs endpoint off or proxied,
persistent volumes attached, backup cron active.

## 4. Backup (nightly cron)

On the host (not in a container — point paths at the mounted `borelia-data` volume path via `docker volume inspect`):

```cron
15 2 * * * /bin/bash -c 'set -a; source /etc/borelia/backup.env; set +a; exec /srv/borelia/scripts/nightly_backup.sh' >> /var/log/borelia-backup.log 2>&1
```

Required env in `/etc/borelia/backup.env`: `BORELIA_DB_PATH`, `BORELIA_ARTIFACT_DIR`, `BACKUP_DIR`,
`BACKUP_DRILL_SIGNING_KEY`. Each run executes the full restore drill into
a scratch directory, verifies `PRAGMA integrity_check` plus every manifest
hash, signs the report, and prunes drills older than 30 days.

Verify a restore manually after any storage change (pass an interpreter+ JWT via `--token` or `BORELIA_AUTH_TOKEN_FILE`):

```bash
bash scripts/backup_restore_drill.sh "$BORELIA_DB_PATH" "$BORELIA_ARTIFACT_DIR"
python scripts/security_evidence_attest.py \
  --base-url https://HOSTNAME --artifact-dir artifacts/backup-drill \
  --token "$BORELIA_AUTH_TOKEN"
```

## 5. Restore

1. Stop the stack: `docker compose -f docker-compose.prod.yml stop borelia`.
2. Copy the signed `borelia.db.backup` over `BORELIA_DB_PATH` and the
   `artifacts.backup` tree over `BORELIA_ARTIFACT_DIR`.
3. Start and verify: `docker compose -f docker-compose.prod.yml start borelia`
   then `curl -sf https://HOSTNAME/api/health` and the security-evidence
   gate from `docs/PRODUCTION_HARDENING.md` §5.

## 6. Rollback

Releases are tags. To roll back the app (not the data):

```bash
git checkout <previous-tag>
docker compose -f docker-compose.prod.yml up -d --build
```

Never downgrade the database: Alembic migrations here are forward-only.
If a release included a migration, restoring the old code against the new
schema is unsupported — restore the matching backup instead (step 5).

## 7. What is NOT covered

- Multi-host / failover (needs Postgres + shared object store).
- Log shipping, metrics retention, paging (wire Prometheus + on-call).
- Secret rotation automation (manual via secret manager).
