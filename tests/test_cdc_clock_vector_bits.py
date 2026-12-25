"""The bits of a clock vector are clocks of their own (#661).

``always_ff @(posedge ck[0])`` and ``@(posedge ck[1])`` were one domain, so no
crossing between them was listed. Each bit is traced to its source, and bits of
one source stay one clock.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import bits, clocks, summary
from hdl_kgraph.graph.branch_compiles import branch_compiles
from hdl_kgraph.graph.selects import (
    UNKNOWN,
    bit_of,
    range_bounds,
    read_net_expr,
    split_select,
    vhdl_net_text,
    vhdl_select,
    width_of,
)
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "clock_vector_bits"


def _payload(root: Path, **config: Any) -> dict[str, Any]:
    """The clock summary, the same from both builders and without internal ids."""
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph, **config)
    with store._connect() as conn:
        assert json.dumps(clock_summary_sql(conn, **config)) == json.dumps(payload)
    text = json.dumps(payload, ensure_ascii=False)
    assert bits.BIT_MARK not in text and clocks.CTX_MARK not in text and "\\u001b" not in text
    return payload


def _crossings(payload: dict[str, Any]) -> dict[str, set[tuple[str, ...]]]:
    """module -> its crossings ``(signal, launch, capture, compile)``."""
    out: dict[str, set[tuple[str, ...]]] = {}
    for entry in payload["cdc_suspects"]:
        scope = entry["signal_id"].rpartition(":")[2].partition(".")[0]
        row = [entry["signal_name"], entry["driver_domain"], entry["reader_domain"]]
        if entry.get("only_with"):
            row.append(entry["only_with"])
        out.setdefault(scope, set()).add(tuple(row))
    return out


def _build(tmp_path: Path, *files: Path, **texts: str) -> dict[str, Any]:
    for file in files:
        shutil.copy(file, tmp_path / file.name)
    for name, text in texts.items():
        (tmp_path / name.replace("__", ".")).write_text(text)
    run_build(tmp_path)
    return _payload(tmp_path)


#: fixture -> module -> the crossings ``(signal, launch, capture)`` it lists. Every
#: other module of the fixture lists none.
_LISTED: dict[str, dict[str, set[tuple[str, ...]]]] = {
    "bits.sv": {
        "port_bits": {("a", "ck[0]", "ck[1]")},
        "concat": {("a", "ca", "cb")},
        "one_by_one": {("a", "ca", "cb")},
        "members": {("a", "ca", "cb")},
        "black_box": {("a", "ck[0]", "ck[1]")},
        "divided": {("a", "ck[0]", "ck[1]")},
        "synced": {("a", "ck[0]", "ck[1]")},
        "reset_bits": {("r", "ck[0]", "ck[1]")},
    },
    "gated.sv": {
        "gated_vector": {("a", "ck[0]", "ck[1]")},
        # Before, too: an enable that no process drives may be a clock (#216).
        "gated_by_input": {("z", "clk", "gck")},
    },
    "ports.sv": {
        "inst_bits": {("a", "ck[0]", "ck[1]")},
        "two": {("m", "k[0]", "k[1]")},  # of `u_two` and of `inst_slice`, not of `u_same`
        "from_output": {("a", "ca", "cb")},
        "loop_process": {("s", "ck[1]", "ck[0]")},
        "loop_inst": {("s", "ck[1]", "ck[0]")},
        "loop_local": {("s", "ck[1]", "ck[0]")},
        "inst_array": {("s", "ck[1]", "ck[0]")},
    },
    "unknown.sv": {},
    "branches.sv": {
        "leaf": {("d", "c", "ck[1]", "MORE")},  # without MORE, ck[0] is c
        "other": {("d", "ck[0]", "c")},
        "pair": {("m", "ca", "cb", "MORE")},
    },
    # A row is named after the architecture.
    "bits.vhd": {
        "bits": {("a", "ck[0]", "ck[1]")},
        "looped": {("s", "ck[1]", "ck[0]")},
        "two": {("a", "ca", "cb")},
    },
}


@pytest.mark.parametrize("name", _LISTED)
def test_crossings_between_bits(tmp_path: Path, fixtures_dir: Path, name: str) -> None:
    """Bits of several sources are several clocks, bits of one source are one."""
    payload = _build(tmp_path, fixtures_dir / _DIR / name)
    assert _crossings(payload) == _LISTED[name]


def test_only_the_instances_on_two_clocks(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(tmp_path, fixtures_dir / _DIR / "ports.sv")
    rows = [r for r in payload["cdc_suspects"] if r["signal_name"] == "m"]
    assert sorted(i for r in rows for i in r["instances"]) == ["inst_mixed.u_two", "inst_slice.u"]
    rows = [r for r in payload["cdc_suspects"] if r["signal_id"].endswith("loop_inst.s")]
    assert [r["driver_id"].rpartition(":")[2] for r in rows] == ["ff.always@4"]


def test_gated_bits_are_in_the_domain_of_their_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(tmp_path, fixtures_dir / _DIR / "gated.sv")
    gated = {
        (d["qualified_name"], g["clock"]) for d in payload["domains"] for g in d.get("gated", ())
    }
    assert ("gated_bits.clk", "gck") in gated
    assert {("gated_vector.ck[0]", "gck[0]"), ("gated_vector.ck[1]", "gck[1]")} <= gated


def test_the_reset_of_a_bit(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(tmp_path, fixtures_dir / _DIR / "bits.sv")
    (row,) = payload["rdc_crossings"]
    assert (row["resets"], row["launch_domains"], row["reset_domains"]) == (
        ["reset_bits.r"],
        ["ck[0]"],
        ["ck[1]"],
    )


_DATA_BESIDE = """\
module cap(input logic d, c, output logic z);
  always_ff @(posedge c) z <= d;
endmodule
module top(input logic ca, input logic [3:0] d, output logic [1:0] z);
  logic [3:0] q;
  logic w;
  always_ff @(posedge ca) q <= d;
  assign w = q[3];
  %s
endmodule
"""


@pytest.mark.parametrize(
    ("line", "clocks_"),
    [
        ("cap u (q[2], q[1], z[0]);", {"c"}),
        ("cap u (.d(q[2]), .c(q[1]), .z(z[0]));", {"c"}),
        ("cap u (.d(w), .c(q[1]), .z(z[0]));", {"c"}),
        ("cap u (q[2], q[1], z[0]), v (q[3], q[0], z[1]);", {"q[1]", "q[0]"}),
        ("cap u [1:0] (q[3:2], q[1:0], z);", {"q[1]", "q[0]"}),
    ],
)
def test_the_other_bits_of_a_vector_are_data(tmp_path: Path, line: str, clocks_: set[str]) -> None:
    """A bit that is a clock behind a port does not make the others clocks, which no
    data is read from."""
    payload = _build(tmp_path, top__sv=_DATA_BESIDE % line)
    listed = {(e["driver_domain"], e["reader_domain"]) for e in payload["cdc_suspects"]}
    assert {row for row in listed if row[0] == "ca"} == {("ca", clock) for clock in clocks_}


def test_a_bit_that_is_not_known_is_said(tmp_path: Path, fixtures_dir: Path) -> None:
    """The net is one clock there, as before, but not without a word."""
    shutil.copy(fixtures_dir / _DIR / "unknown.sv", tmp_path)
    report = run_build(tmp_path)
    assert _payload(tmp_path)["undecided_clock_bits"] == {
        "count": 3,
        "pins": [
            "either_term.gck (clk & en[0])",
            "either_term.gck (clk & en[1])",
            "picked.always@4 (ck[s])",
        ],
    }
    (line,) = [w for w in report.warnings if "not known" in w]
    assert "picked.always@4 (ck[s])" in line and "crossing between them is not listed" in line


@pytest.mark.parametrize("name", ["bits.sv", "ports.sv", "gated.sv", "bits.vhd"])
def test_nothing_to_say_otherwise(tmp_path: Path, fixtures_dir: Path, name: str) -> None:
    assert "undecided_clock_bits" not in _build(tmp_path, fixtures_dir / _DIR / name)


# -- objects and settings that name a bit ------------------------------------------- #
_SUB = """module sub(input logic [2:0] k, input logic d, output logic q);
  logic a, b, c;
  always_ff @(posedge k[0]) a <= d;
  always_ff @(posedge k[1]) b <= a;
  always_ff @(posedge k[2]) c <= b;
  always_ff @(posedge k[0]) q <= c;
endmodule
module top(input logic [2:0] ck, input logic d, output logic y);
  logic m;
  sub u(.k(ck), .d(d), .q(m));
  always_ff @(posedge ck[1]) y <= m;
endmodule
"""
_CLOCKS = "".join(
    f"create_clock -name C{i} -period {i + 1} [get_ports {{ck[{i}]}}]\n" for i in range(3)
)
_ALL = {"a", "b", "c", "q"}


def _flat(text: str) -> str:
    """The same with a scalar for each bit."""
    text = text.replace("[2:0] ck", "ck_0, ck_1, ck_2").replace("[2:0] k", "k_0, k_1, k_2")
    text = text.replace(".k(ck)", ".k_0(ck_0), .k_1(ck_1), .k_2(ck_2)")
    return re.sub(r"\b(c?k)\[(\d)\]", r"\1_\2", text)


@pytest.mark.parametrize(
    ("sdc", "listed"),
    [
        (_CLOCKS, _ALL),
        (_CLOCKS + "set_clock_groups -asynchronous -group C0 -group C1\n", _ALL),
        (_CLOCKS + "set_false_path -from [get_clocks C0] -to [get_clocks C1]\n", _ALL),
        ("set_false_path -from [get_cells u/a_reg]\n", {"b", "c", "q"}),
        # One clock on two of the bits, in three ways to name them.
        (
            "create_generated_clock -name G -divide_by 1 -source [get_ports {ck[0]}] "
            "[get_ports {ck[1]}]\n",
            {"b", "c"},
        ),
        (
            "create_generated_clock -name G -divide_by 1 -source [get_pins {u/k[0]}] "
            "[get_pins {u/k[1]}]\n",
            {"b", "c"},
        ),
        (
            "create_generated_clock -name G -divide_by 1 -source [get_pins u/a_reg/CK] "
            "[get_ports {ck[1]}]\n",
            {"b", "c"},
        ),
    ],
)
def test_sdc_names_one_bit(tmp_path: Path, sdc: str, listed: set[str]) -> None:
    """An object on ``ck[0]`` means what one on a scalar in its place does."""

    def rows(root: Path, rtl: str, constraints: str) -> list[dict[str, Any]]:
        root.mkdir()
        payload = _build(root, top__sv=rtl, top__sdc=constraints)
        kept = [
            {k: v for k, v in r.items() if not k.endswith("_id")}
            for r in payload["cdc_suspects"] + payload["cdc_suppressed"]
        ]
        assert {r["signal_name"] for r in payload["cdc_suspects"]} == listed
        text: list[dict[str, Any]] = json.loads(_flat(json.dumps(kept)))
        return text

    vector = rows(tmp_path / "vector", _SUB, sdc)
    assert vector == rows(tmp_path / "scalar", _flat(_SUB), _flat(sdc))


@pytest.mark.parametrize(
    ("group", "listed"),
    [
        (["ck[0]", "ck[1]"], {"b", "c"}),
        (["u.k[1]", "ck[2]"], {"a", "c", "q"}),
        (["ck"], set()),  # all bits of it
        (["ck[*]"], set()),
    ],
)
def test_same_clock_names_bits(tmp_path: Path, group: list[str], listed: set[str]) -> None:
    (tmp_path / "top.sv").write_text(_SUB)
    run_build(tmp_path)
    payload = _payload(tmp_path, same_clock=[group])
    assert {r["signal_name"] for r in payload["cdc_suspects"]} == listed
    assert payload["same_clock_suppressed_count"] == len(_ALL - listed)


# -- branches --------------------------------------------------------------------------- #
def test_branches_on_two_bits_of_one_net() -> None:
    """One connection for the nets, two for the clocks; on data they are one."""
    rows = [
        ("u", "c", "ck", [[["X", True, False]]], "ck[1]"),
        ("u", "c", "ck", [[["X", False, False]]], "ck[0]"),
    ]
    found = branch_compiles(rows, lambda formals: formals)
    assert [c.label for c in found.others] == ["X"]
    for compile_, text, other in (
        (found.default, "ck[0]", "ck[1]"),
        (found.others[0], "ck[1]", "ck[0]"),
    ):
        assert compile_.has("u", "c", "ck") and compile_.has("u", "c", "ck", text)
        assert not compile_.has("u", "c", "ck", other)
    assert ("u", "c", "ck") in found.choices
    assert not branch_compiles(rows, lambda _formals: set()).others


# -- reading expressions ------------------------------------------------------------------ #
@pytest.mark.parametrize(
    ("text", "expr"),
    [
        ("ck", ("net", "ck", "")),
        ("ck [ 1 ]", ("net", "ck", "[1]")),
        ("s.a[2:1]", ("net", "s", ".a[2:1]")),
        ("{cb, // the high one\n ca}", ("cat", (("net", "cb", ""), ("net", "ca", "")))),
        ("{2{ck[0]}}", ("times", "2", ("net", "ck", "[0]"))),
        ("clk & ~en[i]", ("gate", (("net", "clk", ""), ("gate", (("net", "en", "[i]"),))))),
        ("{a + b, ca}", ("cat", (UNKNOWN, ("net", "ca", "")))),
        ("2'b01", ("constant", 2)),
        ("s ? a : b", UNKNOWN),
        ("f(a)", UNKNOWN),
        ("{a, b", UNKNOWN),
    ],
)
def test_expressions(text: str, expr: tuple[Any, ...]) -> None:
    assert read_net_expr(text) == expr


def test_the_bit_of_an_expression() -> None:
    widths = {("a", ""): 1, ("v", ""): 4, ("v", "[2:1]"): 2}

    def bit(text: str, at: int) -> tuple[Any, ...]:
        return bit_of(read_net_expr(text), at, lambda n, s: widths.get((n, s)), int)

    assert bit("{a, v}", 3) == ("bit", "v", "", 3)
    assert bit("{a, v}", 4) == ("bit", "a", "", 0)
    assert bit("{3{v[2:1]}}", 3) == ("bit", "v", "[2:1]", 1)
    assert bit("a & 1'b1", 0) == ("gate", (("bit", "a", "", 0),))
    assert bit("{a, w}", 1) == UNKNOWN  # `w` may have any width
    assert bit("{w, a}", 1) == ("bit", "w", "", 0)
    assert width_of(read_net_expr("{a, {2{v}}}"), lambda n, s: widths.get((n, s)), int) == 9


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ck(1) & ca", "{ck[1],ca}"),
        ("clk and not EN(i)", "clk&~en[i]"),
        ("(others => ca)", "{$all{ca}}"),
        ("(cb, ca)", "{cb,ca}"),
        ("ck(3 downto 2)", "ck[3:2]"),
        ("a xor b", None),
        ("(0 => a, 1 => b)", None),
        ("a and", None),
    ],
)
def test_vhdl_expressions(text: str, expected: str | None) -> None:
    assert vhdl_net_text(text) == expected


def test_selects() -> None:
    assert split_select("[1][3:0].a") == ["[1]", "[3:0]", ".a"]
    assert split_select("[1") is None and split_select("x") is None
    assert vhdl_select("(1, 0).A") == "[1][0].a"
    assert range_bounds("[i+:2]") == ("i", "+:", "2")
    assert range_bounds("[a?b:c]") == ("a?b:c", "", "")


#: The crossings of `paths.sv`: ``(signal, instance, the choice that has it)``.
_PATHS = {
    ("r", "chip.p.h.g[0].x", ""),
    ("r", "chip.p2.h.g[0].x", ""),
    ("r", "chip.u.g[0].x", ""),
    ("r", "chip.y.p.h.g[0].x", ""),
    ("w", "", ""),
    ("d", "", "X"),
}
#: The instances of a module that no path tells apart have one label.
_WIDE = {"mid": ("chip.p", "chip.p2", "chip.y.p"), "blk": ("chip.y",)}


@pytest.mark.parametrize(
    ("line", "waived"),
    [
        ("", None),
        # At the top level, not the one in `y` (#647), and the ones beside it stay (#662).
        ("set_false_path -from [get_cells p]", "chip.p.h.g[0].x"),
        ("set_false_path -from [get_cells p/h/g[0].x/r_reg]", "chip.p.h.g[0].x"),
        ("set_false_path -through [get_nets y/p/h/g[0].x/r]", "chip.y.p.h.g[0].x"),
        ("set_false_path -to [get_cells u/g[0].x/q_reg]", "chip.u.g[0].x"),
        # Its clocks are one bit.
        ("set_false_path -from [get_cells p/h/g[1].x]", None),
        # The port that is data in `u2` and a reset in `u1` (#651).
        ("set_false_path -through [get_nets u2/i]", ""),
        ("set_false_path -from [get_cells p] -to [get_clocks A]", None),
    ],
)
def test_a_path_from_the_top_with_bits(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: str | None
) -> None:
    sdc = (
        "create_clock -name A -period 5 [get_ports {k[0]}]\n"
        "create_clock -name B -period 7 [get_ports {k[1]}]\n"
    )
    line = re.sub(r"(\[get_\w+) (\S+)\]", r"\1 {\2}]", line)
    payload = _build(tmp_path, fixtures_dir / _DIR / "paths.sv", c__sdc=f"{sdc}{line}\n")
    rows = {
        key: {
            (e["signal_name"], instance, e.get("only_with", ""))
            for e in payload.get(key, [])
            for label in e.get("instances") or [""]
            for unit in _WIDE.get(label.partition(".")[0], [label.partition(".")[0]])
            for instance in [label.replace(label.partition(".")[0], unit, 1)]
        }
        for key in ("cdc_suspects", "cdc_suppressed")
    }
    gone = {row for row in _PATHS if row[1] == waived and row[0] != "d"}
    assert rows == {"cdc_suspects": _PATHS - gone, "cdc_suppressed": gone}


def test_a_bit_of_a_port_left_open(tmp_path: Path) -> None:
    """The analysis of a port on a reset and on data (#651) finds the module of a bit."""
    (tmp_path / "t.sv").write_text(
        "module m (input logic [1:0] v); endmodule\n"
        "module t (input logic a, b); m u (.v({a, b})); m w (); endmodule\n"
    )
    run_build(tmp_path)
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    ids = {d["qualified_name"]: n for n, d in graph.nodes(data=True) if d.get("qualified_name")}
    bit = bits.bit_id(ids["m.v"], "[0]")
    bound = [(clocks.keyed_id(ids["t.u"], "[0]"), bit, ids["t.b"], 1.0)]
    found = clocks.unbound_formals(bound, lambda: clocks.GraphHierarchy(graph))([bit])
    assert [(inst, formal) for inst, formal, _actual, _conf in found] == [(ids["t.w"], bit)]


def test_a_crossing_of_each_compile_is_listed_once(tmp_path: Path) -> None:
    """The bits of `mid.k` start at the ones of `top.k` in both compiles (#639)."""
    text = """
module leaf (input logic [1:0] k, input logic d);
  logic r, q;
  always_ff @(posedge k[0]) r <= d;
  always_ff @(posedge k[1]) q <= r;
endmodule
module mid (input logic [1:0] k, input logic d);
  leaf h (
`ifdef X
    .k(k),
`else
    .k({k[1], k[1]}),
`endif
    .d(d));
endmodule
module top (input logic [1:0] k, input logic d);
  leaf p (.k(k), .d(d));
  for (genvar i = 0; i < 2; i++) begin : u
    mid x (.k({k[1], k[i]}), .d(d));
  end
  mid h (.k({k[0], k[1]}), .d(d));
endmodule
"""
    payload = _build(tmp_path, t__sv=text)
    rows = {e.get("only_with"): e["instances"] for e in payload["cdc_suspects"]}
    assert rows == {None: ["top.p"], "X": ["top.h.h", "top.u[0].x.h"]}
