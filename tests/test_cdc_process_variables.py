"""What a process moves through its own variables (#767).

The facts of a process left its variables out, with all that they are made of. A crossing that
one output gets through a variable only was gone if another output names the same net.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, reset_summary_sql


def _payload(root: Path, text: str) -> dict[str, Any]:
    """The clock summary of *text*. Both builders agree with the stored one."""
    root.mkdir(exist_ok=True)
    (root / "top.sv").write_text(text)
    report = run_build(root)
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    store = SqliteStore(default_db_path(root))
    graph = store.load()[0]
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
        assert reset_summary_sql(conn) == summary.reset_summary(graph)
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _crossing(root: Path, text: str) -> set[str]:
    """The nets that a crossing from ``ca`` to ``cb`` is on."""
    return {
        row["signal_name"]
        for row in _payload(root, text)["cdc_suspects"]
        if row["driver_domain"].endswith("ca") and row["reader_domain"].endswith("cb")
    }


def _comb(body: str, kind: str = "always_comb", items: str = "") -> str:
    """``v[1:0]`` is of ``ca`` and ``v[3:2]`` of ``cb``, which captures ``y`` and ``z``."""
    return (
        "module top(input logic ca, cb, x, input logic [3:0] d, output logic q, r);\n"
        f"  logic [3:0] v; logic y, z;\n  {items}\n"
        "  always_ff @(posedge ca) v[1:0] <= d[1:0];\n"
        "  always_ff @(posedge cb) v[3:2] <= d[3:2];\n"
        f"  {kind} begin {body} end\n"
        "  always_ff @(posedge cb) begin q <= y; r <= z; end\nendmodule\n"
    )


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / "cdc_process_variables" / "top.sv").read_text()
    assert _crossing(tmp_path / "variable", text) == {"y"}
    plain = text.replace("    automatic logic t;\n    t = v[1];\n    y = t;", "    y = v[1];")
    assert plain != text
    assert _crossing(tmp_path / "plain", plain) == {"y"}


_FUNCTION = "function automatic logic f(input logic a); return a {}; endfunction"


@pytest.mark.parametrize(
    ("body", "items", "expected"),
    [
        ("automatic logic t; t = v[1] & x; y = t; z = v[2];", "", "y"),
        ("automatic logic t = v[1]; y = t; z = v[2];", "", "y"),
        ("automatic logic t, u; t = v[1]; u = ~t; y = u; z = v[2];", "", "y"),
        ("automatic logic t; t = v[1]; y = d[t]; z = v[2];", "", "y"),
        ("automatic logic t; t = 0; if (x) t = v[1]; y = t; z = v[2];", "", "y"),
        ("automatic logic t; t = 0; t ^= v[1]; y = t; z = v[2];", "", "y"),
        ("logic t; y = t; t = v[1]; z = v[2];", "", "y"),
        ("automatic logic t; t = v[1]; y = f(t); z = v[2];", _FUNCTION.format(""), "y"),
        # The whole of `v` where the function or the loop names it.
        ("automatic logic t; t = f(x); y = t; z = v[2];", _FUNCTION.format("& v[1]"), "yz"),
        ("automatic logic t; t = 0; for (int i = 0; i < 2; i++) t ^= v[i]; y = t; z = v[2];",)
        + ("", "yz"),
        ("automatic logic t; {t, z} = {v[1], v[2]}; y = t;", "", "yz"),
        # A condition is one of all that the process does.
        ("automatic logic t; t = v[1]; y = 0; if (t) y = x; z = v[2];", "", "yz"),
        ("automatic logic t; t = v[1]; y = 0; case (t) 1: y = x; default: ; endcase z = v[2];",)
        + ("", "yz"),
        # Nothing of `ca` reaches the other output.
        ("automatic logic t; t = v[1]; y = t; z = x;", "", "y"),
        ("automatic logic t; t = v[2]; y = t; z = v[3];", "", ""),
        ("automatic logic t; t = v[1]; y = x; z = v[2];", "", ""),
    ],
)
def test_through_a_variable(tmp_path: Path, body: str, items: str, expected: str) -> None:
    assert _crossing(tmp_path, _comb(body, items=items)) == set(expected)


@pytest.mark.parametrize("kind", ["always_comb", "always @*", "always_latch"])
def test_kinds_of_process(tmp_path: Path, kind: str) -> None:
    body = "logic t; t = v[1]; y = t; z = v[2];"
    assert _crossing(tmp_path, _comb(body, kind)) == {"y"}


def test_a_task_gives_the_variable_its_value(tmp_path: Path) -> None:
    task = "task automatic g(input logic a, output logic b); b = a; endtask"
    body = "automatic logic t; g(v[1], t); y = t; z = v[2];"
    assert "y" in _crossing(tmp_path, _comb(body, items=task))


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # Each block has its own `t`.
        ("begin automatic logic t; t = v[1]; y = t; end", "y"),
        ("begin automatic logic t; t = v[3]; y = t; end", ""),
    ],
)
def test_two_blocks_with_a_variable_of_the_same_name(
    tmp_path: Path, body: str, expected: str
) -> None:
    other = "begin automatic logic t; t = v[2]; z = t; end"
    for name, text in (("first", f"{body} {other}"), ("last", f"{other} {body}")):
        assert _crossing(tmp_path / name, _comb(text)) == set(expected)


@pytest.mark.parametrize(
    ("bits", "expected"), [((1, 2), "y"), ((2, 1), "z"), ((2, 3), ""), ((1, 0), "yz")]
)
def test_a_variable_that_hides_a_net(tmp_path: Path, bits: tuple[int, int], expected: str) -> None:
    """Outside its block, ``t`` is the net of the module: the net keeps its own source."""
    net, own = bits
    body = f"begin automatic logic t; t = v[{own}]; z = t; end y = t;"
    items = f"logic t; assign t = v[{net}];"
    # The nets that the crossing is on: the row names the first one, `t`, or the output.
    found = {"y" if name == "t" else name for name in _crossing(tmp_path, _comb(body, items=items))}
    assert found == set(expected)


def test_a_clocked_process_reads_the_net_that_a_variable_hides(tmp_path: Path) -> None:
    text = (
        "module top(input logic ca, cb, x, output logic [1:0] q);\n"
        "  logic t; always_ff @(posedge ca) t <= x;\n"
        "  always_ff @(posedge cb) begin\n"
        "    begin automatic logic t; t = x; q[0] <= t; end\n    q[1] <= t;\n  end\nendmodule\n"
    )
    assert _crossing(tmp_path, text) == {"t"}


_FIFO = """module top(input logic ca, cb, wr, rd, input logic [7:0] wd, output logic [7:0] q);
  logic [7:0] mem [0:7];
  logic [3:0] wb, wg, wbn, wgn, rb, rg, rbn, rgn, w1, w2, r1, r2;
  logic full, empty;
  always_comb begin
    automatic logic [3:0] a, b;
    {}
  end
  always_ff @(posedge ca) begin
    if (!full && wr) mem[wb[2:0]] <= wd;
    wb <= wbn; wg <= wgn; r1 <= rg; r2 <= r1; full <= wgn == {{~r2[3:2], r2[1:0]}};
  end
  always_ff @(posedge cb) begin
    rb <= rbn; rg <= rgn; w1 <= wg; w2 <= w1; empty <= rgn == w2; q <= mem[rb[2:0]];
  end
endmodule
"""


@pytest.mark.parametrize(
    ("body", "kinds"),
    [
        # In place.
        ("wbn = wb + wr; wgn = wbn ^ (wbn >> 1); rbn = rb + rd; rgn = rbn ^ (rbn >> 1);", "gray"),
        # The next pointer, or its gray code, in a variable.
        ("a = wb + wr; wbn = a; wgn = a ^ (a >> 1); b = rb + rd; rbn = b; rgn = b ^ (b >> 1);",)
        + ("gray",),
        ("wbn = wb + wr; a = wbn ^ (wbn >> 1); wgn = a; rbn = rb + rd; rgn = rbn ^ (rbn >> 1);",)
        + ("gray",),
        # Only half of it is a gray code, or not in each case.
        ("wbn = wb + wr; a = wbn ^ (wbn >> 1); wgn = {a[1:0], wbn[1:0]}; rbn = rb + rd;",)
        + ("multi_bit_n_flop",),
        ("wbn = wb + wr; a = wbn ^ (wbn >> 1); if (rd) a = wbn; wgn = a; rbn = rb + rd;",)
        + ("multi_bit_n_flop",),
    ],
    ids=["in_place", "next", "gray", "half", "either"],
)
def test_a_gray_pointer_through_a_variable(tmp_path: Path, body: str, kinds: str) -> None:
    rows = _payload(tmp_path, _FIFO.format(body))["cdc_suspects"]
    (row,) = [row for row in rows if row["signal_name"] == "wg"]
    assert row["synchronizer"]["kind"] == kinds
    fifo = [r["synchronizer"] for r in rows if r["signal_name"] == "mem"]
    assert [each and each["kind"] for each in fifo] == ["async_fifo" if kinds == "gray" else None]


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        # A multiplexer of the bits of `w`, by a port, a register or another variable.
        ("t = w[e]; y = t;", None),
        ("t = w[c]; y = t;", None),
        ("g = e; t = w[g]; y = t;", None),
        ("g = e; y = w[g];", None),
        ("v = w; y = v[e];", None),
        ("v[e] = w[0]; y = v[1];", None),
        ("g = 0; if (e[0]) g = 1; y = w[g];", None),
        ("t = w[0] & e[0]; y = t;", None),
        # One bit.
        ("t = w[2]; y = t;", "n_flop"),
        ("t = ~w[2]; u = t; y = u;", "n_flop"),
        ("g = 2; t = w[g]; y = t;", "multi_bit_n_flop"),
    ],
)
def test_the_verdict_behind_a_variable(tmp_path: Path, body: str, kind: str | None) -> None:
    text = (
        "module top(input logic ca, cb, input logic [3:0] d, input logic [1:0] e,\n"
        "  output logic q);\n"
        "  logic [3:0] w; logic [1:0] c; logic y, s;\n"
        "  always_ff @(posedge ca) w <= d;\n  always_ff @(posedge cb) c <= e;\n"
        "  always_comb begin\n    automatic logic t, u; automatic logic [1:0] g;\n"
        f"    automatic logic [3:0] v;\n    {body}\n  end\n"
        "  always_ff @(posedge cb) begin s <= y; q <= s; end\nendmodule\n"
    )
    (row,) = _payload(tmp_path, text)["cdc_suspects"]
    assert (row["synchronizer"] or {}).get("kind") == kind
