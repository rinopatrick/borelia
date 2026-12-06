"""Authentication and role-resolution utilities (Sprint 1).

Modes:
- AUTH_MODE=jwt (default outside dev: server-verified bearer JWT, OIDC-ready)
- AUTH_MODE=header (trusted client header; dev/local/test/ci only)

Header mode takes the caller's role from a request header, so it is only safe
where the network boundary is trusted. It is refused outside dev environments
unless AUTH_MODE is set explicitly and BORELIA_ENV says otherwise.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Dict, Any
import hashlib
import logging
import os
import time
import uuid
from threading import Lock

from fastapi import Request, HTTPException

try:
    from secretstore import read_secret
except ImportError:
    from backend.secretstore import read_secret

logger = logging.getLogger("borelia.security")

ROLE_RANK = {"viewer": 1, "interpreter": 2, "admin": 3}

# Environments where the trusted-header shim is acceptable.
DEV_ENVIRONMENTS = {"dev", "local", "test", "ci"}


def current_env() -> str:
    return (os.getenv("BORELIA_ENV") or os.getenv("ENV") or "dev").strip().lower()


@dataclass
class AuthConfig:
    mode: str = "jwt"
    header_role_name: str = "X-User-Role"
    jwt_issuer: Optional[str] = None
    jwt_audience: Optional[str] = None
    jwt_secret: Optional[str] = None
    jwt_public_key: Optional[str] = None
    jwt_jwks_url: Optional[str] = None
    jwt_algorithms: tuple[str, ...] = ("HS256",)
    jwt_ttl_seconds: int = 86400
    jwt_refresh_ttl_seconds: int = 2592000
    jwt_leeway_seconds: int = 0

    @classmethod
    def from_env(cls) -> "AuthConfig":
        env = current_env()
        mode = (os.getenv("AUTH_MODE") or "").strip().lower()
        if not mode:
            # Secure by default: a real deployment must verify tokens. Local runs
            # keep the header shim so the app is usable without an identity provider.
            mode = "header" if env in DEV_ENVIRONMENTS else "jwt"
        if mode not in ("header", "jwt"):
            raise RuntimeError(f"unsupported AUTH_MODE {mode!r} (expected 'header' or 'jwt')")
        if mode == "header" and env not in DEV_ENVIRONMENTS:
            raise RuntimeError(
                f"AUTH_MODE=header trusts a client-supplied role header, which is not "
                f"allowed with BORELIA_ENV={env!r}. Set AUTH_MODE=jwt."
            )
        jwks_url = read_secret("AUTH_JWT_JWKS_URL") or None
        public_key = read_secret("AUTH_JWT_PUBLIC_KEY") or None
        secret = read_secret("AUTH_JWT_SECRET") or None

        alg_raw = (os.getenv("AUTH_JWT_ALGORITHMS") or "").strip()
        if not alg_raw:
            # A JWKS/public key means an asymmetric provider; otherwise keep HS256.
            alg_raw = "RS256" if (jwks_url or public_key) else "HS256"
        algs = tuple(a.strip() for a in alg_raw.split(",") if a.strip()) or ("HS256",)

        try:
            ttl = int(os.getenv("AUTH_JWT_TTL_SECONDS", "86400") or 86400)
        except ValueError as exc:
            raise RuntimeError("AUTH_JWT_TTL_SECONDS must be an integer") from exc
        if ttl <= 0:
            raise RuntimeError("AUTH_JWT_TTL_SECONDS must be > 0")
        try:
            refresh_ttl = int(os.getenv("AUTH_JWT_REFRESH_TTL_SECONDS", "2592000") or 2592000)
        except ValueError as exc:
            raise RuntimeError("AUTH_JWT_REFRESH_TTL_SECONDS must be an integer") from exc
        if refresh_ttl <= 0:
            raise RuntimeError("AUTH_JWT_REFRESH_TTL_SECONDS must be > 0")
        try:
            leeway = int(os.getenv("AUTH_JWT_LEEWAY_SECONDS", "0") or 0)
        except ValueError as exc:
            raise RuntimeError("AUTH_JWT_LEEWAY_SECONDS must be an integer") from exc
        if leeway < 0:
            raise RuntimeError("AUTH_JWT_LEEWAY_SECONDS must be >= 0")

        return cls(
            mode=mode,
            header_role_name=(os.getenv("AUTH_ROLE_HEADER", "X-User-Role") or "X-User-Role").strip(),
            jwt_issuer=(os.getenv("AUTH_JWT_ISSUER") or "").strip() or None,
            jwt_audience=(os.getenv("AUTH_JWT_AUDIENCE") or "").strip() or None,
            jwt_secret=secret,
            jwt_public_key=public_key,
            jwt_jwks_url=jwks_url,
            jwt_algorithms=algs,
            jwt_ttl_seconds=ttl,
            jwt_refresh_ttl_seconds=refresh_ttl,
            jwt_leeway_seconds=leeway,
        )


@dataclass
class AuthContext:
    role: str
    subject: Optional[str] = None
    claims: Optional[Dict[str, Any]] = None
    source: str = "header"


def _normalize_role(role: Optional[str]) -> str:
    r = (role or "viewer").strip().lower()
    return r if r in ROLE_RANK else "viewer"


def _best_role(claims: Dict[str, Any]) -> str:
    role = claims.get("role")
    if isinstance(role, str) and role.strip():
        return _normalize_role(role)
    roles = claims.get("roles")
    if isinstance(roles, list) and roles:
        normalized = [_normalize_role(str(r)) for r in roles if r is not None]
        if normalized:
            return max(normalized, key=lambda r: ROLE_RANK.get(r, 0))
    return "viewer"


_SECRET_FILE_CACHE: Dict[str, tuple[str, str]] = {}
_SECRET_SYNC_LOCK = Lock()


def sync_file_secrets(cfg: AuthConfig) -> AuthConfig:
    """Refresh file-backed JWT secrets on disk without overwriting direct in-memory overrides."""
    with _SECRET_SYNC_LOCK:
        for env_name, attr in (("AUTH_JWT_SECRET_FILE", "jwt_secret"), ("AUTH_JWT_PUBLIC_KEY_FILE", "jwt_public_key")):
            path = (os.getenv(env_name) or "").strip()
            if not path:
                continue
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    val = handle.read().strip()
            except OSError:
                continue
            cached = _SECRET_FILE_CACHE.get(env_name)
            if cached != (path, val):
                setattr(cfg, attr, val or None)
                _SECRET_FILE_CACHE[env_name] = (path, val)
    return cfg


_WS_TICKETS: Dict[str, tuple[str, str, float]] = {}
_WS_TICKETS_LOCK = Lock()
_MAX_WS_TICKETS = 4096


def issue_ws_ticket(subject: str, role: str, ttl_seconds: int = 30) -> str:
    """Issue a short-lived, single-use WebSocket handshake ticket."""
    now = time.monotonic()
    ticket = uuid.uuid4().hex + uuid.uuid4().hex[:8]
    with _WS_TICKETS_LOCK:
        expired = [k for k, (_, _, exp) in _WS_TICKETS.items() if exp <= now]
        for k in expired:
            _WS_TICKETS.pop(k, None)
        if len(_WS_TICKETS) >= _MAX_WS_TICKETS:
            oldest = sorted(_WS_TICKETS.items(), key=lambda kv: kv[1][2])[: len(_WS_TICKETS) - _MAX_WS_TICKETS + 1]
            for k, _ in oldest:
                _WS_TICKETS.pop(k, None)
        _WS_TICKETS[ticket] = (subject, _normalize_role(role), now + max(1, ttl_seconds))
    return ticket


def consume_ws_ticket(ticket: str) -> Optional[tuple[str, str]]:
    """Atomically consume a single-use WebSocket handshake ticket."""
    if not ticket:
        return None
    now = time.monotonic()
    with _WS_TICKETS_LOCK:
        entry = _WS_TICKETS.pop(ticket, None)
    if entry is None:
        return None
    subject, role, expires_at = entry
    if expires_at <= now:
        return None
    return subject, role


def _extract_bearer_token(request: Request) -> Optional[str]:
    auth = request.headers.get("Authorization") or ""
    if not auth.lower().startswith("bearer "):
        return None
    token = auth[7:].strip()
    return token or None


_JWKS_CLIENTS: Dict[str, Any] = {}
_JWKS_LOCK = Lock()

def _get_jwks_client(url: str):
    """Cache one PyJWKClient per URL so its key cache survives requests."""
    import jwt

    with _JWKS_LOCK:
        client = _JWKS_CLIENTS.get(url)
        if client is None:
            client = jwt.PyJWKClient(url)
            _JWKS_CLIENTS[url] = client
        return client

def _decode_jwt(token: str, cfg: AuthConfig) -> Dict[str, Any]:
    try:
        import jwt  # PyJWT
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"jwt auth misconfigured: PyJWT missing ({e})")

    options = {"verify_signature": True, "verify_exp": True, "require": ["exp"]}
    kwargs: Dict[str, Any] = {
        "algorithms": list(cfg.jwt_algorithms),
        "options": options,
        "leeway": cfg.jwt_leeway_seconds,
    }
    if cfg.jwt_audience:
        kwargs["audience"] = cfg.jwt_audience
    if cfg.jwt_issuer:
        kwargs["issuer"] = cfg.jwt_issuer

    if cfg.jwt_jwks_url:
        try:
            key = _get_jwks_client(cfg.jwt_jwks_url).get_signing_key_from_jwt(token).key
        except Exception as e:
            logger.debug("JWKS key resolution failed: %s", e)
            raise HTTPException(status_code=401, detail="invalid bearer token")
    elif cfg.jwt_public_key:
        key = cfg.jwt_public_key
    elif cfg.jwt_secret:
        key = cfg.jwt_secret
    else:
        raise HTTPException(
            status_code=500,
            detail="jwt auth misconfigured: set AUTH_JWT_SECRET, AUTH_JWT_PUBLIC_KEY or AUTH_JWT_JWKS_URL",
        )

    try:
        return jwt.decode(token, key, **kwargs)
    except Exception as e:
        logger.debug("JWT decode failed: %s", e)
        raise HTTPException(status_code=401, detail="invalid bearer token")


def decode_token(token: str, cfg: AuthConfig) -> Dict[str, Any]:
    """Public wrapper used by refresh/revocation endpoints."""
    return _decode_jwt(token, cfg)


def _subject_cutoff_jti(subject: str) -> str:
    return "sc:" + hashlib.sha256(subject.encode("utf-8")).hexdigest()[:56]


def try_revoke_jti_atomic(jti: str, subject: str, reason: str, exp: int | float | None) -> bool:
    """Insert a JTI revocation row atomically; return False if already revoked."""
    import datetime
    from sqlalchemy.exc import IntegrityError

    try:
        from database import SessionLocal
        from models import RevokedToken
    except ImportError:
        from backend.database import SessionLocal
        from backend.models import RevokedToken

    db = SessionLocal()
    try:
        expires_at = (
            datetime.datetime.fromtimestamp(exp, datetime.UTC).replace(tzinfo=None)
            if exp
            else None
        )
        db.add(
            RevokedToken(
                jti=jti,
                subject=str(subject or "")[:120],
                reason=str(reason or "")[:120],
                expires_at=expires_at,
            )
        )
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False
    finally:
        db.close()


def revoke_subject_tokens(subject: str, reason: str = "user_changed") -> None:
    """Invalidate all tokens issued for `subject` prior to now (nanosecond cutoff)."""
    from sqlalchemy.exc import IntegrityError

    clean_sub = (subject or "").strip()
    if not clean_sub:
        return
    try:
        from database import SessionLocal
        from models import RevokedToken
    except ImportError:
        from backend.database import SessionLocal
        from backend.models import RevokedToken

    cutoff_jti = _subject_cutoff_jti(clean_sub)
    for attempt in range(5):
        now_ns = time.time_ns()
        db = SessionLocal()
        try:
            row = db.query(RevokedToken).filter(RevokedToken.jti == cutoff_jti).first()
            if row is None:
                row = RevokedToken(
                    jti=cutoff_jti,
                    subject=clean_sub[:120],
                    reason=f"cutoff_ns:{now_ns}",
                    expires_at=None,
                )
                db.add(row)
            else:
                prev_ns = 0
                if (row.reason or "").startswith("cutoff_ns:"):
                    try:
                        prev_ns = int(row.reason.split(":", 1)[1].split("|", 1)[0])
                    except ValueError:
                        prev_ns = 0
                row.reason = f"cutoff_ns:{max(prev_ns + 1, now_ns)}"
            db.commit()
            return
        except IntegrityError:
            db.rollback()
            if attempt == 4:
                raise
        finally:
            db.close()


def revoke_token(token: str, cfg: AuthConfig, reason: str = "logout") -> Dict[str, Any]:
    """Persist a token's jti so later requests are rejected."""
    claims = _decode_jwt(token, cfg)
    jti = claims.get("jti")
    if not jti:
        raise HTTPException(400, "token has no jti")
    try_revoke_jti_atomic(str(jti), str(claims.get("sub") or ""), reason, claims.get("exp"))
    return {"jti": jti, "subject": claims.get("sub"), "expires_at": claims.get("exp")}


def is_token_revoked(
    jti: Optional[str],
    *,
    subject: Optional[str] = None,
    iat: Optional[int | float] = None,
    iat_ns: Optional[int] = None,
) -> bool:
    if not jti and not subject:
        return False
    try:
        from database import SessionLocal
        from models import RevokedToken
    except ImportError:
        from backend.database import SessionLocal
        from backend.models import RevokedToken
    db = SessionLocal()
    try:
        if jti and db.query(RevokedToken.id).filter(RevokedToken.jti == jti).first() is not None:
            return True
        if subject:
            cutoff_jti = _subject_cutoff_jti(subject)
            row = db.query(RevokedToken.reason).filter(RevokedToken.jti == cutoff_jti).first()
            if row and str(row[0] or "").startswith("cutoff_ns:"):
                try:
                    cutoff_ns = int(str(row[0]).split(":", 1)[1].split("|", 1)[0])
                except ValueError:
                    return False
                if iat_ns is not None:
                    token_ns = int(iat_ns)
                elif iat is not None:
                    # Tokens minted without iat_ns have second-level precision; treat a token
                    # minted strictly before the cutoff second as revoked (and within the same
                    # second if cutoff was triggered during that second, require iat_ns).
                    token_ns = int(float(iat) * 1_000_000_000)
                else:
                    token_ns = 0
                if token_ns < cutoff_ns:
                    return True
        return False
    finally:
        db.close()


def purge_expired_revoked_tokens() -> int:
    """Delete revoked JTI rows whose expiration timestamp has passed."""
    try:
        from database import SessionLocal
        from models import RevokedToken
        from timeutils import utcnow
    except ImportError:
        from backend.database import SessionLocal
        from backend.models import RevokedToken
        from backend.timeutils import utcnow

    db = SessionLocal()
    try:
        now = utcnow()
        deleted = (
            db.query(RevokedToken)
            .filter(RevokedToken.expires_at.isnot(None), RevokedToken.expires_at < now)
            .delete(synchronize_session=False)
        )
        db.commit()
        return int(deleted or 0)
    finally:
        db.close()


def create_refresh_token(subject: str, role: str, cfg: AuthConfig) -> str:
    return create_access_token(subject, role, cfg, cfg.jwt_refresh_ttl_seconds, token_type="refresh")

def resolve_auth_context(request: Request, cfg: AuthConfig) -> AuthContext:
    """Resolve authenticated role for current request.

    Header mode: trusted header fallback (compat mode).
    JWT mode: requires valid bearer JWT; role from claims['role'] or highest in claims['roles'].
    """
    if cfg.mode == "jwt":
        token = _extract_bearer_token(request)
        if not token:
            raise HTTPException(status_code=401, detail="missing bearer token")
        claims = _decode_jwt(token, cfg)
        typ = str(claims.get("typ") or "").strip().lower()
        if typ not in {"", "access"}:
            raise HTTPException(status_code=401, detail="invalid token type")
        subject = str(claims.get("sub") or claims.get("user_id") or "").strip()
        if not subject:
            raise HTTPException(status_code=401, detail="token missing subject")
        return AuthContext(
            role=_best_role(claims),
            subject=subject,
            claims=claims,
            source="jwt",
        )

    # In header/compat mode: if a Bearer token is present and verification material is configured, decode it;
    # otherwise fall back to trusted header.
    token = _extract_bearer_token(request)
    if token and (cfg.jwt_secret or cfg.jwt_public_key or cfg.jwt_jwks_url):
        try:
            claims = _decode_jwt(token, cfg)
            typ = str(claims.get("typ") or "").strip().lower()
            subject = str(claims.get("sub") or claims.get("user_id") or "").strip()
            if typ in {"", "access"} and subject:
                return AuthContext(
                    role=_best_role(claims),
                    subject=subject,
                    claims=claims,
                    source="jwt",
                )
        except Exception:
            pass

    # compatibility mode
    role = request.headers.get(cfg.header_role_name, "viewer")
    return AuthContext(role=_normalize_role(role), source="header")


def require_min_role(role: str, current_role: str):
    min_rank = ROLE_RANK.get(role, 99)
    cur_rank = ROLE_RANK.get(_normalize_role(current_role), 0)
    if cur_rank < min_rank:
        raise HTTPException(status_code=403, detail=f"{role} role required")


def role_from_request(request: Request) -> str:
    return _normalize_role(getattr(request.state, "user_role", None) or "viewer")


def create_access_token(
    subject: str,
    role: str,
    cfg: AuthConfig,
    expires_delta_seconds: int | None = None,
    token_type: str = "access",
) -> str:
    """Generate a signed JWT bearer token matching server auth configuration."""
    try:
        import jwt  # PyJWT
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"jwt auth misconfigured: PyJWT missing ({e})")

    if not cfg.jwt_secret:
        raise HTTPException(status_code=500, detail="jwt auth misconfigured: AUTH_JWT_SECRET missing")

    import datetime
    now = datetime.datetime.now(datetime.timezone.utc)
    ttl = cfg.jwt_ttl_seconds if expires_delta_seconds is None else expires_delta_seconds
    if ttl <= 0:
        raise HTTPException(status_code=500, detail="token TTL must be > 0")
    exp = now + datetime.timedelta(seconds=ttl)

    payload: Dict[str, Any] = {
        "sub": subject,
        "role": _normalize_role(role),
        "iat": int(now.timestamp()),
        "iat_ns": time.time_ns(),
        "exp": int(exp.timestamp()),
        "jti": uuid.uuid4().hex,
        "typ": token_type,
    }
    if cfg.jwt_issuer:
        payload["iss"] = cfg.jwt_issuer
    if cfg.jwt_audience:
        payload["aud"] = cfg.jwt_audience

    algorithm = cfg.jwt_algorithms[0] if cfg.jwt_algorithms else "HS256"
    if not algorithm.upper().startswith("HS"):
        raise HTTPException(
            status_code=500,
            detail="local token issuance requires an HMAC algorithm (HS256/HS384/HS512)",
        )
    return jwt.encode(payload, cfg.jwt_secret, algorithm=algorithm)
