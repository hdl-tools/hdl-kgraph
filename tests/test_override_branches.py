"""#539: named parameter overrides in `` `ifdef `` branches.

Without defines the override of a skipped branch had confidence 1.0, like that of the
selected one, and the last of the two gave the parameter its value. It has 0.6 now, as
a port connection by name and an override by position have.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.lint import run_checks
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LIST = "`ifdef WIDE\n    .W(4),\n`else\n    .W(1),\n`endif\n    .V(2)\n"
_SWAPPED = "`ifndef WIDE\n    .W(1),\n`else\n    .W(4),\n`endif\n    .V(2)\n"
_ONLY = "`ifdef WIDE\n    .W(4),\n`endif\n    .V(2)\n"
_ELSIF = "`ifdef A\n .W(2),\n`elsif WIDE\n .W(4),\n`else\n .W(1),\n`endif\n .V(2)\n"
_NESTED = "`ifndef A\n `ifdef WIDE\n .W(4),\n `else\n .W(1),\n `endif\n`endif\n .V(2)\n"


def _source(fixtures_dir: Path, overrides: str = _LIST) -> str:
    text = (fixtures_dir / "override_branches" / "top.sv").read_text()
    assert text.count(_LIST) == 1
    return text.replace(_LIST, overrides)


def _load(root: Path) -> Any:
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    with store._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)
    return graph


def _build(root: Path, text: str, *defines: str) -> Any:
    (root / "top.sv").write_text(text)
    report = run_build(root, options=BuildOptions(defines=dict.fromkeys(defines)))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    return _load(root)


def _values(graph: Any, name: str = "W") -> list[tuple[str, float]]:
    """The overrides of the parameter *name*, each with its confidence."""
    return sorted(
        (d["attrs"]["value_text"], d["confidence"])
        for _u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.PARAMETERIZES and graph.nodes[v]["name"] == name
    )


def _split(graph: Any) -> bool:
    """Whether each element of the array reads one bit of ``a_q`` (``W`` is 1), and
    not the whole of it."""
    reads = [
        d["attrs"]
        for _u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.READS
        and graph.nodes[v]["name"] == "a_q"
        and d["attrs"].get("derived") == "connects"
    ]
    assert reads
    return all(attrs.get("select") == "static" for attrs in reads)


@pytest.mark.parametrize("overrides", [_LIST, _SWAPPED, _ELSIF, _NESTED])
def test_the_selected_override_counts(tmp_path: Path, fixtures_dir: Path, overrides: str) -> None:
    graph = _build(tmp_path, _source(fixtures_dir, overrides))
    values = _values(graph)
    assert ("1", 1.0) in values and ("4", 0.6) in values
    assert [confidence for _value, confidence in values].count(1.0) == 1
    assert _values(graph, "V") == [("2", 1.0)]
    assert _split(graph)


@pytest.mark.parametrize("overrides", [_LIST, _SWAPPED, _ELSIF, _NESTED])
def test_a_define_selects_the_other(tmp_path: Path, fixtures_dir: Path, overrides: str) -> None:
    graph = _build(tmp_path, _source(fixtures_dir, overrides), "WIDE")
    assert _values(graph) == [("4", 1.0)]
    assert not _split(graph)


def test_an_override_of_a_skipped_branch_alone(tmp_path: Path, fixtures_dir: Path) -> None:
    """A compile without defines has the default, which is 1."""
    graph = _build(tmp_path, _source(fixtures_dir, _ONLY))
    assert _values(graph) == [("4", 0.6)]
    assert _split(graph)


def test_by_position_a_skipped_override_gives_no_value(tmp_path: Path, fixtures_dir: Path) -> None:
    graph = _build(tmp_path, _source(fixtures_dir, "`ifdef WIDE\n    4\n`endif\n"))
    assert _values(graph) == [("4", 0.6)]
    assert _split(graph)


def test_a_parameter_of_the_same_branch_keeps_its_override(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """No other compile has the parameter, so the override is what it has."""
    text = _source(fixtures_dir, "`ifdef WIDE\n    .W(4),\n`endif\n    .V(2)\n")
    head = "parameter W = 1, parameter V = 0"
    assert text.count(head) == 1
    text = text.replace(head, "\n`ifdef WIDE\n  parameter W = 1,\n`endif\n  parameter V = 0")
    graph = _build(tmp_path, text)
    assert _values(graph) == [("4", 0.6)]
    assert not _split(graph)


def test_an_instance_in_the_branch(tmp_path: Path, fixtures_dir: Path) -> None:
    """All of it is of the skipped branch, and its overrides are its own."""
    text = _source(fixtures_dir, "    .W(4),\n    .V(2)\n")
    start, end = text.index("  leaf #("), text.rindex("endmodule")
    graph = _build(tmp_path, f"{text[:start]}`ifdef WIDE\n{text[start:end]}`endif\n{text[end:]}")
    assert _values(graph) == [("4", 0.6)]
    assert not _split(graph)


def test_the_instance_holds_the_branches_of_its_overrides(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    graph = _build(tmp_path, _source(fixtures_dir))
    (attrs,) = [d["attrs"] for _n, d in graph.nodes(data=True) if d["kind"] is NodeKind.INSTANCE]
    wide, narrow, other = attrs["param_overrides"]
    assert (wide[:2], narrow[:2], other) == (["W", "4"], ["W", "1"], ["V", "2"])
    assert len(wide) == len(narrow) == 3 and wide[2] != narrow[2]


def test_redundant_override_has_the_confidence_of_the_override(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    def found(overrides: str) -> list[float]:
        graph = _build(tmp_path, _source(fixtures_dir, overrides))
        return [f.confidence for f in run_checks(graph, ["redundant-override"])]

    assert found(_LIST) == [1.0]  # `.W(1)` of the selected branch
    assert found("`ifdef WIDE\n    .W(1),\n`endif\n    .V(2)\n") == [0.6]


_PICK = """\
module pick #(parameter W = 1, K = 2, V = 3)(input logic c, input logic [7:0] d, output logic q);
  logic s;
  always_ff @(posedge c) begin s <= d[K]; q <= s; end
endmodule
module top(input logic ca, cb, input logic [7:0] d, output logic [1:0] q);
  logic [7:0] a;
  always_ff @(posedge ca) a <= d;
%s
endmodule
"""


def _kinds(root: Path, *overrides: str, define: str = "") -> set[str]:
    """The synchronizer kinds of the crossings of ``a``, of which an instance per item of
    *overrides* reads the bit ``K``."""
    instances = (
        f"  pick #(\n{text}\n  ) u{n} (.c(cb), .d(a), .q(q[{n}]));"
        for n, text in enumerate(overrides)
    )
    graph = _build(root, _PICK % "\n".join(instances), *([define] if define else []))
    suspects = summary.clock_summary(graph)["cdc_suspects"]
    assert suspects
    return {str((row["synchronizer"] or {}).get("kind")) for row in suspects}


def _branches(selected: str, skipped: str = "") -> str:
    return f"`ifndef X\n{selected}\n`else\n{skipped}\n`endif"


_ONE_BIT = {
    "no_branch": ".K(6), .V(4)",
    "another_in_both": ".K(6),\n" + _branches(".V(4)", ".V(5)"),
    "another_in_one": ".K(6),\n" + _branches("", ".V(5),") + "\n.W(1)",
    "another_in_one_and_the_default": _branches("", ".V(5),") + "\n.W(1)",
    "in_both": _branches(".K(6)", ".K(1)"),
    "in_one": _branches("", ".K(1),") + "\n.V(4)",
    "the_same_in_both": _branches(".K(6)", ".K(6)"),
}


@pytest.mark.parametrize("override", _ONE_BIT.values(), ids=_ONE_BIT)
def test_one_bit_by_a_parameter_is_synchronized(tmp_path: Path, override: str) -> None:
    """Each compile reads one bit of ``a``, by the value that it gives ``K``."""
    assert _kinds(tmp_path, override) == {"n_flop"}
    assert _kinds(tmp_path, override, define="X") == {"n_flop"}


@pytest.mark.parametrize("override", _ONE_BIT.values(), ids=_ONE_BIT)
def test_two_bits_by_a_parameter_stay_a_bus(tmp_path: Path, override: str) -> None:
    """The other instance reads another bit in the compile without defines."""
    assert _kinds(tmp_path, override, ".K(0)") == {"multi_bit_n_flop"}
    assert _kinds(tmp_path, override, _branches(".K(0)", ".K(6)")) == {"multi_bit_n_flop"}


def test_a_variable_override_of_the_selected_branch_is_not_known(tmp_path: Path) -> None:
    text = _branches(".K(J)", ".K(6)")
    source = _PICK.replace("module top(", "module top #(parameter J = 6)(")
    graph = _build(tmp_path, source % f"  pick #(\n{text}\n) u (.c(cb), .d(a), .q(q[0]));")
    (row,) = summary.clock_summary(graph)["cdc_suspects"]
    assert row["synchronizer"]["kind"] == "multi_bit_n_flop"


def _dump(root: Path) -> tuple[list[str], list[str]]:
    graph = _load(root)
    nodes = sorted(
        json.dumps([n, d["name"], d["attrs"]], sort_keys=True, default=str)
        for n, d in graph.nodes(data=True)
    )
    edges = sorted(
        json.dumps([u, v, str(d["kind"]), d["confidence"], d["attrs"]], sort_keys=True, default=str)
        for u, v, d in graph.edges(data=True)
    )
    return nodes, edges


@pytest.mark.parametrize("bounded", [True, False])
@pytest.mark.parametrize("split", [False, True])
def test_update_is_a_build_when_the_override_moves(
    tmp_path: Path, fixtures_dir: Path, bounded: bool, split: bool
) -> None:
    """Also for the instance array in a file of its own, whose width comes from the
    override in the file that changes (*split*)."""
    root = tmp_path / "p"
    root.mkdir()
    if split:
        text = _source(fixtures_dir, "    .W(K),\n    .V(2)\n")
        text = text.replace("module top(", "module top #(parameter K = 1)(")
        (root / "low.sv").write_text(text)
        head = "module chip(input logic ca, cb, input logic [3:0] x, output logic [3:0] y);\n"
        tail = "  top #(\n@) t (.*);\nendmodule\n"
        texts = [
            head
            + tail.replace("@", o.replace(".W(", ".K(").replace(",\n", "\n").split("    .V")[0])
            for o in (_LIST, _SWAPPED, _ONLY, "    .W(4),\n    .V(2)\n", _LIST)
        ]
    else:
        plain = "    .W(4),\n    .V(2)\n"
        texts = [_source(fixtures_dir, o) for o in (_LIST, plain, _ONLY, _SWAPPED, _LIST)]
    (root / "top.sv").write_text(texts[0])
    run_build(root)
    for text in texts[1:]:
        (root / "top.sv").write_text(text)
        report = run_update(root, options=BuildOptions(bounded_link=bounded))
        assert report.build is not None and report.build.incremental_link
        assert report.build.bounded_link == bounded
        fresh = tmp_path / "fresh"
        shutil.copytree(root, fresh, ignore=shutil.ignore_patterns(".hdl-kgraph"))
        run_build(fresh)
        assert _dump(root) == _dump(fresh)
        shutil.rmtree(fresh)
