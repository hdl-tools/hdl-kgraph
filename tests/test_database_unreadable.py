"""A database in WAL mode where SQLite cannot do WAL (#525).

A build leaves the database in SQLite's WAL mode. On a file system without shared
memory, as some network file systems are, SQLite refuses to read it at all:
``update`` stopped with an ``OperationalError`` and the readers with a traceback.
SQLite's own ``unix-dotfile`` VFS, which has no shared memory, stands in for it.
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

import hdl_kgraph.storage.sqlite_store as sqlite_store
from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.merge import MergeError, run_merge
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import (
    DatabaseUnreadableError,
    SchemaVersionError,
    SqliteStore,
)

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="SQLite has no unix-dotfile VFS on Windows"
)

_TOP = """module top(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
"""
_REASON = (
    "the database cannot be read here: unable to open database file (it is in SQLite's WAL "
    "mode, which needs shared memory and a writable directory)"
)


@pytest.fixture
def built(tmp_path: Path) -> Path:
    """A project with a database written where WAL works."""
    root = tmp_path / "src"
    root.mkdir()
    (root / "top.sv").write_text(_TOP)
    run_build(root)
    assert SqliteStore(default_db_path(root)).in_wal_mode()
    return root


@pytest.fixture
def moved(built: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The same, read from here on where SQLite has no shared memory."""
    real = sqlite3.connect

    def connect(database: Any, uri: bool = False, **kwargs: Any) -> sqlite3.Connection:
        name = f"{database}&vfs=unix-dotfile" if uri else f"file:{database}?vfs=unix-dotfile"
        return real(name, uri=True, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    return built


def _rows(root: Path) -> dict[str, list[tuple[Any, ...]]]:
    with contextlib.closing(sqlite3.connect(default_db_path(root))) as conn:
        return {
            table: sorted(conn.execute(f"SELECT * FROM {table}").fetchall(), key=repr)
            for table in ("nodes", "edges", "files", "file_irs", "ref_index", "summaries")
        }


@pytest.mark.parametrize("bounded", [True, False], ids=["bounded", "inmem"])
@pytest.mark.parametrize("changed", [True, False], ids=["changed", "unchanged"])
def test_update_rebuilds(moved: Path, bounded: bool, changed: bool) -> None:
    if changed:
        (moved / "top.sv").write_text(_TOP.replace("(posedge cb) q", "(posedge ca) q"))
    options = BuildOptions(bounded_link=bounded)
    assert run_update(moved, options=options).full_rebuild_reason == _REASON
    updated = _rows(moved)
    assert run_update(moved, options=options).up_to_date
    run_build(moved, options=options)
    assert updated == _rows(moved)


def test_update_says_why(moved: Path) -> None:
    result = CliRunner().invoke(main, ["update", str(moved)])
    assert result.exit_code == 0
    assert f"full rebuild: {_REASON}\n" in result.output


@pytest.mark.parametrize(
    "command",
    [
        ["query", "cdc"],
        ["query", "clock-domains", "--json"],
        ["query", "subsystems"],
        ["query", "modules"],
        ["tools", "clock-domains"],
        ["lint"],
        ["metrics"],
        ["mental-model"],
        ["discrepancies"],
        ["status"],
        ["tree"],
        ["impact", "top"],
        ["review"],
    ],
    ids=" ".join,
)
def test_readers_name_the_cause(moved: Path, command: list[str]) -> None:
    db = default_db_path(moved)
    result = CliRunner().invoke(main, [*command, "--db", str(db)])
    assert (result.exit_code, result.stdout) == (2, "")
    assert result.stderr == (
        f"Error: {db}: {_REASON}; run `hdl-kgraph build` to write it anew here, or copy it "
        "to a local directory\n"
    )


def test_detect_changes_names_the_cause(moved: Path) -> None:
    result = CliRunner().invoke(main, ["detect-changes", str(moved)])
    assert result.exit_code == 2
    assert _REASON in result.stderr


def test_the_readers_work_after_an_update(moved: Path) -> None:
    run_update(moved)
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(moved))])
    assert result.exit_code == 0
    assert "a_q" in result.output


def test_merge_names_the_source(moved: Path, tmp_path: Path) -> None:
    db = default_db_path(moved)
    with pytest.raises(MergeError) as error:
        run_merge([db], tmp_path / "merged.db")
    assert str(error.value).startswith(f"{db}: {_REASON}")


def test_the_mcp_server_names_the_cause(moved: Path) -> None:
    pytest.importorskip("fastmcp")
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    from hdl_kgraph.mcp.server import create_server

    async def call() -> None:
        async with Client(create_server(default_db_path(moved))) as client:
            await client.call_tool("clock_domains", {})

    with pytest.raises(ToolError) as error:
        asyncio.run(call())
    assert _REASON in str(error.value)


def test_a_locked_database_is_no_reason_to_rebuild(
    built: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sqlite_store, "_BUSY_TIMEOUT_MS", 50)
    db = default_db_path(built)
    with contextlib.closing(sqlite3.connect(db, isolation_level=None)) as holder:
        holder.execute("PRAGMA locking_mode = EXCLUSIVE")
        holder.execute("BEGIN IMMEDIATE")
        holder.execute("INSERT INTO meta VALUES ('held', '1')")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            run_update(built)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            SqliteStore(db).load_meta()
        holder.execute("ROLLBACK")
    assert run_update(built).up_to_date


def test_a_file_that_is_no_database(moved: Path) -> None:
    db = default_db_path(moved)
    db.write_text("not a database, but long enough to look at its header\n" * 4)
    with pytest.raises(SchemaVersionError, match="is not an hdl-kgraph database") as error:
        SqliteStore(db).load_meta()
    assert not isinstance(error.value, DatabaseUnreadableError)
    reason = run_update(moved).full_rebuild_reason
    assert reason == f"{db} is not an hdl-kgraph database"


@pytest.mark.parametrize("damage", ["overwritten", "cut"])
def test_a_damaged_database_is_no_reason_to_rebuild(built: Path, damage: str) -> None:
    """Its cause is another one, and a copy of it is damaged too."""
    db = default_db_path(built)
    data = db.read_bytes()
    db.write_bytes(data[:6000] if damage == "cut" else data[:4096] + b"\xff" * 8192 + data[12288:])
    damaged = db.read_bytes()
    with pytest.raises(sqlite3.DatabaseError, match="malformed"):
        run_update(built)
    assert db.read_bytes() == damaged
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert result.exit_code == 1
    assert isinstance(result.exception, sqlite3.DatabaseError)
    assert "cannot be read here" not in result.output
