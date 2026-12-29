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


# --- qualifiers -------------------------------------------------------------------


@pytest.fixture
def qualified(tmp_path: Path, fixtures_dir: Path) -> Path:
    src = fixtures_dir / "rdc_reset_data_qualifier" / "top.sv"
    (tmp_path / "top.sv").write_text(src.read_text())
    run_build(tmp_path)
    return default_db_path(tmp_path)


def test_a_qualifier_is_named(qualified: Path) -> None:
    payload = _payload(qualified)
    rows = [
        (e["launcher"], e["reader"], e["signals"], e.get("qualifier"))
        for e in payload["rdc_data_crossings"]
    ]
    assert rows == [
        # r loads a under en_c = en_a & go: en_a, reset by rst_a_n, holds it off.
        ("top.always@5", "top.always@12", ["a"], "top.en_a"),
        # s loads a under en_b, which rst_a_n does not reset.
        ("top.always@5", "top.always@15", ["a"], None),
        # q loads a under en_a.
        ("top.always@5", "top.always@9", ["a"], "top.en_a"),
        # The enable itself crosses, and is no qualifier of itself.
        ("top.always@7", "top.always@12", ["en_c"], None),
        ("top.always@7", "top.always@9", ["en_a"], None),
    ]
    # Listed and counted, for review: the reset value is not compared.
    assert payload["rdc_data_count"] == 5
    entry = payload["rdc_data_crossings"][0]
    assert list(entry)[-1] == "qualifier"


def test_query_rdc_marks_a_qualified_path(qualified: Path) -> None:
    result = CliRunner().invoke(main, ["query", "rdc", "--db", str(qualified)])
    assert result.exit_code == 0, result.output
    assert "    top.always@5 -> top.always@9 reads a  [qualified by top.en_a]" in result.output
    assert "    top.always@5 -> top.always@15 reads a\n" in result.output


def test_no_qualifier_without_one(built: Path) -> None:
    assert all("qualifier" not in e for e in _payload(built)["rdc_data_crossings"])


_NOT_QUALIFIED = """\
module top(input clk, input clk2, input rst_a_n, input rst_c_n, input rst_b_n,
           input d, input go, output reg q, output reg p);
  wire rst_ac_n = rst_a_n & rst_c_n;
  reg a, en_a, en_2;
  // a is reset by rst_a_n and rst_c_n (through rst_ac_n).
  always @(posedge clk or negedge rst_ac_n) if (!rst_ac_n) a <= 1'b0; else a <= d;
  // en_a by rst_a_n only: rst_c_n alone leaves it on.
  always @(posedge clk or negedge rst_a_n) if (!rst_a_n) en_a <= 1'b0; else en_a <= go;
  always @(posedge clk or negedge rst_b_n) if (!rst_b_n) q <= 1'b0; else if (en_a) q <= a;
  // en_2 is reset by both, but of another clock.
  always @(posedge clk2 or negedge rst_ac_n) if (!rst_ac_n) en_2 <= 1'b0; else en_2 <= go;
  always @(posedge clk or negedge rst_b_n) if (!rst_b_n) p <= 1'b0; else if (en_2) p <= a;
endmodule
"""


def test_a_partial_or_other_clock_enable_is_no_qualifier(tmp_path: Path) -> None:
    (tmp_path / "top.sv").write_text(_NOT_QUALIFIED)
    run_build(tmp_path)
    payload = _payload(default_db_path(tmp_path))
    from_a = [e for e in payload["rdc_data_crossings"] if e["signals"] == ["a"]]
    assert len(from_a) == 2
    assert all("qualifier" not in e for e in from_a)
