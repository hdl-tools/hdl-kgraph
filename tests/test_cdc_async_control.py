"""The clock of a flop with an asynchronous control that has no reset-like name
and is not tested as a plain ``if (!x)`` (#631).

Of the edges in the event control, only the clock is not read in the body. A
process without exactly one such edge has no clear clock, and the build says so.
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

_LINE = "always_ff @(posedge cb or negedge en_q) if (!en_q || i) q <= 0; else q <= a_q;"


def _build(root: Path, fixtures_dir: Path, line: str) -> tuple[dict[str, Any], Any, list[str]]:
    """The clock summary, on which both builders and the database agree, the
    graph and the build's warnings."""
    text = (fixtures_dir / "cdc_async_control" / "top.sv").read_text()
    assert text.count(f"  {_LINE}\n") == 1
    (root / "top.sv").write_text(text.replace(f"  {_LINE}\n", f"  {line}\n"))
    warnings = run_build(root).warnings
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload, graph, warnings


def _rows(payload: dict[str, Any]) -> list[tuple[str, str, str]]:
    return sorted(
        (e["signal_name"], e["driver_domain"], e["reader_domain"]) for e in payload["cdc_suspects"]
    )


def _edges(graph: Any) -> tuple[set[str], set[str]]:
    """The clocks and the asynchronous resets of the process that drives ``q``."""
    (proc,) = {
        src
        for src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.DRIVES and graph.nodes[dst]["name"] == "q"
        if graph.nodes[src]["kind"] is NodeKind.PROCESS
    }
    out: dict[EdgeKind, set[str]] = {EdgeKind.CLOCKED_BY: set(), EdgeKind.RESETS: set()}
    for _, dst, data in graph.out_edges(proc, data=True):
        if data["kind"] is EdgeKind.CLOCKED_BY or (
            data["kind"] is EdgeKind.RESETS and data["attrs"].get("is_async")
        ):
            out[data["kind"]].add(graph.nodes[dst]["name"])
    return out[EdgeKind.CLOCKED_BY], out[EdgeKind.RESETS]


#: ``X`` is true while the control is active.
_BODIES = [
    "if ((X) == 1'b1) q <= 0; else q <= a_q;",
    "if (!(X == 1'b0)) q <= 0; else q <= a_q;",
    "if (!(X) == 1'b0) q <= 0; else q <= a_q;",
    "if (X | i) q <= 0; else q <= a_q;",
    "if (X && !i) q <= 0; else q <= a_q;",
    "if (X ? 1'b1 : 1'b0) q <= 0; else q <= a_q;",
    "if (&{X}) q <= 0; else q <= a_q;",
    "if (is_on(X)) q <= 0; else q <= a_q;",
    "begin q <= a_q; if (X) q <= 0; end",
    "q <= X ? 1'b0 : a_q;",
    "q <= !(X) & a_q;",
    "case (X) 1'b1: q <= 0; default: q <= a_q; endcase",
    "#1 q <= X ? 1'b0 : a_q;",
    "load(X);",
    "load_en;",
]
_SUBS = (
    "function logic is_on(input logic x); return x; endfunction "
    "task load(input logic x); q <= x ? 1'b0 : a_q; endtask "
    "task load_en; q <= NET ? 1'b0 : a_q; endtask "
)


@pytest.mark.parametrize("style", ["always_ff", "always"])
@pytest.mark.parametrize("term", ["negedge en_q", "posedge en_q", "negedge r_q[0]"])
@pytest.mark.parametrize("body", _BODIES)
def test_the_clock_is_the_edge_the_body_does_not_read(
    tmp_path: Path, fixtures_dir: Path, body: str, term: str, style: str
) -> None:
    edge, net = term.split()
    active = f"!{net}" if edge == "negedge" else net
    line = _SUBS.replace("NET", active) if "is_on" in body or "load" in body else ""
    line += f"{style} @(posedge cb or {term}) {body.replace('X', active)}"
    payload, graph, warnings = _build(tmp_path, fixtures_dir, line)
    assert _rows(payload) == [("a_q", "ca", "cb")]
    assert _edges(graph) == ({"cb"}, {net.partition("[")[0]})
    assert warnings == []


@pytest.mark.parametrize(
    "line, resets",
    [
        # With a reset-named one, which a plain test may or may not find first.
        (
            "always_ff @(posedge cb or negedge en_q or negedge rst_n) "
            "if (!en_q || !rst_n) q <= 0; else q <= a_q;",
            {"en_q", "rst_n"},
        ),
        (
            "always_ff @(posedge cb or negedge en_q or negedge rst_n) "
            "if (~(en_q & rst_n)) q <= 0; else q <= a_q;",
            {"en_q", "rst_n"},
        ),
        (
            "always_ff @(posedge cb or negedge rst_n or posedge en_q) "
            "if (!rst_n) q <= 0; else if (en_q | i) q <= 1; else q <= a_q;",
            {"en_q", "rst_n"},
        ),
        # Set and reset.
        (
            "always_ff @(posedge cb or posedge en_q or posedge r_q[1]) "
            "if (en_q & !i) q <= 0; else if (r_q[1] & !i) q <= 1; else q <= a_q;",
            {"en_q", "r_q"},
        ),
        # Both edges of the clock.
        (
            "always @(posedge cb or negedge cb or negedge en_q) "
            "if (!en_q | i) q <= 0; else q <= a_q;",
            {"en_q"},
        ),
        # A data input that is also an edge term.
        ("always_ff @(posedge cb or posedge en_q) q <= en_q | a_q;", {"en_q"}),
        ("always_ff @(posedge cb or posedge en_q) if (i) q <= a_q; else q <= en_q;", {"en_q"}),
    ],
)
def test_several_controls(tmp_path: Path, fixtures_dir: Path, line: str, resets: set[str]) -> None:
    payload, graph, warnings = _build(tmp_path, fixtures_dir, line)
    assert _rows(payload) == [("a_q", "ca", "cb")]
    assert _edges(graph) == ({"cb"}, resets)
    assert warnings == []


@pytest.mark.parametrize("clock", ["rst_n", "clr"])
@pytest.mark.parametrize(
    "term, test",
    [
        ("negedge en_q", "!en_q"),
        ("negedge en_q", "!en_q | i"),
        ("negedge arst", "!arst"),
        ("negedge arst", "!arst | i"),
    ],
)
def test_a_clock_with_a_reset_like_name(
    tmp_path: Path, fixtures_dir: Path, clock: str, term: str, test: str
) -> None:
    line = (
        f"logic clr, arst; always_ff @(posedge {clock} or {term}) "
        f"if ({test}) q <= 0; else q <= a_q;"
    )
    payload, graph, warnings = _build(tmp_path, fixtures_dir, line)
    assert ("a_q", "ca", clock) in _rows(payload)
    assert _edges(graph) == ({clock}, {term.split()[1]})
    assert warnings == []


@pytest.mark.parametrize(
    "line, resets",
    [
        ("always_ff @(posedge cb or negedge en_q) if (!en_q) q <= 0; else q <= a_q;", {"en_q"}),
        (
            "always_ff @(posedge cb or negedge rst_n) if (!rst_n|i) q <= 0; else q <= a_q;",
            {"rst_n"},
        ),
        # What names and plain tests tell stays, also where the clock is read.
        (
            "always_ff @(posedge cb or negedge en_q) if (!en_q) q <= 0; else q <= a_q & cb;",
            {"en_q"},
        ),
        ("always_ff @(posedge cb or negedge rst_n) q <= a_q;", {"rst_n"}),
    ],
)
def test_what_was_recognized_before(
    tmp_path: Path, fixtures_dir: Path, line: str, resets: set[str]
) -> None:
    payload, graph, warnings = _build(tmp_path, fixtures_dir, line)
    assert ("a_q", "ca", "cb") in _rows(payload)
    assert _edges(graph) == ({"cb"}, resets)
    assert warnings == []


def test_a_clock_read_beside_an_unused_reset(tmp_path: Path, fixtures_dir: Path) -> None:
    line = "logic clk_b; always_ff @(posedge clk_b or negedge rst_n) q <= a_q & clk_b;"
    _payload, graph, _warnings = _build(tmp_path, fixtures_dir, line)
    assert _edges(graph) == ({"clk_b"}, {"rst_n"})


def test_the_crossing_of_the_control_itself(tmp_path: Path, fixtures_dir: Path) -> None:
    line = "always_ff @(posedge cb or negedge a_en) if (!a_en || i) q <= 0; else q <= a_q;"
    payload, _graph, _warnings = _build(tmp_path, fixtures_dir, line)
    assert _rows(payload) == [("a_en", "ca", "cb"), ("a_q", "ca", "cb")]
    assert "a_en" in json.dumps(payload["rdc_crossings"])


@pytest.mark.parametrize(
    "line, terms",
    [
        # No edge is read, or all are.
        ("always @(posedge cb or posedge en_q) q <= a_q;", "cb or en_q"),
        ("always @(posedge cb or posedge en_q) q <= cb & en_q & a_q;", "cb or en_q"),
        ("always @(posedge cb or posedge en_q) q = !q;", "cb or en_q"),
        ("always @(posedge rst_n or negedge arst) q <= a_q; logic arst;", "arst or rst_n"),
        # A testbench that waits is no flop.
        ("always @(posedge cb or posedge en_q) begin q = en_q; #5; q = 0; end", "cb or en_q"),
        ("always @(posedge cb or posedge en_q) begin q = en_q; @(posedge ca); end", "cb or en_q"),
        ("always @(posedge cb or posedge en_q) begin wait (i); q = en_q; end", "cb or en_q"),
    ],
)
def test_no_clear_clock_is_a_build_warning(
    tmp_path: Path, fixtures_dir: Path, line: str, terms: str
) -> None:
    payload, _graph, warnings = _build(tmp_path, fixtures_dir, line)
    assert not [row for row in _rows(payload) if row[0] == "a_q"]
    assert warnings == [
        f"1 process(es) have no clear clock: top.sv:18 ({terms}). Crossings into or out of "
        "them can be missing; in SystemVerilog the clock is the one edge the body does not "
        "read, in VHDL the one rising_edge, or 'event with a level, tests"
    ]


def test_a_process_that_drives_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    """It captures nothing: no clock from its ``$display``, and no warning."""
    line = 'always @(posedge ca or posedge en_q) $display("%b %b", en_q, r_q); assign q = 0;'
    payload, _graph, warnings = _build(tmp_path, fixtures_dir, line)
    assert _rows(payload) == []
    assert warnings == []


def test_many_processes_are_one_warning(tmp_path: Path, fixtures_dir: Path) -> None:
    line = "\n".join(
        f"logic t{i}; always @(posedge cb or posedge ca) t{i} = !t{i};" for i in range(8)
    )
    _payload, _graph, warnings = _build(tmp_path, fixtures_dir, line)
    (warning,) = warnings
    assert warning.startswith("8 process(es) have no clear clock")
    assert "top.sv:22 (ca or cb), 3 more. Crossings" in warning
