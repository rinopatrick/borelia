"""Durable, multi-worker background job registry.

A job is a JSON-serialisable `(type, payload)` pair persisted in jobs.json or
the shared database backend. Handlers register themselves by type at import
time. Any worker can claim a queued job, and startup/reaper recovery requeues
jobs orphaned by a crash up to MAX_ATTEMPTS before moving them to dead_letter.
"""

from __future__ import annotations

import datetime
import json
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

try:
    from filelock import interprocess_lock
except ImportError:
    from backend.filelock import interprocess_lock

try:
    from deps import sanitize_json
    from timeutils import utcnow
except ImportError:
    from backend.deps import sanitize_json
    from backend.timeutils import utcnow

try:
    from well_state import ARTIFACT_DIR
except ImportError:
    from backend.well_state import ARTIFACT_DIR

_EXECUTOR_LOCK = threading.Lock()
JOB_EXECUTOR: ThreadPoolExecutor | None = ThreadPoolExecutor(max_workers=4, thread_name_prefix="borelia-job")
JOBS_FILE = os.path.join(ARTIFACT_DIR, "jobs.json")
JOBS_LOCK = threading.Lock()
JOBS: dict[str, dict] = {}
HANDLERS: dict[str, Callable[[dict[str, Any], str], Any]] = {}
HANDLERS_LOCK = threading.Lock()
WORKER_ID = f"{os.getpid()}:{uuid.uuid4().hex[:8]}"
STALE_SECONDS = int(os.getenv("BORELIA_JOB_STALE_SECONDS", "900") or 900)
MAX_ATTEMPTS = int(os.getenv("BORELIA_JOB_MAX_ATTEMPTS", "3") or 3)
QUEUED_STALE_SECONDS = int(
    os.getenv("BORELIA_JOB_QUEUED_STALE_SECONDS", str(min(STALE_SECONDS, 120))) or min(STALE_SECONDS, 120)
)
_REAPER_STOP = threading.Event()
_REAPER_THREAD: threading.Thread | None = None


def _get_executor() -> ThreadPoolExecutor:
    global JOB_EXECUTOR
    with _EXECUTOR_LOCK:
        if JOB_EXECUTOR is None or getattr(JOB_EXECUTOR, "_shutdown", False):
            JOB_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="borelia-job")
        return JOB_EXECUTOR


def _db_enabled() -> bool:
    try:
        from state_backend import enabled
    except ImportError:
        from backend.state_backend import enabled
    return enabled()


def _load_jobs_file() -> dict[str, dict]:
    if not os.path.exists(JOBS_FILE):
        return {}
    try:
        with open(JOBS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_jobs_file(jobs_data: dict[str, dict]) -> None:
    os.makedirs(os.path.dirname(JOBS_FILE), exist_ok=True)
    tmp_path = JOBS_FILE + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(sanitize_json(jobs_data), f, indent=2)
    os.replace(tmp_path, JOBS_FILE)


def utc_now_iso() -> str:
    return utcnow().isoformat() + "Z"


def _mutate_jobs(fn):
    with JOBS_LOCK, interprocess_lock(JOBS_FILE):
        jobs = _load_jobs_file()
        result = fn(jobs)
        _save_jobs_file(jobs)
        JOBS.clear()
        JOBS.update(jobs)
        return result


def register_handler(job_type: str, handler: Callable[[dict[str, Any], str], Any]) -> None:
    with HANDLERS_LOCK:
        HANDLERS[job_type] = handler


def create_job(job_type: str, payload: dict[str, Any] | None = None) -> str:
    job_id = f"job_{uuid.uuid4().hex[:12]}"
    if _db_enabled():
        try:
            from state_backend import create_job as db_create_job
        except ImportError:
            from backend.state_backend import create_job as db_create_job
        db_create_job(job_id, job_type, payload or {}, utc_now_iso())
        return job_id

    def _add(jobs):
        jobs[job_id] = {
            "id": job_id,
            "type": job_type,
            "payload": payload or {},
            "status": "queued",
            "progress": 0,
            "result": None,
            "error": None,
            "attempts": 0,
            "worker_id": None,
            "started_at": None,
            "finished_at": None,
            "created_at": utc_now_iso(),
        }
        return job_id

    return _mutate_jobs(_add)


def update_job(job_id: str, *, expected_worker_id: str | None = None, **fields) -> bool:
    if _db_enabled():
        try:
            from state_backend import update_job as db_update_job
        except ImportError:
            from backend.state_backend import update_job as db_update_job
        return db_update_job(job_id, expected_worker_id=expected_worker_id, **fields)

    def _update(jobs):
        job = jobs.get(job_id)
        if not job:
            return False
        if expected_worker_id is not None and job.get("worker_id") != expected_worker_id:
            return False
        job.update(fields)
        return True

    return bool(_mutate_jobs(_update))


def get_job(job_id: str) -> dict | None:
    if _db_enabled():
        try:
            from state_backend import get_job as db_get_job
        except ImportError:
            from backend.state_backend import get_job as db_get_job
        return db_get_job(job_id)
    with JOBS_LOCK, interprocess_lock(JOBS_FILE):
        jobs = _load_jobs_file()
        job = jobs.get(job_id)
        return dict(job) if job else None


def list_jobs() -> list[dict]:
    if _db_enabled():
        try:
            from state_backend import list_jobs as db_list_jobs
        except ImportError:
            from backend.state_backend import list_jobs as db_list_jobs
        return db_list_jobs()
    with JOBS_LOCK, interprocess_lock(JOBS_FILE):
        jobs = _load_jobs_file()
        return [dict(j) for j in jobs.values()]


def _parse_ts(value: str | None) -> datetime.datetime | None:
    if not value:
        return None
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _age_seconds(value: str | None) -> float | None:
    ts = _parse_ts(value)
    if ts is None:
        return None
    now = utcnow()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=datetime.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    return (now - ts).total_seconds()


def _is_stale(job: dict) -> bool:
    age = _age_seconds(job.get("started_at"))
    return True if age is None else age > STALE_SECONDS


def _is_queued_stale(job: dict) -> bool:
    age = _age_seconds(job.get("created_at"))
    return True if age is None else age > QUEUED_STALE_SECONDS


def _claim(job_id: str) -> dict | None:
    if _db_enabled():
        try:
            from state_backend import claim_job
        except ImportError:
            from backend.state_backend import claim_job
        return claim_job(job_id, WORKER_ID, STALE_SECONDS, max_attempts=MAX_ATTEMPTS)

    def _apply(jobs):
        job = jobs.get(job_id)
        if not job:
            return None
        status = job.get("status")
        if status == "running" and not _is_stale(job):
            return None
        if status not in {"queued", "running", "retrying"}:
            return None
        attempts = int(job.get("attempts", 0))
        if attempts >= MAX_ATTEMPTS:
            job["status"] = "dead_letter"
            job["error"] = f"exceeded max attempts ({MAX_ATTEMPTS})"
            job["finished_at"] = utc_now_iso()
            return None
        job["status"] = "running"
        job["worker_id"] = WORKER_ID
        job["attempts"] = attempts + 1
        job["started_at"] = utc_now_iso()
        job["finished_at"] = None
        job["error"] = None
        return dict(job)

    return _mutate_jobs(_apply)


def _execute(job_id: str) -> None:
    job = _claim(job_id)
    if job is None:
        return
    job_type = str(job.get("type") or "")
    with HANDLERS_LOCK:
        handler = HANDLERS.get(job_type)
    if handler is None:
        update_job(
            job_id,
            expected_worker_id=WORKER_ID,
            status="failed",
            error=f"no handler for {job_type}",
            finished_at=utc_now_iso(),
        )
        return
    try:
        result = handler(job.get("payload") or {}, job_id)
    except Exception as exc:
        update_job(
            job_id,
            expected_worker_id=WORKER_ID,
            status="failed",
            progress=100,
            error=str(exc),
            finished_at=utc_now_iso(),
        )
    else:
        update_job(
            job_id,
            expected_worker_id=WORKER_ID,
            status="done",
            progress=100,
            result=result,
            finished_at=utc_now_iso(),
        )


def submit_job(job_type: str, payload: dict[str, Any] | None = None) -> str:
    """Persist a job, then hand it to the local executor."""
    job_id = create_job(job_type, payload)
    _get_executor().submit(_execute, job_id)
    return job_id


def _requeue(job_id: str, *, include_fresh_queued: bool = True) -> bool:
    if _db_enabled():
        try:
            from state_backend import requeue_job
        except ImportError:
            from backend.state_backend import requeue_job
        if requeue_job(
            job_id,
            STALE_SECONDS,
            include_fresh_queued=include_fresh_queued,
            queued_stale_seconds=QUEUED_STALE_SECONDS,
            max_attempts=MAX_ATTEMPTS,
        ):
            _get_executor().submit(_execute, job_id)
            return True
        return False

    def _apply(jobs):
        job = jobs.get(job_id)
        if not job:
            return False
        status = job.get("status")
        attempts = int(job.get("attempts", 0))
        if status == "running" and _is_stale(job) and attempts >= MAX_ATTEMPTS:
            job["status"] = "dead_letter"
            job["error"] = f"exceeded max attempts ({MAX_ATTEMPTS})"
            job["finished_at"] = utc_now_iso()
            return False
        if attempts >= MAX_ATTEMPTS:
            return False
        if status == "queued" and (include_fresh_queued or _is_queued_stale(job)):
            return True
        if status == "running" and _is_stale(job):
            job["status"] = "queued"
            job["worker_id"] = None
            job["started_at"] = None
            job["finished_at"] = None
            return True
        return False

    if _mutate_jobs(_apply):
        _get_executor().submit(_execute, job_id)
        return True
    return False


def recover_jobs(*, include_fresh_queued: bool = True) -> int:
    """Requeue jobs orphaned by a crash (or left queued at shutdown)."""
    if _db_enabled():
        try:
            from state_backend import recoverable_job_ids
        except ImportError:
            from backend.state_backend import recoverable_job_ids
        ids = recoverable_job_ids(
            STALE_SECONDS,
            include_fresh_queued=include_fresh_queued,
            queued_stale_seconds=QUEUED_STALE_SECONDS,
        )
        recovered = 0
        for job_id in ids:
            if _requeue(job_id, include_fresh_queued=include_fresh_queued):
                recovered += 1
        return recovered

    recovered = 0
    for job in list_jobs():
        status = job.get("status")
        is_candidate = (
            (status == "queued" and (include_fresh_queued or _is_queued_stale(job)))
            or (status == "running" and _is_stale(job))
        )
        if is_candidate and _requeue(job["id"], include_fresh_queued=include_fresh_queued):
            recovered += 1
    return recovered


def purge_old_jobs(max_age_seconds: int = 604800) -> int:
    """Remove completed/failed/dead-letter jobs older than `max_age_seconds`."""
    if _db_enabled():
        try:
            from state_backend import purge_old_jobs as db_purge_old_jobs
        except ImportError:
            from backend.state_backend import purge_old_jobs as db_purge_old_jobs
        return db_purge_old_jobs(max_age_seconds)

    cutoff = max(1, int(max_age_seconds))

    def _purge(jobs: dict[str, dict]) -> int:
        to_delete: list[str] = []
        for jid, job in jobs.items():
            if job.get("status") not in {"done", "failed", "dead_letter"}:
                continue
            age = _age_seconds(job.get("finished_at") or job.get("created_at"))
            if age is not None and age > cutoff:
                to_delete.append(jid)
        for jid in to_delete:
            jobs.pop(jid, None)
        return len(to_delete)

    return int(_mutate_jobs(_purge))


def _reaper_loop() -> None:
    while not _REAPER_STOP.wait(60):
        try:
            recover_jobs(include_fresh_queued=False)
        except Exception:
            pass


def startup_jobs() -> None:
    global _REAPER_THREAD
    _REAPER_STOP.clear()
    _get_executor()
    if _REAPER_THREAD is None or not _REAPER_THREAD.is_alive():
        _REAPER_THREAD = threading.Thread(target=_reaper_loop, name="borelia-job-reaper", daemon=True)
        _REAPER_THREAD.start()


def shutdown_jobs(wait: bool = True) -> None:
    global JOB_EXECUTOR, _REAPER_THREAD
    _REAPER_STOP.set()
    with _EXECUTOR_LOCK:
        ex = JOB_EXECUTOR
        JOB_EXECUTOR = None
    if ex is not None:
        ex.shutdown(wait=wait, cancel_futures=False)
    if wait and _REAPER_THREAD is not None and _REAPER_THREAD.is_alive():
        _REAPER_THREAD.join(timeout=1.0)
    _REAPER_THREAD = None


startup_jobs()
