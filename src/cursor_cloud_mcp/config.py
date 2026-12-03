"""Configuration read only from the process environment."""

import os
import re
from dataclasses import dataclass, field

API_BASE = "https://api.cursor.com"
PROMPT_MAX_CHARS = 100_000
NAME_MAX_CHARS = 100
RESULT_DEFAULT_LIMIT = 12_000
RESULT_MAX_LIMIT = 20_000
DEFAULT_DEADLINE_SECONDS = 40.0
REPOSITORIES_DEADLINE_SECONDS = 90.0
CREATE_DEADLINE_SECONDS = 90.0
# Absolute budgets per tool call: reads, re-reads and pauses included.
TOOL_BUDGET_SECONDS = 45.0
CREATE_TOOL_BUDGET_SECONDS = 95.0
CANCEL_TOOL_BUDGET_SECONDS = 45.0
# A mutation is not sent if less than this time remains (or half of its timeout).
MUTATION_MIN_SECONDS = 5.0
REPOSITORY_CACHE_TTL_SECONDS = 300.0
MODEL_CACHE_TTL_SECONDS = 600.0
# Which agents are a Project's coordinator: short, so a Project created in the web app shows up quickly.
PROJECT_COORDINATOR_CACHE_TTL_SECONDS = 60.0
PROJECT_COORDINATOR_MAX_PAGES = 5
# The marker is best effort: its read never holds a tool longer than this.
PROJECT_COORDINATOR_MAX_SECONDS = 8.0
MAX_RESPONSE_BYTES = 8_000_000
STREAM_MAX_BYTES = 1_000_000
ARTIFACT_MAX_BYTES = 5_000_000
EVENT_TEXT_MAX_CHARS = 500
# cursor_read_run_events: the caller may widen the tool args/result text, within this bound.
TOOL_OUTPUT_MAX_CHARS = 4000
# Total tool text rendered by one cursor_read_run_events call; reaching it sets truncated and
# leaves the cursor on the last event actually returned.
TOOL_TEXT_TOTAL_MAX_CHARS = 256_000
# Consecutive text fragments merged into one event, up to this size.
EVENT_MERGED_MAX_CHARS = 4000
# Full replay read to reach the end of a stream: the API has no way to start from the end.
# Bytes are walked, not kept (a 7 h run replayed 839 KB on 2026-10-06).
TAIL_MAX_BYTES = 16_000_000
ACTIVITY_TEXT_MAX_CHARS = 1000
# Tool args/result in an activity summary: wider than a plain stream excerpt, for diagnosis.
# Applied during the walk (the tracker stores the simplified view), not when the summary is built.
ACTIVITY_TOOL_TEXT_MAX_CHARS = 2000
# Last events kept in the activity summary: the diagnosis tail. The walk is already paid for
# by the summary, so keeping them costs nothing more.
ACTIVITY_LAST_EVENTS = 10
# Time allowed to walk a stream for an activity summary, on top of the tool's own budget. An idle
# run is only known to be fully replayed at its first heartbeat, 30 to 36 s after connecting.
ACTIVITY_MAX_SECONDS = 45.0
# Agent scans (name search, supervision): the API filters by neither name nor status.
AGENT_SCAN_MAX_PAGES = 5
AGENT_SCAN_DEFAULT_MATCHES = 20
AGENT_SCAN_MIN_SECONDS = 8.0
SUPERVISE_DEFAULT_AGENTS = 50
# A supervision scan stops reading agent pages when less than this is left: the run reads come next,
# and a scan that eats the whole budget leaves every row unread ("budget exhausted before sending").
SUPERVISE_READ_RESERVE_SECONDS = 15.0
# One run (or agent) read in a supervision pass: a stuck read must not hold its slot for the whole budget.
SUPERVISE_STATUS_READ_SECONDS = 15.0
# cursor_supervise(agent_ids=...): the fleet named directly, no scan of the account.
SUPERVISE_MAX_AGENT_IDS = 100
SUPERVISE_DEFAULT_CONCURRENCY = 8
# cursor_create_runs: at most this many agents per call, this many sends at once (each re-reads its agent first).
CREATE_RUNS_MAX_TARGETS = 50
CREATE_RUNS_CONCURRENCY = 8
SUPERVISE_MAX_CONCURRENCY = 16
# Two waves of stream replays (8 in parallel, about 35 s each when idle) fit, under the
# 100 s client timeout of the examples.
SUPERVISE_ACTIVITY_BUDGET_SECONDS = 90.0
# No tool budget goes above this: the example clients give up after 100 s.
CLIENT_SAFE_BUDGET_SECONDS = 95.0
TAIL_DEFAULT_WAIT_SECONDS = 45
ENV_MAX_COUNT = 50
ENV_NAME_MAX_BYTES = 255
ENV_VALUE_MAX_BYTES = 4096
REPO_MAX_COUNT = 500
# Legacy v0 conversation: one GET returns the whole conversation, which can be slow and large.
CONVERSATION_DEADLINE_SECONDS = 90.0
# The API returns the whole conversation at once: a long-lived agent needs more than MAX_RESPONSE_BYTES.
CONVERSATION_MAX_BYTES = 32_000_000
# Text returned by one cursor_read_conversation call; reaching it shortens the window (truncated).
CONVERSATION_TEXT_TOTAL_MAX_CHARS = 200_000
CONVERSATION_DEFAULT_MESSAGES = 20
CONVERSATION_TEXT_DEFAULT_CHARS = 2000
# prompt.images: at most 5 per prompt, 15 MB each once decoded (OpenAPI of October 19, 2026).
IMAGE_MAX_COUNT = 5
IMAGE_MAX_BYTES = 15 * 1024 * 1024
IMAGE_URL_MAX_CHARS = 2048
IMAGE_MIME_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
ENVIRONMENT_NAME_MAX_CHARS = 255
# GET /v1/environments: the repo filter can be repeated up to 100 times.
ENVIRONMENT_REPO_FILTER_MAX = 100
# Streamable HTTP (`cursor-cloud-mcp http`). Loopback unless the operator says otherwise.
DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 8000
_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR"}
_UNEXPANDED = re.compile(r"^\$\{[^}]*\}$|^\{env:[^}]*\}$")
_FIXTURE_WITH_KEY = (
    "CURSOR_MCP_FIXTURE=1 cannot be combined with CURSOR_API_KEY. "
    "Remove the key for simulated mode, or remove CURSOR_MCP_FIXTURE for the real API."
)


@dataclass(frozen=True)
class Settings:
    """Process settings. ``api_key`` is ``None`` when it is absent."""

    api_key: str | None
    allow_writes: bool
    log_level: str
    fixture: bool
    config_error: str | None
    allow_delete: bool = False
    forward_env: frozenset[str] = field(default_factory=frozenset)
    # CURSOR_MCP_DEFAULT_MODEL: (model id, ((param, value), ...)), applied to a creation without model_id.
    default_model: tuple[str, tuple[tuple[str, str], ...]] | None = None
    # A malformed CURSOR_MCP_DEFAULT_MODEL refuses only the creations that would use it, not the reads.
    default_model_error: str | None = None
    # Directory of the local model journal; None disables it.
    state_dir: str | None = None
    # CURSOR_MCP_HTTP_TOKEN. None when the variable is absent or rejected.
    http_token: str | None = None
    http_token_error: str | None = None
    http_host: str = DEFAULT_HTTP_HOST
    http_port: int = DEFAULT_HTTP_PORT
    http_bind_error: str | None = None


def load_settings() -> Settings:
    """Read the environment. Loads no ``.env`` file."""
    raw_key = os.environ.get("CURSOR_API_KEY")
    api_key, config_error = _interpret_key(raw_key)
    fixture = os.environ.get("CURSOR_MCP_FIXTURE") == "1"
    if config_error is None and fixture and api_key is not None:
        config_error = _FIXTURE_WITH_KEY
    raw_level = os.environ.get("CURSOR_MCP_LOG_LEVEL", "INFO").upper()
    log_level = raw_level if raw_level in _LOG_LEVELS else "INFO"
    default_model, model_error = parse_default_model(os.environ.get("CURSOR_MCP_DEFAULT_MODEL"))
    http_token, http_token_error = _interpret_http_token(os.environ.get("CURSOR_MCP_HTTP_TOKEN"))
    http_host, http_port, http_bind_error = _http_bind(
        os.environ.get("CURSOR_MCP_HTTP_HOST"),
        os.environ.get("CURSOR_MCP_HTTP_PORT"),
    )
    return Settings(
        api_key=api_key,
        allow_writes=os.environ.get("CURSOR_MCP_ALLOW_WRITES", "0") == "1",
        log_level=log_level,
        fixture=fixture,
        config_error=config_error,
        allow_delete=os.environ.get("CURSOR_MCP_ALLOW_DELETE", "0") == "1",
        forward_env=_forward_allowlist(os.environ.get("CURSOR_MCP_FORWARD_ENV")),
        default_model=default_model,
        default_model_error=model_error,
        state_dir=_state_dir(os.environ.get("CURSOR_MCP_STATE_DIR"), fixture=fixture),
        http_token=http_token,
        http_token_error=http_token_error,
        http_host=http_host,
        http_port=http_port,
        http_bind_error=http_bind_error,
    )


def parse_default_model(
    raw: str | None,
) -> tuple[tuple[str, tuple[tuple[str, str], ...]] | None, str | None]:
    """``id`` or ``id:param=value,param=value``. Checked against the catalog only when used."""
    if raw is None or raw.strip() == "":
        return None, None
    model_id, _sep, rest = raw.strip().partition(":")
    model_id = model_id.strip()
    invalid = (None, "CURSOR_MCP_DEFAULT_MODEL must be id or id:param=value,param=value.")
    if model_id == "" or len(model_id) > 128:
        return invalid
    params: list[tuple[str, str]] = []
    for part in rest.split(",") if rest.strip() else []:
        key, sep, value = part.partition("=")
        if not sep or key.strip() == "" or value.strip() == "":
            return invalid
        params.append((key.strip(), value.strip()))
    return (model_id, tuple(params)), None


def _state_dir(raw: str | None, *, fixture: bool) -> str | None:
    """Explicit directory, ``off``, or the XDG state default. Simulated mode writes nothing by default."""
    if raw is not None and raw.strip() != "":
        value = raw.strip()
        return None if value.lower() == "off" else os.path.expanduser(value)
    if fixture:
        return None
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "cursor-cloud-mcp")


def _forward_allowlist(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    names = [part.strip() for part in raw.split(",") if part.strip()]
    return frozenset(names)


def _interpret_key(raw: str | None) -> tuple[str | None, str | None]:
    if raw is None:
        return None, None
    value = raw.strip()
    if value == "":
        return None, "CURSOR_API_KEY is empty."
    if _unexpanded(value):
        return None, "CURSOR_API_KEY is not interpolated. The server does not load a .env file."
    return value, None


def _interpret_http_token(raw: str | None) -> tuple[str | None, str | None]:
    """Bearer token for the HTTP entrypoint. Absence is reported by that entrypoint, not here."""
    if raw is None:
        return None, None
    value = raw.strip()
    if value == "":
        return None, "CURSOR_MCP_HTTP_TOKEN is empty."
    if _unexpanded(value):
        return None, "CURSOR_MCP_HTTP_TOKEN is not interpolated. The server does not load a .env file."
    # One header field: printable ASCII, no spaces, so it can be a Bearer credential.
    if not value.isascii() or any(ord(char) < 33 or ord(char) > 126 for char in value):
        return None, "CURSOR_MCP_HTTP_TOKEN must be one line of printable ASCII with no spaces."
    return value, None


def _http_bind(raw_host: str | None, raw_port: str | None) -> tuple[str, int, str | None]:
    errors: list[str] = []
    host = DEFAULT_HTTP_HOST
    if raw_host is not None:
        stripped = raw_host.strip()
        if stripped == "":
            errors.append("CURSOR_MCP_HTTP_HOST is empty.")
        elif any(char.isspace() for char in stripped):
            errors.append("CURSOR_MCP_HTTP_HOST must not contain whitespace.")
        else:
            host = stripped
    port = DEFAULT_HTTP_PORT
    if raw_port is not None and raw_port.strip() != "":
        try:
            parsed = int(raw_port.strip())
        except ValueError:
            parsed = 0
        if 1 <= parsed <= 65535:
            port = parsed
        else:
            errors.append("CURSOR_MCP_HTTP_PORT must be an integer from 1 to 65535.")
    return host, port, " ".join(errors) or None


def _unexpanded(value: str) -> bool:
    return _UNEXPANDED.match(value) is not None or "${" in value or "{env:" in value

# Cancellation is asynchronous: re-read the run this many times, this far apart.
CANCEL_REREADS = 4
CANCEL_REREAD_PAUSE_SECONDS = 2.0
