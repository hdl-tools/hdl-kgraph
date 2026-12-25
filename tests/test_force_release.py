"""``force`` writes its target and reads its value; ``release`` does neither (#571).

Both counted as a read of the target, so whoever forced a register of another clock was
listed as its reader. ``force`` and ``release`` are names, too, in VHDL-93.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.names import read_new_words, vhdl_name
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.parser.vhdl import VhdlParser
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_H = "library ieee; use ieee.std_logic_1164.all;\n"


def _payload(root: Path, name: str, text: str) -> dict[str, Any]:
    (root / name).write_text(text)
    report = run_build(root, options=BuildOptions())
    assert report.parse_error_count == 0 and not report.warnings
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _refs(ir: Any) -> tuple[set[str], set[str]]:
    """What the processes of a file write and read."""
    drives, reads = (
        {r.target_name for r in ir.unresolved_refs if r.edge_kind is kind}
        for kind in (EdgeKind.DRIVES, EdgeKind.READS)
    )
    return drives, reads - {"c"}


def _vhdl(statement: str, decl: str = "", *, clocked: bool = True) -> tuple[set[str], set[str]]:
    if clocked:
        statement = f"process (c) begin if rising_edge(c) then {statement} end if; end process;"
    text = (
        f"{_H}entity e is port (c, d, s : in std_logic); end;\n"
        f"architecture r of e is signal a, b : std_logic; {decl} begin\n{statement}\nend;\n"
    )
    ir = VhdlParser().parse(Path("t.vhd"), text)
    assert not ir.parse_errors
    return _refs(ir)


@pytest.mark.parametrize(
    ("statement", "reads"),
    [
        ("a <= force d;", {"d"}),
        ("a <= FORCE d;", {"d"}),
        ("a <= force in d;", {"d"}),
        ("a <= force out d;", {"d"}),
        ("a <= force '1';", set()),
        ("a <= force (d);", {"d"}),
        ("a <= force not d;", {"d"}),
        ("a <= force d when s = '1' else b;", {"d", "s", "b"}),
        ("with s select a <= force d when '1', b when others;", {"d", "s", "b"}),
        ("a <= force -- so;\n d;", {"d"}),
    ],
)
def test_a_vhdl_force_writes(statement: str, reads: set[str]) -> None:
    assert _vhdl(statement) == ({"a"}, reads)


@pytest.mark.parametrize("statement", ["a <= release;", "a <= release in;", "a <= RELEASE out;"])
def test_a_vhdl_release_does_neither(statement: str) -> None:
    assert _vhdl(statement) == (set(), set())


@pytest.mark.parametrize("clocked", [True, False])
@pytest.mark.parametrize(
    ("statement", "reads"),
    [
        ("a <= force;", {"force"}),
        ("a <= release;", {"release"}),
        ("a <= Force and b;", {"force", "b"}),
        ("a <= b and not force;", {"force", "b"}),
        ("a <= force after 1 ns;", {"force"}),
        ("a <= force(1);", {"force"}),
        ("a <= release xor force;", {"force", "release"}),
        ("a <= force when s = '1' else release;", {"force", "release", "s"}),
    ],
)
def test_names_of_vhdl_93(statement: str, reads: set[str], clocked: bool) -> None:
    decl = "signal force, release : std_logic;"
    assert _vhdl(statement, decl, clocked=clocked) == ({"a"}, reads)


def test_a_port_of_an_entity_in_another_file(tmp_path: Path) -> None:
    (tmp_path / "e.vhd").write_text(
        _H + "entity e is port (c, Force : in std_logic; release : out std_logic); end;\n"
    )
    (tmp_path / "a.vhd").write_text(
        _H + "architecture r of e is begin process (c) begin\n"
        "if rising_edge(c) then release <= force; end if; end process; end;\n"
    )
    top = (
        _H + "entity top is port (ca, cb, d : in std_logic; q : out std_logic); end;\n"
        "architecture r of top is signal force : std_logic; begin\n"
        "process (ca) begin if rising_edge(ca) then force <= d; end if; end process;\n"
        "u : entity work.e port map (c => cb, force => force, release => q);\nend;\n"
    )
    payload = _payload(tmp_path, "top.vhd", top)
    assert [e["signal_name"] for e in payload["cdc_suspects"]] == ["force"]


@pytest.mark.parametrize(
    "text",
    [
        "a <= force d; a <= release; -- the force, a release",
        'report "force"; a <= force b;',
        "a <= force '1'; b <= \\force\\;",
        "enforce <= released;",
    ],
)
def test_other_files_stay_as_they_are(text: str) -> None:
    assert read_new_words(text) == text


def test_all_uses_are_names_or_none() -> None:
    text = "signal Force : bit; -- force\na <= force; b <= force (1);"
    new = "signal \\force\\ : bit; -- force\na <= \\force\\; b <= \\force\\ (1);"
    assert read_new_words(text) == new
    assert vhdl_name("\\force\\") == "force" and vhdl_name("\\Force\\") == "\\Force\\"


@pytest.mark.parametrize(
    ("statement", "drives", "reads"),
    [
        ("force a = d;", {"a"}, {"d"}),
        ("force u.a = d;", {"u.a"}, {"d"}),
        ("force u.a[1] = d & b;", {"u.a"}, {"d", "b"}),
        ("force {a, b} = d;", {"a", "b"}, {"d"}),
        ("assign a = d;", {"a"}, {"d"}),
        ("release a;", set(), set()),
        ("release u.a;", set(), set()),
        ("release {a, u.b[1]};", set(), set()),
        ("deassign a;", set(), set()),
        ("if (b) force a = d; else release a;", {"a"}, {"b", "d"}),
    ],
)
def test_systemverilog(statement: str, drives: set[str], reads: set[str]) -> None:
    text = (
        "module m(input logic c, d); logic a, b;\n"
        f"always @(posedge c) begin {statement} end\nendmodule\n"
    )
    ir = SystemVerilogParser().parse(Path("t.sv"), text)
    assert not ir.parse_errors
    assert _refs(ir) == (drives, reads)


_VHDL_TOP = (
    _H + "entity pr is port (c, d : in std_logic; o : out std_logic); end;\n"
    "architecture r of pr is signal q : std_logic; begin\n"
    "process (c) begin if rising_edge(c) then q <= d; end if; end process; o <= q; end;\n"
    + _H
    + "entity tb is port (ca, cb, d : in std_logic); end;\n"
    "architecture r of tb is signal x, y : std_logic; begin\n"
    "u : entity work.pr port map (c => ca, d => d, o => open);\n"
    "process (ca) begin if rising_edge(ca) then x <= d; end if; end process;\n"
    "process (cb) begin if rising_edge(cb) then %s end if; end process;\nend;\n"
)
_SV_TOP = (
    "module pr(input logic c, d, output logic o); logic q;\n"
    "always_ff @(posedge c) q <= d; assign o = q; endmodule\n"
    "module tb(input logic ca, cb, d); logic x, y, o; pr u(.c(ca), .d, .o);\n"
    "always_ff @(posedge ca) x <= d;\nalways @(posedge cb) begin %s end\nendmodule\n"
)
_EXT = "<<signal u.q : std_logic>>"


@pytest.mark.parametrize(
    ("statement", "rows"),
    [
        ("{ext} <= force d;", []),
        ("{ext} <= force '1';", []),
        ("{ext} <= release;", []),
        ("x <= force d;", []),
        ("x <= release;", []),
        ("{ext} <= force x;", ["x"]),
        ("y <= force {ext};", ["q"]),
    ],
)
def test_who_forces_a_register_is_no_reader(tmp_path: Path, statement: str, rows: Any) -> None:
    payload = _payload(tmp_path, "t.vhd", _VHDL_TOP % statement.format(ext=_EXT))
    assert [e["signal_name"] for e in payload["cdc_suspects"]] == rows


@pytest.mark.parametrize(
    ("statement", "rows"),
    [
        ("force u.q = d;", []),
        ("release u.q;", []),
        ("force x = d;", []),
        ("release x;", []),
        ("force u.q = x;", ["x"]),
        ("force y = u.q;", ["q"]),
    ],
)
def test_the_same_in_systemverilog(tmp_path: Path, statement: str, rows: Any) -> None:
    payload = _payload(tmp_path, "t.sv", _SV_TOP % statement)
    assert [e["signal_name"] for e in payload["cdc_suspects"]] == rows


def test_a_forced_net_is_no_stage_of_a_synchronizer(tmp_path: Path) -> None:
    """It follows its value until the release."""
    kinds = {}
    for first in ("m <= x;", "force m = x;"):
        text = (
            "module tb(input logic ca, cb, d); logic x, m, y;\n"
            f"always_ff @(posedge ca) x <= d;\nalways @(posedge cb) begin {first} y <= m; end\n"
            "endmodule\n"
        )
        (entry,) = _payload(tmp_path, "t.sv", text)["cdc_suspects"]
        kinds[first] = (entry["synchronizer"] or {}).get("kind")
    assert kinds == {"m <= x;": "n_flop", "force m = x;": None}
