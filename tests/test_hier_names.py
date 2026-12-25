"""A hierarchical name is an implied port (#571).

``u.q``, ``top.a_q`` or ``g.q`` in a process, an assign or a connection had no net, so
what crossed through it was not listed, with no warning.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.graph.analysis import signal_drivers
from hdl_kgraph.graph.lint import undriven_signals, unread_signals
from hdl_kgraph.names import hier_name, hier_steps, is_hier_name
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_PR = (
    "module pr(input logic c, d);\n  logic q; logic [7:0] w; localparam K = 1;\n"
    "  function logic f(); return 1; endfunction\n"
    "  always_ff @(posedge c) begin q <= d; w <= {8{d}}; end\nendmodule\n"
)
_FF = "module ff(input logic c, d, output logic q); always_ff @(posedge c) q <= d; endmodule\n"
_SYNC = (
    "module sy(input logic c, d, output logic q);\n"
    "  logic m; always_ff @(posedge c) begin m <= d; q <= m; end\nendmodule\n"
)
_P = "pr p(.c(ca), .d);\n"
_ONE = "always_ff @(posedge cb) s <= %s;\n"
_TWO = "always_ff @(posedge cb) begin m <= %s; s <= m; end\n"
_MANY, _NONE = "multi_bit_n_flop", "no_synchronizer"
_LOGIC, _CHAIN = "logic_before_sync", "logic_in_chain"


def _top(body: str) -> str:
    return (
        "module top(input logic ca, cb, d, output logic s, output logic [7:0] r);\n"
        f"logic m; logic [7:0] n;\n{body}endmodule\n"
    )


def _payload(
    root: Path, text: str | None = None, top: tuple[str, ...] = ()
) -> tuple[Any, dict[str, Any], list[str]]:
    """The graph, the clock summary, on which both builders and the database agree,
    and the warnings of the build."""
    if text is not None:
        (root / "t.sv").write_text(text)
    report = run_build(root, options=BuildOptions(top=list(top)))
    assert report.parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph, tops=top)
    with store._connect() as conn:
        assert clock_summary_sql(conn, tops=top) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return graph, payload, [w for w in report.warnings if "no such net" in w]


def _rows(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """``(net, verdict)`` per crossing."""
    return sorted(
        (e["signal_name"], e["synchronizer"]["kind"] if e["synchronizer"] else e["why"])
        for e in payload["cdc_suspects"]
    )


def test_the_steps_of_a_name() -> None:
    assert [(s.name, s.selects) for s in hier_steps("g[0] . p.q[3:1][2]")] == [
        ("g", "[0]"),
        ("p", ""),
        ("q", "[3:1][2]"),
    ]
    assert hier_name(hier_steps("g[0] . p.q[3:1][2]")) == "g[0].p.q"
    assert hier_name(hier_steps(r"\p$1 .\q.x [2]")) == r"\p$1 .\q.x"
    for text in ("p.q", "g[0].p.q", r"\a.b .q"):
        assert is_hier_name(text)
    for text in ("p", "p[1]", r"\a.b", "pk::v", "pk::v.a", "a + p.q", ""):
        assert not is_hier_name(text), text


@pytest.mark.parametrize(
    ("text", "rows"),
    [
        (_PR + _top(_P + _ONE % "p.q"), [("q", _NONE)]),
        (_PR + _top(_P + _TWO % "p.q"), [("q", "n_flop")]),
        (_PR + _top(_P + _ONE % "top.p.q"), [("q", _NONE)]),
        (_PR + _top(_P + _ONE % "$root.top.p.q"), [("q", _NONE)]),
        (_PR + _top(_P + _ONE % "(p.q)"), [("q", _NONE)]),
        (_PR + _top(_P + _ONE % "n[p.q]"), [("q", _CHAIN)]),
        (_PR + _top(_P + "logic w; assign w = p.q;\n" + _TWO % "w"), [("w", "n_flop")]),
        (_PR + _top(_P + "logic w; assign w = p.q & d;\n" + _TWO % "w"), [("w", _LOGIC)]),
        # A flop of its own does not hide it, nor does a net of the same name.
        (_PR + _top(_P + "logic q; assign q = d;\n" + _TWO % "p.q"), [("q", "n_flop")]),
        # Ports: whole, a bit, an expression, through $root, and an output.
        (_PR + _SYNC + _top(_P + "sy u(.c(cb), .d(p.q), .q(s));\n"), [("d", "n_flop")]),
        (_PR + _SYNC + _top(_P + "sy u(.c(cb), .d(p.w[2]), .q(s));\n"), [("d", "n_flop")]),
        (_PR + _SYNC + _top(_P + "sy u(.c(cb), .d(p.q & d), .q(s));\n"), [("d", _LOGIC)]),
        (
            _PR + _SYNC + _top(_P + "sy u(.c(cb), .d($root.top.p.q), .q(s));\n"),
            [("d", "n_flop")],
        ),
        (
            _FF
            + "module t(input logic c, output logic r); logic x;"
            + " always_ff @(posedge c) r <= x; endmodule\n"
            + _top("t t(.c(cb), .r(s)); ff f(.c(ca), .d, .q(t.x));\n"),
            [("q", _NONE)],
        ),
        # Written from outside, by a flop and by an assign.
        (
            _SYNC + _top("sy u(.c(cb), .q(s));\nalways_ff @(posedge ca) u.d <= d;\n"),
            [("d", "n_flop")],
        ),
        (
            _SYNC
            + _top(
                "logic a; always_ff @(posedge ca) a <= d;\nsy u(.c(cb), .q(s)); assign u.d = a;\n"
            ),
            [("d", "n_flop")],
        ),
        # Generate blocks of the unit: any of the loop, nested, without a label.
        (
            _top(
                "for (genvar i = 0; i < 2; i++) begin : g\n"
                "logic q; always_ff @(posedge ca) q <= d; end\n" + _ONE % "g[1].q"
            ),
            [("q", _NONE)],
        ),
        (
            _top(
                "if (1) begin : g if (1) begin : h\nlogic q; always_ff @(posedge ca) q <= d; end\n"
                + _ONE % "h.q"
                + "end\n"
            ),
            [("q", _NONE)],
        ),
        (
            _top(
                "if (1) begin logic q; always_ff @(posedge ca) q <= d; end\n" + _ONE % "genblk1.q"
            ),
            [("q", _NONE)],
        ),
        (
            _PR
            + _top(
                "for (genvar i = 0; i < 2; i++) begin : g pr p(.c(ca), .d); end\n"
                + _TWO % "g[0].p.q"
            ),
            [("q", "n_flop")],
        ),
        # A member, of which the width is not known; a clock; escaped names.
        (
            "module pr(input logic c, d); struct packed {logic a, b;} st;"
            " always_ff @(posedge c) st.a <= d; endmodule\n" + _top(_P + _TWO % "p.st.a"),
            [("st", _MANY)],
        ),
        (
            _PR + _top(_P + "logic x; always_ff @(posedge p.c) x <= d;\n" + _TWO % "x"),
            [("x", "n_flop")],
        ),
        (
            "module pr(input logic c, d); logic \\q.x ; always_ff @(posedge c) \\q.x <= d;"
            " endmodule\n" + _top("pr \\p$1 (.c(ca), .d);\n" + _TWO % "\\p$1 .\\q.x "),
            [("\\q.x", "n_flop")],
        ),
        # The nets of an interface that the unit holds.
        (
            "interface bif; logic q; modport m(output q); endinterface\n"
            + _top("bif b(); always_ff @(posedge ca) b.m.q <= d;\n" + _TWO % "b.q"),
            [("q", "n_flop")],
        ),
        # In an index, with the name of the module itself before it.
        (_PR + _top(_P + _ONE % "n[p.q]"), [("q", _CHAIN)]),
        (
            _top("logic a_q; always_ff @(posedge ca) a_q <= d;\n" + _ONE % "n[top.a_q]"),
            [("a_q", _CHAIN)],
        ),
        # In a function.
        (
            _PR + _top(_P + "function logic f(); return p.q; endfunction\n" + _ONE % "f()"),
            [("q", _CHAIN)],
        ),
    ],
)
def test_a_name_downwards(tmp_path: Path, text: str, rows: list[tuple[str, str]]) -> None:
    _graph, payload, lost = _payload(tmp_path, text)
    assert _rows(payload) == rows
    assert not lost


#: Each declares another `p` that code outside of it does not see.
_OTHERS = {
    "member": "struct packed {logic p, q;} v;",
    "member_of_a_type": "typedef struct packed {struct packed {logic q;} p;} s_t;",
    "argument": "function logic f(input logic p); return p; endfunction",
    "argument_of_a_task": "task f; input p; m = p; endtask",
    "local": "function logic f(); logic p; return p; endfunction",
    "enum_literal": "function logic f(); enum {p, x} v; return 0; endfunction",
    "typedef": "function logic f(); typedef logic p; return 0; endfunction",
    "parameter": "function logic f(); localparam p = 1; return p; endfunction",
    "parameter_of_a_block": "if (1) begin : g localparam p = 1; end",
    "parameter_of_a_class": "class k #(parameter p = 1); endclass",
    "net_of_a_block": "if (1) begin : g logic p; end",
    "genvar": "for (genvar p = 0; p < 2; p++) begin : g logic x; end",
    "loop_variable": "always_comb for (int p = 0; p < 2; p++) n[p] = d;",
    "foreach_variable": "always_comb foreach (n[p]) n[p] = d;",
    "variable_of_a_block": "always_comb begin struct packed {logic q;} p; p.q = d; m = p.q; end",
    "block": "always_comb begin begin : p logic q; q = d; m = q; end end",
    "property": "property x(p); @(posedge cb) p; endproperty",
    "covergroup": "covergroup x(int p); endgroup",
    "imported_parameter": "import pp::*;",
    "imported_struct": "import ps::*;",
}
_PKGS = (
    "package pp; parameter p = 1; endpackage\npackage ps; struct packed {logic q;} p; endpackage\n"
)
_BIF = "interface bif; logic q; modport p(output q); endinterface\n"


@pytest.mark.parametrize("other", _OTHERS)
@pytest.mark.parametrize(
    "name", ["p.q", "top.p.q", "$root.top.p.q", "n[p.q]", "interface", "port", "loop"]
)
def test_the_first_name_means_something_else_elsewhere(
    tmp_path: Path, other: str, name: str
) -> None:
    text = _OTHERS[other]
    if name == "interface":
        body = "bif p(); always_ff @(posedge ca) p.q <= d;\n" + _ONE % "p.q"
        design = _BIF + _top(f"{text}\n{body}")
    elif name == "port":
        reader = f"always_ff @(posedge c) o <= p.q;\n{text}".replace("cb", "c")
        design = (
            _BIF
            + "module rd(input logic c, d, bif p, output logic o); logic m; logic [7:0] n;\n"
            + f"{reader}\nendmodule\n"
            + _top("bif b(); always_ff @(posedge ca) b.q <= d; rd z(.c(cb), .d, .p(b), .o(s));\n")
        )
    elif name == "loop":
        body = "for (genvar i = 0; i < 2; i++) begin : p logic q; always_ff @(posedge ca) q <= d;"
        design = _top(f"{text}\n{body} end\n" + _ONE % "p[1].q")
    else:
        design = _PR + _top(f"{text}\n{_P}" + _ONE % name)
    _graph, payload, lost = _payload(tmp_path, _PKGS + design)
    assert _rows(payload) == [("q", _CHAIN if "[" in name else _NONE)]
    assert not lost


_AT = "always_ff @(posedge %s) "
_ST = "struct packed {logic q;} %s;"


@pytest.mark.parametrize(
    ("body", "rows"),
    [
        # A variable `p` that the reference sees goes before the instance around it.
        (_P + f"{_AT % 'cb'}begin {_ST % 'p'} p.q = d; s <= p.q; end\n", []),
        (
            _P + f"if (1) begin : g {_ST % 'p'} {_AT % 'cb'}p.q <= d; {_ONE % 'p.q'} end\n",
            [],
        ),
        (
            _P + "typedef struct packed {logic q;} s_t; s_t v; always_ff @(posedge cb) v.q <= d;\n"
            "function logic f(input s_t p); return p.q; endfunction\n" + _ONE % "f(v)",
            [],
        ),
        (f"{_ST % 'p'} {_AT % 'ca'}p.q <= d;\n" + _ONE % "p.q", ["p"]),
        (f"import ps::p; {_AT % 'ca'}p.q <= d;\n" + _ONE % "p.q", ["p"]),
        # The instance is the inner one.
        (f"{_ST % 'p'} if (1) begin : g {_P} {_ONE % 'p.q'} end\n", ["q"]),
        (f"localparam p = 1; if (1) begin : g {_P} {_ONE % 'p.q'} end\n", ["q"]),
        # `top.` leads past what the blocks around declare.
        (
            _P + f"{_AT % 'cb'}begin {_ST % 'p'} p.q = d; s <= top.p.q & p.q; end\n",
            ["q"],
        ),
        (
            f"logic q; {_AT % 'ca'}q <= d;\n"
            f"if (1) begin : g logic q; {_AT % 'cb'}q <= d; {_ONE % 'top.q'} end\n",
            ["q"],
        ),
        (
            f"logic q; {_AT % 'cb'}q <= d;\n"
            f"if (1) begin : g logic q; {_AT % 'ca'}q <= d; {_ONE % 'top.q'} end\n",
            [],
        ),
        # Something else called `top`, not seen or seen.
        (_P + "function logic f(input logic top); return top; endfunction\n" + _ONE % "top.p.q",
         ["q"]),
        (_P + "struct packed {logic top;} v;\n" + _ONE % "top.p.q", ["q"]),
        (_P + f"{_AT % 'cb'}begin struct packed {{{_ST % 'p'}}} top; top.p.q = d;"
         " s <= top.p.q; end\n", []),
    ],
)  # fmt: skip
def test_the_innermost_declaration_decides(tmp_path: Path, body: str, rows: list[str]) -> None:
    _graph, payload, lost = _payload(tmp_path, _PKGS + _PR + _top(body))
    assert [name for name, _why in _rows(payload)] == rows
    assert not lost


@pytest.mark.parametrize("own", ["", "if (1) begin : g localparam %s = 1; end"])
@pytest.mark.parametrize("name", ["top", "p"])
def test_a_name_upwards_past_a_parameter_of_a_block(tmp_path: Path, name: str, own: str) -> None:
    """The graph has the parameter without its block: it is not taken for the scope."""
    child = "module ch(input logic c, output logic r); %s\nalways_ff @(posedge c) r <= %s;"
    net = "top.p.q" if name == "top" else "p.q"
    text = own % name if own else ""
    design = child % (text, net) + " endmodule\n" + _PR
    _graph, payload, lost = _payload(tmp_path, design + _top(f"{text}\n{_P}ch u(.c(cb), .r(s));\n"))
    assert _rows(payload) == [("q", _NONE)]
    assert not lost


#: What uses a net in an index, or a part of one: ``%s`` is the reference.
_USES = [
    "always_ff @(posedge cb) s <= w[%s];",
    "always_ff @(posedge cb) s <= b_q[w[%s]];",
    "always_ff @(posedge cb) s <= w[%s + b_q];",
    "always_ff @(posedge cb) s <= w[{b_q[0], %s}];",
    "always_ff @(posedge cb) s <= top.w[%s];",
    "always_ff @(posedge cb) s <= w[%s+:1];",
    "always_ff @(posedge cb) s <= |mem[%s].x;",
    "always_ff @(posedge cb) s <= |top.mem[%s].x;",
    "always_ff @(posedge cb) if (w[%s]) s <= 1'b1;",
    "always_ff @(posedge cb) w2[%s] <= d;",
    "always_ff @(posedge cb) top.w2[%s] <= d;",
    "always_ff @(posedge cb) w2[b_q[%s]] <= d;",
    "always_ff @(posedge cb) mem[%s].x <= {d, d};",
    "assign n[%s] = d; always_ff @(posedge cb) s <= n[0];",
    "assign n = w[%s]; always_ff @(posedge cb) s <= n[0];",
    "buf (n[0], w[%s]); always_ff @(posedge cb) s <= n[0];",
    "function logic f(); return w[%s]; endfunction always_ff @(posedge cb) s <= f();",
    "snk z(.c(cb), .d(w[%s]));",
    "snk z(.c(cb), .d(%s));",
]


@pytest.mark.parametrize("part", ["", "[0]", "[1:0]", "[b_q]", "[b_q[0]]"])
@pytest.mark.parametrize("use", _USES)
def test_a_name_in_an_index_and_with_a_select(tmp_path: Path, use: str, part: str) -> None:
    """``w[top.a_q[0]]`` is ``w[a_q[0]]``, and so with the register of an instance."""
    text = (
        "module pr(input logic c, input logic [1:0] d, output logic [1:0] a_q);\n"
        "always_ff @(posedge c) a_q <= d; endmodule\n"
        "module snk(input logic c, input logic [1:0] d); logic r;\n"
        "always_ff @(posedge c) r <= ^d; endmodule\n"
    ) + _top(
        "logic [1:0] a_q, b_q; logic [3:0] w, w2, n; struct packed {logic [1:0] x;} mem [4];\n"
        "pr p(.c(ca), .d({d, d}), .a_q()); always_ff @(posedge ca) a_q <= {d, d};\n"
        "always_ff @(posedge cb) begin w <= {4{d}}; b_q <= {d, d}; end\n" + use + "\n"
    )
    found = {}
    for number, name in enumerate(("a_q", "top.a_q", "$root.top.a_q", "p.a_q", "top.p.a_q")):
        if name[0] == "$" and part and "mem[%s].x <=" in use:
            continue  # no target for the grammar, which gives a syntax error
        root = tmp_path / str(number)
        root.mkdir()
        _graph, payload, lost = _payload(root, text.replace("%s", name + part))
        assert not lost
        found[name] = [net for net, _why in _rows(payload)]
    assert found["a_q"]
    assert all(rows == found["a_q"] for rows in found.values()), found


_CH = "module ch(input logic c, output logic r); always_ff @(posedge c) r <= %s; endmodule\n"
_MID = "module mid(input logic c, output logic r); ch u(.c, .r); endmodule\n"
_AQ = "logic a_q; always_ff @(posedge ca) a_q <= d;\n"


@pytest.mark.parametrize(
    ("text", "row"),
    [
        (_CH % "top.a_q" + _top(_AQ + "ch u(.c(cb), .r(s));\n"), "a_q"),
        (_CH % "a_q" + _top(_AQ + "ch u(.c(cb), .r(s));\n"), None),  # no path: an implicit net
        (_CH % "$root.top.a_q" + _top(_AQ + "ch u(.c(cb), .r(s));\n"), "a_q"),
        (_CH % "top.a_q" + _MID + _top(_AQ + "mid u(.c(cb), .r(s));\n"), "a_q"),
        (_PR + _CH % "p.q" + _top(_P + "ch u(.c(cb), .r(s));\n"), "q"),  # a sibling
        (_PR + _CH % "p.q" + _MID + _top(_P + "mid u(.c(cb), .r(s));\n"), "q"),
        (_PR + _CH % "top.p.q" + _MID + _top(_P + "mid u(.c(cb), .r(s));\n"), "q"),
        (
            _CH % "g.q"
            + _top(
                "if (1) begin : g logic q; always_ff @(posedge ca) q <= d;"
                " ch u(.c(cb), .r(s)); end\n"
            ),
            "q",
        ),
        # Another top level.
        ("module glbl(input logic c, d); logic g; always_ff @(posedge c) g <= d; endmodule\n"
         + _top(_ONE % "glbl.g"), "g"),
    ],
)  # fmt: skip
def test_a_name_upwards(tmp_path: Path, text: str, row: str | None) -> None:
    _graph, payload, lost = _payload(tmp_path, text)
    assert _rows(payload) == ([] if row is None else [(row, _NONE)])
    assert not lost


def test_a_name_in_a_function_of_the_file(tmp_path: Path) -> None:
    text = "function logic f(); return top.p.q; endfunction\n" + _PR + _top(_P + _ONE % "f()")
    _graph, payload, lost = _payload(tmp_path, text)
    assert _rows(payload) == [("q", _CHAIN)]
    assert not lost


def test_a_child_in_two_parents_reads_the_net_of_each(tmp_path: Path) -> None:
    """``p.q`` is that of the module around, which is another for each instance."""
    text = (
        _PR
        + _CH % "p.q"
        + "module one(input logic ca, cb, d, output logic r);\n"
        + "  pr p(.c(ca), .d); ch u(.c(cb), .r);\nendmodule\n"
        + _top("one a(.ca(ca), .cb(cb), .d, .r(s)); one b(.ca(cb), .cb(cb), .d, .r(m));\n")
    )
    _graph, payload, _lost = _payload(tmp_path, text)
    assert [(e["signal_name"], e["occurrence_count"]) for e in payload["cdc_suspects"]] == [
        ("q", 1)
    ]


def test_two_instances_are_two_nets(tmp_path: Path) -> None:
    text = _PR + _top(
        "pr p1(.c(ca), .d); pr p2(.c(cb), .d);\n"
        + _ONE % "p1.q"
        + "always_ff @(posedge cb) m <= p2.q;\n"
    )
    _graph, payload, _lost = _payload(tmp_path, text)
    (row,) = payload["cdc_suspects"]
    assert (row["signal_name"], row["instances"]) == ("q", ["top.p1"])


@pytest.mark.parametrize(
    ("text", "names"),
    [
        (_ONE % "p.zz", "`p.zz` in `top`"),
        (_ONE % "p.zz ^ p.yy ^ x.y ^ x.z", "`p.yy`, `p.zz`, `x.y` and 1 more in `top`"),
        ("ip x(.c(ca));\n" + _ONE % "x.q", "`x.q` in `top`"),  # a black box
        (_ONE % "d & p.K", None),  # a parameter is no net
        (_ONE % "p.f()", None),
        ("typedef struct packed {logic a;} t; t v;\n" + _ONE % "v.a", None),
    ],
)
def test_a_name_that_is_no_net(tmp_path: Path, text: str, names: str | None) -> None:
    _graph, payload, lost = _payload(tmp_path, _PR + _top(_P + text))
    assert payload["cdc_suspects"] == []
    if names is None:
        assert not lost
    else:
        assert len(lost) == 1
        assert lost[0].startswith(f"t.sv: {names}: no such net in the design; a crossing")


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / "hier_names" / "design.sv").read_text()
    design, testbench = text.split("// Looks into")
    _graph, payload, lost = _payload(tmp_path, design)
    alone = _rows(payload)
    assert alone == [
        ("a_q", _NONE),
        ("d", "n_flop"),
        ("q", _NONE),
        ("q", _NONE),
        ("q", _NONE),
        ("w", _MANY),
        ("x", _NONE),
    ]
    assert not lost
    _graph, payload, _lost = _payload(tmp_path, design + "//" + testbench)
    inside = [
        e
        for e in payload["cdc_suspects"]
        if e["reader_id"].rpartition(":")[2].partition(".")[0] not in ("tb", "mon")
    ]
    assert sorted(v for _n, v in _rows({"cdc_suspects": inside})) == sorted(v for _n, v in alone)
    (sync,) = [e for e in inside if e["synchronizer"] and e["synchronizer"]["kind"] == "n_flop"]
    assert sync["read_by_name"] == ["tb"]


# -- a testbench that looks into the design ----------------------------------------

_DUT = (
    _SYNC
    + "module dut(input logic ca, cb, d, output logic s);\n"
    + "  logic a; always_ff @(posedge ca) a <= d;\n  sy u(.c(cb), .d(a), .q(s));\nendmodule\n"
    + "module mon(input logic c, x); int e; always @(posedge c) if (x) e <= e + 1; endmodule\n"
)


def _tb(body: str, name: str = "tb") -> str:
    return (
        f"module {name}(input logic ca, cb, d, output logic s);\n"
        f"dut u_dut(.*); int e; wire w;\n{body}\nendmodule\n"
    )


@pytest.mark.parametrize(
    "body",
    [
        "always @(posedge cb) if (u_dut.u.m !== s) e <= e + 1;",
        "assign w = u_dut.u.m;",
        "mon x(.c(cb), .x(u_dut.u.m));",
        "assign w = u_dut.u.m; mon x(.c(cb), .x(w));",
        # What a testbench waits for is no clock of the design.
        "always @(posedge u_dut.u.m) e <= e + 1;",
        "mon x(.c(u_dut.u.m), .x(d));",
        "assign w = u_dut.u.m; always @(posedge w) e <= e + 1;",
        "assign w = u_dut.u.m; mon x(.c(w), .x(w));",
        "always @(posedge cb or negedge u_dut.u.m) if (!u_dut.u.m) e <= 0; else e <= e + 1;",
    ],
)
def test_a_testbench_leaves_the_rows_of_the_design(tmp_path: Path, body: str) -> None:
    _graph, payload, _lost = _payload(tmp_path, _DUT + _tb(body))
    (row,) = [e for e in payload["cdc_suspects"] if e["reader_id"].endswith("sy.always@2")]
    assert row["synchronizer"]["kind"] == "n_flop"
    # One that only waits for the net reads nothing.
    waits = body in ("always @(posedge u_dut.u.m) e <= e + 1;", "mon x(.c(u_dut.u.m), .x(d));")
    assert row.get("read_by_name", []) == ([] if waits else ["tb"])


def test_the_note_names_the_testbenches(tmp_path: Path) -> None:
    look = "always @(posedge cb) if (u_dut.u.m) e <= e + 1;"
    text = _DUT + "".join(_tb(look, f"tb{n}") for n in range(7)) + _tb("", "quiet")
    _graph, payload, _lost = _payload(tmp_path, text)
    (row,) = payload["cdc_suspects"]
    assert row["read_by_name"] == [f"tb{n}" for n in range(5)]
    assert row["read_by_name_count"] == 7
    from click.testing import CliRunner

    from hdl_kgraph.cli.main import main

    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert "[first stage also read by tb0, tb1, tb2, tb3, tb4 (+2 more) by name]" in out.output


def test_a_configured_top_is_no_testbench(tmp_path: Path) -> None:
    text = _DUT + _tb("always @(posedge cb) if (u_dut.u.m) e <= e + 1;")
    _graph, payload, _lost = _payload(tmp_path, text, top=("tb",))
    (row,) = payload["cdc_suspects"]
    assert row["synchronizer"] is None
    assert row["why"] == _CHAIN


def test_a_module_of_the_design_that_reads_the_first_stage(tmp_path: Path) -> None:
    text = _DUT.replace("q(s));", "q(s));\n logic t; always_ff @(posedge cb) t <= u.m;") + _tb("")
    _graph, payload, _lost = _payload(tmp_path, text)
    (row,) = payload["cdc_suspects"]
    assert row["why"] == _CHAIN


# -- clocks by name ------------------------------------------------------------------

_PLL = "module pll(input logic r); logic k; always_ff @(posedge r) k <= ~k; endmodule\n" + _FF
_PLL_COMB = "module pll(input logic r); logic k; assign k = r; endmodule\n" + _FF


@pytest.mark.parametrize("pll", [_PLL, _PLL_COMB], ids=["divider", "assign"])
@pytest.mark.parametrize(
    "users",
    [
        "ff a(.c({0}), .d, .q(m)); ff b(.c({1}), .d(m), .q(s));",
        "always_ff @(posedge {0}) m <= d; always_ff @(posedge {1}) s <= m;",
        "ff a(.c({0}), .d, .q(m)); always_ff @(posedge {1}) s <= m;",
        "wire k1 = {0}; wire k2 = {1}; ff a(.c(k1), .d, .q(m)); ff b(.c(k2), .d(m), .q(s));",
        "wire k1 = {0}; wire k2 = {1};"
        " always_ff @(posedge k1) m <= d; always_ff @(posedge k2) s <= m;",
        "wire k1 = {0}; ff a(.c(k1), .d, .q(m)); ff b(.c({1}), .d(m), .q(s));",
    ],
)
def test_a_clock_of_an_instance(tmp_path: Path, pll: str, users: str) -> None:
    """One domain however it is named, two for two instances."""
    plls = "pll u1(.r(ca)); pll u2(.r(cb));\n"
    _graph, payload, _lost = _payload(tmp_path, pll + _top(plls + users.format("u1.k", "u1.k")))
    assert payload["cdc_suspects"] == []
    _graph, payload, _lost = _payload(tmp_path, pll + _top(plls + users.format("u1.k", "u2.k")))
    (row,) = payload["cdc_suspects"]
    assert (row["driver_domain"], row["reader_domain"]) == ("u1.k", "u2.k")


def test_a_reset_by_name(tmp_path: Path) -> None:
    text = _PR + _top(
        _P + "always_ff @(posedge cb or negedge p.q) if (!p.q) s <= 0; else s <= d;\n"
    )
    _graph, payload, _lost = _payload(tmp_path, text)
    (row,) = payload["rdc_crossings"]
    assert (row["resets"], row["launch_domains"], row["reset_domains"]) == (["pr.q"], ["c"], ["cb"])


# -- the other readers of the graph --------------------------------------------------


def test_who_drives_and_reads_a_net_by_name(tmp_path: Path) -> None:
    graph, _payload_, _lost = _payload(tmp_path, _PR + _top(_P + _ONE % "p.q"))
    found = signal_drivers(graph, "q", None, readers=True)
    assert [r["site"] for r in found] == ["top.always@9"]
    assert GraphQuery(default_db_path(tmp_path)).signal_drivers("q", None, readers=True) == found


def test_lint_counts_a_use_by_name(tmp_path: Path) -> None:
    sink = "module t(input logic c, output logic r); logic x; always_ff @(posedge c) r <= x;"
    text = (
        _PR
        + sink
        + " endmodule\n"
        + _top(_P + _ONE % "p.q" + "t t(.c(ca), .r(m)); always_ff @(posedge ca) t.x <= d;\n")
    )
    graph, _summary, _lost = _payload(tmp_path, text)
    names = [f.message for f in [*undriven_signals(graph, set()), *unread_signals(graph, set())]]
    assert not [m for m in names if "`x`" in m or "'x'" in m or "pr.q" in m], names
    assert [m for m in names if "w" in m]  # `p.w` is read by nobody


def test_the_names_are_no_nets_of_an_sdc_file(tmp_path: Path) -> None:
    """A constraint names the net of the instance, not the one that stands for it."""
    (tmp_path / "t.sdc").write_text("set_false_path -from [get_nets p.q]\n")
    graph, _summary, _lost = _payload(tmp_path, _PR + _top(_P + _ONE % "p.q"))
    held = [n for n, d in graph.nodes(data=True) if d["attrs"].get("hier")]
    assert len(held) == 1
    assert not [
        u for u, _v, d in graph.in_edges(held[0], data=True) if d["kind"] is EdgeKind.CONSTRAINS
    ]


# -- against the same design with ports ----------------------------------------------


def _design(rng: random.Random, how: str) -> str:
    """Producers and consumers in several clocks, that meet on a port, or by a name
    downwards or upwards."""
    clocks, kinds = rng.choice((2, 3)), rng.randint(1, 2)
    made = [(rng.randrange(kinds), rng.randrange(clocks)) for _ in range(rng.randint(1, 4))]
    used = [
        (rng.randrange(clocks), rng.randrange(len(made)), rng.choice("fsc"), rng.random() < 0.3)
        for _ in range(rng.randint(1, 4))
    ]
    out: list[str] = []
    port = how == "port"
    for m in range(kinds):
        head, inside = (", output logic q", "") if port else ("", "  logic q;\n")
        out.append(
            f"module pr{m}(input logic c, d{head});\n{inside}"
            f"  always_ff @(posedge c) q <= {'~' * m}d;\nendmodule\n"
        )
    body: list[str] = []
    for i, (m, c) in enumerate(made):
        body.append(
            f"  logic w{i}; pr{m} p{i}(.c(ck{c}), .d(d), .q(w{i}));"
            if port
            else f"  pr{m} p{i}(.c(ck{c}), .d(d));"
        )
    for j, (c, p, kind, nested) in enumerate(used):
        up = how == "up"
        net = (f"p{p}.q" if j % 2 else f"top.p{p}.q") if up else "x"
        text = {
            "f": f"  always_ff @(posedge c) r <= {net};",
            "s": f"  logic m; always_ff @(posedge c) begin m <= {net}; r <= m; end",
            "c": f"  logic w; assign w = {net} & e; always_ff @(posedge c) r <= w;",
        }[kind]
        ports, inner = ("", "") if up else (", x", ", .x(x)")
        out.append(f"module co{j}(input logic c, e{ports}, output logic r);\n{text}\nendmodule\n")
        if nested:
            out.append(
                f"module ne{j}(input logic c, e{ports}, output logic r);\n"
                f"  co{j} u(.c(c), .e(e){inner}, .r(r));\nendmodule\n"
            )
        actual = "" if up else f", .x({f'w{p}' if port else f'p{p}.q'})"
        body.append(f"  {'ne' if nested else 'co'}{j} c{j}(.c(ck{c}), .e(d){actual}, .r(r[{j}]));")
    clock_ports = ", ".join(f"ck{i}" for i in range(clocks))
    lines = "\n".join(body)
    return (
        "".join(out)
        + f"module top(input logic {clock_ports}, d, output logic [7:0] r);\n{lines}\nendmodule\n"
    )


def _reused(rng: random.Random, text: str) -> str:
    """*text* with declarations in its modules that use the names of its instances and
    modules once more, where they mean nothing to the rest of the module."""
    names = ["top", "q", *sorted(set(re.findall(r"^  (?:logic w\d; )?\w+ (\w+)\(", text, re.M)))]

    def more(head: re.Match[str]) -> str:
        out = head[0]
        for number in range(rng.randint(0, 3)):
            name = rng.choice(names)
            out += "\n" + rng.choice(
                [
                    "struct packed {{logic {0};}} z{1};",
                    "function logic z{1}(input logic {0}); return {0}; endfunction",
                    "function logic z{1}(); struct packed {{logic q;}} {0}; {0}.q = 0;"
                    " return {0}.q; endfunction",
                    "always_comb begin : z{1} logic {0}; {0} = 0; end",
                    "for (genvar {0} = 0; {0} < 2; {0}++) begin : z{1} end",
                    "if (1) begin : z{1} localparam {0} = 1; end",
                ]
            ).format(name, number)
        return out + "\n"

    return re.sub(r"^module .*\);$", more, text, flags=re.M)


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("reuse", [False, True])
def test_names_and_ports_give_the_same_crossings(tmp_path: Path, reuse: bool, seed: int) -> None:
    found = {}
    for how in ("port", "down", "up"):
        (tmp_path / how).mkdir()
        text = _design(random.Random(seed), how)
        if reuse:
            text = _reused(random.Random(seed), text)
        payload = _payload(tmp_path / how, text)[1]
        found[how] = sorted(
            (
                e["reader_id"].rpartition(":")[2].partition("@")[0],
                e["synchronizer"]["kind"] if e["synchronizer"] else e["why"],
                e["occurrence_count"],
            )
            for e in payload["cdc_suspects"]
        )
    assert found["down"] == found["port"]
    assert found["up"] == found["port"]
