"""An ``update`` by another tool than the one that wrote the database (#526).

A fix in the tool changes what the same sources mean, so a database the old one
wrote can hide a clock-domain crossing the new one lists. ``update`` rebuilds it
once, also when no file changed. The update == build side, on both link paths, is
in ``test_incremental_equivalence.py``.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

import hdl_kgraph.pipeline as pipeline
from hdl_kgraph import __version__
from hdl_kgraph.cli.main import main
from hdl_kgraph.pipeline import TOOL_META, UpdateReport, default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore

_VERSION = f"the tool changed (0.0.1 -> {__version__})"
_SOURCES = f"the installed sources of the tool changed ({__version__})"
_UNKNOWN = f"the database does not record which sources of {__version__} built it"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "top.sv").write_text("module top(input logic a, output logic y);\nendmodule\n")
    run_build(tmp_path)
    return tmp_path


def _wrote(root: Path, *, version: str | None = None, sources: str | None = None) -> None:
    """Make the database one that another tool wrote."""
    store = SqliteStore(default_db_path(root))
    if version is not None:
        store.set_meta("tool_version", version)
    if sources is None:
        store.delete_meta(TOOL_META)
    else:
        store.set_meta(TOOL_META, sources)


_OTHER_TOOLS = pytest.mark.parametrize(
    ("version", "sources", "reason"),
    [
        ("0.0.1", "other sources", _VERSION),
        ("0.0.1", None, _VERSION),  # every released version up to 2.6.0
        (None, "other sources", _SOURCES),  # a checkout that was pulled
        (None, None, _UNKNOWN),
    ],
    ids=["version", "version-only", "sources", "not-recorded"],
)


@_OTHER_TOOLS
def test_update_says_why_it_rebuilds(
    project: Path, version: str | None, sources: str | None, reason: str
) -> None:
    _wrote(project, version=version, sources=sources)
    result = CliRunner().invoke(main, ["update", str(project)])
    assert result.exit_code == 0
    assert f"full rebuild: {reason}\n" in result.output
    again = CliRunner().invoke(main, ["update", str(project)])  # once
    assert "up to date" in again.output


def test_an_unknown_version_is_said(project: Path) -> None:
    _wrote(project)
    SqliteStore(default_db_path(project)).delete_meta("tool_version")
    reason = f"the tool changed (unknown version -> {__version__})"
    assert run_update(project).full_rebuild_reason == reason


def test_an_older_version_that_updated_the_database_since(project: Path) -> None:
    """A version from before the key leaves it as it is, but writes its own version."""
    SqliteStore(default_db_path(project)).set_meta("tool_version", "0.0.1")
    assert run_update(project).full_rebuild_reason == _VERSION
    assert run_update(project).up_to_date


def test_the_same_tool_writes_nothing(project: Path) -> None:
    db = default_db_path(project)
    before = db.read_bytes()
    assert run_update(project).up_to_date
    assert db.read_bytes() == before
    with closing(sqlite3.connect(db)) as conn:  # nothing waits in a WAL file either
        assert conn.execute("PRAGMA wal_checkpoint").fetchone()[1] == 0


@_OTHER_TOOLS
def test_detect_changes_says_that_the_next_update_rebuilds(
    project: Path, version: str | None, sources: str | None, reason: str
) -> None:
    """No file changed, so the list stays empty and the exit code 0."""
    command = ["detect-changes", str(project)]
    clean = CliRunner().invoke(main, command)
    assert (clean.exit_code, clean.output) == (0, "")
    clean = CliRunner().invoke(main, [*command, "--json"])
    assert json.loads(clean.output) == {"changed": [], "added": [], "removed": []}
    _wrote(project, version=version, sources=sources)
    text = CliRunner().invoke(main, command)
    assert (text.exit_code, text.stdout) == (0, "")
    assert text.stderr == f"note: {reason}; the next `update` rebuilds the database\n"
    as_json = CliRunner().invoke(main, [*command, "--json"])
    assert as_json.exit_code == 0
    assert list(json.loads(as_json.stdout).items())[-1] == ("tool_changed", reason)
    # A changed file is still what decides the exit code.
    (project / "top.sv").write_text("module top; endmodule\n")
    text = CliRunner().invoke(main, command)
    assert (text.exit_code, text.stdout) == (1, "M top.sv\n")
    assert reason in text.stderr


def test_watch_rebuilds_when_it_starts(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("watchdog")
    from hdl_kgraph import watch

    monkeypatch.setattr(watch, "watch_loop", lambda *_args, **_kwargs: 0)
    _wrote(project, sources="other sources")
    reports: list[UpdateReport] = []
    watch.run_watch(project, on_report=reports.append)
    assert [r.full_rebuild_reason for r in reports] == [_SOURCES]


def test_sources_installed_during_a_build_are_not_recorded(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The running tool is the one from before: the next update rebuilds."""
    pipeline._tool_fingerprint.cache_clear()
    real = Path.read_bytes

    def upgrade(_line: str) -> None:
        monkeypatch.setattr(
            Path, "read_bytes", lambda p: real(p) + (b"#" if p.name == "rdc.py" else b"")
        )

    try:
        run_build(project, progress=upgrade)
        pipeline._tool_fingerprint.cache_clear()  # another process
        assert run_update(project).full_rebuild_reason == _SOURCES
        assert run_update(project).up_to_date
    finally:
        monkeypatch.undo()
        pipeline._tool_fingerprint.cache_clear()
