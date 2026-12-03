"""MCP Streamable HTTP transport, protected by a bearer token.

``cursor-cloud-mcp`` with no arguments stays on stdio. ``cursor-cloud-mcp http``
listens here. The legacy SSE-only transport (``/sse`` plus ``/messages/``) is not served.

The token is ``CURSOR_MCP_HTTP_TOKEN``. A static bearer is not an OAuth authorization
server, so this does not advertise OAuth metadata or accept a token from the query string.
"""

import hashlib
import hmac
import logging
from typing import Any

import uvicorn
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

_UNAUTHORIZED = b'{"error":"unauthorized","message":"Bearer token is missing or rejected."}'


class RedactingUvicornDefault(DefaultFormatter):
    """Uvicorn's stderr formatter, passed through the process redaction registry."""

    def format(self, record: logging.LogRecord) -> str:
        return redaction.redact(super().format(record))

    def formatException(self, ei: object) -> str:
        return redaction.redact(super().formatException(ei))  # type: ignore[arg-type]


class RedactingUvicornAccess(AccessFormatter):
    """Access lines go to stderr, with the same redaction as the rest of the process."""

    def format(self, record: logging.LogRecord) -> str:
        return redaction.redact(super().format(record))


class BearerTokenMiddleware:
    """Reject every HTTP request whose bearer token does not match the configured one.

    The check runs before the MCP application, so a rejected request never opens a
    session. The presented credential is not logged and is not copied into the response.
    """

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if not _authorization_matches(scope, self._token):
            # Path only: the query string is where a caller might have placed the credential.
            logger.info("http_auth_rejected method=%s path=%s", scope.get("method", ""), scope.get("path", ""))
            await _unauthorized(send)
            return
        await self.app(scope, receive, send)


def run_http() -> None:
    """Listen for Streamable HTTP. Writes nothing to stdout. Refuses to listen without a token."""
    settings = load_settings()
    _configure_logging(settings)
    token = settings.http_token
    problem = _listen_error(settings)
    if problem is not None or token is None:
        logger.error("%s", problem or "CURSOR_MCP_HTTP_TOKEN is not set.")
        raise SystemExit(1)
    logger.info(
        "streamable_http_listen host=%s port=%s path=%s",
        settings.http_host,
        settings.http_port,
        HTTP_MCP_PATH,
    )
    config = uvicorn.Config(
        _http_app(settings, token),
        host=settings.http_host,
        port=settings.http_port,
        log_level=settings.log_level.lower(),
        log_config=_stderr_log_config(),
        access_log=True,
        use_colors=False,
    )
    uvicorn.Server(config).run()


def _http_app(settings: Settings, token: str) -> BearerTokenMiddleware:
    server = build_server(settings)
    # SDK Streamable HTTP app: POST, GET SSE on handshake-era sessions, DELETE to end one.
    app = server.streamable_http_app(streamable_http_path=HTTP_MCP_PATH, host=settings.http_host)
    return BearerTokenMiddleware(app, token)


def _listen_error(settings: Settings) -> str | None:
    problems: list[str] = []
    if settings.http_token_error:
        problems.append(settings.http_token_error)
    elif settings.http_token is None:
        problems.append(
            "CURSOR_MCP_HTTP_TOKEN is not set. The HTTP transport refuses to listen without a bearer token."
        )
    if settings.http_bind_error:
        problems.append(settings.http_bind_error)
    if not problems:
        return None
    return " ".join(problems)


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


def _authorization_matches(scope: Scope, expected: str) -> bool:
    presented = _single_bearer(scope)
    if presented is None:
        return False
    return _tokens_match(presented, expected)


def _single_bearer(scope: Scope) -> str | None:
    """The bearer credential, or None when the header is missing, repeated, or not Bearer."""
    values = [value for name, value in scope.get("headers", ()) if name == b"authorization"]
    if len(values) != 1:
        return None
    text = values[0].decode("latin-1")
    scheme, separator, rest = text.partition(" ")
    if separator != " " or scheme.lower() != "bearer":
        return None
    token = rest.strip(" ")
    if token == "" or any(char.isspace() for char in token):
        return None
    return token


def _tokens_match(presented: str, expected: str) -> bool:
    """Compare digests so the check does not return early on a length mismatch."""
    return hmac.compare_digest(
        hashlib.sha256(presented.encode("utf-8")).digest(),
        hashlib.sha256(expected.encode("utf-8")).digest(),
    )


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
