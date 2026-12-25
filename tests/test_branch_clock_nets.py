"""Clock and reset nets that something in an `` `ifdef `` branch drives (#689), and the
instances that have a crossing in another compile only (#687)."""

from __future__ import annotations

import json
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_FIXTURE = Path(__file__).parent / "fixtures" / "branch_clock_nets" / "top.sv"

_CELLS = """
module leaf(input logic ca, cb, d, output logic q);
  logic r; always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb) q <= r;
endmodule
module mid(input logic ca, cb, d, output logic q);
  leaf l(.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module rst(input logic ca, cb, d, output logic q);
  logic r; always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb or negedge r) if (!r) q <= 1'b0; else q <= d;
endmodule
module ff(input logic c, d, output logic q); always_ff @(posedge c) q <= d; endmodule
module bufm(input logic i, output logic o); assign o = i; endmodule
module onto_a(input logic ca, cb, output logic k); assign k = ca; endmodule
module onto_b(input logic ca, cb, output logic k); assign k = cb; endmodule
"""
_TOP = """
module top(input logic ca, cb, cc, d, e, input logic [1:0] ck, output logic q, p, z);
  logic a, k, k2;
{body}
endmodule
"""
_READ = "always_ff @(posedge {k}) a <= d;\nalways_ff @(posedge cb) z <= a;"


_GATES = """
module icg(input logic c, en, output logic g);
  logic held; always_latch if (!c) held = en; assign g = c & held;
endmodule
module mux(input logic x, y, s, output logic o); assign o = s ? y : x; endmodule
module stub(input logic c, en, output logic g); endmodule
"""


def _either(one: str, other: str, macro: str = "X") -> str:
    return f"`ifdef {macro}\n{one}\n`else\n{other}\n`endif\n"


def _inst(module: str, name: str, one: str, other: str, macro: str = "X") -> str:
    clock = _either(f".ca({one}),", f".ca({other}),", macro)
    return f"{module} {name}(\n{clock}\n.cb(cb), .d(d), .q({name}));"


def _cells(body: str) -> str:
    """The modules that *body* uses: no other one is a top of its own."""
    cells = ["module" + text for text in _CELLS.split("\nmodule")[1:]]
    names = {cell.split("(")[0].split()[1]: cell for cell in cells}
    used = {n for n in names if f"{n} " in body or (n == "leaf" and "mid " in body)}
    return "\n".join(names[n] for n in names if n in used) + "\n"


def _payload(root: Path, text: str, *defines: str) -> dict[str, Any]:
    """The clock summary; both builders agree on it."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "top.sv").write_text(text)
    report = run_build(root, options=BuildOptions(defines=dict.fromkeys(defines)))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return json.loads(json.dumps(payload))


def _listed(payload: dict[str, Any], paths: list[str]) -> list[tuple[str, str, str]]:
    """Signal, instance and compile of each crossing; *paths* are the instances meant
    where the report names none."""
    return sorted(
        (s["signal_name"], instance, s.get("only_with") or "")
        for s in payload["cdc_suspects"]
        for instance in s["instances"] or paths
    )


def _check(
    tmp_path: Path, body: str, paths: list[str] | None = None, macros: str = "X"
) -> list[tuple[str, str, str]]:
    """What the build without defines lists: each once, what the real compiles have."""
    paths = paths or ["top"]
    text = _cells(body) + _TOP.format(body=body)
    rows = _listed(_payload(tmp_path / "none", text), paths)
    real = set()
    for count in range(len(macros) + 1):
        for taken in combinations(macros, count):
            compiled = _payload(tmp_path / ("with" + "".join(taken)), text, *(taken or ("NONE",)))
            assert "ifdef_compiles" not in compiled
            real |= {row[:2] for row in _listed(compiled, paths)}
    assert {row[:2] for row in rows} == real
    assert len(rows) == len(real)
    return rows


_ALWAYS = "{module} q(.ca(ca), .cb(cb), .d(d), .q(q));\n"


@pytest.mark.parametrize(
    ("module", "below"), [("leaf", ""), ("mid", ".l"), ("rst", "")], ids=["one", "deep", "reset"]
)
def test_the_instance_that_has_it_with_the_define(tmp_path: Path, module: str, below: str) -> None:
    body = _ALWAYS.format(module=module) + _inst(module, "p", "ca", "cb")
    paths = [f"top.q{below}", f"top.p{below}"]
    assert _check(tmp_path, body, paths) == [
        ("r", f"top.p{below}", "X"),
        ("r", f"top.q{below}", ""),
    ]


def test_the_opposite_branch(tmp_path: Path) -> None:
    body = _ALWAYS.format(module="leaf") + _inst("leaf", "p", "cb", "ca")
    assert _check(tmp_path, body, ["top.q", "top.p"]) == [("r", "top.p", ""), ("r", "top.q", "")]


def test_several_instances_with_the_define(tmp_path: Path) -> None:
    body = _ALWAYS.format(module="leaf") + _inst("leaf", "p", "ca", "cb")
    body += _inst("leaf", "z", "ca", "cb") + _inst("leaf", "a", "ca", "cb", "Y")
    rows = _check(tmp_path, body, ["top.q", "top.p", "top.z", "top.a"], "XY")
    assert rows == [
        ("r", "top.a", "Y"),
        ("r", "top.p", "X"),
        ("r", "top.q", ""),
        ("r", "top.z", "X"),
    ]


def test_an_instance_told_apart_further_up(tmp_path: Path) -> None:
    """Without defines both ``pair`` are alike, with X they are not."""
    pair = """
module pair(input logic c1, ca, cb, d, output logic q, p);
  leaf u(.ca(ca), .cb(cb), .d(d), .q(q));
  leaf w(.ca(c1), .cb(cb), .d(d), .q(p));
endmodule
"""
    body = "logic q2, p2;\npair a1(.c1(cb), .ca(ca), .cb(cb), .d(d), .q(q), .p(p));\npair b1(\n"
    body += _either(".c1(ca),", ".c1(cb),") + "\n.ca(ca), .cb(cb), .d(d), .q(q2), .p(p2));"
    text = _cells(pair) + pair + _TOP.format(body=body)
    rows = _listed(_payload(tmp_path / "none", text), [])
    assert rows == [("r", "pair.u", ""), ("r", "top.b1.w", "X")]


def test_a_reset_crossing_names_the_instance(tmp_path: Path) -> None:
    body = _ALWAYS.format(module="rst") + _inst("rst", "p", "ca", "cb")
    payload = _payload(tmp_path, _cells(body) + _TOP.format(body=body))
    rows = {(r.get("only_with"), *r["launcher_instances"]) for r in payload["rdc_crossings"]}
    assert rows == {(None, "top.q"), ("X", "top.p")}


def test_a_reset_crossing_of_both_compiles_is_one_row(tmp_path: Path) -> None:
    body = _ALWAYS.format(module="rst") + _inst("rst", "p", "cb", "ca")
    payload = _payload(tmp_path, _cells(body) + _TOP.format(body=body))
    assert [r.get("only_with") for r in payload["rdc_crossings"]] == [None]


def test_reset_crossing_of_one_instance(tmp_path: Path) -> None:
    """Only the reset pin differs: no clock tells the instances apart."""
    cell = """
module cell_r(input logic cb, rst, d, output logic q);
  always_ff @(posedge cb or negedge rst) if (!rst) q <= 1'b0; else q <= d;
endmodule
"""
    body = "logic s, t; always_ff @(posedge ca) s <= d; always_ff @(posedge cb) t <= d;\n"
    body += "cell_r u(.cb(cb), .rst(s), .d(d), .q(q));\ncell_r w(\n"
    body += _either(".rst(s),", ".rst(t),") + "\n.cb(cb), .d(d), .q(p));"
    payload = _payload(tmp_path / "none", cell + _TOP.format(body=body))
    found = [(r.get("only_with"), r["flop_count"]) for r in payload["rdc_crossings"]]
    assert sorted(found, key=str) == [("X", 1), (None, 1)]


@pytest.mark.parametrize(
    "body",
    [
        _either("assign k = ca;", "assign k = cb;") + _READ.format(k="k"),
        "`ifndef X\nassign k = cb;\n`else\nassign k = ca;\n`endif\n" + _READ.format(k="k"),
        _either("wire j = ca;", "wire j = cb;") + _READ.format(k="j"),
        _either("buf g1(k, ca);", "buf g2(k, cb);") + _READ.format(k="k"),
        _either("always_ff @(posedge ca) k <= ~k;", "assign k = cb;") + _READ.format(k="k"),
        _either("assign k2 = ca;", "assign k2 = cb;") + "assign k = k2;\n" + _READ.format(k="k"),
        _either("assign k2 = ca;", "assign k2 = cb;")
        + "bufm b(.i(k2), .o(k));\n"
        + _READ.format(k="k"),
        _either("bufm b(.i(ca), .o(k));", "bufm b(.i(cb), .o(k));") + _READ.format(k="k"),
        _either("bufm b(.i(ca), .o(k));", "assign k = cb;") + _READ.format(k="k"),
        _either("assign k = ca;", "bufm b(.i(cb), .o(k));") + _READ.format(k="k"),
        _either("onto_a b(.ca, .cb, .k);", "onto_b b(.ca, .cb, .k);") + _READ.format(k="k"),
        "logic [1:0] g;\nassign g[1] = cb;\n"
        + _either("assign g[0] = ca;", "assign g[0] = cb;")
        + _READ.format(k="g[0]"),
        "logic [1:0] g;\n"
        + _either("assign g = {cb, ca};", "assign g = {cb, cb};")
        + _READ.format(k="g[0]").replace("posedge cb", "posedge g[1]"),
        _either("assign k = ck[0];", "assign k = ck[1];")
        + _READ.format(k="k").replace("posedge cb", "posedge ck[1]"),
    ],
    ids=[
        "assign",
        "ifndef",
        "declaration",
        "primitive",
        "divider",
        "chain",
        "buffer behind",
        "buffers",
        "buffer or assign",
        "assign or buffer",
        "modules",
        "bit",
        "bits",
        "from a bit",
    ],
)
def test_a_clock_net_driven_in_branches(tmp_path: Path, body: str) -> None:
    assert _check(tmp_path, body) == [("a", "top", "X")]


def test_the_clock_of_a_module(tmp_path: Path) -> None:
    body = _either("assign k = ca;", "assign k = cb;")
    body += "\nff f(.c(k), .d(d), .q(a));\nalways_ff @(posedge cb) z <= a;"
    assert _check(tmp_path, body) == [("q", "top", "X")]


def test_the_crossing_of_the_compiled_branch(tmp_path: Path) -> None:
    body = _either("assign k = cb;", "assign k = ca;") + _READ.format(k="k")
    assert _check(tmp_path, body) == [("a", "top", "")]


@pytest.mark.parametrize("behind", ["", "assign k2 = k & e;\n"])
def test_a_gate_is_one_row(tmp_path: Path, behind: str) -> None:
    """Both compiles have the crossing from the gated net."""
    gate = "" if behind else " & e"
    body = _either(f"assign k = ca{gate};", f"assign k = cb{gate};") + behind
    body += _READ.format(k="k2" if behind else "k")
    assert _check(tmp_path, body) == [("a", "top", "")]


def test_three_branches(tmp_path: Path) -> None:
    body = "`ifdef X\nassign k = ca;\n`elsif Y\nassign k = cc;\n`else\nassign k = cb;\n`endif\n"
    payload = _payload(tmp_path, _TOP.format(body=body + _READ.format(k="k")))
    rows = {(s["driver_domain"], s.get("only_with")) for s in payload["cdc_suspects"]}
    assert rows == {("ca", "X"), ("cc", "Y")}
    assert payload["ifdef_compiles"] == ["X", "Y"]


def test_a_reset_flop_on_the_net(tmp_path: Path) -> None:
    body = _either("assign k = ca;", "assign k = cb;") + "\nlogic s;\n"
    body += "always_ff @(posedge k) s <= d;\n"
    body += "always_ff @(posedge cb or negedge s) if (!s) z <= 1'b0; else z <= d;"
    payload = _payload(tmp_path, _cells(body) + _TOP.format(body=body))
    assert [(r["launch_domains"], r["only_with"]) for r in payload["rdc_crossings"]] == [
        (["ca"], "X")
    ]


def test_two_clocks_onto_a_net_that_is_no_clock(tmp_path: Path) -> None:
    """``k`` clocks nothing, but both instances on it would make one clock of the two."""
    body = _either("bufm b(.i(ca), .o(k));", "bufm c(.i(cb), .o(k));") + _READ.format(k="ca")
    assert _check(tmp_path, body) == [("a", "top", "")]


def test_a_net_that_is_no_clock_needs_no_compile(tmp_path: Path) -> None:
    body = _either("assign k = d;", "assign k = e;") + _READ.format(k="ca")
    payload = _payload(tmp_path, _cells(body) + _TOP.format(body=body))
    assert "ifdef_compiles" not in payload


def test_past_the_limits_the_net_is_named(tmp_path: Path) -> None:
    macros = ["X", "Y", "Z", "V", "W"]
    body = "".join(
        f"logic k{m}, a{m}, z{m};\n"
        + _either(f"assign k{m} = ca;", f"assign k{m} = cb;", m)
        + f"\nalways_ff @(posedge k{m}) a{m} <= d;\nalways_ff @(posedge cb) z{m} <= a{m};\n"
        for m in macros
    )
    payload = _payload(tmp_path, _cells(body) + _TOP.format(body=body))
    assert payload["ifdef_compiles_left_out"]["instances"] == [f"top.k{m}" for m in sorted(macros)]


_LATCH = "logic held; always_latch if (!{c}) held = e;\nassign k = {c} & held;"


@pytest.mark.parametrize(
    ("one", "other", "choice"),
    [
        ("icg u(.c(ca), .en(e), .g(k));", _LATCH.format(c="ca"), False),
        ("icg u(.c(ca), .en(e), .g(k2)); bufm b(.i(k2), .o(k));", _LATCH.format(c="ca"), False),
        ("mux u(.x(ca), .y(cc), .s(e), .o(k));", "assign k = e ? cc : ca;", False),
        ("bufm u(.i(ca), .o(k));", "assign k = ca;", False),
        ("icg u(.c(ca), .en(e), .g(k));", _LATCH.format(c="cb"), True),
        ("mux u(.x(ca), .y(cb), .s(e), .o(k));", "assign k = e ? ca : cb;", True),
        ("assign k = ck[0];", "assign k = ck[1];", True),
        ("assign k = ck[0] & e;", "assign k = ck[1] & e;", True),
        ("bufm u(.i(ca), .o(k));", "assign k = cb;", True),
        ("icg u(.c(ca), .en(e), .g(k));", "assign k = ca;", True),
        ("stub u(.c(ca), .en(e), .g(k));", _LATCH.format(c="ca"), False),
        ("stub u(.c(cb), .en(e), .g(k));", _LATCH.format(c="ca"), True),
        ("stub u(.c(ca), .en(e), .g(k));", "stub u(.c(cb), .en(e), .g(k));", True),
        ("stub u(.c(ca), .en(e), .g(k2)); bufm b(.i(k2), .o(k));", _LATCH.format(c="ca"), False),
    ],
    ids=[
        "gate",
        "gate and buffer",
        "mux",
        "buffer",
        "gate of another clock",
        "mux the other way round",
        "bits",
        "gates of bits",
        "buffer of another clock",
        "no gate",
        "black box",
        "black box of another clock",
        "two black boxes",
        "black box and buffer",
    ],
)
def test_the_same_clock_from_each_branch_is_no_choice(
    tmp_path: Path, one: str, other: str, choice: bool
) -> None:
    """A clock gate per library costs no second analysis."""
    body = _either(one, other) + "always_ff @(posedge ca) p <= d;\n" + _READ.format(k="k")
    payload = _payload(tmp_path, _GATES + _CELLS + _TOP.format(body=body))
    assert ("ifdef_compiles" in payload) is choice


_PORTS = "(input wire c, input wire en, output wire g);"
_STUBS = {
    "ports": f"module lib_icg {_PORTS} endmodule\n",
    "attribute": f"(* blackbox *)\nmodule lib_icg {_PORTS} endmodule\n",
    "parameters": f"module lib_icg {_PORTS} parameter W = 2; localparam V = W; endmodule\n",
    "specify": f"module lib_icg {_PORTS} specify (c => g) = 1; endspecify endmodule\n",
    "old ports": "module lib_icg (c, en, g); input c; input en; output g; endmodule\n",
    "celldefine": f"`celldefine\nmodule lib_icg {_PORTS} endmodule\n`endcelldefine\n",
    "body in a branch": f"module lib_icg {_PORTS}\n`ifdef SIM\nreg h; always @* if (!c) h = en;\n"
    "assign g = c & h;\n`endif\nendmodule\n",
    "tied": f"module lib_icg {_PORTS} assign g = 1'b0; endmodule\n",
    "enable": f"module lib_icg {_PORTS} wire n; assign n = ~en; assign g = n; endmodule\n",
}
_MODEL = f"module lib_icg {_PORTS}\nreg h; always @* if (!c) h = en; assign g = c & h;\nendmodule\n"
_USE = "lib_icg u(.c({c}), .en(e), .g(k));"


def _files(root: Path, files: dict[str, str], c: str) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text)
    body = _either(_USE.format(c=c), _LATCH.format(c="ca"))
    body += "always_ff @(posedge ca) p <= d;\n" + _READ.format(k="k")
    return _payload(root, _TOP.format(body=body))


@pytest.mark.parametrize("form", sorted(_STUBS))
def test_a_cell_without_contents_is_no_choice(tmp_path: Path, form: str) -> None:
    """Whatever stands for the gate, in either order of the files, the rows are those of
    the compile that has its own gate."""
    stub = _STUBS[form]
    keys = ("signal_name", "driver_id", "reader_id", "synchronizer")
    alone = _files(tmp_path / "none", {}, "ca")["cdc_suspects"]
    assert [s["signal_name"] for s in alone] == ["a"]
    for name, files in {
        "stub": {"a.v": stub},
        "model": {"a.v": _MODEL},
        "stub first": {"a.v": stub, "z.v": _MODEL},
        "model first": {"a.v": _MODEL, "z.v": stub},
        "two stubs": {"a.v": stub, "b.v": _STUBS["ports"], "z.v": _MODEL},
    }.items():
        payload = _files(tmp_path / name, files, "ca")
        assert "ifdef_compiles" not in payload, name
        rows = [[s[key] for key in keys] for s in payload["cdc_suspects"]]
        assert rows == [[s[key] for key in keys] for s in alone], name


@pytest.mark.parametrize("order", ["ports", "stub first", "model first", "model"])
def test_a_cell_without_contents_on_another_clock(tmp_path: Path, order: str) -> None:
    stub = _STUBS["ports"]
    files = {
        "ports": {"a.v": stub},
        "stub first": {"a.v": stub, "z.v": _MODEL},
        "model first": {"a.v": _MODEL, "z.v": stub},
        "model": {"a.v": _MODEL},
    }[order]
    assert _files(tmp_path, files, "cb")["ifdef_compiles"] == ["X"]


@pytest.mark.parametrize("first", ["stub", "model"])
def test_a_clock_through_a_cell_of_two_declarations(tmp_path: Path, first: str) -> None:
    """A gate and a buffer behind it, each a stub in one file and a model in another: the
    two declarations of one instance are no two drivers of the net between them."""
    ports = "module lib_buf (input wire i, output wire o);"
    texts = {
        "stub": f"{_STUBS['ports']}{ports} endmodule\n",
        "model": f"{_MODEL}{ports} assign o = i; endmodule\n",
    }
    (tmp_path / "a.v").write_text(texts.pop(first))
    (tmp_path / "z.v").write_text(*texts.values())
    cell = "logic n; lib_icg u(.c(ca), .en(e), .g(n)); lib_buf b(.i(n), .o(k));"
    body = _either(cell, _LATCH.format(c="ca"))
    body += "always_ff @(posedge ca) p <= d;\n" + _READ.format(k="k")
    payload = _payload(tmp_path, _TOP.format(body=body))
    assert "ifdef_compiles" not in payload
    assert [s["signal_name"] for s in payload["cdc_suspects"]] == ["a"]


def test_a_mux_without_contents(tmp_path: Path) -> None:
    """Its model tells which clocks come through; without one, any that goes in may."""
    ports = "module lib_mux (input wire x, input wire y, output wire o);"
    body = _either("lib_mux u(.x(ca), .y(cb), .o(k));", "assign k = ca;")
    body += "always_ff @(posedge ca) p <= d;\n" + _READ.format(k="k")
    (tmp_path / "a.v").write_text(f"{ports} endmodule\n")
    text = _TOP.format(body=body)
    assert "ifdef_compiles" not in _payload(tmp_path, text)
    (tmp_path / "z.v").write_text(f"{ports} assign o = y; endmodule\n")
    assert _payload(tmp_path, text)["ifdef_compiles"] == ["X"]


def test_logic_in_a_loop_ahead_of_a_clock(tmp_path: Path) -> None:
    """What is not followed in a loop, or along many ways at once, costs no time."""
    chain = "".join(
        f"logic n{i}; assign n{i} = (n{i - 1} & d) | (n{i - 1} & e);\n" for i in range(1, 40)
    )
    body = f"logic v, w, n0; assign v = w & ca; assign w = v | e; assign n0 = v;\n{chain}"
    body += _either("assign k = n39;", "assign k = cb & e;") + _READ.format(k="k")
    assert _payload(tmp_path, _TOP.format(body=body))["ifdef_compiles"] == ["X"]


_DIVIDERS = """always_ff @(posedge ca) r1 <= ~r1;
always_ff @(posedge cb) r2 <= ~r2;
always_ff @(posedge r2) p <= a;
"""


@pytest.mark.parametrize("pin", ["", "bufm bp(.i(r1), .o(w)); always_ff @(posedge w) v <= d;\n"])
@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("assign k = r1;", "assign k = r2;"),
        ("bufm b(.i(r1), .o(k));", "bufm b(.i(r2), .o(k));"),
        ("bufm b(.i(r1), .o(k));", "assign k = r2;"),
    ],
    ids=["assigns", "buffers", "buffer and assign"],
)
def test_two_divided_clocks_are_not_the_same(
    tmp_path: Path, one: str, other: str, pin: str
) -> None:
    """``a`` is written on ``r1`` and read on ``r2`` in one of the compiles only."""
    decl = "logic r1, r2, w, v;\n"
    body = decl + _DIVIDERS + pin + _either(one, other) + _READ.format(k="k")
    payload = _payload(tmp_path, _CELLS + _TOP.format(body=body))
    assert payload["ifdef_compiles"] == ["X"]
    rows = [s for s in payload["cdc_suspects"] if s.get("only_with") == "X"]
    assert "k" in {s["reader_domain"] for s in rows if s["signal_name"] == "a"}


@pytest.mark.parametrize("inner", ["", "always_ff @(posedge k2) k3 <= d;\n"], ids=["", "read"])
@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("mux g(.x(ca), .y(cc), .s(e), .o(k2)); bufm b(.i(k2), .o(k));", "assign k = e ? cb : ca;"),
        ("mux g(.x(ca), .y(cc), .s(e), .o(k2)); assign k = k2;", "assign k = ca & e & cb;"),
        ("assign k2 = e ? cc : ca; assign k = k2;", "assign k = e ? cb : ca;"),
        ("assign k2 = e ? cc : ca; assign k = k2;", "assign k4 = e ? cb : ca; assign k = k4;"),
    ],
    ids=["cell and buffer", "cell and assign", "assigns", "a net in each branch"],
)
def test_a_net_inside_of_a_branch_makes_no_second_row(
    tmp_path: Path, one: str, other: str, inner: str
) -> None:
    """``k`` is a clock of its own in both compiles, whatever is before it."""
    body = "logic k3, k4;\n" + inner + _either(one, other) + _READ.format(k="k")
    body += "\nrst u(.ca(k), .cb(cb), .d(d), .q(q));"
    payload = _payload(tmp_path, _GATES + _CELLS + _TOP.format(body=body))
    assert payload["ifdef_compiles"] == ["X"]
    rows = [s for s in payload["cdc_suspects"] if s["signal_name"] == "a"]
    assert [s.get("only_with") for s in rows] == [None]
    assert [c.get("only_with") for c in payload["rdc_crossings"]] == [None]


@pytest.mark.parametrize("sink", ["", "stub u(.c(k), .en(e), .g(w));\n"], ids=["", "black box"])
@pytest.mark.parametrize("one", ["assign k = ca;", "bufm b(.i(ca), .o(k));"], ids=["=", "buffer"])
@pytest.mark.parametrize(
    "other",
    ["assign k = cb & h;", "icg g(.c(cb), .en(e), .g(k));", "bufm b2(.i(cb), .o(k));"],
    ids=["gate", "cell", "buffer"],
)
def test_a_clock_on_no_pin_joins_no_two_clocks(
    tmp_path: Path, one: str, other: str, sink: str
) -> None:
    """The two branches of ``k`` made one clock of ``ca`` and ``cb``."""
    body = "logic h, w; always_latch if (!cb) h = e;\n" + _either(one, other) + sink
    body += "always_ff @(posedge ca) a <= d;\nalways_ff @(posedge cb) z <= a;"
    payload = _payload(tmp_path, _GATES + _CELLS + _TOP.format(body=body))
    rows = [s for s in payload["cdc_suspects"] if s["signal_name"] == "a"]
    assert len(rows) == 1


def test_data_that_a_clock_goes_into_is_no_choice(tmp_path: Path) -> None:
    body = _either("assign k = ca & e;", "assign k = e;")
    body += "always_ff @(posedge ca) p <= d;\nalways_ff @(posedge ca) z <= k;"
    assert "ifdef_compiles" not in _payload(tmp_path, _TOP.format(body=body))


def test_a_clock_that_some_compile_does_not_drive(tmp_path: Path) -> None:
    body = "`ifdef X\nassign k = ca;\n`elsif Y\nassign k = ca;\n`endif\n" + _READ.format(k="k")
    body += "\nalways_ff @(posedge ca) p <= a;"
    payload = _payload(tmp_path, _TOP.format(body=body))
    assert payload["ifdef_compiles"] == ["X", "Y"]


def test_a_net_that_enables_a_clock_is_no_choice(tmp_path: Path) -> None:
    body = _either("assign k2 = 1'b1;", "assign k2 = e;") + "icg u(.c(ca), .en(k2), .g(k));\n"
    payload = _payload(tmp_path, _GATES + _TOP.format(body=body + _READ.format(k="k")))
    assert "ifdef_compiles" not in payload


def test_a_clock_made_inside_of_an_instance_is_one_clock(tmp_path: Path) -> None:
    """``k`` is a clock of its own in both compiles, whatever makes it."""
    body = _either("mux u(.x(ca), .y(cb), .s(e), .o(k));", "assign k = e ? ca : cb;")
    payload = _payload(tmp_path, _GATES + _TOP.format(body=body + _READ.format(k="k")))
    assert len(payload["cdc_suspects"]) == 1
    assert payload["ifdef_compiles"] == ["X"]


def test_the_fixture(tmp_path: Path) -> None:
    rows = _listed(_payload(tmp_path, _FIXTURE.read_text()), ["top"])
    assert rows == [("a", "top", "X"), ("b", "top", "X"), ("r", "top.p_", "X"), ("r", "top.u", "")]
