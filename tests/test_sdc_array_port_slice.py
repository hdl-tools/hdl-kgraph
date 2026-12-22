"""Per-element slicing of SV instance-array port connections (#369).

When an instance array's port connects to an actual whose width equals
element_count * formal_width (IEEE 1800 §23.3.3.5), each element binds to its
own slice (a directed ``select: "static"`` link rather than a shared net alias),
so per-element register objects like ``{u_arr[1]/q_reg}`` and ``-through`` pin
objects on sliced ports are decided. Equal-width broadcast connections stay
shared aliases (undecided for per-element net/pin/register objects).

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_array_port_slice"
_ALL_A = sorted(["psync", "sync", "sync2"])
_ALL_B = sorted(["ssync", "sync"])


def _built(
    root: Path, fixtures_dir: Path, hdl: str, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / hdl, root / hdl)
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "set_false_path" in w]


def _ends(entries: list[dict[str, Any]]) -> list[str]:
    out = []
    for e in entries:
        module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
        out.append("@".join([module, *e.get("instances", ())]))
    return sorted(out)


def _listed(payload: dict[str, Any]) -> list[str]:
    return _ends([e for e in payload["cdc_suspects"] if not e.get("declared_safe")])


def _waived(payload: dict[str, Any]) -> list[str]:
    return _ends(list(payload.get("cdc_suppressed", ())))


def _undecided(lines: str = "3", count: int = 1) -> str:
    return (
        f"c.sdc: {count} set_false_path command(s) the graph cannot match to a crossing "
        f"(line {lines}): "
        "a -from or -to net is one of several nets its register process drives, a -through "
        "net or instance is on only some of the combinational paths into the crossing net, or "
        "an instance object stands for flops it cannot tell from those of other instances, so "
        "the crossings they may waive stay listed"
    )


@pytest.mark.parametrize(
    ("line", "waived", "listed_override", "said"),
    [
        # #369 Case A: 2x 1-bit per-element register object (fails on main).
        (
            "set_false_path -to [get_cells {u_arr[1]/q_reg}]\n",
            ["sync@top.u_arr[1]"],
            ["sync@top.u_arr[0]"],
            [],
        ),
        # #369 Case A: register pin D on one element.
        (
            "set_false_path -to [get_pins {u_arr[1]/q_reg/D}]\n",
            ["sync@top.u_arr[1]"],
            ["sync@top.u_arr[0]"],
            [],
        ),
        # #369 Case A: 2x 2-bit multi-bit formal per-element slicing.
        (
            "set_false_path -to [get_cells {u_arr2[1]/q_reg}]\n",
            ["sync2@top.u_arr2[1]"],
            ["sync2@top.u_arr2[0]"],
            [],
        ),
        # #369 Case A: parameter-sized array and bus (N = 2).
        (
            "set_false_path -to [get_cells {u_parr[1]/q_reg}]\n",
            ["psync@top.u_parr[1]"],
            ["psync@top.u_parr[0]"],
            [],
        ),
        # Boundaries (unchanged): instance object, wildcard register, -from unused launch.
        (
            "set_false_path -to [get_cells {u_arr[1]}]\n",
            ["sync@top.u_arr[1]"],
            ["sync@top.u_arr[0]"],
            [],
        ),
        (
            "set_false_path -to [get_cells {u_arr[*]/q_reg}]\n",
            ["sync"],
            [],
            [],
        ),
        (
            "set_false_path -from [get_cells {u_arr[1]/q_reg}]\n",
            [],
            ["sync@top.u_arr[0]@top.u_arr[1]"],
            [],
        ),
    ],
    ids=[
        "case-a-register",
        "case-a-register-pin",
        "case-a-multibit-formal",
        "case-a-param-array",
        "case-a-instance-object",
        "case-a-wildcard-register",
        "case-a-from-unused",
    ],
)
def test_array_port_slice_case_a(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    waived: list[str],
    listed_override: list[str],
    said: list[str],
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "case_a.sv", line)
    assert _waived(payload) == sorted(waived)
    replaced = {e.split("@")[0] for e in [*waived, *listed_override]}
    expected_listed = sorted([*(m for m in _ALL_A if m not in replaced), *listed_override])
    assert _listed(payload) == expected_listed
    assert warnings == said


@pytest.mark.parametrize(
    ("line", "waived", "listed_override", "said"),
    [
        # #369 Case B: 1-bit broadcast d, 2-bit per-element q (fails on main).
        (
            "set_false_path -to [get_cells {u_arr[1]/q_reg}]\n",
            ["sync@top.u_arr[1]"],
            ["sync@top.u_arr[0]"],
            [],
        ),
        # #369 boundary: equal-width 1-bit output broadcast stays shared/undecided.
        (
            "set_false_path -to [get_cells {u_shared[1]/q_reg}]\n",
            [],
            ["ssync@top.u_shared[0]@top.u_shared[1]"],
            [_undecided()],
        ),
    ],
    ids=["case-b-register", "case-b-shared-output-undecided"],
)
def test_array_port_slice_case_b(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    waived: list[str],
    listed_override: list[str],
    said: list[str],
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "case_b.sv", line)
    assert _waived(payload) == sorted(waived)
    replaced = {e.split("@")[0] for e in [*waived, *listed_override]}
    expected_listed = sorted([*(m for m in _ALL_B if m not in replaced), *listed_override])
    assert _listed(payload) == expected_listed
    assert warnings == said


def test_array_port_slice_from_and_through(tmp_path: Path) -> None:
    """Sliced array ports also decide -from and -through on one element of an
    array, waiving element 1 while keeping element 0 listed."""
    (tmp_path / "m.sv").write_text(
        "module pipe(input logic clk_a, input logic clk_b, input logic d, output logic q);\n"
        "  logic mid;\n"
        "  always_ff @(posedge clk_a) mid <= d;\n"
        "  always_ff @(posedge clk_b) q <= mid;\n"
        "endmodule\n"
        "module top(\n"
        "    input logic clk_a, input logic clk_b, input logic [1:0] d,\n"
        "    output logic [1:0] qb);\n"
        "  pipe u_pipe [1:0] (.clk_a(clk_a), .clk_b(clk_b), .d(d), .q(qb));\n"
        "endmodule\n"
    )
    for line in (
        "set_false_path -from [get_cells {u_pipe[1]/mid_reg}]\n",
        "set_false_path -through [get_pins {u_pipe[1]/mid_reg/Q}]\n",
        "set_false_path -to [get_cells {u_pipe[1]/q_reg}]\n",
    ):
        (tmp_path / "c.sdc").write_text(
            "create_clock -name ca -period 10 [get_ports clk_a]\n"
            "create_clock -name cb -period 7 [get_ports clk_b]\n" + line
        )
        report = run_build(tmp_path, options=BuildOptions())
        db = default_db_path(tmp_path)
        graph, _f, _m = SqliteStore(db).load()
        payload = summary.clock_summary(graph)
        with SqliteStore(db)._connect() as conn:
            assert clock_summary_sql(conn) == payload
        assert [w for w in report.warnings if "set_false_path" in w] == []
        assert _waived(payload) == ["pipe@top.u_pipe[1]"]
        assert _listed(payload) == ["pipe@top.u_pipe[0]"]


def test_array_port_slice_unpacked(tmp_path: Path) -> None:
    """Unpacked array actual (``logic qb [1:0]``) slices per element just like
    a packed vector."""
    (tmp_path / "u.sv").write_text(
        "module sync(input logic clk, input logic d, output logic q);\n"
        "  always_ff @(posedge clk) q <= d;\n"
        "endmodule\n"
        "module top(\n"
        "    input logic clk_a, input logic clk_b, input logic d,\n"
        "    output logic q_out);\n"
        "  logic a1;\n"
        "  logic qb [1:0];\n"
        "  always_ff @(posedge clk_a) a1 <= d;\n"
        "  sync u_arr [1:0] (.clk(clk_b), .d(a1), .q(qb));\n"
        "  assign q_out = qb[0] ^ qb[1];\n"
        "endmodule\n"
    )
    (tmp_path / "c.sdc").write_text(
        "create_clock -name ca -period 10 [get_ports clk_a]\n"
        "create_clock -name cb -period 7 [get_ports clk_b]\n"
        "set_false_path -to [get_cells {u_arr[1]/q_reg}]\n"
    )
    report = run_build(tmp_path, options=BuildOptions())
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert [w for w in report.warnings if "set_false_path" in w] == []
    assert _waived(payload) == ["sync@top.u_arr[1]"]
    assert _listed(payload) == ["sync@top.u_arr[0]"]


def test_sv_type_width_and_array_count() -> None:
    """Unit coverage for :func:`sv_type_width` and :func:`array_element_count`."""
    from hdl_kgraph.graph.const_expr import array_element_count, sv_type_width

    assert array_element_count(None) is None
    assert array_element_count([]) is None
    assert array_element_count([(0, 1), None]) is None
    assert array_element_count([(0, 1), (0, 2)]) == 6

    env = {"W": 4, "N": 2}
    assert sv_type_width(None) == 1
    assert sv_type_width("input logic") == 1
    assert sv_type_width("output logic [1:0]") == 2
    assert sv_type_width("logic [W-1:0]", env) == 4
    assert sv_type_width("logic [W-1:0]", env, "[N-1:0]") == 8
    assert sv_type_width("wire signed [3:0]") == 4
    assert sv_type_width("byte") == 8
    assert sv_type_width("shortint") == 16
    assert sv_type_width("int") == 32
    assert sv_type_width("longint") == 64
    assert sv_type_width("my_pkg::bus_t") is None
    assert sv_type_width("foo bar") is None
    assert sv_type_width("logic [UNKNOWN-1:0]", env) is None
