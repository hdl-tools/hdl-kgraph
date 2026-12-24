"""#577: an attribute in a positional connection list is no part of a connection.

``cap u (cb, (* k *) a_q, q);`` had the expression ``(* k *) a_q``, which reads a
net ``k`` too, so the crossing was ``unknown`` at best. One with nothing behind it,
``(* k *) ,``, was a syntax error, and the crossing was not listed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.sv_normalize import blank_open_attributes, without_attributes
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LINE = "cap u (cb, (* k *) a_q, q);"


def _build(
    root: Path, fixtures_dir: Path, body: str, *defines: str
) -> tuple[list[tuple[str, float, str]], int]:
    """The crossings, on which both builders agree, and the parse errors. No
    node or edge may show the attribute."""
    text = (fixtures_dir / "connection_attribute" / "top.sv").read_text()
    assert text.count(_LINE) == 1
    (root / "top.sv").write_text(text.replace(_LINE, body))
    report = run_build(root, options=BuildOptions(defines=dict.fromkeys(defines)))
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert not [n for n, d in graph.nodes(data=True) if d["name"] in ("k", "j")]
    assert not [e for *_uv, e in graph.edges(data=True) if "(*" in str(e["attrs"])]
    rows = [(e["signal_name"], e["confidence"], e["why"]) for e in payload["cdc_suspects"]]
    return rows, report.parse_error_count


_LISTED = [("d", 1.0, "no_synchronizer")]
_SKIPPED = [("d", 0.6, "no_synchronizer")]


@pytest.mark.parametrize(
    "line",
    [
        _LINE,
        "blank u ((* k *) , cb, a_q, q);",
        "cap u (cb, a_q, (* k *) );",
        "cap u (cb, a_q, (* k *) /* c */ // c\n );",
        "blank u ((* k *) (* j *) , cb, a_q, q);",
        "blank u ((* k *) , (* j *) cb, a_q, q);",
        "blank u ((* k\n = 1 *) , cb, a_q, q);",
        "blank u (, (* k *) cb, a_q, q);",
        'cap u ((* k = 1, j = "x,)*" *) cb, (* k *) (* j *) a_q, (* j *) q);',
        "cap #() u (cb, (* k *) a_q, q);",
        "cap u [1:0] (cb, (* k *) a_q, q);",
        "cap w (cb, d, ), u (cb, (* k *) a_q, q);",
        "cap u (cb, (* k *) v[1], q);",
        "cap u (cb, (* k *) ~a_q, q);",
        "cap u (cb, (* k *) {v[1]}, q);",
        "cap u (cb,\n`ifdef X\n (* k *)\n`endif\n a_q, q);",
        "cap u (cb,\n`ifdef X\n (* k *) d,\n`else\n (* j *) a_q,\n`endif\n q);",
        # What worked before.
        "cap u ((* k *) cb, a_q, q);",
        "cap u (.c(cb), (* k *) .d(a_q), .q(q));",
        "cap u (.c(cb),\n`ifdef X\n (* k *)\n`endif\n .d(a_q), .q(q));",
        "blank u (, cb, a_q, q);",
        "cap u (cb, a_q, );",
    ],
)
def test_an_attribute_is_no_part_of_the_connection(
    tmp_path: Path, fixtures_dir: Path, line: str
) -> None:
    assert _build(tmp_path, fixtures_dir, line) == (_LISTED, 0)


@pytest.mark.parametrize(("defines", "rows"), [([], _SKIPPED), (["X"], _LISTED), (["Y"], [])])
def test_attributes_with_a_define(
    tmp_path: Path, fixtures_dir: Path, defines: list[str], rows: list[Any]
) -> None:
    """Also behind an `` `elsif `` and with a blank in one branch only. Without
    defines the crossing of the skipped branch is listed (#579), as skipped (#640)."""
    line = (
        "cap u (cb,\n`ifdef X\n (* k *) a_q,\n`elsif Y\n (* k *) ,\n"
        "`else\n (* j *) d,\n`endif\n q);"
    )
    found, errors = _build(tmp_path, fixtures_dir, line, *defines)
    assert (found, errors) == (rows, 0)


@pytest.mark.parametrize(
    ("line", "bare"),
    [
        ("cap u ((* k *) q[2], (* k *) cb);", "cap u (q[2], cb);"),
        ("cap u (cb, (* k *) , (* j *) , a & b, (* k *) );", "cap u (cb, , , a & b, );"),
        ("cap u ((* k *) );", "cap u ( );"),
        ("cap #(2) u [1:0] ((* k *) {q[2]}, i ? a : b);", "cap #(2) u [1:0] ({q[2]}, i ? a : b);"),
        ("cap u (cb, (* k *) ~~a);", "cap u (cb, ~~a);"),
        ("cap u (.c(cb), (* k *) .d, (* j *) .*);", "cap u (.c(cb), .d, .*);"),
    ],
)
def test_the_facts_are_those_of_the_list_without_attributes(line: str, bare: str) -> None:
    """In a generate loop that declares a net of the attribute's name too."""

    def facts(text: str) -> list[Any]:
        source = (
            "module top(input [3:0] q, a, b, input i, cb, d);\n"
            f"for (genvar g = 0; g < 2; g++) begin\n  wire k;\n  {text}\nend\nendmodule\n"
        )
        ir = SystemVerilogParser().parse(Path("t.sv"), source)
        return [
            [(n.id, n.attrs) for n in ir.nodes],
            [
                (r.edge_kind, r.src_id, r.target_name, r.line_span, r.confidence, r.attrs)
                for r in ir.unresolved_refs
                if r.edge_kind in (EdgeKind.CONNECTS, EdgeKind.INSTANTIATES, EdgeKind.PARAMETERIZES)
            ],
            ir.parse_error_count,
        ]

    assert facts(line) == facts(bare)


@pytest.mark.parametrize(
    ("text", "blanked"),
    [
        ("(a, (* k *) , b)", "(a,         , b)"),
        ("(a, (* k *) (* j\n *) )", "(a,             \n    )"),
        ('(a, (* k = "*)" *) , b)', "(a,                , b)"),
        ("(a, (* k *) /* (* j *) , */ , b)", "(a,         /* (* j *) , */ , b)"),
        # Something stands behind it, or it is no attribute.
        ("(a, (* k *) b)", None),
        ("((* k *) input a, (* j *) input b)", None),
        ("f (* k *) (a), b)", None),
        ("always @(*) , ", None),
        ("always @((*)) , ", None),
        ('("(* k *) ", // (* k *) ,\n b)', None),
        ("(* k *) case (a)", None),
        ("(a, (* k", None),
        ("(a, (* k *)", None),
    ],
)
def test_blank_open_attributes(text: str, blanked: str | None) -> None:
    assert blank_open_attributes(text) == (text if blanked is None else blanked)


def test_without_attributes() -> None:
    text = 'cap u (a, (* k = "*)",\n j *) b, @(*) c)'
    assert without_attributes(text).split() == ["cap", "u", "(a,", "b,", "@(*)", "c)"]
    assert [len(line) for line in without_attributes(text).split("\n")] == [
        len(line) for line in text.split("\n")
    ]


def test_columns_behind_a_blanked_attribute(tmp_path: Path) -> None:
    """#435: ids use the source column."""
    lines = "module m; cap a (c, (* k *) , d); cap a (c, (* k *) , e); cap a (c, , f); endmodule\n"
    ir = SystemVerilogParser().parse(Path("t.sv"), lines)
    bare = SystemVerilogParser().parse(Path("t.sv"), lines.replace("(* k *)", "       "))
    assert [n.id for n in ir.nodes] == [n.id for n in bare.nodes]
    assert json.dumps([n.id for n in ir.nodes]).count(f":{lines.rindex('a (') + 1}") == 1
