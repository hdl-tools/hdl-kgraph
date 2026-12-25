"""A ``set_case_analysis`` on some bits of a vector (#693).

A tie on ``s[3]`` tied all of ``s``: ``s ? a_q : e`` was read as ``s == 0``, and
what only the other bits launch was hidden. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.clocks import (
    BLACK_BOX_QUERY,
    BLOCK_NET_QUERY,
    BLOCK_REGISTER_QUERY,
    REGISTER_QUERY,
)
from hdl_kgraph.graph.tie_bits import named_select
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CLOCKS = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""
_ALL = set("01234567")


def _payload(root: Path, static: tuple[str, ...] = ()) -> dict[str, Any]:
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0], (), static)
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _build(root: Path, text: str, *ties: str, static: tuple[str, ...] = ()) -> dict[str, Any]:
    root.mkdir(exist_ok=True)
    (root / "top.sv").write_text(text)
    (root / "c.sdc").write_text(_CLOCKS + "".join(f"set_case_analysis {t}\n" for t in ties))
    report = run_build(root, options=BuildOptions(static=list(static)))
    assert report.parse_error_count == 0
    return _payload(root, static)


def _hidden(root: Path, payload: dict[str, Any]) -> set[str]:
    """The bits of `q` with no crossing left."""
    lines = (root / "top.sv").read_text().splitlines()
    left = set()
    for row in payload["cdc_suspects"]:
        line = int(re.split(r"[@:]", row["reader_id"].split("process:")[-1])[1])
        found = re.search(r"q\[(\d)\] <=", lines[line - 1])
        assert found
        left.add(found[1])
    return _ALL - left


def _text(fixtures_dir: Path) -> str:
    return (fixtures_dir / "tie_bits" / "top.sv").read_text()


def _each(value: int, name: str = "[get_nets {s[%d]}]") -> tuple[str, ...]:
    return tuple(f"{value} {name % bit}" for bit in range(4))


@pytest.mark.parametrize(
    ("ties", "hidden"),
    [
        # One bit of `s` is 0: the others can still make it true.
        (("0 [get_nets {s[3]}]",), ""),
        (("0 [get_pins s_reg_3_/Q]",), ""),
        (("0 [get_pins {s_reg[3]/Q}]",), ""),
        (("0 [get_pins {u_pick/sel[3]}]",), ""),
        (("0 [get_nets {s[3:1]}]",), ""),
        # One bit is 1: `s` is true, but `s == 1'b1` is not decided.
        (("1 [get_nets {s[3]}]",), "12"),
        (("1 [get_pins s_reg_3_/Q]",), "12"),
        (("1 [get_nets {s[0]}]", "0 [get_nets {s[3]}]"), "12"),
        (("1 [get_nets s]",), "12"),
        # Every bit is 0, by one command or by several.
        (("0 [get_nets s]",), "04"),
        (("0 [get_nets {s[*]}]",), "04"),
        (("0 [get_nets {s[3:0]}]",), "04"),
        (_each(0), "04"),
        (_each(0, "[get_pins s_reg_%d_/Q]"), "04"),
        (("0 [get_nets {s[0] s[1] s[2] s[3]}]",), "04"),
        (("0 [get_nets {s[1:0]}]", "0 [get_nets {s[3:2]}]"), "04"),
        (_each(0, "[get_nets {u_pick/sel[%d]}]"), "04"),
        (_each(0, "[get_pins {u_pick/sel[%d]}]"), "4"),
        # All tied, not to one value.
        ((*_each(0)[:3], "1 [get_nets {s[3]}]"), "12"),
        # What reads no other bit of `v` than the tied one.
        (("0 [get_nets {v[0]}]",), "57"),
        (("1 [get_nets {v[1]}]",), "6"),
        (("0 [get_nets {v[0]}]", "1 [get_nets {v[1]}]"), "567"),
        (("0 [get_pins {v_reg[0]/Q}]",), "57"),
        (("0 [get_pins u0/i]",), "5"),
    ],
)
def test_a_tie_holds_for_the_bits_it_names(
    tmp_path: Path, fixtures_dir: Path, ties: tuple[str, ...], hidden: str
) -> None:
    payload = _build(tmp_path, _text(fixtures_dir), *ties)
    assert _hidden(tmp_path, payload) == set(hidden)
    assert ("static_suppressed_count" in payload) == bool(hidden)
    assert payload["static_net_count"] == 1
    assert "unmatched_names" not in payload


@pytest.mark.parametrize(
    "tie",
    [
        "[get_nets {gg.s[0]}]",
        "[get_nets {gg/s[0]}]",
        "[get_pins {gg.s_reg[0]/Q}]",
        "[get_pins {gg/s_reg[0]/Q}]",
        "[get_pins gg.s_reg_0_/Q]",
        "[get_pins u/gg/s_reg_0_/Q]",
    ],
)
def test_a_bit_of_a_net_in_a_generate_block(tmp_path: Path, tie: str) -> None:
    text = """module sub(input logic ca, cb, input logic [1:0] i, output logic [1:0] q);
  if (1) begin : gg
    logic [1:0] s;
    logic y, z;
    assign y = ~s[0];
    assign z = ~s[1];
    always_ff @(posedge ca) s <= i;
    always_ff @(posedge cb) q[0] <= y;
    always_ff @(posedge cb) q[1] <= z;
  end
endmodule
"""
    if tie.startswith("[get_pins u/"):
        text += "module top(input logic ca, cb, input logic [1:0] i, output logic [1:0] q);\n"
        text += "  sub u (.*);\nendmodule\n"
    payload = _build(tmp_path, text, f"0 {tie}")
    assert "unmatched_names" not in payload
    assert _hidden(tmp_path, payload) & set("01") == set("0")


@pytest.mark.parametrize(
    ("static", "hidden"),
    [(("v[0]",), "57"), (("v[0]", "v[1]"), "567"), (("s[3]",), ""), (("s",), "04")],
)
def test_a_configured_static_net_is_read_the_same(
    tmp_path: Path, fixtures_dir: Path, static: tuple[str, ...], hidden: str
) -> None:
    payload = _build(tmp_path, _text(fixtures_dir), static=static)
    assert _hidden(tmp_path, payload) == set(hidden)


@pytest.mark.parametrize(
    ("dims", "tie", "hidden"),
    [
        ("logic [0:0] s", "{s[0]}", True),
        ("logic s", "{s[0]}", True),
        ("logic [4:7] s", "{s[4] s[5] s[6] s[7]}", True),
        ("logic [4:7] s", "{s[4] s[5] s[6]}", False),
        ("logic [W-1:0] s", "{s[1] s[0]}", True),
        ("logic [W-1:0] s", "{s[0]}", False),
        ("logic [1:0][1:0] s", "{s[1][0] s[1][1] s[0][*]}", True),
        # Bit 1 of four, or one of two parts: not known.
        ("logic [1:0][1:0] s", "{s[0] s[1]}", False),
        ("nib_t s", "{s[1:0]}", True),
        ("pair_t s", "{s[1:0]}", False),
        ("logic [3:0] s", "{s[4]}", False),
    ],
)
def test_the_width_decides_when_all_bits_are_tied(
    tmp_path: Path, dims: str, tie: str, hidden: bool
) -> None:
    text = f"""module top #(parameter W = 2)(input logic ca, cb, d, e, input logic [3:0] i,
             output logic [0:0] q);
  typedef logic [1:0] nib_t;
  typedef struct packed {{ logic x; logic y; }} pair_t;
  logic a_q; {dims};
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) s <= i;
  always_ff @(posedge cb) q[0] <= s ? a_q : e;
endmodule
"""
    payload = _build(tmp_path, text, f"0 [get_nets {tie}]")
    assert ("0" in _hidden(tmp_path, payload)) is hidden


def test_a_bit_that_the_net_does_not_have_is_said(tmp_path: Path, fixtures_dir: Path) -> None:
    root = tmp_path / "d"
    shutil.copytree(fixtures_dir / "tie_bits", root)
    report = run_build(root)
    (line,) = [w for w in report.warnings if "s[9]" in w]
    assert "names no bits that are known to be of the net; it ties nothing" in line
    payload = _payload(root)
    (row,) = payload["unmatched_names"]
    assert row["name"] == "s[9]" and row["bits_unknown"] is True
    assert payload["static_nets"] == ["top.s", "top.v"]
    assert _hidden(root, payload) == set("1257")


def test_a_generate_loop_reads_all_its_bits(tmp_path: Path) -> None:
    text = """module top(input logic ca, cb, input logic [1:0] i, output logic [1:0] q);
  logic [1:0] v, w;
  always_ff @(posedge ca) v <= i;
  for (genvar k = 0; k < 2; k++) begin : g
    assign w[k] = ~v[k];
  end
  always_ff @(posedge cb) q[0] <= ^w;
endmodule
"""
    one = _build(tmp_path / "one", text, "0 [get_nets {v[0]}]")
    assert "0" not in _hidden(tmp_path / "one", one)
    both = _build(tmp_path / "both", text, "0 [get_nets {v[0]}]", "1 [get_nets {v[1]}]")
    assert "0" in _hidden(tmp_path / "both", both)


@pytest.mark.parametrize(
    ("ties", "hidden"),
    [
        (("0 [get_nets {s[3]}]",), "03"),
        (("0 [get_nets {s[2]}]",), ""),
        (("0 [get_nets {s[1]}]",), "2"),
        (("0 [get_nets {s[3]}]", "0 [get_nets {s[1]}]"), "0123"),
        (("0 [get_pins {u/y[1]}]",), "03"),
    ],
)
def test_a_port_on_a_part_takes_the_tie_to_its_own_bit(
    tmp_path: Path, ties: tuple[str, ...], hidden: str
) -> None:
    text = """module low(input logic y, output logic o); assign o = ~y; endmodule
module sub(input logic [1:0] y, output logic o, output logic p);
  assign o = y[1];
  low l (.y(y[1]), .o(p));
endmodule
module top(input logic ca, cb, input logic [3:0] i, output logic [3:0] q);
  logic [3:0] s;
  logic w, x, w2, x2;
  always_ff @(posedge ca) s <= i;
  sub u (.y(s[3:2]), .o(w), .p(x));
  sub v (.y(s[1:0]), .o(w2), .p(x2));
  always_ff @(posedge cb) q[0] <= w;
  always_ff @(posedge cb) q[3] <= x;
  always_ff @(posedge cb) q[2] <= w2;
  always_ff @(posedge cb) q[1] <= x2 & w;
endmodule
"""
    payload = _build(tmp_path, text, *ties)
    assert _hidden(tmp_path, payload) & set("0123") == set(hidden)


def test_a_reset_bit_that_is_tied_launches_nothing(tmp_path: Path) -> None:
    text = """module top(input logic ca, cb, d, input logic [1:0] i, output logic [1:0] q);
  logic [1:0] rst_n;
  always_ff @(posedge ca) rst_n <= i;
  always_ff @(posedge cb or negedge rst_n[0]) if (!rst_n[0]) q[0] <= 0; else q[0] <= d;
  always_ff @(posedge cb or negedge rst_n[1]) if (!rst_n[1]) q[1] <= 0; else q[1] <= d;
endmodule
"""
    for bits, left in (((), 2), ((0,), 1), ((0, 1), 0)):
        root = tmp_path / f"r{len(bits)}"
        payload = _build(root, text, *(f"1 [get_nets {{rst_n[{bit}]}}]" for bit in bits))
        assert sum(row["flop_count"] for row in payload.get("rdc_crossings", ())) == left


_ARRAY = """module top(input logic ca, cb, input logic [3:0] i, output logic [3:0] q);
  logic [3:0] m [2];
  logic w0, w1, w2, w3;
  always_ff @(posedge ca) begin m[0] <= i; m[1] <= i; end
  assign w0 = ~m[0][0];
  assign w1 = ~m[1][1];
  assign w2 = ~m[0][2];
  assign w3 = ~m[1][3];
  always_ff @(posedge cb) q[0] <= w0;
  always_ff @(posedge cb) q[1] <= w1;
  always_ff @(posedge cb) q[2] <= w2;
  always_ff @(posedge cb) q[3] <= w3;
endmodule
"""


@pytest.mark.parametrize(
    ("ties", "hidden"),
    [
        # `m` has two elements of four bits: these are four of eight bits, not all.
        (["{m[*][0]}", "{m[*][1]}"], "01"),
        (["{m[1][3]}"], "3"),
        (["{m[0][*]}"], "02"),
        ([f"{{m[*][{n}]}}" for n in range(4)], "0123"),
        (["{m[0][3:0] m[1][3:0]}"], "0123"),
    ],
)
def test_an_array_of_vectors(ties: list[str], hidden: str, tmp_path: Path) -> None:
    payload = _build(tmp_path, _ARRAY, *(f"0 [get_nets {tie}]" for tie in ties))
    assert _hidden(tmp_path, payload) & set("0123") == set(hidden)
    assert "unmatched_names" not in payload


def test_update_is_a_build(tmp_path: Path, fixtures_dir: Path) -> None:
    text = _text(fixtures_dir)
    old, new = tmp_path / "old", tmp_path / "new"
    _build(old, text, "0 [get_nets {s[3]}]")
    ties = "".join(f"set_case_analysis {tie}\n" for tie in _each(0))
    (old / "c.sdc").write_text(_CLOCKS + ties)
    run_update(old)
    assert _payload(old) == _build(new, text, *_each(0))
    for root in (old, new):  # the width of the net changes, the SDC does not
        (root / "top.sv").write_text(text.replace("logic [3:0] s;", "logic [4:0] s;"))
    run_update(old)
    run_build(new)
    assert _payload(old) == _payload(new)
    assert not _hidden(old, _payload(old)) & set("04")


@pytest.mark.parametrize(
    ("query", "pattern", "name", "select"),
    [
        ("nets", "u/s[3]", "s", "[3]"),
        ("nets", "g[1].s[3:0]", "s", "[3:0]"),
        ("nets", "g[1].s", "s", ""),
        ("nets", "s*[*]", "s1", "[*]"),
        ("nets", "bus[3]", "\\bus[3]", ""),
        ("pins", "u:1:s[ 2 ]", "s", "[2]"),
        (REGISTER_QUERY, "u/s_reg[3]/Q", "s", "[3]"),
        (BLOCK_REGISTER_QUERY, "gg.s_reg[3]/Q", "s", "[3]"),
        (BLOCK_REGISTER_QUERY, "g[0].gg/s_reg_3_/Q", "s", "[3]"),
        (BLOCK_REGISTER_QUERY, "g[0].s_reg/Q", "s", ""),
        (BLOCK_NET_QUERY, "g[0].s[3]", "s", "[3]"),
        (BLOCK_NET_QUERY, "g[0].s", "s", ""),
        ("nets", "s_3_", "s", "[3]"),
        ("nets", "s_3__1_", "s", "[3][1]"),
        ("nets", "*_3_", "s_3_", ""),
        (REGISTER_QUERY, "u/s_reg_3__1_/Q", "s", "[3][1]"),
        (REGISTER_QUERY, "s_reg", "s", ""),
        (REGISTER_QUERY, "s_3__reg/Q", "s_3_", ""),
        (REGISTER_QUERY, "u|s_reg[3]|Q", "s", "[3]"),  # set_hierarchy_separator
        (REGISTER_QUERY, "u.s_reg_3_.[qQ]", "s", "[3]"),
        (REGISTER_QUERY, "u|s_reg|[qQ]", "s", ""),
        (REGISTER_QUERY, "x_reg_1_/s_reg/Q", "s", ""),
        (BLACK_BOX_QUERY, "u/Y[3]", "s", None),
        (BLACK_BOX_QUERY, "u/Y[*]", "s", "[*]"),
    ],
)
def test_the_bits_an_object_names(query: str, pattern: str, name: str, select: str | None) -> None:
    assert named_select(query, pattern, name) == select
