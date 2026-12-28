"""One Jira server per machine: the credential is asked for once, and only a
caller that holds the access key gets an answer."""

from __future__ import annotations

import http.server
import io
import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Iterator

import pytest

from core import paths, secrets
from core.errors import ConfigError
from jira_mcp import server, shared

REPO_ROOT = Path(__file__).resolve().parent.parent
TOKEN = "fake-jira-token"  # noqa: S105 - not a credential


@pytest.fixture()  # type: ignore[misc]
def jira() -> Iterator[tuple[str, list[str]]]:
    """A stand-in for Jira that finds no issue and records who called."""
    seen: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def _answer(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append(self.headers.get("Authorization", ""))
            body = b'{"issues": []}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _answer

        def log_message(self, *_: Any) -> None:
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", seen
    httpd.shutdown()
    httpd.server_close()


def write_registry(url: str, credential: str) -> None:
    home = paths.home().path
    home.mkdir(parents=True, exist_ok=True)
    jira_block = {
        "url": url,
        "email": "agent@example.com",
        "project_key": "ALPHA",
        "credential": credential,
    }
    document = {"version": 2, "projects": {"alpha": {"jira": jira_block}}}
    (home / "projects.json").write_text(json.dumps(document), encoding="utf-8")


def search(request_id: int) -> bytes:
    return (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {
                    "name": "jira_search_issues",
                    "arguments": {"project": "alpha", "jql": "status = Done"},
                },
            }
        ).encode()
        + b"\n"
    )


@pytest.fixture()  # type: ignore[misc]
def server_thread(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[threading.Thread]]:
    """The real server, run in a thread instead of a process of its own."""
    threads: list[threading.Thread] = []

    def start() -> None:
        # A FastMCP session manager runs once per instance.
        monkeypatch.setattr(server.mcp, "_session_manager", None)
        threads.append(threading.Thread(target=shared.serve, daemon=True))
        threads[-1].start()

    monkeypatch.setattr(shared, "_start_server", start)
    monkeypatch.setattr(server.mcp.settings, "stateless_http", False)
    monkeypatch.setattr(server.mcp.settings, "json_response", False)
    server.forget_clients()
    secrets.clear_cache()
    yield threads
    shared.stop()
    for thread in threads:
        thread.join(10)
    server.forget_clients()
    secrets.clear_cache()


def session(*messages: bytes) -> list[dict[str, Any]]:
    """What one agent reads back after sending *messages* and closing."""
    sink = io.BytesIO()
    shared.bridge(io.BytesIO(b"".join(messages)), sink)
    return [json.loads(line) for line in sink.getvalue().splitlines()]


def test_many_sessions_ask_for_the_credential_once(
    monkeypatch: pytest.MonkeyPatch,
    server_thread: list[threading.Thread],
    jira: tuple[str, list[str]],
) -> None:
    url, seen = jira
    write_registry(url, "op://vault/item/field")
    asked: list[str] = []

    def resolve(_self: Any, ref: secrets.SecretRef) -> str:
        asked.append(ref.raw)
        return TOKEN

    monkeypatch.setattr(secrets.OnePasswordResolver, "resolve", resolve)

    results: list[list[dict[str, Any]]] = []
    sessions = [
        threading.Thread(target=lambda: results.append(session(search(1), search(2))))
        for _ in range(3)
    ]
    for one in sessions:
        one.start()
    for one in sessions:
        one.join(60)

    assert len(results) == 3
    for answers in results:
        assert sorted(answer["id"] for answer in answers) == [1, 2]
        assert not any("error" in answer for answer in answers), answers
        assert not any(answer["result"].get("isError") for answer in answers), answers
    assert len(seen) == 6, "every call reached Jira"
    assert asked == ["op://vault/item/field"], "one fingerprint for all sessions"
    assert len(server_thread) == 1, "calls that arrive together start one server"
    assert TOKEN not in json.dumps(results)


def test_a_notification_gets_no_answer(
    server_thread: list[threading.Thread],
) -> None:
    note = b'{"jsonrpc": "2.0", "method": "notifications/initialized"}\n'
    assert session(note, b"\n", b"not json\n") == []


def test_a_caller_without_the_key_is_refused(
    server_thread: list[threading.Thread],
) -> None:
    port, key = shared.ensure_server()

    assert shared._request(port, "POST", "/mcp", "", search(1))[0] == 401
    assert shared._request(port, "POST", "/mcp", key + "x", search(1))[0] == 401
    assert shared._request(port, "POST", "/stop", "wrong")[0] == 401
    assert shared.running_version(port, key), "a refused stop leaves it running"


def test_the_health_answer_does_not_give_the_key_away(
    server_thread: list[threading.Thread],
) -> None:
    port, key = shared.ensure_server()
    assert key.encode() not in shared._request(port, "GET", "/health?nonce=a")[1]


def test_the_key_is_not_sent_to_another_program_on_the_port(
    jira: tuple[str, list[str]],
) -> None:
    url, seen = jira
    shared.load_state()
    state = shared._state_file()
    content = json.loads(state.read_text(encoding="utf-8"))
    content["port"] = int(url.rsplit(":", 1)[1])
    state.write_text(json.dumps(content), encoding="utf-8")

    with pytest.raises(ConfigError, match="another program"):
        shared.ensure_server()

    (answer,) = session(search(7))
    assert answer["id"] == 7
    assert "another program" in answer["error"]["message"]
    assert not any(seen), "no request carried an Authorization header"


def test_a_server_of_another_version_is_replaced(
    monkeypatch: pytest.MonkeyPatch, server_thread: list[threading.Thread]
) -> None:
    monkeypatch.setattr(shared, "version", lambda _name: "1.0.0")
    port, key = shared.ensure_server()
    assert shared.running_version(port, key) == "1.0.0"

    # The old server keeps answering with its own version until it is gone.
    old = server_thread[0]
    monkeypatch.setattr(
        shared,
        "version",
        lambda _name: "1.0.0" if threading.current_thread() is old else "2.0.0",
    )
    shared.ensure_server()

    assert shared.running_version(port, key) == "2.0.0"
    assert len(server_thread) == 2
    old.join(10)
    assert not old.is_alive()


def test_sessions_that_start_together_share_one_key() -> None:
    states: list[tuple[int, str]] = []
    threads = [
        threading.Thread(target=lambda: states.append(shared.load_state()))
        for _ in range(6)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(states) == 6
    assert len(set(states)) == 1
    assert [p.name for p in shared._state_file().parent.glob("jira-shared*")] == [
        "jira-shared.json"
    ]


def test_the_key_file_is_for_the_owner_only() -> None:
    shared.load_state()
    assert not paths.is_group_or_world_accessible(shared._state_file())


def test_only_a_new_state_folder_gets_its_permissions_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new folder is made owner-only. The owner may have opened an existing
    one to another tool, and starting Jira must not undo that."""
    calls: list[Path] = []
    ensure_home = paths.ensure_home

    def spy() -> Path:
        calls.append(ensure_home())
        return calls[-1]

    monkeypatch.setattr(paths, "ensure_home", spy)

    shared.load_state()
    assert calls == [paths.home().path]

    shared._state_file().unlink()
    shared.load_state()
    assert len(calls) == 1


def test_a_key_file_that_others_can_open_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Someone else may have written it, and would then hold the key."""
    shared.load_state()
    monkeypatch.setattr(
        paths,
        "is_group_or_world_accessible",
        lambda path: path == shared._state_file(),
    )
    with pytest.raises(ConfigError, match="open to other accounts") as caught:
        shared.load_state()
    assert "Delete that file" in str(caught.value.remediation)


def test_a_damaged_state_file_says_what_to_do() -> None:
    shared.load_state()
    shared._state_file().write_text("{", encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        shared.load_state()
    assert "Delete that file" in str(caught.value.remediation)


def test_real_processes_share_a_server_that_outlives_them(
    monkeypatch: pytest.MonkeyPatch,
    jira: tuple[str, list[str]],
) -> None:
    url, seen = jira
    write_registry(url, "env://SHARED_TEST_TOKEN")
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT / "src"))
    monkeypatch.setenv("SHARED_TEST_TOKEN", TOKEN)
    command = [sys.executable, "-m", "jira_mcp.server"]

    def run(flag: str, message: bytes = b"") -> bytes:
        return subprocess.run(
            [*command, flag],
            input=message,
            capture_output=True,
            timeout=90,
            check=True,
        ).stdout

    try:
        for number in (1, 2):
            answer = json.loads(run("--shared", search(number)))
            assert answer["id"] == number
            assert "error" not in answer, answer
            port, key = shared.load_state()
            assert shared.running_version(port, key), "it outlives the agent"
        assert len(seen) == 2, answer
    finally:
        stopped = run("--stop-shared")
    assert b"is stopped" in stopped
    assert b"is not running" in run("--stop-shared")
