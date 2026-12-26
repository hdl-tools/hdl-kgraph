"""Variables of a package and of ``$unit`` are nets of the whole design (#573).

``pk::v``, an imported ``v`` and a ``v`` declared outside of any module had no node,
so a crossing through one was not listed: not even with both flops in one module.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.graph.analysis import signal_drivers
from hdl_kgraph.graph.lint import undriven_signals, unread_signals
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_PK = (
    "package pk; logic v; logic [7:0] w; logic clk, rst_n; localparam K = 2; "
    "typedef struct packed {logic x; logic [2:0] y;} s_t; s_t st; endpackage\n"
)
_WRITER = "always_ff @(posedge ca) begin pk::v <= d; pk::w <= b; end\n"
_TWO = "always_ff @(posedge cb) begin m <= %s; q <= m; end\n"
_ONE = "always_ff @(posedge cb) q <= %s;\n"
_MANY, _NONE = "multi_bit_n_flop", "no_synchronizer"


def _top(body: str, header: str = "") -> str:
    return (
        f"module top {header}(input logic ca, cb, d, input logic [7:0] b, "
        f"output logic q, output logic [7:0] r);\nlogic m; logic [7:0] n;\n{body}endmodule\n"
    )


def _payload(root: Path) -> tuple[Any, dict[str, Any], list[str]]:
    """The graph, the clock summary, on which both builders and the database agree,
    and the warnings of the build."""
    report = run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return graph, payload, report.warnings


def _rows(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """``(net, verdict)`` per crossing."""
    return sorted(
        (e["signal_name"], e["synchronizer"]["kind"] if e["synchronizer"] else e["why"])
        for e in payload["cdc_suspects"]
    )


def _crossings(root: Path, text: str) -> list[tuple[str, str]]:
    (root / "top.sv").write_text(text)
    return _rows(_payload(root)[1])


@pytest.mark.parametrize(
    ("text", "rows"),
    [
        (_PK + _top(_WRITER + _TWO % "pk::v"), [("v", "n_flop")]),
        (_PK + _top(_WRITER + _ONE % "pk::v"), [("v", _NONE)]),
        (_PK + _top("import pk::*;\n" + _WRITER + _TWO % "v"), [("v", "n_flop")]),
        (_PK + _top("import pk::v;\n" + _WRITER + _TWO % "v"), [("v", "n_flop")]),
        (_PK + _top(_WRITER + _TWO % "v", "import pk::*; "), [("v", "n_flop")]),
        (_PK + "import pk::*;\n" + _top(_WRITER + _TWO % "v"), [("v", "n_flop")]),
        # Two flops do not synchronize a bus: its width is that of the declaration.
        (
            _PK + _top(_WRITER + "always_ff @(posedge cb) begin n <= pk::w; r <= n; end\n"),
            [("w", _MANY)],
        ),
        (_PK + _top(_WRITER + _TWO % "pk::w[pk::K]"), [("w", "n_flop")]),
        (_PK + _top(_WRITER + _TWO % "pk::w[2]"), [("w", "n_flop")]),
        (_PK + _top(_WRITER + _ONE % "b[pk::w[2:0]]"), [("w", "logic_in_chain")]),
        (_PK + _top(_WRITER + _ONE % "pk::v ? d : q"), [("v", "logic_in_chain")]),
        (
            _PK + _top(_WRITER + "always_ff @(posedge cb) if (pk::v) q <= d;\n"),
            [("v", "logic_in_chain")],
        ),
        (
            _PK + _top("always_ff @(posedge ca) {pk::v, pk::st.x} <= b[1:0];\n" + _TWO % "pk::v"),
            [("v", "n_flop")],
        ),
        (
            _PK + _top("always_ff @(posedge ca) pk::st.x <= d;\n" + _ONE % "pk::st.x"),
            [("st", _NONE)],
        ),
        # Through an assign, a gate, a subroutine of the unit.
        (_PK + _top(_WRITER + "assign m = pk::v;\n" + _ONE % "m"), [("m", _NONE)]),
        (
            _PK + _top("always_ff @(posedge ca) m <= d;\nassign pk::v = m;\n" + _ONE % "pk::v"),
            [("v", _NONE)],
        ),
        (
            _PK + _top("always_ff @(posedge ca) m <= d;\nbuf (pk::v, m);\n" + _ONE % "pk::v"),
            [("v", _NONE)],
        ),
        (
            _PK
            + _top(
                "task put(input logic i); pk::v <= i; endtask\n"
                "always_ff @(posedge ca) put(d);\n" + _ONE % "pk::v"
            ),
            [("v", _NONE)],
        ),
        (
            _PK
            + _top(
                "task automatic put(input logic i, output logic o); o = i; endtask\n"
                "always_ff @(posedge ca) put(d, pk::v);\n" + _ONE % "pk::v"
            ),
            [("v", _NONE)],
        ),
        (
            _PK
            + _top(
                "function automatic logic get(); return pk::v; endfunction\n"
                + _WRITER
                + _ONE % "get()"
            ),
            [("v", "logic_in_chain")],
        ),
        # As a clock.
        (
            _PK + _top("assign pk::clk = ca;\nalways_ff @(posedge pk::clk) m <= d;\n" + _ONE % "m"),
            [("m", _NONE)],
        ),
        # $unit, by both of its names.
        ("logic v;\n" + _top("always_ff @(posedge ca) v <= d;\n" + _TWO % "v"), [("v", "n_flop")]),
        (
            "logic v;\n" + _top("always_ff @(posedge ca) $unit::v <= d;\n" + _TWO % "v"),
            [("v", "n_flop")],
        ),
    ],
)
def test_a_crossing_through_a_package_variable(
    tmp_path: Path, text: str, rows: list[tuple[str, str]]
) -> None:
    assert _crossings(tmp_path, text) == rows


@pytest.mark.parametrize(
    "text",
    [
        # The unit's own v hides the others.
        _PK + _top("import pk::*;\nlogic v;\n" + _WRITER + _TWO % "v"),
        "logic v;\n"
        + _top("logic v;\n" + _TWO % "v")
        + "module w(input logic c, d); always_ff @(posedge c) v <= d; endmodule\n",
        # A module does not see the names of the one that instantiates it.
        _PK
        + _top("import pk::*;\nalways_ff @(posedge ca) v <= d;\nrd u (.c(cb), .q);\n")
        + "module rd(input logic c, output logic q); always_ff @(posedge c) q <= v; endmodule\n",
        # What a package imports is not its own, but for an export.
        _PK + "package other; import pk::*; endpackage\n" + _top(_WRITER + _ONE % "other::v"),
        # An explicit import comes before all of another package.
        _PK
        + "package other; logic v; endpackage\n"
        + _top("import pk::*;\nimport other::v;\n" + _WRITER + _ONE % "v"),
        # The same clock.
        _PK + _top(_WRITER + "always_ff @(posedge ca) q <= pk::v;\n"),
    ],
)
def test_another_net_of_the_name(tmp_path: Path, text: str) -> None:
    assert _crossings(tmp_path, text) == []


@pytest.mark.parametrize("export", ["export pk::*;", "export pk::v;", "export *::*;"])
def test_an_exported_name(tmp_path: Path, export: str) -> None:
    other = f"package other; import pk::*; {export} endpackage\n"
    for name in ("other::v", "v"):
        body = "import other::*;\n" + _WRITER + _ONE % name
        assert _crossings(tmp_path, _PK + other + _top(body)) == [("v", _NONE)]


def test_two_packages_with_the_name(tmp_path: Path) -> None:
    """Which one is meant is not known: both are listed, with less confidence."""
    other = "package other; logic v; endpackage\n"
    body = "import pk::*;\nimport other::*;\n" + _WRITER + _ONE % "v"
    (tmp_path / "top.sv").write_text(_PK + other + _top(body))
    _graph, payload, _warnings = _payload(tmp_path)
    assert [e["confidence"] for e in payload["cdc_suspects"]] == [0.6]


def test_constants_are_no_nets(tmp_path: Path, fixtures_dir: Path) -> None:
    """A parameter, a ``const``, an enum member and a function of a package give no
    node, no edge and no warning."""
    for name in ("pkg.sv", "units.sv"):
        (tmp_path / name).write_text((fixtures_dir / "package_nets" / name).read_text())
    graph, _payload_, warnings = _payload(tmp_path)
    process = next(n for n in graph if "process:constants." in n)
    assert {graph.nodes[v]["name"] for _u, v in graph.out_edges(process)} == {"c", "d", "q"}
    assert not [n for n, data in graph.nodes(data=True) if data["attrs"].get("unresolved")]
    assert not warnings


def test_the_design_of_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    for name in ("pkg.sv", "units.sv"):
        (tmp_path / name).write_text((fixtures_dir / "package_nets" / name).read_text())
    _graph, payload, _warnings = _payload(tmp_path)
    assert _rows(payload) == [
        ("d", _NONE),  # .d(pk::w[pk::K])
        ("rst_n", _NONE),
        ("v", "logic_in_chain"),
        ("v", "n_flop"),
        ("v", _NONE),  # .d(pk::v)
        ("w", _MANY),
        ("x", _NONE),
    ]
    # The declaration is the package's, in every row.
    assert {e["file"] for e in payload["cdc_suspects"] if e["signal_name"] in "vw"} == {"pkg.sv"}
    assert payload["rdc_count"] == 1
    assert "pk.rst_n" in json.dumps(payload["rdc_crossings"])


def test_the_variables_of_unit(tmp_path: Path, fixtures_dir: Path) -> None:
    for name in ("unit.sv", "unit.svh"):
        (tmp_path / name).write_text((fixtures_dir / "package_nets" / name).read_text())
    assert _rows(_payload(tmp_path)[1]) == [("from_header", _NONE), ("of_unit", _NONE)]


def test_each_file_has_its_unit(tmp_path: Path) -> None:
    """``$unit`` ends with the file: another file's ``v`` is another net."""
    (tmp_path / "a.sv").write_text(
        "logic v;\nmodule wr(input logic c, d); always_ff @(posedge c) v <= d; endmodule\n"
    )
    text = _top("wr u (.c(ca), .d);\n" + _ONE % "v")
    assert _crossings(tmp_path, "logic v;\n" + text) == []


def test_vhdl_package_signals(tmp_path: Path, fixtures_dir: Path) -> None:
    for name in ("pkg.vhd", "units.vhd"):
        (tmp_path / name).write_text((fixtures_dir / "package_nets" / name).read_text())
    graph, payload, _warnings = _payload(tmp_path)
    assert _rows(payload) == [
        ("v", "logic_in_chain"),
        ("v", "no_synchronizer"),
        ("w", "no_synchronizer"),
    ]
    # ``work.vpk.w`` is no net called ``work``, ``work.vpk.K`` none at all.
    assert not [n for n in graph if n.startswith("unresolved:signal:")]


def test_a_package_that_is_not_in_the_build(tmp_path: Path) -> None:
    """Its variables have no node; the build says so, once for each package."""
    body = "always_ff @(posedge ca) gone::v <= d;\n" + _ONE % "gone::v & gone::w"
    (tmp_path / "top.sv").write_text(_top(body))
    _graph, payload, warnings = _payload(tmp_path)
    assert payload["cdc_suspects"] == []
    assert [w for w in warnings if "gone" in w] == [
        "package 'gone' (of `gone::v`) is not in the build: a crossing through a variable "
        "of it is not listed"
    ]


@pytest.mark.parametrize(
    ("body", "verdict"),
    [
        # Imported from a package that is not there: of any width.
        ("import gone::*;\nalways_ff @(posedge ca) v <= d;\n" + _TWO % "v", _MANY),
        # An implicit net has one bit (LRM 6.10).
        ("assign v = m2;\nlogic m2;\nalways_ff @(posedge ca) m2 <= d;\n" + _TWO % "v", "n_flop"),
        ("fl u (.c(ca), .d, .q(v));\n" + _TWO % "v", "n_flop"),
        ("logic m2;\nalways_ff @(posedge ca) m2 <= d;\nbuf (v, m2);\n" + _TWO % "v", "n_flop"),
    ],
)
def test_the_width_of_an_undeclared_net(tmp_path: Path, body: str, verdict: str) -> None:
    flop = "module fl(input c, d, output logic q); always_ff @(posedge c) q <= d; endmodule\n"
    assert [v for _net, v in _crossings(tmp_path, _top(body) + flop)] == [verdict]


def test_one_net_in_every_instance(tmp_path: Path) -> None:
    """A module that names it is instantiated with two clocks: one crossing."""
    text = _PK + _top(
        "always_ff @(posedge ca) pk::v <= d;\nrd u1 (.c(ca), .q(q));\nrd u2 (.c(cb), .q(r[0]));\n"
    )
    text += (
        "module rd(input logic c, output logic q); always_ff @(posedge c) q <= pk::v; endmodule\n"
    )
    (tmp_path / "top.sv").write_text(text)
    _graph, payload, _warnings = _payload(tmp_path)
    assert [(e["driver_domain"], e["reader_domain"]) for e in payload["cdc_suspects"]] == [
        ("ca", "cb")
    ]


@pytest.mark.parametrize("name", ["pk::v", "v"])
def test_two_instances_that_read_the_first_flop(tmp_path: Path, name: str) -> None:
    """Two registers behind the first one, in one process of a module that is
    instantiated twice: no synchronizer, as when the net came through a port."""
    rows = {}
    for count in (1, 2):
        text = _PK + _top(
            "always_ff @(posedge ca) m <= d;\n"
            f"import pk::*;\nalways_ff @(posedge cb) {name} <= m;\nmid u1 (.c(cb), .q(q));\n"
            + "mid u2 (.c(cb), .q(r[0]));\n"
            * (count - 1)
        )
        text += "module mid(input logic c, output logic q); rd u (.*); endmodule\n"
        text += "module rd import pk::*;(input logic c, output logic q);\n"
        text += f"always_ff @(posedge c) q <= {name}; endmodule\n"
        rows[count] = _crossings(tmp_path, text)
    assert rows == {1: [("m", "n_flop")], 2: [("m", "logic_in_chain")]}


def test_a_chain_from_one_name_to_the_other(tmp_path: Path) -> None:
    """The first flop writes ``pk::v``, the second reads ``v``, in an instance."""
    text = _PK + _top("always_ff @(posedge ca) m <= d;\nsync u (.c(cb), .d(m), .q);\n")
    text += "module sync import pk::*;(input logic c, d, output logic q);\n"
    text += "always_ff @(posedge c) pk::v <= d;\nalways_ff @(posedge c) q <= v;\nendmodule\n"
    assert _crossings(tmp_path, text) == [("d", "n_flop")]


@pytest.mark.parametrize(
    ("index", "verdict"),
    [
        ("pk::K", "n_flop"),  # a constant (#587)
        # Not in the build: which bit crosses is not known.
        ("gone::i", _MANY),
        ("cl::i", _MANY),
        ("pk::w[1:0]", "logic_before_sync"),
    ],
)
def test_an_index_on_a_port(tmp_path: Path, index: str, verdict: str) -> None:
    text = _PK + "class cl; static int i; endclass\n"
    text += _top(f"always_ff @(posedge ca) n <= b;\nsync u (.c(cb), .d(n[{index}]), .q);\n")
    text += "module sync(input logic c, d, output logic q); logic m;\n"
    text += "always_ff @(posedge c) begin m <= d; q <= m; end endmodule\n"
    assert _crossings(tmp_path, text) == [("d", verdict)]


def test_a_name_in_a_unit_is_tied_to_the_variable(tmp_path: Path) -> None:
    (tmp_path / "top.sv").write_text(_PK + _top(_WRITER + _ONE % "pk::v"))
    graph, _payload_, _warnings = _payload(tmp_path)
    ties = {
        (graph.nodes[u]["qualified_name"], graph.nodes[v]["qualified_name"], d["confidence"])
        for u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.REFERS_TO
    }
    assert ties == {("top.pk::v", "pk.v", 1.0), ("top.pk::w", "pk.w", 1.0)}


def test_what_drives_and_reads_a_package_variable(tmp_path: Path) -> None:
    """``v`` names the variable however a unit says it, ``pk::v`` that way of saying it."""
    (tmp_path / "top.sv").write_text(
        _PK
        + _top(_WRITER + _ONE % "pk::v")
        + "module rd(input logic c, output logic q); import pk::v;\n"
        "always_ff @(posedge c) q <= v; endmodule\n"
    )
    graph, _payload_, _warnings = _payload(tmp_path)
    query = GraphQuery(default_db_path(tmp_path))

    def units(signal: str, module: str | None, readers: bool) -> list[str]:
        records = query.signal_drivers(signal, module, readers)
        assert signal_drivers(graph, signal, module, readers) == records
        return [r["module"] for r in records]

    assert units("v", None, False) == ["top"]
    assert units("v", None, True) == ["pk", "top"]
    assert units("v", "top", True) == units("pk::v", None, True) == ["top"]


def test_lint_says_nothing_of_shared_variables(tmp_path: Path) -> None:
    """A class or a subroutine may use one, which gives no edge."""
    text = "logic u;\n" + _PK + _top("import pk::*;\n" + _ONE % "v")
    (tmp_path / "top.sv").write_text(text)
    graph, _payload_, _warnings = _payload(tmp_path)
    found = [*undriven_signals(graph), *unread_signals(graph)]
    assert {f.name for f in found} <= {"top.r", "top.m", "top.n"}


def test_an_sdc_object_is_no_package_variable(tmp_path: Path) -> None:
    """``get_nets v`` names the net of the design; the package's has no path in it."""
    body = _WRITER + "logic v;\nalways_ff @(posedge ca) v <= d;\n" + _ONE % "pk::v ^ v"
    (tmp_path / "c.sdc").write_text("set_false_path -through [get_nets v]\n")
    assert len(_crossings(tmp_path, _PK + _top(body))) == 1
