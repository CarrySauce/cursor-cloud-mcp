"""Streamable HTTP entrypoint. The fictional transport only: no call reaches Cursor."""

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from cursor_cloud_mcp.config import DEFAULT_HTTP_HOST, DEFAULT_HTTP_PORT, load_settings
from cursor_cloud_mcp.http_server import HTTP_MCP_PATH, _authorization_matches, _loopback_origin, _origin_allowed
from cursor_cloud_mcp.server import _secrets

_TOKEN = "ccm-http-token-7f3a9c"
_WRONG = "ccm-http-wrong-7f3a9c"
_BRANCH = "release/2026"
_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "probe", "version": "0"},
    },
}


def _env(**extra: str) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONUNBUFFERED": "1",
    }
    env.update(extra)
    return env


def _scope(*authorizations: bytes) -> dict[str, object]:
    return {"type": "http", "headers": [(b"authorization", value) for value in authorizations]}


@dataclass
class RunningHTTP:
    port: int
    token: str = field(repr=False)
    url: str
    stdout_path: Path
    stderr_path: Path
    proc: subprocess.Popen[bytes] = field(repr=False)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_until_listening(port: int, proc: subprocess.Popen[bytes], stderr_path: Path) -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            detail = stderr_path.read_text(encoding="utf-8", errors="replace")
            raise AssertionError(f"HTTP server exited {proc.returncode}: {detail}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    detail = stderr_path.read_text(encoding="utf-8", errors="replace")
    raise AssertionError(f"HTTP server did not listen: {detail}")


@pytest.fixture(scope="module")
def http_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[RunningHTTP]:
    directory = tmp_path_factory.mktemp("http")
    port = _free_port()
    stdout_path = directory / "stdout.txt"
    stderr_path = directory / "stderr.txt"
    stdout = stdout_path.open("wb")
    stderr = stderr_path.open("wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "cursor_cloud_mcp", "http"],
        cwd=directory,
        env=_env(
            CURSOR_MCP_FIXTURE="1",
            CURSOR_MCP_ALLOW_WRITES="0",
            CURSOR_MCP_HTTP_TOKEN=_TOKEN,
            CURSOR_MCP_HTTP_HOST="127.0.0.1",
            CURSOR_MCP_HTTP_PORT=str(port),
            CURSOR_MCP_LOG_LEVEL="INFO",
        ),
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=stderr,
    )
    stdout.close()
    stderr.close()
    try:
        _wait_until_listening(port, proc, stderr_path)
        yield RunningHTTP(
            port=port,
            token=_TOKEN,
            url=f"http://127.0.0.1:{port}{HTTP_MCP_PATH}",
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            proc=proc,
        )
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        written_out = stdout_path.read_text(encoding="utf-8", errors="replace")
        written_err = stderr_path.read_text(encoding="utf-8", errors="replace")
        assert _TOKEN not in written_out
        assert _TOKEN not in written_err
        assert "jsonrpc" not in written_out
        assert written_out == ""


def _payload(result: object) -> dict[str, object]:
    text = result.content[0].text
    assert text is not None
    if result.is_error:
        return json.loads(text[text.find("{") :])
    assert result.structured_content is not None
    return result.structured_content


def _run(tmp_path: Path, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "cursor_cloud_mcp", *args],
        cwd=tmp_path,
        env=_env(**extra),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )


def test_http_token_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CURSOR_MCP_HTTP_TOKEN", raising=False)
    monkeypatch.delenv("CURSOR_MCP_HTTP_HOST", raising=False)
    monkeypatch.delenv("CURSOR_MCP_HTTP_PORT", raising=False)
    absent = load_settings()
    assert absent.http_token is None
    assert absent.http_token_error is None
    assert absent.http_host == DEFAULT_HTTP_HOST
    assert absent.http_port == DEFAULT_HTTP_PORT
    assert absent.http_bind_error is None

    monkeypatch.setenv("CURSOR_MCP_HTTP_TOKEN", "")
    assert load_settings().http_token_error == "CURSOR_MCP_HTTP_TOKEN is empty."
    monkeypatch.setenv("CURSOR_MCP_HTTP_TOKEN", "${CURSOR_MCP_HTTP_TOKEN}")
    assert "interpolated" in (load_settings().http_token_error or "")
    monkeypatch.setenv("CURSOR_MCP_HTTP_TOKEN", "{env:CURSOR_MCP_HTTP_TOKEN}")
    assert load_settings().http_token is None
    monkeypatch.setenv("CURSOR_MCP_HTTP_TOKEN", "has space")
    assert "printable ASCII" in (load_settings().http_token_error or "")

    monkeypatch.setenv("CURSOR_MCP_HTTP_TOKEN", _TOKEN)
    monkeypatch.setenv("CURSOR_MCP_HTTP_HOST", " localhost ")
    monkeypatch.setenv("CURSOR_MCP_HTTP_PORT", "8765")
    configured = load_settings()
    assert configured.http_token == _TOKEN
    assert configured.http_token_error is None
    assert configured.http_host == "localhost"
    assert configured.http_port == 8765
    assert _TOKEN in _secrets(configured)

    monkeypatch.setenv("CURSOR_MCP_HTTP_PORT", "nope")
    monkeypatch.setenv("CURSOR_MCP_HTTP_HOST", "")
    refused = load_settings()
    assert refused.http_bind_error is not None
    assert "CURSOR_MCP_HTTP_PORT" in refused.http_bind_error
    assert "CURSOR_MCP_HTTP_HOST" in refused.http_bind_error
    assert _TOKEN not in refused.http_bind_error


def test_loopback_origins_any_port_and_a_missing_origin() -> None:
    assert _origin_allowed({"headers": []}) is True
    assert _origin_allowed({"headers": [(b"origin", b"")]}) is True
    assert _loopback_origin("http://localhost") is True
    assert _loopback_origin("http://127.0.0.1") is True
    assert _loopback_origin("http://localhost:5173") is True
    assert _loopback_origin("http://127.0.0.1:65535") is True
    assert _loopback_origin("http://[::1]") is True
    assert _loopback_origin("http://[::1]:8080") is True
    assert _loopback_origin("https://localhost") is True
    assert _loopback_origin("https://127.0.0.1:443") is True
    assert _loopback_origin("http://evil.example") is False
    assert _loopback_origin("https://evil.example") is False
    assert _loopback_origin("http://localhost.evil.com") is False
    assert _loopback_origin("http://127.0.0.1.evil.com") is False
    assert _loopback_origin("http://user:pass@localhost") is False
    assert _loopback_origin("ftp://localhost") is False
    assert _loopback_origin("http://localhost:0") is False
    assert _loopback_origin("null") is False
    repeated = {"headers": [(b"origin", b"http://localhost"), (b"origin", b"http://localhost")]}
    assert _origin_allowed(repeated) is False


def test_bearer_matcher_rejects_missing_wrong_and_repeated_headers() -> None:
    assert _authorization_matches(_scope(), _TOKEN) is False
    assert _authorization_matches(_scope(b"Bearer " + _TOKEN.encode()), _TOKEN) is True
    assert _authorization_matches(_scope(b"bearer " + _TOKEN.encode()), _TOKEN) is True
    assert _authorization_matches(_scope(b"Bearer  " + _TOKEN.encode()), _TOKEN) is True
    assert _authorization_matches(_scope(b"Bearer " + _WRONG.encode()), _TOKEN) is False
    assert _authorization_matches(_scope(b"Basic " + _TOKEN.encode()), _TOKEN) is False
    assert _authorization_matches(_scope(b"Bearer " + _TOKEN.encode() + b" extra"), _TOKEN) is False
    repeated = _scope(b"Bearer " + _TOKEN.encode(), b"Bearer " + _TOKEN.encode())
    assert _authorization_matches(repeated, _TOKEN) is False


def test_http_refuses_to_listen_without_a_usable_token(tmp_path: Path) -> None:
    missing = _run(tmp_path, "http", CURSOR_MCP_FIXTURE="1")
    assert missing.returncode == 1
    assert missing.stdout == ""
    assert "CURSOR_MCP_HTTP_TOKEN is not set" in missing.stderr
    assert "jsonrpc" not in missing.stdout

    empty = _run(tmp_path, "http", CURSOR_MCP_FIXTURE="1", CURSOR_MCP_HTTP_TOKEN="")
    assert empty.returncode == 1
    assert empty.stdout == ""
    assert "empty" in empty.stderr

    literal = _run(tmp_path, "http", CURSOR_MCP_FIXTURE="1", CURSOR_MCP_HTTP_TOKEN="${CURSOR_MCP_HTTP_TOKEN}")
    assert literal.returncode == 1
    assert literal.stdout == ""
    assert "interpolated" in literal.stderr
    assert "${" not in literal.stderr

    bad_port = _run(
        tmp_path,
        "http",
        CURSOR_MCP_FIXTURE="1",
        CURSOR_MCP_HTTP_TOKEN=_TOKEN,
        CURSOR_MCP_HTTP_PORT="nope",
    )
    assert bad_port.returncode == 1
    assert bad_port.stdout == ""
    assert "CURSOR_MCP_HTTP_PORT" in bad_port.stderr
    assert _TOKEN not in bad_port.stderr

    unknown = _run(tmp_path, "sse", CURSOR_MCP_FIXTURE="1")
    assert unknown.returncode == 2
    assert unknown.stdout == ""
    assert "usage: cursor-cloud-mcp [http]" in unknown.stderr


def test_stdio_stays_default_and_masks_the_http_token(tmp_path: Path) -> None:
    proc = subprocess.Popen(
        [sys.executable, "-m", "cursor_cloud_mcp"],
        cwd=tmp_path,
        env=_env(
            CURSOR_MCP_FIXTURE="1",
            CURSOR_MCP_ALLOW_WRITES="0",
            CURSOR_MCP_HTTP_TOKEN=_TOKEN,
            CURSOR_MCP_HTTP_PORT="nope",
        ),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    proc.stdin.write((json.dumps(_INIT) + "\n").encode())
    proc.stdin.flush()
    line = proc.stdout.readline()
    proc.stdin.close()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
        raise
    stderr = proc.stderr.read().decode() if proc.stderr is not None else ""
    assert line.startswith(b"{")
    assert _TOKEN.encode() not in line
    assert _TOKEN not in stderr
    assert "Traceback" not in stderr


def test_missing_and_wrong_bearer_are_rejected(http_server: RunningHTTP) -> None:
    with httpx.Client(timeout=5) as client:
        for method in ("GET", "POST", "DELETE"):
            response = client.request(method, http_server.url)
            _assert_unauthorized(response, presented=None)
        wrong = client.post(http_server.url, headers={"Authorization": f"Bearer {_WRONG}"}, json=_INIT)
        _assert_unauthorized(wrong, presented=_WRONG)
        basic = client.post(http_server.url, headers={"Authorization": f"Basic {_TOKEN}"})
        _assert_unauthorized(basic, presented=_TOKEN)
        # A credential in the query string is not accepted, and the access log must mask it.
        leaked = client.post(f"{http_server.url}?access_token={_TOKEN}")
        _assert_unauthorized(leaked, presented=None)
    stderr = http_server.stderr_path.read_text(encoding="utf-8", errors="replace")
    assert _TOKEN not in stderr
    assert "[redacted]" in stderr


def test_loopback_and_missing_origins_reach_the_server(http_server: RunningHTTP) -> None:
    accepted = (
        None,
        "http://localhost",
        "http://127.0.0.1",
        "http://localhost:5173",
        "http://127.0.0.1:9",
        "http://[::1]",
        "http://[::1]:8080",
        "https://localhost",
        "https://127.0.0.1:8443",
    )
    with httpx.Client(timeout=10) as client:
        for origin in accepted:
            headers = _mcp_headers(http_server.token)
            if origin is not None:
                headers["Origin"] = origin
            opened = client.post(http_server.url, headers=headers, json=_INIT)
            assert opened.status_code == 200, (origin, opened.status_code, opened.text)
            assert opened.headers.get("mcp-session-id")
            assert http_server.token not in opened.text
        host_headers = _mcp_headers(http_server.token)
        host_headers["Host"] = "localhost"
        host_headers["Origin"] = "http://localhost"
        by_name = client.post(http_server.url, headers=host_headers, json=_INIT)
        assert by_name.status_code == 200, by_name.text
        # A reverse proxy keeps the public Host and sends no Origin.
        tunneled = _mcp_headers(http_server.token)
        tunneled["Host"] = "ds-proxy.plex.pet"
        forwarded = client.post(http_server.url, headers=tunneled, json=_INIT)
        assert forwarded.status_code == 200, forwarded.text
        assert http_server.token not in forwarded.text


def test_other_origins_are_rejected(http_server: RunningHTTP) -> None:
    rejected = (
        "http://evil.example",
        "https://evil.example",
        "http://localhost.evil.com",
        "http://127.0.0.1.evil.com",
        "http://localhost:0",
        "null",
    )
    with httpx.Client(timeout=5) as client:
        for origin in rejected:
            headers = _mcp_headers(http_server.token)
            headers["Origin"] = origin
            response = client.post(http_server.url, headers=headers, json=_INIT)
            assert response.status_code == 403, (origin, response.status_code, response.text)
            assert response.json() == {"error": "forbidden", "message": "Origin is not allowed."}
            assert http_server.token not in response.text
            assert origin not in response.text
        anonymous = client.post(http_server.url, headers={"Origin": "http://evil.example"}, json=_INIT)
        assert anonymous.status_code == 403
        assert _TOKEN not in anonymous.text


def test_handshake_get_opens_an_sse_stream(http_server: RunningHTTP) -> None:
    headers = {
        "Authorization": f"Bearer {http_server.token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    with httpx.Client(timeout=10) as client:
        opened = client.post(http_server.url, headers=headers, json=_INIT)
        assert opened.status_code == 200
        session = opened.headers["mcp-session-id"]
        assert session
        assert http_server.token not in opened.text
        get_headers = {
            "Authorization": f"bearer {http_server.token}",
            "Accept": "text/event-stream",
            "mcp-session-id": session,
            "mcp-protocol-version": "2025-11-25",
        }
        with client.stream("GET", http_server.url, headers=get_headers) as stream:
            assert stream.status_code == 200
            assert stream.headers["content-type"].startswith("text/event-stream")
        modern = client.get(
            http_server.url,
            headers={
                "Authorization": f"Bearer {http_server.token}",
                "Accept": "text/event-stream",
                "mcp-protocol-version": "2026-07-28",
            },
        )
        assert modern.status_code == 405
        assert "POST" in modern.headers.get("allow", "")
        assert http_server.token not in modern.text


@pytest.mark.anyio
async def test_http_client_drives_the_same_tools(http_server: RunningHTTP) -> None:
    async with create_mcp_http_client(headers={"Authorization": f"Bearer {http_server.token}"}) as http:
        async with Client(streamable_http_client(http_server.url, http_client=http)) as client:
            assert client.protocol_version == "2026-07-28"
            listed = await client.list_tools()
            assert len(listed.tools) == 21
            account = await client.call_tool("cursor_get_account", {})
            assert account.is_error is False
            refused = await client.call_tool(
                "cursor_create_agent",
                {
                    "repository": "https://github.com/example/demo",
                    "starting_ref": _BRANCH,
                    "prompt": "read-only",
                },
            )
            assert _payload(refused)["code"] == "READ_ONLY"
        async with Client(streamable_http_client(http_server.url, http_client=http), mode="legacy") as legacy:
            assert legacy.protocol_version == "2025-11-25"
            listed = await legacy.list_tools()
            assert len(listed.tools) == 21
            account = await legacy.call_tool("cursor_get_account", {})
            assert account.is_error is False


def _mcp_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }


def _assert_unauthorized(response: httpx.Response, presented: str | None) -> None:
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {
        "error": "unauthorized",
        "message": "Bearer token is missing or rejected.",
    }
    body = response.text
    assert _TOKEN not in body
    if presented is not None:
        assert presented not in body
