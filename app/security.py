"""Localhost-only Host/Origin validation and Pure ASGI security headers."""

from __future__ import annotations

import os
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from starlette.datastructures import MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware

DEFAULT_HOSTS = ("127.0.0.1", "localhost")
DEFAULT_PORT = 8080
DOC_PATHS = frozenset({"/docs", "/redoc", "/docs/oauth2-redirect"})

HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "cross-origin-resource-policy": "same-origin",
}

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' blob: data:; media-src 'self' blob:; connect-src 'self'; "
    "font-src 'self'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'; object-src 'none'"
)


def normalize_origin(value: str) -> str:
    stripped = value.strip()
    parsed = urlsplit(stripped)
    port = parsed.port
    host = parsed.hostname
    if (
        parsed.scheme not in {"http", "https"}
        or not host
        or ":" in host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or "?" in stripped
        or "#" in stripped
    ):
        raise ValueError(f"Invalid origin: {value!r}")
    default = 80 if parsed.scheme == "http" else 443
    suffix = "" if port in {None, default} else f":{port}"
    return f"{parsed.scheme}://{host}{suffix}"


def resolve_trusted_origins(explicit: tuple[str, ...] | None = None) -> tuple[str, ...]:
    if explicit is None:
        configured = os.getenv("TRAFFIC_TRUSTED_ORIGINS", "").strip()
        if configured:
            explicit = tuple(item for item in configured.split(",") if item.strip())
        else:
            raw_port = os.getenv("TRAFFIC_PORT", str(DEFAULT_PORT)).strip()
            try:
                port = int(raw_port)
            except ValueError as exc:
                raise ValueError(
                    f"Invalid TRAFFIC_PORT {raw_port!r}: must be an integer between 1 and 65535."
                ) from exc
            if not 1 <= port <= 65535:
                raise ValueError(
                    f"Invalid TRAFFIC_PORT {raw_port!r}: must be an integer between 1 and 65535."
                )
            explicit = tuple(f"http://{host}:{port}" for host in DEFAULT_HOSTS)
    return tuple(dict.fromkeys(normalize_origin(item) for item in explicit))


def require_trusted_origin(request: Request) -> None:
    """Reject cross-origin state-changing requests (allows non-browser same-host test clients without Origin)."""
    origin = request.headers.get("origin")
    if origin is None:
        return
    try:
        normalized = normalize_origin(origin)
    except ValueError as exc:
        raise HTTPException(
            status_code=403,
            detail="Actions are only permitted from the local application UI.",
        ) from exc
    if normalized not in getattr(request.app.state, "trusted_origins", ()):
        raise HTTPException(status_code=403, detail="Actions are only permitted from the local application UI.")


class SecurityHeadersMiddleware:
    """Pure ASGI middleware (does not buffer responses, preserving MP4 HTTP Range streaming)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        with_csp = scope["path"] not in DOC_PATHS

        async def send_hardened(message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in HEADERS.items():
                    headers[name] = value
                if with_csp:
                    headers["content-security-policy"] = CSP
            await send(message)

        await self.app(scope, receive, send_hardened)


def harden(app: FastAPI, origins: tuple[str, ...] | None = None) -> None:
    resolved = resolve_trusted_origins(origins)
    app.state.trusted_origins = resolved
    hosts = sorted({urlsplit(origin).hostname for origin in resolved} | {"testserver"})
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts, www_redirect=False)
    app.add_middleware(SecurityHeadersMiddleware)
