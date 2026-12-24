"""A clock object that defines its clock on no net is said (#532).

Only an object whose name no net has was a ``sdc_clock`` entry. One that fits
several copies of a net, asks for a port where only an internal net has the name,
or has no query, defined the clock on nothing too, without a word: what other
commands declare for that clock had no effect. One that fits several copies which
are analysed as one defines the clock on each, and is said so. No verdict
changes. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import (
    CDC_READING,
    CDC_READING_META,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_clock_objects"
_CREATE = "create_clock -name k -period 10"
_GENERATE = "create_generated_clock -name k -divide_by 2 -source [get_ports ca]"
_GROUPS = "set_clock_groups -asynchronous -group {a b} -group k"
_HOW = "a longer path names one, a glob in the path all of them"
_FIT = "it fits 2 copies ({}, x/{}) and names none of them: " + _HOW
_BARE = "a name without a query is not read: write "
_NO_PORT = "no port has the name: write [get_nets {}] for the internal net"


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _built(root: Path, fixtures: Path, design: str, line: str) -> tuple[dict[str, Any], list[str]]:
    shutil.copy(fixtures / _DIR / design, root)
    clock_lines = (fixtures / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(f"{clock_lines}{line}\n{_GROUPS}\n")
    report = run_build(root)
    return _payload(root), [w for w in report.warnings if "SDC" in w]


def _declared(payload: dict[str, Any], signal: str = "r") -> list[bool]:
    return sorted(
        bool(e.get("declared_async")) for e in payload["cdc_suspects"] if e["signal_name"] == signal
    )


@pytest.mark.parametrize("command", [_CREATE, _GENERATE])
@pytest.mark.parametrize(
    ("design", "obj", "name", "why"),
    [
        # A path that fits an instance of leaf and one of other.
        ("paths.sv", "[get_nets p/div]", "p/div", _FIT.format("p/div", "p/div")),
        ("paths.sv", "[get_nets {p/di*}]", "p/di*", _FIT.format("{p/di*}", "p/di*")),
        (
            "paths.sv",
            "[get_pins p/div_reg/Q]",
            "p/div_reg/Q",
            _FIT.format("p/div_reg/Q", "p/div_reg/Q"),
        ),
        # No port has the name, but a net has.
        ("one.sv", "[get_ports div]", "div", _NO_PORT.format("div")),
        ("apart.sv", "[get_ports div]", "div", _NO_PORT.format("div")),
        ("apart.sv", "{*/div}", "*/div", _NO_PORT.format("{*/div}")),
        # No query.
        (
            "one.sv",
            "div",
            "div",
            _BARE + "[get_ports div], or [get_nets div] for an internal net",
        ),
        ("apart.sv", '"u/div"', "u/div", _BARE + "[get_nets u/div] for an internal net"),
    ],
)
def test_a_clock_on_no_net_is_said(
    tmp_path: Path, fixtures_dir: Path, command: str, design: str, obj: str, name: str, why: str
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"{command} {obj}")
    why = why.replace("x/p/di*", "{x/p/di*}")
    assert True not in _declared(payload)
    (row,) = payload["unmatched_names"]
    assert (row["source"], row["name"], row["clock"], row["line"]) == ("sdc_clock", name, "k", 3)
    assert warnings == [f"SDC clock 'k' object {name!r} (c.sdc:3) matches no net; {why}"]
    shown = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert f"{name} (SDC clock k, c.sdc:3; {why})" in shown.output


@pytest.mark.parametrize("command", [_CREATE, _GENERATE])
@pytest.mark.parametrize(
    ("design", "obj", "declared"),
    [
        ("one.sv", "[get_nets div]", [True]),
        ("one.sv", "[get_pins div]", [True]),
        ("one.sv", "[get_pins div_reg/Q]", [True]),
        ("apart.sv", "[get_nets u/div]", [False, True]),
        ("apart.sv", "[get_nets {u/div v/div}]", [True]),
        ("apart.sv", "[get_nets {*/div}]", [True]),
        ("apart.sv", "[get_nets -hierarchical div]", [True]),
        ("paths.sv", "[get_nets x/p/div]", [False, False, True]),
        # A port that clocks no register, and a clock without an object.
        ("one.sv", "[get_ports d]", [False]),
        ("one.sv", "", [False]),
        ("one.sv", "-add -waveform {0 5}", [False]),
        ("one.sv", "-comment div", [False]),
    ],
)
def test_no_word_of_the_others(
    tmp_path: Path, fixtures_dir: Path, command: str, design: str, obj: str, declared: list[bool]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"{command} {obj}")
    assert (_declared(payload), payload.get("unmatched_names"), warnings) == (declared, None, [])


def test_copies_that_are_analysed_as_one(tmp_path: Path, fixtures_dir: Path) -> None:
    """``s/dv`` fits ``s``, ``p/s`` and ``x/p/s``, all of one module: the clock is
    defined on each, as before, and that is said."""
    text = (fixtures_dir / _DIR / "paths.sv").read_text()
    at_top = text.replace("  w x (", "  sub s (.ck(ca), .d(d[0]), .q());\n  w x (")
    (tmp_path / _DIR).mkdir()
    (tmp_path / _DIR / "paths.sv").write_text(at_top)
    shutil.copy(fixtures_dir / _DIR / "clocks.sdc", tmp_path / _DIR)
    root = tmp_path / "build"
    root.mkdir()
    payload, warnings = _built(root, tmp_path, "paths.sv", f"{_CREATE} [get_nets s/dv]")
    assert True in _declared(payload)
    assert payload["unmatched_names"] == [
        {
            "source": "sdc_clock_copies",
            "name": "s/dv",
            "clock": "k",
            "file": "c.sdc",
            "line": 3,
            "copies": ["p/s/dv", "s/dv", "x/p/s/dv"],
        }
    ]
    fits = "3 copies (p/s/dv, s/dv, x/p/s/dv) that are analysed as one, and is defined on each"
    fits = f"{fits}: {_HOW}"
    assert warnings == [f"SDC clock 'k' object 's/dv' (c.sdc:3) fits {fits}"]
    shown = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(root))])
    assert f"several copies: s/dv (SDC clock k, c.sdc:3; {fits})." in shown.output


@pytest.mark.parametrize("obj", ["p/s/dv", "x/p/s/dv", "*/s/dv"])
def test_the_forms_the_warning_names(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    line = f"{_CREATE} [get_nets {{{obj}}}]"
    payload, warnings = _built(tmp_path, fixtures_dir, "paths.sv", line)
    assert True in _declared(payload)
    if obj != "p/s/dv":  # itself the end of x/p/s/dv
        assert warnings == []


def test_two_designs_with_the_path_are_no_two_copies(tmp_path: Path, fixtures_dir: Path) -> None:
    """The path fits one instance below each of two tops."""
    text = (fixtures_dir / _DIR / "apart.sv").read_text()
    (tmp_path / "tb.sv").write_text(text[text.index("module top") :].replace("top(", "tb("))
    payload, warnings = _built(tmp_path, fixtures_dir, "apart.sv", f"{_CREATE} [get_nets u/div]")
    assert (payload.get("unmatched_names"), warnings) == (None, [])


# -- update --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "reparsed"),
    [
        (f"{_CREATE} [get_ports div]", {}),
        (f"{_CREATE} div", {"c.sdc": "clock objects without a query not recorded"}),
    ],
)
def test_update_says_it_once(
    tmp_path: Path,
    fixtures_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    line: str,
    reparsed: dict[str, str],
) -> None:
    with monkeypatch.context() as patched:
        patched.setattr(clocks, "clock_object_notes", lambda *_a: {})
        payload, _w = _built(tmp_path, fixtures_dir, "one.sv", line)
    assert "unmatched_names" not in payload
    with closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
        conn.execute("UPDATE meta SET value = 'clock-names' WHERE key = ?", (CDC_READING_META,))
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )
        conn.execute("UPDATE nodes SET attrs = json_remove(attrs, '$.bare')")
    report = run_update(tmp_path)
    assert (report.full_rebuild_reason, report.up_to_date, report.reparsed) == (
        None,
        False,
        reparsed,
    )
    assert [u["name"] for u in _payload(tmp_path)["unmatched_names"]] == ["div"]
    assert SqliteStore(default_db_path(tmp_path)).load_meta()[CDC_READING_META] == CDC_READING
    assert run_update(tmp_path).up_to_date
