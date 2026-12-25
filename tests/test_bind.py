"""An instance that ``bind`` adds to a unit is in that unit (#578).

It belonged to the scope of the directive, so its connections led nowhere and what
crossed there was not listed.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.graph.analysis import find_top_modules, hierarchy_tree
from hdl_kgraph.graph.lint import run_checks
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, reset_summary_sql

#: What is bound: a flop, a synchronizer, one that names its ports as `top` does, a
#: reader of an interface, and one with children and an assertion.
_KIDS = """
module mon #(parameter W = 1) (input logic c, input logic [W-1:0] d, output logic [W-1:0] q);
  always_ff @(posedge c) q <= d;
endmodule
module sy(input logic c, d, output logic q); logic m;
  always_ff @(posedge c) begin m <= d; q <= m; end
endmodule
module like(input logic cb, a_q); logic q; always_ff @(posedge cb) q <= a_q; endmodule
interface bif; logic q; endinterface
module bm(input logic c, bif b); logic r; always_ff @(posedge c) r <= b.q; endmodule
module mid(input logic c, d); sy s(.c, .d, .q()); mon m(.c, .d, .q()); endmodule
module chk(input logic c, d); assert property (@(posedge c) d); endmodule
module kid(input logic ca, d); logic r; always_ff @(posedge ca) r <= d; endmodule
package pk; logic v; endpackage
"""
_TOP = """
module top(input logic ca, cb, d);
  parameter K = 1;
  struct packed {logic a, b;} s;
  logic a_q, o; logic [3:0] w, x;
  function logic f(input logic i); return i & a_q; endfunction
  bif i(); kid k(.ca, .d);
  if (1) begin : g logic n; always_ff @(posedge ca) n <= d; end
  always_ff @(posedge ca) begin
    a_q <= d; w <= {4{d}}; s.a <= d; i.q <= d; pk::v <= d;
  end
  logic z, y; always_ff @(posedge ca) begin z <= o; y <= x[2]; end
%s
endmodule
"""
_INSTANCES = {
    "named": "mon u(.c(cb), .d(a_q), .q());",
    "positional": "mon u(cb, a_q, o);",
    "parameter": "mon #(.W(4)) u(.c(cb), .d(w), .q());",
    "parameter_by_position": "mon #(4) u(.c(cb), .d(w), .q(x));",
    "bit": "sy u(.c(cb), .d(w[2]), .q());",
    "bit_by_parameter": "sy u(.c(cb), .d(w[K]), .q());",
    "expression": "sy u(.c(cb), .d(w[2] & w[3]), .q());",
    "inverted": "sy u(.c(cb), .d(~a_q), .q(o));",
    "member": "sy u(.c(cb), .d(s.a), .q());",
    "members": "sy u(.c(cb), .d(s.a & s.b), .q());",
    "drives": "mon u(.c(cb), .d(d), .q(o));",
    "drives_a_bit": "mon u(.c(cb), .d(d), .q(x[2]));",
    "gated": "mon u(.c(cb & d), .d(a_q), .q());",
    "wildcard": "like u(.*);",
    "shorthand": "like u(.cb, .a_q);",
    "path": "mon u(.c(cb), .d(k.r), .q());",
    "own_name": "mon u(.c(cb), .d(top.a_q), .q());",
    "own_name_in_logic": "sy u(.c(cb), .d(top.a_q & d), .q());",
    "own_name_in_an_index": "mon u(.c(cb), .d(w[top.a_q]), .q());",
    "own_name_with_a_select": "mon u(.c(cb), .d(w[top.x[0]]), .q());",
    "own_name_and_an_index": "mon u(.c(cb), .d(top.w[a_q]), .q());",
    "path_with_an_index": "mon u(.c(cb), .d(top.k.r[a_q]), .q());",
    "two": "mon u(.c(cb), .d(a_q), .q()), v(.c(ca), .d(a_q), .q());",
    "array": "mon u[3:0](.c(cb), .d(w), .q());",
    "block": "mon u(.c(cb), .d(g.n), .q());",
    "function": "mon u(.c(cb), .d(f(d)), .q());",
    "package": "mon u(.c(cb), .d(pk::v), .q());",
    "interface": "bm u(.c(cb), .b(i));",
    "children": "mid u(.c(cb), .d(a_q));",
    "assertion": "chk u(.c(cb), .d(a_q));",
    "black_box": "bb u(.c(cb), .d(a_q));",
    "concatenation": "mon #(4) u(.c(cb), .d({w[1:0], a_q, d}), .q(x));",
}
#: Nets of the same names around the directive, which mean nothing in it.
_NETS = "logic ca, cb, d, a_q, o, k; logic [1:0] w, x; struct packed {logic q;} i, g;"


def _payload(root: Path, files: dict[str, str]) -> tuple[Any, dict[str, Any], list[str]]:
    root.mkdir(exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text)
    report = run_build(root)
    assert report.parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
        assert reset_summary_sql(conn) == summary.reset_summary(graph)
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return graph, payload, report.warnings


def _rows(payload: dict[str, Any]) -> list[tuple[Any, ...]]:
    return sorted(
        (
            e["signal_name"],
            e["driver_domain"],
            e["reader_domain"],
            e["synchronizer"]["kind"] if e["synchronizer"] else e["why"],
            e["occurrence_count"],
            e["confidence"],
            e.get("instances") or [],
        )
        for e in payload["cdc_suspects"]
    )


@pytest.mark.parametrize("form", ["file", "same_file", "in_a_module", "by_path", "by_list"])
@pytest.mark.parametrize("case", _INSTANCES)
def test_a_bound_instance_is_as_one_in_the_body(tmp_path: Path, case: str, form: str) -> None:
    """The rows are those of the instance written in the module."""
    instance = _INSTANCES[case]
    tb = "" if form in ("file", "same_file") else f"{_NETS} top dut(.*);"
    directive = {
        "file": f"bind top {instance}\n",
        "same_file": f"bind top {instance}\n",
        "in_a_module": f"module tb; {tb} bind top {instance}\nendmodule\n",
        "by_path": f"bind tb.dut {instance}\nmodule tb; {tb} endmodule\n",
        "by_list": f"module tb; {tb} bind top : dut {instance}\nendmodule\n",
    }[form]
    around = f"module tb; {tb} endmodule\n" if tb else ""
    files = {"kids.sv": _KIDS, "z.sv": around}
    _graph, body, _warnings = _payload(tmp_path / "body", {**files, "top.sv": _TOP % instance})
    files = {"kids.sv": _KIDS, "z.sv": directive, "top.sv": _TOP % ""}
    if form == "same_file":
        files = {"kids.sv": _KIDS, "top.sv": _TOP % "" + directive}
    graph, bound, warnings = _payload(tmp_path / "bound", files)
    assert _rows(bound) == _rows(body)
    assert bool(_rows(bound)) == (case not in ("assertion", "black_box"))
    assert not warnings
    unit = next(n for n, a in graph.nodes(data=True) if a["name"] == "top")
    [held] = [
        n for n, a in graph.nodes(data=True) if a["kind"] is NodeKind.INSTANCE and a["name"] == "u"
    ]
    parents = [u for u, _v, d in graph.in_edges(held, data=True) if d["kind"] is EdgeKind.DECLARES]
    assert parents == [unit]
    assert graph.nodes[held]["qualified_name"] == "top.u"


_CORE = """
module core(input logic ca, cb, d); logic a_q; always_ff @(posedge ca) a_q <= d; endmodule
"""
_MON = "module mon(input logic c, d); logic q; always_ff @(posedge c) q <= d; endmodule\n"
_U = "mon u(.c(cb), .d(a_q));"
_ROW = ["a_q"]


def _names(payload: dict[str, Any]) -> list[str]:
    return sorted(e["signal_name"] for e in payload["cdc_suspects"])


def _tb(body: str) -> str:
    return f"module tb(input logic ca, cb, d); {body} endmodule\n"


@pytest.mark.parametrize(
    ("text", "warning"),
    [
        # The instance is in the one module of which the graph has the body.
        (_tb("core a(.*); core b(.*);") + f"bind core {_U}", None),
        (
            _tb("core a(.*); core b(.*);") + f"bind tb.a {_U}",
            "bind tb.a: u is taken to be in every",
        ),
        (_tb("core a(.*); core b(.*);") + f"bind core : tb.b {_U}", "in every instance of core"),
        (_tb("core a(.*); core b(.*);") + f"bind core : tb.a, tb.b {_U}", None),
        (_tb("core a[1:0](.*);") + f"bind tb.a {_U}", "in every instance of core"),
        (
            _tb("for (genvar i = 0; i < 2; i++) begin : g core a(.*); end")
            + f"bind tb.g[1].a {_U}",
            "bind tb.g[1].a: u is taken to be in every instance of core",
        ),
        (
            "module mid(input logic ca, cb, d); core a(.*); endmodule\n"
            + _tb("mid x(.*); mid y(.*);")
            + f"bind tb.x.a {_U}",
            "in every instance of core",
        ),
        (_tb("if (1) begin core a(.*); end") + f"bind tb.genblk1.a {_U}", None),
        (_tb("core a(.*);") + f"bind $root.tb.a {_U}", None),
        # An instance goes before a module of its name.
        (
            "module other(input logic cb); logic a_q; endmodule\n"
            + _tb(f"core other(.*); bind other {_U}"),
            None,
        ),
        (_tb("core a(.*);") + f"bind core : tb.nope {_U}", "bind core: no such instance: tb.nope"),
        # Code that some builds do not have.
        (_tb("core a(.*);") + f"`ifdef CHECKS\nbind core {_U}\n`endif", None),
        (_tb(f"core a(.*); if (1) begin : g bind core {_U} end"), None),
    ],
)
def test_the_target(tmp_path: Path, text: str, warning: str | None) -> None:
    files = {"core.sv": _CORE, "mon.sv": _MON, "tb.sv": text + "\n"}
    _graph, payload, warnings = _payload(tmp_path, files)
    assert _names(payload) == _ROW
    assert len(warnings) == (warning is not None)
    assert warning is None or warning in warnings[0]


@pytest.mark.parametrize("target", ["nope", "tb.nope", "nope.a", "core.a_q"])
def test_a_target_that_is_not_in_the_build(tmp_path: Path, target: str) -> None:
    """The instance stays with the directive, and a warning says that."""
    files = {"core.sv": _CORE, "mon.sv": _MON, "tb.sv": _tb(f"core a(.*); bind {target} {_U}")}
    graph, payload, warnings = _payload(tmp_path, files)
    assert not payload["cdc_suspects"]
    [warning] = warnings
    assert warning.startswith(f"tb.sv:1: bind {target}: the build has no such module or instance")
    [held] = [n for n, a in graph.nodes(data=True) if a["name"] == "u"]
    assert graph.nodes[held]["qualified_name"] == "tb.u"


def test_one_name_in_two_modules(tmp_path: Path) -> None:
    other = _CORE.replace("core", "pair")
    text = f"bind core {_U}\nbind pair {_U}\n"
    files = {"core.sv": _CORE, "pair.sv": other, "mon.sv": _MON, "b.sv": text}
    _graph, payload, warnings = _payload(tmp_path, files)
    drivers = sorted(e["driver_id"].partition("::")[0] for e in payload["cdc_suspects"])
    assert drivers == ["core.sv", "pair.sv"]
    assert not warnings


def test_a_module_with_two_declarations(tmp_path: Path) -> None:
    """As an instance of such a module, it is in either."""
    files = {"core.sv": _CORE, "core2.sv": _CORE, "mon.sv": _MON, "b.sv": f"bind core {_U}\n"}
    _graph, payload, _warnings = _payload(tmp_path, files)
    drivers = sorted(e["driver_id"].partition("::")[0] for e in payload["cdc_suspects"])
    assert drivers == ["core.sv", "core2.sv"]


def test_a_directive_in_a_header(tmp_path: Path) -> None:
    files = {
        "core.sv": _CORE,
        "mon.sv": _MON,
        "b.svh": f"bind core {_U}\n",
        "x.sv": '`include "b.svh"\n',
        "y.sv": '`include "b.svh"\nmodule y; endmodule\n',
    }
    _graph, payload, warnings = _payload(tmp_path, files)
    assert _names(payload) == _ROW
    assert not warnings


_VHDL = """library ieee; use ieee.std_logic_1164.all;
entity Core is port (Ca, Cb, D : in std_logic); end entity;
architecture rtl of Core is
  signal A_q : std_logic; signal W : std_logic_vector(3 downto 0);
begin
  process (Ca) begin
    if rising_edge(Ca) then A_q <= D; W <= D & D & D & D; end if;
  end process;
end architecture;
"""


@pytest.mark.parametrize(
    ("directive", "row"),
    [
        ("bind core mon u(.c(Cb), .d(A_Q));", ("a_q", "no_synchronizer")),
        ("bind Core sy u(.c(cb), .d(W[2]), .q());", ("d", "n_flop")),
        ("bind core sy u(.c(cb), .d(A_q & D), .q());", ("d", "logic_before_sync")),
        ("bind core like u(.*);", ("a_q", "no_synchronizer")),
        (_tb("core a(.*); bind a like u(.*);"), ("a_q", "no_synchronizer")),
    ],
)
def test_into_an_entity(tmp_path: Path, directive: str, row: tuple[str, str]) -> None:
    files = {"kids.sv": _KIDS, "core.vhd": _VHDL, "b.sv": directive + "\n"}
    _graph, payload, warnings = _payload(tmp_path, files)
    assert [(name, why) for name, _d, _r, why, *_ in _rows(payload)] == [row]
    assert not warnings


def test_the_hierarchy_and_lint(tmp_path: Path) -> None:
    files = {"core.sv": _CORE, "mon.sv": _MON, "tb.sv": _tb("core a(.*);") + f"bind core {_U}\n"}
    graph, _payload_, _warnings = _payload(tmp_path, files)
    [top] = find_top_modules(graph)
    [core] = hierarchy_tree(graph, top).children
    assert [(child.instance_name, child.module_name) for child in core.children] == [("u", "mon")]
    assert "core.a_q" not in {finding.name for finding in run_checks(graph)}


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / "bind" / "design.sv").read_text()
    _graph, payload, warnings = _payload(tmp_path, {"design.sv": text})
    assert [(row[0], row[3], row[-1]) for row in _rows(payload)] == [
        ("a_q", "no_synchronizer", ["core.u_bare"]),
        ("d", "logic_before_sync", ["core.u_logic"]),
        ("d", "n_flop", ["core.u_sync"]),
        ("d", "no_synchronizer", ["core.u_member"]),
        ("driven", "no_synchronizer", ["core.u_drive"]),
    ]
    assert not warnings


# -- random designs ------------------------------------------------------------------


def _random(rng: random.Random) -> tuple[dict[str, str], list[str]]:
    """A tree of modules, some instances of which a ``bind`` adds, and the readers with a
    crossing by an elaboration of its own. Each module has a register or takes a net of
    the one around it, may swap the clocks for a child, and reads some nets."""
    count = rng.randint(2, 5)
    kids: dict[int, list[tuple[int, bool, str]]] = {at: [] for at in range(count)}
    for at in range(1, count):
        for _ in range(rng.randint(1, 2)):
            kids[rng.randrange(at)].append((at, rng.random() < 0.4, rng.choice(["p", "n"])))
    reads = {at: [(rng.randint(0, 1), rng.choice(["p", "n"])) for _ in range(rng.randint(0, 2))]
             for at in range(count)}  # fmt: skip
    writes = {at: rng.randint(0, 1) for at in range(count)}
    files = {"m.sv": "", "b.sv": ""}
    lines: list[str] = []
    for at in range(count):
        lines.append(f"module m{at}(input logic c0, c1, d, p); logic n;")
        lines.append(f" always_ff @(posedge c{writes[at]}) n <= d;")
        for number, (clock, net) in enumerate(reads[at]):
            lines.append(f" logic r{at}_{number}; always_ff @(posedge c{clock})")
            lines.append(f"  r{at}_{number} <= {net};")
        for number, (below, turned, net) in enumerate(kids[at]):
            clocks = "c1, c0" if turned else "c0, c1"
            text = f"m{below} u{number}({clocks}, d, {net});"
            if rng.random() < 0.6:
                directive = f"bind m{at} {text}"
                if rng.random() < 0.3:
                    directive = f"module x{at}_{number}; logic p, n, c0; {directive} endmodule"
                files["b.sv"] += directive + "\n"
            else:
                lines.append(f" {text}")
        lines.append("endmodule")
    files["m.sv"] = "\n".join(lines) + "\n"
    crossing: set[str] = set()

    def elaborate(at: int, clocks: tuple[int, int], port: int | None) -> None:
        nets = {"p": port, "n": clocks[writes[at]]}
        for number, (clock, net) in enumerate(reads[at]):
            if nets[net] not in (None, clocks[clock]):
                crossing.add(f"r{at}_{number}")
        for below, turned, net in kids[at]:
            elaborate(below, clocks[::-1] if turned else clocks, nets[net])

    elaborate(0, (0, 1), None)
    return files, sorted(crossing)


@pytest.mark.parametrize("seed", range(16))
def test_random_binds(tmp_path: Path, seed: int) -> None:
    files, crossing = _random(random.Random(seed))
    _graph, payload, warnings = _payload(tmp_path, files)
    lines = files["m.sv"].split("\n")
    # The reader's line says `always_ff`, the next one what it loads.
    ends = {
        re.split(r"\W+", lines[int(e["reader_id"].rpartition("@")[2])].strip())[0]
        for e in payload["cdc_suspects"]
    }
    assert sorted(ends) == crossing
    assert not warnings
