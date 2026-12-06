"""Audit trail helpers shared by main.py and the audit/ops routers.

`log_audit` is used by routes throughout main.py, and the chain/signature helpers
are used by the /api/audit-log and /api/ops routes, so all of them live here
rather than in either caller.

Every row in `audit_log` must be chained: it stores the previous row's
`entry_hash` and its own. There is exactly one place that appends a row
(`append_audit_entry`), because a second, unchained writer silently breaks the
chain — which is what used to happen; see the note on `log_audit`.

The signing keys come from the environment (AUDIT_EXPORT_HMAC_KEYS_JSON with
AUDIT_EXPORT_HMAC_ACTIVE_KID for rotation, or the legacy single
AUDIT_EXPORT_HMAC_KEY). Nothing here issues tokens; it signs and verifies the
evidence bundles this service exports.
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import os
from threading import Lock
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

try:
    from database import SessionLocal, engine
    from models import AuditLog
    from timeutils import utcnow
    from validation import canonical_json
except ImportError:
    from backend.database import SessionLocal, engine
    from backend.models import AuditLog
    from backend.timeutils import utcnow
    from backend.validation import canonical_json

try:
    from filelock import interprocess_lock
except ImportError:
    from backend.filelock import interprocess_lock

try:
    from secretstore import read_secret
except ImportError:
    from backend.secretstore import read_secret

try:
    from well_state import ARTIFACT_DIR
except ImportError:
    from backend.well_state import ARTIFACT_DIR

# Serialises the read-previous-hash / insert pair. Without it two concurrent
# writes can both chain onto the same predecessor, producing two rows claiming
# the same prev_hash and a chain that fails its own verification.
_CHAIN_LOCK = Lock()
AUDIT_LOCK_FILE = os.path.join(ARTIFACT_DIR, "audit.lock")


def _trunc(val: Optional[str], limit: int) -> str:
    s = "" if val is None else str(val)
    return s[:limit] if len(s) > limit else s


def _format_audit_ts(ts: Optional[datetime.datetime]) -> str:
    if ts is None:
        return ""
    if ts.tzinfo is not None:
        ts = ts.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return ts.isoformat(timespec="microseconds")


def _canonical_payload_v1(
    *,
    request_id: str,
    subject: str,
    role: str,
    method: str,
    path: str,
    status_code: int,
    payload_hash: str,
    prev_hash: str,
    well_id: Optional[int],
    project_id: Optional[int],
) -> str:
    """Legacy v1 canonical payload retained for verifying older audit rows."""
    return json.dumps({
        "request_id": request_id,
        "subject": subject,
        "role": role,
        "method": (method or "").upper(),
        "path": path,
        "status": int(status_code),
        "payload_hash": payload_hash,
        "prev_hash": prev_hash,
        "well_id": well_id,
        "project_id": project_id,
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _canonical_payload(
    *,
    request_id: str,
    subject: str,
    role: str,
    method: str,
    path: str,
    status_code: int,
    payload_hash: str,
    prev_hash: str,
    well_id: Optional[int],
    project_id: Optional[int],
    action: str = "",
    entity_type: str = "",
    entity_id: Optional[int] = None,
    details: str = "",
    user_label: str = "local",
    created_at: str = "",
) -> str:
    """The exact bytes the v2 chain hash is computed over.

    `compute_audit_chain_report` rebuilds this same object when verifying, so the
    field set and the JSON options must match it exactly.
    """
    return json.dumps({
        "request_id": request_id,
        "subject": subject,
        "role": role,
        "method": (method or "").upper(),
        "path": path,
        "status": int(status_code),
        "payload_hash": payload_hash,
        "prev_hash": prev_hash,
        "well_id": well_id,
        "project_id": project_id,
        "action": action,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "details": details,
        "user_label": user_label,
        "created_at": created_at,
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def append_audit_entry(
    db: Session,
    *,
    action: str,
    entity_type: str = "",
    entity_id: Optional[int] = None,
    well_id: Optional[int] = None,
    project_id: Optional[int] = None,
    details: str = "",
    request_id: str = "",
    subject: str = "",
    role: str = "viewer",
    method: str = "",
    path: str = "",
    status_code: Optional[int] = None,
    payload_hash: str = "",
    commit: bool = True,
) -> str:
    """Append one chained entry and return its entry_hash.

    The only writer of `audit_log`. Reads the previous entry's hash and inserts
    inside an isolated session under a lock, so the chain cannot fork.
    """
    action_s = _trunc(action, 100)
    entity_type_s = _trunc(entity_type, 50)
    details_s = "" if details is None else str(details)
    user_label_s = "local"
    request_id_s = _trunc(request_id, 64)
    subject_s = _trunc(subject, 120)
    role_s = _trunc(role or "viewer", 50)
    path_s = _trunc(path, 255)
    method_s = _trunc((method or "").upper(), 10)
    payload_hash_s = _trunc(payload_hash, 64)
    ts = utcnow()
    created_at_s = _format_audit_ts(ts)

    bind = db.get_bind() if db is not None else engine
    dialect_name = getattr(getattr(bind, "dialect", None), "name", engine.dialect.name)

    def _append_with_session(session: Session) -> str:
        previous = session.query(AuditLog).order_by(AuditLog.id.desc()).first()
        prev_hash = (getattr(previous, "entry_hash", "") or "") if previous else ""

        canonical = _canonical_payload(
            request_id=request_id_s,
            subject=subject_s,
            role=role_s,
            method=method_s,
            path=path_s,
            status_code=status_code if status_code is not None else 0,
            payload_hash=payload_hash_s,
            prev_hash=prev_hash,
            well_id=well_id,
            project_id=project_id,
            action=action_s,
            entity_type=entity_type_s,
            entity_id=entity_id,
            details=details_s,
            user_label=user_label_s,
            created_at=created_at_s,
        )
        entry_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

        session.add(AuditLog(
            project_id=project_id,
            well_id=well_id,
            action=action_s,
            entity_type=entity_type_s,
            entity_id=entity_id,
            details=details_s,
            user_label=user_label_s,
            request_id=request_id_s,
            auth_subject=subject_s,
            auth_role=role_s,
            route_path=path_s,
            method=method_s,
            status_code=status_code,
            payload_hash=payload_hash_s,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            created_at=ts,
        ))
        if commit:
            session.commit()
        return entry_hash

    def _run_locked() -> str:
        if commit:
            session = (
                SessionLocal()
                if (db is None or bind is engine)
                else sessionmaker(autocommit=False, autoflush=False, bind=bind)()
            )
            try:
                if dialect_name == "postgresql":
                    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 0x424F52454C494102})
                return _append_with_session(session)
            finally:
                session.close()
        if dialect_name == "postgresql":
            db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 0x424F52454C494102})
        return _append_with_session(db)

    if dialect_name == "postgresql":
        with _CHAIN_LOCK:
            return _run_locked()

    with _CHAIN_LOCK, interprocess_lock(AUDIT_LOCK_FILE):
        return _run_locked()

def log_audit(db: Session, action: str, entity_type: str = "", entity_id: int = None,
              well_id: int = None, project_id: int = None, details: str = ""):
    """Write an audit trail entry for an application-level action.

    This used to insert a bare AuditLog row with no prev_hash or entry_hash. That
    left the row failing verification and, worse, the next request-logged row
    chained onto an empty hash — so every route calling this broke the chain.
    Measured: POST /api/wells/1/template-lock produced two chain issues. It now
    uses the same chained append as the middleware.
    """
    return append_audit_entry(
        db,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        well_id=well_id,
        project_id=project_id,
        details=details,
    )


def compute_audit_chain_report(limit: Optional[int], db: Session, chunk_size: int = 2000):
    max_rows = None if (limit is None or int(limit) <= 0) else int(limit)
    step = max(1, int(chunk_size or 2000))
    issues = []
    verified = 0
    prev_hash = ""
    last_id = 0

    while True:
        remaining = None if max_rows is None else (max_rows - verified)
        if remaining is not None and remaining <= 0:
            break
        batch_limit = step if remaining is None else min(step, remaining)
        rows = (
            db.query(AuditLog)
            .filter(AuditLog.id > last_id)
            .order_by(AuditLog.id.asc())
            .limit(batch_limit)
            .all()
        )
        if not rows:
            break

        for r in rows:
            last_id = r.id
            status_val = int(r.status_code) if r.status_code is not None else 0
            canonical_v2 = _canonical_payload(
                request_id=r.request_id or "",
                subject=r.auth_subject or "",
                role=r.auth_role or "viewer",
                method=r.method or "",
                path=r.route_path or "",
                status_code=status_val,
                payload_hash=r.payload_hash or "",
                prev_hash=r.prev_hash or "",
                well_id=r.well_id,
                project_id=r.project_id,
                action=r.action or "",
                entity_type=r.entity_type or "",
                entity_id=r.entity_id,
                details=r.details or "",
                user_label=r.user_label or "local",
                created_at=_format_audit_ts(r.created_at),
            )
            recomputed_v2 = hashlib.sha256(canonical_v2.encode("utf-8")).hexdigest()
            canonical_v1 = _canonical_payload_v1(
                request_id=r.request_id or "",
                subject=r.auth_subject or "",
                role=r.auth_role or "viewer",
                method=r.method or "",
                path=r.route_path or "",
                status_code=status_val,
                payload_hash=r.payload_hash or "",
                prev_hash=r.prev_hash or "",
                well_id=r.well_id,
                project_id=r.project_id,
            )
            recomputed_v1 = hashlib.sha256(canonical_v1.encode("utf-8")).hexdigest()

            actual_prev = (r.prev_hash or "").lower()
            actual_entry = (r.entry_hash or "").lower()
            if actual_prev != prev_hash.lower():
                issues.append({"id": r.id, "type": "prev_hash_mismatch", "expected": prev_hash, "actual": r.prev_hash or ""})
            if actual_entry not in {recomputed_v2, recomputed_v1}:
                issues.append({"id": r.id, "type": "entry_hash_mismatch", "expected": recomputed_v2, "actual": r.entry_hash or ""})

            prev_hash = r.entry_hash or ""
            verified += 1

        if len(rows) < batch_limit:
            break

    return {
        "ok": len(issues) == 0,
        "verified_entries": verified,
        "issues": issues,
    }


def resolve_audit_export_signing_key(requested_kid: str | None = None):
    """Resolve signing key with optional key rotation.

    Priority:
    1) requested_kid -> AUDIT_EXPORT_HMAC_KEYS_JSON map
    2) AUDIT_EXPORT_HMAC_ACTIVE_KID -> AUDIT_EXPORT_HMAC_KEYS_JSON map
    3) legacy AUDIT_EXPORT_HMAC_KEY (kid='legacy')
    """
    keys_json = (read_secret("AUDIT_EXPORT_HMAC_KEYS_JSON") or "").strip()
    active_kid = (read_secret("AUDIT_EXPORT_HMAC_ACTIVE_KID") or "").strip()

    key_map = {}
    if keys_json:
        try:
            parsed = json.loads(keys_json)
            if isinstance(parsed, dict):
                key_map = {str(k): str(v) for k, v in parsed.items() if str(v)}
        except Exception:
            raise HTTPException(status_code=500, detail="AUDIT_EXPORT_HMAC_KEYS_JSON is invalid JSON")

    if requested_kid:
        if requested_kid in key_map:
            return requested_kid, key_map[requested_kid]
        legacy = (read_secret("AUDIT_EXPORT_HMAC_KEY") or "").strip()
        if requested_kid == "legacy" and legacy:
            return "legacy", legacy
        raise HTTPException(status_code=400, detail=f"unknown signature kid: {requested_kid}")

    if active_kid and active_kid in key_map:
        return active_kid, key_map[active_kid]

    legacy = (read_secret("AUDIT_EXPORT_HMAC_KEY") or "").strip()
    if legacy:
        return "legacy", legacy

    if active_kid and key_map and active_kid not in key_map:
        raise HTTPException(status_code=500, detail="AUDIT_EXPORT_HMAC_ACTIVE_KID not present in AUDIT_EXPORT_HMAC_KEYS_JSON")

    raise HTTPException(status_code=500, detail="no signing key configured")


def verify_audit_export_signature_payload(payload_obj: dict, signature: str, kid: str | None = None):
    if not isinstance(payload_obj, dict):
        raise HTTPException(status_code=400, detail="payload JSON must be an object")
    if (
        not isinstance(signature, str)
        or len(signature) != 64
        or any(ch not in "0123456789abcdefABCDEF" for ch in signature)
    ):
        raise HTTPException(status_code=400, detail="signature must be a 64-char hex string")

    canonical = canonical_json(payload_obj)

    try:
        resolved_kid, key_raw = resolve_audit_export_signing_key(kid or None)
    except HTTPException as e:
        detail = str(e.detail)
        reason_code = "KEY_RESOLUTION_ERROR"
        if "unknown signature kid" in detail:
            reason_code = "UNKNOWN_KID"
        elif "invalid JSON" in detail:
            reason_code = "INVALID_KEYRING_JSON"
        elif "not present" in detail:
            reason_code = "ACTIVE_KID_MISSING"
        elif "no signing key configured" in detail:
            reason_code = "KEY_NOT_CONFIGURED"
        return {
            "ok": False,
            "reason": detail,
            "reason_code": reason_code,
            "signature_alg": "hmac-sha256",
            "signature_kid": kid or None,
        }

    expected = hmac.new(key_raw.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    ok = hmac.compare_digest(expected, signature.lower())

    return {
        "ok": ok,
        "reason": "signature_valid" if ok else "signature_mismatch",
        "reason_code": "SIGNATURE_VALID" if ok else "SIGNATURE_MISMATCH",
        "signature_alg": "hmac-sha256",
        "signature_kid": resolved_kid,
    }


# Aliases matching the names main.py used before these moved, so no call site in
# main.py had to change.
_log_audit = log_audit
_compute_audit_chain_report = compute_audit_chain_report
_resolve_audit_export_signing_key = resolve_audit_export_signing_key
_verify_audit_export_signature_payload = verify_audit_export_signature_payload
