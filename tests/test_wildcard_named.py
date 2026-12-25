"""#720: `.*` leaves out the ports that the instance connects by name.

IEEE 1800-2017 §23.3.2.4: a port that is also connected by name goes by that
connection. A `.*` that connected it, too, made one net of the two nets on it, and
no crossing between them was listed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_FLOP = (
    "module dst (input logic c, d, output logic q);\n  always_ff @(posedge c) q <= d;\nendmodule\n"
)
_TOP = (
    "module top (input logic c, ca, cb, i, output logic q);\n  logic d, a;\n"
    "  always_ff @(posedge c) d <= i;\n  always_ff @(posedge cb) a <= i;\n  {}\nendmodule\n"
)


def _build(tmp_path: Path, *files: tuple[str, str]) -> tuple[Any, dict[str, Any]]:
    """The graph and the clock summary, which both builders make."""
    for name, text in files:
        (tmp_path / name).write_text(text, encoding="utf-8")
    run_build(tmp_path)
    store = SqliteStore(default_db_path(tmp_path))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return graph, payload


def _rows(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """``(driver, macros)`` per crossing of a :data:`_FLOP` and :data:`_TOP`."""
    names = {"top.always@6": "d", "top.always@7": "a"}
    return sorted(
        (names[e["driver_id"].split(":")[-1]], e.get("only_with", ""))
        for e in payload["cdc_suspects"]
    )


def _nets(graph: Any, inst: str, port: str) -> set[str]:
    """The nets on *port* of the instance *inst*."""
    return {
        v.split(".")[-1]
        for u, v, d in graph.edges(data=True)
        if d["kind"] in (EdgeKind.READS, EdgeKind.DRIVES)
        and u.endswith(f".{inst}")
        and d["attrs"].get("via_port") == port
    }


@pytest.mark.parametrize(
    ("connections", "crossings", "nets"),
    [
        (".c(ca), .*", 1, {"ca"}),
        (".*, .c(ca)", 1, {"ca"}),
        (".c(ca), .d, .q", 1, {"ca"}),
        (".c, .*", 0, {"c"}),
        (".*", 0, {"c"}),
        (".c(), .*", 1, set()),  # as `.c(), .d, .q`
        (".d(a), .*", 1, {"c"}),
        (".d(a), .c(cb), .*", 0, {"cb"}),
        (".d(), .*", 0, {"c"}),
        ("(* keep *) .c(ca), .*", 1, {"ca"}),
    ],
)
def test_a_port_connected_by_name(
    tmp_path: Path, connections: str, crossings: int, nets: set[str]
) -> None:
    graph, payload = _build(tmp_path, ("t.sv", _FLOP + _TOP.format(f"dst z ({connections});")))
    assert payload["cdc_suspect_count"] == crossings
    assert _nets(graph, "z", "c") == nets
    wild = [
        d["attrs"]["port_name"]
        for _u, _v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONNECTS and d["attrs"].get("wildcard")
    ]
    named = {p for p in "cdq" if f".{p}(" in connections or f".{p}," in connections + ","}
    assert sorted(wild) == (sorted({"c", "d", "q"} - named) if ".*" in connections else [])


@pytest.mark.parametrize(
    ("connections", "driver", "count"),
    [(".data(a), .*", None, 0), (".*, .data(a)", None, 0), (".*", "cb", 1)],
)
def test_a_data_port(tmp_path: Path, connections: str, driver: str | None, count: int) -> None:
    text = (
        "module dst (input logic clk, data, output logic q);\n"
        "  always_ff @(posedge clk) q <= data;\nendmodule\n"
        "module top (input logic clk, cb, i, output logic q);\n  logic data, a;\n"
        "  always_ff @(posedge clk) a <= i;\n  always_ff @(posedge cb) data <= i;\n"
        f"  dst z ({connections});\nendmodule\n"
    )
    _graph, payload = _build(tmp_path, ("t.sv", text))
    assert [e["driver_domain"] for e in payload["cdc_suspects"]] == [driver] * count


@pytest.mark.parametrize("connections", [".rst_n(ra), .*", ".*, .rst_n(ra)"])
@pytest.mark.parametrize("on", ["clk", "cb"])
def test_a_reset(tmp_path: Path, connections: str, on: str) -> None:
    """`ra` resets the flop, on the clock *on*; `rst_n` is on the other clock."""
    other = "cb" if on == "clk" else "clk"
    text = (
        "module dst (input logic clk, rst_n, d, output logic q);\n"
        "  always_ff @(posedge clk or negedge rst_n) if (!rst_n) q <= 0; else q <= d;\n"
        "endmodule\nmodule top (input logic clk, cb, d, i, output logic q);\n  logic rst_n, ra;\n"
        f"  always_ff @(posedge {on}) ra <= i;\n  always_ff @(posedge {other}) rst_n <= i;\n"
        f"  dst z ({connections});\nendmodule\n"
    )
    _graph, payload = _build(tmp_path, ("t.sv", text))
    assert payload.get("rdc_count", 0) == (0 if on == "clk" else 1)


def test_an_instance_array(tmp_path: Path) -> None:
    body = "logic [1:0] o; dst z [1:0] (.c(ca), .q(o), .*); assign q = o[0];"
    _graph, payload = _build(tmp_path, ("t.sv", _FLOP + _TOP.format(body)))
    assert payload["cdc_suspect_count"] == 1


@pytest.mark.parametrize(
    ("body", "nets"),
    [
        ("if (1) begin : g dst z (.c(ca), .*); end else begin : h dst z (.*); end", 1),
        ("dst z (.c(ca), .*); dst y (.*);", 1),  # another instance is not concerned
    ],
)
def test_only_its_own_instance(tmp_path: Path, body: str, nets: int) -> None:
    _graph, payload = _build(tmp_path, ("t.sv", _FLOP + _TOP.format(body)))
    assert payload["cdc_suspect_count"] == nets


@pytest.mark.parametrize("connections", [".b(b2), .*", ".*, .b(b2)"])
def test_an_interface_port(tmp_path: Path, connections: str) -> None:
    text = (
        "interface bif (input logic ck);\n  logic q;\nendinterface\n"
        "module src (input logic c, i, bif b);\n  always_ff @(posedge c) b.q <= i;\nendmodule\n"
        "module dst (input logic c, bif b, output logic o);\n"
        "  always_ff @(posedge c) o <= b.q;\nendmodule\n"
        "module top (input logic c, ca, i, output logic o);\n  bif b (.ck(c)); bif b2 (.ck(ca));\n"
        f"  src s1 (.c(c), .i, .b(b)); src s2 (.c(ca), .i, .b(b2));\n  dst z ({connections});\n"
        "endmodule\n"
    )
    graph, payload = _build(tmp_path, ("t.sv", text))
    assert [e["instances"] for e in payload["cdc_suspects"]] == [["top.s2"]]
    to_b = [
        d["attrs"]["expr_text"]
        for u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONNECTS and u.endswith(".z") and v.endswith("dst.b")
    ]
    assert to_b == ["b2"]


def test_a_module_that_is_not_in_the_sources(tmp_path: Path) -> None:
    """It has the ports that the instance names, and the `.*` is on the module."""
    graph, _payload = _build(tmp_path, ("t.sv", _TOP.format("ext z (.c(ca), .*);")))
    edges = {
        (v.split("::")[-1], d["attrs"].get("wildcard", False))
        for u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONNECTS and u.endswith(".z")
    }
    assert {wild for _to, wild in edges} == {True, False}
    assert len(edges) == 2


def test_a_vhdl_entity(tmp_path: Path) -> None:
    """Its names compare in any case."""
    entity = (
        "library ieee;\nuse ieee.std_logic_1164.all;\n"
        "entity dst is port (c, d : in std_logic; q : out std_logic); end;\n"
        "architecture a of dst is begin\n  process (c) begin\n"
        "    if rising_edge(c) then q <= d; end if;\n  end process;\nend;\n"
    )
    files = ("t.sv", _TOP.format("dst z (.C(ca), .*);")), ("d.vhd", entity)
    _graph, payload = _build(tmp_path, *files)
    assert payload["cdc_suspect_count"] == 1


_IFDEF = {
    "one_branch": ("`ifdef X\n .c(ca),\n`endif\n .*", [("d", "X")]),
    "the_compiled_branch": ("`ifndef X\n .c(ca),\n`endif\n .*", [("d", "")]),
    "the_compiled_branch_has_the_net": (
        "`ifndef X\n .c(c),\n`endif\n .d(a), .*",
        [("a", "")],
    ),
    "the_other_branch_leaves_it": (
        "`ifndef X\n .c(cb),\n`endif\n .d(a), .*",
        [("a", "X")],
    ),
    "both": ("`ifdef X\n .c(ca),\n`else\n .c(cb),\n`endif\n .*", [("d", ""), ("d", "X")]),
    "two_of_three": (
        "`ifdef X\n .c(ca),\n`elsif Y\n .c(cb),\n`endif\n .*",
        [("d", "X"), ("d", "Y")],
    ),
    "the_wildcard": ("`ifdef X\n .*\n`else\n .c(ca), .d(d), .q(q)\n`endif\n", [("d", "")]),
    "data": ("`ifdef X\n .d(a),\n`endif\n .*", [("a", "X")]),
}


@pytest.mark.parametrize("case", _IFDEF)
def test_ifdef_branches(tmp_path: Path, case: str) -> None:
    """In a compile that does not connect the port by name, the `.*` does."""
    connections, rows = _IFDEF[case]
    text = _FLOP + _TOP.format(f"dst z (\n{connections});")
    _graph, payload = _build(tmp_path, ("t.sv", text))
    assert _rows(payload) == rows


def test_the_fixture(fixtures_dir: Path, tmp_path: Path) -> None:
    text = (fixtures_dir / "wildcard_named" / "top.sv").read_text(encoding="utf-8")
    graph, payload = _build(tmp_path, ("top.sv", text))
    assert json.loads(
        SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains") or ""
    ) == (payload)
    assert {i: _nets(graph, i, "c") for i in ("u_clock", "u_last", "u_data", "u_ifdef")} == {
        "u_clock": {"ca"},
        "u_last": {"ca"},
        "u_data": {"c"},
        "u_ifdef": {"c", "cb"},
    }
    assert _nets(graph, "u_reset", "rst_n") == {"ra"}
