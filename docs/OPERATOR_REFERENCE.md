# Operator reference

Use the [deployment runbook](DEPLOYMENT.md) to deploy or roll back a shared installation. This reference covers configuration, the audit-signature API, and CI evidence checks. Paths in code examples are relative to the repository root.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `BORELIA_ENV` | `dev` | `dev`/`local`/`test`/`ci` allow the trusted-header auth shim; anything else is treated as a real deployment |
| `AUTH_MODE` | `header` in dev, `jwt` elsewhere | `header` trusts the `X-User-Role` request header. `jwt` requires a verified bearer token. `header` is refused when `BORELIA_ENV` is non-dev |
| `AUTH_JWT_SECRET` | — | HMAC secret for `AUTH_MODE=jwt` |
| `AUTH_JWT_ISSUER` / `AUTH_JWT_AUDIENCE` | — | Optional JWT claim checks (OIDC-ready) |
| `AUTH_JWT_ALGORITHMS` | `RS256` (when JWKS/public key set) or `HS256` | Comma-separated allowed algorithms |
| `BORELIA_CORS_ORIGINS` | unset | Comma-separated allowed origins. Unset disables CORS entirely; the bundled frontend is same-origin and needs none |
| `BORELIA_DB_PATH` | `backend/borelia.db` | SQLite file location |
| `BORELIA_ARTIFACT_DIR` | `backend/artifacts` | File backend state, image/core assets and security evidence |
| `BORELIA_STATE_BACKEND` | `file` | `database` moves rate limits, metrics, jobs, locks and snapshots into the primary database; use PostgreSQL for multi-host |
| `BORELIA_JOB_STALE_SECONDS` | `900` | Reclaim a running job whose worker stopped heartbeating |
| `BORELIA_RUN_MIGRATIONS_ON_STARTUP` | `true` in dev/test, `false` elsewhere | Production must run `alembic upgrade head` as a deploy step |
| `BORELIA_FAIL_ON_SCHEMA_MISMATCH` | `true` outside dev | Refuse to start when the live schema differs from the models |
| `BORELIA_ENFORCE_PROJECT_ACL` | `true` | Project membership enforcement; see `docs/PROJECT_ACL.md` |
| `BORELIA_AUTH_IP_LIMIT` / `BORELIA_AUTH_IP_WINDOW_SECONDS` | `30` / `300` | Login attempts per source IP |
| `BORELIA_AUTH_FAILURE_LIMIT` / `BORELIA_AUTH_LOCKOUT_SECONDS` | `5` / `900` | Per-account failures before lockout and lockout duration |
| `BORELIA_MAX_UPLOAD_BYTES` | `268435456` (256 MiB) | Per-file upload cap; streamed, never read unbounded |
| `BORELIA_MAX_BODY_BYTES` | `67108864` (64 MiB) | Non-multipart request body cap |
| `BORELIA_PBKDF2_ITERATIONS` | `600000` | Local user-secret hash cost |
| `BORELIA_TRUST_PROXY` | `false` | Honour `X-Forwarded-For` for rate limiting; enable only behind a trusted proxy |
| `BORELIA_ENABLE_DEMO_SEED` | `false` | Seed demo wells on first startup |
| `BORELIA_ENFORCE_SECRETS_SOURCE` | `true` | Require `BORELIA_SECRETS_SOURCE` in non-dev |
| `BORELIA_SECRETS_SOURCE` | — | Required when `BORELIA_ENV` is non-dev |
| `BORELIA_ENABLE_DOCS` | `true` in dev/test, `false` elsewhere | Expose `/docs`, `/redoc` and `/openapi.json`; leave off in production unless the docs host is protected |
| `BORELIA_ERROR_WEBHOOK_URL` | unset | POST redacted 5xx exception payloads to an operator endpoint |
| `BORELIA_ERROR_WEBHOOK_INCLUDE_TRACE` | `false` | Include a truncated traceback in webhook payloads |
| `BORELIA_OTEL_ENABLED` | `false` | Enable OTLP/HTTP tracing when the optional observability packages are installed |
| `BORELIA_OTEL_ENDPOINT` | `http://localhost:4318/v1/traces` | OTLP/HTTP trace endpoint |
| `BORELIA_OTEL_SERVICE_NAME` | `borelia` | `service.name` resource attribute |
| `BORELIA_OTEL_SAMPLE_RATIO` | `1.0` | Trace sampler ratio, 0.0–1.0 |
| `BORELIA_OTEL_HEADERS` | unset | JSON object of exporter headers, for example auth |
| `BORELIA_OTEL_EXCLUDED_URLS` | health/metrics | Comma-separated paths excluded from instrumentation |
| `AUDIT_EXPORT_HMAC_KEYS_JSON` / `AUDIT_EXPORT_HMAC_ACTIVE_KID` | — | Audit/evidence signing key rotation |
| `AUDIT_EXPORT_HMAC_KEY` | — | Legacy single signing key (`kid='legacy'`) |

Header auth takes the caller's role from a request header, so anyone who can reach
the port can be an admin. It is a development convenience only.


## Audit-signature verification

The examples below are for a local development instance. A production installation uses a verified bearer token rather than the development role header.

Export endpoint:
- `GET /api/audit-log/verify/export?sign=true&kid=<optional>` (`sign=true` requires `admin` role)
- returns: `payload`, `signature`, `signature_alg`, `signature_kid`

Verify endpoints:
- `GET /api/audit-log/verify/signature` (query params: `payload`, `signature`, `kid`)
- `POST /api/audit-log/verify/signature` (JSON body: `payload`, `signature`, `kid`) — requires `interpreter` role

Verifier response fields:
- `ok`: boolean
- `reason`: human-readable detail
- `reason_code`: stable enum for machine integration
- `signature_alg`: currently `hmac-sha256`
- `signature_kid`: key-id used during verification

`reason_code` values:
- `SIGNATURE_VALID`
- `SIGNATURE_MISMATCH`
- `UNKNOWN_KID`
- `INVALID_KEYRING_JSON`
- `ACTIVE_KID_MISSING`
- `KEY_NOT_CONFIGURED`
- `KEY_RESOLUTION_ERROR` (fallback)

Signing key env config:
- `AUDIT_EXPORT_HMAC_KEYS_JSON='{"k1":"secret1","k2":"secret2"}'`
- `AUDIT_EXPORT_HMAC_ACTIVE_KID='k2'`
- legacy fallback: `AUDIT_EXPORT_HMAC_KEY`

End-to-end `curl` examples:

1) Export signed payload (admin role)
```bash
curl -s "http://localhost:8000/api/audit-log/verify/export?sign=true&kid=k1" \
  -H "X-User-Role: admin" > /tmp/audit_export.json
```

2) Verify via GET endpoint
```bash
PAYLOAD=$(jq -c '.payload' /tmp/audit_export.json)
SIGNATURE=$(jq -r '.signature' /tmp/audit_export.json)
KID=$(jq -r '.signature_kid' /tmp/audit_export.json)

curl -G -s "http://localhost:8000/api/audit-log/verify/signature" \
  -H "X-User-Role: viewer" \
  --data-urlencode "payload=${PAYLOAD}" \
  --data-urlencode "signature=${SIGNATURE}" \
  --data-urlencode "kid=${KID}" | jq .
```

3) Verify via POST endpoint (M2M, interpreter role)
```bash
jq '{payload: .payload, signature: .signature, kid: .signature_kid}' /tmp/audit_export.json > /tmp/audit_verify_req.json

curl -s -X POST "http://localhost:8000/api/audit-log/verify/signature" \
  -H "Content-Type: application/json" \
  -H "X-User-Role: interpreter" \
  --data-binary @/tmp/audit_verify_req.json | jq .
```


## CI and evidence checks

### Critical-path coverage

```bash
bash scripts/phase2_critical_coverage_gate.sh
```

Gate scope (Phase 2 reliability/governance critical path):
- `backend/security.py`
- `backend/routers/reports.py`

Phase 2 regression dataset evidence:
- Manifest: `test_data/regression_datasets_phase2.json`
- Validation test: `tests/test_phase2_regression_datasets.py`
- Requirement: at least 3 realistic LAS datasets, parseable with expected minimum depth points and curves.

### Security and backup checks
```bash
bash scripts/backup_restore_drill.sh backend/borelia.db backend/artifacts
```

Optional signing env for backup drill evidence:
- `BACKUP_DRILL_SIGNING_KEY`
- `BACKUP_DRILL_SIGNING_KID` (default: `backup-drill`)
- `BACKUP_DRILL_RETENTION_DAYS` (default: `30`)

Security CI workflow:
- `.github/workflows/security-gates.yml`
- Checks:
  - `bandit -q -r backend scripts run.py -ll` (medium/high severity gate)
  - `pip-audit` across `requirements.txt`, `requirements-dev.txt`, and `requirements-observability.txt`
  - `npm audit --audit-level=high`
  - Trivy filesystem + container image scan (`HIGH`/`CRITICAL`)
  - backup/restore drill smoke
  - API attestation gate for `artifacts/backup-drill` (`scripts/security_evidence_attest.py`)
  - signed manifest gate (`/api/ops/security-evidence/manifest?sign=true`)
  - hardcoded secret token regex gate

Ops status endpoints:
- `/api/ops/security-posture-status` (GET, viewer+)
- `/api/ops/security-evidence-status` (GET, admin)
- `/api/ops/security-evidence/manifest` (GET, admin; `sign=true` signs payload)
- `/api/ops/security-evidence/manifest/verify-signature` (GET viewer+, POST interpreter+)
- `/api/ops/security-evidence/attest` (POST, interpreter+)
- `/api/ops/security-evidence/attest/latest` (GET, viewer+)
- `/api/ops/security-evidence/freshness` (GET, viewer+)
- `/api/ops/security-evidence/gate` (GET, viewer+, supports `max_age_seconds` + `min_retention_days` + `required_checks` + `strict_required_checks`; includes `gate_reason_code` + `gate_failed_count` + `gate_passed_count` + `gate_total_count` + `gate_pass_ratio` + `gate_fail_ratio` + `gate_consistency_ok` + `gate_consistency_reason` + `strict_required_checks` + `defaulted_checks` + `requested_checks` + `ignored_checks` + `duplicate_checks` + `evaluated_checks` + `failed_checks` for automation)
- `/api/ops/security-evidence/gate/enforce` (GET, viewer+, returns 503 when gate fails, supports `max_age_seconds` + `min_retention_days` + `required_checks` + `strict_required_checks`)
- `/api/ops/security-evidence/gate/assert` (POST, interpreter+, returns 503 when gate fails, supports `max_age_seconds` + `min_retention_days` + `required_checks` + `strict_required_checks`)
- `503` gate failure response is schema-based (`OpsSecurityEvidenceGateErrorResponse`) and includes `gate_reason_code` + `gate_failed_count` + `gate_passed_count` + `gate_total_count` + `gate_pass_ratio` + `gate_fail_ratio` + `gate_consistency_ok` + `gate_consistency_reason` + `strict_required_checks` + `defaulted_checks` + `requested_checks` + `ignored_checks` + `duplicate_checks` + `evaluated_checks` + `failed_checks`
- `/api/ops/security-evidence/gate/check` (POST, interpreter+, always 200 with gate payload, supports `max_age_seconds` + `min_retention_days` + `required_checks` + `strict_required_checks`)
- Contracts registry version for gate family is now `1.14`
- `/api/ops/evidence-status?probe=true` (`probe=true` requires `admin` role)

Security governance docs:
- `docs/BRANCH_PROTECTION_CHECKLIST.md`
- `docs/SECURITY_EVIDENCE_TEMPLATE.md`

Performance/SLO gate:
- `.github/workflows/perf-slo-gates.yml`
- Script: `scripts/slo_load_gate.py`
- Validates measured latency/error-rate and `/api/ops/slo-status` checks under concurrent load.

See [production hardening](PRODUCTION_HARDENING.md) for the backup and monitoring policies, and [the contributor guide](../CONTRIBUTING.md) for Alembic migration checks.
