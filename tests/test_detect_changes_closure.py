"""``detect-changes --closure`` lists what the next ``update`` parses again (#536).

It listed the stored dependents of a changed file only: not a file whose macro
tests give another result now, nor one that includes a header which was missing.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from hdl_kgraph import pipeline
from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.pipeline import default_db_path, preview_update, run_build, run_update
from hdl_kgraph.storage.sqlite_store import UPDATE_PENDING_META

_FILES = {
    # `G comes from a.sv; b.sv only tests it, c.sv expands `W.
    "a.sv": "`ifndef G\n`define G\n`endif\nmodule a; endmodule\n",
    "b.sv": "`ifdef G\nmodule b; endmodule\n`endif\n",
    "c.sv": '`include "h.svh"\nmodule c(input logic [`W:0] x); endmodule\n',
    "d.sv": 'module d;\n  `include "new.svh"\nendmodule\n',
    "h.svh": '`include "mid.inc"\n',
    "mid.inc": "`define W 3\n",
}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    for name, text in _FILES.items():
        (tmp_path / name).write_text(text)
    run_build(tmp_path)
    return tmp_path


def _detect(root: Path, *args: str) -> click.testing.Result:
    return CliRunner().invoke(main, ["detect-changes", str(root), *args])


def _edit(root: Path, name: str) -> None:
    match name:
        case "macro":
            (root / "a.sv").write_text("module a; endmodule\n")
        case "header":
            (root / "new.svh").write_text("  logic n;\n")
        case "nested":
            (root / "mid.inc").write_text("`define W 7\n")


_LISTED = {
    "macro": ("M a.sv\n", "~ b.sv (`G no longer defined)\n"),
    "header": ("A new.svh\n", "~ d.sv (include 'new.svh' now resolvable)\n"),
    "nested": ("M mid.inc\n", "~ c.sv (uses `W)\n~ h.svh (includes mid.inc)\n"),
}


@pytest.mark.parametrize("edit", _LISTED)
def test_the_closure_is_what_an_update_parses(root: Path, edit: str) -> None:
    _edit(root, edit)
    changed, dirtied = _LISTED[edit]
    plain, closure = _detect(root), _detect(root, "--closure")
    assert (plain.exit_code, plain.output) == (1, changed)
    assert (closure.exit_code, closure.output) == (1, changed + dirtied)
    listed = {line[2:].split(" (")[0] for line in closure.output.splitlines()}
    report = run_update(root)
    assert set(report.reparsed) == listed - {"mid.inc"}  # no source file by itself
    assert _detect(root, "--closure").output == ""


@pytest.mark.parametrize("bounded", [True, False], ids=["bounded", "inmem"])
@pytest.mark.parametrize("edit", _LISTED)
def test_a_preview_writes_nothing(root: Path, edit: str, bounded: bool) -> None:
    _edit(root, edit)
    options = BuildOptions(bounded_link=bounded)
    db = default_db_path(root)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    preview = preview_update(root, options=options)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    reparsed = run_update(root, options=options).reparsed
    assert {path: preview.reparsed[path] for path in reparsed} == reparsed


def test_a_file_that_calls_a_changed_package_task(tmp_path: Path, fixtures_dir: Path) -> None:
    """Known only once the package is parsed."""
    for name in ("sync_pkg.sv", "qualified.sv"):
        source = fixtures_dir / "package_task_sync" / name
        (tmp_path / name).write_text(source.read_text())
    run_build(tmp_path)
    package = tmp_path / "sync_pkg.sv"
    package.write_text(package.read_text().replace("s2 = s1; s1 = d;", "s1 = d; s2 = s1;"))
    assert "~ qualified.sv (calls package task" in _detect(tmp_path, "--closure").output


def test_a_like_named_module_that_shares_a_header(tmp_path: Path) -> None:
    """Known only once the new file is parsed (#512)."""
    text = 'module top(input logic c, d);\n  logic q;\n  `include "cap.svh"\nendmodule\n'
    (tmp_path / "cap.svh").write_text("  always_ff @(posedge c) q <= d;\n")
    (tmp_path / "a.sv").write_text(text)
    run_build(tmp_path)
    (tmp_path / "b.sv").write_text(text)
    assert _detect(tmp_path, "--closure").output == (
        "A b.sv\n~ a.sv (another module top includes cap.svh too)\n"
    )


def test_json(root: Path) -> None:
    _edit(root, "macro")
    assert json.loads(_detect(root, "--closure", "--json").stdout) == {
        "changed": ["a.sv"],
        "added": [],
        "removed": [],
        "closure": [{"path": "b.sv", "via": "`G no longer defined"}],
    }
    assert "closure" not in json.loads(_detect(root, "--json").stdout)


# -- the update would rebuild everything ---------------------------------------------


def test_the_reason_for_a_rebuild_is_said_with_closure_only(root: Path) -> None:
    result = _detect(root, "-D", "X", "--closure")
    reason = "build options changed (defines/incdirs/sources/libraries)"
    # No file changed, and that is what the exit code says.
    assert (result.exit_code, result.stdout) == (0, "")
    assert result.stderr == f"note: {reason}; the next `update` rebuilds the database\n"
    answer = _detect(root, "-D", "X", "--closure", "--json")
    assert (answer.exit_code, json.loads(answer.stdout)["rebuild"]) == (0, reason)
    plain = _detect(root, "-D", "X")
    assert (plain.exit_code, plain.output) == (0, "")


def test_the_dependents_are_listed_with_the_reason(root: Path) -> None:
    _edit(root, "nested")
    result = _detect(root, "-D", "X", "--closure")
    assert (result.exit_code, result.stdout) == (1, "".join(_LISTED["nested"]))
    assert "note: build options changed" in result.stderr


def test_an_update_that_did_not_finish(root: Path) -> None:
    conn = sqlite3.connect(default_db_path(root))
    with conn:
        conn.execute("INSERT INTO meta VALUES (?, '1')", (UPDATE_PENDING_META,))
    conn.close()
    result = _detect(root, "--closure")
    assert (result.exit_code, result.stdout) == (0, "")
    assert "note: the previous update did not finish; the next `update` rebuilds" in result.stderr


def test_another_tool_is_said_once(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "_tool_fingerprint", lambda: "another")
    closure, plain = _detect(root, "--closure"), _detect(root)
    assert closure.stderr == plain.stderr
    assert closure.stderr.count("the next `update` rebuilds") == 1
    assert (closure.exit_code, plain.exit_code) == (0, 0)


def test_an_error_is_no_change(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exit code 1 would mean that files changed."""

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("simulated")

    monkeypatch.setattr("hdl_kgraph.cli.analyze.preview_update", boom)
    result = _detect(root, "--closure")
    assert result.exit_code == 2
    assert "simulated" in result.stderr


# -- against version control -----------------------------------------------------------


@pytest.fixture
def repo(root: Path) -> Path:
    (root / ".gitignore").write_text(".hdl-kgraph/\n")
    for command in (
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "t"],
    ):
        subprocess.run(["git", *command], cwd=root, check=True)
    return root


def test_git_lists_the_stored_dependents_and_says_so(repo: Path) -> None:
    (repo / "h.svh").write_text("`define W 7\n")
    _edit(repo, "header")
    plain, closure = _detect(repo, "--git"), _detect(repo, "--git", "--closure")
    assert (plain.exit_code, plain.output) == (1, "M h.svh\nA new.svh\n")
    assert closure.exit_code == 1
    assert closure.stdout == (
        "M h.svh\nA new.svh\n~ c.sv (includes h.svh)\n~ d.sv (include 'new.svh' now resolvable)\n"
    )
    assert closure.stderr == (
        "note: the list may lack files that only test a macro: those are found by a comparison "
        "with the last build, without --git, --svn, --p4 or --vcs\n"
    )


def test_git_without_a_change_or_a_database(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    same = _detect(repo, "--git", "--closure")
    assert (same.exit_code, same.output) == (0, "")
    _edit(repo, "header")
    monkeypatch.setattr("hdl_kgraph.cli.analyze.find_db", lambda _start: None)
    added = _detect(repo, "--git", "--closure")
    assert (added.exit_code, added.stdout) == (1, "A new.svh\n")
