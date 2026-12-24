"""#569: ``cap u (q[2], cb);`` is an instance, though the grammar reads it as
one of a user-defined primitive, whose first terminal is an lvalue.

It made no instance, so a crossing into the module was not listed, with no
warning. That text depends on what stands before it: after a declaration, an
``always`` or an ``assign`` it is a primitive, first in the module it is not.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.graph.lint import run_checks
from hdl_kgraph.parser.preprocessor import MacroTable, Preprocessor
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LINE = "cap u (q[2], cb);"


def _build(root: Path, fixtures_dir: Path, body: str) -> tuple[Any, dict[str, Any], int]:
    """The graph, the clock summary (on which both builders agree), the parse errors."""
    text = (fixtures_dir / "bit_select_instance" / "top.sv").read_text()
    assert text.count(_LINE) == 1
    (root / "top.sv").write_text(text.replace(_LINE, body))
    report = run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return graph, payload, report.parse_error_count


def _instances(graph: Any) -> list[str]:
    return sorted(
        f"{d['attrs']['target']} {d['name']}{d['attrs'].get('array', '')}"
        for _n, d in graph.nodes(data=True)
        if d["kind"] is NodeKind.INSTANCE
    )


@pytest.mark.parametrize("before", ["", "logic n;", "assign w = i;", "initial begin end"])
@pytest.mark.parametrize(
    ("line", "instances", "confidence"),
    [
        (_LINE, ["cap u"], 1.0),
        ("cap u (q[2], cb, r);", ["cap u"], 1.0),
        ("cap u [1:0] (q[2], cb);", ["cap u[1:0]"], 1.0),
        ("cap u (q[2], cb), v (q[1], cb);", ["cap u", "cap v"], 1.0),
        ("cap u (a_q, cb), v (q[1], cb);", ["cap u", "cap v"], 1.0),
        ("cap #(1) u (q[2], cb);", ["cap u"], 1.0),
        ("cap #(K + 1) u (q[2], cb);", ["cap u"], 1.0),
        ("cap #2 u (q[2], cb);", ["cap u"], 1.0),
        ("(* keep *) cap u (q[2], cb);", ["cap u"], 1.0),
        ("cap u (q[2] /* d */, // c\n cb);", ["cap u"], 1.0),
        ("cap u (q[K], cb);", ["cap u"], 0.6),
        ("cap u (q[i], cb);", ["cap u"], 0.6),
        ("cap u (q[2], q[1]);", ["cap u"], 1.0),  # on the clock `q`
        ("cap u ({q[2]}, cb, r);", ["cap u"], 1.0),
        ("cap u ({q[2], a_q}, cb, r);", ["cap u"], 0.6),
        # What worked before: no bit select first, and by name.
        ("cap u ({a_q}, cb, r);", ["cap u"], 1.0),
        ("cap u (q[2:1], cb);", ["cap u"], 1.0),
        ("cap u ((q[2]), cb);", ["cap u"], 1.0),
        ("cap u (a_q, cb);", ["cap u"], 1.0),
        ("cap u (.d(q[2]), .c(cb));", ["cap u"], 1.0),
        ("if (K) begin : g cap u (q[2], cb); end", ["cap u"], 1.0),
    ],
)
def test_a_bit_select_as_first_connection(
    tmp_path: Path,
    fixtures_dir: Path,
    before: str,
    line: str,
    instances: list[str],
    confidence: float | None,
) -> None:
    graph, payload, errors = _build(tmp_path, fixtures_dir, f"{before}\n{line}")
    assert (_instances(graph), errors) == (instances, 0)
    listed = {(e["signal_name"], e["confidence"]) for e in payload["cdc_suspects"]}
    assert listed == ({("d", confidence)} if confidence else set())


def test_blanks_and_skipped_connections_keep_their_place(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#508, #487, #579: as in any other list."""

    def connections(line: str) -> list[tuple[str, str | None, float]]:
        graph, _payload, errors = _build(tmp_path, fixtures_dir, line)
        assert errors == 0
        return sorted(
            (e["attrs"]["expr_text"], graph.nodes[v]["name"], e["confidence"])
            for _u, v, e in graph.edges(data=True)
            if e["kind"] is EdgeKind.CONNECTS
            and e["attrs"]["expr_text"]
            and v.startswith("top.sv::port:cap.")
        )

    assert connections("cap u (q[2], , cb);") == [("cb", "r", 1.0), ("q[2]", "d", 1.0)]
    assert connections("cap u (, q[2], cb);") == [("cb", "r", 1.0), ("q[2]", "c", 1.0)]
    skipped = "cap u (q[2],\n`ifdef X\n a_q,\n`endif\n cb);"
    assert connections(skipped) == [("a_q", "c", 0.6), ("cb", "c", 1.0), ("q[2]", "d", 1.0)]
    first = "cap u (\n`ifdef X\n q[1],\n`else\n q[2],\n`endif\n cb);"
    assert connections(first) == [("cb", "c", 1.0), ("q[1]", "d", 0.6), ("q[2]", "d", 1.0)]


def test_the_instance_is_seen_by_the_other_views(tmp_path: Path, fixtures_dir: Path) -> None:
    graph, _payload, _errors = _build(tmp_path, fixtures_dir, _LINE)
    findings = [f for f in run_checks(graph) if f.check in ("dead-module", "unread-signal")]
    assert not [f for f in findings if f.name in ("cap", "top.q")]


@pytest.mark.parametrize(
    ("line", "instances", "unseen"),
    [
        # A primitive of this text has no ports in the graph.
        ("two g (w[0], q[2], q[1]);", [], ["q", "w"]),
        ("two (w[0], q[2], q[1]);", [], ["q", "w"]),
        ("cell_x (strong0, weak1) g (w[0], q[2], q[1]);", [], ["q", "w"]),
        # No name: not a module, whatever it is.
        ("cell_x (w[0], q[2], q[1]);", [], ["q", "w"]),
        # Nothing in this text says that it is a primitive: a black box.
        ("cell_x g (w[0], q[2], q[1]);", ["cell_x g"], None),
        # A gate has no name of a design unit.
        ("and g (w[0], q[2], q[1]);", [], None),
    ],
)
def test_primitives_stay_primitives(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    instances: list[str],
    unseen: list[str] | None,
) -> None:
    graph, _payload, errors = _build(tmp_path, fixtures_dir, line)
    assert (_instances(graph), errors) == (instances, 0)
    top = graph.nodes["top.sv::module:top"]["attrs"]
    assert top.get("unseen_reads") == ({"": unseen} if unseen else None)


@pytest.mark.parametrize(
    "text",
    [
        "`ifdef SIM\nprimitive cell_x(y, a); output y; input a; table 0 : 0; endtable\n"
        "endprimitive\n`endif\n",
        "`ifndef SYN\nprimitive cell_x(y, a); output y; input a; table 0 : 0; endtable\n"
        "endprimitive\n`else\nmodule cell_x(input d, c);\nendmodule\n`endif\n",
    ],
    ids=["skipped", "module-too"],
)
def test_a_primitive_of_one_compile_hides_no_instance(text: str) -> None:
    source = (
        text + "module top(input [3:0] q, input c);\n  wire n;\n  cell_x u (q[2], c);\nendmodule\n"
    )
    pp = Preprocessor(base=Path("/"), macros=MacroTable(), branch_mode="both").preprocess(
        Path("/t.sv"), source
    )
    ir = SystemVerilogParser().parse(Path("t.sv"), pp.text, line_map=pp.line_map)
    assert [n.name for n in ir.nodes if n.kind is NodeKind.INSTANCE] == ["u"]


@pytest.mark.parametrize(
    "first",
    ["q[2]", "q[i]", "q[K]", "m[1][2]", "m[1][2:0]", "m[i][K]", "{q[1], a}", "{{q[1]}, a[i]}",
     "s.b[1]", "q[K+1]", "q [ 1 ]", "\\e.x [1]", "q[2] /* , */"],
)  # fmt: skip
@pytest.mark.parametrize("params", ["", "#(1) ", "#(K + 1, 3) "])
def test_the_connections_are_those_of_the_named_list(first: str, params: str) -> None:
    """Same facts, positions and overrides as where the grammar sees a module,
    in a loop with a genvar too."""

    def refs(line: str) -> list[tuple[Any, ...]]:
        source = (
            "module top(input [3:0] q, a, input i, c);\nfor (genvar g = 0; g < 2; g++) begin\n"
            f"  assign n = a;\n  {line}\nend\n  assign n = a;\n  {line.replace('[g]', '[0]')}\n"
            "endmodule\n"
        )
        ir = SystemVerilogParser().parse(Path("t.sv"), source)
        assert ir.parse_error_count == 0
        kinds = (EdgeKind.CONNECTS, EdgeKind.PARAMETERIZES, EdgeKind.INSTANTIATES)
        drop = ("port_name", "position")
        return [
            (r.edge_kind, r.src_id, r.target_name, r.line_span, r.confidence)
            + tuple((k, str(v)) for k, v in sorted(r.attrs.items()) if k not in drop)
            for r in ir.unresolved_refs
            if r.edge_kind in kinds
        ]

    listed = refs(f"cap {params}u ({first}, c, a & q[g]);")
    named = refs(f"cap {params}u (.d({first}), .c(c), .r(a & q[g]));")
    assert listed == named
    assert len(listed) == 2 * (4 + (params.count(",") + 1 if params else 0))
