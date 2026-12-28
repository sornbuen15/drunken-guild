"""One Jira server for the whole machine, so 1Password asks once.

An agent starts its own MCP server for every session, and 1Password authorizes
one process at a time, so each session used to ask again. With
``drunken-jira-mcp --shared`` the process an agent starts is only a **bridge**:
it passes messages to one background **server**, which holds the credential in
memory and answers every session. The first bridge starts the server.

    agent -- stdio --> bridge --\\
                                 >-- HTTP on 127.0.0.1 --> server --> Jira
    agent -- stdio --> bridge --/

The agent and the bridge never see the credential. The server listens on
127.0.0.1 only and answers only a caller that holds the access key, which is in
an owner-only file in the state directory. The bridge checks that the server
holds the same key before it sends anything.

``drunken-jira-mcp --stop-shared`` ends the server and drops the credential; the
next call starts a new one. Do that after changing a token.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import os
import secrets
import socket
import subprocess  # nosec B404 - fixed argv, shell=False, no user input
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path
from typing import Any, BinaryIO, Final
from urllib.parse import parse_qs

import uvicorn
from starlette.types import ASGIApp, Receive, Scope, Send

from core import paths
from core.errors import ConfigError, DrunkenError, UpstreamError

HOST: Final = "127.0.0.1"
#: A server that is starting, or waiting for a fingerprint, answers late.
READY_TIMEOUT_SECONDS: Final = 90
CALL_TIMEOUT_SECONDS: Final = 180

#: Calls that arrive together must not each start a server.
_ensuring = threading.Lock()


def _state_file() -> Path:
    return paths.home().path / "jira-shared.json"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return int(probe.getsockname()[1])


def load_state() -> tuple[int, str]:
    """The port and the access key, created once and then kept.

    Two sessions may start together. Linking a finished file into place fails if
    another one is already there, so both end up reading the same key.
    """
    target = _state_file()
    if not target.exists():
        if not target.parent.exists():
            paths.ensure_home()
        draft = target.with_name(f"{target.name}.{secrets.token_hex(8)}")
        draft.touch(mode=paths.SECRET_FILE_MODE)
        paths.secure_file(draft)
        draft.write_text(
            json.dumps({"port": _free_port(), "key": secrets.token_urlsafe(32)}),
            encoding="utf-8",
        )
        try:
            os.link(draft, target)
        except FileExistsError:
            pass
        finally:
            draft.unlink()
    if paths.is_group_or_world_accessible(target):
        raise ConfigError(
            f"{target} is open to other accounts, so its key cannot be trusted.",
            remediation="Delete that file; the next call writes a new one.",
        )
    try:
        state = json.loads(target.read_text(encoding="utf-8"))
        return int(state["port"]), str(state["key"])
    except (ValueError, KeyError, TypeError):
        raise ConfigError(
            f"{target} is damaged.",
            remediation="Delete that file; the next call writes a new one.",
        ) from None


def _proof(key: str, nonce: str) -> str:
    """Shows that the answering program holds *key* without sending the key."""
    return hmac.new(key.encode(), nonce.encode(), hashlib.sha256).hexdigest()


# --- the server ---------------------------------------------------------------


async def _reply(send: Send, status: int, body: dict[str, Any]) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": json.dumps(body).encode()})


class KeyedApp:
    """Lets a request through to *inner* only when it carries the access key."""

    def __init__(self, inner: ASGIApp, key: str) -> None:
        self.inner = inner
        self.key = key
        self.server: uvicorn.Server | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return

        if scope["path"] == "/health":
            nonce = parse_qs(scope["query_string"].decode()).get("nonce", [""])[0]
            await _reply(
                send,
                200,
                {
                    "proof": _proof(self.key, nonce),
                    "version": version("drunken-guild"),
                },
            )
            return

        given = dict(scope["headers"]).get(b"authorization", b"")
        if not hmac.compare_digest(given, f"Bearer {self.key}".encode()):
            await _reply(send, 401, {"error": "The access key is missing or wrong."})
        elif scope["path"] == "/stop" and scope["method"] == "POST":
            await _reply(send, 200, {"stopped": True})
            if self.server is not None:
                self.server.should_exit = True
        else:
            await self.inner(scope, receive, send)


def _listen(port: int) -> socket.socket:
    """Take *port* for this process alone; a second server fails here and exits."""
    listener = socket.socket()
    if sys.platform == "win32":
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((HOST, port))
    return listener


def serve() -> None:
    """Run the background server until ``--stop-shared`` or the machine stops."""
    from .server import mcp  # noqa: PLC0415 - server.main imports this module

    port, key = load_state()
    listener = _listen(port)
    mcp.settings.stateless_http = True
    mcp.settings.json_response = True
    app = KeyedApp(mcp.streamable_http_app(), key)
    app.server = uvicorn.Server(
        uvicorn.Config(app, log_level="warning", access_log=False)
    )
    app.server.run(sockets=[listener])


# --- the bridge ---------------------------------------------------------------


def _request(
    port: int,
    method: str,
    path: str,
    key: str = "",
    body: bytes = b"",
    timeout: float = 5,
) -> tuple[int, bytes]:
    """One request to the local server. Never through a proxy, unlike urllib."""
    connection = http.client.HTTPConnection(HOST, port, timeout=timeout)
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def running_version(port: int, key: str) -> str | None:
    """The version of the server on *port*, or None when nothing listens there.

    Raises ``TimeoutError`` while the server is busy, which is not the same as
    absent: it may be waiting for a fingerprint.
    """
    nonce = secrets.token_hex(16)
    try:
        _, body = _request(port, "GET", f"/health?nonce={nonce}")
    except ConnectionRefusedError:
        return None
    try:
        answer = json.loads(body)
        genuine = hmac.compare_digest(str(answer["proof"]), _proof(key, nonce))
    except (ValueError, KeyError, TypeError):
        genuine = False
    if not genuine:
        raise ConfigError(
            f"Port {port} is used by another program.",
            remediation=f"Delete {_state_file()}; the next call picks a new port.",
        )
    return str(answer["version"])


def _start_server() -> None:
    """Start the server so that it outlives this bridge and its agent."""
    argv = [sys.executable, "-P", "-m", "jira_mcp.shared"]
    options: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        # Not the project folder: Windows would refuse to delete or rename it.
        "cwd": paths.home().path,
    }
    if sys.platform != "win32":
        subprocess.Popen(argv, start_new_session=True, **options)  # nosec B603
        return
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(  # nosec B603
            argv,
            creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB,
            **options,
        )
    except PermissionError:  # the agent's job object does not allow leaving it
        subprocess.Popen(argv, creationflags=flags, **options)  # nosec B603


def ensure_server() -> tuple[int, str]:
    """The port and key of a ready server of this version, starting one if needed."""
    with _ensuring:
        return _ensure_server()


def _ensure_server() -> tuple[int, str]:
    port, key = load_state()
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    started = False
    while time.monotonic() < deadline:
        try:
            found = running_version(port, key)
            if found == version("drunken-guild"):
                return port, key
            if found is not None:  # left from before an update
                _request(port, "POST", "/stop", key)
            elif not started:
                _start_server()
                started = True
        except (OSError, http.client.HTTPException):
            pass  # busy, or closing down: look again
        time.sleep(0.2)
    raise UpstreamError(
        "The shared Jira server did not answer.",
        remediation=(
            "1Password may be waiting for you. Otherwise run "
            "`drunken-jira-mcp --stop-shared` and try again."
        ),
    )


def forward(line: bytes) -> bytes | None:
    """Pass one JSON-RPC message on; the answer, or None for a notification.

    A call that fails halfway is reported, never repeated: it may already have
    created an issue.
    """
    try:
        request_id = json.loads(line).get("id")
    except (ValueError, AttributeError):
        return None
    try:
        port, key = ensure_server()
        status, body = _request(port, "POST", "/mcp", key, line, CALL_TIMEOUT_SECONDS)
        if status == 202:
            return None
        return json.dumps(json.loads(body)).encode()
    except (DrunkenError, OSError, http.client.HTTPException, ValueError) as exc:
        if request_id is None:
            return None
        message = f"Shared Jira server: {exc}"
        if isinstance(exc, DrunkenError) and exc.remediation:
            message += f" {exc.remediation}"
        error = {"code": -32603, "message": message}
        return json.dumps({"jsonrpc": "2.0", "id": request_id, "error": error}).encode()


def bridge(source: BinaryIO, sink: BinaryIO) -> None:
    """Pass messages between an agent on stdio and the shared server."""
    writing = threading.Lock()

    def handle(line: bytes) -> None:
        answer = forward(line)
        if answer is not None:
            with writing:
                sink.write(answer + b"\n")
                sink.flush()

    with ThreadPoolExecutor(8) as pool:
        for line in iter(source.readline, b""):
            if line.strip():
                pool.submit(handle, line)


def stop() -> str:
    """End the shared server, if one is running."""
    port, key = load_state()
    if running_version(port, key) is None:
        return "The shared Jira server is not running."
    _request(port, "POST", "/stop", key)
    return "The shared Jira server is stopped. The next Jira call starts a new one."


if __name__ == "__main__":
    serve()
