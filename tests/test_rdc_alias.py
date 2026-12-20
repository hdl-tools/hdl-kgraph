"""A reset synchronizer whose output is renamed by a plain assign (#252).

``assign rst_n = s2;`` joins both names in one net whose drivers include the
assign; the stage-ownership check must not count that rename as a second
driver, while a real second source still disqualifies the net.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

#: The issue's example as a template: *decl* names the synchronizer output
#: ``rst_n`` from the stages, *reader* resets ``q`` from it.
_EXAMPLE = """
module t(input logic clk_a, clk_b, req, m, input logic [7:0] d, output logic [7:0] q);
  logic soft_q; always_ff @(posedge clk_a) soft_q <= req;
  logic s1, s2;
  always_ff @(posedge clk_b or negedge soft_q)
    if (!soft_q) begin s1 <= 0; s2 <= 0; end
    else         begin s1 <= 1; s2 <= {src}; end
  logic rst_n; {decl}
  {reader}
endmodule
"""

_ASYNC = "always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 0; else q <= d;"
_SYNC = "always_ff @(posedge clk_b) if (!rst_n) q <= 0; else q <= d;"


def _built(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    """The clock payload of *files*, checked NetworkX == SQL."""
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _launchers(payload: dict[str, Any]) -> set[str]:
    return {n.split(".")[0] for e in payload.get("rdc_crossings", []) for n in e["launchers"]}


@pytest.mark.parametrize("reader", [_ASYNC, _SYNC], ids=["async", "sync"])
def test_issue_example_is_synchronized(tmp_path: Path, reader: str) -> None:
    text = _EXAMPLE.format(src="s1", decl="assign rst_n = s2;", reader=reader)
    payload = _built(tmp_path, {"t.sv": text})
    assert payload.get("rdc_crossings", []) == []


@pytest.mark.parametrize(
    "decl",
    ["assign rst_n = s2;", "assign rst_n = s2 & m;"],
    ids=["rename", "logic"],
)
def test_one_stage_renamed_is_still_reported(tmp_path: Path, decl: str) -> None:
    # s2 loads the constant: a chain of one, no synchronizer.
    text = _EXAMPLE.format(src="1", decl=decl, reader=_ASYNC).replace("s1 <= 1; ", "")
    (entry,) = _built(tmp_path, {"t.sv": text})["rdc_crossings"]
    assert entry["why"] == "no_synchronizer"


def test_fixture_variants(tmp_path: Path, fixtures_dir: Path) -> None:
    """The issue's six variants (and a rename chain) report nothing; the
    negatives keep their crossing."""
    d = fixtures_dir / "rdc_alias"
    payload = _built(
        tmp_path,
        {n: (d / n).read_text() for n in ("rdc_alias.sv", "rdc_alias_neg.sv")},
    )
    assert _launchers(payload) == {"rn_bypass", "rn_one", "rn_port", "rn_two"}
    reasons = {n.split(".")[0]: e["why"] for e in payload["rdc_crossings"] for n in e["launchers"]}
    assert reasons["rn_one"] == reasons["rn_port"] == reasons["rn_two"] == "no_synchronizer"


def test_query_rdc_cli_reports_only_negatives(tmp_path: Path, fixtures_dir: Path) -> None:
    for n in ("rdc_alias.sv", "rdc_alias_neg.sv"):
        (tmp_path / n).write_text((fixtures_dir / "rdc_alias" / n).read_text())
    run_build(tmp_path)
    out = CliRunner().invoke(main, ["query", "rdc", "--db", str(default_db_path(tmp_path))])
    assert out.exit_code == 0, out.output
    assert "ra_" not in out.output
    assert "rn_two" in out.output
