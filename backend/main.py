"""Borelia — Oil & Gas Well Log Viewer."""
from contextlib import asynccontextmanager, nullcontext
import hashlib
import json
import logging
import os
import threading
import time
import traceback
import uuid

import numpy as np
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.routing import Match, Route


def _enforce_rename_policy() -> None:
    """Fail fast when stale GEOLOG_ env vars are present (breaking 1.0 rename)."""
    stale = sorted(k for k in os.environ if k.startswith("GEOLOG_"))
    if stale:
        raise RuntimeError(
            "Stale GEOLOG_ env vars present (%s); rename every GEOLOG_* to BORELIA_* "
            "per docs/UPGRADE_1_0.md" % ", ".join(stale)
        )


# Validate environment before Borelia submodule imports/schema bootstrap so stale vars abort before touching the DB.
_enforce_rename_policy()

try:
    from timeutils import utcnow
except ImportError:
    from backend.timeutils import utcnow

try:
    from audit import append_audit_entry
    from deps import (
        SafeJSONResponse,
        require_role,
        require_viewer,
    )
    from validation import pick_typed
    from jobs import (
        get_job as _get_job,
        list_jobs as _list_jobs,
        purge_old_jobs,
        recover_jobs as _recover_jobs,
        shutdown_jobs,
        startup_jobs,
    )
    from observability import flush_metrics, purge_stale_metric_files, record_audit_failure, record_request, shutdown_metrics
    from schema import bootstrap_schema, db_advisory_lock
    from version import __api_version__, __version__
    from well_state import SnapshotHistoryUnavailable, get_well_lock as _get_well_lock
    from routers.audit import router as audit_router
    from routers.core import router as core_router
    from routers.geomechanics import router as geomechanics_router
    from routers.image_logs import router as image_logs_router
    from routers.interop import router as interop_router
    from routers.correlation import CROSS_WELL_PREVIEW_PATH, router as corr_router
    from routers.log_runs import router as log_runs_router
    from routers.nmr import router as nmr_router
    from routers.ops import router as ops_router
    from routers.projects import router as projects_router
    from routers.qc import router as qc_router
    from routers.reports import router as reports_router
    from routers.templates import router as templates_router
    from routers.units import router as units_router
    from routers.users import router as users_router
    from routers.wells import router as wells_router
    from routers.wells_uploads import router as wells_uploads_router
    from routers.wells_data import router as wells_data_router
    from routers.wells_exports import router as wells_exports_router
    from routers.wells_compute import router as wells_compute_router
    from routers.wells_analytics import router as wells_analytics_router
    from routers.wells_source_rock import router as wells_source_rock_router
    from routers.wells_seismic_tie import router as wells_seismic_tie_router
    from routers.petro_uncertainty import router as petro_uncertainty_router
    from routers.prospects import router as prospects_router
    from routers.structure import router as structure_router
    from routers.fence import router as fence_router
    from routers.map import router as map_router
    from routers.migration import router as migration_router
    from routers.seismic import router as seismic_router
    from routers.wedge import router as wedge_router
    from routers.report_templates import router as report_templates_router
    from routers.velocity import router as velocity_router
    from routers.zonation import router as zonation_router
except ImportError:
    from backend.audit import append_audit_entry
    from backend.deps import (
        SafeJSONResponse,
        require_role,
        require_viewer,
    )
    from backend.validation import pick_typed
    from backend.jobs import (
        get_job as _get_job,
        list_jobs as _list_jobs,
        purge_old_jobs,
        recover_jobs as _recover_jobs,
        shutdown_jobs,
        startup_jobs,
    )
    from backend.observability import flush_metrics, purge_stale_metric_files, record_audit_failure, record_request, shutdown_metrics
    from backend.schema import bootstrap_schema, db_advisory_lock
    from backend.version import __api_version__, __version__
    from backend.well_state import SnapshotHistoryUnavailable, get_well_lock as _get_well_lock
    from backend.routers.audit import router as audit_router
    from backend.routers.core import router as core_router
    from backend.routers.geomechanics import router as geomechanics_router
    from backend.routers.image_logs import router as image_logs_router
    from backend.routers.interop import router as interop_router
    from backend.routers.correlation import CROSS_WELL_PREVIEW_PATH, router as corr_router
    from backend.routers.log_runs import router as log_runs_router
    from backend.routers.nmr import router as nmr_router
    from backend.routers.ops import router as ops_router
    from backend.routers.projects import router as projects_router
    from backend.routers.qc import router as qc_router
    from backend.routers.reports import router as reports_router
    from backend.routers.templates import router as templates_router
    from backend.routers.units import router as units_router
    from backend.routers.users import router as users_router
    from backend.routers.wells import router as wells_router
    from backend.routers.wells_uploads import router as wells_uploads_router
    from backend.routers.wells_data import router as wells_data_router
    from backend.routers.wells_exports import router as wells_exports_router
    from backend.routers.wells_compute import router as wells_compute_router
    from backend.routers.wells_analytics import router as wells_analytics_router
    from backend.routers.wells_source_rock import router as wells_source_rock_router
    from backend.routers.wells_seismic_tie import router as wells_seismic_tie_router
    from backend.routers.petro_uncertainty import router as petro_uncertainty_router
    from backend.routers.prospects import router as prospects_router
    from backend.routers.structure import router as structure_router
    from backend.routers.fence import router as fence_router
    from backend.routers.map import router as map_router
    from backend.routers.migration import router as migration_router
    from backend.routers.seismic import router as seismic_router
    from backend.routers.wedge import router as wedge_router
    from backend.routers.report_templates import router as report_templates_router
    from backend.routers.velocity import router as velocity_router
    from backend.routers.zonation import router as zonation_router




try:
    from database import SessionLocal, get_db
    from las_parser import CURVE_TRACKS, LASParser
    from models import (
        Annotation,
        CompletionData,
        CorrelationMarker,
        CorrelationProfile,
        CurveData,
        FormationTop,
        LogRun,
        Project,
        User,
        Well,
    )
    from security import (
        DEV_ENVIRONMENTS,
        ROLE_RANK,
        AuthConfig,
        consume_ws_ticket,
        current_env,
        is_token_revoked,
        purge_expired_revoked_tokens,
        resolve_auth_context,
        role_from_request,
        sync_file_secrets,
    )
    from state_backend import enabled as _db_state_enabled, purge_expired_rate_limits
    from api_version import APIVersionAliasMiddleware
    from error_reporting import report_exception
    from tracing import setup_tracing, shutdown_tracing
    from uploads import BodySizeLimitMiddleware
    from acl import ProjectAccessMiddleware, can_access_well, require_project_access, require_well_access, request_role, request_subject, visible_project_ids
except ImportError:
    from backend.database import SessionLocal, get_db
    from backend.las_parser import CURVE_TRACKS, LASParser
    from backend.models import (
        Annotation,
        CompletionData,
        CorrelationMarker,
        CorrelationProfile,
        CurveData,
        FormationTop,
        LogRun,
        Project,
        User,
        Well,
    )
    from backend.security import (
        DEV_ENVIRONMENTS,
        ROLE_RANK,
        AuthConfig,
        consume_ws_ticket,
        current_env,
        is_token_revoked,
        purge_expired_revoked_tokens,
        resolve_auth_context,
        role_from_request,
        sync_file_secrets,
    )
    from backend.state_backend import enabled as _db_state_enabled, purge_expired_rate_limits
    from backend.api_version import APIVersionAliasMiddleware
    from backend.error_reporting import report_exception
    from backend.tracing import setup_tracing, shutdown_tracing
    from backend.uploads import BodySizeLimitMiddleware
    from backend.acl import ProjectAccessMiddleware, can_access_well, require_project_access, require_well_access, request_role, request_subject, visible_project_ids

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("borelia")


def _enforce_secrets_source_policy() -> None:
    """Fail fast in non-dev environments when secrets source is not configured."""
    env = (os.getenv("BORELIA_ENV") or os.getenv("ENV") or "dev").strip().lower()
    secrets_source = (os.getenv("BORELIA_SECRETS_SOURCE") or "").strip()
    strict = (os.getenv("BORELIA_ENFORCE_SECRETS_SOURCE", "true") or "true").strip().lower() in {"1", "true", "yes", "on"}
    if not strict:
        return
    if env in DEV_ENVIRONMENTS:
        return
    if not secrets_source:
        raise RuntimeError("BORELIA_SECRETS_SOURCE is required for non-dev environments")


# Schema is owned by Alembic. Dev/test migrate here; production must run
# `alembic upgrade head` as a deploy step and only verifies at startup.
bootstrap_schema()











_env = current_env()
_docs_enabled = _env in {"dev", "local", "test", "ci"} or (
    (os.getenv("BORELIA_ENABLE_DOCS") or "").strip().lower() in {"1", "true", "yes", "on"}
)

_RETENTION_STOP = threading.Event()
_RETENTION_THREAD: threading.Thread | None = None


def run_retention_sweep() -> dict[str, int]:
    """Purge expired revoked tokens, rate-limit rows, old jobs, and stale metric files."""
    tokens = purge_expired_revoked_tokens()
    rate_limits = purge_expired_rate_limits() if _db_state_enabled() else 0
    jobs_purged = purge_old_jobs()
    metric_files = purge_stale_metric_files()
    return {
        "revoked_tokens": int(tokens),
        "rate_limits": int(rate_limits),
        "jobs": int(jobs_purged),
        "metric_files": int(metric_files),
    }


def _retention_loop() -> None:
    while not _RETENTION_STOP.wait(3600):
        try:
            run_retention_sweep()
        except Exception:
            logger.debug("Retention sweep failed", exc_info=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _RETENTION_THREAD
    startup_jobs()
    _startup_security_guards()
    _auto_seed()
    _RETENTION_STOP.clear()
    if _RETENTION_THREAD is None or not _RETENTION_THREAD.is_alive():
        _RETENTION_THREAD = threading.Thread(
            target=_retention_loop, name="borelia-retention-gc", daemon=True
        )
        _RETENTION_THREAD.start()
    try:
        yield
    finally:
        _RETENTION_STOP.set()
        if _RETENTION_THREAD is not None and _RETENTION_THREAD.is_alive():
            _RETENTION_THREAD.join(timeout=1.0)
        _RETENTION_THREAD = None
        shutdown_jobs(wait=True)
        try:
            flush_metrics()
        except Exception:
            pass
        shutdown_metrics(wait=True)
        _shutdown_security_guards()


app = FastAPI(
    title="Borelia",
    description="Oil & Gas Well Log Viewer",
    version=__version__,
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
    default_response_class=SafeJSONResponse,
    lifespan=lifespan,
)


@app.exception_handler(RequestValidationError)
async def _request_validation_error_handler(request: Request, exc: RequestValidationError):
    """Return a JSON-safe 422.

    FastAPI's default handler echoes the offending input, and Starlette serialises
    responses with `allow_nan=False`. A client sending `{"x": Infinity}` therefore
    turned a 422 into a 500, on every endpoint with a Pydantic body model.
    """
    return SafeJSONResponse(status_code=422, content={"detail": exc.errors()})


@app.exception_handler(SnapshotHistoryUnavailable)
async def _snapshot_history_unavailable_handler(request: Request, exc: SnapshotHistoryUnavailable):
    logger.error("Snapshot history unavailable: %s", exc)
    return SafeJSONResponse(status_code=503, content={"detail": "Snapshot history is unavailable"})


app.include_router(qc_router)
app.include_router(core_router)
app.include_router(geomechanics_router)
app.include_router(image_logs_router)
app.include_router(interop_router)
app.include_router(corr_router)
app.include_router(zonation_router)
app.include_router(units_router)
app.include_router(templates_router)
app.include_router(reports_router)
app.include_router(users_router)
app.include_router(log_runs_router)
app.include_router(nmr_router)
app.include_router(projects_router)
app.include_router(audit_router)
app.include_router(ops_router)
app.include_router(wells_router)
app.include_router(wells_uploads_router)
app.include_router(wells_data_router)
app.include_router(wells_exports_router)
app.include_router(wells_compute_router)
app.include_router(wells_analytics_router)
app.include_router(wells_source_rock_router)
app.include_router(wells_seismic_tie_router)
app.include_router(petro_uncertainty_router)
app.include_router(prospects_router)
app.include_router(structure_router)
app.include_router(fence_router)
app.include_router(map_router)
app.include_router(migration_router)
app.include_router(seismic_router)
app.include_router(wedge_router)
app.include_router(report_templates_router)
app.include_router(velocity_router)






AUTH_CONFIG = AuthConfig.from_env()
if AUTH_CONFIG.mode == "header":
    logger.warning(
        "AUTH_MODE=header (trusted client header, BORELIA_ENV=%s). "
        "Use AUTH_MODE=jwt for any shared or public deployment.",
        current_env(),
    )


# Kept as an alias: existing call sites in this module use the private name.
_require_role = require_role

class DynamicCORSMiddleware:
    """Pure-ASGI dynamic CORS wrapper reading BORELIA_CORS_ORIGINS safely."""

    def __init__(self, app):
        self.app = app
        self._cached_raw: str | None = None
        self._cached_cors = None

    def _cors(self):
        raw = os.getenv("BORELIA_CORS_ORIGINS") or ""
        if raw != self._cached_raw:
            origins = [o.strip() for o in raw.split(",") if o.strip() and o.strip() != "*"]
            self._cached_raw = raw
            self._cached_cors = (
                CORSMiddleware(
                    self.app,
                    allow_origins=origins,
                    allow_credentials=True,
                    allow_methods=["*"],
                    allow_headers=["*"],
                )
                if origins
                else None
            )
        return self._cached_cors

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        cors = self._cors()
        if cors is None:
            await self.app(scope, receive, send)
            return
        await cors(scope, receive, send)










def _extract_trace_id_from_traceparent(traceparent: str) -> str:
    raw = (traceparent or "").strip()
    parts = raw.split("-")
    if len(parts) != 4:
        return ""
    trace_id = parts[1].strip().lower()
    if len(trace_id) != 32:
        return ""
    if not all(ch in "0123456789abcdef" for ch in trace_id):
        return ""
    return trace_id


class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        raw_rid = (request.headers.get("X-Request-ID") or "").replace("\r", "").replace("\n", "").strip()
        raw_rid = "".join(ch for ch in raw_rid if ch >= " " and ch != "\x7f")
        request_id = raw_rid[:64] if raw_rid else uuid.uuid4().hex[:16]
        trace_id = _extract_trace_id_from_traceparent(request.headers.get("traceparent", ""))
        request.state.request_id = request_id
        request.state.trace_id = trace_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        if trace_id:
            response.headers["X-Trace-ID"] = trace_id
        return response


# Paths that must work before a caller has a token: login, health checks, docs,
# and the bundled SPA/static assets. Everything else under /api still requires
# auth in jwt mode.
PUBLIC_PATHS = frozenset({
    "/api/health",
    "/api/version",
    "/api/users/token",
    "/api/users/refresh",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
    "/openapi.json",
    "/favicon.ico",
})

def _is_public_request(request: Request) -> bool:
    path = request.url.path
    if request.method == "OPTIONS":
        return True
    if path in PUBLIC_PATHS or path.startswith("/static/"):
        return True
    # The SPA shell and its non-API assets carry no data by themselves.
    return request.method in {"GET", "HEAD"} and not path.startswith("/api/")

class AuthContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if _is_public_request(request):
            return await call_next(request)
        sync_file_secrets(AUTH_CONFIG)
        try:
            auth_ctx = resolve_auth_context(request, AUTH_CONFIG)
        except HTTPException as e:
            return SafeJSONResponse(status_code=e.status_code, content={"detail": e.detail})
        if auth_ctx.source == "jwt":
            claims = auth_ctx.claims or {}
            if is_token_revoked(
                claims.get("jti"),
                subject=auth_ctx.subject,
                iat=claims.get("iat"),
                iat_ns=claims.get("iat_ns"),
            ):
                return SafeJSONResponse(status_code=401, content={"detail": "token revoked"})
        request.state.user_role = auth_ctx.role
        request.state.auth_subject = auth_ctx.subject
        request.state.auth_source = auth_ctx.source
        request.state.auth_claims = auth_ctx.claims
        return await call_next(request)


def _https_required() -> bool:
    raw = (os.getenv("BORELIA_REQUIRE_HTTPS") or os.getenv("BORELIA_FORCE_HTTPS") or "false").strip().lower()
    return raw in {"1", "true", "yes", "on"}

class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Optional HTTPS redirect plus baseline response hardening headers."""

    async def dispatch(self, request: Request, call_next):
        if (
            _https_required()
            and request.url.scheme != "https"
            and request.method not in {"OPTIONS"}
            and request.url.path != "/api/health"
        ):
            allowed_raw = (os.getenv("BORELIA_ALLOWED_HOSTS") or "").strip()
            if allowed_raw:
                allowed = {h.strip().lower() for h in allowed_raw.split(",") if h.strip()}
                req_host = (request.url.hostname or "").lower()
                if req_host not in allowed:
                    return SafeJSONResponse(status_code=400, content={"detail": "Untrusted host header"})
            return RedirectResponse(str(request.url.replace(scheme="https")), status_code=308)

        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        response.headers.setdefault(
            "Content-Security-Policy",
            (
                "default-src 'self'; "
                "script-src 'self'; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com data:; "
                "img-src 'self' data: blob:; "
                "connect-src 'self'; "
                "worker-src 'self' blob:; "
                "object-src 'none'; "
                "base-uri 'self'; "
                "frame-ancestors 'none'; "
                "form-action 'self'"
            ),
        )
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        response.headers.setdefault("X-API-Version", __api_version__)
        if request.url.scheme == "https":
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

class RequestMetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        method = request.method.upper()
        status = str(getattr(response, "status_code", 0))

        # Counters live in backend/observability.py: the /api/ops routes read the
        # same state, so it cannot live in this module.
        record_request(
            method=method,
            path=request.url.path,
            status=int(status) if status.isdigit() else 0,
            elapsed_ms=elapsed_ms,
            request_id=str(getattr(request.state, "request_id", "") or ""),
            trace_id=str(getattr(request.state, "trace_id", "") or ""),
        )

        logger.info(json.dumps({
            "event": "http_request",
            "request_id": str(getattr(request.state, "request_id", "") or ""),
            "trace_id": str(getattr(request.state, "trace_id", "") or ""),
            "method": method,
            "path": request.url.path,
            "status": int(status),
            "latency_ms": round(elapsed_ms, 2),
        }, ensure_ascii=False))
        return response


class RBACWriteGuardMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if _is_public_request(request):
            return await call_next(request)
        method = request.method.upper()
        path = request.url.path
        if method in {"POST", "PUT", "PATCH", "DELETE"} and path.startswith("/api/"):
            role = role_from_request(request)
            parts = [p for p in path.split("/") if p]

            # Keep POST queries narrowly scoped to avoid covering writes.
            viewer_safe_post = path == CROSS_WELL_PREVIEW_PATH or (
                path.startswith("/api/log-runs/") and path.endswith(("/data", "/data-decimated"))
            )
            is_member_delete = (
                method == "DELETE"
                and len(parts) == 5
                and parts[0] == "api"
                and parts[1] in {"projects", "wells"}
                and parts[2].isdigit()
                and parts[3] == "members"
            )

            # Admin-only paths (structural/destructive)
            admin_exact_post = {"/api/projects/", "/api/wells/"}
            admin_prefixes = ("/api/users",)

            required = "interpreter"
            if path in admin_exact_post and method == "POST":
                required = "admin"
            elif path in {"/api/users/token", "/api/users/revoke", "/api/users/ws-ticket"}:
                required = "viewer"
            elif any(path.startswith(p) for p in admin_prefixes):
                required = "admin"
            elif method == "DELETE" and not is_member_delete:
                required = "admin"
            elif method == "POST" and viewer_safe_post:
                required = "viewer"

            if ROLE_RANK.get(role, 0) < ROLE_RANK.get(required, 99):
                return SafeJSONResponse(status_code=403, content={"detail": f"{required} role required"})

            # Interpretation lock enforcement (admins can override)
            # Lock applies to writes under /api/wells/{wid}/... and /api/log-runs/{lr_id}/...
            if role != "admin":
                wid = None
                if len(parts) >= 3 and parts[0] == "api" and parts[1] == "wells":
                    try:
                        wid = int(parts[2])
                    except Exception:
                        wid = None
                elif (
                    len(parts) >= 3
                    and parts[0] == "api"
                    and parts[1] == "log-runs"
                    and not (method == "POST" and viewer_safe_post)
                ):
                    try:
                        lr_id = int(parts[2])
                    except Exception:
                        lr_id = None
                    if lr_id is not None:
                        _lock_db = SessionLocal()
                        try:
                            _lr = _lock_db.query(LogRun.well_id).filter(LogRun.id == lr_id).first()
                            if _lr is not None:
                                wid = int(_lr[0])
                        finally:
                            _lock_db.close()
                if wid is not None:
                    # allow snapshot/lock metadata operations while locked
                    allow_when_locked = (
                        f"/api/wells/{wid}/snapshots",
                        f"/api/wells/{wid}/lock-status",
                    )
                    if not any(path.startswith(p) for p in allow_when_locked):
                        lock = _get_well_lock(wid)
                        if lock.get("locked", False):
                            return SafeJSONResponse(
                                status_code=423,
                                content={
                                    "detail": "well is locked by approved snapshot",
                                    "locked": True,
                                    "lock": lock,
                                },
                            )

        return await call_next(request)


class ErrorLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        try:
            response = await call_next(request)
            return response
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Unhandled error on {request.method} {request.url.path}: {e}")
            logger.debug(traceback.format_exc())
            try:
                report_exception(request, e)
            except Exception:
                logger.debug("error webhook dispatch failed", exc_info=True)
            return SafeJSONResponse(
                status_code=500,
                content={"detail": "internal error"},
            )


class ImmutableAuditTrailMiddleware(BaseHTTPMiddleware):
    """Append-only provenance records for successful auth-critical writes."""
    async def dispatch(self, request: Request, call_next):
        if _is_public_request(request):
            return await call_next(request)
        method = request.method.upper()
        path = request.url.path
        if method not in {"POST", "PUT", "PATCH", "DELETE"} or not path.startswith("/api/"):
            return await call_next(request)

        # This exact POST does not change state; do not persist submitted
        # survey data or create a misleading write audit record for a preview.
        if method == "POST" and path == CROSS_WELL_PREVIEW_PATH:
            return await call_next(request)

        # Resolve well_id / project_id before call_next so DELETEs still record parent scope.
        well_id = None
        project_id = None
        parts = [p for p in path.split("/") if p]
        try:
            if len(parts) >= 3 and parts[0] == "api" and parts[1] == "wells":
                well_id = int(parts[2])
            elif len(parts) >= 3 and parts[0] == "api" and parts[1] == "projects":
                project_id = int(parts[2])
            elif len(parts) >= 3 and parts[0] == "api" and parts[1] == "log-runs":
                lr_id = int(parts[2])
                _lookup_db = SessionLocal()
                try:
                    _lr = _lookup_db.query(LogRun.well_id).filter(LogRun.id == lr_id).first()
                    if _lr is not None:
                        well_id = int(_lr[0])
                finally:
                    _lookup_db.close()
        except Exception:
            pass

        if well_id is not None and project_id is None:
            _lookup_db = SessionLocal()
            try:
                _w = _lookup_db.query(Well.project_id).filter(Well.id == well_id).first()
                if _w is not None:
                    project_id = int(_w[0])
            except Exception:
                pass
            finally:
                _lookup_db.close()

        # Uploads and very large JSON bodies are not copied into the audit
        # middleware: buffering them here would defeat the upload limit and
        # double peak memory for every write.
        content_type = (request.headers.get("content-type") or "").lower()
        declared = (request.headers.get("content-length") or "").strip()
        try:
            declared_size = int(declared) if declared else 0
        except ValueError:
            declared_size = 0
        if content_type.startswith("multipart/") or declared_size > 1024 * 1024:
            body = b""
        else:
            body = await request.body()
        response = await call_next(request)

        # log only successful/accepted writes (exclude auth failures)
        if response.status_code >= 400:
            return response

        role = (getattr(request.state, "user_role", None) or "viewer").strip().lower()
        subject = (getattr(request.state, "auth_subject", None) or "").strip()
        request_id = str(getattr(request.state, "request_id", "") or request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16])[:64]
        payload_hash = hashlib.sha256(body).hexdigest() if body else ""

        db = SessionLocal()
        try:
            # Shared with log_audit(), so the two writers cannot compute the
            # chain differently. The read-previous-hash and insert happen under
            # a lock inside append_audit_entry.
            append_audit_entry(
                db,
                action=f"write:{method.lower()}",
                entity_type="api",
                well_id=well_id,
                project_id=project_id,
                details=path,
                request_id=request_id,
                subject=subject,
                role=role,
                method=method,
                path=path,
                status_code=int(response.status_code),
                payload_hash=payload_hash,
            )
        except Exception as exc:
            db.rollback()
            logger.error(
                "Audit trail persistence failed for %s %s (request_id=%s): %s",
                method,
                path,
                request_id,
                exc,
                exc_info=True,
            )
            record_audit_failure()
            response.headers["X-Audit-Status"] = "failed"
        finally:
            db.close()

        return response

app.add_middleware(RBACWriteGuardMiddleware)
app.add_middleware(ImmutableAuditTrailMiddleware)
app.add_middleware(ProjectAccessMiddleware)
app.add_middleware(AuthContextMiddleware)
app.add_middleware(ErrorLoggingMiddleware)
app.add_middleware(RequestMetricsMiddleware)
app.add_middleware(RequestIdMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=1000)
# Rewrite /api/v1 -> /api before routing; response header reports v1.
app.add_middleware(APIVersionAliasMiddleware)
# Streaming body limit before auth or audit work.
app.add_middleware(BodySizeLimitMiddleware)
# Outermost: attach CORS headers on all responses (including 401/403/413).
app.add_middleware(DynamicCORSMiddleware)

# Optional OpenTelemetry instrumentation; a no-op unless enabled and installed.
setup_tracing(app)


def _shutdown_security_guards():
    shutdown_tracing()


def _startup_security_guards():
    _enforce_rename_policy()
    _enforce_secrets_source_policy()
    raw_cors = [o.strip() for o in (os.getenv("BORELIA_CORS_ORIGINS") or "").split(",") if o.strip()]
    if "*" in raw_cors:
        raise RuntimeError("BORELIA_CORS_ORIGINS cannot contain wildcard '*' when credentials are enabled")
    if current_env() not in DEV_ENVIRONMENTS and AUTH_CONFIG.mode == "jwt":
        sync_file_secrets(AUTH_CONFIG)
        if not (AUTH_CONFIG.jwt_secret or AUTH_CONFIG.jwt_public_key or AUTH_CONFIG.jwt_jwks_url):
            raise RuntimeError(
                "jwt auth misconfigured in non-dev env: set AUTH_JWT_SECRET, AUTH_JWT_PUBLIC_KEY, or AUTH_JWT_JWKS_URL"
            )
        if (
            AUTH_CONFIG.jwt_secret
            and not AUTH_CONFIG.jwt_public_key
            and not AUTH_CONFIG.jwt_jwks_url
            and len(AUTH_CONFIG.jwt_secret.encode("utf-8")) < 32
        ):
            raise RuntimeError("AUTH_JWT_SECRET must be at least 32 bytes in non-dev environments")
    try:
        recovered = _recover_jobs()
        if recovered:
            logger.info("Recovered %d unfinished background job(s)", recovered)
    except Exception:
        logger.exception("Background job recovery failed")


# ─── Demo seed (startup + tests) ────────────────────────────
def seed_demo_data(db: Session = None) -> bool:
    """Seed demo data when the database is empty. Returns True if it seeded.

    Output is ASCII-only on purpose: this runs during startup and the Windows
    console codepage (cp1252) cannot encode emoji, which aborted startup.
    """
    owns_session = db is None
    lock_ctx = (
        db_advisory_lock(0x424F52454C494102, "demo-seed.lock", timeout=60.0)
        if owns_session
        else nullcontext()
    )
    with lock_ctx:
        session = db if db is not None else SessionLocal()
        try:
            if session.query(Project).count() > 0:
                return False  # Already seeded

            # Find demo LAS file (try multiple paths for Docker compat)
            _here = os.path.dirname(os.path.abspath(__file__))
            demo_paths = [
                os.path.join(_here, "demo.las"),
                os.path.join(_here, "..", "data", "hawkins_01.las"),
                os.path.join(_here, "data", "hawkins_01.las"),
            ]
            demo_las = next((p for p in demo_paths if os.path.isfile(p)), None)
            if not demo_las:
                print("[seed] no demo LAS found, skipping")
                return False

            las = LASParser.parse_file(demo_las)
            fname = os.path.basename(demo_las)

            proj = Project(name="Demo Field Study", field_name="Demo Field", operator="Borelia Demo", country="US")
            session.add(proj)
            session.flush()

            # ── Helper: create a well + log run + curves from LAS data ──
            def _seed_well(name, uwi, operator, depth_offset=0.0, tops_offset=0.0):
                well = Well(
                    project_id=proj.id, name=name, uwi=uwi,
                    operator=operator, total_depth=las.well.stop + depth_offset,
                    depth_unit="FT",
                )
                session.add(well)
                session.flush()

                curves_def = [{"mnemonic": c.mnemonic, "unit": c.unit, "description": c.description} for c in las.curves]
                lr = LogRun(
                    well_id=well.id, run_number=1, filename=fname,
                    las_version=las.version,
                    start_depth=las.well.start + depth_offset,
                    stop_depth=las.well.stop + depth_offset,
                    step=las.well.step, null_value=las.well.null,
                    num_points=len(las.depth),
                    curves_json=json.dumps(curves_def),
                )
                session.add(lr)
                session.flush()

                for curve in las.curves:
                    arr = las.data.get(curve.mnemonic)
                    if arr is not None:
                        valid = arr[~np.isnan(arr)]
                        session.add(CurveData(
                            log_run_id=lr.id, mnemonic=curve.mnemonic,
                            unit=curve.unit, description=curve.description,
                            num_points=len(arr),
                            min_value=float(np.min(valid)) if len(valid) else None,
                            max_value=float(np.max(valid)) if len(valid) else None,
                            data_binary=arr.tobytes(),
                        ))

                # Formation tops (offset for structural dip between wells)
                tops_data = [
                    ("Formation A", las.well.start + (las.well.stop - las.well.start) * 0.15 + tops_offset, "#e74c3c", "Sandstone"),
                    ("Formation B", las.well.start + (las.well.stop - las.well.start) * 0.45 + tops_offset, "#3498db", "Limestone"),
                    ("Formation C", las.well.start + (las.well.stop - las.well.start) * 0.75 + tops_offset, "#2ecc71", "Shale"),
                ]
                for tname, depth, color, lith in tops_data:
                    session.add(FormationTop(well_id=well.id, formation_name=tname, depth=depth, color=color, lithology=lith))

                return well, len(las.curves), len(las.depth), len(tops_data)

            # Well 1: reference well
            w1, nc1, np1, nt1 = _seed_well(
                name=las.well.well_name or "DEMO-01",
                uwi=las.well.uwi or "00-000-00000",
                operator=las.well.operator or "Borelia Demo",
            )
            # Well 2: offset well (25 ft structural dip, for correlation demo)
            w2, nc2, np2, nt2 = _seed_well(
                name="DEMO-02", uwi="00-000-00001", operator="Borelia Demo",
                depth_offset=25.0, tops_offset=12.0,
            )

            session.commit()
            print(
                f"[seed] Auto-seeded: {w1.name} ({nc1} curves, {np1} pts), "
                f"{w2.name} ({nc2} curves, {np2} pts), {nt1} tops each"
            )
            return True
        except Exception as e:
            session.rollback()
            print(f"[seed] Auto-seed failed: {e}")
            return False
        finally:
            if owns_session:
                session.close()


def _auto_seed():
    """Seed demo data if database is empty. Gate behind BORELIA_ENABLE_DEMO_SEED=true."""
    if os.environ.get("BORELIA_ENABLE_DEMO_SEED", "false").lower() != "true":
        return
    seed_demo_data()


# ─── Health ───────────────────────────────────────────────────
@app.get("/api/health")
def health():
    return {"status": "ok", "app": "Borelia", "version": __version__}


@app.get("/api/version")
def api_version(request: Request):
    return {
        "app": "Borelia",
        "version": __version__,
        "api_version": getattr(request.state, "api_version", "v0"),
    }


# ─── Projects ─────────────────────────────────────────────────




# ─── Wells ────────────────────────────────────────────────────







# ─── LAS Upload ───────────────────────────────────────────────










# ─── Delete Log Run ─────────────────────────────────────────────


# ─── Log Run Diff (LAS comparison) ─────────────────────────────


# ─── Curve Data ───────────────────────────────────────────────








# ─── Formation Tops ───────────────────────────────────────────


@app.delete("/api/tops/{tid}", status_code=204)
def delete_top(tid: int, request: Request, db: Session = Depends(get_db)):
    t = db.query(FormationTop).filter(FormationTop.id == tid).first()
    if not t:
        raise HTTPException(404, "Formation top not found")
    require_well_access(db, request, t.well_id, write=True)
    db.delete(t)
    db.commit()


# ─── Zones (persisted) ─────────────────────────────────────────




# ─── Correlation Markers (persisted) ──────────────────────────
@app.get("/api/correlation-markers")
def list_correlation_markers(well_a_id: int, well_b_id: int, request: Request, db: Session = Depends(get_db)):
    require_well_access(db, request, well_a_id)
    require_well_access(db, request, well_b_id)
    q = db.query(CorrelationMarker).filter(
        ((CorrelationMarker.well_a_id == well_a_id) & (CorrelationMarker.well_b_id == well_b_id)) |
        ((CorrelationMarker.well_a_id == well_b_id) & (CorrelationMarker.well_b_id == well_a_id))
    ).order_by(CorrelationMarker.id.asc())
    rows = q.all()
    out = []
    for r in rows:
        if r.well_a_id == well_a_id:
            out.append({"aDepth": r.a_depth, "bDepth": r.b_depth, "id": r.id})
        else:
            out.append({"aDepth": r.b_depth, "bDepth": r.a_depth, "id": r.id})
    return out


@app.post("/api/correlation-markers", status_code=201)
def replace_correlation_markers(data: dict, request: Request, db: Session = Depends(get_db)):
    well_a_id_raw = data.get("well_a_id")
    well_b_id_raw = data.get("well_b_id")
    if well_a_id_raw is None or well_b_id_raw is None:
        raise HTTPException(400, "well_a_id and well_b_id are required")
    well_a_id = int(well_a_id_raw)
    well_b_id = int(well_b_id_raw)
    require_well_access(db, request, well_a_id, write=True)
    require_well_access(db, request, well_b_id, write=True)
    if role_from_request(request) != "admin":
        if _get_well_lock(well_a_id).get("locked") or _get_well_lock(well_b_id).get("locked"):
            raise HTTPException(423, "well is locked by approved snapshot")
    markers = data.get("markers", [])
    # Validate every marker before touching the database. The delete below runs
    # in the same transaction, so a bad marker would have rolled back — but
    # validating first means the client gets a 400 naming the field instead of a
    # 500, and no partially-applied replacement can ever be committed.
    prepared = []
    for index, m in enumerate(markers):
        try:
            a_depth = float(m.get("aDepth"))
            b_depth = float(m.get("bDepth"))
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=400,
                detail=f"markers[{index}] requires numeric aDepth and bDepth",
            )
        prepared.append((a_depth, b_depth, str(m.get("label", ""))))

    db.query(CorrelationMarker).filter(
        ((CorrelationMarker.well_a_id == well_a_id) & (CorrelationMarker.well_b_id == well_b_id)) |
        ((CorrelationMarker.well_a_id == well_b_id) & (CorrelationMarker.well_b_id == well_a_id))
    ).delete()
    for a_depth, b_depth, label in prepared:
        db.add(CorrelationMarker(
            well_a_id=well_a_id,
            well_b_id=well_b_id,
            a_depth=a_depth,
            b_depth=b_depth,
            label=label,
        ))
    db.commit()
    return {"status": "ok"}


# ─── Correlation Profile (shift/stretch per pair) ─────────────
@app.get("/api/correlation-profile")
def get_correlation_profile(well_a_id: int, well_b_id: int, request: Request, curve: str = "GR", db: Session = Depends(get_db)):
    require_well_access(db, request, well_a_id)
    require_well_access(db, request, well_b_id)
    p = db.query(CorrelationProfile).filter(
        ((CorrelationProfile.well_a_id == well_a_id) & (CorrelationProfile.well_b_id == well_b_id)) |
        ((CorrelationProfile.well_a_id == well_b_id) & (CorrelationProfile.well_b_id == well_a_id))
    ).order_by(CorrelationProfile.updated_at.desc()).first()
    if not p:
        return {"depth_shift": 0.0, "stretch": 1.0, "snap_to_tops": 1, "curve": curve}
    return {"depth_shift": p.depth_shift, "stretch": p.stretch, "snap_to_tops": p.snap_to_tops, "curve": p.curve}


@app.post("/api/correlation-profile", status_code=201)
def save_correlation_profile(data: dict, request: Request, db: Session = Depends(get_db)):
    well_a_id_raw = data.get("well_a_id")
    well_b_id_raw = data.get("well_b_id")
    if well_a_id_raw is None or well_b_id_raw is None:
        raise HTTPException(400, "well_a_id and well_b_id are required")
    well_a_id = int(well_a_id_raw)
    well_b_id = int(well_b_id_raw)
    require_well_access(db, request, well_a_id, write=True)
    require_well_access(db, request, well_b_id, write=True)
    if role_from_request(request) != "admin":
        if _get_well_lock(well_a_id).get("locked") or _get_well_lock(well_b_id).get("locked"):
            raise HTTPException(423, "well is locked by approved snapshot")
    existing = db.query(CorrelationProfile).filter(
        ((CorrelationProfile.well_a_id == well_a_id) & (CorrelationProfile.well_b_id == well_b_id)) |
        ((CorrelationProfile.well_a_id == well_b_id) & (CorrelationProfile.well_b_id == well_a_id))
    ).first()
    if existing:
        existing.depth_shift = float(data.get("depth_shift", 0))
        existing.stretch = float(data.get("stretch", 1))
        existing.snap_to_tops = int(data.get("snap_to_tops", 1))
        existing.curve = str(data.get("curve", "GR"))
    else:
        db.add(CorrelationProfile(
            well_a_id=well_a_id, well_b_id=well_b_id,
            curve=str(data.get("curve", "GR")),
            depth_shift=float(data.get("depth_shift", 0)),
            stretch=float(data.get("stretch", 1)),
            snap_to_tops=int(data.get("snap_to_tops", 1)),
        ))
    db.commit()
    return {"status": "ok"}


# ─── Formation Top Edit ──────────────────────────────────────
@app.put("/api/tops/{tid}")
def update_top(tid: int, data: dict, request: Request, db: Session = Depends(get_db)):
    t = db.query(FormationTop).filter(FormationTop.id == tid).first()
    if not t:
        raise HTTPException(404, "Formation top not found")
    require_well_access(db, request, t.well_id, write=True)
    if role_from_request(request) != "admin" and _get_well_lock(t.well_id).get("locked", False):
        raise HTTPException(423, "well is locked by approved snapshot")
    # Was a bare setattr loop: {"depth": "abc"} reached the FLOAT column and
    # {"depth": null} hit its NOT NULL constraint, both surfacing as 500.
    for field, value in pick_typed(
        data,
        strings=("formation_name", "color", "lithology", "notes", "depth_unit"),
        floats=("depth", "top_depth", "base_depth"),
        nullable=("top_depth", "base_depth"),
    ).items():
        setattr(t, field, value)
    db.commit()
    db.refresh(t)
    return {c.name: getattr(t, c.name) for c in FormationTop.__table__.columns}


# ─── Bulk Export ─────────────────────────────────────────────




















































# ─── Curve Metadata ───────────────────────────────────────────
@app.get("/api/curve-config")
def get_curve_config():
    """Return standard curve track configurations."""
    return CURVE_TRACKS



# GET /api/templates is served by backend/routers/templates.py. A second handler
# used to be registered here and was silently shadowed by the router's.




# ─── Petrophysics Parameters Persistence ──────────────────────






# ─── Sensitivity Analysis (Monte Carlo) ───────────────────────


# ─── Well Comparison (multi-well stats) ───────────────────────



# ─── Bulk LAS Upload ──────────────────────────────────────────


# ─── Depth Shift per Log Run ──────────────────────────────────





# ─── Annotations CRUD ────────────────────────────────────────




@app.delete("/api/annotations/{aid}")
def delete_annotation(aid: int, request: Request, db: Session = Depends(get_db)):
    ann = db.query(Annotation).filter(Annotation.id == aid).first()
    if not ann:
        raise HTTPException(404, "Annotation not found")
    require_well_access(db, request, ann.well_id, write=True)
    db.delete(ann)
    db.commit()
    return {"status": "ok"}


# ─── DST / RFT Pressure Data ──────────────────────────────────














@app.delete("/api/completion/{cid}")
def delete_completion_component(cid: int, request: Request, db: Session = Depends(get_db)):
    row = db.query(CompletionData).filter(CompletionData.id == cid).first()
    if not row:
        raise HTTPException(404, "Completion component not found")
    require_well_access(db, request, row.well_id, write=True)
    db.delete(row)
    db.commit()
    return {"status": "ok"}








# ─── Production Data ──────────────────────────────────────────
















# ─── Curve Alias/Mnemonic Remap ──────────────────────────────





# ─── Curve Splice/Merge ──────────────────────────────────────


# ─── Log Run List (for overlay/splice selection) ─────────────


# ─── Print-Ready Report ──────────────────────────────────────



# ─── Electrofacies / Rock Typing ──────────────────────────────


# ─── Despike / Smooth ────────────────────────────────────────


# ─── Depth Match (Auto Cross-Correlation) ────────────────────


# ─── Curve Override ──────────────────────────────────────────




# ─── Multi-well Strip Log Data ────────────────────────────────




# ─── Formation Top Auto-Pick ──────────────────────────────────


# ─── Save Auto-Picked Tops ───────────────────────────────────


# ─── CSV Data Import ──────────────────────────────────────────


# ─── Well Trajectory / Deviation Survey ──────────────────────






# ─── Stratigraphic Normalization ─────────────────────────────


# ─── Sprint 21: Professional Petrophysics / Plotting ─────────








# ─── Sprint 22: Buckles / Hingle / Curve Calculator ───────────






















# ─── Helper: Audit Log ────────────────────────────────────────


# ─── Audit Trail ──────────────────────────────────────────────
























# ─── Cross-Plot Matrix (multi-well) ──────────────────────────


# ─── Performance: Decimated Curve Data ────────────────────────


# ─── Sprint 27: Dual-Water Saturation Model ─────────────────


# ─── Sprint 27: Vcl Model Selector ──────────────────────────




# ══════════════════════════════════════════════════════════════
# Sprint 28: Professional Petrophysics Engine
# ══════════════════════════════════════════════════════════════









# ─── Sprint 27: Tornado Chart Data ──────────────────────────


# ─── Sprint 27: Core Calibration ────────────────────────────


# ─── Sprint 27: Enhanced QC with Auto-Fix ───────────────────


# ─── Inject audit logging into key endpoints ──────────────────
# Patch upload endpoint to log audit


# ─── Sprint 28: Multi-User Roles ─────────────────────────────
# /api/users routes moved to backend/routers/users.py


# ─── Sprint 28: Synthetic Seismogram ─────────────────────────








def _job_well_id(job: dict) -> int | None:
    payload = job.get("payload") or {}
    if payload.get("wid") is None:
        return None
    try:
        return int(payload["wid"])
    except (TypeError, ValueError):
        return None


def _job_project_id(db: Session, job: dict) -> int | None:
    payload = job.get("payload") or {}
    if payload.get("pid") is not None:
        try:
            return int(payload["pid"])
        except (TypeError, ValueError):
            return None
    if payload.get("wid") is not None:
        try:
            row = db.query(Well.project_id).filter(Well.id == int(payload["wid"])).first()
            return int(row[0]) if row else None
        except (TypeError, ValueError):
            return None
    return None


@app.get("/api/jobs/{job_id}")
def get_job_status(job_id: str, request: Request, _role: str = Depends(require_viewer)):
    job = _get_job(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    db = SessionLocal()
    try:
        well_id = _job_well_id(job)
        if well_id is not None:
            require_well_access(db, request, well_id)
        else:
            project_id = _job_project_id(db, job)
            if project_id is not None:
                require_project_access(db, request, project_id)
    finally:
        db.close()
    return job


@app.get("/api/jobs")
def list_jobs(request: Request, _role: str = Depends(require_viewer)):
    """List background jobs visible to the caller, newest first."""
    jobs = sorted(_list_jobs(), key=lambda j: j.get("created_at", ""), reverse=True)
    db = SessionLocal()
    try:
        all_ids = [row[0] for row in db.query(Project.id).all()]
        visible = visible_project_ids(db, request_subject(request), request_role(request), all_ids)
        if visible is not None:
            subject = request_subject(request)
            role = request_role(request)
            filtered = []
            for job in jobs:
                well_id = _job_well_id(job)
                if well_id is not None:
                    if can_access_well(db, well_id, subject, role):
                        filtered.append(job)
                elif _job_project_id(db, job) in visible:
                    filtered.append(job)
            jobs = filtered
    finally:
        db.close()
    return {"jobs": jobs, "total": len(jobs)}






































































































































@app.get("/api/regression/smoke")
def regression_smoke(db: Session = Depends(get_db), _role: str = Depends(require_viewer)):
    """One-click backend smoke regression for key app capabilities."""
    checks = []
    checks.append({"name": "projects_exist", "ok": db.query(Project).count() > 0})
    checks.append({"name": "wells_exist", "ok": db.query(Well).count() > 0})
    checks.append({"name": "log_runs_exist", "ok": db.query(LogRun).count() > 0})
    checks.append({"name": "curve_data_exist", "ok": db.query(CurveData).count() > 0})
    checks.append({"name": "users_table_access", "ok": db.query(User).count() >= 0})
    ok = all(c["ok"] for c in checks)
    return {"ok": ok, "checks": checks, "timestamp": utcnow().isoformat() + "Z"}


# (deduplicated) auto-pick-tops endpoint defined earlier in file

# ─── Sprint 28: Offset-Well Analog ──────────────────────────


# ─── Sprint 28: LAS Export with All Data ─────────────────────


# ─── Sprint 28: Image Log (FMI/OBI lite) ─────────────────────


# ─── Advanced Visualization: Multi-Well / Seismic Tie / Image Log / Formation Tester ───
@app.get("/api/well-compare")
def wells_compare(ids: str, request: Request, db: Session = Depends(get_db)):
    well_ids = []
    for token in str(ids or "").split(","):
        token = token.strip()
        if not token:
            continue
        try:
            well_ids.append(int(token))
        except Exception:
            continue
    well_ids = list(dict.fromkeys(well_ids))
    if len(well_ids) < 2:
        raise HTTPException(400, "Provide at least two well ids, e.g. ids=1,2")

    curve_pref = ["GR", "RT", "NPHI", "RHOB", "DT"]
    out = []
    for wid in well_ids:
        well = db.query(Well).filter(Well.id == wid).first()
        if not well:
            continue
        require_well_access(db, request, wid)
        lr = db.query(LogRun).filter(LogRun.well_id == wid).order_by(LogRun.num_points.desc()).first()
        if not lr:
            continue
        cds = db.query(CurveData).filter(CurveData.log_run_id == lr.id).all()
        cmap = {c.mnemonic: c for c in cds}
        dept_cd = cmap.get("DEPT") or cmap.get("DEPTH")
        if dept_cd:
            depth = np.frombuffer(dept_cd.data_binary, dtype=np.float64).copy()
        else:
            depth = np.linspace(float(lr.start_depth or 0.0), float(lr.stop_depth or 0.0), int(lr.num_points or 0))
        step = max(1, int(len(depth) / 1000))
        depth_s = depth[::step]
        curves = {}
        available = []
        for name in curve_pref:
            cd = cmap.get(name)
            if not cd:
                continue
            arr = np.frombuffer(cd.data_binary, dtype=np.float64).copy()
            n = min(len(arr), len(depth))
            if n <= 2:
                continue
            curves[name] = np.where(np.isnan(arr[:n:step]), None, arr[:n:step]).tolist()
            available.append(name)
        out.append({
            "well_id": wid,
            "well_name": well.name,
            "depth": np.where(np.isnan(depth_s), None, depth_s).tolist(),
            "curves": curves,
            "available_curves": available,
            "n_points": len(depth_s),
        })
    if len(out) < 2:
        raise HTTPException(404, "Could not prepare at least two wells with log data")
    return {"wells": out}










# ─── Feature 18: Client Handoff Bundle ─────────────────────


# ─── Real-Time Collaboration WebSocket ──────────────────────
import json as _json

class CollabRoom:
    """Manages WebSocket connections per well."""
    def __init__(self):
        self.connections: dict[str, list] = {}  # well_id -> [(ws, user_id, name, role)]

    async def connect(self, well_id: str, ws, user_id: str, name: str, role: str = "viewer"):
        await ws.accept()
        key = str(well_id)
        if key not in self.connections:
            self.connections[key] = []
        self.connections[key].append((ws, user_id, name, role))
        await self._broadcast_peers(key)

    async def disconnect(self, well_id: str, ws):
        key = str(well_id)
        if key in self.connections:
            remaining = [(w, uid, n, r) for w, uid, n, r in self.connections[key] if w is not ws]
            if remaining:
                self.connections[key] = remaining
                await self._broadcast_peers(key)
            else:
                self.connections.pop(key, None)

    async def broadcast(self, well_id: str, message: dict, exclude_ws=None):
        key = str(well_id)
        if key not in self.connections:
            return
        dead = []
        for ws, _uid, _name, _role in self.connections[key]:
            if ws is exclude_ws:
                continue
            try:
                await ws.send_text(_json.dumps(message))
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.connections[key] = [(w, uid, n, r) for w, uid, n, r in self.connections[key] if w is not ws]

    async def _broadcast_peers(self, key: str):
        if key not in self.connections:
            return
        users = [{"user_id": uid, "name": name, "role": role} for _, uid, name, role in self.connections[key]]
        msg = _json.dumps({"type": "peers", "users": users})
        dead = []
        for ws, _, _, _ in self.connections[key]:
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.connections[key] = [(w, uid, n, r) for w, uid, n, r in self.connections[key] if w is not ws]

collab_rooms = CollabRoom()

_MAX_WS_MESSAGE_BYTES = 65536


@app.websocket("/ws/collab/{well_id}")
async def websocket_collab(websocket: WebSocket, well_id: int):
    sync_file_secrets(AUTH_CONFIG)
    if websocket.query_params.get("token"):
        await websocket.close(code=1008)
        return
    ticket = (websocket.query_params.get("ticket") or "").strip()
    auth_header = websocket.headers.get("authorization") or ""
    bearer = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
    if ticket:
        consumed = consume_ws_ticket(ticket)
        if not consumed:
            await websocket.close(code=1008)
            return
        acl_subject, role = consumed
        user_id = acl_subject or websocket.query_params.get("user", f"anon_{id(websocket)}")
    elif AUTH_CONFIG.mode == "jwt":
        if not bearer:
            await websocket.close(code=1008)
            return
        class _AuthRequest:
            headers = {"Authorization": f"Bearer {bearer}"}
        try:
            auth_ctx = resolve_auth_context(_AuthRequest(), AUTH_CONFIG)
        except HTTPException:
            await websocket.close(code=1008)
            return
        claims = auth_ctx.claims or {}
        if is_token_revoked(
            claims.get("jti"),
            subject=auth_ctx.subject,
            iat=claims.get("iat"),
            iat_ns=claims.get("iat_ns"),
        ):
            await websocket.close(code=1008)
            return
        role = auth_ctx.role
        acl_subject = auth_ctx.subject or ""
        user_id = acl_subject or f"anon_{id(websocket)}"
    else:
        role = (websocket.headers.get(AUTH_CONFIG.header_role_name)
                or websocket.query_params.get("role") or "viewer").lower()
        role = role if role in ROLE_RANK else "viewer"
        user_id = websocket.query_params.get("user", f"anon_{id(websocket)}")
        acl_subject = "local"
    user_name = websocket.query_params.get("name", user_id)
    # WebSocket auth verifies the token/ticket and must verify well existence & ACL.
    db = SessionLocal()
    try:
        row = db.query(Well.project_id).filter(Well.id == well_id).first()
        if row is None:
            await websocket.close(code=1008)
            return
        if not can_access_well(db, well_id, acl_subject, role):
            await websocket.close(code=1008)
            return
    finally:
        db.close()
    await collab_rooms.connect(well_id, websocket, user_id, user_name, role)
    try:
        while True:
            data = await websocket.receive_text()
            if len(data.encode("utf-8")) > _MAX_WS_MESSAGE_BYTES:
                continue
            msg = _json.loads(data)
            if not isinstance(msg, dict):
                continue
            if str(msg.get("type") or "").strip().lower() == "peers":
                continue
            msg["user_id"] = user_id
            msg["name"] = user_name
            await collab_rooms.broadcast(well_id, msg, exclude_ws=websocket)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        await collab_rooms.disconnect(well_id, websocket)


# ─── Frontend Serving ─────────────────────────────────────────
frontend_dir = os.path.join(os.path.dirname(__file__), "..", "frontend")
if os.path.isdir(frontend_dir):
    app.mount("/static", StaticFiles(directory=frontend_dir), name="static")

_SPA_INDEX = os.path.join(frontend_dir, "index.html")


@app.get("/", include_in_schema=False)
def spa_root():
    if os.path.isfile(_SPA_INDEX):
        return FileResponse(_SPA_INDEX)
    raise HTTPException(404, "Frontend not found")


async def spa_catchall(request: Request):
    if os.path.isfile(_SPA_INDEX):
        return FileResponse(_SPA_INDEX)
    raise HTTPException(404, "Frontend not found")


class _SPARoute(Route):
    """Catch-all SPA route that yields to /api, /static and /ws routing and redirect_slashes."""

    def matches(self, scope):
        path = str(scope.get("path") or "")
        if path == "/api" or path.startswith(("/api/", "/static/", "/ws/")):
            return Match.NONE, {}
        return super().matches(scope)


app.router.routes.append(
    _SPARoute("/{full_path:path}", endpoint=spa_catchall, methods=["GET"], include_in_schema=False)
)
