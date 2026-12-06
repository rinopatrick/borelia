"""Small HTTP helpers shared by middleware, auth and upload paths."""

from __future__ import annotations

import ipaddress
import math
import os
import re
import socket
import urllib.parse
import urllib.request
from pathlib import Path

from fastapi import Request


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def trust_proxy_headers() -> bool:
    """Only honour X-Forwarded-* when an operator explicitly trusts the proxy.

    Trusting the header by default lets any direct client forge its source IP,
    which would defeat per-IP rate limiting.
    """
    return _truthy(os.getenv("BORELIA_TRUST_PROXY") or os.getenv("BORELIA_TRUST_PROXY_HEADERS"))


def trusted_proxy_hops() -> int:
    try:
        hops = int(os.getenv("BORELIA_TRUSTED_PROXY_HOPS", "1") or "1")
    except ValueError:
        return 1
    return max(1, hops)


def client_ip(request: Request) -> str:
    if trust_proxy_headers():
        forwarded = (request.headers.get("x-forwarded-for") or "").strip()
        if forwarded:
            hops = [part.strip() for part in forwarded.split(",") if part.strip()]
            if hops:
                idx = max(0, len(hops) - trusted_proxy_hops())
                return hops[idx]
        real_ip = (request.headers.get("x-real-ip") or "").strip()
        if real_ip:
            return real_ip
    return request.client.host if request.client else "unknown"


def request_subject(request: Request) -> str:
    """Stable ACL subject for the request.

    JWT callers use their `sub`; only the trusted-header dev shim falls back to
    a single local subject. An empty JWT subject is never treated as a member.
    """
    subject = str(getattr(request.state, "auth_subject", "") or "").strip()
    if subject:
        return subject
    if str(getattr(request.state, "auth_source", "") or "").strip().lower() == "jwt":
        return ""
    return "local"


def _allow_private_outbound() -> bool:
    return _truthy(os.getenv("BORELIA_ALLOW_PRIVATE_OUTBOUND"))


def _is_global_ip(ip_obj) -> bool:
    return bool(
        ip_obj.is_global
        and not ip_obj.is_private
        and not ip_obj.is_loopback
        and not ip_obj.is_link_local
        and not ip_obj.is_reserved
        and not ip_obj.is_multicast
        and not ip_obj.is_unspecified
    )


def validate_outbound_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate an outbound HTTP(S) URL against SSRF targets."""
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("Outbound URL is empty")
    parsed = urllib.parse.urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported outbound URL scheme: {scheme or 'none'}")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Outbound URL missing hostname")

    if not _allow_private_outbound():
        if host in {"localhost", "ip6-localhost", "ip6-loopback"} or host.endswith(
            (".localhost", ".local", ".internal")
        ):
            raise ValueError("Outbound URL points to a disallowed local host")
        try:
            ip_obj = ipaddress.ip_address(host.split("%")[0])
        except ValueError:
            ip_obj = None
        if ip_obj is not None:
            if not _is_global_ip(ip_obj):
                raise ValueError("Outbound URL resolves to a disallowed non-public IP")
        elif resolve_dns:
            port = parsed.port or (443 if scheme == "https" else 80)
            try:
                infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except OSError as exc:
                raise ValueError(f"Outbound DNS lookup failed: {exc}") from exc
            if not infos:
                raise ValueError("Outbound host did not resolve")
            for info in infos:
                addr_text = str(info[4][0]).split("%")[0]
                resolved_ip = ipaddress.ip_address(addr_text)
                if not _is_global_ip(resolved_ip):
                    raise ValueError("Outbound URL resolved to a disallowed non-public IP")
    return raw


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        validate_outbound_url(target, resolve_dns=True)
        return super().redirect_request(req, fp, code, msg, headers, target)


def safe_urlopen(req_or_url, *, timeout: float = 10.0, context=None):
    """Open an outbound HTTP(S) request after validating URL and redirect targets."""
    target = req_or_url.full_url if hasattr(req_or_url, "full_url") else str(req_or_url)
    validate_outbound_url(target, resolve_dns=True)
    handlers: list[urllib.request.BaseHandler] = [_SafeRedirectHandler()]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    opener = urllib.request.build_opener(*handlers)
    return opener.open(req_or_url, timeout=timeout)


def sanitize_filename(name: str, default: str = "export") -> str:
    """Return a traversal-free, Content-Disposition-safe filename token."""
    raw = str(name or "").replace("\\", "_").replace("/", "_")
    while ".." in raw:
        raw = raw.replace("..", "_")
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._-")
    return cleaned[:120] or default


def csv_safe_cell(value) -> str:
    """Neutralize spreadsheet formula payloads while preserving numeric values."""
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    text = str(value)
    if not text:
        return ""
    if text[0] in {"=", "+", "-", "@", "\t", "\r"}:
        try:
            num = float(text)
            if math.isfinite(num):
                return text
        except ValueError:
            pass
        return "'" + text
    return text


def ensure_within_dir(path_str: str, base_dir: str | Path) -> Path:
    """Resolve `path_str` inside `base_dir` and reject directory escapes."""
    raw = str(path_str or "").strip()
    if not raw or "\x00" in raw:
        raise ValueError("empty path")
    base_str = os.path.realpath(os.fspath(base_dir))
    base_prefix = base_str if base_str.endswith(os.sep) else base_str + os.sep
    fullpath = os.path.normpath(os.path.join(base_str, raw))
    if not fullpath.startswith(base_prefix):
        raise ValueError("path escapes allowed directory")
    resolved = os.path.realpath(fullpath)
    if not resolved.startswith(base_prefix):
        raise ValueError("path escapes allowed directory")
    return Path(resolved)


def unlink_artifact_files(paths, base_dir: str | Path) -> None:
    """Best-effort delete artifact files constrained within `base_dir`."""
    for raw in paths or ():
        if not raw:
            continue
        try:
            safe_path = ensure_within_dir(str(raw), base_dir)
            safe_path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass

