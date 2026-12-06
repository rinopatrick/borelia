"""Bounded upload reading.

Starlette has no default request-body size limit and `UploadFile.read()` reads
the whole file into memory. A single authenticated caller could therefore pin a
worker with a multi-gigabyte upload. Every upload route goes through
`read_upload`, and a body-size middleware rejects declared oversized requests
before the route runs.
"""

from __future__ import annotations

import os

from fastapi import HTTPException, UploadFile
from starlette.responses import JSONResponse

CHUNK_SIZE = 1024 * 1024
DEFAULT_MAX_UPLOAD_BYTES = 256 * 1024 * 1024
DEFAULT_MAX_BODY_BYTES = 64 * 1024 * 1024


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)) or default)
    except ValueError:
        return default
    return value if value > 0 else default


def max_upload_bytes() -> int:
    return _env_int("BORELIA_MAX_UPLOAD_BYTES", DEFAULT_MAX_UPLOAD_BYTES)


def max_bulk_upload_bytes() -> int:
    return _env_int("BORELIA_MAX_BULK_UPLOAD_BYTES", max_upload_bytes())


def max_body_bytes() -> int:
    return _env_int("BORELIA_MAX_BODY_BYTES", DEFAULT_MAX_BODY_BYTES)


def _too_large(limit: int) -> HTTPException:
    return HTTPException(
        status_code=413,
        detail=f"upload exceeds the {limit} byte limit",
    )


async def read_upload(file: UploadFile, max_bytes: int | None = None) -> bytes:
    limit = max_upload_bytes() if max_bytes is None else max_bytes
    declared = getattr(file, "size", None)
    if declared is not None and int(declared) > limit:
        raise _too_large(limit)

    buffer = bytearray()
    while True:
        chunk = await file.read(CHUNK_SIZE)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > limit:
            raise _too_large(limit)
    return bytes(buffer)


class _BodyTooLarge(HTTPException):
    def __init__(self, limit: int):
        super().__init__(
            status_code=413,
            detail=f"request body exceeds the {limit} byte limit",
        )


class BodySizeLimitMiddleware:
    """Pure-ASGI streaming request-body cap for both declared and chunked bodies."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "")
        if method not in {"POST", "PUT", "PATCH"} or not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return

        content_type = ""
        declared = ""
        for raw_name, raw_value in scope.get("headers") or ():
            name = raw_name.decode("latin-1").lower()
            if name == "content-type":
                content_type = raw_value.decode("latin-1").lower()
            elif name == "content-length":
                declared = raw_value.decode("latin-1").strip()

        limit = max_upload_bytes() if content_type.startswith("multipart/") else max_body_bytes()
        if declared:
            try:
                size = int(declared)
            except ValueError:
                size = 0
            if size > limit:
                resp = JSONResponse(
                    status_code=413,
                    content={"detail": f"request body exceeds the {limit} byte limit"},
                )
                await resp(scope, receive, send)
                return

        received = 0
        exceeded = False
        response_started = False

        async def limited_receive():
            nonlocal received, exceeded
            message = await receive()
            if message.get("type") == "http.request":
                body = message.get("body") or b""
                received += len(body)
                if received > limit:
                    exceeded = True
                    raise _BodyTooLarge(limit)
            return message

        async def guarded_send(message):
            nonlocal response_started
            if exceeded and not response_started:
                return
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except BaseException:
            if exceeded and not response_started:
                resp = JSONResponse(
                    status_code=413,
                    content={"detail": f"request body exceeds the {limit} byte limit"},
                )
                await resp(scope, receive, send)
                return
            raise

        if exceeded and not response_started:
            resp = JSONResponse(
                status_code=413,
                content={"detail": f"request body exceeds the {limit} byte limit"},
            )
            await resp(scope, receive, send)
