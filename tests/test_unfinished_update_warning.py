"""Readers say that an ``update`` of the database did not finish (#524).

``update`` commits the new graph and then recomputes the summaries. Cut off in
between, the database lists the crossings of the older design; the mark it leaves
was read by the next ``update`` only. The exit codes and the JSON on stdout stay
as they are.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

import hdl_kgraph.storage.summaries as summaries
from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.merge import run_merge
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SUMMARY_INPUTS_META, UPDATE_PENDING_META, SqliteStore

_WARNING = (
    "an update of this database did not finish or is still running, so this answer may be "
    "out of date; if no update is running, run `hdl-kgraph update`"
)
_LINE = f"warning: {_WARNING}\n"
_SAFE = """module top(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) q <= a_q;
endmodule
"""
_UNSAFE = _SAFE.replace("(posedge ca) q", "(posedge cb) q")


def _fail_after_the_write(root: Path, bounded: bool = True) -> None:
    def boom(*_args: object, **_kwargs: object) -> None:
        raise MemoryError("simulated")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(summaries, "clock_summary_sql", boom)
        patch.setattr(SqliteStore, "mark_summaries_current", boom)
        with pytest.raises(MemoryError):
            run_update(root, options=BuildOptions(bounded_link=bounded))


@pytest.fixture
def good(tmp_path: Path) -> Path:
    (tmp_path / "top.sv").write_text(_SAFE)
    run_build(tmp_path)
    return tmp_path


@pytest.fixture
def failed(good: Path) -> Path:
    (good / "top.sv").write_text(_UNSAFE)
    _fail_after_the_write(good)
    return good


def _invoke(root: Path, *args: str) -> click.testing.Result:
    return CliRunner().invoke(main, [*args, "--db", str(default_db_path(root))])


def test_the_stored_answer_is_the_older_design(failed: Path) -> None:
    """What the warning is about; the graph is the new one already."""
    result = _invoke(failed, "query", "cdc")
    assert (result.exit_code, result.stdout) == (0, "no CDC suspects found\n")
    assert result.stderr == _LINE
    assert run_update(failed).full_rebuild_reason == "the previous update did not finish"
    result = _invoke(failed, "query", "cdc")
    assert "a_q" in result.stdout
    assert result.stderr == ""


#: The commands with a --db option that do not answer from the database.
_NO_ANSWER = {"build", "update", "merge", "watch", "serve", "setup"}
_ARGUMENTS = {"name": "top", "module": "top", "target": "top", "signal": "a_q"}


def _commands(group: click.Group, path: tuple[str, ...] = ()) -> Iterator[tuple[str, ...]]:
    ctx = click.Context(group)
    for name in group.list_commands(ctx):
        command = group.get_command(ctx, name)
        assert command is not None
        if isinstance(command, click.Group):
            yield from _commands(command, (*path, name))
            continue
        params = {p.name: p for p in command.params}
        if "db_path" not in params or name in _NO_ANSWER or (*path, name) == ("bench", "agent"):
            continue
        arguments = [_ARGUMENTS[n] for n, p in params.items() if p.required and n is not None]
        yield (*path, name, *arguments)
        if "as_json" in params:
            yield (*path, name, *arguments, "--json")


@pytest.mark.parametrize("command", list(_commands(main)), ids=" ".join)
def test_every_reader_warns_and_keeps_its_output(
    good: Path, command: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mark alone is set here, so the two answers are of one database."""
    monkeypatch.chdir(good)  # detect-changes, and what visualize / export write
    before = _invoke(good, *command)
    assert _WARNING not in before.output
    SqliteStore(default_db_path(good)).set_meta(UPDATE_PENDING_META, "1")
    after = _invoke(good, *command)
    assert after.exit_code == before.exit_code
    assert after.stderr.count(_LINE) == 1
    if "--json" in command or command[0] == "tools":
        old, new = json.loads(before.stdout), json.loads(after.stdout)
        if isinstance(new, dict):
            assert list(new)[-1] == "database_warning"
            assert new.pop("database_warning") == _WARNING
        if "trust" in new:  # mental-model says it where its reader looks first
            assert new["trust"]["warnings"].pop(0) == _WARNING
        if command[:2] != ("bench", "context"):  # its rows hold timings
            assert new == old


def test_the_commands_are_all_here() -> None:
    commands = {" ".join(c) for c in _commands(main)}
    assert {"query cdc", "query cdc --json", "query rdc", "tools clock-domains"} <= commands
    assert {"status", "lint", "metrics", "tree", "export", "detect-changes"} <= commands


def test_json_after_a_failed_update(failed: Path) -> None:
    result = _invoke(failed, "query", "rdc", "--json")
    assert (result.exit_code, result.stderr) == (0, _LINE)
    assert json.loads(result.stdout)["database_warning"] == _WARNING
    # A list has no place for the key: stderr says it.
    result = _invoke(failed, "query", "cdc", "--json")
    assert (result.exit_code, result.stderr) == (0, _LINE)
    assert json.loads(result.stdout) == []


def test_the_mark_of_a_settings_refresh_counts_too(good: Path) -> None:
    """A ``[cdc]`` change with no file change sets this mark only (#454)."""
    SqliteStore(default_db_path(good)).begin_summary_refresh()
    assert _invoke(good, "query", "cdc").stderr == _LINE


def test_no_warning_on_a_good_database(good: Path, tmp_path: Path) -> None:
    store = SqliteStore(default_db_path(good))
    assert store.unfinished_update_warning() is None
    (good / "top.sv").write_text(_UNSAFE)
    for bounded in (True, False):
        run_update(good, options=BuildOptions(bounded_link=bounded))
        assert store.unfinished_update_warning() is None
        (good / "top.sv").write_text(_UNSAFE + "// c\n")
    merged = tmp_path / "merged.db"
    run_merge([default_db_path(good)], merged)
    assert SqliteStore(merged).unfinished_update_warning() is None
    # A database from before the mark (#454) is not suspect.
    store.delete_meta(SUMMARY_INPUTS_META)
    assert _invoke(good, "query", "cdc").stderr == ""


def test_an_unreadable_database_keeps_its_own_error(tmp_path: Path) -> None:
    (tmp_path / "x.db").write_text("no database at all, but long enough to be read as one")
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(tmp_path / "x.db")])
    assert result.exit_code != 0 and _WARNING not in result.output


# -- the MCP server --------------------------------------------------------------


def test_mcp_answers_say_it(failed: Path) -> None:
    from hdl_kgraph.mcp.server import GraphContext

    ctx = GraphContext(default_db_path(failed))
    answer = ctx.run(lambda q: q.clock_domains())
    assert list(answer)[-1] == "database_warning"
    assert answer["database_warning"] == _WARNING
    assert answer["cdc_suspect_count"] == 0  # the older design
    model = ctx.run(lambda q: q.mental_model())
    assert model["trust"]["warnings"][0] == model["database_warning"] == _WARNING
    run_update(failed)
    answer = ctx.run(lambda q: q.clock_domains())
    assert "database_warning" not in answer and answer["cdc_suspect_count"] == 1


def test_mcp_sees_an_update_that_starts_during_the_read(good: Path) -> None:
    from hdl_kgraph.mcp.server import GraphContext

    def read(q: GraphQuery) -> dict[str, object]:
        SqliteStore(q.db_path).set_meta(UPDATE_PENDING_META, "1")
        return {"items": []}

    assert GraphContext(default_db_path(good)).run(read)["database_warning"] == _WARNING


def test_mcp_tool_answer(failed: Path) -> None:
    pytest.importorskip("fastmcp")
    import asyncio

    from fastmcp import Client

    from hdl_kgraph.mcp.server import create_server

    async def call() -> dict[str, object]:
        server = create_server(default_db_path(failed))
        assert "database_warning" in (server.instructions or "")
        async with Client(server) as client:
            return (await client.call_tool("clock_domains", {})).data

    assert asyncio.run(call())["database_warning"] == _WARNING


def test_a_failure_before_the_write_leaves_the_last_good_database(good: Path) -> None:
    """``--no-bounded-link`` computes the summaries before it writes."""
    import hdl_kgraph.pipeline as pipeline

    def boom(*_args: object, **_kwargs: object) -> None:
        raise MemoryError("simulated")

    (good / "top.sv").write_text(_UNSAFE)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pipeline, "build_summaries", boom)
        with pytest.raises(MemoryError):
            run_update(good, options=BuildOptions(bounded_link=False))
    assert _invoke(good, "query", "cdc").stderr == ""
    assert not run_update(good).up_to_date


def test_the_in_memory_link_cut_off_after_the_write(good: Path) -> None:
    (good / "top.sv").write_text(_UNSAFE)
    _fail_after_the_write(good, bounded=False)
    assert _invoke(good, "query", "cdc").stderr == _LINE
