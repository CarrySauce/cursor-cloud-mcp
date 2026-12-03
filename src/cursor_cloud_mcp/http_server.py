"""MCP Streamable HTTP transport.

``cursor-cloud-mcp`` with no arguments stays on stdio and uses ``CURSOR_API_KEY``.
``cursor-cloud-mcp http`` listens here. The legacy SSE-only transport is not served.

Each HTTP request's ``Authorization: Bearer`` value is the Cursor API key for the
upstream calls that request makes. The host does not need ``CURSOR_API_KEY`` or
``CURSOR_MCP_HTTP_TOKEN``. A missing bearer is rejected. The value is not logged.
"""

import logging
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp, Receive, Scope, Send
from uvicorn.config import LOGGING_CONFIG
from uvicorn.logging import AccessFormatter, DefaultFormatter

from cursor_cloud_mcp import redaction
from cursor_cloud_mcp.config import Settings, load_settings
from cursor_cloud_mcp.server import _configure_logging, build_server

logger = logging.getLogger(__name__)

# Single MCP endpoint. POST is the client channel; GET opens the SSE stream where the
# negotiated revision uses one (handshake-era sessions). Protocol 2026-07-28 answers GET
# with 405 and carries SSE on the POST when a response must stream.
HTTP_MCP_PATH = "/mcp"

_UNAUTHORIZED = b'{"error":"unauthorized","message":"Bearer token is missing."}'
_FORBIDDEN_ORIGIN = b'{"error":"forbidden","message":"Origin is not allowed."}'
# Loopback names a browser or a local client puts in Origin. [::1] is the IPv6 form of 127.0.0.1.
_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
_LOOPBACK_SCHEMES = ("http", "https")


class RedactingUvicornDefault(DefaultFormatter):
    """Uvicorn's stderr formatter, passed through the process redaction registry."""

    def format(self, record: logging.LogRecord) -> str:
        return redaction.redact(super().format(record))

    def formatException(self, ei: object) -> str:
        return redaction.redact(super().formatException(ei))  # type: ignore[arg-type]


class RedactingUvicornAccess(AccessFormatter):
    """Access lines go to stderr. The query string is dropped so a credential there is not logged."""

    def format(self, record: logging.LogRecord) -> str:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 5 and isinstance(args[2], str) and "?" in args[2]:
            path, _query, _rest = args[2].partition("?")
            record.args = (args[0], args[1], path, *args[3:])
        return redaction.redact(super().format(record))


class BearerTokenMiddleware:
    """Require a bearer on every HTTP request and mask it before the MCP app runs.

    The value is the Cursor API key for that request. It is not compared to a
    host secret, not logged, and not copied into the response. A missing bearer
    never opens a session.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if not _origin_allowed(scope):
            # The raw Origin is not logged: a caller can put anything in that header.
            logger.info("http_origin_rejected method=%s path=%s", scope.get("method", ""), scope.get("path", ""))
            await _forbidden_origin(send)
            return
        presented = _single_bearer(scope)
        if presented is None:
            # Path only: the query string is where a caller might have placed the credential.
            logger.info("http_auth_rejected method=%s path=%s", scope.get("method", ""), scope.get("path", ""))
            await _unauthorized(send)
            return
        redaction.register(presented)
        await self.app(scope, receive, send)


def run_http() -> None:
    """Listen for Streamable HTTP. Writes nothing to stdout. Does not require a host key."""
    settings = load_settings()
    _configure_logging(settings)
    problem = settings.http_bind_error
    if problem is not None:
        logger.error("%s", problem)
        raise SystemExit(1)
    logger.info(
        "streamable_http_listen host=%s port=%s path=%s",
        settings.http_host,
        settings.http_port,
        HTTP_MCP_PATH,
    )
    config = uvicorn.Config(
        http_app(settings),
        host=settings.http_host,
        port=settings.http_port,
        log_level=settings.log_level.lower(),
        log_config=_stderr_log_config(),
        access_log=True,
        use_colors=False,
    )
    uvicorn.Server(config).run()


def http_app(
    settings: Settings,
    *,
    transport: Any = None,
    download_transport: Any = None,
) -> BearerTokenMiddleware:
    """ASGI app. ``transport`` is for tests; a request's bearer is the Cursor key."""
    server = build_server(settings, transport=transport, download_transport=download_transport)
    # SDK Streamable HTTP app: POST, GET SSE on handshake-era sessions, DELETE to end one.
    # Origin policy is this process's. The SDK host allow-list would refuse a tunnel Host.
    app = server.streamable_http_app(
        streamable_http_path=HTTP_MCP_PATH,
        host=settings.http_host,
        transport_security=_transport_security(),
    )
    return BearerTokenMiddleware(app)


def _transport_security() -> TransportSecuritySettings:
    """Leave the SDK host allow-list off. Origin is enforced in :func:`_origin_allowed`.

    The SDK list is only ``http://localhost:*``, so it rejects ``http://localhost`` and
    ``http://127.0.0.1``. It also rejects a tunnel that preserves the public Host
    (``ds-proxy.plex.pet`` on the existing cloudflared forward). A missing Origin stays
    allowed. Every other Origin is refused before a session is opened.
    """
    return TransportSecuritySettings(enable_dns_rebinding_protection=False)


def _stderr_log_config() -> dict[str, Any]:
    """Uvicorn's logging config, with both handlers on stderr and redaction applied."""
    config: dict[str, Any] = {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {
                "()": "cursor_cloud_mcp.http_server.RedactingUvicornDefault",
                "fmt": LOGGING_CONFIG["formatters"]["default"]["fmt"],
                "use_colors": False,
            },
            "access": {
                "()": "cursor_cloud_mcp.http_server.RedactingUvicornAccess",
                "fmt": LOGGING_CONFIG["formatters"]["access"]["fmt"],
                "use_colors": False,
            },
        },
        "handlers": {
            "default": {
                "formatter": "default",
                "class": "logging.StreamHandler",
                "stream": "ext://sys.stderr",
            },
            "access": {
                "formatter": "access",
                "class": "logging.StreamHandler",
                "stream": "ext://sys.stderr",
            },
        },
        "loggers": {
            "uvicorn": {"handlers": ["default"], "level": "INFO", "propagate": False},
            "uvicorn.error": {"level": "INFO"},
            "uvicorn.access": {"handlers": ["access"], "level": "INFO", "propagate": False},
        },
    }
    return config


def _origin_allowed(scope: Scope) -> bool:
    """True when Origin is absent or is loopback http(s) on any port.

    ``http://localhost`` and ``http://127.0.0.1`` have no explicit port; the SDK's
    ``:*`` pattern does not match those. A repeated Origin header is refused.
    """
    values = [value for name, value in scope.get("headers", ()) if name == b"origin"]
    if not values:
        return True
    if len(values) != 1:
        return False
    return _loopback_origin(values[0].decode("latin-1"))


def _loopback_origin(value: str) -> bool:
    if value == "" or any(char.isspace() for char in value):
        return value == ""
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in _LOOPBACK_SCHEMES:
        return False
    if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("",):
        return False
    host = parsed.hostname
    if host not in _LOOPBACK_HOSTS:
        return False
    return port is None or 1 <= port <= 65535


def bearer_from_headers(headers: Mapping[str, str]) -> str | None:
    """The single bearer credential in ``headers``, or None when it is missing or not a bearer."""
    found = [value for key, value in headers.items() if key.lower() == "authorization"]
    if len(found) != 1:
        return None
    return _bearer_value(found[0])


def _single_bearer(scope: Scope) -> str | None:
    """The bearer credential, or None when the header is missing, repeated, or not Bearer."""
    values = [value for name, value in scope.get("headers", ()) if name == b"authorization"]
    if len(values) != 1:
        return None
    return _bearer_value(values[0].decode("latin-1"))


def _bearer_value(text: str) -> str | None:
    scheme, separator, rest = text.partition(" ")
    if separator != " " or scheme.lower() != "bearer":
        return None
    token = rest.strip(" ")
    if token == "" or any(char.isspace() for char in token):
        return None
    return token


async def _unauthorized(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"www-authenticate", b'Bearer error="invalid_token"'),
                (b"content-length", str(len(_UNAUTHORIZED)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": _UNAUTHORIZED})


async def _forbidden_origin(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 403,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(_FORBIDDEN_ORIGIN)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": _FORBIDDEN_ORIGIN})
