"""Startup tests for the real stdio MCP server, spawned as a subprocess (#181).

An assistant spawns ``hdl-kgraph serve --mcp`` at every session start and drops
the server if it does not answer the handshake in time — the live A/B lost 2 of
16 sessions that way. These tests drive the actual process over its pipes with
raw newline-delimited JSON-RPC (what Claude Code, Cursor, … speak), so they
cover what in-process ``fastmcp.Client`` tests cannot: the CLI start-up path,
stdout hygiene, and a database that is missing or locked when the server
starts.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastmcp")

from hdl_kgraph.pipeline import run_build  # noqa: E402

#: Generous: a cold CI runner (Windows especially) imports fastmcp slowly. The
#: point is "answers at all, promptly", not a performance gate.
HANDSHAKE_TIMEOUT_S = 60.0
#: Back-to-back spawns; each costs roughly one interpreter start plus the
#: fastmcp import. Override with HDL_KGRAPH_STARTUP_SPAWNS for a longer soak.
SPAWNS = int(os.environ.get("HDL_KGRAPH_STARTUP_SPAWNS", "8"))
CONCURRENT = 4


@pytest.fixture(scope="module")
def db(tmp_path_factory: pytest.TempPathFactory, fixtures_dir: Path) -> Path:
    root = tmp_path_factory.mktemp("startup")
    shutil.copy(fixtures_dir / "simple_counter.sv", root / "simple_counter.sv")
    run_build(root)
    return root / ".hdl-kgraph" / "graph.db"


class StdioServer:
    """One spawned ``serve --mcp`` process and its JSON-RPC conversation."""

    def __init__(self, db_path: Path) -> None:
        env = dict(os.environ)
        # Whatever the user's fastmcp settings, the defaults are under test.
        env.pop("FASTMCP_SHOW_SERVER_BANNER", None)
        env.pop("FASTMCP_CHECK_FOR_UPDATES", None)
        self.started = time.perf_counter()
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "hdl_kgraph", "serve", "--mcp", "--db", str(db_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        self.stdout_lines: list[bytes] = []
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        # Drain stderr continuously, as a real MCP client does. Reading it only
        # at close() deadlocked on Windows: its pipe buffer is ~4 KB, and once
        # the server's log output filled it the server blocked mid-tool-call
        # writing to stderr and never answered on stdout.
        self._stderr_chunks: list[bytes] = []
        self._stderr_reader = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_reader.start()
        self.stderr = b""

    def _drain_stderr(self) -> None:
        assert self.proc.stderr is not None
        for chunk in iter(lambda: self.proc.stderr.read1(4096), b""):  # type: ignore[union-attr]
            self._stderr_chunks.append(chunk)

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in iter(self.proc.stdout.readline, b""):
            self._lines.put(line)
        self._lines.put(None)

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message).encode("utf-8") + b"\n")
        self.proc.stdin.flush()

    def request(self, request_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = self.started + HANDSHAKE_TIMEOUT_S if request_id == 1 else None
        while True:
            timeout = HANDSHAKE_TIMEOUT_S if deadline is None else deadline - time.perf_counter()
            try:
                line = self._lines.get(timeout=max(timeout, 0.01))
            except queue.Empty:
                raise AssertionError(f"no answer to {method} in {HANDSHAKE_TIMEOUT_S}s") from None
            if line is None:
                self.close()
                raise AssertionError(
                    f"server exited before answering {method}: "
                    f"{self.stderr.decode('utf-8', 'replace')[-2000:]}"
                )
            self.stdout_lines.append(line)
            message = json.loads(line)  # anything that is not JSON-RPC fails here
            if message.get("id") == request_id:
                return message

    def handshake(self) -> tuple[float, list[str]]:
        """``initialize`` + ``tools/list``; returns (seconds to the tool list, names)."""
        init = self.request(
            1,
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "hdl-kgraph-tests", "version": "0"},
            },
        )
        assert "result" in init, init
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        listed = self.request(2, "tools/list", {})
        elapsed = time.perf_counter() - self.started
        return elapsed, [tool["name"] for tool in listed["result"]["tools"]]

    def call(self, request_id: int, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        reply = self.request(request_id, "tools/call", {"name": tool, "arguments": arguments})
        assert "result" in reply, reply
        result: dict[str, Any] = reply["result"]
        return result

    def close(self) -> None:
        if self.proc.stdin is not None and not self.proc.stdin.closed:
            with contextlib.suppress(OSError):
                self.proc.stdin.close()  # EOF: the stdio server shuts down cleanly
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self._reader.join(timeout=5)
        self._stderr_reader.join(timeout=5)
        self.stderr = b"".join(self._stderr_chunks)
        assert self.proc.stderr is not None
        self.proc.stderr.close()
        if self.proc.stdout is not None:
            self.proc.stdout.close()

    def assert_clean_stdout(self) -> None:
        """Every byte on stdout belongs to a JSON-RPC message."""
        for line in self.stdout_lines:
            message = json.loads(line)
            assert message.get("jsonrpc") == "2.0", line


@pytest.fixture
def spawn() -> Iterator[Any]:
    servers: list[StdioServer] = []

    def start(db_path: Path) -> StdioServer:
        server = StdioServer(db_path)
        servers.append(server)
        return server

    yield start
    for server in servers:
        if server.proc.poll() is None:
            server.close()


def _text(result: dict[str, Any]) -> str:
    return " ".join(item.get("text", "") for item in result.get("content", []))


def _spawn_and_handshake(db_path: Path) -> float:
    server = StdioServer(db_path)
    try:
        elapsed, tools = server.handshake()
        assert "find_module" in tools and len(tools) == 13, tools
    finally:
        server.close()
    server.assert_clean_stdout()
    return elapsed


def test_handshake_answers_and_stdout_is_only_json_rpc(db: Path, spawn: Any) -> None:
    server = spawn(db)
    elapsed, tools = server.handshake()
    assert len(tools) == 13
    assert elapsed < HANDSHAKE_TIMEOUT_S
    result = server.call(3, "find_module", {"name": "simple_counter"})
    assert not result.get("isError"), result
    server.close()
    server.assert_clean_stdout()
    # fastmcp's banner (and with it the blocking PyPI update check) is off.
    assert b"FastMCP" not in server.stderr
    assert b"Update available" not in server.stderr


def test_back_to_back_spawns_all_connect(db: Path) -> None:
    timings = [_spawn_and_handshake(db) for _ in range(SPAWNS)]
    assert len(timings) == SPAWNS


def test_concurrent_spawns_all_connect(db: Path) -> None:
    with ThreadPoolExecutor(CONCURRENT) as pool:
        timings = list(pool.map(_spawn_and_handshake, [db] * CONCURRENT))
    assert len(timings) == CONCURRENT


def test_missing_database_starts_and_reports_on_the_first_call(tmp_path: Path, spawn: Any) -> None:
    server = spawn(tmp_path / ".hdl-kgraph" / "graph.db")
    _, tools = server.handshake()
    assert len(tools) == 13
    result = server.call(3, "find_module", {"name": "simple_counter"})
    assert result.get("isError") is True, result
    assert "graph database not found" in _text(result)
    server.close()
    server.assert_clean_stdout()
    assert b"database not found" in server.stderr  # the startup warning


def test_locked_database_starts_and_reports_a_retriable_error(
    tmp_path: Path, fixtures_dir: Path, spawn: Any
) -> None:
    """Before #181 the pre-handshake schema check waited out the 5 s busy
    timeout on a locked database and then died with a traceback, so the
    assistant saw a failed server. Now the handshake ignores the database."""
    root = tmp_path / "proj"
    root.mkdir()
    shutil.copy(fixtures_dir / "simple_counter.sv", root / "simple_counter.sv")
    run_build(root)
    db_path = root / ".hdl-kgraph" / "graph.db"
    blocker = sqlite3.connect(db_path)
    blocker.isolation_level = None
    try:
        # EXCLUSIVE locking mode blocks readers even under WAL.
        blocker.execute("PRAGMA locking_mode = EXCLUSIVE")
        blocker.execute("BEGIN IMMEDIATE")
        blocker.execute("UPDATE meta SET value = value WHERE key = 'root'")
        server = spawn(db_path)
        _, tools = server.handshake()
        assert len(tools) == 13
        result = server.call(3, "find_module", {"name": "simple_counter"})
        assert result.get("isError") is True, result
        assert "retry shortly" in _text(result)
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    # The lock is gone: the same server now answers (the error is not cached).
    result = server.call(4, "find_module", {"name": "simple_counter"})
    assert not result.get("isError"), result
    server.close()
    server.assert_clean_stdout()
    assert b"Traceback" not in server.stderr


def test_incompatible_schema_starts_and_reports_on_the_first_call(
    db: Path, tmp_path: Path, spawn: Any
) -> None:
    # Used to be a pre-handshake exit; now the schema message is a tool error.
    old = tmp_path / "old.db"
    shutil.copy(db, old)
    with contextlib.closing(sqlite3.connect(old)) as conn:
        conn.execute("UPDATE meta SET value = '0' WHERE key = 'schema_version'")
        conn.commit()
    server = spawn(old)
    _, tools = server.handshake()
    assert len(tools) == 13
    result = server.call(3, "find_module", {"name": "simple_counter"})
    assert result.get("isError") is True, result
    assert "schema version" in _text(result)
    server.close()
    server.assert_clean_stdout()
    # An expected storage error is a one-line log, not a multi-KB traceback
    # (enough on its own to fill a Windows pipe buffer).
    assert b"Traceback" not in server.stderr
