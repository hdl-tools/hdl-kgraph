"""#212: async resets are recognised by structure first, names second, and a
process the CDC analysis must skip is reported, not hidden.

Before #212 a reset named ``rst_tck_n`` (a domain word between ``rst`` and the
polarity suffix) did not match the name rule, so in ``@(posedge clk or negedge
rst_tck_n)`` both terms became clock candidates. The process looked
multi-clock, the CDC analysis skipped it, and the payload still said
``cdc_analysis: "complete"``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.base import RESET_NAME_RE, reset_test_term
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_ISSUE_FIXTURE = """\
module x (input logic clk_a, input logic clk_b, input logic RST, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a or negedge RST) if (!RST) a_q <= 1'b0; else a_q <= d;
  always_ff @(posedge clk_b or negedge RST) if (!RST) q <= 1'b0; else q <= a_q;
endmodule
"""


def _graph(root: Path, files: dict[str, str]) -> Any:
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text)
    run_build(root)
    graph, _files, _meta = SqliteStore(default_db_path(root)).load()
    return graph


def _crossings(payload: dict[str, Any]) -> list[tuple[str, str, str]]:
    return sorted(
        (s["signal_name"], s["driver_domain"], s["reader_domain"]) for s in payload["cdc_suspects"]
    )


def _edge_targets(graph: Any, kind: EdgeKind) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for src, dst, data in graph.edges(data=True):
        if data["kind"] is kind:
            out.setdefault(graph.nodes[src]["name"], set()).add(graph.nodes[dst]["name"])
    return out


# -- the name rule (fallback) -------------------------------------------------


@pytest.mark.parametrize(
    "name", ["rst_tck_n", "rst_a_n", "rst_core_n", "rst_sys_n_i", "rst_core_ni", "reset_io_b"]
)
def test_a_domain_word_before_the_polarity_suffix_is_a_reset(name: str) -> None:
    assert RESET_NAME_RE.search(name)


@pytest.mark.parametrize(
    "name", ["rst_count", "reset_value", "rst_count_o", "reset_value_i", "clear_count", "rst_tck"]
)
def test_a_data_word_without_polarity_suffix_is_not(name: str) -> None:
    assert not RESET_NAME_RE.search(name)


# -- the if-template (structure) ----------------------------------------------


@pytest.mark.parametrize(
    "condition",
    ["!x", "~x", "x", "(!x)", "!(x)", "~ x", "x == 1'b0", "x==0", "x === '0", "1'b1 == x"],
)
def test_reset_test_forms(condition: str) -> None:
    assert reset_test_term(condition) == "x"


@pytest.mark.parametrize("condition", ["a & b", "x[0]", "cnt == 3", "(a) | (b)", "!a && b", ""])
def test_other_conditions_name_no_reset(condition: str) -> None:
    assert reset_test_term(condition) is None


# -- consequences ---------------------------------------------------------------


@pytest.mark.parametrize("reset", ["rst_tck_n", "ck_q"])
def test_the_reset_name_does_not_change_the_result(tmp_path: Path, reset: str) -> None:
    """The issue's fixture gives the same crossing, domains and reset tree
    whatever the reset is called: `rst_n` (always recognised), `rst_tck_n`
    (the #212 name), or `ck_q` (recognised by the if-template only)."""
    base = _graph(tmp_path / "base", {"x.sv": _ISSUE_FIXTURE.replace("RST", "rst_n")})
    other = _graph(tmp_path / reset, {"x.sv": _ISSUE_FIXTURE.replace("RST", reset)})
    want, got = summary.clock_summary(base), summary.clock_summary(other)

    assert _crossings(got) == _crossings(want) == [("a_q", "clk_a", "clk_b")]
    assert [d["clock"] for d in got["domains"]] == [d["clock"] for d in want["domains"]]
    assert got["cdc_analysis"] == want["cdc_analysis"] == "complete"
    assert "ambiguous_process_count" not in got

    def tree(graph: Any, name: str) -> list[tuple[Any, ...]]:
        return [
            (
                [n.replace(name, "RST") for n in g["reset_names"]],
                g["is_async"],
                len(g["process_ids"]),
            )
            for g in summary.reset_summary(graph)
        ]

    assert tree(other, reset) == tree(base, "rst_n") == [(["RST"], True, 2)]


def test_the_if_template_classifies_without_names(tmp_path: Path, fixtures_dir: Path) -> None:
    graph = _graph(tmp_path, {"r.sv": (fixtures_dir / "reset_domain_word.sv").read_text()})
    clocked = _edge_targets(graph, EdgeKind.CLOCKED_BY)
    resets = _edge_targets(graph, EdgeKind.RESETS)
    # One clock per process, no reset among them.
    assert sorted(clocked.values(), key=sorted) == [{"clk_a"}, {"clk_a"}, {"clk_b"}, {"clk_b"}]
    # `if (init_q == 1'b0)` and the `~init_q` / `else if (set_q)` chain.
    assert {frozenset(v) for v in resets.values()} == {
        frozenset({"rst_tck_n"}),
        frozenset({"init_q"}),
        frozenset({"init_q", "set_q"}),
    }
    evidence = {
        graph.nodes[dst]["name"]: data["attrs"].get("evidence")
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.RESETS
    }
    assert evidence == {"rst_tck_n": "sensitivity", "init_q": "reset_test", "set_q": "reset_test"}
    payload = summary.clock_summary(graph)
    assert _crossings(payload) == [("a_q", "clk_a", "clk_b"), ("a_q", "clk_a", "clk_b")]
    assert payload["cdc_analysis"] == "complete"


def test_a_condition_on_every_edge_term_is_not_the_template(tmp_path: Path) -> None:
    """Structure must leave a clock: when the if chain tests every edge term,
    it is not the reset template and the terms stay unclassified."""
    graph = _graph(
        tmp_path,
        {
            "w.sv": "module w (input logic a, input logic b, output logic q);\n"
            "  always @(posedge a or posedge b) if (a) q <= 1'b1; else if (b) q <= 1'b0;\n"
            "endmodule\n"
        },
    )
    assert _edge_targets(graph, EdgeKind.CLOCKED_BY) == {"always@2": {"a", "b"}}
    assert _edge_targets(graph, EdgeKind.RESETS) == {}


def test_a_two_clock_process_is_reported_as_skipped(tmp_path: Path, fixtures_dir: Path) -> None:
    root = tmp_path / "proj"
    graph = _graph(root, {"t.sv": (fixtures_dir / "two_clock_process.sv").read_text()})
    payload = summary.clock_summary(graph)
    assert payload["cdc_analysis"] == "partial"
    assert payload["ambiguous_process_count"] == 1
    assert payload["ambiguous_processes"] == [
        {"process": "two_clock_process.always@13", "clocks": ["clk_a", "clk_b"]}
    ]
    # The skipped process hides only its own crossing; the others stay.
    assert _crossings(payload) == [("a_q", "clk_a", "clk_b")]
    with SqliteStore(default_db_path(root))._connect() as conn:
        assert clock_summary_sql(conn) == payload

    db = str(default_db_path(root))
    out = CliRunner().invoke(main, ["query", "cdc", "--db", db])
    assert out.exit_code == 0, out.output
    assert "1 process(es) clocked by more than one domain were SKIPPED" in out.output
    assert "two_clock_process.always@13 (clk_a & clk_b)" in out.output
    model = GraphQuery(default_db_path(root)).mental_model()
    assert model["clocks"]["ambiguous_process_count"] == 1
    assert any("skipped 1 process(es)" in w for w in model["trust"]["warnings"])


def test_skipped_processes_are_capped_but_counted(tmp_path: Path) -> None:
    body = "\n".join(f"  always @(posedge clk_a or posedge clk_b) q{i} <= d;" for i in range(7))
    decls = ", ".join(f"output logic q{i}" for i in range(7))
    graph = _graph(
        tmp_path,
        {
            "m.sv": f"module m (input logic clk_a, input logic clk_b, input logic d, {decls});\n"
            f"{body}\nendmodule\n"
        },
    )
    payload = summary.clock_summary(graph)
    assert payload["ambiguous_process_count"] == 7
    assert len(payload["ambiguous_processes"]) == 5
