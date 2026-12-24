"""Drivers and readers through gate primitives, task outputs and subroutine
bodies (#239).

A gate or switch primitive is a combinational PROCESS of its own; a call to a
task or function the module declares drives its output/inout actuals and
reads its input/inout actuals; and what the callee's body reads (or writes) of
the module's own signals is read (or written) by the calling process. The
fixtures live in ``fixtures/gate_task/`` so the shared corpus keeps its CDC
list.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.query import GraphQuery

SNIPPETS = ["gt_gen", "gt_bit", "gt_task", "gt_func"]


def _irs(fixtures_dir: Path, *names: str):  # type: ignore[no-untyped-def]
    parser = SystemVerilogParser()
    return [
        parser.parse(Path(name), (fixtures_dir / "gate_task" / name).read_text()) for name in names
    ]


def _graph(fixtures_dir: Path, *names: str):  # type: ignore[no-untyped-def]
    return build_graph(_irs(fixtures_dir, *names))


def _rows(fixtures_dir: Path, *names: str) -> list[tuple[str, str, str, str, str]]:
    """``(signal, driver, reader, driver domain, reader domain)`` per suspect."""
    return [
        (
            s.signal_id.rsplit("::", 1)[-1],
            s.driver_id.rsplit("::", 1)[-1],
            s.reader_id.rsplit("::", 1)[-1],
            s.driver_domain,
            s.reader_domain,
        )
        for s in clocks.cdc_suspects(_graph(fixtures_dir, *names))
    ]


def _procs(fixtures_dir: Path, name: str) -> dict[str, dict[str, Any]]:
    """PROCESS attrs by ``module.name``."""
    (ir,) = _irs(fixtures_dir, name)
    return {n.qualified_name: n.attrs for n in ir.nodes if n.kind is NodeKind.PROCESS}


def _refs(fixtures_dir: Path, name: str, proc: str) -> set[tuple[str, str]]:
    """``(edge kind, target name)`` of the DRIVES/READS refs of one process."""
    (ir,) = _irs(fixtures_dir, name)
    (node,) = [n for n in ir.nodes if n.qualified_name == proc]
    return {
        (r.edge_kind.value, r.target_name)
        for r in ir.unresolved_refs
        if r.src_id == node.id and r.edge_kind in (EdgeKind.DRIVES, EdgeKind.READS)
    }


# -- the issue's snippets -------------------------------------------------------


@pytest.mark.parametrize("module", SNIPPETS)
def test_each_snippet_reports_x_from_clk_a_to_clk_b(fixtures_dir: Path, module: str) -> None:
    rows = [r for r in _rows(fixtures_dir, "gate_task.sv") if r[0].startswith(f"signal:{module}.")]
    assert [(r[0], r[3], r[4]) for r in rows] == [(f"signal:{module}.x", "clk_a", "clk_b")]
    # Launched by the clk_a register, read by the clk_b one.
    assert rows[0][1] == f"process:{module}.always@{_line(fixtures_dir, module, 'a <= d')}"


def _line(fixtures_dir: Path, module: str, text: str) -> int:
    lines = (fixtures_dir / "gate_task" / "gate_task.sv").read_text().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f"module {module}("))
    return next(i for i in range(start, len(lines)) if text in lines[i]) + 1


def test_the_snippets_fed_from_the_same_domain_report_nothing(fixtures_dir: Path) -> None:
    assert _rows(fixtures_dir, "gate_task_neg.sv") == []


def test_driver_and_reader_queries_see_the_gate_and_the_process(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    (tmp_path / "gate_task.sv").write_text(
        (fixtures_dir / "gate_task" / "gate_task.sv").read_text()
    )
    run_build(tmp_path)
    q = GraphQuery(default_db_path(tmp_path))
    want = {
        "gt_gen": "gt_gen.and@8",
        "gt_bit": "gt_bit.and@16",
        "gt_task": "gt_task.always@25",
        "gt_func": "gt_func.always@34",
    }
    for module, site in want.items():
        drivers = q.find_signal_drivers("x", module, False, 50, 0)
        assert [i["site"] for i in drivers["items"]] == [site], module
        readers = q.find_signal_drivers("a", module, True, 50, 0)
        assert site in [i["site"] for i in readers["items"]], module
    # The CLI reads the same edges.
    result = CliRunner().invoke(
        main,
        [
            "tools",
            "find-signal-drivers",
            "a",
            "--readers",
            "--module",
            "gt_func",
            "--db",
            str(default_db_path(tmp_path)),
        ],
    )
    assert result.exit_code == 0, result.output
    sites = [i["site"] for i in json.loads(result.output)["items"]]
    assert "gt_func.always@34" in sites


# -- gate primitives --------------------------------------------------------------


def test_a_gate_is_a_process_with_assignment_facts(fixtures_dir: Path) -> None:
    procs = _procs(fixtures_dir, "gate_task.sv")
    gen = procs["gt_gen.and@8"]
    assert (gen["style"], gen["gate"], gen["instance"]) == ("gate", "and", "u")
    assert gen["assigns"] == [["x", "logic", ["a", "m"], []]]  # the genvar is a constant
    assert "gate_terms" not in gen  # a bit-select is not a bare-name gate
    bit = procs["gt_bit.and@16"]
    assert bit["assigns"] == [["x", "logic", ["a", "m"], []]]
    assert bit["gate_terms"] == [["x", ["a", "m"]]]  # the #216 fact of `assign x = a & m`
    assert _refs(fixtures_dir, "gate_task.sv", "gt_gen.and@8") == {
        ("drives", "x"),
        ("reads", "a"),
        ("reads", "m"),
    }


def test_not_and_buf_drive_every_terminal_but_the_last(fixtures_dir: Path) -> None:
    procs = _procs(fixtures_dir, "gate_task_more.sv")
    assert procs["gt_multi.not@11"]["assigns"] == [
        ["x1", "invert", ["a"], []],
        ["x2", "invert", ["a"], []],
    ]
    assert procs["gt_multi.bufif1@12"]["assigns"] == [["y", "logic", ["b", "en_a"], []]]
    rows = _rows(fixtures_dir, "gate_task_more.sv")
    multi = sorted((r[0], r[3], r[4]) for r in rows if r[0].startswith("signal:gt_multi."))
    assert multi == [
        ("signal:gt_multi.x1", "clk_a", "clk_b"),
        ("signal:gt_multi.x2", "clk_a", "clk_b"),
        ("signal:gt_multi.y", "clk_a", "clk_b"),  # through the enable
    ]


def test_switches_buffers_and_pull_gates(tmp_path: Path) -> None:
    src = tmp_path / "sw.sv"
    src.write_text(
        "module sw(input logic a, en, n, p, output wire o, y, z, pu);\n"
        "  wire s, t;\n"
        "  tran t1(s, t);\n"
        "  cmos c1(o, a, n, p);\n"
        "  buf b1(y, z, a);\n"
        "  pullup (pu);\n"
        "endmodule\n"
    )
    (ir,) = [SystemVerilogParser().parse(Path("sw.sv"), src.read_text())]
    procs = {n.name: n.attrs for n in ir.nodes if n.kind is NodeKind.PROCESS}
    assert sorted(procs) == ["buf@5", "cmos@4", "tran@3"]  # no pull gate
    assert procs["tran@3"]["assigns"] == [["s", "copy", ["t"], []], ["t", "copy", ["s"], []]]
    assert procs["cmos@4"]["assigns"] == [["o", "logic", ["a", "n", "p"], []]]
    assert procs["buf@5"]["assigns"] == [["y", "copy", ["a"], []], ["z", "copy", ["a"], []]]
    assert procs["buf@5"]["net_aliases"] == [["y", "a"], ["z", "a"]]


# -- subroutine calls ---------------------------------------------------------------


def test_task_outputs_are_driven_and_inputs_read(fixtures_dir: Path) -> None:
    assert _refs(fixtures_dir, "gate_task.sv", "gt_task.always@25") == {
        ("drives", "x"),
        ("reads", "a"),
    }
    assert _procs(fixtures_dir, "gate_task.sv")["gt_task.always@25"]["assigns"] == [
        ["x", "logic", ["a"], []]
    ]


def test_a_function_body_reads_module_signals_for_its_caller(fixtures_dir: Path) -> None:
    assert _refs(fixtures_dir, "gate_task.sv", "gt_func.always@34") == {
        ("drives", "x"),
        ("reads", "a"),
    }
    assert _procs(fixtures_dir, "gate_task.sv")["gt_func.always@34"]["assigns"] == [
        ["x", "logic", ["a"], []]
    ]


def test_named_inout_old_style_writes_and_nested_calls(fixtures_dir: Path) -> None:
    procs = _procs(fixtures_dir, "gate_task_more.sv")
    comb = "gt_calls.always@42"
    attrs = procs[comb]
    # tk2(.v(a), .io(t), .o(x)): x from a and t; t (inout) read and written.
    # set_w(a) writes w from a; if (outer()) reads c through inner().
    assert attrs["assigns"] == [
        ["t", "copy", [], []],
        ["t", "logic", ["a", "t"], []],
        ["w", "logic", ["a"], []],
        ["x", "logic", ["a", "t"], []],
        ["y", "copy", [], []],
    ]
    assert attrs["cond_reads"] == ["c"]
    assert _refs(fixtures_dir, "gate_task_more.sv", comb) == {
        ("drives", "t"),
        ("drives", "w"),
        ("drives", "x"),
        ("drives", "y"),
        ("reads", "a"),
        ("reads", "c"),
        ("reads", "t"),
    }
    calls = sorted(
        (r[0], r[1].split(".")[-1], r[3])
        for r in _rows(fixtures_dir, "gate_task_more.sv")
        if r[0].startswith("signal:gt_calls.")
    )
    assert calls == [
        ("signal:gt_calls.w", "always@23", "clk_a"),
        ("signal:gt_calls.x", "always@23", "clk_a"),
        ("signal:gt_calls.y", "always@24", "clk_a"),  # c's register, not a's
    ]


def test_a_subroutine_of_another_unit_or_an_unknown_call_is_not_followed(
    tmp_path: Path,
) -> None:
    src = (
        "package p;\n"
        "  task automatic ptk(input logic v, output logic o); o = v; endtask\n"
        "endpackage\n"
        "module other; logic a; function automatic logic f(); return a; endfunction endmodule\n"
        "module u(input logic a, b, output logic x, y, z);\n"
        "  always_comb begin ptk(a, x); y = f(); unknown(b, z); end\n"
        "endmodule\n"
    )
    (ir,) = [SystemVerilogParser().parse(Path("u.sv"), src)]
    (proc,) = [n for n in ir.nodes if n.qualified_name.startswith("u.always@")]
    refs = {
        (r.edge_kind.value, r.target_name)
        for r in ir.unresolved_refs
        if r.src_id == proc.id and r.edge_kind in (EdgeKind.DRIVES, EdgeKind.READS)
    }
    # A same-file package task's output is driven; another module's function
    # body is not this module's; an unknown callee's arguments stay reads.
    assert refs == {
        ("drives", "x"),
        ("reads", "a"),
        ("drives", "y"),
        ("reads", "b"),
        ("reads", "z"),
    }


def test_a_callee_reading_parameters_and_constants_adds_no_reads(tmp_path: Path) -> None:
    src = (
        "package k; localparam logic [1:0] OKAY = 2'b00; endpackage\n"
        "module c #(parameter int W = 2)(input logic [1:0] s, output logic [1:0] y);\n"
        "  import k::*;\n"
        "  localparam logic [1:0] ERR = 2'b10;\n"
        "  function automatic logic [1:0] f(input logic [1:0] v);\n"
        "    logic [1:0] tmp; tmp = v; return (tmp == OKAY) ? ERR : W[1:0] ^ s;\n"
        "  endfunction\n"
        "  always_comb y = f(2'b01);\n"
        "endmodule\n"
    )
    (ir,) = [SystemVerilogParser().parse(Path("c.sv"), src)]
    (proc,) = [n for n in ir.nodes if n.qualified_name.startswith("c.always@")]
    refs = {
        (r.edge_kind.value, r.target_name)
        for r in ir.unresolved_refs
        if r.src_id == proc.id and r.edge_kind in (EdgeKind.DRIVES, EdgeKind.READS)
    }
    # Only the port the body reads: no argument, local, parameter or constant.
    assert refs == {("drives", "y"), ("reads", "s")}
    assert proc.attrs["assigns"] == [["y", "logic", ["s"], []]]


# -- resets and RDC -----------------------------------------------------------------


def test_a_reset_through_a_buf_primitive_is_one_group(fixtures_dir: Path) -> None:
    groups = summary.reset_summary(_graph(fixtures_dir, "gate_task_reset.sv"))
    names = [g["reset_names"] for g in groups]
    assert ["rst_buf_n", "rst_n"] in names


def test_a_reset_through_a_gate_or_a_function_is_a_reset_domain_crossing(
    fixtures_dir: Path,
) -> None:
    payload = summary.clock_summary(_graph(fixtures_dir, "gate_task_reset.sv"))
    (entry,) = payload["rdc_crossings"]
    assert entry["launchers"] == ["gr_rdc.always@18"]
    assert entry["resets"] == ["gr_rdc.rst_and_n", "gr_rdc.rst_fn_n"]
    assert (entry["launch_domains"], entry["reset_domains"]) == (["clk_a"], ["clk_b"])
