"""VHDL forms that hid their crossings (#624).

A signal named like an object of a standard library (``error``, ``read``), an
edge function with its library before it, and an assignment whose target does
not stand first: a selected one, or an aggregate.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LINE = "m <= error;"
_CONTEXT = "library ieee; use ieee.std_logic_1164.all;\n"
_WORDS = [
    "error", "read", "write", "line", "text", "note", "now", "input", "output", "real", "bit",
    "warning", "side", "width", "integer", "string",
]  # fmt: skip


def _build(root: Path) -> tuple[dict[str, Any], Any]:
    """The clock summary, on which both builders and the database agree, and
    the graph."""
    run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload, graph


def _rows(root: Path) -> list[tuple[str, str, str, str]]:
    return sorted(
        (
            e["signal_name"],
            e["driver_domain"],
            e["reader_domain"],
            e["synchronizer"]["kind"] if e["synchronizer"] else e["why"],
        )
        for e in _build(root)[0]["cdc_suspects"]
    )


def _stubs(root: Path) -> set[str]:
    """The nets the design reads or drives, but does not declare."""
    return {
        data["name"]
        for _, data in _build(root)[1].nodes(data=True)
        if data["kind"] is NodeKind.SIGNAL and data["attrs"].get("unresolved")
    }


def _text(fixtures_dir: Path, line: str = _LINE) -> str:
    text = (fixtures_dir / "vhdl_library_names" / "top.vhd").read_text()
    assert text.count(f"  {_LINE}\n") == 1
    return text.replace(f"  {_LINE}\n", f"  {line}\n")


@pytest.mark.parametrize("word", [*_WORDS, "ERROR", "Read"])
def test_a_signal_with_a_library_word(tmp_path: Path, fixtures_dir: Path, word: str) -> None:
    text = _text(fixtures_dir).replace("signal error", f"signal {word}")
    text = text.replace("error <= d", f"{word.lower()} <= d").replace(
        _LINE, f"m <= {word.upper()};"
    )
    (tmp_path / "top.vhd").write_text(text)
    assert _rows(tmp_path) == [("m", "ca", "cb", "no_synchronizer")]
    assert _stubs(tmp_path) == set()


@pytest.mark.parametrize(
    "line",
    [
        "with en select m <= error when '1', '0' when others;",
        "with error select m <= d when '1', '0' when others;",
        "with en select m <= d when error, '0' when others;",
        "with en select? m <= error when '1', '0' when others;",
        "with en select w(0) <= error when '1', '0' when others; m <= w(0);",
        "with en select (m, n) <= std_logic_vector'(error & d) when '1', \"00\" when others;",
        "(m, n) <= std_logic_vector'(error & d);",
        "(0 => m, 1 => n) <= std_logic_vector'(error & d);",
        "(m, n) <= std_logic_vector'(error & d) when en = '1' else \"00\";",
        "process (all) begin with en select m <= error when '1', '0' when others; end process;",
        "process (all) begin m <= error when en = '1' else '0'; end process;",
        "process (all) begin (m, n) <= std_logic_vector'(error & d); end process;",
    ],
)
def test_the_target_of_an_assignment(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    (tmp_path / "top.vhd").write_text(_text(fixtures_dir, line))
    why = "logic_before_sync" if "with" in line or "when" in line else "no_synchronizer"
    assert _rows(tmp_path) == [("m", "ca", "cb", why)]


@pytest.mark.parametrize(
    "function",
    [
        "rising_edge",
        "RISING_EDGE",
        "std_logic_1164.rising_edge",
        "ieee.std_logic_1164.rising_edge",
        "IEEE.Std_Logic_1164.Falling_Edge",
    ],
)
def test_an_edge_function_with_its_library(
    tmp_path: Path, fixtures_dir: Path, function: str
) -> None:
    text = _text(fixtures_dir).replace("rising_edge(cb)", f"{function}(cb)")
    (tmp_path / "top.vhd").write_text(text)
    payload, graph = _build(tmp_path)
    assert [(e["signal_name"], e["reader_domain"]) for e in payload["cdc_suspects"]] == [
        ("m", "cb")
    ]
    edges = {
        data["attrs"].get("edge")
        for _, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CLOCKED_BY and graph.nodes[dst]["name"] == "cb"
    }
    assert edges == {"negedge" if "alling" in function else "posedge"}
    assert _stubs(tmp_path) == set()


def test_a_concurrent_register_has_no_net_of_the_library(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    line = "p <= error when ieee.std_logic_1164.rising_edge(cb);"
    (tmp_path / "top.vhd").write_text(_text(fixtures_dir, line))
    assert _rows(tmp_path) == [("error", "ca", "cb", "no_synchronizer")]
    assert _stubs(tmp_path) == set()


@pytest.mark.parametrize("name", ["a_q", "error"])
def test_two_concurrent_registers(tmp_path: Path, fixtures_dir: Path, name: str) -> None:
    line = f"n <= {name} when rising_edge(cb); p <= n when rising_edge(cb);"
    (tmp_path / "top.vhd").write_text(_text(fixtures_dir, line).replace("error", name))
    assert _rows(tmp_path) == [(name, "ca", "cb", "n_flop")]


def test_a_clock_with_a_library_word(tmp_path: Path, fixtures_dir: Path) -> None:
    text = _text(fixtures_dir).replace("cb", "input")
    (tmp_path / "top.vhd").write_text(text)
    assert _rows(tmp_path) == [("m", "ca", "input", "no_synchronizer")]


@pytest.mark.parametrize("split", [False, True], ids=["one_file", "entity_apart"])
def test_ports_with_library_words(tmp_path: Path, fixtures_dir: Path, split: bool) -> None:
    """Also when the architecture is in another file than its ports."""
    text = _text(
        fixtures_dir, "u : entity work.stage port map (ck => cb, input => error, output => p);"
    )
    if split:
        entity, rest = text.split("architecture rtl of stage", 1)
        (tmp_path / "entity.vhd").write_text(entity)
        text = f"{_CONTEXT}architecture rtl of stage{rest}"
    (tmp_path / "top.vhd").write_text(text)
    assert _rows(tmp_path) == [("input", "ca", "ck", "no_synchronizer")]
    assert _stubs(tmp_path) == set()


@pytest.mark.parametrize("use", ["work.p.all", "work.p.error"])
def test_a_signal_of_a_package(tmp_path: Path, fixtures_dir: Path, use: str) -> None:
    """As for a name no library has: the unit has a net for it."""
    (tmp_path / "p.vhd").write_text(
        f"{_CONTEXT}package p is signal error : std_logic; end package;\n"
    )
    text = _text(fixtures_dir).replace("  signal error : std_logic;\n", "")
    text = text.replace("entity top", f"use {use};\nentity top", 1)
    (tmp_path / "top.vhd").write_text(text)
    assert _rows(tmp_path) == [("m", "ca", "cb", "no_synchronizer")]
    # Without the clause nothing declares it.
    (tmp_path / "top.vhd").write_text(text.replace(f"use {use};\n", ""))
    assert _rows(tmp_path) == []
    assert _stubs(tmp_path) == set()


@pytest.mark.parametrize("kind", ["block", "generate"])
def test_an_inner_region_sees_the_signal(tmp_path: Path, fixtures_dir: Path, kind: str) -> None:
    head = "b : block begin" if kind == "block" else "b : if true generate"
    (tmp_path / "top.vhd").write_text(_text(fixtures_dir, f"{head} {_LINE} end {kind};"))
    assert _rows(tmp_path) == [("m", "ca", "cb", "no_synchronizer")]


def test_a_variable_hides_the_signal(tmp_path: Path, fixtures_dir: Path) -> None:
    line = (
        "process (cb) variable error : std_logic; begin\n"
        "    if rising_edge(cb) then error := en; m <= error; end if;\n  end process;"
    )
    (tmp_path / "top.vhd").write_text(_text(fixtures_dir, line))
    assert _rows(tmp_path) == []
    (tmp_path / "top.vhd").write_text(
        _text(fixtures_dir, line.replace("variable error", "variable x"))
    )
    assert _rows(tmp_path) == [("error", "ca", "cb", "unknown")]


def test_the_library_itself_makes_no_net(tmp_path: Path) -> None:
    (tmp_path / "top.vhd").write_text(
        "use std.textio.all;\n" + _CONTEXT + "use ieee.numeric_std.all;\n"
        "entity top is port (ca, cb, d : in std_logic; q : out std_logic); end;\n"
        "architecture a of top is\n  signal n : unsigned(3 downto 0);\n"
        "  signal level : severity_level;\nbegin\n"
        '  process (ca) begin if rising_edge(ca) then n <= resize(unsigned\'("01"), 4); end if;\n'
        "  end process;\n"
        "  level <= note when d = '1' else error;\n"
        "  process (cb)\n    variable row : line;\n    variable ok : boolean;\n  begin\n"
        "    if falling_edge(cb) then\n"
        "      write(row, to_integer(n)); writeline(output, row); read(row, ok);\n"
        "      assert ok report time'image(now) severity error;\n"
        "      report integer'image(3) & string'(\"x\") severity warning;\n"
        "      if now > 3 ns then q <= bit'('1') ?= '1'; end if;\n"
        "    end if;\n  end process;\nend;\n"
    )
    assert _stubs(tmp_path) <= {"row", "ok"}  # variables, as before
    payload, _graph = _build(tmp_path)
    assert {e["signal_name"] for e in payload["cdc_suspects"]} == {"n"}
