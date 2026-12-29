"""#823: data paths between flops of one clock under different asynchronous
resets.

``query rdc`` listed only resets launched in one clock that reset flops of
another, and said ``no reset-domain crossings found`` for::

    always @(posedge clk or negedge rst_a_n) if (!rst_a_n) a <= 1'b0; else a <= d;
    always @(posedge clk or negedge rst_b_n) if (!rst_b_n) q <= 1'b0; else q <= a;

While ``rst_a_n`` asserts alone, ``a`` changes asynchronously to ``clk`` and
``q`` can go metastable.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql


@pytest.fixture
def built(tmp_path: Path, fixtures_dir: Path) -> Path:
    src = fixtures_dir / "rdc_reset_data" / "top.sv"
    (tmp_path / "top.sv").write_text(src.read_text())
    run_build(tmp_path)
    return default_db_path(tmp_path)


def _payload(db: Path) -> dict[str, Any]:
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph)
    with sqlite3.connect(db) as conn:
        assert clock_summary_sql(conn) == oracle  # NetworkX == SQL
    return oracle


def test_data_paths_between_reset_domains_are_listed(built: Path) -> None:
    payload = _payload(built)
    pairs = [
        (
            e["launcher"],
            e["reader"],
            e["signals"],
            e["source_resets"],
            e["reader_resets"],
            e.get("via"),
        )
        for e in payload["rdc_data_crossings"]
    ]
    assert pairs == [
        # b under rst_i_n, which asserts alone (por_n), read under rst_a_n.
        ("top.always@19", "top.always@20", ["b"], ["top.rst_i_n"], ["top.rst_a_n"], None),
        # Through the inverter an = ~a.
        (
            "top.always@7",
            "top.always@11",
            ["an"],
            ["top.rst_a_n"],
            ["top.rst_b_n"],
            "top.assign@10",
        ),
        # The issue's case: a under rst_a_n, q under rst_b_n.
        ("top.always@7", "top.always@8", ["a"], ["top.rst_a_n"], ["top.rst_b_n"], None),
    ]
    # Not listed: qs (the same reset), qi (rst_i_n = rst_a_n & por_n), qr (a
    # reset synchronized from rst_a_n), q2 (another clock: a CDC crossing).
    assert payload["rdc_data_count"] == 3
    assert {e["clock"] for e in payload["rdc_data_crossings"]} == {"clk"}
    assert "rdc_count" not in payload  # no reset crosses a clock domain here


def test_query_rdc_lists_them(built: Path) -> None:
    result = CliRunner().invoke(main, ["query", "rdc", "--db", str(built)])
    assert result.exit_code == 0, result.output
    assert result.output == (
        "3 data path(s) between flops of one clock under different asynchronous resets\n"
        "RESET_DATA(top.rst_i_n -> top.rst_a_n)  clk\n"
        "    top.always@19 -> top.always@20 reads b\n"
        "RESET_DATA(top.rst_a_n -> top.rst_b_n)  clk\n"
        "    top.always@7 -> top.always@11 reads an via top.assign@10\n"
        "RESET_DATA(top.rst_a_n -> top.rst_b_n)  clk\n"
        "    top.always@7 -> top.always@8 reads a\n"
    )


def test_one_reset_domain_adds_no_keys(tmp_path: Path) -> None:
    (tmp_path / "top.sv").write_text(
        "module top(input clk, input rst_n, input d, output reg q);\n"
        "  reg a;\n"
        "  always @(posedge clk or negedge rst_n) if (!rst_n) a <= 1'b0; else a <= d;\n"
        "  always @(posedge clk or negedge rst_n) if (!rst_n) q <= 1'b0; else q <= a;\n"
        "endmodule\n"
    )
    run_build(tmp_path)
    payload = _payload(default_db_path(tmp_path))
    assert not [k for k in payload if k.startswith("rdc_data")]
    result = CliRunner().invoke(main, ["query", "rdc", "--db", str(default_db_path(tmp_path))])
    assert result.output == "no reset-domain crossings found\n"


def test_instances_with_the_resets_swapped_are_two_entries(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """multi_instance_reset.sv: reset_leaf under (por, soft) in u_fwd and
    (soft, por) in u_rev. Each instance has a crossing, in opposite directions."""
    (tmp_path / "top.sv").write_text((fixtures_dir / "multi_instance_reset.sv").read_text())
    run_build(tmp_path)
    entries = _payload(default_db_path(tmp_path))["rdc_data_crossings"]
    assert [
        (e["source_resets"], e["reader_resets"], e["instances"], e["instance_count"])
        for e in entries
    ] == [
        (
            ["reset_top.por_rst_n"],
            ["reset_top.soft_rst_n"],
            ["reset_top.u_fwd -> reset_top.u_fwd"],
            1,
        ),
        (
            ["reset_top.soft_rst_n"],
            ["reset_top.por_rst_n"],
            ["reset_top.u_rev -> reset_top.u_rev"],
            1,
        ),
    ]
    assert {(e["launcher"], e["reader"]) for e in entries} == {
        ("reset_leaf.always@15", "reset_leaf.always@19")
    }
