"""A reference means the innermost net of its name around it (#476).

A net declared in a generate block hides the one of that name outside, and no other
block sees it. Every reference stood for all of them, so two nets of one name gave a
crossing each for every reader, and a chain of two flops in one block was none when
another block had a flop of that name. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CLOCKS = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""
_HEAD = "module top(input logic ca, cb, d, e, output logic q, r);\n"

#: ``(name, reader line, confidence, synchronizer kind)`` of a row.
Row = tuple[str, int, float, str | None]


def _build(root: Path, texts: dict[str, str], *sdc: str, errors: bool = False) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    for name, text in texts.items():
        (root / name).write_text(text)
    (root / "c.sdc").write_text(_CLOCKS + "".join(f"{line}\n" for line in sdc))
    report = run_build(root)
    assert bool(report.parse_error_count) == errors
    return _payload(root)


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _rows(root: Path, payload: dict[str, Any], key: str = "cdc_suspects") -> list[Row]:
    nodes = SqliteStore(default_db_path(root)).load()[0].nodes
    return sorted(
        (
            row["signal_name"],
            nodes[row["reader_id"]]["line_span"][0],
            row["confidence"],
            row["synchronizer"] and row["synchronizer"]["kind"],
        )
        for row in payload.get(key, [])
    )


def _sources(root: Path, payload: dict[str, Any]) -> set[tuple[int, int]]:
    """The lines of the driving and of the reading process of each row."""
    nodes = SqliteStore(default_db_path(root)).load()[0].nodes
    return {
        (nodes[r["driver_id"]]["line_span"][0], nodes[r["reader_id"]]["line_span"][0])
        for r in payload["cdc_suspects"]
    }


def _sv(tmp_path: Path, body: str) -> set[tuple[int, int]]:
    """:func:`_sources` of the module *body*, whose first line is line 2."""
    payload = _build(tmp_path, {"top.sv": _HEAD + body + "endmodule\n"})
    return _sources(tmp_path, payload)


# -- the scopes ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "top.sv",
            [
                ("a_q", 17, 1.0, None),
                ("a_q", 26, 1.0, "n_flop"),
                ("a_q", 38, 1.0, None),
                ("a_q", 45, 1.0, None),
                ("d", 4, 1.0, None),  # the port of leaf
                ("d", 22, 1.0, None),
            ],
        ),
        (
            "top.vhd",
            [("a_q", 27, 1.0, None), ("d", 9, 1.0, None), ("d", 33, 1.0, None)],
        ),
    ],
)
def test_a_reference_means_the_innermost_net(
    tmp_path: Path, fixtures_dir: Path, name: str, expected: list[Row]
) -> None:
    text = (fixtures_dir / "generate_block_refs" / name).read_text()
    assert _rows(tmp_path, _build(tmp_path, {name: text})) == sorted(expected)


@pytest.mark.parametrize("name", ["top.sv", "top.vhd"])
def test_the_rows_are_those_of_a_design_with_a_name_for_each_net(
    tmp_path: Path, fixtures_dir: Path, name: str
) -> None:
    text = (fixtures_dir / "generate_block_refs" / name).read_text()
    lines, seen = text.splitlines(), 0
    # Each `a_q` that a block declares gets a name of its own, up to the block's end.
    for at, line in enumerate(lines):
        if re.match(r"    (logic|signal) a_q", line):
            seen += 1
            end = next(i for i in range(at, len(lines)) if re.match(r"  end\b", lines[i]))
            for i in range(at, end):
                lines[i] = re.sub(r"\ba_q\b", f"n{seen}_q", lines[i])
    assert seen >= 2
    own = _build(tmp_path / "own", {name: "\n".join(lines) + "\n"})
    same = _build(tmp_path / "same", {name: text})
    assert [r[1:] for r in sorted(_rows(tmp_path / "own", own), key=lambda r: r[1])] == [
        r[1:] for r in sorted(_rows(tmp_path / "same", same), key=lambda r: r[1])
    ]


def test_the_arms_of_an_if_have_nets_of_their_own(tmp_path: Path) -> None:
    body = """  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  if (1) begin : gg
    logic a_q;
    always_ff @(posedge ca) a_q <= e;
    always_ff @(posedge cb) q <= a_q;
  end else if (0) begin : gg
    always_ff @(posedge cb) q <= a_q;
  end else begin : gg
    logic a_q;
    always_ff @(posedge ca) a_q <= d;
    always_ff @(posedge cb) q <= a_q;
  end
"""
    assert _sv(tmp_path, body) == {(6, 7), (3, 9), (12, 13)}


def test_a_net_of_a_nested_block_is_not_that_of_the_outer(tmp_path: Path) -> None:
    body = """  if (1) begin : gg
    logic a_q;
    always_ff @(posedge ca) a_q <= d;
    if (1) begin
      logic a_q;
      always_ff @(posedge cb) a_q <= e;
      always_ff @(posedge cb) q <= a_q;
      always_ff @(posedge ca) r <= a_q;
    end
    if (1) begin
      always_ff @(posedge cb) q <= a_q;
    end
  end
"""
    assert _sv(tmp_path, body) == {(7, 9), (4, 12)}


def test_two_clock_nets_of_one_name_are_two_clocks(tmp_path: Path) -> None:
    """The crossing between the blocks was not listed: both had the clock ``ck``."""
    body = """  logic a_q;
  for (genvar i = 0; i < 1; i++) begin : g1
    wire ck;
    assign ck = ca;
    always_ff @(posedge ck) a_q <= d;
  end
  for (genvar i = 0; i < 1; i++) begin : g2
    wire ck;
    assign ck = cb;
    always_ff @(posedge ck) q <= a_q;
    always_ff @(posedge cb) r <= q;
  end
"""
    assert _sv(tmp_path, body) == {(6, 11)}


def test_a_name_that_no_block_around_declares_means_any_of_them(tmp_path: Path) -> None:
    body = """  if (1) begin : g1
    logic a_q;
    always_ff @(posedge ca) a_q <= d;
  end
  if (1) begin : g2
    logic a_q;
    always_ff @(posedge ca) a_q <= e;
  end
  always_ff @(posedge cb) q <= a_q;
"""
    payload = _build(tmp_path, {"top.sv": _HEAD + body + "endmodule\n"})
    assert _sources(tmp_path, payload) == {(4, 10), (8, 10)}
    assert {row["confidence"] for row in payload["cdc_suspects"]} == {0.6}


# -- where the innermost one is not certain ---------------------------------------


_IFDEF = """  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  if (1) begin : gg
`{test}
    logic a_q;
    always_ff @(posedge ca) a_q <= e;
`endif
    always_ff @(posedge cb) q <= a_q;
  end
"""


@pytest.mark.parametrize("test", ["ifdef HAS_OWN", "ifndef HAS_NONE"])
def test_a_net_of_an_ifdef_branch_hides_no_other(tmp_path: Path, test: str) -> None:
    """A compile without the branch reads the net outside."""
    body = _IFDEF.format(test=test)
    payload = _build(tmp_path, {"top.sv": _HEAD + body + "endmodule\n"})
    assert _sources(tmp_path, payload) == {(3, 9), (7, 9)}
    assert {row["confidence"] for row in payload["cdc_suspects"]} == {0.6}


def test_a_block_of_an_ifdef_branch_reads_its_own_net(tmp_path: Path) -> None:
    """Net and reader are in the same branch, as the whole block is."""
    body = """  logic a_q;
  always_ff @(posedge ca) a_q <= d;
`ifndef NO_BLOCK
  if (1) begin : gg
    logic a_q;
    always_ff @(posedge ca) a_q <= e;
    always_ff @(posedge cb) q <= a_q;
  end
`endif
"""
    assert _sv(tmp_path, body) == {(7, 8)}


def test_a_net_that_only_follows_the_reference_hides_no_other(tmp_path: Path) -> None:
    body = """  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  if (1) begin : gg
    always_ff @(posedge cb) q <= a_q;
    logic a_q;
    always_ff @(posedge ca) a_q <= e;
  end
"""
    assert _sv(tmp_path, body) == {(3, 5), (7, 5)}


@pytest.mark.parametrize(("name", "lines"), [("a_q", {2, 5}), ("d", {1, 5})])
def test_a_unit_with_a_syntax_error_keeps_every_reading(
    tmp_path: Path, name: str, lines: set[int]
) -> None:
    """What is behind the error may be in another block than it seems. The port ``d``
    does not win over the net of the block."""
    body = f"""  logic a_q;
  always_ff @(posedge ca) a_q <= e;
  if (1) begin : gg
    logic {name};
    assign = ;
    always_ff @(posedge ca) {name} <= e;
    always_ff @(posedge cb) q <= {name};
  end
"""
    payload = _build(tmp_path, {"top.sv": _HEAD + body + "endmodule\n"}, errors=True)
    assert {row["line"] for row in payload["cdc_suspects"]} == lines


def test_an_architecture_with_a_syntax_error_keeps_every_reading(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    text = (fixtures_dir / "generate_block_refs" / "top.vhd").read_text()
    broken = text.replace("  own : if true generate", "  @@ ;\n  own : if true generate")
    assert broken != text
    payload = _build(tmp_path, {"top.vhd": broken}, errors=True)
    # Each `a_q` that ca drives, for the flop of `own` on cb.
    assert {r[2] for r in _rows(tmp_path, payload) if r[0] == "a_q" and r[1] == 28} == {0.6}


# -- subroutines -------------------------------------------------------------------


def test_a_function_reads_what_it_sees_and_not_what_its_caller_does(tmp_path: Path) -> None:
    body = """  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  function automatic logic f(input logic x); return x ^ a_q; endfunction
  if (1) begin : gg
    logic a_q;
    always_ff @(posedge cb) a_q <= e;
    always_ff @(posedge cb) q <= f(a_q);
    wire w = f(1'b0);
    always_ff @(posedge cb) r <= w;
  end
"""
    assert _sv(tmp_path, body) == {(3, 8), (3, 10)}


def test_a_function_called_by_a_function_reads_what_it_sees(tmp_path: Path) -> None:
    body = """  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  function automatic logic f(input logic x); return x ^ a_q; endfunction
  if (1) begin : gg
    logic a_q;
    always_ff @(posedge cb) a_q <= e;
    function automatic logic h(input logic x); return f(x); endfunction
    always_ff @(posedge cb) q <= h(e);
  end
"""
    assert _sv(tmp_path, body) == {(3, 9)}


def test_blocks_may_have_a_function_of_one_name_each(tmp_path: Path) -> None:
    body = """  if (1) begin : g1
    logic a_q;
    always_ff @(posedge cb) a_q <= d;
    function automatic logic f(input logic x); return x ^ a_q; endfunction
    always_ff @(posedge cb) q <= f(e);
  end
  if (1) begin : g2
    logic a_q;
    always_ff @(posedge ca) a_q <= d;
    function automatic logic f(input logic x); return x ^ a_q; endfunction
    always_ff @(posedge cb) r <= f(e);
  end
"""
    assert _sv(tmp_path, body) == {(10, 12)}


def test_a_function_of_an_ifdef_branch_hides_no_other(tmp_path: Path) -> None:
    body = """  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) b_q <= d;
  function automatic logic f(input logic x); return x ^ a_q; endfunction
  if (1) begin : gg
`ifdef HAS_OWN
    function automatic logic f(input logic x); return x ^ b_q; endfunction
`endif
    always_ff @(posedge cb) q <= f(e);
  end
"""
    assert _sv(tmp_path, body) == {(3, 10), (4, 10)}


def test_a_task_drives_what_it_sees(tmp_path: Path) -> None:
    """A clocked process does not walk it in place, where ``a_q`` is another net."""
    body = """  logic a_q;
  task automatic t(input logic x); a_q <= x; endtask
  always_ff @(posedge ca) r <= a_q;
  if (1) begin : gg
    logic a_q;
    always_ff @(posedge cb) t(e);
    always_ff @(posedge ca) a_q <= e;
    always_ff @(posedge ca) q <= a_q;
  end
"""
    assert _sv(tmp_path, body) == {(7, 4)}


def test_a_function_in_a_connection_reads_what_it_sees(tmp_path: Path) -> None:
    leaf = "module leaf(input logic c, x, output logic y); always_ff @(posedge c) y <= x; endmodule"
    body = """  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  function automatic logic f(input logic x); return x ^ a_q; endfunction
  if (1) begin : gg
    logic a_q;
    always_ff @(posedge cb) a_q <= e;
    leaf u(.c(cb), .x(f(a_q)), .y(q));
  end
"""
    texts = {"top.sv": _HEAD + body + "endmodule\n", "leaf.sv": leaf + "\n"}
    assert _sources(tmp_path, _build(tmp_path, texts)) == {(3, 1)}
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    read = {
        graph.nodes[net]["line_span"][0]
        for inst, net, edge in graph.edges(data=True)
        if edge["kind"] is EdgeKind.READS and edge["attrs"].get("via_port") == "x"
    }
    assert read == {2, 6}


@pytest.mark.parametrize("own", [True, False])
def test_no_synchronizer_is_taken_from_a_net_of_the_same_name(tmp_path: Path, own: bool) -> None:
    """The process copies its own ``a_q``; the task's goes through logic."""
    name = "a_q" if own else "b_q"
    body = f"""  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  function automatic logic f(input logic x); return x ^ a_q; endfunction
  if (1) begin : gg
    logic {name}, m, z;
    always_ff @(posedge ca) {name} <= e;
    always_ff @(posedge cb) begin
      m <= {name};
      q <= m;
      z <= f(1'b0);
    end
    assign r = z;
  end
"""
    payload = _build(tmp_path, {"top.sv": _HEAD + body + "endmodule\n"})
    kinds = {r["line"]: r["synchronizer"] for r in payload["cdc_suspects"]}
    assert set(kinds) == {2, 6}
    assert kinds[2] is None
    if not own:
        assert kinds[6] is not None and kinds[6]["kind"] == "n_flop"
    else:  # the facts say `a_q`, whichever it is
        assert kinds[6] is None


def test_a_reset_of_the_block_is_not_that_of_the_unit(tmp_path: Path) -> None:
    body = """  logic rst_n;
  always_ff @(posedge ca) rst_n <= d;
  if (1) begin : gg
    logic rst_n;
    always_ff @(posedge cb) rst_n <= e;
    always_ff @(posedge cb or negedge rst_n) if (!rst_n) q <= 0; else q <= e;
  end
"""
    _sv(tmp_path, body)
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    resets = [v for _u, v, d in graph.edges(data=True) if d["kind"] is EdgeKind.RESETS]
    assert [graph.nodes[v]["line_span"][0] for v in resets] == [5]


def test_a_primitive_instance_is_in_its_block(tmp_path: Path) -> None:
    udp = """primitive ff (q, c, d);
  output q; reg q; input c, d;
  table
    (01) 0 : ? : 0;
    (01) 1 : ? : 1;
    (0x) ? : ? : -;
    (?0) ? : ? : -;
    ? (??) : ? : -;
  endtable
endprimitive
"""
    body = """  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  if (1) begin : gg
    logic a_q;
    always_ff @(posedge cb) a_q <= e;
    ff u(q, cb, a_q);
    ff v(r, ca, a_q);
  end
"""
    texts = {"top.sv": _HEAD + body + "endmodule\n", "ff.v": udp}
    assert _sources(tmp_path, _build(tmp_path, texts)) == {(6, 8)}


def test_a_loop_of_copies_is_looked_for_net_by_net(tmp_path: Path) -> None:
    """``n`` of ``g2`` brings ``s`` back to itself; that of ``g1`` shifts it (#621)."""
    body = """  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  if (1) begin : g1
    logic [1:0] s, n;
    assign n = {s[0], a_q};
    always_ff @(posedge cb) s <= n;
    assign q = s[1];
  end
  if (1) begin : g2
    logic [1:0] s, n;
    assign n = s;
    always_ff @(posedge cb) if (e) s <= {d, d}; else s <= n;
    assign r = s[1];
  end
"""
    _sv(tmp_path, body)
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    holds = {
        data["line_span"][0]: data["attrs"].get("holds")
        for _n, data in graph.nodes(data=True)
        if data["kind"].value == "process" and data["attrs"].get("style") == "always_ff"
    }
    assert holds[7] is None
    assert holds[13] == [["s", "n"], ["s", "s"]]


# -- SDC names --------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "set_false_path -through [get_nets d]",
        "set_false_path -from [get_ports d]",
        "set_false_path -from [get_cells d_reg]",
    ],
)
def test_the_name_of_a_port_waives_no_net_of_a_block(tmp_path: Path, line: str) -> None:
    body = """  if (1) begin : gg
    logic d;
    always_ff @(posedge ca) d <= e;
    always_ff @(posedge cb) q <= d;
  end
"""
    payload = _build(tmp_path, {"top.sv": _HEAD + body + "endmodule\n"}, line)
    assert _sources(tmp_path, payload) == {(4, 5)}
    assert "cdc_suppressed" not in payload or not payload["cdc_suppressed"]


# -- incremental --------------------------------------------------------------------


@pytest.mark.parametrize("name", ["top.sv", "top.vhd"])
def test_an_update_ends_where_a_build_does(tmp_path: Path, fixtures_dir: Path, name: str) -> None:
    text = (fixtures_dir / "generate_block_refs" / name).read_text()
    word = "logic" if name.endswith("sv") else "signal"
    without = re.sub(rf"(?m)^    {word} a_q.*;$", "", text, count=1)
    assert without != text
    root = tmp_path / "u"
    for first, second in ((text, without), (without, text)):
        _build(root, {name: first})
        (root / name).write_text(second)
        run_update(root)
        fresh = _build(tmp_path / "b", {name: second})
        assert _payload(root) == fresh
