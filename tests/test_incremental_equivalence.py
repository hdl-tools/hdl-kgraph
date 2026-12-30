"""Byte-identity gate for incremental linking (#64-C).

Every incremental ``update`` must produce a graph identical to a fresh
``build`` of the same sources. These tests are the correctness net the
SystemVerilog incremental linker (#64-B) is developed against: a parametrized
matrix of edit shapes plus a randomized fuzz of edit *sequences*. They pass
today (``update`` re-links fully) and become the real gate once the linker
reuses the prior graph.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import random
import re
import shutil
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from hdl_kgraph import pipeline
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import bounded_link, builder, power
from hdl_kgraph.graph.summary import power_summary
from hdl_kgraph.incremental import ChangeSet
from hdl_kgraph.parser import systemverilog, tcl
from hdl_kgraph.parser.preprocessor import MacroEvent, PreprocessedFile, Preprocessor
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import (
    HEADER_SCOPE_META,
    MACRO_READING,
    MACRO_READING_META,
    PORT_DECLS_META,
    TOOL_META,
    UNDECLARED_NETS_META,
    default_db_path,
    run_build,
    run_update,
    scan_changes,
)
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage import sqlite_store
from hdl_kgraph.storage.sqlite_store import NOT_WAL_REASON, PARTIAL_GRAPH, SqliteStore

# Every equivalence/fuzz case runs under BOTH link paths — the default in-memory
# `link_incremental` and the opt-in memory-bounded re-link (#119) — so the
# byte-identical gate covers the bounded path too. Set by the autouse fixture.
_BOUNDED_LINK = False


@pytest.fixture(params=[False, True], ids=["inmem", "bounded"], autouse=True)
def _link_mode(request: pytest.FixtureRequest):
    """Run each test once per incremental-link path."""
    global _BOUNDED_LINK
    _BOUNDED_LINK = request.param
    yield
    _BOUNDED_LINK = False


def _update(root: Path) -> None:
    run_update(root, options=BuildOptions(bounded_link=_BOUNDED_LINK))


def _signature(graph) -> tuple[list, list]:
    """A fully-ordered (nodes, edges) signature for byte-identity comparison."""
    nodes = sorted(
        (
            node_id,
            data["kind"].value,
            data["name"],
            data.get("qualified_name", ""),
            data.get("file", ""),
            tuple(data.get("line_span", (0, 0))),
            data["language"].value,
            json.dumps(data["attrs"], sort_keys=True),
            # #446: the producing unit must match a full build's too.
            data.get("unit", ""),
        )
        for node_id, data in graph.nodes(data=True)
    )
    edges = sorted(
        (
            u,
            v,
            d["kind"].value,
            d["confidence"],
            json.dumps(d["attrs"], sort_keys=True),
            d.get("unit", ""),
        )
        for u, v, d in graph.edges(data=True)
    )
    return nodes, edges


def _graph(root: Path):
    graph, _, _ = SqliteStore(default_db_path(root)).load()
    return graph


def _assert_incremental_matches_full(root: Path, label: str = "") -> None:
    """``update`` then a fresh ``build`` of the same tree must be identical."""
    _update(root)
    inc_nodes, inc_edges = _signature(_graph(root))
    inc_subsystems = _subsystems(root)
    inc_summaries = _summaries(root)
    run_build(root)
    full_nodes, full_edges = _signature(_graph(root))
    assert inc_nodes == full_nodes, f"node mismatch after {label}"
    assert inc_edges == full_edges, f"edge mismatch after {label}"
    # #171: the derived subsystem summary (refreshed out-of-core on the bounded
    # path, from the in-memory graph otherwise) must match a full build too.
    assert inc_subsystems == _subsystems(root), f"subsystems mismatch after {label}"
    # #454: `update` may keep the stored summaries; none may be stale.
    assert inc_summaries == _summaries(root), f"summary mismatch after {label}"


def _subsystems(root: Path) -> str | None:
    return SqliteStore(default_db_path(root)).load_summary("subsystems")


def _summaries(root: Path) -> list[tuple[str, str]]:
    with contextlib.closing(sqlite3.connect(default_db_path(root))) as conn:
        return sorted(conn.execute("SELECT * FROM summaries").fetchall())


# -- edit-shape matrix --------------------------------------------------------


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """top -> mid -> leaf; leaf includes a header; mid imports a package."""
    (tmp_path / "defs.svh").write_text("`define WIDTH 8\n")
    (tmp_path / "leaf.sv").write_text(
        '`include "defs.svh"\n'
        "module leaf(input logic [`WIDTH-1:0] a, output logic [`WIDTH-1:0] y);\n"
        "  assign y = a;\n"
        "endmodule\n"
    )
    (tmp_path / "my_pkg.sv").write_text("package my_pkg;\n  localparam int K = 4;\nendpackage\n")
    (tmp_path / "mid.sv").write_text(
        "module mid(input logic [7:0] a, output logic [7:0] y);\n"
        "  import my_pkg::*;\n"
        "  leaf u_leaf(.a(a), .y(y));\n"
        "endmodule\n"
    )
    (tmp_path / "top.sv").write_text(
        "module top(input logic [7:0] a, output logic [7:0] y);\n"
        "  mid u_mid(.a(a), .y(y));\n"
        "endmodule\n"
    )
    # #443: defs.svh is spliced into leaf.sv and skipped, though it sorts first.
    assert run_build(tmp_path).parsed_files == 4
    return tmp_path


def _rename_instance(p: Path) -> None:
    f = p / "mid.sv"
    f.write_text(f.read_text().replace("u_leaf", "u_leaf2"))


def _touch_comment(p: Path) -> None:
    f = p / "top.sv"
    f.write_text(f.read_text() + "// touched\n")


def _add_sibling(p: Path) -> None:
    (p / "sib.sv").write_text(
        "module sib(input logic [7:0] a, output logic [7:0] y);\n"
        "  leaf u(.a(a), .y(y));\n"
        "endmodule\n"
    )


def _remove_leaf(p: Path) -> None:
    (p / "leaf.sv").unlink()


def _duplicate_leaf_name(p: Path) -> None:
    (p / "leaf_dup.sv").write_text(
        "module leaf(input logic [7:0] a, output logic [7:0] y);\n  assign y = a;\nendmodule\n"
    )


def _header_width(p: Path) -> None:
    (p / "defs.svh").write_text("`define WIDTH 16\n")


def _remove_package(p: Path) -> None:
    (p / "my_pkg.sv").unlink()


def _change_import(p: Path) -> None:
    (p / "new_pkg.sv").write_text("package new_pkg;\n  localparam int J = 9;\nendpackage\n")
    f = p / "mid.sv"
    f.write_text(f.read_text().replace("my_pkg", "new_pkg"))


_EDITS: list[tuple[str, Callable[[Path], None]]] = [
    ("rename_instance", _rename_instance),
    ("touch_comment", _touch_comment),
    ("add_sibling_referencing_leaf", _add_sibling),
    ("remove_leaf_to_stub", _remove_leaf),
    ("duplicate_leaf_name_to_ambiguity", _duplicate_leaf_name),
    ("edit_header_width", _header_width),
    ("remove_imported_package", _remove_package),
    ("retarget_import_to_new_package", _change_import),
]


@pytest.mark.parametrize("edit", [e for _, e in _EDITS], ids=[i for i, _ in _EDITS])
def test_incremental_matches_full_across_edit_shapes(
    project: Path, edit: Callable[[Path], None]
) -> None:
    edit(project)
    _assert_incremental_matches_full(project, edit.__name__)


def test_orphaned_stub_port_is_collected(project: Path) -> None:
    """A stub module's stub *port* whose last binding goes away is dropped even
    though the stub module itself is still instantiated (stub-GC keeps a stub's
    DECLARES parent, never its children). Found by the flow-script fuzz (#90)."""
    _replace(project, "leaf.sv", "module leaf(", "module leafx(")
    _assert_incremental_matches_full(project, "rename leaf (instances -> stub)")
    _replace(project, "mid.sv", ".a(a)", ".b(a)")
    _assert_incremental_matches_full(project, "drop the stub port's last binding")


# -- UVM / TEST_COVERS edit shapes (#119 bounded derive_test_covers) ----------
# The bounded re-link produces only a partial graph, so TEST_COVERS is re-derived
# whole-design out-of-core after the scoped write. These edits change the derived
# set; the byte-identical gate (run under both link paths) pins that the bounded
# path matches a full build — the `project` fixture above has no UVM, so without
# these the gap was invisible.


@pytest.fixture
def uvm_project(tmp_path: Path) -> Path:
    """A tb_* top instantiating a resolved DUT, plus a uvm_test class chain."""
    (tmp_path / "dut.sv").write_text(
        "module verif_dut(input logic clk, output logic gnt);\n  assign gnt = clk;\nendmodule\n"
    )
    (tmp_path / "dut2.sv").write_text(
        "module verif_dut2(input logic clk, output logic gnt);\n  assign gnt = ~clk;\nendmodule\n"
    )
    (tmp_path / "tb.sv").write_text(
        "module tb_verif_top;\n"
        "  logic clk, gnt;\n"
        "  verif_dut u_dut(.clk(clk), .gnt(gnt));\n"
        "endmodule\n"
        "class verif_base_test extends uvm_test;\n"
        "endclass\n"
    )
    run_build(tmp_path)
    return tmp_path


def _tb_add_dut_instance(p: Path) -> None:
    f = p / "tb.sv"
    old = f.read_text()
    new = old.replace(
        "  verif_dut u_dut(.clk(clk), .gnt(gnt));\n",
        "  verif_dut u_dut(.clk(clk), .gnt(gnt));\n  verif_dut2 u_dut2(.clk(clk), .gnt(gnt));\n",
    )
    assert new != old, "expected to add verif_dut2 instance in tb.sv"
    f.write_text(new)


def _tb_remove_dut_instance(p: Path) -> None:
    f = p / "tb.sv"
    old = f.read_text()
    new = old.replace("  verif_dut u_dut(.clk(clk), .gnt(gnt));\n", "")
    assert new != old, "expected to remove verif_dut instance from tb.sv"
    f.write_text(new)


def _add_uvm_test_class(p: Path) -> None:
    f = p / "tb.sv"
    f.write_text(f.read_text() + "class verif_smoke_test extends verif_base_test;\nendclass\n")


def _remove_dut_module(p: Path) -> None:
    (p / "dut.sv").unlink()


def _add_second_tb_top(p: Path) -> None:
    (p / "tb2.sv").write_text(
        "module tb_other;\n  logic clk, gnt;\n  verif_dut2 u(.clk(clk), .gnt(gnt));\nendmodule\n"
    )


_UVM_EDITS: list[tuple[str, Callable[[Path], None]]] = [
    ("tb_add_dut_instance", _tb_add_dut_instance),
    ("tb_remove_dut_instance", _tb_remove_dut_instance),
    ("add_uvm_test_class", _add_uvm_test_class),
    ("remove_dut_module_to_stub", _remove_dut_module),
    ("add_second_tb_top", _add_second_tb_top),
]


@pytest.mark.parametrize("edit", [e for _, e in _UVM_EDITS], ids=[i for i, _ in _UVM_EDITS])
def test_incremental_matches_full_uvm_test_covers(
    uvm_project: Path, edit: Callable[[Path], None]
) -> None:
    edit(uvm_project)
    _assert_incremental_matches_full(uvm_project, edit.__name__)


# -- randomized edit-sequence fuzz --------------------------------------------

_MAX_FILES = 7


def _materialize(root: Path, model: list[tuple[str, str, list[str]]]) -> None:
    """Write *model* (filename, module name, instance targets) and drop stale files."""
    wanted = {fn for fn, _, _ in model}
    for existing in root.glob("*.sv"):
        if existing.name not in wanted:
            existing.unlink()
    for fn, mod, targets in model:
        body = "".join(f"  {t} u_{i}();\n" for i, t in enumerate(targets))
        (root / fn).write_text(f"module {mod};\n{body}endmodule\n")


def _random_edit(rng: random.Random, model: list[tuple[str, str, list[str]]], counter: int) -> int:
    """Apply one random in-place edit to *model*; return the next id counter."""
    names = [mod for _, mod, _ in model]
    op = rng.choice(["add", "remove", "add_inst", "remove_inst", "rename", "duplicate"])
    if op == "add" and len(model) < _MAX_FILES:
        target = [rng.choice(names)] if names and rng.random() < 0.7 else []
        model.append((f"m{counter}.sv", f"m{counter}", target))
        return counter + 1
    if op == "remove" and len(model) > 1:
        del model[rng.randrange(len(model))]
    elif op == "add_inst" and names:
        i = rng.randrange(len(model))
        fn, mod, targets = model[i]
        model[i] = (fn, mod, [*targets, rng.choice(names)])
    elif op == "remove_inst":
        candidates = [i for i, (_, _, t) in enumerate(model) if t]
        if candidates:
            i = rng.choice(candidates)
            fn, mod, targets = model[i]
            targets.pop(rng.randrange(len(targets)))
            model[i] = (fn, mod, targets)
    elif op == "rename":
        i = rng.randrange(len(model))
        fn, _, targets = model[i]
        model[i] = (fn, f"m{counter}", targets)
        return counter + 1
    elif op == "duplicate" and names and len(model) < _MAX_FILES:
        model.append((f"dup{counter}.sv", rng.choice(names), []))
        return counter + 1
    return counter


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4])
def test_incremental_equals_full_fuzz(tmp_path: Path, seed: int) -> None:
    """Random edit *sequences*: a chain of incremental updates stays identical
    to a fresh full build after every step. Seed-logged for reproducibility."""
    rng = random.Random(seed)
    inc = tmp_path / "inc"
    inc.mkdir()
    model: list[tuple[str, str, list[str]]] = [
        ("m0.sv", "m0", []),
        ("m1.sv", "m1", ["m0"]),
        ("m2.sv", "m2", ["m0", "m1"]),
    ]
    counter = 3
    _materialize(inc, model)
    run_build(inc)

    for step in range(8):
        counter = _random_edit(rng, model, counter)
        _materialize(inc, model)
        _update(inc)
        inc_sig = _signature(_graph(inc))

        ref = tmp_path / f"ref_{step}"
        ref.mkdir()
        _materialize(ref, model)
        run_build(ref)
        ref_sig = _signature(_graph(ref))

        assert inc_sig[0] == ref_sig[0], f"seed={seed} step={step}: node mismatch"
        assert inc_sig[1] == ref_sig[1], f"seed={seed} step={step}: edge mismatch"


# -- flow-script / cocotb edit shapes (#90, re-scoped) -------------------------
# A design that merely *contains* SDC/XDC/UPF/Tcl flow scripts, Perl generators,
# SLN scenarios or cocotb tests used to force a full re-link on every update.
# Their refs are now re-resolved on every incremental update (they are few), the
# Perl GENERATED_FROM edges are re-emitted from the generated file's side, and
# the SDC ``create_clock`` CLOCKED_BY upgrade is recomputed design-wide. Every
# edit below must take the incremental path *and* stay byte-identical to a full
# build, under both link paths.

_FLOW_FILES: dict[str, str] = {
    "top.sv": (
        "module top(input logic gclk, input logic aclk, input logic d,\n"
        "           output logic q, output logic [7:0] value);\n"
        "  gated u_g(.clk(gclk), .alt(aclk), .d(d), .q(q));\n"
        "  counter u_counter(.clk(gclk), .count(value));\n"
        "endmodule\n"
    ),
    # Two edge candidates -> the 0.4 ambiguous-sensitivity CLOCKED_BY heuristic,
    # which an SDC create_clock on the aliased top port upgrades to 1.0.
    "gated.sv": (
        "module gated(input logic clk, input logic alt, input logic d, output logic q);\n"
        "  always @(posedge clk or posedge alt) q <= d;\n"
        "endmodule\n"
    ),
    "counter.sv": (
        "module counter(input logic clk, output logic [7:0] count);\n"
        "  always_ff @(posedge clk) count <= count + 1;\n"
        "endmodule\n"
    ),
    "gen_mod.sv": "module gen_mod;\nendmodule\n",
    "constraints.sdc": (
        "create_clock -name sys_clk -period 10 [get_ports gclk]\n"
        "set_false_path -from [get_ports d]\n"
        "set_output_delay 1.5 -clock sys_clk [get_ports value*]\n"
        "set_multicycle_path 2 -to [get_pins u_counter/count[0]]\n"
    ),
    "power.upf": "create_power_domain PD_C -elements {u_counter}\n",
    "flow.tcl": (
        "read_verilog top.sv\n"
        "read_verilog counter.sv\n"
        "read_sdc constraints.sdc\n"
        "source helper.tcl\n"
    ),
    "gen.pl": (
        "use strict;\n"
        "open(my $in, '<', 'counter.sv') or die;\n"
        "open(my $fh, '>', 'gen_mod.sv') or die;\n"
        'print $fh <<"EOV";\n'
        "module gen_mod;\n"
        "endmodule\n"
        "EOV\n"
        "close($fh);\n"
    ),
    "scenario.sln": (
        "<'\nextend DVE {\n"
        "    action cnt_scen {\n"
        "        compound {\n"
        "            >prep;\n"
        "            >counter { .mode == FAST; };\n"
        "        };\n"
        "    };\n"
        "    action prep {\n"
        "        >tb_reset_seq { .tag == 0; };\n"
        "    };\n"
        "};\n'>\n"
    ),
    "test_counter.py": (
        "import cocotb\n"
        "from cocotb.triggers import RisingEdge\n\n\n"
        "@cocotb.test()\n"
        "async def test_count(dut):\n"
        "    await RisingEdge(dut.clk)\n"
        "    got = dut.count.value\n"
        "    assert got == 0\n"
    ),
}


@pytest.fixture
def flow_project(tmp_path: Path) -> Path:
    """An SV design plus every flow-script/test language that used to force a
    full re-link: SDC (with create_clock), UPF, a Tcl flow script, a Perl
    generator, an SLN scenario and a cocotb test."""
    for name, text in _FLOW_FILES.items():
        (tmp_path / name).write_text(text)
    run_build(tmp_path)
    return tmp_path


def _replace(p: Path, name: str, old: str, new: str) -> None:
    f = p / name
    text = f.read_text()
    assert old in text, f"{old!r} not in {name}"
    f.write_text(text.replace(old, new))


def _flow_touch_counter(p: Path) -> None:
    (p / "counter.sv").write_text((p / "counter.sv").read_text() + "// touched\n")


def _flow_rename_port(p: Path) -> None:
    # CONSTRAINS (get_pins .../count, glob value*) and cocotb dut.count retarget.
    _replace(p, "counter.sv", "[7:0] count);", "[7:0] cnt);")
    _replace(p, "counter.sv", "count <= count + 1", "cnt <= cnt + 1")
    _replace(p, "top.sv", ".count(value)", ".cnt(value)")


def _flow_add_gated_process(p: Path) -> None:
    # A fresh CLOCKED_BY in a dirty file must pick up the create_clock upgrade.
    _replace(
        p,
        "gated.sv",
        "endmodule",
        "  logic r;\n  always @(posedge clk or posedge alt) r <= d;\nendmodule",
    )


def _flow_realias_clock(p: Path) -> None:
    # A clean CLOCKED_BY (gated's) must lose its upgrade: top no longer ties it to gclk.
    _replace(p, "top.sv", "u_g(.clk(gclk)", "u_g(.clk(aclk)")


def _flow_remove_generated(p: Path) -> None:
    (p / "gen_mod.sv").unlink()  # GENERATED_FROM now targets an unresolved stub


def _flow_remove_counter(p: Path) -> None:
    (p / "counter.sv").unlink()


def _flow_rename_counter_module(p: Path) -> None:
    # SLN TEST_COVERS and the cocotb DUT (by filename) lose their target.
    _replace(p, "counter.sv", "module counter", "module counter2")


def _flow_edit_sdc_drop_create_clock(p: Path) -> None:
    _replace(p, "constraints.sdc", "create_clock -name sys_clk -period 10 [get_ports gclk]\n", "")


def _flow_edit_sdc_retarget_clock(p: Path) -> None:
    _replace(p, "constraints.sdc", "[get_ports gclk]", "[get_ports aclk]")


def _flow_edit_perl_stop_generating(p: Path) -> None:
    _replace(p, "gen.pl", "'gen_mod.sv'", "'gen_other.sv'")


def _flow_regenerate_file(p: Path) -> None:
    # The generated file is rewritten (as its generator would): its GENERATED_FROM
    # edge is owned by the dirty generated file, the ref by the clean script.
    (p / "gen_mod.sv").write_text("module gen_mod;\n  logic x;\nendmodule\n")


def _flow_edit_tcl_add_read(p: Path) -> None:
    _replace(p, "flow.tcl", "read_sdc", "read_verilog gated.sv\nread_sdc")


def _flow_add_helper_script(p: Path) -> None:
    (p / "helper.tcl").write_text("read_verilog gen_mod.sv\n")  # stub -> real FILE node


def _flow_edit_upf(p: Path) -> None:
    _replace(p, "power.upf", "{u_counter}", "{u_g}")


def _flow_edit_sln(p: Path) -> None:
    _replace(p, "scenario.sln", ">counter", ">top")


def _flow_edit_cocotb(p: Path) -> None:
    _replace(p, "test_counter.py", "dut.count.value", "dut.clk.value")


def _flow_add_sdc(p: Path) -> None:
    (p / "extra.xdc").write_text("create_clock -name a_clk -period 4 [get_ports aclk]\n")


_FLOW_EDITS: list[tuple[str, Callable[[Path], None]]] = [
    ("touch_hdl_comment", _flow_touch_counter),
    ("rename_constrained_port", _flow_rename_port),
    ("add_clocked_process_in_dirty_file", _flow_add_gated_process),
    ("realias_clock_clean_downgrade", _flow_realias_clock),
    ("remove_generated_file_to_stub", _flow_remove_generated),
    ("remove_referenced_file", _flow_remove_counter),
    ("rename_covered_module", _flow_rename_counter_module),
    ("sdc_drop_create_clock", _flow_edit_sdc_drop_create_clock),
    ("sdc_retarget_create_clock", _flow_edit_sdc_retarget_clock),
    ("perl_stop_generating", _flow_edit_perl_stop_generating),
    ("regenerate_generated_file", _flow_regenerate_file),
    ("tcl_add_read", _flow_edit_tcl_add_read),
    ("add_sourced_script", _flow_add_helper_script),
    ("upf_retarget_domain", _flow_edit_upf),
    ("sln_retarget_invocation", _flow_edit_sln),
    ("cocotb_retarget_signal", _flow_edit_cocotb),
    ("add_xdc_clock", _flow_add_sdc),
]


def test_an_input_delay_clock_retarget_matches_full(tmp_path: Path, fixtures_dir: Path) -> None:
    """#822: moving set_input_delay to the reading clock removes the crossings
    from the inputs, and update gives what build gives."""
    src = fixtures_dir / "sdc_input_delay"
    for name in ("top.sv", "top.sdc"):
        (tmp_path / name).write_text((src / name).read_text())
    run_build(tmp_path)
    _replace(
        tmp_path,
        "top.sdc",
        "-clock CB [get_ports {din_b sin_b}]",
        "-clock CA [get_ports {din_b sin_b}]",
    )
    _assert_incremental_matches_full(tmp_path, "set_input_delay -clock retarget")


def test_a_clock_mux_select_retie_matches_full(tmp_path: Path, fixtures_dir: Path) -> None:
    """#819: tying the select of a clock mux to the other value moves its output out
    of the clk domain, and update gives what build gives."""
    src = fixtures_dir / "cdc_tied_clock_mux"
    for name in ("top.sv", "top.sdc"):
        (tmp_path / name).write_text((src / name).read_text())
    run_build(tmp_path)
    _replace(tmp_path, "top.sdc", "set_case_analysis 0", "set_case_analysis 1")
    _assert_incremental_matches_full(tmp_path, "clock mux select retie")


@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_a_destination_reading_another_source_matches_full(
    tmp_path: Path, fixtures_dir: Path, bounded: bool
) -> None:
    """#824: moving `e`'s load from `a1` onto `a2` changes the registers of the
    crossings into that process; update gives what build gives."""
    (tmp_path / "top.sv").write_text((fixtures_dir / "cdc_registers" / "top.sv").read_text())
    options = BuildOptions(bounded_link=bounded)
    run_build(tmp_path, options=options)

    def into_e_t() -> list[tuple[str, list[str], list[str]]]:
        payload = json.loads(
            SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains") or ""
        )
        return sorted(
            (s["signal_name"], s["source_registers"], s["destination_registers"])
            for s in payload["cdc_suspects"]
            if s["reader_id"].endswith("always@15")
        )

    assert into_e_t() == [("a1", ["top.a1"], ["top.e"]), ("a2", ["top.a2"], ["top.t"])]
    _replace(tmp_path, "top.sv", "e <= a1[0];", "e <= a2[0];")
    run_update(tmp_path, options=options)
    updated = _summaries(tmp_path)
    inc_nodes, inc_edges = _signature(_graph(tmp_path))
    run_build(tmp_path, options=options)
    assert _signature(_graph(tmp_path)) == (inc_nodes, inc_edges)
    assert _summaries(tmp_path) == updated
    assert into_e_t() == [("a2", ["top.a2"], ["top.e", "top.t"])]


@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_an_enable_moved_to_the_reader_reset_matches_full(
    tmp_path: Path, fixtures_dir: Path, bounded: bool
) -> None:
    """#823: resetting `en_a` by `rst_b_n` instead of `rst_a_n` makes it no
    qualifier of the paths from `a`; update gives what build gives."""
    src = fixtures_dir / "rdc_reset_data_qualifier" / "top.sv"
    (tmp_path / "top.sv").write_text(src.read_text())
    options = BuildOptions(bounded_link=bounded)
    run_build(tmp_path, options=options)

    def qualifiers() -> list[str]:
        payload = json.loads(
            SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains") or ""
        )
        return [e["qualifier"] for e in payload["rdc_data_crossings"] if "qualifier" in e]

    assert qualifiers() == ["top.en_a", "top.en_a"]
    _replace(
        tmp_path,
        "top.sv",
        "always @(posedge clk or negedge rst_a_n) if (!rst_a_n) en_a <= 1'b0;",
        "always @(posedge clk or negedge rst_b_n) if (!rst_b_n) en_a <= 1'b0;",
    )
    run_update(tmp_path, options=options)
    updated = _summaries(tmp_path)
    inc_nodes, inc_edges = _signature(_graph(tmp_path))
    run_build(tmp_path, options=options)
    assert _signature(_graph(tmp_path)) == (inc_nodes, inc_edges)
    assert _summaries(tmp_path) == updated
    assert qualifiers() == []


@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_a_read_moved_onto_a_quasi_static_register_matches_full(
    tmp_path: Path, fixtures_dir: Path, bounded: bool
) -> None:
    """#827: with `[cdc] quasi_static = ["mode_a"]`, moving a clkb read from sel_d
    onto mode_a turns its crossing quasi-static; update gives what build gives."""
    (tmp_path / "top.sv").write_text((fixtures_dir / "cdc_quasi_static" / "top.sv").read_text())
    options = BuildOptions(quasi_static=["mode_a"], bounded_link=bounded)
    run_build(tmp_path, options=options)
    before = json.loads(SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains") or "")
    assert before["quasi_static_count"] == 1
    _replace(tmp_path, "top.sv", "qb <= sel_d;", "qb <= mode_a;")
    run_update(tmp_path, options=options)
    updated = _summaries(tmp_path)
    inc_nodes, inc_edges = _signature(_graph(tmp_path))
    run_build(tmp_path, options=options)
    assert _signature(_graph(tmp_path)) == (inc_nodes, inc_edges)
    assert _summaries(tmp_path) == updated
    after = json.loads(SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains") or "")
    assert after["quasi_static_count"] == 2


@pytest.mark.parametrize("clean", [None, "z_sub.sv"], ids=["one_file", "clean_file_after"])
def test_a_renamed_pin_of_a_stub_module_matches_full(
    tmp_path: Path, fixtures_dir: Path, clean: str | None
) -> None:
    """#836: CELL has no body, so its stub ports are made in the order the refs
    name them and u_pos binds its four connections by that order. Renaming
    u_named's pin .Q to .Z left the stale stub port CELL.Q first in line, and
    after update u_pos's fourth connection still bound CELL.Q where a full build
    binds CELL.Z. With u_pos in a clean file linked after it, u_pos was not
    re-resolved at all."""
    text = (fixtures_dir / "incremental_stub_positional" / "top.sv").read_text()
    if clean is None:
        (tmp_path / "top.sv").write_text(text)
    else:
        head, tail = text.split("module sub")
        (tmp_path / "top.sv").write_text(head)
        (tmp_path / clean).write_text("module sub" + tail)
    options = BuildOptions(bounded_link=_BOUNDED_LINK)
    run_build(tmp_path, options=options)

    def fourth() -> list[str]:
        return sorted(
            v
            for u, v, d in _graph(tmp_path).edges(data=True)
            if u.endswith("instance:sub.u_pos")
            and v.startswith("unresolved:port:")
            and d["attrs"].get("position") == 3
        )

    assert fourth() == ["unresolved:port:CELL.Q"]
    _replace(tmp_path, "top.sv", ".Q(gclk)", ".Z(gclk)")
    _update(tmp_path)
    updated = _summaries(tmp_path)
    inc_nodes, inc_edges = _signature(_graph(tmp_path))
    assert fourth() == ["unresolved:port:CELL.Z"]
    run_build(tmp_path, options=options)
    assert _signature(_graph(tmp_path)) == (inc_nodes, inc_edges)
    assert _summaries(tmp_path) == updated
    assert "unresolved:port:CELL.Q" not in _graph(tmp_path)


@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_a_clock_cell_swap_matches_full(tmp_path: Path, fixtures_dir: Path, bounded: bool) -> None:
    """#819: with `[cdc] clock_cells` declaring ICG_* CK -> Q, changing u_icg to
    a cell the entry does not match makes gclk its own domain again; update
    gives what build gives. (A pin rename is
    test_a_renamed_pin_of_a_stub_module_matches_full, #836.)"""
    (tmp_path / "top.sv").write_text((fixtures_dir / "cdc_clock_cells" / "top.sv").read_text())
    options = BuildOptions(clock_cells=[("ICG_*", "CK", "Q")], bounded_link=bounded)
    run_build(tmp_path, options=options)

    def readers() -> list[str]:
        payload = json.loads(
            SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains") or ""
        )
        return sorted(s["reader_domain"] for s in payload["cdc_suspects"])

    assert readers() == ["k", "oclk"]
    _replace(tmp_path, "top.sv", "ICG_CELL u_icg", "GATE_CELL u_icg")
    run_update(tmp_path, options=options)
    updated = _summaries(tmp_path)
    inc_nodes, inc_edges = _signature(_graph(tmp_path))
    run_build(tmp_path, options=options)
    assert _signature(_graph(tmp_path)) == (inc_nodes, inc_edges)
    assert _summaries(tmp_path) == updated
    assert readers() == ["gclk", "k", "oclk"]


@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_a_renamed_implied_reset_matches_full(
    tmp_path: Path, fixtures_dir: Path, bounded: bool
) -> None:
    """#823: with `[rdc] implies = [["rst_a_n", "rst_b_n"]]`, renaming the port
    rst_b_n leaves the pattern matching no net, so a -> q is listed again;
    update gives what build gives."""
    (tmp_path / "top.sv").write_text((fixtures_dir / "rdc_reset_implies" / "top.sv").read_text())
    options = BuildOptions(implies=[("rst_a_n", "rst_b_n")], bounded_link=bounded)
    run_build(tmp_path, options=options)

    def listed() -> tuple[int, int]:
        payload = json.loads(
            SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains") or ""
        )
        return payload["rdc_data_count"], payload.get("rdc_data_implied_count", 0)

    assert listed() == (3, 1)
    _replace(tmp_path, "top.sv", "rst_b_n", "rst_d_n")
    run_update(tmp_path, options=options)
    updated = _summaries(tmp_path)
    inc_nodes, inc_edges = _signature(_graph(tmp_path))
    run_build(tmp_path, options=options)
    assert _signature(_graph(tmp_path)) == (inc_nodes, inc_edges)
    assert _summaries(tmp_path) == updated
    assert listed() == (4, 0)


@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_a_reset_turned_data_read_matches_full(
    tmp_path: Path, fixtures_dir: Path, bounded: bool
) -> None:
    """#820: with ``[cdc] reset_reads = "rdc"``, reading the reset as data too
    brings its CDC crossing back, and update gives what build gives."""
    src = fixtures_dir / "cdc_async_reset"
    for name in ("top.sv", "top_vhdl.vhd"):
        (tmp_path / name).write_text((src / name).read_text())
    options = BuildOptions(reset_reads="rdc")
    run_build(tmp_path, options=options)
    assert json.loads(dict(_summaries(tmp_path))["clock_domains"])["cdc_suspect_count"] == 3
    _replace(
        tmp_path,
        "top.sv",
        "if (!rst_a_n) q <= 1'b0; else q <= d;",
        "if (!rst_a_n) q <= 1'b0; else q <= rst_a_n;",
    )
    run_update(tmp_path, options=BuildOptions(reset_reads="rdc", bounded_link=bounded))
    updated = _summaries(tmp_path)
    nodes, edges = _signature(_graph(tmp_path))
    run_build(tmp_path, options=options)
    assert _signature(_graph(tmp_path)) == (nodes, edges)
    assert _summaries(tmp_path) == updated
    assert json.loads(dict(updated)["clock_domains"])["cdc_suspect_count"] == 4


def test_the_strategies_of_a_power_domain_read_the_same(flow_project: Path) -> None:
    """#592: the text of the report is the same after a build, an update and a reload."""
    options = "-applies_to outputs -isolation_signal en -clamp_value 0 -location parent"
    with (flow_project / "power.upf").open("a") as upf:
        upf.write(f"set_isolation iso -domain PD_C {options}\n")
        upf.write("set_retention ret -domain PD_C -retention_supply_set ss\n")
    run_build(flow_project)
    _flow_touch_counter(flow_project)
    _assert_incremental_matches_full(flow_project, "UPF strategies")
    store = SqliteStore(default_db_path(flow_project))
    stored = store.load_summary("power_domains")
    assert stored is not None
    assert json.dumps(power_summary(_graph(flow_project))) == stored
    isolation, retention = json.loads(stored)["domains"][0]["strategies"]
    assert list(isolation) == [
        "kind", "name", "applies_to", "isolation_signal", "clamp_value", "location",
    ]  # fmt: skip
    assert list(retention) == ["kind", "name", "retention_supply_set"]


def test_every_option_of_a_strategy_has_a_place() -> None:
    options = {option.lstrip("-") for option in tcl._UPF_STRATEGY_OPTIONS}
    assert set(power.STRATEGY_KEYS) == {"kind", "name"} | options


def _update_report(root: Path):
    return run_update(root, options=BuildOptions(bounded_link=_BOUNDED_LINK))


def _assert_took_incremental_link(report) -> None:
    assert report.full_rebuild_reason is None
    assert report.build is not None
    assert report.build.incremental_link_skipped is None
    assert report.build.incremental_link is True
    assert report.build.bounded_link is _BOUNDED_LINK


def test_flow_fixture_exercises_every_script_edge(flow_project: Path) -> None:
    """Guard the fixture: each cross-file script edge kind (and the SDC upgrade)
    is actually present, so the matrix below cannot pass vacuously."""
    graph = _graph(flow_project)
    kinds = {d["kind"].value for _, _, d in graph.edges(data=True)}
    assert {"constrains", "references_file", "generated_from", "invokes", "test_covers"} <= kinds
    assert any(
        d["attrs"].get("evidence") == "sdc_create_clock" for _, _, d in graph.edges(data=True)
    )
    assert any(d["attrs"].get("cocotb") for _, _, d in graph.edges(data=True))


@pytest.mark.parametrize("edit", [e for _, e in _FLOW_EDITS], ids=[i for i, _ in _FLOW_EDITS])
def test_flow_scripts_take_incremental_link(
    flow_project: Path, edit: Callable[[Path], None]
) -> None:
    edit(flow_project)
    report = _update_report(flow_project)
    _assert_took_incremental_link(report)
    inc_nodes, inc_edges = _signature(_graph(flow_project))
    run_build(flow_project)
    full_nodes, full_edges = _signature(_graph(flow_project))
    assert inc_nodes == full_nodes, f"node mismatch after {edit.__name__}"
    assert inc_edges == full_edges, f"edge mismatch after {edit.__name__}"


def _flow_restore(name: str) -> Callable[[Path], None]:
    def restore(p: Path) -> None:
        (p / name).write_text(_FLOW_FILES[name])

    restore.__name__ = f"restore_{name}"
    return restore


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4])
def test_flow_scripts_incremental_fuzz(tmp_path: Path, seed: int) -> None:
    """Random sequences of flow-script/HDL edits (and restores): every step takes
    the incremental link and stays identical to a fresh full build."""
    import shutil

    rng = random.Random(seed)
    inc = tmp_path / "inc"
    inc.mkdir()
    for name, text in _FLOW_FILES.items():
        (inc / name).write_text(text)
    run_build(inc)
    pool = [e for _, e in _FLOW_EDITS] + [_flow_restore(n) for n in _FLOW_FILES]
    for step in range(8):
        edit = rng.choice(pool)
        try:
            edit(inc)
        except (AssertionError, FileNotFoundError):
            continue  # the edit's anchor text/file is gone after an earlier edit
        report = _update_report(inc)
        if report.up_to_date:
            continue
        _assert_took_incremental_link(report)
        inc_sig = _signature(_graph(inc))

        ref = tmp_path / f"ref_{step}"
        shutil.copytree(inc, ref, ignore=shutil.ignore_patterns(".hdl-kgraph*", "*.db*"))
        run_build(ref)
        ref_sig = _signature(_graph(ref))
        label = f"seed={seed} step={step} edit={edit.__name__}"
        assert inc_sig[0] == ref_sig[0], f"{label}: node mismatch"
        assert inc_sig[1] == ref_sig[1], f"{label}: edge mismatch"


# -- fallbacks that remain (#90): each still records why, and stays identical --


def test_flow_design_with_vhdl_still_falls_back(flow_project: Path) -> None:
    (flow_project / "ent.vhd").write_text(
        "entity ent is end entity;\narchitecture rtl of ent is begin end architecture;\n"
    )
    run_build(flow_project)
    _flow_touch_counter(flow_project)
    report = _update_report(flow_project)
    assert report.build is not None
    assert report.build.incremental_link is False
    assert "VHDL" in (report.build.incremental_link_skipped or "")
    inc = _signature(_graph(flow_project))
    run_build(flow_project)
    assert inc == _signature(_graph(flow_project))


@pytest.mark.parametrize(
    ("mapped", "gone", "left"),
    [
        (False, ["e.vhd"], []),
        (True, ["lib/f.vhd"], ["work"]),
        (True, ["e.vhd"], ["lib_f"]),
        (True, ["e.vhd", "lib/f.vhd"], []),
    ],
    ids=["work", "mapped", "work-beside-mapped", "both"],
)
@pytest.mark.parametrize("edited", [False, True], ids=["", "sv-edit"])
def test_a_library_goes_with_its_last_file(
    tmp_path: Path, mapped: bool, gone: list[str], left: list[str], edited: bool
) -> None:
    """#595: the node of a VHDL library has no file, so none that is removed took it."""
    unit = "entity {0} is end entity;\narchitecture a of {0} is begin end architecture;\n"
    (tmp_path / "t.sv").write_text("module t; endmodule\n")
    (tmp_path / "e.vhd").write_text(unit.format("e"))
    libraries = {}
    if mapped:
        (tmp_path / "lib").mkdir()
        (tmp_path / "lib" / "f.vhd").write_text(unit.format("f"))
        libraries["lib_f"] = tmp_path / "lib"
    options = BuildOptions(bounded_link=_BOUNDED_LINK, vhdl_libraries=libraries)
    run_build(tmp_path, options=options)
    for name in gone:
        (tmp_path / name).unlink()
    if edited:
        (tmp_path / "t.sv").write_text("module t; wire w; endmodule\n")
    report = run_update(tmp_path, options=options)
    assert report.full_rebuild_reason is None and report.build is not None
    assert not report.build.warnings
    updated = _graph(tmp_path)
    nodes = updated.nodes.values()
    assert [node["name"] for node in nodes if node["kind"] is NodeKind.LIBRARY] == left
    run_build(tmp_path, options=options)
    assert _signature(updated) == _signature(_graph(tmp_path))


# -- #180: the per-instance clock analysis survives incremental update --------
#
# The clock summary is refreshed out-of-core on the bounded path and from the
# in-memory graph otherwise; with multi-instance expansion in play both must
# still equal a full build, under edits that create, remove and reshape the
# collapse the expansion resolves.
_FIFO_LEAF = (
    "module cdc_leaf(input logic wr_clk_i, input logic rd_clk_i,\n"
    "                input logic d_i, output logic q_o);\n"
    "  logic wr_q;\n"
    "  always_ff @(posedge wr_clk_i) wr_q <= d_i;\n"
    "  always_ff @(posedge rd_clk_i) q_o <= wr_q;\n"
    "endmodule\n"
)
_FIFO_TOP = (
    "module cdc_top(input logic s_clk, input logic m_clk, input logic d,\n"
    "               output logic q1, output logic q2);\n"
    "  cdc_leaf u_fwd(.wr_clk_i(s_clk), .rd_clk_i(m_clk), .d_i(d), .q_o(q1));\n"
    "  cdc_leaf u_rev(.wr_clk_i(m_clk), .rd_clk_i(s_clk), .d_i(d), .q_o(q2));\n"
    "endmodule\n"
)


def _clock_summary(root: Path) -> str | None:
    return SqliteStore(default_db_path(root)).load_summary("clock_domains")


def _edit_same_clock(p: Path) -> None:
    _replace(p, "top.sv", ".rd_clk_i(s_clk)", ".rd_clk_i(m_clk)")


def _edit_third_instance(p: Path) -> None:
    _replace(
        p,
        "top.sv",
        "endmodule",
        "  cdc_leaf u_3(.wr_clk_i(s_clk), .rd_clk_i(s_clk), .d_i(q1), .q_o());\nendmodule",
    )


def _edit_leaf_body(p: Path) -> None:
    _replace(p, "leaf.sv", "q_o <= wr_q;", "q_o <= ~wr_q;")


def _edit_unrelated(p: Path) -> None:
    (p / "other.sv").write_text(
        "module other(input logic a, output logic y);\n  assign y = a;\nendmodule\n"
    )


@pytest.mark.parametrize(
    "edit",
    [_edit_same_clock, _edit_third_instance, _edit_leaf_body, _edit_unrelated],
    ids=["same-clock", "third-instance", "leaf-body", "unrelated"],
)
def test_incremental_matches_full_multi_instance_clocks(
    tmp_path: Path, edit: Callable[[Path], None]
) -> None:
    (tmp_path / "leaf.sv").write_text(_FIFO_LEAF)
    (tmp_path / "top.sv").write_text(_FIFO_TOP)
    run_build(tmp_path)
    assert json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspect_count"] == 2

    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert json.loads(incremental or "{}")["cdc_analysis"] == "complete"


def test_incremental_matches_full_when_a_testbench_ties_two_clocks(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#180: adding a testbench that ties a DUT's two clock formals to one
    clock must not merge the real top's two clocks, on update as on build."""
    text = (fixtures_dir / "multi_top_tied_clocks.sv").read_text()
    head, sep, tb = text.partition("module tb_tied_dut")
    (tmp_path / "top.sv").write_text(head)
    run_build(tmp_path)
    assert json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspect_count"] == 1

    (tmp_path / "tb.sv").write_text(sep + tb)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert payload["cdc_analysis"] == "complete"
    assert payload["cdc_suspect_count"] == 1


# -- #193: grouped CDC entries and `ifdef alternatives survive update ----------


def _edit_add_top(p: Path) -> None:
    (p / "extra.sv").write_text(
        "module mt_top_d(input logic c1, input logic c2, input logic d, output logic q);\n"
        "  mt_soc u_soc(.core_clk_i(c1), .cpu_clk_i(c2), .en_i(1'b1), .d_i(d), .q_o(q));\n"
        "endmodule\n"
    )


def _edit_drop_alternative(p: Path) -> None:
    # The `else branch goes: the synchronizer the alternatives leaned on is gone.
    _replace(p, "branch.sv", "`else\n    sync_q[0] <= d_i;\n", "")


def _edit_rename_macro(p: Path) -> None:
    _replace(p, "branch.sv", "CDC_DELAY_MODEL", "OTHER_MODEL")


@pytest.mark.parametrize(
    ("edit", "excluded"),
    [
        (_edit_add_top, 2),
        (_edit_drop_alternative, 0),
        (_edit_rename_macro, 2),
        (_edit_unrelated, 2),
    ],
    ids=["add-top", "drop-else-branch", "rename-macro", "unrelated"],
)
def test_incremental_matches_full_grouped_cdc(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], excluded: int
) -> None:
    shutil.copy(fixtures_dir / "cdc_multi_top.sv", tmp_path / "soc.sv")
    shutil.copy(fixtures_dir / "cdc_branch_sync.sv", tmp_path / "branch.sv")
    run_build(tmp_path)
    before = json.loads(_clock_summary(tmp_path) or "{}")
    assert before["conditional_excluded_count"] == 2

    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    after = json.loads(incremental or "{}")
    # With the `else branch gone nothing synchronizes the alternatives, so
    # they count again; a new top adds occurrences, not entries.
    assert after["conditional_excluded_count"] == excluded
    if edit is _edit_add_top:
        assert after["cdc_group_count"] == before["cdc_group_count"]
        assert after["cdc_suspect_count"] == before["cdc_suspect_count"] + 2


# -- #198: clock copies through a continuous assign survive update -------------


def _edit_break_copy(p: Path) -> None:
    # Not ``~w``: an inverted clock is the same clock since #216 (a gate of one
    # clock term). An XOR with data is neither a copy nor a gate.
    _replace(p, "alias.sv", "assign ref_o = w;", "assign ref_o = w ^ d;")


def _edit_copy_into_generate(p: Path) -> None:
    _replace(
        p,
        "alias.sv",
        "assign ref_o = w;",
        "if (1) begin : g_ref\n    assign ref_o = w;\n  end",
    )


def _edit_buffer_body(p: Path) -> None:
    # The buffer's own copy goes; both registers still share ``w`` (through the
    # outer assign), so no crossing appears — but the clock domain changes.
    _replace(p, "alias.sv", "assign o = i;", "assign o = i & 1'b1;")


def _edit_add_sdc(p: Path) -> None:
    (p / "c.sdc").write_text("create_clock -name c -period 5 [get_ports clk]\n")


@pytest.mark.parametrize(
    ("edit", "suspects"),
    [
        (_edit_break_copy, 1),
        (_edit_copy_into_generate, 1),
        (_edit_buffer_body, 0),
        (_edit_add_sdc, 0),
        (_edit_unrelated, 0),
    ],
    ids=["break-copy", "copy-into-generate", "buffer-body", "add-sdc", "unrelated"],
)
def test_incremental_matches_full_assign_clock_alias(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], suspects: int
) -> None:
    shutil.copy(fixtures_dir / "clock_assign_alias.sv", tmp_path / "alias.sv")
    run_build(tmp_path)
    assert json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspect_count"] == 0

    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert json.loads(incremental or "{}")["cdc_suspect_count"] == suspects


_STUB_BRANCH = (
    '  if (PLL_IMPL == "RNM") begin : g_rnm\n'
    "    gs_rnm u_rnm(.ref_clk_i(ref_clk_i), .out_clk_o(out_clk_o));\n"
    "  end else begin : g_stub\n"
    "    gs_stub u_stub(.ref_clk_i(ref_clk_i), .out_clk_o(out_clk_o));\n"
    "  end\n"
)


@pytest.mark.parametrize(
    ("new", "suspects"),
    [
        # The stub becomes unconditional: its copy is followed, the crossing goes.
        ("  gs_stub u_stub(.ref_clk_i(ref_clk_i), .out_clk_o(out_clk_o));\n", 0),
        # Only the real PLL is left in the generate: nothing changes.
        (_STUB_BRANCH.replace("gs_stub u_stub", "gs_rnm u_rnm2"), 1),
    ],
    ids=["stub-unconditional", "stub-removed"],
)
def test_incremental_matches_full_conditional_instance(
    tmp_path: Path, fixtures_dir: Path, new: str, suspects: int
) -> None:
    """#198: a copy in a module instantiated only in a generate branch."""
    shutil.copy(fixtures_dir / "clock_assign_cond_inst.sv", tmp_path / "pll.sv")
    run_build(tmp_path)
    assert json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspect_count"] == 1

    _replace(tmp_path, "pll.sv", _STUB_BRANCH, new)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert json.loads(incremental or "{}")["cdc_suspect_count"] == suspects


# -- #196/#197: clock pairs and listed paths survive update ---------------------


def _edit_reuse_add_top(p: Path) -> None:
    shutil.copy(p / "_extra.sv.txt", p / "extra.sv")


def _edit_reuse_add_tb(p: Path) -> None:
    shutil.copy(p / "_tb.sv.txt", p / "tb.sv")


def _edit_reuse_rewire(p: Path) -> None:
    # The SoC's lone FIFO changes clock pair: a pair goes, another grows.
    _replace(
        p, "reuse.sv", ".wr_clk_i(z_clk), .rd_clk_i(x_clk)", ".wr_clk_i(x_clk), .rd_clk_i(y_clk)"
    )


@pytest.mark.parametrize(
    "edit",
    [_edit_reuse_add_top, _edit_reuse_add_tb, _edit_reuse_rewire, _edit_unrelated],
    ids=["add-top", "add-testbench", "rewire", "unrelated"],
)
@pytest.mark.parametrize("tops", [[], ["rp_bank"]], ids=["no-top", "configured-top"])
def test_incremental_matches_full_clock_pairs(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], tops: list[str]
) -> None:
    shutil.copy(fixtures_dir / "cdc_reuse.sv", tmp_path / "reuse.sv")
    # Kept under a non-HDL name until the edit puts them in the design.
    shutil.copy(fixtures_dir / "cdc_reuse_extra.sv", tmp_path / "_extra.sv.txt")
    shutil.copy(fixtures_dir / "cdc_reuse_tb.sv", tmp_path / "_tb.sv.txt")
    options = BuildOptions(top=tops)
    run_build(tmp_path, options=options)
    assert json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspects"][0]["clock_pairs"]

    edit(tmp_path)
    run_update(tmp_path, options=BuildOptions(top=tops, bounded_link=_BOUNDED_LINK))
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path, options=options)
    assert incremental == _clock_summary(tmp_path)


# -- #203: the reason a crossing is unsynchronized survives update -------------


def _edit_register_irq(p: Path) -> None:
    _replace(
        p, "reason.sv", "assign irq_o = en & pend;", "always_ff @(posedge clk) irq_o <= en & pend;"
    )


def _edit_glitchy_irq(p: Path) -> None:
    _replace(p, "reason.sv", "assign irq_o = en & pend;", "assign irq_o = en | pend;")


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        (_edit_register_irq, None),
        (_edit_glitchy_irq, "logic_before_sync"),
        (_edit_unrelated, "logic_before_sync"),
    ],
    ids=["register-irq", "change-logic", "unrelated"],
)
def test_incremental_matches_full_unsync_reason(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], why: str | None
) -> None:
    shutil.copy(fixtures_dir / "cdc_unsync_reason.sv", tmp_path / "reason.sv")
    shutil.copy(fixtures_dir / "sync_negative.sv", tmp_path / "negative.sv")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    entries = json.loads(incremental or "{}")["cdc_suspects"]
    assert {e["signal_name"]: e.get("why") for e in entries}["irq_o"] == why


# -- #213: crossings behind several combinational processes, on update ---------


def _edit_comb_deeper(p: Path) -> None:
    _replace(
        p,
        "depth.sv",
        "  assign irq = |masked;",
        "  logic m2;\n  assign m2 = ~masked;\n  assign irq = ~|m2;",
    )


def _edit_comb_shallower(p: Path) -> None:
    _replace(
        p,
        "depth.sv",
        "  assign masked = src_q & mask;\n  assign irq = |masked;",
        "  assign irq = |(src_q & mask);",
    )


def _edit_comb_registered(p: Path) -> None:
    _replace(
        p, "depth.sv", "  assign irq3 = |flipped;", "  always_ff @(posedge clk_a) irq3 <= |flipped;"
    )


def _edit_comb_break_loop(p: Path) -> None:
    _replace(p, "depth.sv", "  assign la = src_q | lb;", "  assign la = d | lb;")


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        (
            _edit_comb_deeper,
            {"irq": "logic_before_sync", "irq3": "logic_before_sync", "lb": "logic_before_sync"},
        ),
        (
            _edit_comb_shallower,
            {"irq": "logic_before_sync", "irq3": "logic_before_sync", "lb": "logic_before_sync"},
        ),
        (
            _edit_comb_registered,
            {"irq": "logic_before_sync", "irq3": None, "lb": "logic_before_sync"},
        ),
        (_edit_comb_break_loop, {"irq": "logic_before_sync", "irq3": "logic_before_sync"}),
        (
            _edit_unrelated,
            {"irq": "logic_before_sync", "irq3": "logic_before_sync", "lb": "logic_before_sync"},
        ),
    ],
    ids=["deeper", "shallower", "registered", "break-loop", "unrelated"],
)
def test_incremental_matches_full_comb_depth(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], why: dict[str, str | None]
) -> None:
    shutil.copy(fixtures_dir / "cdc_comb_depth.sv", tmp_path / "depth.sv")
    shutil.copy(fixtures_dir / "cdc_unsync_reason.sv", tmp_path / "reason.sv")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    entries = json.loads(incremental or "{}")["cdc_suspects"]
    got = {
        e["signal_name"]: e.get("why")
        for e in entries
        if e["signal_name"] not in ("irq_o", "raw_q", "soft_rst_q", "sel_n")
    }
    assert got == why


# -- #210: per-top copies of one clock fold, on update as on build -------------


def _edit_fold_add_tb(p: Path) -> None:
    shutil.copy(p / "_tb.sv.txt", p / "tb.sv")


def _edit_fold_drop_tb(p: Path) -> None:
    (p / "tb.sv").unlink()


def _edit_fold_tb_register(p: Path) -> None:
    # The second testbench clocks a register of its own on sys_clk: its copy
    # no longer clocks exactly the SoC's processes, so it unfolds.
    _replace(
        p,
        "tb.sv",
        "  cf_soc u_soc",
        "  logic mon_q;\n  always_ff @(posedge sys_clk) mon_q <= d;\n  cf_soc u_soc",
    )


def _folded(payload: str | None) -> dict[str, int]:
    domains = json.loads(payload or "{}")["domains"]
    return {d["clock"]: len(d["declarations"]) for d in domains if "declarations" in d}


@pytest.mark.parametrize(
    ("edit", "start", "folded"),
    [
        (_edit_fold_add_tb, False, {"io_clk_i": 3, "sys_clk": 2}),
        (_edit_fold_drop_tb, True, {"io_clk_i": 2}),
        (_edit_fold_tb_register, True, {"io_clk_i": 3}),
        (_edit_unrelated, True, {"io_clk_i": 3, "sys_clk": 2}),
    ],
    ids=["add-testbench", "drop-testbench", "testbench-register", "unrelated"],
)
def test_incremental_matches_full_folded_clocks(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    start: bool,
    folded: dict[str, int],
) -> None:
    shutil.copy(fixtures_dir / "clock_fold_tops.sv", tmp_path / "tops.sv")
    tb = fixtures_dir / "clock_fold_tops_tb.sv"
    shutil.copy(tb, tmp_path / ("tb.sv" if start else "_tb.sv.txt"))
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert _folded(incremental) == folded


# -- #212: resets classified by structure; skipped processes reported ---------


def _edit_rename_reset(p: Path) -> None:
    # A name the old rule misread as a clock, in place of one it always knew.
    text = (p / "rst.sv").read_text().replace("rst_tck_n", "rst_jtag_n")
    (p / "rst.sv").write_text(text)


def _edit_make_one_clock(p: Path) -> None:
    _replace(p, "two.sv", "@(posedge clk_a or posedge clk_b) q", "@(posedge clk_a) q")


def _edit_make_two_clocks(p: Path) -> None:
    # Without the if-template and with no reset-like name, `init_q` is a
    # second clock candidate: the process becomes ambiguous.
    _replace(p, "rst.sv", "if (init_q == 1'b0) a_q <= 1'b0;\n    else a_q <= d;", "a_q <= d;")


@pytest.mark.parametrize(
    ("edit", "analysis", "skipped"),
    [
        (_edit_rename_reset, "partial", 1),
        (_edit_make_one_clock, "complete", 0),
        (_edit_make_two_clocks, "partial", 2),
        (_edit_unrelated, "partial", 1),
    ],
    ids=["rename-reset", "one-clock", "untested-reset", "unrelated"],
)
def test_incremental_matches_full_reset_structure(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], analysis: str, skipped: int
) -> None:
    shutil.copy(fixtures_dir / "reset_domain_word.sv", tmp_path / "rst.sv")
    shutil.copy(fixtures_dir / "two_clock_process.sv", tmp_path / "two.sv")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert payload["cdc_analysis"] == analysis
    assert payload.get("ambiguous_process_count", 0) == skipped


# -- #226: a synchronous bus-protocol reset across update ----------------------


def _edit_presetn_to_data_name(p: Path) -> None:
    # The same net under a name the rule does not read as a reset: it becomes
    # data again, takes sys_clk through both processes and crosses twice.
    f = p / "apb.sv"
    f.write_text(f.read_text().replace("presetn", "pgo"))


@pytest.mark.parametrize(
    ("edit", "suspects"),
    [(_edit_presetn_to_data_name, 3), (_edit_unrelated, 1)],
    ids=["rename-to-data", "unrelated"],
)
def test_incremental_matches_full_protocol_reset(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], suspects: int
) -> None:
    shutil.copy(fixtures_dir / "resets" / "apb_sync_reset.sv", tmp_path / "apb.sv")
    run_build(tmp_path)
    assert json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspect_count"] == 1
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert json.loads(incremental or "{}")["cdc_suspect_count"] == suspects


# -- #216: gated clocks join their source's domain across update ----------------


def _edit_gate_two_clocks(p: Path) -> None:
    # g_and becomes a gate of two clocks: its own domain, and g2 (gated from
    # it) follows it there.
    _replace(p, "gated.sv", "assign g_and = clk_a & en_q;", "assign g_and = clk_a & clk_b;")


def _edit_icg_body_mux(p: Path) -> None:
    # The ICG module's gate becomes a mux: gclk_a / gclk_b are their own domains, and
    # g_ifdef is with GT_USE_CELL (#689).
    _replace(p, "gated.sv", "assign gclk = clk & en_latch;", "assign gclk = en_latch ? clk : 1'b0;")


def _edit_alt_agree(p: Path) -> None:
    # The generate arms now agree on the source: g_alt joins clk_a.
    _replace(p, "gated.sv", "assign g_alt = clk_b & en_q;", "assign g_alt = clk_a & ~en_q;")


@pytest.mark.parametrize(
    ("edit", "suspects"),
    [
        (_edit_gate_two_clocks, 9),
        (_edit_icg_body_mux, 9),
        (_edit_alt_agree, 6),
        (_edit_unrelated, 7),
    ],
    ids=["two-clock-gate", "icg-mux", "alternatives-agree", "unrelated"],
)
def test_incremental_matches_full_gated_clocks(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], suspects: int
) -> None:
    shutil.copy(fixtures_dir / "clocks" / "clock_gated.sv", tmp_path / "gated.sv")
    run_build(tmp_path)
    assert json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspect_count"] == 7
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert json.loads(incremental or "{}")["cdc_suspect_count"] == suspects


# -- #218: async FIFO memories, on update as on build --------------------------


def _edit_fifo_sync_one_stage(p: Path) -> None:
    # The pointer synchronizer, in another file, loses its second stage.
    _replace(p, "sync.sv", "for (int i = 1; i < STAGES; i++) sync_q[i] <= sync_q[i-1];", "")
    _replace(p, "sync.sv", "parameter int STAGES = 2", "parameter int STAGES = 1")


def _edit_fifo_read_index(p: Path) -> None:
    # The forward FIFO reads at the write pointer.
    _replace(p, "fifo.sv", "mem_q[rd_bin_q[ADDR_W-1:0]]", "mem_q[wr_bin_q[ADDR_W-1:0]]")


def _edit_fifo_reader_logic(p: Path) -> None:
    _replace(p, "fifo.sv", "b_sum_q <= b_sum_q + fwd_data;", "b_sum_q <= fwd_data;")


@pytest.mark.parametrize(
    ("edit", "kinds"),
    [
        (_edit_fifo_sync_one_stage, set()),
        (_edit_fifo_read_index, set()),
        (_edit_fifo_reader_logic, {"async_fifo"}),
        (_edit_unrelated, {"async_fifo"}),
    ],
    ids=["sync-one-stage", "read-index", "reader-logic", "unrelated"],
)
def test_incremental_matches_full_async_fifo(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], kinds: set[str]
) -> None:
    shutil.copy(fixtures_dir / "async_fifo" / "sync_async_fifo_soc.sv", tmp_path / "fifo.sv")
    shutil.copy(fixtures_dir / "async_fifo" / "sync_async_fifo_sync.sv", tmp_path / "sync.sv")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    entries = json.loads(incremental or "{}")["cdc_suspects"]
    data = [e for e in entries if e["signal_name"] in ("fwd_data", "rev_data")]
    assert data
    assert {(e.get("synchronizer") or {}).get("kind") for e in data} - {None} == kinds


# -- #570: a bus through one synchronizer module per bit, on update -------------

_SECOND_BIT = "sync1 u1 (.clk(cb), .d(q[1]), .q(r[1]));"


@pytest.mark.parametrize(
    ("before", "after", "kind"),
    [
        ("", _SECOND_BIT, "multi_bit_n_flop"),
        (_SECOND_BIT, "", "n_flop"),
        (_SECOND_BIT, _SECOND_BIT.replace("q[1]", "q[0]"), "n_flop"),
        ("", _SECOND_BIT.replace("cb", "ca"), "n_flop"),
    ],
    ids=["added", "removed", "same-bit", "other-clock"],
)
def test_incremental_matches_full_bit_synchronizers(
    tmp_path: Path, fixtures_dir: Path, before: str, after: str, kind: str
) -> None:
    shutil.copy(fixtures_dir / "cdc_bit_synchronizers" / "cells.sv", tmp_path)
    top = (
        "module top (input logic ca, cb, input logic [3:0] d, output logic [3:0] r);\n"
        "  logic [3:0] q;\n  always_ff @(posedge ca) q <= d;\n"
        "  sync1 u0 (.clk(cb), .d(q[0]), .q(r[0]));\n  {}\nendmodule\n"
    )
    (tmp_path / "top.sv").write_text(top.format(before))
    run_build(tmp_path)
    (tmp_path / "top.sv").write_text(top.format(after))
    _assert_incremental_matches_full(tmp_path, "bit synchronizers")
    entries = json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspects"]
    assert {(e["synchronizer"] or {}).get("kind") for e in entries} == {kind}


# -- #224: bit/part-select actuals as directed links, on update ----------------


def _split_bitsel(fixtures_dir: Path, root: Path) -> None:
    """bitsel_sync.sv with its synchronizer module in a file of its own."""
    text = (fixtures_dir / "bitselect" / "bitsel_sync.sv").read_text()
    start = text.index("module bs_sync ")
    end = text.index("endmodule", start) + len("endmodule\n")
    (root / "sync.sv").write_text(text[start:end])
    (root / "top.sv").write_text(text[:start] + text[end:])


def _edit_select_dynamic(p: Path) -> None:
    _replace(p, "top.sv", ".q_o(x[s])", ".q_o(x[src_q[0]])")


def _edit_select_constant(p: Path) -> None:
    _replace(p, "top.sv", ".q_o(x[s])", ".q_o(x[0])")


def _edit_rename_sync_port(p: Path) -> None:
    _replace(p, "sync.sv", "output logic q_o", "output logic q2_o")
    _replace(p, "sync.sv", "q_o <= meta_q;", "q2_o <= meta_q;")


def _edit_param_to_signal(p: Path) -> None:
    _replace(p, "top.sv", "  logic [1:0] z;\n", "  logic [1:0] z;\n  logic W;\n")


@pytest.mark.parametrize(
    ("edit", "any_c"),
    [
        # Followed as an expression (#520): the index is read too.
        (_edit_select_dynamic, {"clk_a", "clk_b"}),
        (_edit_select_constant, {"clk_b"}),
        (_edit_rename_sync_port, set()),
        (_edit_param_to_signal, {"clk_b"}),
        (_edit_unrelated, {"clk_b"}),
    ],
    ids=["dynamic", "constant", "rename-port", "param-to-signal", "unrelated"],
)
def test_incremental_matches_full_bit_select_links(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], any_c: set[str]
) -> None:
    _split_bitsel(fixtures_dir, tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    entries = json.loads(incremental or "{}")["cdc_suspects"]
    # x_any (logic of x read in clk_c) crosses only while the port drives x:
    # from clk_b, by its name there: bs_sync is analysed per instance (#656).
    assert {e["driver_domain"] for e in entries if e["signal_name"] == "x_any"} == any_c


# -- #223: SDC create_clock evidence resolved per instance path -----------------


def _edit_sdc_on_sck(p: Path) -> None:
    _replace(p, "c.sdc", "[get_ports clk_pin]", "[get_ports sck]")


def _edit_drop_sck_stage(p: Path) -> None:
    # stage is then clocked by clk in its only instance: promoted.
    _replace(p, "top.sv", "  stage u_stage_sck (.c(sck), .pre(pre), .d(d), .q(q_sck));\n", "")


def _edit_tick_not_shared(p: Path) -> None:
    _replace(p, "top.sv", ".d_i(tick)", ".d_i(d)")


def _edit_drop_sdc(p: Path) -> None:
    (p / "c.sdc").unlink()


def _sdc_evidence(root: Path) -> set[tuple[str, str]]:
    """``(module of the process, clock name)`` of every SDC-promoted CLOCKED_BY edge."""
    graph = _graph(root)
    return {
        (graph.nodes[u]["qualified_name"].split(".")[0], graph.nodes[v]["name"])
        for u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CLOCKED_BY and d["attrs"].get("evidence") == "sdc_create_clock"
    }


_SDC_BASE = {("sync2", "clk"), ("sdc_shared_top", "clk")}


@pytest.mark.parametrize(
    ("edit", "promoted"),
    [
        # sck clocks only stage, whose other instance is on clk: nothing.
        (_edit_sdc_on_sck, set()),
        (_edit_drop_sck_stage, _SDC_BASE | {("stage", "c")}),
        (_edit_tick_not_shared, _SDC_BASE),
        (_edit_drop_sdc, set()),
        (_edit_unrelated, _SDC_BASE),
    ],
    ids=["sdc-on-sck", "drop-sck-stage", "tick-not-shared", "drop-sdc", "unrelated"],
)
def test_incremental_matches_full_sdc_per_instance(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], promoted: set
) -> None:
    """#223: update == build while edits move the per-instance SDC verdicts."""
    src = fixtures_dir / "sdc_instances"
    shutil.copy(src / "sdc_shared_formal.sv", tmp_path / "top.sv")
    shutil.copy(src / "sdc_shared_formal.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    assert _sdc_evidence(tmp_path) == _SDC_BASE
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    assert _sdc_evidence(tmp_path) == promoted
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)


# -- #262: SDC exceptions reach only the instances their path names -----------


def _edit_endpoint_to_u1(p: Path) -> None:
    _replace(p, "c.sdc", "[get_pins u0/src_q]", "[get_pins u1/src_q]")


def _edit_endpoint_glob(p: Path) -> None:
    _replace(p, "c.sdc", "[get_pins u0/src_q]", "[get_pins u*/src_q]")


def _edit_u1_same_clock(p: Path) -> None:
    # u1 then captures on cb too: no collapse, but u0's endpoint names one of
    # the two instances xsub would be analysed once for, so xsub is expanded
    # for the SDC (#279): u0's crossing suppressed, u1's listed.
    _replace(p, "top.sv", ".clk_b(cc), .d(d), .q(q1)", ".clk_b(cb), .d(d), .q(q1)")


def _edit_drop_exc_sdc(p: Path) -> None:
    (p / "c.sdc").unlink()


def _listed_src_q(root: Path) -> list[tuple[str, ...]]:
    """The reader instances of the listed (not declared safe) src_q suspects."""
    entries = json.loads(_clock_summary(root) or "{}").get("cdc_suspects", [])
    return sorted(
        tuple(e.get("instances") or ([e["reader_instance"]] if e.get("reader_instance") else []))
        for e in entries
        if e["signal_name"] == "src_q"
    )


@pytest.mark.parametrize(
    ("edit", "listed"),
    [
        (_edit_endpoint_to_u1, [("xtop.u0",)]),
        (_edit_endpoint_glob, []),
        (_edit_u1_same_clock, [("xtop.u1",)]),
        (_edit_drop_exc_sdc, [("xtop.u0", "xtop.u1")]),
        (_edit_unrelated, [("xtop.u1",)]),
    ],
    ids=["endpoint-to-u1", "endpoint-glob", "u1-same-clock", "drop-sdc", "unrelated"],
)
def test_incremental_matches_full_sdc_exceptions(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], listed: list
) -> None:
    """#262: update == build while edits move the per-instance exception verdicts."""
    src = fixtures_dir / "sdc_exceptions"
    shutil.copy(src / "sdc_exc.sv", tmp_path / "top.sv")
    shutil.copy(src / "sdc_exc.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    assert _listed_src_q(tmp_path) == [("xtop.u1",)]
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert _listed_src_q(tmp_path) == listed


# -- #279: SDC clocks naming one instance of a clock-making module ------------


def _edit_constrain_u1(p: Path) -> None:
    text = (p / "c.sdc").read_text()
    other = text.replace("u0/", "u1/").replace("a0", "b0").replace("a1", "b1")
    (p / "c.sdc").write_text(text + other)


def _edit_glob_instances(p: Path) -> None:
    _replace(p, "c.sdc", "u0/u_mmcm/CLKOUT0", "u*/u_mmcm/CLKOUT0")
    _replace(p, "c.sdc", "u0/u_mmcm/CLKOUT1", "u*/u_mmcm/CLKOUT1")


def _edit_drop_inst_sdc(p: Path) -> None:
    (p / "c.sdc").unlink()


def _edit_third_btop(p: Path) -> None:
    _replace(p, "top.sv", "  btop u1(", "  btop u2(.clk_in(ca), .d(d), .q());\n  btop u1(")


def _dq_entries(root: Path) -> list[tuple[tuple[str, ...], bool]]:
    entries = json.loads(_clock_summary(root) or "{}").get("cdc_suspects", [])
    return sorted(
        (tuple(e.get("instances") or ()), bool(e.get("declared_async")))
        for e in entries
        if e["signal_name"] == "dq"
    )


@pytest.mark.parametrize(
    ("edit", "listed"),
    [
        (_edit_constrain_u1, [(("t2.u0", "t2.u1"), True)]),
        (_edit_glob_instances, [((), True)]),
        (_edit_drop_inst_sdc, [((), False)]),
        (_edit_third_btop, [(("t2.u0",), True), (("t2.u1", "t2.u2"), False)]),
    ],
    ids=["constrain-u1", "glob", "drop-sdc", "third-instance"],
)
def test_incremental_matches_full_sdc_instance_clocks(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], listed: list
) -> None:
    """#279: update == build while edits move the SDC-driven expansion."""
    src = fixtures_dir / "sdc_instance_clocks"
    shutil.copy(src / "inst_clk.sv", tmp_path / "top.sv")
    shutil.copy(src / "u0.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    assert _dq_entries(tmp_path) == [(("t2.u0",), True), (("t2.u1",), False)]
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert _dq_entries(tmp_path) == listed


# -- #296: which SDC objects expand a module, on update as on build ----------


def _edit_add_guard_port(p: Path) -> None:
    # The guard now holds: the clock is read and btop expanded.
    _replace(
        p, "top.sv", "module t2(input logic ca, cb, d,", "module t2(input logic ca, cb, d, nosuch,"
    )


def _contexts_of(root: Path) -> list[str]:
    payload = json.loads(_clock_summary(root) or "{}")
    return [row["module"] for row in payload.get("instance_contexts", [])]


@pytest.mark.parametrize(
    ("edit", "contexts"),
    [(_edit_add_guard_port, ["btop"]), (_edit_unrelated, [])],
    ids=["guard-holds", "unrelated"],
)
def test_incremental_matches_full_guarded_expansion(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], contexts: list[str]
) -> None:
    """#296: an object under a failed guard expands nothing, until it holds."""
    src = fixtures_dir / "sdc_expansion_gaps"
    shutil.copy(src / "inst_clk.sv", tmp_path / "top.sv")
    shutil.copy(src / "guard.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    assert _contexts_of(tmp_path) == []
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert _contexts_of(tmp_path) == contexts


def _edit_case_glob(p: Path) -> None:
    _replace(p, "c.sdc", "u0/sel", "u*/sel")


def _edit_case_u1(p: Path) -> None:
    _replace(p, "c.sdc", "u0/sel", "u1/sel")


def _edit_third_cmux(p: Path) -> None:
    _replace(
        p,
        "top.sv",
        "  cmux u1(",
        "  cmux u2(.ca(ca), .cb(cb), .cfg(cfg), .d(d), .q());\n  cmux u1(",
    )


def _m_entries(root: Path) -> list[tuple[str, ...]]:
    entries = json.loads(_clock_summary(root) or "{}").get("cdc_suspects", [])
    return sorted(tuple(e.get("instances") or ()) for e in entries if e["signal_name"] == "m")


@pytest.mark.parametrize(
    ("edit", "listed"),
    [
        (_edit_case_glob, []),
        (_edit_case_u1, [("ctop.u0",)]),
        (_edit_drop_inst_sdc, [()]),
        (_edit_third_cmux, [("ctop.u1", "ctop.u2")]),
    ],
    ids=["glob", "u1", "drop-sdc", "third-instance"],
)
def test_incremental_matches_full_instance_case_analysis(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], listed: list
) -> None:
    """#296: update == build while edits move a case analysis on one instance."""
    src = fixtures_dir / "sdc_expansion_gaps"
    shutil.copy(src / "case_mux.sv", tmp_path / "top.sv")
    shutil.copy(src / "case_u0.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    assert _m_entries(tmp_path) == [("ctop.u1",)]
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert _m_entries(tmp_path) == listed


def _edit_constrain_ev_u1(p: Path) -> None:
    (p / "c.sdc").write_text(
        (p / "c.sdc").read_text() + "create_clock -name b0 -period 7 [get_nets u1/clk_out0]\n"
    )


def _clk_out0_confidence(root: Path) -> list[float]:
    g = _graph(root)
    return [
        d["confidence"]
        for _u, v, d in g.edges(data=True)
        if d["kind"] is EdgeKind.CLOCKED_BY and g.nodes[v]["name"] == "clk_out0"
    ]


@pytest.mark.parametrize(
    ("edit", "confidence"),
    [(_edit_constrain_ev_u1, [1.0]), (_edit_drop_inst_sdc, [0.4]), (_edit_unrelated, [0.4])],
    ids=["constrain-u1", "drop-sdc", "unrelated"],
)
def test_incremental_matches_full_instance_clock_evidence(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], confidence: list[float]
) -> None:
    """#296: the #223 promotion per instance, on update as on build."""
    src = fixtures_dir / "sdc_expansion_gaps"
    shutil.copy(src / "ev_clk.sv", tmp_path / "top.sv")
    shutil.copy(src / "ev_u0.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    assert _clk_out0_confidence(tmp_path) == [0.4]
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    assert _clk_out0_confidence(tmp_path) == confidence


# -- #222: nets tied by SDC set_case_analysis, on update as on build -----------


def _edit_tie_register_net(p: Path) -> None:
    _replace(p, "c.sdc", "[get_pins u_dft/scan_mode_o]", "[get_nets u_dft/tap_scan]")


def _edit_untie(p: Path) -> None:
    _replace(p, "c.sdc", "set_case_analysis 0", "set_case_analysis rising")


def _edit_drop_case_sdc(p: Path) -> None:
    (p / "c.sdc").unlink()


def _edit_unmask_key(p: Path) -> None:
    # The key no longer goes through the scan-mode mask: nothing to hide.
    _replace(p, "top.sv", "key_i & {8{~scan_mode_i}}", "key_i")


@pytest.mark.parametrize(
    ("edit", "listed", "hidden"),
    [
        (_edit_tie_register_net, {"dbg_eff"}, 2),
        (_edit_untie, {"key_eff", "scan_mode_i", "dbg_eff"}, 0),
        (_edit_drop_case_sdc, {"key_eff", "scan_mode_i", "dbg_eff"}, 0),
        (_edit_unmask_key, {"scan_mode_i", "dbg_eff"}, 0),
        (_edit_unrelated, {"scan_mode_i", "dbg_eff"}, 1),
    ],
    ids=["tie-register-net", "untie", "drop-sdc", "unmask-key", "unrelated"],
)
def test_incremental_matches_full_case_analysis(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], listed: set, hidden: int
) -> None:
    """#222: update == build while edits move what the case analysis hides."""
    src = fixtures_dir / "case_analysis"
    shutil.copy(src / "case_scan.sv", tmp_path / "top.sv")
    shutil.copy(src / "case_scan.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    assert json.loads(_clock_summary(tmp_path) or "{}")["static_suppressed_count"] == 1
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {e["signal_name"] for e in payload["cdc_suspects"]} == listed
    assert payload.get("static_suppressed_count", 0) == hidden


# -- #236: a mux with a tied select, on update as on build ----------------------


def _edit_tie_to_1(p: Path) -> None:
    _replace(p, "c.sdc", "set_case_analysis 0", "set_case_analysis 1")


def _edit_mux_select(p: Path) -> None:
    # The ?: mux no longer selects on the tied bit: both operands are read.
    _replace(
        p, "top.sv", "assign y = scan_mode ? scan_d : func_d;", "assign y = e ? scan_d : func_d;"
    )


def _edit_dft_in_its_own_file(p: Path) -> None:
    # The DFT block moves to a file of its own: the facts of the muxes in
    # top.sv are reused as they were.
    text = (p / "top.sv").read_text()
    head, sep, rest = text.partition("module tm_top")
    (p / "dft.sv").write_text(head)
    (p / "top.sv").write_text(sep + rest)


@pytest.mark.parametrize(
    ("edit", "listed", "hidden"),
    [
        (_edit_tie_to_1, {"y", "z", "t", "w", "rst_n"}, 3),
        (_edit_mux_select, {"y", "z", "t"}, 4),
        (_edit_drop_case_sdc, {"y", "z", "t", "w", "rst_n"}, 0),
        (_edit_dft_in_its_own_file, {"y", "z", "t"}, 5),
        (_edit_unrelated, {"y", "z", "t"}, 5),
    ],
    ids=["tie-to-1", "mux-select", "drop-sdc", "dft-own-file", "unrelated"],
)
def test_incremental_matches_full_tied_mux(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], listed: set, hidden: int
) -> None:
    """#236: update == build while edits move what the tied select hides."""
    src = fixtures_dir / "tied_mux"
    shutil.copy(src / "tied_mux.sv", tmp_path / "top.sv")
    shutil.copy(src / "tied_mux.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    assert json.loads(_clock_summary(tmp_path) or "{}")["static_suppressed_count"] == 5
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {e["signal_name"] for e in payload["cdc_suspects"]} == listed
    assert payload.get("static_suppressed_count", 0) == hidden


# -- #225: reset-domain crossings, on update as on build -----------------------


def _edit_rdc_drop_raw_flop(p: Path) -> None:
    # rd_raw's flop now uses the synchronized reset: no crossing left there.
    _replace(
        p,
        "rdc.sv",
        "always_ff @(posedge clk_b or negedge soft_rst_q) if (!soft_rst_q) r <= 1'b0;",
        "always_ff @(posedge clk_b or negedge rst_b_n) if (!rst_b_n) r <= 1'b0;",
    )


def _edit_rdc_sync_one_stage(p: Path) -> None:
    # The shared synchronizer, in another file, loses its second stage: every
    # instance's flops are now raw users of the foreign reset.
    _replace(p, "sync.sv", "q2 <= q1;", "q2 <= 1'b1;")


def _split_rdc(fixtures_dir: Path, root: Path) -> None:
    """rdc_sync.sv with its synchronizer module in a file of its own."""
    text = (fixtures_dir / "rdc" / "rdc_sync.sv").read_text()
    start = text.index("module rd_rst_sync ")
    end = text.index("endmodule", start) + len("endmodule\n")
    (root / "sync.sv").write_text(text[start:end])
    (root / "rdc.sv").write_text(text[:start] + text[end:])


@pytest.mark.parametrize(
    ("edit", "launchers"),
    [
        (
            _edit_rdc_drop_raw_flop,
            {"rd_after_sync", "rd_deep", "rd_inline", "rd_rst_sync", "rd_wrong_domain"},
        ),
        (
            _edit_rdc_sync_one_stage,
            {
                "rd_after_sync",
                "rd_deep",
                "rd_inline",
                "rd_raw",
                "rd_rst_sync",
                "rd_synced",
                "rd_two_inst",
                "rd_wrong_domain",
            },
        ),
        (
            _edit_unrelated,
            {"rd_after_sync", "rd_deep", "rd_inline", "rd_raw", "rd_rst_sync", "rd_wrong_domain"},
        ),
    ],
    ids=["drop-raw-flop", "sync-one-stage", "unrelated"],
)
def test_incremental_matches_full_reset_domain_crossings(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], launchers: set[str]
) -> None:
    _split_rdc(fixtures_dir, tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    entries = json.loads(incremental or "{}").get("rdc_crossings", [])
    assert {n.split(".")[0] for e in entries for n in e["launchers"]} == launchers


# -- #238: synchronous resets, multi-clock processes, SDC exceptions, on update -


def _edit_sr_shallow(p: Path) -> None:
    # sr_d2's reset loses a process: one deep, it is the CDC report's now.
    _replace(p, "sr.sv", "assign core_rst_n = w1 & m3;", "assign core_rst_n = soft_q & m3;")


def _edit_sr_resync(p: Path) -> None:
    # sr_d3's launcher moves to clk_b: no crossing left there.
    _replace(
        p,
        "sr.sv",
        "always_ff @(posedge clk_a) soft_q <= req;\n  logic w1, w2;",
        "always_ff @(posedge clk_b) soft_q <= req;\n  logic w1, w2;",
    )


def _edit_sr_sdc(p: Path) -> None:
    # Declare clk_a / clk_b asynchronous: with `[cdc] async_groups = "all"`
    # both sync-reset crossings are suppressed; by default (#276) they stay
    # listed, marked `declared_async`.
    (p / "c.sdc").write_text(
        "create_clock -name clk_a -period 10 [get_ports clk_a]\n"
        "create_clock -name clk_b -period 7 [get_ports clk_b]\n"
        "set_clock_groups -asynchronous -group {clk_a} -group {clk_b}\n"
    )


@pytest.mark.parametrize(
    ("edit", "launchers", "suppressed", "async_groups", "declared"),
    [
        (_edit_sr_shallow, {"sr_d3", "mc_flop", "mc_launch"}, 0, "synchronized", 0),
        (_edit_sr_resync, {"sr_d2", "mc_flop", "mc_launch"}, 0, "synchronized", 0),
        # sr_d2, sr_d3 and the clk_a -> clk_b halves of mc_launch and mc_flop.
        (_edit_sr_sdc, {"mc_flop", "mc_launch"}, 4, "all", 0),
        # #276: the same crossings stay listed, marked `declared_async`.
        (_edit_sr_sdc, {"sr_d2", "sr_d3", "mc_flop", "mc_launch"}, 0, "synchronized", 4),
        (_edit_unrelated, {"sr_d2", "sr_d3", "mc_flop", "mc_launch"}, 0, "synchronized", 0),
    ],
    ids=["shallower", "resync", "sdc-groups-all", "sdc-groups", "unrelated"],
)
def test_incremental_matches_full_sync_resets(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    launchers: set[str],
    suppressed: int,
    async_groups: str,
    declared: int,
) -> None:
    shutil.copy(fixtures_dir / "rdc_sync" / "sync_reset.sv", tmp_path / "sr.sv")
    shutil.copy(fixtures_dir / "rdc_sync" / "multi_clock.sv", tmp_path / "mc.sv")
    run_build(tmp_path, options=BuildOptions(async_groups=async_groups))
    edit(tmp_path)
    run_update(
        tmp_path, options=BuildOptions(async_groups=async_groups, bounded_link=_BOUNDED_LINK)
    )
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path, options=BuildOptions(async_groups=async_groups))
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    entries = payload.get("rdc_crossings", [])
    assert {n.split(".")[0] for e in entries for n in e["launchers"]} == launchers
    assert payload.get("rdc_suppressed_count", 0) == suppressed
    assert payload["rdc_ambiguous_count"] == 2 + (declared and 2)
    marked = [e for e in entries if e.get("declared_async")]
    assert sum(e["launcher_count"] for e in marked) == declared


# -- #252: a reset synchronizer renamed by a plain assign, on update ----------


def _split_rdc_alias(fixtures_dir: Path, root: Path) -> None:
    """rdc_alias.sv with the ra_sync synchronizer module in a file of its own."""
    text = (fixtures_dir / "rdc_alias" / "rdc_alias.sv").read_text()
    start = text.index("module ra_sync ")
    end = text.index("endmodule", start) + len("endmodule\n")
    (root / "sync.sv").write_text(text[start:end])
    (root / "top.sv").write_text(text[:start] + text[end:])


def _edit_ra_sync_one_stage(p: Path) -> None:
    # The renamed synchronizer, in another file, loses its second stage.
    _replace(p, "sync.sv", "s2 <= s1;", "s2 <= 1;")


def _edit_ra_second_rename(p: Path) -> None:
    # ra_alias's renamed net gets a second source: a clk_a register.
    _replace(
        p,
        "top.sv",
        "logic rst_n; assign rst_n = s2;\n  always_ff @(posedge clk_b or negedge rst_n)",
        "logic alt_q; always_ff @(posedge clk_a) alt_q <= req;\n"
        "  logic rst_n; assign rst_n = s2; assign rst_n = alt_q;\n"
        "  always_ff @(posedge clk_b or negedge rst_n)",
    )


@pytest.mark.parametrize(
    ("edit", "launchers"),
    [
        (_edit_ra_sync_one_stage, {"ra_port"}),
        (_edit_ra_second_rename, {"ra_alias"}),
        (_edit_unrelated, set()),
    ],
    ids=["sync-one-stage", "second-rename", "unrelated"],
)
def test_incremental_matches_full_renamed_reset_sync(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], launchers: set[str]
) -> None:
    _split_rdc_alias(fixtures_dir, tmp_path)
    run_build(tmp_path)
    assert not json.loads(_clock_summary(tmp_path) or "{}").get("rdc_crossings")
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    entries = json.loads(incremental or "{}").get("rdc_crossings", [])
    assert {n.split(".")[0] for e in entries for n in e["launchers"]} == launchers


# -- #235: a req/ack bridge's handshake, on update -----------------------------


def _split_hs_bridge(fixtures_dir: Path, root: Path) -> None:
    """hs_bridge.sv with its synchronizer module in a file of its own."""
    text = (fixtures_dir / "handshake_bridge" / "hs_bridge.sv").read_text()
    start = text.index("module hs_sync ")
    end = text.index("endmodule", start) + len("endmodule\n")
    (root / "sync.sv").write_text(text[start:end])
    (root / "top.sv").write_text(text[:start] + text[end:])


def _edit_hs_sync_one_stage(p: Path) -> None:
    _replace(p, "sync.sv", "parameter int STAGES = 2", "parameter int STAGES = 1")
    _replace(p, "sync.sv", "{sync_q[STAGES-2:0], d_i}", "d_i")


def _edit_hs_drop_enable(p: Path) -> None:
    _replace(p, "top.sv", "if (pulse_q) cap_reg <= edge_reg_q;", "cap_reg <= edge_reg_q;")


def _edit_hs_decode_pulse(p: Path) -> None:
    _replace(p, "top.sv", "pulse_q <= tog_m2 ^ tog_m3;", "pulse_q <= tog_edge;")


@pytest.mark.parametrize(
    ("edit", "handshakes"),
    [
        (_edit_hs_sync_one_stage, {"edge_comb_q", "edge_reg_q", "edge_gated_q"}),
        (
            _edit_hs_drop_enable,
            {"cmd_addr_q", "cmd_wdata_q", "resp_rdata_q", "edge_comb_q", "edge_gated_q"},
        ),
        (_edit_hs_decode_pulse, {"cmd_addr_q", "cmd_wdata_q", "resp_rdata_q", "edge_comb_q"}),
        (
            _edit_unrelated,
            {
                "cmd_addr_q",
                "cmd_wdata_q",
                "resp_rdata_q",
                "edge_comb_q",
                "edge_reg_q",
                "edge_gated_q",
            },
        ),
    ],
    ids=["sync-one-stage", "drop-enable", "decode-pulse", "unrelated"],
)
def test_incremental_matches_full_handshake_bridge(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], handshakes: set[str]
) -> None:
    _split_hs_bridge(fixtures_dir, tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    entries = json.loads(incremental or "{}")["cdc_suspects"]
    got = {
        e["signal_name"]
        for e in entries
        if (e.get("synchronizer") or {}).get("kind") == "handshake"
    }
    assert got == handshakes


# -- #253: named synchronizer flops in one always_ff, on update ---------------


def _module_from(fixtures_dir: Path, name: str, module: str) -> str:
    text = (fixtures_dir / "edge_detect" / name).read_text()
    start = text.index(f"module {module}(")
    return text[start : text.index("endmodule", start) + len("endmodule\n")]


def _edit_ed_enable_first_stage(p: Path) -> None:
    _replace(p, "top.sv", "assign en = m2 & ~m3;", "assign en = m1 & ~m2;")


def _edit_ed_enable_second_stage(p: Path) -> None:
    _replace(p, "top.sv", "assign en = m1 & ~m2;", "assign en = m2 & ~m3;")


def _edit_ed_own_block(p: Path) -> None:
    _replace(
        p,
        "top.sv",
        "begin m1 <= req_q; m2 <= m1; m3 <= m2; end",
        "begin m1 <= req_q; m2 <= m1; end\n  always_ff @(posedge clk_b) m3 <= m2;",
    )


@pytest.mark.parametrize(
    ("start", "edit", "verdicts"),
    [
        (
            ("edge_single_block.sv", "ed_and"),
            _edit_ed_enable_first_stage,
            {"req_q": "logic_in_chain", "dat_q": "no_synchronizer"},
        ),
        (
            ("edge_single_block_neg.sv", "en_first"),
            _edit_ed_enable_second_stage,
            {"req_q": "n_flop", "dat_q": "handshake"},
        ),
        (
            ("edge_single_block.sv", "ed_and"),
            _edit_ed_own_block,
            {"req_q": "n_flop", "dat_q": "handshake"},
        ),
        (
            ("edge_single_block.sv", "ed_and"),
            _edit_unrelated,
            {"req_q": "n_flop", "dat_q": "handshake"},
        ),
    ],
    ids=["enable-first-stage", "enable-second-stage", "own-block", "unrelated"],
)
def test_incremental_matches_full_single_block_edge_detect(
    tmp_path: Path,
    fixtures_dir: Path,
    start: tuple[str, str],
    edit: Callable[[Path], None],
    verdicts: dict[str, str],
) -> None:
    (tmp_path / "top.sv").write_text(_module_from(fixtures_dir, *start))
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    got = {
        e["signal_name"]: (e.get("synchronizer") or {}).get("kind") or e.get("why")
        for e in json.loads(incremental or "{}")["cdc_suspects"]
    }
    assert got == verdicts


# -- #261: blocking assignments in a clocked process, on update ---------------


def _blocking_module(fixtures_dir: Path, name: str, module: str) -> str:
    text = (fixtures_dir / "blocking_sync" / name).read_text()
    start = text.index(f"module {module}(")
    return text[start : text.index("endmodule", start) + len("endmodule\n")]


def _edit_to_blocking(p: Path) -> None:
    _replace(p, "top.sv", "begin m1 <= a; m2 <= m1; end", "begin m1 = a; m2 <= m1; end")


def _edit_to_nonblocking(p: Path) -> None:
    _replace(p, "top.sv", "begin m1 = a; m2 <= m1; end", "begin m1 <= a; m2 <= m1; end")


def _edit_reverse_order(p: Path) -> None:
    _replace(p, "top.sv", "begin m1 = a; m2 <= m1; end", "begin m2 <= m1; m1 = a; end")


def _edit_reset_to_blocking(p: Path) -> None:
    _replace(p, "top.sv", "s2 = s1; s1 = 1;", "s1 = 1; s2 = s1;")


@pytest.mark.parametrize(
    ("start", "edit", "verdict", "rdc"),
    [
        (("blocking_data.sv", "bd_nb_logic"), _edit_to_blocking, "logic_in_chain", 0),
        (("blocking_data.sv", "bd_bn_logic"), _edit_to_nonblocking, "n_flop", 0),
        (("blocking_data.sv", "bd_bn_logic"), _edit_reverse_order, "n_flop", 0),
        (("blocking_data.sv", "bd_bn_logic"), _edit_unrelated, "logic_in_chain", 0),
        (("blocking_reset.sv", "rs_rev"), _edit_reset_to_blocking, "no_synchronizer", 1),
    ],
    ids=["to-blocking", "to-nonblocking", "reverse-order", "unrelated", "reset-to-blocking"],
)
def test_incremental_matches_full_blocking_stages(
    tmp_path: Path,
    fixtures_dir: Path,
    start: tuple[str, str],
    edit: Callable[[Path], None],
    verdict: str,
    rdc: int,
) -> None:
    (tmp_path / "top.sv").write_text(_blocking_module(fixtures_dir, *start))
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    (entry,) = payload["cdc_suspects"]
    assert ((entry.get("synchronizer") or {}).get("kind") or entry.get("why")) == verdict
    assert payload.get("rdc_count", 0) == rdc


# -- #272: a synchronizer written inside a task, on update ---------------------


def _task_module(fixtures_dir: Path, module: str) -> str:
    text = (fixtures_dir / "task_sync" / "task_sync.sv").read_text()
    start = text.index(f"module {module}(")
    return text[start : text.index("endmodule", start) + len("endmodule\n")]


def _edit_task_to_blocking(p: Path) -> None:
    _replace(
        p,
        "top.sv",
        "task sync2(); m1 <= a; m2 <= m1; endtask",
        "task sync2(); m1 = a; m2 = m1; endtask",
    )


def _edit_task_reverse(p: Path) -> None:
    _replace(
        p,
        "top.sv",
        "task sync2(); m1 = a; m2 = m1; endtask",
        "task sync2(); m2 = m1; m1 = a; endtask",
    )


def _edit_call_after_read(p: Path) -> None:
    _replace(p, "top.sv", "begin cp(); m2 <= m1; end", "begin m2 <= m1; cp(); end")


def _edit_header_to_blocking(p: Path) -> None:
    _replace(p, "sync.svh", "m1 <= a; m2 <= m1;", "m1 = a; m2 = m1;")


def _edit_header_reverse(p: Path) -> None:
    _replace(p, "sync.svh", "m1 = a; m2 = m1;", "m2 = m1; m1 = a;")


_TASK_HEADER_TOP = """\
module t(input logic clk_a, clk_b, d, output logic q);
  logic a, m1, m2;
  `include "sync.svh"
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) sync2();
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule
"""


@pytest.mark.parametrize(
    ("start", "edit", "verdict"),
    [
        ("ts_nb", _edit_task_to_blocking, "logic_in_chain"),
        ("ts_bb", _edit_task_reverse, "n_flop"),
        ("ts_cp", _edit_call_after_read, "n_flop"),
        ("ts_nb", _edit_unrelated, "n_flop"),
        ("m1 <= a; m2 <= m1;", _edit_header_to_blocking, "logic_in_chain"),
        ("m1 = a; m2 = m1;", _edit_header_reverse, "n_flop"),
    ],
    ids=[
        "task-to-blocking",
        "task-reverse",
        "call-after-read",
        "unrelated",
        "header-to-blocking",
        "header-reverse",
    ],
)
def test_incremental_matches_full_task_synchronizers(
    tmp_path: Path,
    fixtures_dir: Path,
    start: str,
    edit: Callable[[Path], None],
    verdict: str,
) -> None:
    """The task body is edited away from its call: in the same file, or in an
    included header only the calling file reads."""
    if start.startswith("ts_"):
        (tmp_path / "top.sv").write_text(_task_module(fixtures_dir, start))
    else:
        (tmp_path / "top.sv").write_text(_TASK_HEADER_TOP)
        (tmp_path / "sync.svh").write_text(f"task sync2(); {start} endtask\n")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    (entry,) = payload["cdc_suspects"]
    assert ((entry.get("synchronizer") or {}).get("kind") or entry.get("why")) == verdict


# -- #284: package tasks of another file inlined in clocked processes -----------


def _edit_package_task_logic(p: Path) -> None:
    _replace(
        p,
        "sync_pkg.sv",
        "    s2 = s1; s1 = d;\n  endtask\n\n  // Logic",
        "    s2 = s1 ^ d; s1 = d;\n  endtask\n\n  // Logic",
    )


def _edit_package_task_rename(p: Path) -> None:
    # The qualified caller now names a task the package does not keep a body for.
    _replace(p, "qualified.sv", "sync_pkg::sync2(", "sync_pkg::sync2_wait(")


def _edit_package_split(p: Path) -> None:
    # `other_pkg` moves to a file of its own; the ambiguous import stays so.
    text = (p / "sync_pkg.sv").read_text()
    start = text.index("// A second package")
    (p / "sync_pkg.sv").write_text(text[:start])
    (p / "other_pkg.sv").write_text(text[start:])


def test_incremental_matches_full_package_and_importer_edited(project: Path) -> None:
    """A package and a unit importing it re-parsed together: the importer's
    IMPORTS ref is affected by the package's change, but its pass-1 edges are
    spliced once (the bounded path hydrated them a second time; #284 re-parses
    a package task's callers with the package)."""
    _replace(project, "my_pkg.sv", "K = 4;", "K = 5;")
    _replace(project, "mid.sv", "endmodule", "  logic spare;\nendmodule")
    _assert_incremental_matches_full(project, "package + importer")


@pytest.mark.parametrize(
    "edit",
    [_edit_package_task_logic, _edit_package_task_rename, _edit_package_split],
    ids=["task-body", "caller-renames", "package-moves"],
)
def test_incremental_matches_full_package_task_synchronizers(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None]
) -> None:
    """A package task edited in its own file re-derives the facts of the
    clocked processes of other files that inline it (#284)."""
    for name in ("sync_pkg.sv", "qualified.sv", "wildcard.sv", "explicit.sv", "refused.sv"):
        shutil.copy(fixtures_dir / "package_task_sync" / name, tmp_path / name)
    run_build(tmp_path)
    before = _clock_summary(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    incremental_graph = _signature(_graph(tmp_path))
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert incremental_graph == _signature(_graph(tmp_path))
    if edit is not _edit_package_split:
        assert incremental != before


def _swap_branches(p: Path) -> None:
    _replace(p, "pkg.sv", "`ifdef FPGA", "`ifndef FPGA")


def _drop_a_branch(p: Path) -> None:
    text = (p / "pkg.sv").read_text()
    (p / "pkg.sv").write_text(re.sub(r"`else.*?`endif", "`endif", text, flags=re.DOTALL))


def _drop_the_directives(p: Path) -> None:
    # Both declarations are there in every compile now: either may be meant (#576).
    text = (p / "pkg.sv").read_text()
    (p / "pkg.sv").write_text(re.sub(r"^`(ifdef.*|else|endif)$", "", text, flags=re.MULTILINE))


def _define_it(p: Path) -> None:
    _replace(p, "pkg.sv", "`ifdef FPGA", "`define FPGA\n`ifdef FPGA")


@pytest.mark.parametrize(
    ("edit", "listed"),
    [
        (_swap_branches, {"far_import": 0.6, "far_scope": 0.6, "far_bodies": 1.0}),
        (_drop_a_branch, {"far_bodies": 1.0}),
        (_drop_the_directives, {"far_import": 0.6, "far_scope": 0.6, "far_bodies": 0.6}),
        (_define_it, {"far_bodies": 1.0}),
    ],
)
def test_incremental_matches_full_package_task_branches(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], listed: dict[str, float]
) -> None:
    """#575: which declaration of a package task the callers in other files mean
    follows the `ifdef branches of the package, with the same task texts, too."""
    for name in ("pkg.sv", "tops.sv"):
        shutil.copy(fixtures_dir / "subroutine_branches" / "hier" / name, tmp_path / name)
    run_build(tmp_path)

    def loads() -> dict[str, float]:
        rows = json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspects"]
        found = {r["signal_id"].split(":")[-1].split(".")[0]: r["confidence"] for r in rows}
        return {k: v for k, v in found.items() if k in ("far_import", "far_scope", "far_bodies")}

    before = {"far_import": 1.0, "far_scope": 1.0, "far_bodies": 1.0}
    assert loads() == before
    original = (tmp_path / "pkg.sv").read_text()
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, "branches")
    assert loads() == listed
    (tmp_path / "pkg.sv").write_text(original)
    _assert_incremental_matches_full(tmp_path, "back")
    assert loads() == before


def _turn_an_output(p: Path) -> None:
    _replace(p, "pkg.sv", "returns(output logic o, input logic i)", "returns(input logic o, i)")


def _turn_a_function(p: Path) -> None:
    _replace(p, "pkg.sv", "put(output logic o, input logic i)", "put(input logic o, i)")


def _leave_the_second_package(p: Path) -> None:
    _replace(p, "pkg.sv", "package pj;\n  task automatic plain", "package pj;\n  task automatic pl")


def _compile_the_return(p: Path) -> None:
    _replace(p, "pkg.sv", "`ifdef DBG\n    if (i) return;\n`endif", "    if (i) return;")


@pytest.mark.parametrize(
    ("edit", "changed"),
    [
        (
            _turn_an_output,
            dict.fromkeys(["by_return.m", "by_name.m", "in_a_task.m", "rst_by_return.m"]),
        ),
        (
            _turn_a_function,
            dict.fromkeys(["by_function.m", "by_function_comb.m", "rst_by_comb.m"]),
        ),
        (_leave_the_second_package, {"two_imports.m": ("no_synchronizer", 1.0)}),
        (_compile_the_return, {"with_return.a_q": ("logic_in_chain", 1.0)}),
    ],
)
def test_incremental_matches_full_package_task_arguments(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    changed: dict[str, tuple[str, float] | None],
) -> None:
    """#576: what a call in another file drives follows the arguments of the
    package's tasks and functions, those that are not inlined, too."""
    for name in ("pkg.sv", "tops.sv", "resets.sv"):
        shutil.copy(fixtures_dir / "package_task_writes" / name, tmp_path / name)
    run_build(tmp_path)

    def listed() -> dict[str, tuple[str, float]]:
        rows = json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspects"]
        return {
            r["signal_id"].split(":")[-1]: (r.get("why", "synchronizer"), r["confidence"])
            for r in rows
        }

    before = listed()
    original = (tmp_path / "pkg.sv").read_text()
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, "arguments")
    after = listed()
    assert {n: after.get(n) for n in before | after if after.get(n) != before.get(n)} == changed
    (tmp_path / "pkg.sv").write_text(original)
    _assert_incremental_matches_full(tmp_path, "back")
    assert listed() == before


# -- #483: the macros a caller of another file's package task read ---------------

_PTM_SIM = {"SIM": None}  # any define: one branch of a conditional is read


def _ptm_project(tmp_path: Path, fixtures_dir: Path, cfg: str) -> Path:
    for f in (fixtures_dir / "package_task_macros").iterdir():
        shutil.copy(f, tmp_path / f.name)
    (tmp_path / "a_cfg.sv").write_text(cfg)
    return tmp_path


def _ptm_options(defines: dict[str, str | None]) -> BuildOptions:
    return BuildOptions(defines=dict(defines), bounded_link=_BOUNDED_LINK)


def _build_tables(db: Path) -> dict[str, list[tuple[Any, ...]]]:
    """Every table an ``update`` must leave as a ``build`` writes it."""
    names = ("files", "nodes", "edges", "file_irs", "ref_index", "summaries")
    # Close it: an open handle blocks the rebuild's swap on Windows.
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return {t: sorted(conn.execute(f"SELECT * FROM {t}"), key=repr) for t in names}


def _assert_tables_match_build(root: Path, options: BuildOptions, label: str) -> None:
    fresh = root.parent / f"{root.name}-fresh.db"
    run_build(root, db_path=fresh, options=options)
    updated, built = _build_tables(default_db_path(root)), _build_tables(fresh)
    for name, rows in built.items():
        assert updated[name] == rows, f"{name} differ after {label}"


def _unsynchronized(root: Path) -> set[str]:
    payload = json.loads(_clock_summary(root) or "{}")
    return {
        e["reader_id"].rpartition(":")[2]
        for e in payload["cdc_suspects"]
        if e.get("why") == "no_synchronizer"
    }


def _macro_deps(root: Path) -> dict[str, str]:
    units = SqliteStore(default_db_path(root)).load_units()
    return {path: unit.macro_deps for path, unit in units.items()}


def _set_macro_deps(root: Path, path: str, deps: str) -> None:
    with contextlib.closing(sqlite3.connect(default_db_path(root))) as conn, conn:
        conn.execute("UPDATE file_irs SET macro_deps = ? WHERE path = ?", (deps, path))


@pytest.mark.parametrize("defines", [_PTM_SIM, {}], ids=["one-branch", "both-branches"])
@pytest.mark.parametrize(
    ("caller", "reader", "texts"),
    [
        # An earlier file starts, stops and again starts defining the macro.
        ("tested.sv", "tested.always@12", ["", "`define BYPASS\n", "", "`define BYPASS\n"]),
        # The macro is added, changed, removed and added with another text.
        (
            "expanded.sv",
            "expanded.always@9",
            ["", "`define SRC a_q\n", "`define SRC d\n", "", "`define SRC a_q\n"],
        ),
    ],
    ids=["tested", "expanded"],
)
def test_incremental_matches_full_package_task_caller_macros(
    tmp_path: Path,
    fixtures_dir: Path,
    caller: str,
    reader: str,
    texts: list[str],
    defines: dict[str, str | None],
) -> None:
    """#483: a file whose clocked process calls a package task of another file
    is parsed again when a macro it tests or expands changes in an earlier file.
    On main its row lost what it read, and the crossing stayed hidden."""
    root = _ptm_project(tmp_path, fixtures_dir, texts[0])
    options = _ptm_options(defines)
    run_build(root, options=options)
    for number, text in enumerate(texts[1:], start=1):
        (root / "a_cfg.sv").write_text(text)
        report = run_update(root, options=options)
        assert report.full_rebuild_reason is None
        # The other caller does not read this macro.
        assert set(report.reparsed) == {"a_cfg.sv", caller}
        _assert_tables_match_build(root, options, f"edit {number}")
        if defines or "SRC" in text:
            # With both branches kept, the BYPASS reader is always there.
            assert (reader in _unsynchronized(root)) == ("BYPASS" in text or "a_q" in text)


def test_incremental_matches_full_package_task_caller_skipped_macros(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#483 with #493: a caller keeps the third state of a test too, null: a
    macro that every compile defines and a skipped branch undefines."""
    root = _ptm_project(tmp_path, fixtures_dir, "")
    options = _ptm_options({})
    run_build(root, options=options)
    steps: list[tuple[str, bool | None]] = [
        ("`define BYPASS\n`ifdef Q\n`undef BYPASS\n`endif\n", None),
        ("`define BYPASS\n", True),
        # Only a skipped branch defines it: open for a test, as if it did not.
        ("`ifdef Q\n`define BYPASS\n`endif\n", False),
        ("`define BYPASS\n`ifdef Q\n`undef BYPASS\n`endif\n", None),
    ]
    for text, state in steps:
        (root / "a_cfg.sv").write_text(text)
        assert set(run_update(root, options=options).reparsed) == {"a_cfg.sv", "tested.sv"}
        assert json.loads(_macro_deps(root)["tested.sv"])["tested"] == {"BYPASS": state}
        _assert_tables_match_build(root, options, text)
    (root / "a_cfg.sv").write_text("// touched\n" + steps[-1][0])
    # The definition moved a line, but the state is the same.
    report = run_update(root, options=options)
    assert "tested.sv" not in report.reparsed
    _assert_tables_match_build(root, options, "same state")


def test_package_task_caller_records_what_it_read(tmp_path: Path, fixtures_dir: Path) -> None:
    """#483: the row of a caller holds the macro state that the same file
    without the call holds, so an edit of no macro it read leaves it alone."""
    root = _ptm_project(tmp_path, fixtures_dir, "`define SRC d\n")
    options = _ptm_options(_PTM_SIM)
    run_build(root, options=options)
    deps = _macro_deps(root)
    assert json.loads(deps["tested.sv"]) == {"expanded": {}, "tested": {"BYPASS": False}}
    assert set(json.loads(deps["expanded.sv"])["expanded"]) == {"SRC"}
    # `SRC's file is edited, so its users are parsed again; tested.sv is not.
    (root / "a_cfg.sv").write_text("`define SRC d\n`define OTHER 1\n")
    assert set(run_update(root, options=options).reparsed) == {"a_cfg.sv", "expanded.sv"}
    f = root / "sync_pkg.sv"
    f.write_text(f.read_text() + "// touched\n")
    assert run_update(root, options=options).reparsed == {"sync_pkg.sv": "changed"}
    _assert_tables_match_build(root, options, "unrelated edits")
    for name in ("tested.sv", "expanded.sv"):
        f = root / name
        f.write_text(f.read_text().replace("sync_pkg::sync2(a_q, s1, s2);", "s2 = s1; s1 = a_q;"))
    run_build(root, options=options)
    assert _macro_deps(root) == deps


@pytest.mark.parametrize("edit", [False, True], ids=["no-change", "edit"])
def test_update_repairs_a_database_that_lost_macro_state(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, edit: bool
) -> None:
    """#483: a database written before the fix holds ``{}`` for a caller, and
    its last update may already have left it stale. The next update parses
    those units again, once, with or without a change, and no other file."""
    root = _ptm_project(tmp_path, fixtures_dir, "")
    options = _ptm_options(_PTM_SIM)
    run_build(root, options=options)
    _set_macro_deps(root, "tested.sv", "{}")
    # What an update did before the fix: it trusts the empty state.
    with monkeypatch.context() as before:
        before.setattr(SqliteStore, "load_units_without_macro_deps", lambda self: [])
        (root / "a_cfg.sv").write_text("`define BYPASS\n")
        assert set(run_update(root, options=options).reparsed) == {"a_cfg.sv"}
        assert run_update(root, options=options).up_to_date
    assert "tested.always@12" not in _unsynchronized(root)

    expected = {"tested.sv": "macro state not recorded"}
    if edit:
        f = root / "sync_pkg.sv"
        f.write_text(f.read_text() + "// touched\n")
        expected["sync_pkg.sv"] = "changed"
    report = run_update(root, options=options)
    assert report.full_rebuild_reason is None
    assert report.reparsed == expected
    assert "tested.always@12" in _unsynchronized(root)
    _assert_tables_match_build(root, options, "repair")
    assert run_update(root, options=options).up_to_date


def test_units_without_a_preprocessor_are_not_reparsed(tmp_path: Path, fixtures_dir: Path) -> None:
    """#483 control: ``{}`` is the normal macro state of a VHDL, SDC, Python or
    C unit, and does not make an update parse it again."""
    root = _ptm_project(tmp_path, fixtures_dir, "`define SRC d\n")
    (root / "e.vhd").write_text("entity e is end e;\narchitecture a of e is begin end a;\n")
    (root / "c.sdc").write_text("create_clock -name clk_a -period 10 [get_ports clk_a]\n")
    (root / "m.c").write_text("int f(void) { return 0; }\n")
    options = _ptm_options(_PTM_SIM)
    run_build(root, options=options)
    assert {p for p, deps in _macro_deps(root).items() if deps == "{}"} == {
        "e.vhd",
        "c.sdc",
        "m.c",
    }
    assert run_update(root, options=options).up_to_date


# -- #237: the `[cdc] static` config list -------------------------------------


def _edit_case_scan_reader(p: Path) -> None:
    _replace(p, "case.sv", "seen_q <= scan_mode_i;", "seen_q <= ~scan_mode_i;")


def _edit_rdc_scan_mux(p: Path) -> None:
    _replace(
        p,
        "rdc_scan.sv",
        "scan_mode ? scan_rst_n : rst_sync_n",
        "scan_mode ? rst_sync_n : scan_rst_n",
    )


@pytest.mark.parametrize(
    ("before", "after", "edit"),
    [
        # Only the list changes: nothing is re-parsed, the summaries follow.
        ([], ["u_dft/scan_mode_o", "u_tap/scan_mode_o"], None),
        (["u_dft/scan_mode_o", "u_tap/scan_mode_o"], [], None),
        (["u_dft/scan_mode_o"], ["u_dft/tap_scan", "d"], None),
        # The list and a source change together, and a source change alone.
        (["u_dft/scan_mode_o"], ["u_dft/tap_scan"], _edit_case_scan_reader),
        (["u_tap/scan_mode_o"], ["u_tap/scan_mode_o"], _edit_rdc_scan_mux),
        (["u_tap/scan_mode_o"], [], _edit_rdc_scan_mux),
    ],
    ids=["add", "remove", "change", "change+edit", "edit", "remove+rdc-edit"],
)
def test_incremental_matches_full_cdc_static(
    tmp_path: Path,
    fixtures_dir: Path,
    before: list[str],
    after: list[str],
    edit: Callable[[Path], None] | None,
) -> None:
    shutil.copy(fixtures_dir / "case_analysis" / "case_scan.sv", tmp_path / "case.sv")
    shutil.copy(fixtures_dir / "rdc" / "rdc_scan.sv", tmp_path / "rdc_scan.sv")
    run_build(tmp_path, options=BuildOptions(static=before))
    if edit is not None:
        edit(tmp_path)
    report = run_update(tmp_path, options=BuildOptions(static=after, bounded_link=_BOUNDED_LINK))
    assert not report.up_to_date
    assert report.full_rebuild_reason is None
    incremental = _clock_summary(tmp_path)
    incremental_graph = _signature(_graph(tmp_path))
    run_build(tmp_path, options=BuildOptions(static=after))
    assert incremental == _clock_summary(tmp_path)
    assert incremental_graph == _signature(_graph(tmp_path))
    payload = json.loads(incremental or "{}")
    assert ("static_nets" in payload) == bool(after)


# -- #248: the `[cdc] same_clock` config groups --------------------------------


def _edit_same_clock_reader(p: Path) -> None:
    _replace(p, "same_clock.sv", "else core_q <= in_q;", "else core_q <= ~in_q;")


@pytest.mark.parametrize(
    ("before", "after", "edit"),
    [
        # Only the groups change: nothing is re-parsed, the summaries follow.
        ([], [["clk_i", "core_clk"]], None),
        ([["clk_i", "core_clk"]], [], None),
        ([["clk_i", "core_clk"]], [["clk_a_i", "u_mux_a/clk_o"], ["aux_clk_i", "clk_i"]], None),
        # The groups and a source change together, and a source change alone.
        ([["clk_i", "core_clk"]], [["core_clk", "aux_clk_i"]], _edit_same_clock_reader),
        ([["clk_i", "core_clk"]], [["clk_i", "core_clk"]], _edit_same_clock_reader),
    ],
    ids=["add", "remove", "change", "change+edit", "edit"],
)
def test_incremental_matches_full_cdc_same_clock(
    tmp_path: Path,
    fixtures_dir: Path,
    before: list[list[str]],
    after: list[list[str]],
    edit: Callable[[Path], None] | None,
) -> None:
    shutil.copy(fixtures_dir / "same_clock" / "same_clock.sv", tmp_path / "same_clock.sv")
    shutil.copy(fixtures_dir / "same_clock" / "same_clock_two_mux.sv", tmp_path / "two_mux.sv")
    run_build(tmp_path, options=BuildOptions(same_clock=before))
    if edit is not None:
        edit(tmp_path)
    report = run_update(
        tmp_path, options=BuildOptions(same_clock=after, bounded_link=_BOUNDED_LINK)
    )
    assert not report.up_to_date
    assert report.full_rebuild_reason is None
    incremental = _clock_summary(tmp_path)
    incremental_graph = _signature(_graph(tmp_path))
    run_build(tmp_path, options=BuildOptions(same_clock=after))
    assert incremental == _clock_summary(tmp_path)
    assert incremental_graph == _signature(_graph(tmp_path))
    payload = json.loads(incremental or "{}")
    assert ("same_clock" in payload) == bool(after)
    assert ("same_clock_suppressed_count" in payload) == bool(after)


# -- #250: SDC generated clocks that are their source's own clock --------------

_SDC_SAME_CLOCK_LINE = (
    "create_generated_clock -name mux_clk -source [get_ports clk_i] -divide_by 1 "
    "[get_pins u_mux/clk_o]\n"
)


def _edit_sdc_add_same_clock(p: Path) -> None:
    (p / "clocks.sdc").write_text((p / "clocks.sdc").read_text() + _SDC_SAME_CLOCK_LINE)


def _edit_sdc_remove_same_clock(p: Path) -> None:
    _replace(p, "clocks.sdc", "-divide_by 1 [get_pins u_mux", "-divide_by 2 [get_pins u_mux")


def _edit_sdc_drop_file(p: Path) -> None:
    (p / "clocks.sdc").unlink()


@pytest.mark.parametrize(
    ("sdc", "edit", "same_clock"),
    [
        # An SDC-only edit that adds the generated clock, and one that makes
        # it divide by 2.
        ("create_clock -name clk -period 10 [get_ports clk_i]\n", _edit_sdc_add_same_clock, []),
        (None, _edit_sdc_remove_same_clock, []),
        # The constraints go away; and with a configured group alongside.
        (None, _edit_sdc_drop_file, []),
        (None, _edit_sdc_remove_same_clock, [["mux_clk", "div_clk"]]),
    ],
    ids=["add", "divide-by-2", "drop-file", "with-config"],
)
def test_incremental_matches_full_sdc_same_clock(
    tmp_path: Path,
    fixtures_dir: Path,
    sdc: str | None,
    edit: Callable[[Path], None],
    same_clock: list[list[str]],
) -> None:
    fixture = fixtures_dir / "sdc_same_clock"
    shutil.copy(fixture / "sdc_same_clock.sv", tmp_path / "design.sv")
    (tmp_path / "clocks.sdc").write_text(
        (fixture / "sdc_same_clock.sdc").read_text() if sdc is None else sdc
    )
    run_build(tmp_path, options=BuildOptions(same_clock=same_clock))
    before = json.loads(_clock_summary(tmp_path) or "{}")
    edit(tmp_path)
    report = run_update(
        tmp_path, options=BuildOptions(same_clock=same_clock, bounded_link=_BOUNDED_LINK)
    )
    assert not report.up_to_date
    incremental = _clock_summary(tmp_path)
    incremental_graph = _signature(_graph(tmp_path))
    run_build(tmp_path, options=BuildOptions(same_clock=same_clock))
    assert incremental == _clock_summary(tmp_path)
    assert incremental_graph == _signature(_graph(tmp_path))
    # The edit changes what SDC declares one clock.
    after = json.loads(incremental or "{}")
    assert before.get("same_clock") != after.get("same_clock")


# -- #264: SDC clock objects that match no net; SDC inside Tcl loops -----------


def _edit_clock_typo(p: Path) -> None:
    _replace(p, "clocks.sdc", "[get_pins u_div/clk_o]", "[get_pins u_nodiv/clk_o]")


def _edit_clock_fixed(p: Path) -> None:
    _replace(p, "clocks.sdc", "[get_ports scan_clk_typo]", "[get_ports scan_clk_i]")


def _edit_loop_list(p: Path) -> None:
    _replace(p, "c.sdc", "[list u_dft/scan_mode_o]", "[list u_dft/scan_mode_o u_dft/nope]")


def _edit_loop_query(p: Path) -> None:
    _replace(p, "c.sdc", "[list u_dft/scan_mode_o]", "[get_pins -quiet u_dft/scan_mode_o]")


@pytest.mark.parametrize(
    ("fixture", "sdc", "edit"),
    [
        (("sdc_same_clock", "sdc_same_clock.sv"), "clock_typo.sdc", _edit_clock_typo),
        (("sdc_same_clock", "sdc_same_clock.sv"), "clock_typo.sdc", _edit_clock_fixed),
        (("case_analysis", "case_scan.sv"), "case_loop.sdc", _edit_loop_list),
        (("case_analysis", "case_scan.sv"), "case_loop.sdc", _edit_loop_query),
    ],
    ids=["clock-typo", "clock-fixed", "loop-list", "loop-query"],
)
def test_incremental_matches_full_warning_gaps(
    tmp_path: Path,
    fixtures_dir: Path,
    fixture: tuple[str, str],
    sdc: str,
    edit: Callable[[Path], None],
) -> None:
    shutil.copy(fixtures_dir.joinpath(*fixture), tmp_path / "design.sv")
    name = "clocks.sdc" if sdc == "clock_typo.sdc" else "c.sdc"
    shutil.copy(fixtures_dir / "warning_gaps" / sdc, tmp_path / name)
    run_build(tmp_path)
    before = _clock_summary(tmp_path)
    edit(tmp_path)
    report = run_update(tmp_path, options=BuildOptions(bounded_link=_BOUNDED_LINK))
    assert not report.up_to_date and report.build is not None
    incremental = _clock_summary(tmp_path)
    incremental_graph = _signature(_graph(tmp_path))
    incremental_warnings = report.build.warnings + report.build.preproc_warnings
    full = run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert incremental_graph == _signature(_graph(tmp_path))
    assert incremental_warnings == full.warnings + full.preproc_warnings
    assert before != incremental


# -- #271 / #269: SDC objects on black-box pins and sub-module ports ----------


def _edit_black_box_rebind(p: Path) -> None:
    _replace(p, "design.sv", ".CLKOUT1(clk_out1)", ".CLKOUT1(clk_out0)")


def _edit_black_box_rename(p: Path) -> None:
    _replace(p, "design.sv", "MMCME2_BASE u_mmcm(", "MMCME2_BASE u_pll(")


def _edit_black_box_sdc(p: Path) -> None:
    _replace(p, "c.sdc", "[get_pins u_mmcm/CLKOUT1]", "[get_pins u_nope/CLKOUT1]")


def _edit_sub_port_top(p: Path) -> None:
    _replace(p, "c.sdc", "[get_ports clk_b]", "[get_ports cb]")


def _edit_board_typo(p: Path) -> None:
    _replace(p, "c.sdc", "[get_ports clk]", "[get_ports clkk]")


@pytest.mark.parametrize(
    ("sv", "sdc", "edit"),
    [
        ("black_box.sv", "black_box.sdc", _edit_black_box_rebind),
        ("black_box.sv", "black_box.sdc", _edit_black_box_rename),
        ("black_box.sv", "black_box.sdc", _edit_black_box_sdc),
        ("sub_port.sv", "sub_port.sdc", _edit_sub_port_top),
        ("board.sv", "board.xdc", _edit_board_typo),
    ],
    ids=["bb-rebind", "bb-rename", "bb-sdc", "port-top", "board-typo"],
)
def test_incremental_matches_full_sdc_objects(
    tmp_path: Path,
    fixtures_dir: Path,
    sv: str,
    sdc: str,
    edit: Callable[[Path], None],
) -> None:
    shutil.copy(fixtures_dir / "sdc_objects" / sv, tmp_path / "design.sv")
    shutil.copy(fixtures_dir / "sdc_objects" / sdc, tmp_path / "c.sdc")
    options = BuildOptions(top=["soc"]) if sv == "board.sv" else BuildOptions()
    run_build(tmp_path, options=options)
    before = _clock_summary(tmp_path)
    edit(tmp_path)
    report = run_update(tmp_path, options=dataclasses.replace(options, bounded_link=_BOUNDED_LINK))
    assert not report.up_to_date and report.build is not None
    incremental = _clock_summary(tmp_path)
    incremental_graph = _signature(_graph(tmp_path))
    incremental_warnings = report.build.warnings + report.build.preproc_warnings
    full = run_build(tmp_path, options=options)
    assert incremental == _clock_summary(tmp_path)
    assert incremental_graph == _signature(_graph(tmp_path))
    assert incremental_warnings == full.warnings + full.preproc_warnings
    assert before != incremental


# -- #282: case-analysis / false-path objects on black-box pins ---------------


def _edit_bb_case_expr(p: Path) -> None:
    _replace(p, "design.sv", ".Y(sel)", ".Y(~sel)")


def _edit_bb_through_expr(p: Path) -> None:
    _replace(p, "design.sv", ".A(a_q)", ".A(~a_q)")


def _edit_bb_rdc_pin(p: Path) -> None:
    _replace(p, "c.sdc", "[get_pins u_mon/RST]", "[get_pins u_mon/Y]")


@pytest.mark.parametrize(
    ("sv", "sdc", "edit"),
    [
        ("mux.sv", "case_pin.sdc", _edit_bb_case_expr),
        ("through.sv", "through.sdc", _edit_bb_through_expr),
        ("rdc.sv", "rdc.sdc", _edit_bb_rdc_pin),
    ],
    ids=["bb-case", "bb-through", "bb-rdc"],
)
def test_incremental_matches_full_sdc_black_box_objects(
    tmp_path: Path,
    fixtures_dir: Path,
    sv: str,
    sdc: str,
    edit: Callable[[Path], None],
) -> None:
    shutil.copy(fixtures_dir / "sdc_black_box_objects" / sv, tmp_path / "design.sv")
    shutil.copy(fixtures_dir / "sdc_black_box_objects" / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    before = _clock_summary(tmp_path)
    edit(tmp_path)
    report = run_update(tmp_path, options=BuildOptions(bounded_link=_BOUNDED_LINK))
    assert not report.up_to_date and report.build is not None
    incremental = _clock_summary(tmp_path)
    incremental_graph = _signature(_graph(tmp_path))
    incremental_warnings = report.build.warnings + report.build.preproc_warnings
    full = run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert incremental_graph == _signature(_graph(tmp_path))
    assert incremental_warnings == full.warnings + full.preproc_warnings
    assert before != incremental


# -- #281: get_ports objects of false paths / case analysis, false-path misses --


def _edit_fp_port_to_top(p: Path) -> None:
    _replace(p, "c.sdc", "-to [get_ports x]", "-to [get_ports d]")


def _edit_case_port_on_top(p: Path) -> None:
    _replace(p, "design.sv", "input logic d,", "input logic d, input logic x,")


def _edit_fp_instance_renamed(p: Path) -> None:
    _replace(p, "design.sv", "sub u_sub(", "sub u_nope(")


def _edit_bus_port_renamed(p: Path) -> None:
    _replace(p, "design.sv", "[1:0] sw,", "[1:0] sw_i,")
    _replace(p, "design.sv", "q <= sw;", "q <= sw_i;")


@pytest.mark.parametrize(
    ("sv", "sdc", "edit"),
    [
        ("sub_port.sv", "fp_sub.sdc", _edit_fp_port_to_top),
        ("sub_port.sv", "case_sub.sdc", _edit_case_port_on_top),
        ("sub_port.sv", "fp_typo.sdc", _edit_fp_instance_renamed),
        ("bus.sv", "bus.sdc", _edit_bus_port_renamed),
    ],
    ids=["fp-port-top", "case-port-top", "fp-miss-rename", "bus-rename"],
)
def test_incremental_matches_full_sdc_object_ports(
    tmp_path: Path,
    fixtures_dir: Path,
    sv: str,
    sdc: str,
    edit: Callable[[Path], None],
) -> None:
    shutil.copy(fixtures_dir / "sdc_object_ports" / sv, tmp_path / "design.sv")
    shutil.copy(fixtures_dir / "sdc_object_ports" / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    before = _clock_summary(tmp_path)
    edit(tmp_path)
    report = run_update(tmp_path, options=BuildOptions(bounded_link=_BOUNDED_LINK))
    assert not report.up_to_date and report.build is not None
    incremental = _clock_summary(tmp_path)
    incremental_graph = _signature(_graph(tmp_path))
    incremental_warnings = report.build.warnings + report.build.preproc_warnings
    full = run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert incremental_graph == _signature(_graph(tmp_path))
    assert incremental_warnings == full.warnings + full.preproc_warnings
    assert before != incremental


def _edit_class_port_renamed(p: Path) -> None:
    f = p / "design.sv"
    f.write_text(f.read_text().replace("xa", "xc"))  # no longer matches x[ab]


def _edit_clock_defined(p: Path) -> None:
    _replace(
        p,
        "c.sdc",
        "create_clock -name cb",
        "create_clock -name nosuch -period 5\ncreate_clock -name cb",
    )


@pytest.mark.parametrize(
    ("sdc", "edit"),
    [("class.sdc", _edit_class_port_renamed), ("clock.sdc", _edit_clock_defined)],
    ids=["class-rename", "clock-defined"],
)
def test_incremental_matches_full_sdc_object_names(
    tmp_path: Path,
    fixtures_dir: Path,
    sdc: str,
    edit: Callable[[Path], None],
) -> None:
    """#298: a get_ports character class, and a get_clocks false-path miss."""
    shutil.copy(fixtures_dir / "sdc_object_names" / "names.sv", tmp_path / "design.sv")
    shutil.copy(fixtures_dir / "sdc_object_names" / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    before = _clock_summary(tmp_path)
    edit(tmp_path)
    report = run_update(tmp_path, options=BuildOptions(bounded_link=_BOUNDED_LINK))
    assert not report.up_to_date and report.build is not None
    incremental = _clock_summary(tmp_path)
    incremental_graph = _signature(_graph(tmp_path))
    incremental_warnings = report.build.warnings + report.build.preproc_warnings
    full = run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert incremental_graph == _signature(_graph(tmp_path))
    assert incremental_warnings == full.warnings + full.preproc_warnings
    assert before != incremental


def _edit_waiver_pin_dropped(p: Path) -> None:
    _replace(p, "c.sdc", "set_false_path -to [get_pins u_sub/x]\n", "")


def _edit_waiver_bound_to_top(p: Path) -> None:
    _replace(p, "design.sv", ".x(a_q)", ".x(x)")


@pytest.mark.parametrize(
    ("sdc", "edit"),
    [("pins.sdc", _edit_waiver_pin_dropped), ("sub.sdc", _edit_waiver_bound_to_top)],
    ids=["pin-dropped", "bound-to-top"],
)
def test_incremental_matches_full_sdc_submodule_port_waiver(
    tmp_path: Path,
    fixtures_dir: Path,
    sdc: str,
    edit: Callable[[Path], None],
) -> None:
    """#294: a crossing waived only through a sub-module match of a
    get_ports object that also matches a top-level port appears / goes."""
    shutil.copy(fixtures_dir / "sdc_submodule_port_waiver" / "design.sv", tmp_path / "design.sv")
    shutil.copy(fixtures_dir / "sdc_submodule_port_waiver" / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    before = _clock_summary(tmp_path)
    edit(tmp_path)
    report = run_update(tmp_path, options=BuildOptions(bounded_link=_BOUNDED_LINK))
    assert not report.up_to_date and report.build is not None
    incremental = _clock_summary(tmp_path)
    incremental_graph = _signature(_graph(tmp_path))
    incremental_warnings = report.build.warnings + report.build.preproc_warnings
    full = run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert incremental_graph == _signature(_graph(tmp_path))
    assert incremental_warnings == full.warnings + full.preproc_warnings
    assert before != incremental


def _edit_waiver_second_covered(p: Path) -> None:
    with (p / "c.sdc").open("a") as sdc:
        sdc.write("set_false_path -from [get_cells a2_q_reg]\n")


def _edit_waiver_second_open(p: Path) -> None:
    _replace(p, "c.sdc", "set_false_path -from [get_cells a2_q_reg]\n", "")


def _edit_waiver_one_launcher(p: Path) -> None:
    _replace(p, "two.sv", "a1_q ^ a2_q", "a1_q")


def _edit_waiver_two_launchers(p: Path) -> None:
    _replace(p, "two.sv", "assign m = a1_q;", "assign m = a1_q ^ a2_q;")


def test_incremental_matches_full_port_waiver_launchers(tmp_path: Path, fixtures_dir: Path) -> None:
    """#585: update == build as the note on the port goes and comes back with
    the false path on the second launching register, and with that register."""
    src = fixtures_dir / "sdc_port_waiver_launchers"
    shutil.copy(src / "two.sv", tmp_path / "two.sv")
    shutil.copy(src / "first.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    for edit, noted in (
        (_edit_waiver_second_covered, False),
        (_edit_waiver_second_open, True),
        (_edit_waiver_one_launcher, False),
        (_edit_waiver_two_launchers, True),
    ):
        edit(tmp_path)
        _update(tmp_path)
        incremental = _clock_summary(tmp_path)
        run_build(tmp_path)
        assert incremental == _clock_summary(tmp_path)
        payload = json.loads(incremental or "{}")
        assert payload["cdc_suppressed_count"] == 1
        assert ("unmatched_names" in payload) is noted


# -- #239: gate primitives, task outputs and subroutine bodies, on update ------


def _split_gate_task(fixtures_dir: Path, root: Path) -> None:
    """gate_task.sv with its gate modules and its call modules in two files."""
    text = (fixtures_dir / "gate_task" / "gate_task.sv").read_text()
    start = text.index("module gt_task(")
    (root / "gates.sv").write_text(text[:start])
    (root / "calls.sv").write_text(text[start:])


def _edit_function_reads_m(p: Path) -> None:
    _replace(p, "calls.sv", "return a ^ 8'h5a;", "return m ^ 8'h5a;")


def _edit_task_fed_from_m(p: Path) -> None:
    _replace(p, "calls.sv", "tk(a, x);", "tk(m, x);")


def _edit_gate_fed_from_m(p: Path) -> None:
    _replace(p, "gates.sv", "and u1(x, a, m);", "and u1(x, m, m);")


def _edit_gate_to_assign(p: Path) -> None:
    _replace(p, "gates.sv", "and u1(x, a, m);", "assign x = a & m;")


@pytest.mark.parametrize(
    ("edit", "modules"),
    [
        (_edit_function_reads_m, {"gt_gen", "gt_bit", "gt_task"}),
        (_edit_task_fed_from_m, {"gt_gen", "gt_bit", "gt_func"}),
        (_edit_gate_fed_from_m, {"gt_gen", "gt_task", "gt_func"}),
        (_edit_gate_to_assign, {"gt_gen", "gt_bit", "gt_task", "gt_func"}),
        (_edit_unrelated, {"gt_gen", "gt_bit", "gt_task", "gt_func"}),
    ],
    ids=["function-reads-m", "task-fed-from-m", "gate-fed-from-m", "gate-to-assign", "unrelated"],
)
def test_incremental_matches_full_gate_and_call_drivers(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], modules: set[str]
) -> None:
    _split_gate_task(fixtures_dir, tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    entries = json.loads(incremental or "{}")["cdc_suspects"]
    assert {e["signal_id"].rsplit(":", 1)[-1].split(".")[0] for e in entries} == modules


# -- #234: a cut CDC list picked per launch process survives update ------------


def _edit_crowd_second_key(p: Path) -> None:
    # A third launch process into the crowded pair: it takes a listed slot.
    _replace(
        p,
        "crowding.sv",
        "  // Captured unsynchronized in clk_b.",
        "  logic key2_q;\n  always_ff @(posedge clk_a) key2_q <= ~k;\n"
        "  always_ff @(posedge clk_b) c_q2 <= key2_q;\n  // Captured unsynchronized in clk_b.",
    )
    _replace(p, "crowding.sv", "output logic c_q);", "output logic c_q, output logic c_q2);")


def _edit_crowd_drop_key(p: Path) -> None:
    _replace(p, "crowding.sv", "    z <= key_q;\n", "")


@pytest.mark.parametrize(
    ("edit", "keys"),
    [
        (_edit_crowd_second_key, {"key_q", "key2_q"}),
        (_edit_crowd_drop_key, set()),
        (_edit_unrelated, {"key_q"}),
    ],
    ids=["second-key", "drop-key", "unrelated"],
)
def test_incremental_matches_full_crowded_cdc_listing(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], keys: set[str]
) -> None:
    shutil.copy(fixtures_dir / "listing" / "crowding.sv", tmp_path / "crowding.sv")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert payload["cdc_suspects_truncated"] is True
    listed = {e["signal_name"] for e in payload["cdc_suspects"]}
    assert {n for n in listed if n.startswith("key")} == keys


# -- #243: an update with an empty dirty set ----------------------------------


class _ForcedEmptyChanges:
    """A change set with nothing in it that still reads as "changed", so
    ``run_update`` goes past its up-to-date check into the incremental link
    with an empty dirty set — the shape of a future refresh with no file edit."""

    changed: list[str] = []
    added: list[str] = []
    removed: list[str] = []

    def __bool__(self) -> bool:
        return True


@pytest.mark.parametrize("fixture", ["clocks", "sdc", "resets", "case_analysis", "gate_task"])
def test_update_with_empty_dirty_set_matches_full(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, fixture: str
) -> None:
    # These fixtures leave fileless unresolved stubs that only clean files point
    # at. The bounded path used to select every fileless node as "dirty" for an
    # empty set (`file IN ('')`) and drop the stubs under live edges.
    root = tmp_path / fixture
    shutil.copytree(fixtures_dir / fixture, root)
    run_build(root)
    full_sig = _signature(_graph(root))
    full_summaries = _summaries(root)
    monkeypatch.setattr(
        "hdl_kgraph.pipeline.diff_hashes", lambda _stored, _current: _ForcedEmptyChanges()
    )
    report = run_update(root, options=BuildOptions(bounded_link=_BOUNDED_LINK))
    assert report.build is not None and report.reparsed == {}
    assert report.build.bounded_link is _BOUNDED_LINK
    assert _signature(_graph(root)) == full_sig
    assert _summaries(root) == full_summaries


# -- #254: names that match no net ---------------------------------------------


def _edit_sdc_fix_typo(p: Path) -> None:
    _replace(p, "clocks.sdc", "[get_nets scan_mod]", "[get_nets scan_mode]")
    _replace(p, "clocks.sdc", "[get_ports clk_q]", "[get_ports clk_a]")


def _edit_sdc_add_typo(p: Path) -> None:
    _replace(p, "clocks.sdc", "[get_nets scan_mode]", "[get_nets scan_mod]")


@pytest.mark.parametrize(
    ("sdc", "before", "after", "edit"),
    [
        # Fixing the config alone, and breaking it.
        ("unmatched_ok.sdc", (["scan_mod"], [["clk_a", "clk_z"]]), (["scan_mode"], []), None),
        ("unmatched_ok.sdc", ([], []), (["scan_mod"], [["clk_a", "clk_z"]]), None),
        # Fixing the SDC alone, and breaking it.
        ("unmatched_typo.sdc", ([], []), ([], []), _edit_sdc_fix_typo),
        ("unmatched_ok.sdc", ([], []), ([], []), _edit_sdc_add_typo),
        # Both together.
        ("unmatched_typo.sdc", (["scan_mod"], []), (["scan_mode"], []), _edit_sdc_fix_typo),
    ],
    ids=["config-fix", "config-break", "sdc-fix", "sdc-break", "both-fix"],
)
def test_incremental_matches_full_unmatched_names(
    tmp_path: Path,
    fixtures_dir: Path,
    sdc: str,
    before: tuple[list[str], list[list[str]]],
    after: tuple[list[str], list[list[str]]],
    edit: Callable[[Path], None] | None,
) -> None:
    shutil.copy(fixtures_dir / "cdc_unmatched" / "unmatched.sv", tmp_path / "design.sv")
    shutil.copy(fixtures_dir / "cdc_unmatched" / sdc, tmp_path / "clocks.sdc")
    run_build(tmp_path, options=BuildOptions(static=before[0], same_clock=before[1]))
    if edit is not None:
        edit(tmp_path)
    report = run_update(
        tmp_path,
        options=BuildOptions(static=after[0], same_clock=after[1], bounded_link=_BOUNDED_LINK),
    )
    assert not report.up_to_date
    assert report.full_rebuild_reason is None
    assert report.build is not None
    incremental = _clock_summary(tmp_path)
    incremental_graph = _signature(_graph(tmp_path))
    full = run_build(tmp_path, options=BuildOptions(static=after[0], same_clock=after[1]))
    assert incremental == _clock_summary(tmp_path)
    assert incremental_graph == _signature(_graph(tmp_path))
    assert report.build.warnings == full.warnings
    payload = json.loads(incremental or "{}")
    assert ("unmatched_names" in payload) == bool(full.warnings)
    assert bool(full.warnings) == (edit is _edit_sdc_add_typo or "scan_mod" in after[0])


# -- #270: clock groups spliced in with {*}, on update as on build -------------


def _listed_pairs(root: Path) -> list[str]:
    """The listed crossings no SDC declaration covers (#276: the clock
    groups' own are listed too, flagged `declared_async`)."""
    entries = json.loads(_clock_summary(root) or "{}").get("cdc_suspects", [])
    return sorted(
        f"{e['driver_domain']} -> {e['reader_domain']}"
        for e in entries
        if not e.get("declared_async")
    )


def _edit_expand_unknown(p: Path) -> None:
    _replace(p, "c.sdc", "{*}$_groups", "{*}$_typo")


def _edit_expand_three(p: Path) -> None:
    _replace(p, "c.sdc", "foreach _c {a b}", "foreach _c {a b c}")


def _edit_expand_literal(p: Path) -> None:
    _replace(p, "c.sdc", "{*}$_groups", "-group a -group c")


@pytest.mark.parametrize(
    ("edit", "listed"),
    [
        (_edit_expand_unknown, ["ca -> cb", "ca -> cc"]),
        (_edit_expand_three, []),
        (_edit_expand_literal, ["ca -> cb"]),
    ],
    ids=["unknown", "three-groups", "literal"],
)
def test_incremental_matches_full_sdc_tcl_expansion(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], listed: list[str]
) -> None:
    """#270: update == build while edits change what {*} splices in."""
    src = fixtures_dir / "sdc_tcl_expansion"
    shutil.copy(src / "gtop.sv", tmp_path / "top.sv")
    shutil.copy(src / "expand.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    assert _listed_pairs(tmp_path) == ["ca -> cc"]
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert _listed_pairs(tmp_path) == listed


# -- #278: a {*} that expands to nothing is not the bare form -----------------


def _edit_empty_literal(p: Path) -> None:
    _replace(
        p,
        "c.sdc",
        "set_clock_groups -asynchronous {*}$g",
        "set_clock_groups -asynchronous -group a -group b",
    )


def _edit_empty_bare(p: Path) -> None:
    _replace(p, "c.sdc", "{*}$g", "")


def _edit_empty_known(p: Path) -> None:
    _replace(p, "c.sdc", 'append g "-group a -group b"', "lappend g -group a -group b")


@pytest.mark.parametrize(
    ("edit", "listed"),
    [
        (_edit_empty_literal, ["ca -> cc", "ca -> cc"]),
        (_edit_empty_bare, []),
        (_edit_empty_known, ["ca -> cc", "ca -> cc"]),
    ],
    ids=["literal", "bare", "known"],
)
def test_incremental_matches_full_sdc_empty_expansion(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], listed: list[str]
) -> None:
    """#278: update == build while edits make the list known, literal or bare."""
    src = fixtures_dir / "sdc_empty_expansion"
    shutil.copy(src / "gtop.sv", tmp_path / "top.sv")
    shutil.copy(src / "append.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    assert _listed_pairs(tmp_path) == ["ca -> cb", "ca -> cc", "ca -> cc"]
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert _listed_pairs(tmp_path) == listed


# -- #283: SDC commands under a port-existence guard ----------------------------


def _guard_drop_port(p: Path) -> None:
    # The top-level `tck` port is renamed: the guard fails.
    _replace(p, "top.sv", "tck", "jtck")


def _guard_sub_port(p: Path) -> None:
    # `tck` is now only a sub-module's port (#271): the guard fails too.
    _replace(
        p, "top.sv", "always_ff @(posedge tck) qt <= dq;", "jsub u_j(.tck(jtck), .d(dq), .qt(qt));"
    )
    _replace(p, "top.sv", "always_ff @(posedge tck) begin s1 <= dq; st <= s1; end", "")
    _replace(p, "top.sv", "ca, cb, tck, d", "ca, cb, jtck, d")
    with (p / "top.sv").open("a") as f:
        f.write(
            "module jsub(input logic tck, d, output logic qt);\n"
            "  always_ff @(posedge tck) qt <= d;\n"
            "endmodule\n"
        )


def _guard_none(p: Path) -> None:
    pass


@pytest.mark.parametrize(
    ("start", "edit", "listed"),
    [
        (_guard_none, _guard_drop_port, ["ca -> jtck", "ca -> jtck"]),
        (_guard_none, _guard_sub_port, ["ca -> jtck"]),
        (_guard_none, _edit_unrelated, []),
        (_guard_drop_port, lambda p: _replace(p, "top.sv", "jtck", "tck"), []),
    ],
    ids=["drop-port", "sub-port", "unrelated", "add-port"],
)
def test_incremental_matches_full_sdc_port_guards(
    tmp_path: Path,
    fixtures_dir: Path,
    start: Callable[[Path], None],
    edit: Callable[[Path], None],
    listed: list[str],
) -> None:
    """#283: update == build when only the HDL ports change: the guard is
    decided at analysis time, not in pass 2."""
    src = fixtures_dir / "sdc_port_guards"
    shutil.copy(src / "gtop.sv", tmp_path / "top.sv")
    shutil.copy(src / "groups.sdc", tmp_path / "c.sdc")
    start(tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, "port-guard")
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert _listed_pairs(tmp_path) == listed


# -- #295: wider SDC existence guards -----------------------------------------


def _wider_add_jtck(p: Path) -> None:
    # A top-level `jtck` port: the absence test and the `else` flip.
    _replace(p, "top.sv", "ca, cb, tck, d", "ca, cb, tck, jtck, d")


def _wider_rename_u_j(p: Path) -> None:
    # No `u_j` instance: its nets and pins are gone.
    _replace(p, "top.sv", "u_j(", "u_k(")


def _wider_drop_tck(p: Path) -> None:
    _replace(p, "top.sv", "ca, cb, tck, d", "ca, cb, ztck, d")
    _replace(p, "top.sv", ".tck(tck)", ".tck(ztck)")


@pytest.mark.parametrize(
    ("sdc", "edit"),
    [
        ("absent.sdc", _wider_add_jtck),
        ("else.sdc", _wider_add_jtck),
        ("nets.sdc", _wider_rename_u_j),
        ("pins.sdc", _wider_rename_u_j),
        ("or.sdc", _wider_drop_tck),
        ("chunk.sdc", _wider_drop_tck),
        ("else.sdc", _edit_unrelated),
    ],
    ids=["absent", "else", "nets", "pins", "or", "chunk", "unrelated"],
)
def test_incremental_matches_full_sdc_wider_guards(
    tmp_path: Path, fixtures_dir: Path, sdc: str, edit: Callable[[Path], None]
) -> None:
    """#295: update == build when only the HDL ports or nets a guard tests
    change; the guard flips from holding to failing."""
    src = fixtures_dir / "sdc_wider_guards"
    shutil.copy(src / "wtop.sv", tmp_path / "top.sv")
    shutil.copy(src / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    before = json.loads(_clock_summary(tmp_path) or "{}")
    assert any(e.get("declared_async") for e in before["cdc_suspects"])
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, f"wider-guard-{sdc}")
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    after = json.loads(incremental or "{}")
    if edit is not _edit_unrelated:
        assert not any(e.get("declared_async") for e in after["cdc_suspects"])
        assert any(r["source"] == "sdc_guard" for r in after["unmatched_names"])


# -- #304: foreach loops over get_* -quiet NAME ---------------------------------


def _foreach_add_nosuch(p: Path) -> None:
    # A top-level `nosuch` port (a net too): the guard on it now holds.
    _replace(p, "top.sv", "input logic d,", "input logic d, input logic nosuch,")


def _foreach_rename_a_q(p: Path) -> None:
    # No `a_q` net: the loop over it runs nothing.
    _replace(p, "top.sv", "a_q", "b_q")


@pytest.mark.parametrize(
    ("sdc", "edit"),
    [
        ("loop.sdc", _foreach_rename_a_q),
        ("list.sdc", _foreach_rename_a_q),
        ("list.sdc", _foreach_add_nosuch),
        ("missing.sdc", _foreach_add_nosuch),
        ("loop.sdc", _edit_unrelated),
    ],
    ids=["loop-fails", "list-fails", "list-both", "missing-holds", "unrelated"],
)
def test_incremental_matches_full_sdc_foreach_guards(
    tmp_path: Path, fixtures_dir: Path, sdc: str, edit: Callable[[Path], None]
) -> None:
    """#304: update == build when the objects a foreach guard loops over
    appear or go."""
    src = fixtures_dir / "sdc_foreach_guards"
    shutil.copy(src / "ftop.sv", tmp_path / "top.sv")
    shutil.copy(src / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    before = json.loads(_clock_summary(tmp_path) or "{}")
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, f"foreach-guard-{sdc}")
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    after = json.loads(incremental or "{}")
    if edit is _foreach_rename_a_q:
        assert before["cdc_suspect_count"] == 0 < after["cdc_suspect_count"]
    elif edit is _foreach_add_nosuch:
        assert not any(r["source"] == "sdc_guard" for r in after.get("unmatched_names", []))


# -- #276: unsynchronized crossings between asynchronous clock groups ---------


def _edit_async_unsync(p: Path) -> None:
    # The 2-flop synchronizer loses its second stage: flag_q is unsynchronized
    # now, so it moves from `cdc_suppressed` to the listed `declared_async`.
    _replace(p, "ag.sv", "flag_s <= flag_m;", "flag_s <= flag_m ^ d;")


def _edit_async_waive(p: Path) -> None:
    # An endpoint waiver on raw_q: it moves to `cdc_suppressed`.
    with (p / "ag.sdc").open("a") as f:
        f.write("set_false_path -to [get_nets raw_q]\n")


def _edit_async_drop_groups(p: Path) -> None:
    _replace(p, "ag.sdc", "set_clock_groups -asynchronous -group {clk_a} -group {clk_b}\n", "")


@pytest.mark.parametrize(
    ("edit", "flagged"),
    [
        (_edit_async_unsync, {"raw_q", "bus_q", "flag_q"}),
        (_edit_async_waive, {"bus_q"}),
        (_edit_async_drop_groups, set()),
        (_edit_unrelated, {"raw_q", "bus_q"}),
    ],
    ids=["unsync", "waive", "drop-groups", "unrelated"],
)
def test_incremental_matches_full_async_groups(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], flagged: set[str]
) -> None:
    shutil.copy(fixtures_dir / "async_groups" / "async_groups.sv", tmp_path / "ag.sv")
    shutil.copy(fixtures_dir / "async_groups" / "async_groups.sdc", tmp_path / "ag.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {s["signal_name"] for s in payload["cdc_suspects"] if s.get("declared_async")} == (
        flagged
    )


# -- #280: set_false_path -setup / -hold alone waives nothing -----------------


def _edit_half_to_full(p: Path) -> None:
    # The hold-only through false path gains -setup: a_q is waived now.
    _replace(p, "c.sdc", "-hold -through", "-hold -setup -through")


def _edit_full_to_half(p: Path) -> None:
    # The full clock false path loses -setup: c_q is no longer declared async.
    _replace(p, "c.sdc", "-hold -setup -from", "-hold -from")


@pytest.mark.parametrize(
    ("sdc", "edit", "listed"),
    [
        ("half.sdc", _edit_half_to_full, {"b_q": False, "c_q": False}),
        ("full.sdc", _edit_full_to_half, {"c_q": False}),
        ("half.sdc", _edit_unrelated, {"a_q": False, "b_q": False, "c_q": False}),
    ],
    ids=["half-to-full", "full-to-half", "unrelated"],
)
def test_incremental_matches_full_half_false_path(
    tmp_path: Path,
    fixtures_dir: Path,
    sdc: str,
    edit: Callable[[Path], None],
    listed: dict[str, bool],
) -> None:
    src = fixtures_dir / "sdc_half_false_path"
    shutil.copy(src / "hfp.sv", tmp_path / "hfp.sv")
    shutil.copy(src / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {s["signal_name"]: s.get("declared_async", False) for s in payload["cdc_suspects"]} == (
        listed
    )


# -- #297: one-edge false paths waive nothing alone ----------------------------


def _edit_one_to_both(p: Path) -> None:
    # A -fall_to on x joins the -rise_to: both edges, x is waived.
    _replace(
        p,
        "c.sdc",
        "set_false_path -rise_to [get_ports x]\n",
        "set_false_path -rise_to [get_ports x]\nset_false_path -fall_to [get_ports x]\n",
    )


def _edit_both_to_one(p: Path) -> None:
    # The -fall_to becomes a second -rise_to: one edge, x is listed again.
    _replace(p, "c.sdc", "-fall_to", "-rise_to")


@pytest.mark.parametrize(
    ("sdc", "edit", "listed"),
    [
        ("one_edge.sdc", _edit_one_to_both, set()),
        ("both_edges.sdc", _edit_both_to_one, {"x"}),
        ("one_edge.sdc", _edit_unrelated, {"x"}),
    ],
    ids=["one-to-both", "both-to-one", "unrelated"],
)
def test_incremental_matches_full_edge_false_path(
    tmp_path: Path,
    fixtures_dir: Path,
    sdc: str,
    edit: Callable[[Path], None],
    listed: set[str],
) -> None:
    src = fixtures_dir / "sdc_edge_false_path"
    shutil.copy(src / "edge.sv", tmp_path / "edge.sv")
    shutil.copy(src / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {s["signal_name"] for s in payload["cdc_suspects"]} == listed


# -- #305: false paths split per check or transition ---------------------------


def _edit_diagonal_to_split(p: Path) -> None:
    # Add the missing setup/fall and hold/rise halves: a_q is covered.
    _replace(
        p,
        "c.sdc",
        "set_false_path -hold -fall -through [get_nets a_q]\n",
        "set_false_path -hold -fall -through [get_nets a_q]\n"
        "set_false_path -setup -fall -through [get_nets a_q]\n"
        "set_false_path -hold -rise -through [get_nets a_q]\n",
    )


def _edit_split_to_half(p: Path) -> None:
    # The -hold false path becomes a second -setup -rise: hold is timed again.
    _replace(p, "c.sdc", "set_false_path -hold -through", "set_false_path -setup -rise -through")


@pytest.mark.parametrize(
    ("sdc", "edit", "listed"),
    [
        ("diagonal.sdc", _edit_diagonal_to_split, 0),
        ("split.sdc", _edit_split_to_half, 2),
        ("split.sdc", _edit_unrelated, 0),
    ],
    ids=["diagonal-to-split", "split-to-half", "unrelated"],
)
def test_incremental_matches_full_split_false_path(
    tmp_path: Path,
    fixtures_dir: Path,
    sdc: str,
    edit: Callable[[Path], None],
    listed: int,
) -> None:
    src = fixtures_dir / "sdc_split_false_path"
    shutil.copy(src / "split.sv", tmp_path / "split.sv")
    shutil.copy(src / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert len(payload.get("cdc_suspects", [])) == listed


# -- #309: get_* query flags ---------------------------------------------------


def _flags_known(p: Path) -> None:
    # The query loses its -filter / -of_objects: the commands are read.
    _replace(p, "c.sdc", "-filter {NAME =~ a_q}", "-hierarchical a_q")
    _replace(p, "c.sdc", "-of_objects [get_nets d]", "-quiet d")


def _flags_unknown(p: Path) -> None:
    _replace(p, "c.sdc", "[get_nets -hierarchical -quiet a_q]", "[get_nets -regexp a_.]")


def _rename_a_q(p: Path) -> None:
    # The net the -quiet query names is gone.
    _replace(p, "top.sv", "a_q", "b_q")


@pytest.mark.parametrize(
    ("sdc", "edit", "listed"),
    [
        ("unknown.sdc", _flags_known, 0),
        ("quiet.sdc", _flags_unknown, 2),
        ("quiet.sdc", _rename_a_q, 2),
        ("quiet.sdc", _edit_unrelated, 0),
    ],
    ids=["known", "unknown", "rename", "unrelated"],
)
def test_incremental_matches_full_sdc_query_flags(
    tmp_path: Path, fixtures_dir: Path, sdc: str, edit: Callable[[Path], None], listed: int
) -> None:
    """#309: update == build when a query's flags, or the net it names,
    change."""
    src = fixtures_dir / "sdc_query_flags"
    shutil.copy(src / "qtop.sv", tmp_path / "top.sv")
    shutil.copy(src / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, f"query-flags-{sdc}")
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert payload["cdc_suspect_count"] == listed
    assert not [r for r in payload.get("unmatched_names", ()) if r["name"].startswith("-")]


# -- #307: the half false path warning, said after linking ---------------------


def _edit_drop_fall(p: Path) -> None:
    # The -fall half in the other file goes: rise.sdc's -rise half is said.
    _replace(p, "fall.sdc", "set_false_path -fall -through [get_nets a_q]\n", "")


def _edit_fall_by_alias(p: Path) -> None:
    # The -fall half names the same net through u_sub/x: still completed.
    _replace(p, "fall.sdc", "[get_nets a_q]", "[get_nets u_sub/x]")


@pytest.mark.parametrize(
    ("edit", "said"),
    [(_edit_drop_fall, ["rise.sdc"]), (_edit_fall_by_alias, []), (_edit_unrelated, [])],
    ids=["drop-fall", "fall-by-alias", "unrelated"],
)
def test_incremental_matches_full_split_warning(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], said: list[str]
) -> None:
    shutil.copy(fixtures_dir / "sdc_split_false_path" / "split.sv", tmp_path / "split.sv")
    for name in ("rise.sdc", "fall.sdc"):
        shutil.copy(fixtures_dir / "sdc_split_warning" / name, tmp_path / name)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    rows = [u for u in payload.get("unmatched_names", []) if u["source"] == "sdc_half_false_path"]
    assert [u["file"] for u in rows] == said


# -- #316: false paths naming synthesized registers ------------------------------


def _edit_register_comb_to_flop(p: Path) -> None:
    # comb becomes a flop capturing a_q on cb: -to comb_reg now names it
    # (no longer said) and waives that new crossing.
    _replace(p, "regs.sv", "always_comb comb = d;", "always_ff @(posedge cb) comb <= a_q[1];")


def _edit_register_rename_y(p: Path) -> None:
    # y is renamed: -to y_reg/D matches no net, qb -> y is listed again.
    _replace(p, "regs.sv", "output logic qb, qc, y, comb", "output logic qb, qc, y2, comb")
    _replace(p, "regs.sv", "y <= qb;", "y2 <= qb;")


def _edit_register_sdc_capture(p: Path) -> None:
    # a_q[0] -> qb becomes a_q[1] -> qc: a_q -> cb listed again, a_q -> cc waived.
    _replace(
        p,
        "c.sdc",
        "-from [get_cells {a_q_reg[0]}] -to [get_cells qb_reg]",
        "-from [get_cells {a_q_reg[1]}] -to [get_cells qc_reg]",
    )


@pytest.mark.parametrize(
    ("edit", "listed", "said"),
    [
        (_edit_register_comb_to_flop, {("a_q", "cc"), ("z_q", "cc")}, []),
        (
            _edit_register_rename_y,
            {("a_q", "cc"), ("z_q", "cc"), ("qb", "ca")},
            ["comb_reg", "y_reg/D"],
        ),
        (_edit_register_sdc_capture, {("a_q", "cb"), ("z_q", "cc")}, ["comb_reg"]),
        (_edit_unrelated, {("a_q", "cc"), ("z_q", "cc")}, ["comb_reg"]),
    ],
    ids=["comb-to-flop", "rename-capture", "sdc-capture", "unrelated"],
)
def test_incremental_matches_full_register_names(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    listed: set[tuple[str, str]],
    said: list[str],
) -> None:
    src = fixtures_dir / "sdc_register_names"
    shutil.copy(src / "regs.sv", tmp_path / "regs.sv")
    shutil.copy(src / "regs.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {
        (s["signal_name"], s["reader_domain"])
        for s in payload["cdc_suspects"]
        if not s.get("declared_safe")
    } == listed
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #328: more synthesized register forms --------------------------------------


def _edit_forms_scalar_to_vector(p: Path) -> None:
    # b_q becomes a vector: the DC bit -to b_q_reg_0_ now names it (not said;
    # it captures no crossing).
    _replace(p, "forms.sv", "  logic b_q;", "  logic [1:0] b_q;")
    _replace(p, "forms.sv", "b_q <= d1;", "b_q <= {d1, d1};")
    _replace(p, "forms.sv", "qr <= b_q;", "qr <= b_q[0];")


def _edit_forms_reset_pin_to_data(p: Path) -> None:
    # -to qr_reg/CLR becomes qr_reg/CE: r's reset crossing listed again (CDC
    # and RDC), b_q's data crossing waived.
    _replace(p, "c.sdc", "[get_pins qr_reg/CLR]", "[get_pins qr_reg/CE]")


def _edit_inst_to_array(p: Path) -> None:
    # w_reg becomes an instance array: w_reg[0] and w_reg[1] name its elements, w is
    # listed again and the objects said, with the bits of w that are left (#692).
    _replace(p, "inst.sv", "output logic o, qv", "output logic [1:0] o, output logic qv")
    _replace(p, "inst.sv", "sub w_reg(.i(d[0]), .o(o));", "sub w_reg[1:0](.i(d[1:0]), .o(o));")


@pytest.mark.parametrize(
    ("sv", "edit", "listed", "rdc", "said"),
    [
        ("forms", _edit_forms_scalar_to_vector, {"b_q"}, 0, ["zz_*_reg"]),
        ("forms", _edit_forms_reset_pin_to_data, {"r"}, 1, ["b_q_reg_0_", "zz_*_reg"]),
        ("forms", _edit_unrelated, {"b_q"}, 0, ["b_q_reg_0_", "zz_*_reg"]),
        (
            "inst",
            _edit_inst_to_array,
            {"v", "w"},
            0,
            ["v_reg[1]", "w_reg[0]", "w_reg[1]", "w_reg[0] w_reg[1] w_reg[2] w_reg[3]"],
        ),
        ("inst", _edit_unrelated, {"v"}, 0, ["v_reg[1]"]),
    ],
    ids=["dc-scalar-to-vector", "reset-pin-to-data", "forms-unrelated", "to-array", "unrelated"],
)
def test_incremental_matches_full_register_forms(
    tmp_path: Path,
    fixtures_dir: Path,
    sv: str,
    edit: Callable[[Path], None],
    listed: set[str],
    rdc: int,
    said: list[str],
) -> None:
    src = fixtures_dir / "sdc_register_forms"
    shutil.copy(src / f"{sv}.sv", tmp_path / f"{sv}.sv")
    shutil.copy(src / f"{sv}.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {s["signal_name"] for s in payload["cdc_suspects"] if not s.get("declared_safe")} == (
        listed
    )
    assert len(payload.get("rdc_crossings", [])) == rdc
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #314: a false path's options matched together ------------------------------


def _edit_joint_capture_clock(p: Path) -> None:
    # -to b becomes -to c: a_q -> cb is listed again, a_q -> cc waived.
    _replace(
        p,
        "c.sdc",
        "-through [get_nets a_q] -to [get_clocks b]",
        "-through [get_nets a_q] -to [get_clocks c]",
    )


def _edit_joint_one_capture_net(p: Path) -> None:
    # The cb process no longer drives qb2: -to qb is now decided, a_q waived.
    _replace(p, "undecided.sv", "    qb2 <= d2;\n", "")
    _replace(
        p,
        "undecided.sv",
        "always_ff @(posedge cb) begin",
        "always_comb qb2 = d2;\n  always_ff @(posedge cb) begin",
    )


@pytest.mark.parametrize(
    ("sv", "sdc", "edit", "listed", "undecided"),
    [
        ("joint.sv", "joint.sdc", _edit_joint_capture_clock, {("a_q", "cb")}, 0),
        ("undecided.sv", "undecided.sdc", _edit_joint_one_capture_net, set(), 0),
        ("undecided.sv", "undecided.sdc", _edit_unrelated, {("a_q", "cb")}, 1),
    ],
    ids=["capture-clock", "one-capture-net", "unrelated"],
)
def test_incremental_matches_full_joint_false_path(
    tmp_path: Path,
    fixtures_dir: Path,
    sv: str,
    sdc: str,
    edit: Callable[[Path], None],
    listed: set[tuple[str, str]],
    undecided: int,
) -> None:
    src = fixtures_dir / "sdc_joint_false_path"
    shutil.copy(src / sv, tmp_path / sv)
    shutil.copy(src / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {
        (s["signal_name"], s["reader_domain"])
        for s in payload["cdc_suspects"]
        if not s.get("declared_safe")
    } == listed
    names = payload.get("unmatched_names", [])
    assert sum(r["source"] == "sdc_undecided_false_path" for r in names) == undecided


# -- #324: a joint false path's -to port is not the flop behind it -------------


def _edit_port_to_pin(p: Path) -> None:
    # -to the port qb becomes -to qb_reg's D pin: a_q -> cb is waived.
    _replace(
        p,
        "c.sdc",
        "-from [get_clocks a] -to [get_ports qb]",
        "-from [get_clocks a] -to [get_pins qb_reg/D]",
    )


def _edit_pin_to_port(p: Path) -> None:
    # -from qb_reg's Q pin becomes -from the net qb: still the flop's net
    # (as #314 reads a -from net), so qb -> y stays waived.
    _replace(p, "c.sdc", "-from [get_pins qb_reg/Q]", "-from [get_nets qb]")


def _edit_port_renamed(p: Path) -> None:
    # The port qb is renamed: get_ports qb names nothing.
    _replace(p, "ports.sv", "output logic qb, po, y", "output logic qo, po, y")
    _replace(
        p, "ports.sv", "  assign po = a_q;", "  logic qb;\n  assign qo = qb;\n  assign po = a_q;"
    )


@pytest.mark.parametrize(
    ("edit", "listed", "said"),
    [
        (_edit_port_to_pin, set(), []),
        (_edit_pin_to_port, {("a_q", "cb")}, []),
        (_edit_port_renamed, {("a_q", "cb")}, ["qb", "qb"]),
        (_edit_unrelated, {("a_q", "cb")}, []),
    ],
    ids=["port-to-pin", "pin-to-net", "port-renamed", "unrelated"],
)
def test_incremental_matches_full_port_endpoint(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    listed: set[tuple[str, str]],
    said: list[str],
) -> None:
    src = fixtures_dir / "sdc_port_endpoint"
    shutil.copy(src / "ports.sv", tmp_path / "ports.sv")
    shutil.copy(src / "ports.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {
        (s["signal_name"], s["reader_domain"])
        for s in payload["cdc_suspects"]
        if not s.get("declared_safe")
    } == listed
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #342: a joint false path's -from output port names no launch -------------


def _edit_output_to_input(p: Path) -> None:
    # qb becomes an input port (driven by nothing here): -from qb is a valid
    # startpoint, its port note goes, and qb -> y (now from no flop) goes too.
    _replace(
        p,
        "ports.sv",
        "input logic ca, cb, d, output logic qb, po, y",
        ("input logic ca, cb, d, qb, output logic qo, po, y"),
    )
    _replace(
        p, "ports.sv", "always_ff @(posedge cb) qb <= a_q;", "always_ff @(posedge cb) qo <= a_q;"
    )


def _edit_pin_to_output(p: Path) -> None:
    # -from qb_reg's Q pin becomes -from the output port qb: qb -> y is
    # listed again, and the port is noted.
    _replace(p, "c.sdc", "-from [get_pins qb_reg/Q]", "-from [get_ports y]")


def _edit_port_to_pin_q(p: Path) -> None:
    # -from the output port qb becomes qb_reg's Q pin: still waived by line 7.
    _replace(p, "c.sdc", "-from [get_ports qb] -to", "-from [get_cells qb_reg] -to")


_PD = "sdc_port_direction"
_D = (_PD, "d")
_QB = (_PD, "qb")


@pytest.mark.parametrize(
    ("edit", "listed", "said"),
    [
        # qb_reg is gone too: its Q pin names nothing.
        (_edit_output_to_input, {("a_q", "cb")}, [("set_false_path", "qb_reg/Q"), _D]),
        (_edit_pin_to_output, {("a_q", "cb"), ("qb", "ca")}, [_D, _QB, (_PD, "y")]),
        (_edit_port_to_pin_q, {("a_q", "cb")}, [_D]),
        (_edit_unrelated, {("a_q", "cb")}, [_D, _QB]),
    ],
    ids=["output-to-input", "pin-to-output", "port-to-cell", "unrelated"],
)
def test_incremental_matches_full_port_direction(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    listed: set[tuple[str, str]],
    said: list[tuple[str, str]],
) -> None:
    src = fixtures_dir / "sdc_port_direction"
    shutil.copy(src / "ports.sv", tmp_path / "ports.sv")
    shutil.copy(src / "joint.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {
        (s["signal_name"], s["reader_domain"])
        for s in payload["cdc_suspects"]
        if not s.get("declared_safe")
    } == listed
    assert [(r["source"], r["name"]) for r in payload.get("unmatched_names", [])] == said


# -- #348: a -through output port -------------------------------------------


def _edit_through_port_to_net(p: Path) -> None:
    # Line 6 names qb's net instead of the port: qb_reg -> y is waived.
    _replace(
        p, "c.sdc", "-through [get_ports qb] -to [get_pins", "-through [get_nets qb] -to [get_pins"
    )


def _edit_through_port_to_other_net(p: Path) -> None:
    # The lone -through output port po becomes the net a_q it is on: a_q ->
    # qb_reg is waived, and po is no longer said.
    _replace(p, "c.sdc", "-through [get_ports po]", "-through [get_nets a_q]")


def _edit_po_on_qb(p: Path) -> None:
    # The output port po moves to qb's net: still no flop-to-flop path
    # passes through it, so both crossings stay listed and po is said.
    _replace(p, "ports.sv", "assign po = a_q;", "assign po = qb;")


@pytest.mark.parametrize(
    ("edit", "listed", "said"),
    [
        (_edit_through_port_to_net, {("a_q", "cb")}, [(_PD, "po"), _QB]),
        (_edit_through_port_to_other_net, {("qb", "ca")}, [_QB, _QB]),
        (_edit_po_on_qb, {("a_q", "cb"), ("qb", "ca")}, [(_PD, "po"), _QB, _QB]),
        (_edit_unrelated, {("a_q", "cb"), ("qb", "ca")}, [(_PD, "po"), _QB, _QB]),
    ],
    ids=["port-to-net", "port-to-other-net", "port-moved", "unrelated"],
)
def test_incremental_matches_full_through_port_direction(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    listed: set[tuple[str, str]],
    said: list[tuple[str, str]],
) -> None:
    src = fixtures_dir / "sdc_port_direction"
    shutil.copy(src / "ports.sv", tmp_path / "ports.sv")
    shutil.copy(src / "through.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {
        (s["signal_name"], s["reader_domain"])
        for s in payload["cdc_suspects"]
        if not s.get("declared_safe")
    } == listed
    assert [(r["source"], r["name"]) for r in payload.get("unmatched_names", [])] == said


# -- #368: lone dropped get_ports alongside same-name get_nets in [list] ------


def _edit_lone_list_drop_net(p: Path) -> None:
    # Remove [get_nets qb] from both commands: only the dropped get_ports qb
    # remains, so qb -> y is listed again.
    text = (p / "c.sdc").read_text()
    (p / "c.sdc").write_text(text.replace("[list [get_ports qb] [get_nets qb]]", "[get_ports qb]"))


def _edit_lone_list_drop_port(p: Path) -> None:
    # Remove [get_ports qb] from both commands: qb -> y stays waived and qb is
    # no longer noted as misdirected.
    text = (p / "c.sdc").read_text()
    (p / "c.sdc").write_text(text.replace("[list [get_ports qb] [get_nets qb]]", "[get_nets qb]"))


@pytest.mark.parametrize(
    ("edit", "listed", "said"),
    [
        (_edit_lone_list_drop_net, {("a_q", "cb"), ("qb", "ca")}, [_QB, _QB]),
        (_edit_lone_list_drop_port, {("a_q", "cb")}, []),
        (_edit_unrelated, {("a_q", "cb")}, [_QB, _QB]),
    ],
    ids=["drop-net", "drop-port", "unrelated"],
)
def test_incremental_matches_full_lone_port_list(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    listed: set[tuple[str, str]],
    said: list[tuple[str, str]],
) -> None:
    """#368: update == build when a lone [list [get_ports qb] [get_nets qb]]
    loses either its net or its port."""
    src = fixtures_dir / "sdc_port_direction"
    shutil.copy(src / "ports.sv", tmp_path / "ports.sv")
    shutil.copy(src / "lone_list.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {
        (s["signal_name"], s["reader_domain"])
        for s in payload["cdc_suspects"]
        if not s.get("declared_safe")
    } == listed
    assert [(r["source"], r["name"]) for r in payload.get("unmatched_names", [])] == said


# -- #365: lone -to [get_ports <input>] on configured top that is also a sub-module


def _edit_sub_top_to_joint(p: Path) -> None:
    # Add -from [get_clocks ca]: switches from applied net reading to #342 drop.
    _replace(p, "c.sdc", "set_false_path -to", "set_false_path -from [get_clocks ca] -to")


def _edit_sub_top_to_net(p: Path) -> None:
    # Switch get_ports to get_nets: still waives, warning disappears.
    _replace(p, "c.sdc", "[get_ports d]", "[get_nets d]")


def _edit_sub_top_drop_inst(p: Path) -> None:
    # Remove blk's instantiation from soc: blk is no longer a sub-module.
    _replace(p, "sub_top.sv", "  blk u_blk(.clk_b(clk_b), .d(a_q), .q(q));", "  assign q = a_q;")


@pytest.mark.parametrize(
    ("edit", "listed", "said"),
    [
        (_edit_sub_top_to_joint, {("d", "clk_b")}, [(_PD, "d", False)]),
        (_edit_sub_top_to_net, set(), []),
        (_edit_sub_top_drop_inst, set(), []),
        (_edit_unrelated, set(), [(_PD, "d", True)]),
    ],
    ids=["to-joint", "to-net", "drop-inst", "unrelated"],
)
def test_incremental_matches_full_configured_sub_top(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    listed: set[tuple[str, str]],
    said: list[tuple[str, str, bool]],
) -> None:
    """#365: update == build when a lone -to [get_ports d] on a configured top
    that is also a sub-module flips to joint, to get_nets, or loses its parent."""
    src = fixtures_dir / "sdc_port_direction"
    shutil.copy(src / "sub_top.sv", tmp_path / "sub_top.sv")
    shutil.copy(src / "sub_top.sdc", tmp_path / "c.sdc")
    opts = BuildOptions(top=["blk"], bounded_link=_BOUNDED_LINK)
    run_build(tmp_path, options=BuildOptions(top=["blk"]))
    edit(tmp_path)
    run_update(tmp_path, options=opts)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path, options=BuildOptions(top=["blk"]))
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {
        (s["signal_name"], s["reader_domain"])
        for s in payload["cdc_suspects"]
        if not s.get("declared_safe")
    } == listed
    assert [
        (r["source"], r["name"], bool(r.get("applied"))) for r in payload.get("unmatched_names", [])
    ] == said


# -- #347: a lone -from output port, top-level or not --------------------------


def _edit_wrap_top(p: Path) -> None:
    # A wrapper instantiates htop: its port qb is a sub-module port now, read
    # as its net (#271), so qb -> y is waived again and the note goes.
    (p / "wrap.sv").write_text(
        "module wrap(input logic ca, cb, d, output logic y, z);\n"
        "  logic qb;\n"
        "  htop u_h(.ca(ca), .cb(cb), .d(d), .qb(qb), .y(y), .z(z));\n"
        "endmodule\n"
    )


def _edit_lone_port_to_pin(p: Path) -> None:
    # -from the port qb becomes u_b's pin: htop.qb -> y is waived, s -> z
    # (side's qb, no longer named) is listed.
    _replace(p, "c.sdc", "-from [get_ports qb]", "-from [get_pins u_b/qb]")


def _edit_qb_internal(p: Path) -> None:
    # htop's qb becomes an internal net and qo the output port: -from qb
    # matches sub-module ports only (#271), both qb crossings are waived.
    _replace(p, "hier.sv", "output logic qb, y, z", "output logic qo, y, z")
    _replace(p, "hier.sv", "logic a_q, s;", "logic a_q, s, qb;\n  assign qo = qb;")


_HIER_I = {("i", "cb")}


@pytest.mark.parametrize(
    ("edit", "listed", "said"),
    [
        (_edit_wrap_top, _HIER_I, [("sdc_port", "qb")]),
        (_edit_lone_port_to_pin, _HIER_I | {("qb", "ca")}, []),  # s -> z
        (_edit_qb_internal, _HIER_I, [("sdc_port", "qb")]),
        (_edit_unrelated, _HIER_I | {("qb", "ca")}, [("sdc_port_waiver", "qb"), _QB]),
    ],
    ids=["wrapped", "port-to-pin", "port-to-net", "unrelated"],
)
def test_incremental_matches_full_lone_port_direction(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    listed: set[tuple[str, str]],
    said: list[tuple[str, str]],
) -> None:
    src = fixtures_dir / "sdc_port_direction"
    shutil.copy(src / "hier.sv", tmp_path / "hier.sv")
    shutil.copy(src / "hier.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {
        (s["signal_name"], s["reader_domain"])
        for s in payload["cdc_suspects"]
        if not s.get("declared_safe")
    } == listed
    assert [(r["source"], r["name"]) for r in payload.get("unmatched_names", [])] == said


# -- #327: a -through net on the combinational path into the crossing ---------


def _edit_through_off_path(p: Path) -> None:
    # m2 no longer reads m1: the path from a_q skips it, m2 is listed.
    _replace(p, "chain.sv", "assign m2 = m1 ^ d;", "assign m2 = a_q ^ d;")


def _edit_through_reconverge(p: Path) -> None:
    # m2 reads a_q beside m1: only one path passes m1, m2 is undecided.
    _replace(p, "chain.sv", "assign m2 = m1 ^ d;", "assign m2 = m1 ^ a_q;")


def _edit_through_on_path(p: Path) -> None:
    # c2 now reads m1: its only path from a_q passes m1, c2 is waived.
    _replace(p, "chain.sv", "c2 = c1 | d;", "c2 = m1 | d;")


@pytest.mark.parametrize(
    ("edit", "listed", "undecided"),
    [
        (_edit_through_off_path, {"c2", "m2"}, 0),
        (_edit_through_reconverge, {"c2", "m2"}, 1),
        (_edit_through_on_path, set(), 0),
        (_edit_unrelated, {"c2"}, 0),
    ],
    ids=["off-path", "reconverge", "on-path", "unrelated"],
)
def test_incremental_matches_full_through_comb(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    listed: set[str],
    undecided: int,
) -> None:
    src = fixtures_dir / "sdc_through_comb"
    shutil.copy(src / "chain.sv", tmp_path / "chain.sv")
    shutil.copy(src / "chain.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    before = json.loads(_clock_summary(tmp_path) or "{}")
    assert {s["signal_name"] for s in before["cdc_suspects"] if not s.get("declared_safe")} == {
        "c2"
    }
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {
        s["signal_name"] for s in payload["cdc_suspects"] if not s.get("declared_safe")
    } == listed
    names = payload.get("unmatched_names", [])
    assert sum(r["source"] == "sdc_undecided_false_path" for r in names) == undecided


# -- #322: unmatched_names source order with undecided false paths -------------


def _edit_order_drop_generated(p: Path) -> None:
    # The generated clock goes: only the undecided false path is left.
    _replace(p, "c.sdc", "create_generated_clock", "# create_generated_clock")


def _edit_order_decide(p: Path) -> None:
    # The cb process no longer drives qb2: -to qb is decided.
    _edit_joint_one_capture_net(p)


def _edit_order_touch(p: Path) -> None:
    _replace(p, "undecided.sv", "endmodule", "  // touched\nendmodule")


@pytest.mark.parametrize(
    ("edit", "sources"),
    [
        (_edit_order_touch, ["sdc_undecided_false_path", "sdc_generated_clock"]),
        (_edit_order_drop_generated, ["sdc_undecided_false_path"]),
        (_edit_order_decide, ["sdc_generated_clock"]),
    ],
    ids=["touch", "drop-generated", "decide"],
)
def test_incremental_matches_full_unmatched_order(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    sources: list[str],
) -> None:
    src = fixtures_dir / "sdc_unmatched_order"
    shutil.copy(src / "undecided.sv", tmp_path / "undecided.sv")
    shutil.copy(src / "c.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert [r["source"] for r in payload.get("unmatched_names", [])] == sources


# -- #315: a clock false path naming only -from or only -to clocks ---------------


def _edit_one_sided_new_clock(p: Path) -> None:
    # A third clock c captures a_q: -from a now covers a -> c too.
    _replace(p, "os.sv", "input logic ca, cb,", "input logic ca, cb, cc,")
    _replace(p, "os.sv", "output logic q,", "output logic qc, q,")
    _replace(p, "os.sv", "endmodule", "  always_ff @(posedge cc) qc <= a_q;\nendmodule")
    _replace(
        p,
        "c.sdc",
        "set_false_path",
        "create_clock -name c -period 5 [get_ports cc]\nset_false_path",
    )


def _edit_one_sided_other_clock(p: Path) -> None:
    # -from a becomes -from b: a -> b is listed plainly, b -> a declared.
    _replace(p, "c.sdc", "-from [get_clocks a]", "-from [get_clocks b]")


def _edit_one_sided_to_two_sided(p: Path) -> None:
    # -from a becomes a -setup half to b: a -> b no longer declared (#280).
    _replace(p, "c.sdc", "-from [get_clocks a]", "-from [get_clocks a] -to [get_clocks b] -setup")


@pytest.mark.parametrize(
    ("edit", "listed"),
    [
        (
            _edit_one_sided_new_clock,
            {("a_q", "cb", True), ("a_q", "cc", True), ("b_q", "ca", False)},
        ),
        (
            _edit_one_sided_other_clock,
            {("a_q", "cb", False), ("b_q", "ca", True)},
        ),
        (_edit_one_sided_to_two_sided, {("a_q", "cb", False), ("b_q", "ca", False)}),
    ],
    ids=["new-clock", "other-clock", "two-sided-half"],
)
def test_incremental_matches_full_one_sided_clock_false_path(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    listed: set[tuple[str, str, bool]],
) -> None:
    src = fixtures_dir / "sdc_one_sided_clock_false_path"
    shutil.copy(src / "os.sv", tmp_path / "os.sv")
    shutil.copy(src / "from.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {
        (s["signal_name"], s["reader_domain"], bool(s.get("declared_async")))
        for s in payload["cdc_suspects"]
        if not s.get("declared_safe")
    } == listed


# -- #311: get_clocks -include_generated_clocks -----------------------------------


def _generated_dropped(p: Path) -> None:
    _replace(p, "groups.sdc", "-include_generated_clocks ", "")


def _generated_added(p: Path) -> None:
    _replace(p, "groups.sdc", "[get_clocks ca]", "[get_clocks -include_generated_clocks ca]")


def _generated_source_lost(p: Path) -> None:
    # cdiv4's chain is cut in the other SDC file: it is no longer added.
    _replace(p, "clocks.sdc", "-source [get_nets div_clk]", "-source [get_nets nosuch]")


def _generated_net_renamed(p: Path) -> None:
    # The net cdiv4's source names is gone from the design.
    _replace(p, "chain.sv", "div_clk", "half_clk")


@pytest.mark.parametrize(
    ("groups", "edit", "listed", "unmatched"),
    [
        ("groups.sdc", _generated_dropped, 2, 0),
        ("named.sdc", _generated_added, 1, 0),
        ("groups.sdc", _generated_source_lost, 2, 1),
        ("groups.sdc", _generated_net_renamed, 2, 2),
        ("groups.sdc", _edit_unrelated, 1, 0),
    ],
    ids=["dropped", "added", "source-lost", "net-renamed", "unrelated"],
)
def test_incremental_matches_full_include_generated_clocks(
    tmp_path: Path,
    fixtures_dir: Path,
    groups: str,
    edit: Callable[[Path], None],
    listed: int,
    unmatched: int,
) -> None:
    """#311: update == build when the -include_generated_clocks flag, a
    generated clock's source in another SDC file, or the source net change."""
    src = fixtures_dir / "sdc_include_generated"
    shutil.copy(src / "chain.sv", tmp_path / "chain.sv")
    shutil.copy(src / "clocks.sdc", tmp_path / "clocks.sdc")
    shutil.copy(src / groups, tmp_path / "groups.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, f"include-generated-{groups}")
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert payload["cdc_suspect_count"] == listed
    assert payload.get("unmatched_name_count", 0) == unmatched


# -- #325: a flagged clock group turned off by a failed guard -------------------


def _guarded_port_added(p: Path) -> None:
    # The top gains the port the guard checks: the flagged group is read.
    _replace(p, "top.sv", "input logic clk_c", "input logic nope")


def _guarded_port_dropped(p: Path) -> None:
    _replace(p, "top.sv", "input logic nope", "input logic clk_c")


def _guarded_none(p: Path) -> None:
    pass


@pytest.mark.parametrize(
    ("before", "edit", "sources"),
    [
        (_guarded_none, _guarded_port_added, ["sdc_generated_clock"]),
        (_guarded_port_added, _guarded_port_dropped, ["sdc_clock_source", "sdc_guard"]),
        (_guarded_none, _edit_unrelated, ["sdc_clock_source", "sdc_guard"]),
    ],
    ids=["guard-holds", "guard-fails", "unrelated"],
)
def test_incremental_matches_full_guarded_generated_group(
    tmp_path: Path,
    fixtures_dir: Path,
    before: Callable[[Path], None],
    edit: Callable[[Path], None],
    sources: list[str],
) -> None:
    """#325: update == build when an HDL edit flips the guard of the only
    group with a -include_generated_clocks object: the generated-clock
    chains are read (and an unknown one said) only while it holds. Else the
    ``-source`` that names no net is said for itself (#533)."""
    src = fixtures_dir / "sdc_guarded_generated"
    shutil.copy(src / "top.sv", tmp_path / "top.sv")
    shutil.copy(src / "off.sdc", tmp_path / "c.sdc")
    before(tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, "guarded-generated")
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert [u["source"] for u in payload["unmatched_names"]] == sources


# -- #326: a unique prefix of a get_* query option --------------------------------


def _abbrev_shortened(p: Path) -> None:
    # -in is still a unique prefix of -include_generated_clocks.
    _replace(p, "c.sdc", "-include ca", "-in ca")


def _abbrev_misspelled(p: Path) -> None:
    # A prefix of no option: the groups are not read, the crossings plain.
    _replace(p, "c.sdc", "-include ca", "-includes ca")


def _abbrev_disambiguated(p: Path) -> None:
    # -hi names -hierarchical alone: the false path through a_q is read.
    _replace(p, "c.sdc", "-h a_q", "-hi a_q")


@pytest.mark.parametrize(
    ("sdc", "edit", "listed", "declared"),
    [
        ("abbrev.sdc", _abbrev_shortened, 2, 2),
        ("abbrev.sdc", _abbrev_misspelled, 2, 0),
        ("ambiguous.sdc", _abbrev_disambiguated, 1, 0),
        ("abbrev.sdc", _edit_unrelated, 2, 2),
    ],
    ids=["shortened", "misspelled", "disambiguated", "unrelated"],
)
def test_incremental_matches_full_query_option_prefix(
    tmp_path: Path,
    fixtures_dir: Path,
    sdc: str,
    edit: Callable[[Path], None],
    listed: int,
    declared: int,
) -> None:
    """#326: update == build when a query option's prefix changes what it
    names (still the option, no option, one option instead of two)."""
    src = fixtures_dir / "sdc_query_abbrev"
    shutil.copy(src / "top.sv", tmp_path / "top.sv")
    shutil.copy(src / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, f"query-option-prefix-{sdc}")
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert payload["cdc_suspect_count"] == listed
    assert sum(1 for s in payload.get("cdc_suspects", ()) if s.get("declared_async")) == declared


# -- #329: a false-path object naming a hierarchical instance ---------------------


def _edit_cells_rename_instance(p: Path) -> None:
    # u_sync becomes u_sink: -to [get_cells u_sync] names nothing, d listed
    # again and the object said.
    _replace(p, "cells.sv", "sub u_sync(", "sub u_sink(")


def _edit_cells_reset_to_comb(p: Path) -> None:
    # -from ca -to u_rst becomes -to u_comb: the reset crossing (CDC and RDC)
    # listed again, u_comb said as holding no flop.
    _replace(p, "c.sdc", "-to [get_cells u_rst]", "-to [get_cells u_comb]")


def _edit_split_rename_instance(p: Path) -> None:
    # u_sync_a becomes u_sync_c: the object names nothing, the module is no
    # longer expanded for it (#279) and its one crossing d is listed.
    _replace(p, "split.sv", "sync1 u_sync_a(", "sync1 u_sync_c(")


@pytest.mark.parametrize(
    ("sv", "edit", "listed", "rdc", "said"),
    [
        # -through u_comb is a set_false_path entry since #340 (no crossing
        # passes through it), sorted by name with the others.
        ("cells", _edit_cells_rename_instance, {"d", "q"}, 0, ["u_comb", "u_comb", "u_sync"]),
        ("cells", _edit_cells_reset_to_comb, {"q", "rst_n"}, 1, ["u_comb", "u_comb", "u_comb"]),
        ("cells", _edit_unrelated, {"q"}, 0, ["u_comb", "u_comb"]),
        ("split", _edit_split_rename_instance, {"d"}, 0, ["u_sync_a"]),
        ("split", _edit_unrelated, {"b_q"}, 0, []),
    ],
    ids=["rename-instance", "reset-to-comb", "cells-unrelated", "split-rename", "split-unrelated"],
)
def test_incremental_matches_full_cell_instances(
    tmp_path: Path,
    fixtures_dir: Path,
    sv: str,
    edit: Callable[[Path], None],
    listed: set[str],
    rdc: int,
    said: list[str],
) -> None:
    src = fixtures_dir / "sdc_cell_instances"
    shutil.copy(src / f"{sv}.sv", tmp_path / f"{sv}.sv")
    shutil.copy(src / f"{sv}.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {s["signal_name"] for s in payload["cdc_suspects"] if not s.get("declared_safe")} == (
        listed
    )
    assert len(payload.get("rdc_crossings", [])) == rdc
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #343: a get_cells path or element names an instance ----------------------


def _edit_paths_rename_parent(p: Path) -> None:
    # u_b becomes u_c: -to u_a/u_b/u_sync names nothing, said, and the copy
    # in u_a/u_c is listed again.
    _replace(p, "paths.sv", "mid u_b(", "mid u_c(")


def _edit_paths_rename_block(p: Path) -> None:
    # gen_blk becomes gen_x: -to gen_blk[*].u_sync names nothing.
    _replace(p, "paths.sv", "begin : gen_blk", "begin : gen_x")


def _edit_paths_retarget(p: Path) -> None:
    # The SDC alone changes (the HDL is clean): u_top/u_sync -> u_m[*]/u_sync.
    _replace(p, "c.sdc", "[get_cells u_top/u_sync]", "[get_cells {u_m[*]/u_sync}]")


@pytest.mark.parametrize(
    ("edit", "waived", "said"),
    [
        (
            _edit_paths_rename_parent,
            ["top.gen_blk[*].u_sync", "top.u_arr[0]", "top.u_top.u_sync"],  # #393
            ["u_a/u_b/u_sync", "u_nope/u_sync", "u_top/u_comb"],
        ),
        (
            _edit_paths_rename_block,
            ["outer.u_b.u_sync", "top.u_arr[0]", "top.u_top.u_sync"],
            ["gen_blk[*].u_sync", "u_nope/u_sync", "u_top/u_comb"],
        ),
        (
            _edit_paths_retarget,
            ["outer.u_b.u_sync", "top.gen_blk[*].u_sync", "top.u_arr[0]", "top.u_m.u_sync"],
            ["u_nope/u_sync", "u_top/u_comb"],
        ),
        (
            _edit_unrelated,
            ["outer.u_b.u_sync", "top.gen_blk[*].u_sync", "top.u_arr[0]", "top.u_top.u_sync"],
            ["u_nope/u_sync", "u_top/u_comb"],
        ),
    ],
    ids=["rename-parent", "rename-block", "retarget", "unrelated"],
)
def test_incremental_matches_full_cell_paths(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    said: list[str],
) -> None:
    """#343: update == build when an edit changes what a get_cells path
    names: a parent instance or generate block renamed, or the SDC alone
    retargeted (the HDL clean, read through the stored indexes)."""
    src = fixtures_dir / "sdc_cell_paths"
    shutil.copy(src / "paths.sv", tmp_path / "paths.sv")
    shutil.copy(src / "paths.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert (
        sorted(i for e in payload.get("cdc_suppressed", ()) for i in e.get("instances", ()))
        == waived
    )
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #352: a get_cells path through a VHDL generate statement ---------------


def _edit_vhdl_rename_loop(p: Path) -> None:
    # GEN_BLK becomes gen_x: -to u_mid/gen_blk[*]/u_sync names nothing.
    _replace(p, "gen.vhd", "GEN_BLK : for", "gen_x : for")


def _edit_vhdl_rename_if(p: Path) -> None:
    # g_if becomes g_iz: -to g_if/u_si names nothing.
    _replace(p, "gen.vhd", "g_if : if", "g_iz : if")


def _edit_vhdl_unnest(p: Path) -> None:
    # The nested if generate becomes a block: outer[0]/inner/u_sn is no
    # longer a loop iteration of an if generate, but the path still names
    # it (a block is a step too), so iteration 0 stays waived (#349).
    _replace(p, "gen.vhd", "inner : if j = 0 generate", "inner : block begin")
    _replace(p, "gen.vhd", "    end generate;\n  end generate;", "    end block;\n  end generate;")


def _edit_vhdl_retarget(p: Path) -> None:
    # The SDC alone changes (the HDL is clean): g_if/u_si -> g_case/u_sc.
    _replace(p, "c.sdc", "[get_cells g_if/u_si]", "[get_cells g_case/u_sc]")


@pytest.mark.parametrize(
    ("edit", "waived", "said"),
    [
        (
            _edit_vhdl_rename_loop,
            ["process@10", "process@22"],
            ["nope_blk[0]/u_sync", "u_mid/gen_blk[*]/u_sync"],
        ),
        (
            _edit_vhdl_rename_if,
            ["process@22", "process@4"],
            ["g_if/u_si", "nope_blk[0]/u_sync"],
        ),
        (
            _edit_vhdl_unnest,
            ["process@10", "process@22", "process@4"],
            ["nope_blk[0]/u_sync"],
        ),
        (
            _edit_vhdl_retarget,
            ["process@16", "process@22", "process@4"],
            ["nope_blk[0]/u_sync"],
        ),
        (
            _edit_unrelated,
            ["process@10", "process@22", "process@4"],
            ["nope_blk[0]/u_sync"],
        ),
    ],
    ids=["rename-loop", "rename-if", "unnest", "retarget", "unrelated"],
)
def test_incremental_matches_full_vhdl_generate_cells(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    said: list[str],
) -> None:
    """#352: update == build when an edit renames a VHDL generate label,
    turns a generate into a block, or retargets the SDC alone."""
    src = fixtures_dir / "vhdl_generate_cells"
    shutil.copy(src / "gen.vhd", tmp_path / "gen.vhd")
    shutil.copy(src / "gen.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert (
        sorted(str(e["reader_id"]).rsplit(".", 1)[-1] for e in payload.get("cdc_suppressed", ()))
        == waived
    )
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #519: registers written as concurrent VHDL assignments -----------------


@pytest.mark.parametrize(
    ("old", "new", "before", "after"),
    [
        (
            "q <= '0' when rst_a_n = '0' else d when rising_edge(clk_b);",
            "q <= d;",
            (1, 1),
            (0, None),
        ),
        (
            "q <= '0' when rst_a_n = '0' else d when rising_edge(clk_b);",
            "q <= '0' when rst_a_n = '0' else d when rising_edge(clk_a);",
            (1, 1),
            (0, None),
        ),
        (
            "rst_a_n <= rst_n when rising_edge(clk_a);",
            "rst_a_n <= rst_n when clk_a = '1';",
            (1, 1),
            (0, None),
        ),
        (
            "q <= '0' when rst_a_n = '0' else d when rising_edge(clk_b);",
            "q <= d and rst_a_n when rising_edge(clk_b);",
            (1, 1),
            (1, None),
        ),
    ],
    ids=["no_register", "same_clock", "launch_no_register", "synchronous_reset"],
)
@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
def test_incremental_matches_full_vhdl_registers(
    tmp_path: Path,
    fixtures_dir: Path,
    old: str,
    new: str,
    before: tuple[int, int | None],
    after: tuple[int, int | None],
    back: bool,
) -> None:
    """#519: update == build when an edit makes a register of an assignment, or
    the reverse, or moves it to another clock."""

    def counts() -> tuple[int, int | None]:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return payload["cdc_suspect_count"], payload.get("rdc_count")

    shutil.copy(fixtures_dir / "vhdl_register" / "reset.vhd", tmp_path)
    if back:
        _replace(tmp_path, "reset.vhd", old, new)
        old, new, before, after = new, old, after, before
    run_build(tmp_path)
    assert counts() == before
    _replace(tmp_path, "reset.vhd", old, new)
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert counts() == after
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #350: register names under an indexed / generate-scoped path ------------


def _edit_register_paths_rename_array(p: Path) -> None:
    # u_arr becomes u_ax: {u_arr[*]/q_reg} names nothing, said.
    _replace(p, "paths.sv", "sync u_arr[1:0](", "sync u_ax[1:0](")


def _edit_register_paths_rename_block(p: Path) -> None:
    # gen_blk becomes gen_x: {gen_blk[*].u_sync/q_reg} names nothing.
    _replace(p, "paths.sv", "begin : gen_blk", "begin : gen_x")


def _edit_register_paths_retarget(p: Path) -> None:
    # The SDC alone changes (the HDL is clean): every element -> element 1.
    _replace(p, "c.sdc", "[get_cells {u_arr[*]/q_reg}]", "[get_cells {u_arr[1]/q_reg}]")


@pytest.mark.parametrize(
    ("edit", "waived", "said"),
    [
        (
            _edit_register_paths_rename_array,
            ["gsync", "isync", "msync"],
            ["u_arr[*]/q_reg", "u_nope[*]/q_reg"],
        ),
        (
            _edit_register_paths_rename_block,
            ["isync", "msync", "sync"],
            ["gen_blk[*].u_sync/q_reg", "u_nope[*]/q_reg"],
        ),
        (
            _edit_register_paths_retarget,
            ["gsync", "isync", "msync", "sync"],
            ["u_nope[*]/q_reg"],
        ),
        (
            _edit_unrelated,
            ["gsync", "isync", "msync", "sync"],
            ["u_nope[*]/q_reg"],
        ),
    ],
    ids=["rename-array", "rename-block", "retarget", "unrelated"],
)
def test_incremental_matches_full_register_paths(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    said: list[str],
) -> None:
    """#350: update == build when an edit changes what a register name
    under an indexed or generate-scoped path names: the array or generate
    block renamed, or the SDC alone retargeted to one element."""
    src = fixtures_dir / "sdc_register_paths"
    shutil.copy(src / "paths.sv", tmp_path / "paths.sv")
    shutil.copy(src / "paths.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert (
        sorted(
            str(e["reader_id"]).split("::process:")[1].split(".")[0]
            for e in payload.get("cdc_suppressed", ())
        )
        == waived
    )
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #351: flattened netlist names (gen_blk_0__u_sync, u_top_u_sync) ---------


def _edit_flat_rename_instance(p: Path) -> None:
    # u_x_y becomes u_w: u_x_y_z reads one way only (u_x/y_z), waived.
    _replace(p, "flat.sv", "xb u_x_y(", "xb u_w(")


def _edit_flat_rename_block(p: Path) -> None:
    # gen_if becomes gen_x: gen_if_u_gi names nothing.
    _replace(p, "flat.sv", "begin : gen_if", "begin : gen_x")


def _edit_flat_add_real_instance(p: Path) -> None:
    # A real instance named u_top_u_sync wins over the flattened reading.
    _replace(
        p,
        "flat.sv",
        "  rsync u_p_u_q(",
        "  sync u_top_u_sync(.clk(clk_b), .d(1'b0), .q());\n  rsync u_p_u_q(",
    )


def _edit_flat_retarget(p: Path) -> None:
    # The SDC alone changes (the HDL is clean): u_top_u_sync -> u_top_u_nope.
    _replace(p, "c.sdc", "[get_cells u_top_u_sync]", "[get_cells u_top_u_nope]")


@pytest.mark.parametrize(
    ("edit", "waived", "said"),
    [
        (
            _edit_flat_rename_instance,
            ["csync", "gsync", "isync", "msync", "rsync"],
            [],
        ),
        (
            _edit_flat_rename_block,
            ["gsync", "msync", "rsync"],
            ["gen_if_u_gi", "u_x_y_z"],
        ),
        (_edit_flat_add_real_instance, ["gsync", "isync", "rsync"], ["u_x_y_z"]),
        (
            _edit_flat_retarget,
            ["gsync", "isync", "rsync"],
            ["u_top_u_nope", "u_x_y_z"],
        ),
        (_edit_unrelated, ["gsync", "isync", "msync", "rsync"], ["u_x_y_z"]),
    ],
    ids=["rename-instance", "rename-block", "real-instance", "retarget", "unrelated"],
)
def test_incremental_matches_full_flattened_names(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    said: list[str],
) -> None:
    """#351: update == build when an edit changes what a flattened
    ``get_cells`` name names: an instance or generate block renamed (one
    reading left, or none), a real instance of that name added, or the SDC
    alone retargeted."""
    src = fixtures_dir / "sdc_flattened_names"
    shutil.copy(src / "flat.sv", tmp_path / "flat.sv")
    shutil.copy(src / "flat.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert (
        sorted(
            str(e["reader_id"]).split("::process:")[1].split(".")[0]
            for e in payload.get("cdc_suppressed", ())
        )
        == waived
    )
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #349: one element of an array or loop, analysed per element ------------


def _edit_elements_resize_array(p: Path) -> None:
    # u_arr gains an element: three copies, u_arr[1] still waived alone.
    _replace(p, "elements.sv", "sync u_arr [1:0]", "sync u_arr [2:0]")
    _replace(p, "elements.sv", "output logic [1:0] qa", "output logic [2:0] qa")


def _edit_elements_loop_bound(p: Path) -> None:
    # gen_blk's bound becomes the parameter: iteration 0 and the others.
    _replace(p, "elements.sv", "i < 2; i++) begin : gen_blk", "i < N; i++) begin : gen_blk")


def _edit_elements_shrink_loop(p: Path) -> None:
    # gen_p's bound becomes a literal 1: gen_p[1] is past it, names nothing.
    _replace(p, "elements.sv", "i < N; i++) begin : gen_p", "i < 1; i++) begin : gen_p")


def _edit_elements_retarget(p: Path) -> None:
    # The SDC alone changes (the HDL is clean): u_arr[1] -> u_arr[0].
    _replace(p, "c.sdc", "[get_cells {u_arr[1]}]", "[get_cells {u_arr[0]}]")


@pytest.mark.parametrize(
    ("edit", "waived", "said"),
    [
        (
            _edit_elements_resize_array,
            [
                "gsync@top.gen_blk[0].u_sync",
                "psync@top.gen_p[1].u_sync",
                "rsync@top.u_r[0]",
                "sync@top.u_arr[1]",
            ],
            ["u_nope[0]", "u_big[3]"],
        ),
        (
            _edit_elements_loop_bound,
            [
                "gsync@top.gen_blk[0].u_sync",
                "psync@top.gen_p[1].u_sync",
                "rsync@top.u_r[0]",
                "sync@top.u_arr[1]",
            ],
            ["u_nope[0]", "u_big[3]"],
        ),
        (
            _edit_elements_shrink_loop,
            ["gsync@top.gen_blk[0].u_sync", "rsync@top.u_r[0]", "sync@top.u_arr[1]"],
            ["gen_p[1].u_sync", "u_nope[0]", "u_big[3]"],
        ),
        (
            _edit_elements_retarget,
            [
                "gsync@top.gen_blk[0].u_sync",
                "psync@top.gen_p[1].u_sync",
                "rsync@top.u_r[0]",
                "sync@top.u_arr[0]",
            ],
            ["u_nope[0]", "u_big[3]"],
        ),
    ],
    ids=["resize-array", "loop-bound", "shrink-loop", "retarget"],
)
def test_incremental_matches_full_element_expansion(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    said: list[str],
) -> None:
    """#349: update == build when an edit changes how an array or loop an
    SDC object names one element of is split: the array resized, a loop's
    bound made a parameter or a literal the element is past, or the SDC
    alone retargeted to another element."""
    src = fixtures_dir / "sdc_element_expansion"
    shutil.copy(src / "elements.sv", tmp_path / "elements.sv")
    shutil.copy(src / "elements.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert (
        sorted(
            "@".join([str(e["reader_id"]).split("::process:")[1].split(".")[0], *e["instances"]])
            for e in payload.get("cdc_suppressed", ())
        )
        == waived
    )
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #340: -through get_cells, the paths through the instance's pins ----------


def _edit_through_rename_instance(p: Path) -> None:
    # u_buf becomes u_bux: -through u_buf names nothing, said, and po is
    # listed again.
    _replace(p, "through.sv", "pass u_buf(", "pass u_bux(")


def _edit_through_every_path(p: Path) -> None:
    # m no longer reads c_q around u_alt: every path passes through it.
    _replace(p, "through.sv", "assign m = z ^ c_q;", "assign m = ~z;")


def _edit_through_retarget(p: Path) -> None:
    # The SDC alone changes (the HDL is clean): u_tap -> u_src.
    _replace(p, "c.sdc", "[get_cells u_tap]", "[get_cells u_src]")


@pytest.mark.parametrize(
    ("edit", "listed", "rdc", "said"),
    [
        (
            _edit_through_rename_instance,
            {"bm", "dd", "m", "po", "sq", "y"},
            0,
            ["u_buf", "u_tap", "u_alt"],
        ),
        (_edit_through_every_path, {"bm", "dd", "sq", "y"}, 0, ["u_tap"]),
        (_edit_through_retarget, {"bm", "dd", "m", "y"}, 0, ["u_alt"]),
        (_edit_unrelated, {"bm", "dd", "m", "sq", "y"}, 0, ["u_tap", "u_alt"]),
    ],
    ids=["rename-instance", "every-path", "retarget", "unrelated"],
)
def test_incremental_matches_full_through_cells(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    listed: set[str],
    rdc: int,
    said: list[str],
) -> None:
    """#340: update == build when an edit changes which crossings pass
    through a -through instance: the instance renamed, a path around it
    removed, or the SDC alone retargeted."""
    src = fixtures_dir / "sdc_through_cells"
    shutil.copy(src / "through.sv", tmp_path / "through.sv")
    shutil.copy(src / "through.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert {s["signal_name"] for s in payload["cdc_suspects"] if not s.get("declared_safe")} == (
        listed
    )
    assert len(payload.get("rdc_crossings", [])) == rdc
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #366: {u_arr[*]} / {gen_blk[*].u_sync} on a shared module ----------------


def _edit_wildcard_rename_array(p: Path) -> None:
    # Rename u_arr -> u_bus: {u_arr[*]} matches nothing, so sync is no longer
    # expanded and its crossing stays listed.
    _replace(p, "shared.sv", "sync u_arr [1:0]", "sync u_bus [1:0]")


def _edit_wildcard_drop_other(p: Path) -> None:
    # Remove u_other: sync is only instantiated by u_arr, so all sync crossings
    # are waived without needing expansion.
    _replace(p, "shared.sv", "  sync u_other (.clk(clk_b), .d(a_r), .q(r));", "  assign r = a_r;")


@pytest.mark.parametrize(
    ("edit", "waived", "listed", "said"),
    [
        (
            _edit_wildcard_rename_array,
            ["gsync@top.gen_blk[*].u_sync"],  # top.u_sync before #393
            ["gsync@top.u_gother", "sync"],
            ["u_arr[*]"],
        ),
        (
            _edit_wildcard_drop_other,
            ["gsync@top.gen_blk[*].u_sync", "sync"],
            ["gsync@top.u_gother"],
            [],
        ),
        (
            _edit_unrelated,
            ["gsync@top.gen_blk[*].u_sync", "sync@top.u_arr"],
            ["gsync@top.u_gother", "sync@top.u_other"],
            [],
        ),
    ],
    ids=["rename-array", "drop-other", "unrelated"],
)
def test_incremental_matches_full_array_wildcard(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    """#366: update == build when {u_arr[*]} / {gen_blk[*].u_sync} loses its
    target or stops sharing a module with another instance."""
    src = fixtures_dir / "sdc_array_wildcard"
    shutil.copy(src / "shared.sv", tmp_path / "shared.sv")
    shutil.copy(src / "wildcard.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")

    def _ends(entries: list[dict[str, object]]) -> list[str]:
        out = []
        for e in entries:
            module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
            insts = e.get("instances")
            inst_list = [str(i) for i in insts] if isinstance(insts, list) else []
            out.append("@".join([module, *inst_list]))
        return sorted(out)

    assert _ends(payload.get("cdc_suppressed", [])) == waived
    assert _ends([e for e in payload["cdc_suspects"] if not e.get("declared_safe")]) == listed
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #367: register/pin path into a module #180 expands from another parent ---


def _edit_overlap_rename_parent(p: Path) -> None:
    # Rename u_top -> u_alt: the SDC paths match nothing and mid stops expanding.
    _replace(p, "overlap.sv", "mid   u_top(", "mid   u_alt(")


def _edit_overlap_same_clock_other(p: Path) -> None:
    # Put both other instances on clk_b so #180 no longer expands other; #279
    # still expands mid on its own.
    _replace(p, "overlap.sv", "other u_o0 (.clk(clk_a),", "other u_o0 (.clk(clk_b),")


@pytest.mark.parametrize(
    ("edit", "waived", "listed", "said"),
    [
        (
            _edit_overlap_rename_parent,
            [],
            ["sync@mid.u_sync"],
            ["u_top/u_sync/d", "u_top/u_sync/q_reg", "u_top/u_sync/q_reg/D"],
        ),
        (
            _edit_overlap_same_clock_other,
            ["sync@top.u_top.u_sync"],
            ["sync@top.u_m.u_sync"],
            [],
        ),
        (
            _edit_unrelated,
            ["sync@top.u_top.u_sync"],
            ["sync@top.u_m.u_sync"],
            [],
        ),
    ],
    ids=["rename-parent", "drop-180-collapse", "unrelated"],
)
def test_incremental_matches_full_expansion_overlap(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    """#367: update == build when a register/pin path into a #180-expanded
    module loses its parent instance or #180's collapse goes away."""
    src = fixtures_dir / "sdc_expansion_overlap"
    shutil.copy(src / "overlap.sv", tmp_path / "overlap.sv")
    shutil.copy(src / "overlap.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")

    def _ends(entries: list[dict[str, object]]) -> list[str]:
        out = []
        for e in entries:
            module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
            insts = e.get("instances")
            inst_list = [str(i) for i in insts] if isinstance(insts, list) else []
            out.append("@".join([module, *inst_list]))
        return sorted(out)

    assert _ends(payload.get("cdc_suppressed", [])) == waived
    assert _ends([e for e in payload["cdc_suspects"] if not e.get("declared_safe")]) == listed
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #370: parameter-resolved loop and array bounds --------------------------


def _edit_param_bounds_grow_n(p: Path) -> None:
    # N = 2 -> N = 6: gen_p[5].u_sync moves from out-of-range to waived.
    _replace(p, "params.sv", "parameter int N = 2", "parameter int N = 6")
    _replace(p, "params.sv", "output logic [1:0] qp", "output logic [5:0] qp")


def _edit_param_bounds_shrink_l(p: Path) -> None:
    # L = 2 -> L = 1: gen_l[1].u_sync and u_pa[1] move past bounds (unmatched).
    _replace(p, "params.sv", "localparam int L = 2;", "localparam int L = 1;")


def _edit_param_bounds_shrink_override(p: Path) -> None:
    # mid #(.M(3)) -> mid #(.M(2)): u_mid/gen_m[2].u_sync moves past bounds.
    _replace(p, "params.sv", "mid #(.M(3)) u_mid", "mid #(.M(2)) u_mid")


def _edit_param_bounds_define_u(p: Path) -> None:
    # U = UNKNOWN_VAL -> U = 2: gen_u[1].u_sync moves from undecided to waived.
    _replace(p, "params.sv", "parameter int U = UNKNOWN_VAL", "parameter int U = 2")


@pytest.mark.parametrize(
    ("edit", "waived", "said"),
    [
        (
            _edit_param_bounds_grow_n,
            [
                "async_@top.u_pa[1]",
                "lsync@top.gen_l[1].u_sync",
                "msync@mid.gen_m[2].u_sync",
                "psync@top.gen_p[1].u_sync@top.gen_p[5].u_sync",
            ],
            ["gen_u[1].u_sync"],
        ),
        (
            _edit_param_bounds_shrink_l,
            [
                "msync@mid.gen_m[2].u_sync",
                "psync@top.gen_p[1].u_sync",
            ],
            ["gen_l[1].u_sync", "gen_p[5].u_sync", "u_pa[1]", "gen_u[1].u_sync"],
        ),
        (
            _edit_param_bounds_shrink_override,
            [
                "async_@top.u_pa[1]",
                "lsync@top.gen_l[1].u_sync",
                "psync@top.gen_p[1].u_sync",
            ],
            ["gen_p[5].u_sync", "u_mid/gen_m[2].u_sync", "gen_u[1].u_sync"],
        ),
        (
            _edit_param_bounds_define_u,
            [
                "async_@top.u_pa[1]",
                "lsync@top.gen_l[1].u_sync",
                "msync@mid.gen_m[2].u_sync",
                "psync@top.gen_p[1].u_sync",
                "usync@top.gen_u[1].u_sync",
            ],
            ["gen_p[5].u_sync"],
        ),
    ],
    ids=["grow-n", "shrink-l", "shrink-override", "define-u"],
)
def test_incremental_matches_full_param_bounds(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    said: list[str],
) -> None:
    """#370: update == build when an edit changes a parameter, localparam,
    instantiation override, or unknown parameter bound."""
    src = fixtures_dir / "sdc_param_bounds"
    shutil.copy(src / "params.sv", tmp_path / "params.sv")
    shutil.copy(src / "params.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert (
        sorted(
            "@".join([str(e["reader_id"]).split("::process:")[1].split(".")[0], *e["instances"]])
            for e in payload.get("cdc_suppressed", ())
        )
        == waived
    )
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #369: per-element slicing of SV instance-array port connections ---------


def _edit_slice_narrow_qa(p: Path) -> None:
    # qa [1:0] -> scalar qa: no longer N * formal_width, so u_arr[1]/q_reg becomes undecided.
    _replace(p, "case_b.sv", "output logic [1:0] qa,", "output logic qa,")


def _edit_slice_widen_qs(p: Path) -> None:
    # scalar qs -> [1:0] qs: u_shared[1]/q_reg flips from undecided to waived.
    _replace(p, "case_b.sv", "output logic qs)", "output logic [1:0] qs)")


def _edit_slice_grow_array_mismatch(p: Path) -> None:
    # u_arr [1:0] -> [2:0] with [1:0] qa: width mismatch (2 != 3*1), stays undecided.
    _replace(p, "case_b.sv", "sync u_arr [1:0]", "sync u_arr [2:0]")


@pytest.mark.parametrize(
    ("edit", "waived", "said"),
    [
        (_edit_slice_narrow_qa, [], ["u_arr[1]/q_reg", "u_shared[1]/q_reg"]),
        (_edit_slice_widen_qs, ["ssync@top.u_shared[1]", "sync@top.u_arr[1]"], []),
        (_edit_slice_grow_array_mismatch, [], ["u_arr[1]/q_reg", "u_shared[1]/q_reg"]),
        (_edit_unrelated, ["sync@top.u_arr[1]"], ["u_shared[1]/q_reg"]),
    ],
    ids=["narrow-qa", "widen-qs", "grow-array-mismatch", "unrelated"],
)
def test_incremental_matches_full_array_port_slice(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    said: list[str],
) -> None:
    """#369: update == build when an edit flips whether an instance array's
    port actual width matches element_count * formal_width."""
    src = fixtures_dir / "sdc_array_port_slice"
    shutil.copy(src / "case_b.sv", tmp_path / "case_b.sv")
    shutil.copy(src / "case_b.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert (
        sorted(
            "@".join([str(e["reader_id"]).split("::process:")[1].split(".")[0], *e["instances"]])
            for e in payload.get("cdc_suppressed", ())
        )
        == waived
    )
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #371: if/case-generate nested inside for-generate -----------------------


def _edit_nested_flip_cond(p: Path) -> None:
    # Flip if (j == 0) -> if (j == 1): outer[0] becomes absent, outer[1] becomes waived.
    _replace(p, "nested.sv", "if (j == 0) begin : inner", "if (j == 1) begin : inner")


def _edit_nested_define_unk(p: Path) -> None:
    # UNK = UNKNOWN_VAL -> UNK = 0: outer[0].unk_if.u_su flips from undecided to waived.
    _replace(p, "nested.sv", "parameter int UNK = UNKNOWN_VAL", "parameter int UNK = 0")


def _edit_nested_drop_case_arm(p: Path) -> None:
    # case (k) 0, 2 -> 1, 2: couter[0].cg.u_sc becomes absent.
    _replace(p, "nested.sv", "0, 2: begin : cg", "1, 2: begin : cg")


@pytest.mark.parametrize(
    ("edit", "waived", "said"),
    [
        (
            _edit_nested_flip_cond,
            ["sync_c@top.couter[0].cg.u_sc", "sync_n@top.outer[1].inner.u_sn"],
            ["outer[0].inner.u_sn", "outer[0].unk_if.u_su"],
        ),
        (
            _edit_nested_define_unk,
            [
                "sync_c@top.couter[0].cg.u_sc",
                "sync_n@top.outer[0].inner.u_sn",
                "sync_u@top.outer[0].unk_if.u_su",
            ],
            ["outer[1].inner.u_sn"],
        ),
        (
            _edit_nested_drop_case_arm,
            ["sync_n@top.outer[0].inner.u_sn"],
            ["couter[0].cg.u_sc", "outer[1].inner.u_sn", "outer[0].unk_if.u_su"],
        ),
        (
            _edit_unrelated,
            ["sync_c@top.couter[0].cg.u_sc", "sync_n@top.outer[0].inner.u_sn"],
            ["outer[1].inner.u_sn", "outer[0].unk_if.u_su"],
        ),
    ],
    ids=["flip-cond", "define-unk", "drop-case-arm", "unrelated"],
)
def test_incremental_matches_full_nested_generate(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    said: list[str],
) -> None:
    """#371: update == build when an edit flips an enclosing if/case-generate
    condition inside a for-generate loop."""
    src = fixtures_dir / "sdc_nested_generate"
    shutil.copy(src / "nested.sv", tmp_path / "nested.sv")
    shutil.copy(src / "nested_sv.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert (
        sorted(
            "@".join([str(e["reader_id"]).split("::process:")[1].split(".")[0], *e["instances"]])
            for e in payload.get("cdc_suppressed", ())
        )
        == waived
    )
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #372: ambiguous flattened get_cells hints -------------------------------


def _edit_flat_rename_disambiguate(p: Path) -> None:
    # Renaming u_x_y -> u_w makes u_x_y_z unambiguous (u_x/y_z) and clears flat_ambiguous.
    _replace(p, "ambig.sv", "xb u_x_y   (", "xb u_w     (")


def _edit_flat_drop_fourth(p: Path) -> None:
    # Renaming u_a_b_c -> u_z_b_c drops 4-way u_a_b_c_d to 3-way (no flattened_count).
    _replace(p, "ambig.sv", "mabc u_a_b_c(", "mabc u_z_b_c(")


def _edit_flat_introduce_ambiguity(p: Path) -> None:
    # Starting unambiguous (u_w), renaming u_w -> u_x_y introduces ambiguity on clean c.sdc.
    _replace(p, "ambig.sv", "xb u_w     (", "xb u_x_y   (")


@pytest.mark.parametrize(
    ("start_unambiguous", "edit", "expected_unmatched"),
    [
        (
            False,
            _edit_flat_rename_disambiguate,
            [
                {
                    "source": "set_false_path",
                    "name": "u_a_b_c_d",
                    "file": "c.sdc",
                    "line": 4,
                    "flattened": ["u_a/b/c_d", "u_a/b_c_d", "u_a_b/c_d"],
                    "flattened_count": 4,
                },
            ],
        ),
        (
            False,
            _edit_flat_drop_fourth,
            [
                {
                    "source": "set_false_path",
                    "name": "u_a_b_c_d",
                    "file": "c.sdc",
                    "line": 4,
                    "flattened": ["u_a/b/c_d", "u_a/b_c_d", "u_a_b/c_d"],
                },
                {
                    "source": "set_false_path",
                    "name": "u_x_y_z",
                    "file": "c.sdc",
                    "line": 3,
                    "flattened": ["u_x/y_z", "u_x_y/z"],
                },
            ],
        ),
        (
            True,
            _edit_flat_introduce_ambiguity,
            [
                {
                    "source": "set_false_path",
                    "name": "u_a_b_c_d",
                    "file": "c.sdc",
                    "line": 4,
                    "flattened": ["u_a/b/c_d", "u_a/b_c_d", "u_a_b/c_d"],
                    "flattened_count": 4,
                },
                {
                    "source": "set_false_path",
                    "name": "u_x_y_z",
                    "file": "c.sdc",
                    "line": 3,
                    "flattened": ["u_x/y_z", "u_x_y/z"],
                },
            ],
        ),
        (
            False,
            _edit_unrelated,
            [
                {
                    "source": "set_false_path",
                    "name": "u_a_b_c_d",
                    "file": "c.sdc",
                    "line": 4,
                    "flattened": ["u_a/b/c_d", "u_a/b_c_d", "u_a_b/c_d"],
                    "flattened_count": 4,
                },
                {
                    "source": "set_false_path",
                    "name": "u_x_y_z",
                    "file": "c.sdc",
                    "line": 3,
                    "flattened": ["u_x/y_z", "u_x_y/z"],
                },
            ],
        ),
    ],
    ids=["disambiguate", "drop-fourth", "introduce-ambiguity", "unrelated"],
)
def test_incremental_matches_full_flattened_ambiguous(
    tmp_path: Path,
    fixtures_dir: Path,
    start_unambiguous: bool,
    edit: Callable[[Path], None],
    expected_unmatched: list[dict[str, object]],
) -> None:
    """#372: update == build (nodes, edges, and clock_domains) when an HDL edit
    clears, shrinks, or introduces flattened-name ambiguity on a clean SDC file."""
    src = fixtures_dir / "sdc_flattened_ambiguous"
    sv = (src / "ambig.sv").read_text()
    if start_unambiguous:
        sv = sv.replace("xb u_x_y   (", "xb u_w     (", 1)
    (tmp_path / "ambig.sv").write_text(sv)
    (tmp_path / "c.sdc").write_text(
        (src / "ambig.sdc").read_text() + "set_false_path -to [get_cells u_a_b_c_d]\n"
    )
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    # Also verify incremental clock_domains summary equals full build.
    # Re-run build-before-edit cycle so we capture the incremental summary directly.
    (tmp_path / "ambig.sv").write_text(sv)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert payload.get("unmatched_names") == expected_unmatched


# -- #392: get_nets / get_pins / clock objects under a flattened prefix -----


def _edit_objs_disambiguate(p: Path) -> None:
    # Renaming u_x_y -> u_w makes u_x_y_z/n read only as u_x/y_z/n.
    _replace(p, "objs.sv", "mid_b u_x_y (", "mid_b u_w   (")


def _edit_objs_introduce(p: Path) -> None:
    # Starting from u_w, renaming it back to u_x_y makes the objects ambiguous.
    _replace(p, "objs.sv", "mid_b u_w   (", "mid_b u_x_y (")


_OBJS_FLAT = [
    {
        "source": "set_case_analysis",
        "name": "u_x_y_z/n",
        "file": "c.sdc",
        "line": 5,
        "flattened": ["u_x/y_z/n", "u_x_y/z/n"],
        "flattened_instance": False,
    },
    {
        "source": "sdc_clock",
        "name": "u_x_y_z/n",
        "clock": "z",
        "file": "c.sdc",
        "line": 6,
        "flattened": ["u_x/y_z/n", "u_x_y/z/n"],
        "flattened_instance": False,
    },
    {
        "source": "set_false_path",
        "name": "u_x_y_z/n",
        "file": "c.sdc",
        "line": 3,
        "flattened": ["u_x/y_z/n", "u_x_y/z/n"],
        "flattened_instance": False,
    },
    {
        "source": "set_false_path",
        "name": "u_x_y_z/q_reg/D",
        "file": "c.sdc",
        "line": 4,
        "flattened": ["u_x/y_z/q_reg/D", "u_x_y/z/q_reg/D"],
        "flattened_instance": False,
    },
]


@pytest.mark.parametrize(
    ("start_unambiguous", "edit", "expected_flat"),
    [
        (False, _edit_objs_disambiguate, {}),
        (True, _edit_objs_introduce, {(r["source"], r["name"]): r for r in _OBJS_FLAT}),
        (False, _edit_unrelated, {(r["source"], r["name"]): r for r in _OBJS_FLAT}),
    ],
    ids=["disambiguate", "introduce-ambiguity", "unrelated"],
)
def test_incremental_matches_full_flattened_objects(
    tmp_path: Path,
    fixtures_dir: Path,
    start_unambiguous: bool,
    edit: Callable[[Path], None],
    expected_flat: dict[tuple[str, str], dict[str, object]],
) -> None:
    """#392: update == build (nodes, edges, clock_domains) when an HDL edit
    clears or introduces the ambiguity of get_nets / get_pins objects under
    a flattened prefix, on set_false_path, set_case_analysis and a
    create_clock (whose CLOCK node's flat_ambiguous attr is cleared and
    re-set on update too)."""
    src = fixtures_dir / "sdc_flattened_objects"
    sv = (src / "objs.sv").read_text()
    if start_unambiguous:
        sv = sv.replace("mid_b u_x_y (", "mid_b u_w   (", 1)
    (tmp_path / "objs.sv").write_text(sv)
    (tmp_path / "c.sdc").write_text((src / "objs.sdc").read_text())
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    (tmp_path / "objs.sv").write_text(sv)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    flat = {
        (r["source"], r["name"]): r for r in payload.get("unmatched_names", []) if "flattened" in r
    }
    assert flat == expected_flat


# -- #396: flattened readings marked as paths or instance paths --------------


def _edit_hint_disambiguate(p: Path) -> None:
    _replace(p, "hint.sv", "mid_b u_x_y (", "mid_b u_w   (")


def _edit_hint_introduce(p: Path) -> None:
    _replace(p, "hint.sv", "mid_b u_w   (", "mid_b u_x_y (")


@pytest.mark.parametrize(
    ("start_unambiguous", "edit", "ambiguous"),
    [
        (False, _edit_hint_disambiguate, False),
        (True, _edit_hint_introduce, True),
        (False, _edit_unrelated, True),
    ],
    ids=["disambiguate", "introduce-ambiguity", "unrelated"],
)
def test_incremental_matches_full_flat_hint_wording(
    tmp_path: Path,
    fixtures_dir: Path,
    start_unambiguous: bool,
    edit: Callable[[Path], None],
    ambiguous: bool,
) -> None:
    """#396: update == build (nodes, edges, clock_domains) when an HDL edit
    clears or introduces the ambiguity: the flat_ambiguous attr's marked
    ``{"paths", "instance": false}`` values and plain instance lists are
    set or cleared alike, and ``flattened_instance: false`` follows."""
    src = fixtures_dir / "sdc_flat_hint_wording"
    sv = (src / "hint.sv").read_text()
    if start_unambiguous:
        sv = sv.replace("mid_b u_x_y (", "mid_b u_w   (", 1)
    (tmp_path / "hint.sv").write_text(sv)
    (tmp_path / "c.sdc").write_text((src / "hint.sdc").read_text())
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    (tmp_path / "hint.sv").write_text(sv)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    marks = {
        (r["source"], r["line"]): r.get("flattened_instance", True)
        for r in payload.get("unmatched_names", [])
        if "flattened" in r
    }
    if not ambiguous:
        assert marks == {}
        return
    assert marks == {
        ("set_case_analysis", 12): True,
        ("set_case_analysis", 9): False,
        ("sdc_clock", 10): False,
        ("set_false_path", 11): True,
        **{("set_false_path", line): False for line in range(3, 9)},
    }


# -- #397: only the readings that hold the object count ----------------------


def _edit_leaf_add_n(p: Path) -> None:
    # leaf_b gains n: u_x_y/z/n exists too, so u_x_y_z/n reads both ways.
    _replace(p, "leaf.sv", "  logic m;\n", "  logic m, n;\n  assign n = m;\n")


def _edit_leaf_drop_n(p: Path) -> None:
    _replace(p, "leaf.sv", "  logic m, n;\n  assign n = m;\n", "  logic m;\n")


@pytest.mark.parametrize(
    ("start_with_n", "edit", "ambiguous"),
    [
        (False, _edit_leaf_add_n, True),
        (True, _edit_leaf_drop_n, False),
        (False, _edit_unrelated, False),
    ],
    ids=["reading-starts-holding", "reading-stops-holding", "unrelated"],
)
def test_incremental_matches_full_flattened_leaf(
    tmp_path: Path,
    fixtures_dir: Path,
    start_with_n: bool,
    edit: Callable[[Path], None],
    ambiguous: bool,
) -> None:
    """#397: update == build (nodes, edges, clock_domains) when an HDL edit
    makes a second reading of a flattened prefix hold the object, or stop
    holding it: the flat_ambiguous attr is set or cleared and the object's
    via edge comes and goes."""
    src = fixtures_dir / "sdc_flattened_leaf"
    sv = (src / "leaf.sv").read_text()
    if start_with_n:
        sv = sv.replace("  logic m;\n", "  logic m, n;\n  assign n = m;\n", 1)
    (tmp_path / "leaf.sv").write_text(sv)
    (tmp_path / "c.sdc").write_text((src / "leaf.sdc").read_text())
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    (tmp_path / "leaf.sv").write_text(sv)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    flat = {r["name"] for r in payload.get("unmatched_names", []) if "flattened" in r}
    expected = {"u_x_y_z/q_reg/D"}
    if ambiguous:
        expected |= {"u_x_y_z/n", "u_x_y_z/n_reg"}
    assert flat == expected


# -- #373.1: globs inside flattened get_cells steps --------------------------


def _edit_flat_glob_shrink_tri(p: Path) -> None:
    # Shrinking gen_tri from 3 -> 2 makes gen_tri_[01]__u_sync cover all iterations.
    _replace(p, "globs.sv", "for (genvar k = 0; k < 3; k++)", "for (genvar k = 0; k < 2; k++)")


def _edit_flat_glob_disambiguate(p: Path) -> None:
    # Renaming u_x_y -> u_w makes u_x_?_z unambiguous (u_x/y_z).
    _replace(p, "globs.sv", "xb u_x_y(", "xb u_w(")


@pytest.mark.parametrize(
    ("edit", "waived", "unmatched_names"),
    [
        (_edit_flat_glob_shrink_tri, ["gsync", "tsync"], ["u_x_?_z"]),
        (
            _edit_flat_glob_disambiguate,
            ["csync", "gsync", "tsync@top.gen_tri[0].u_sync@top.gen_tri[1].u_sync"],
            [],
        ),
        (
            _edit_unrelated,
            ["gsync", "tsync@top.gen_tri[0].u_sync@top.gen_tri[1].u_sync"],
            ["u_x_?_z"],
        ),
    ],
    ids=["shrink-tri", "disambiguate-glob", "unrelated"],
)
def test_incremental_matches_full_flattened_globs(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    unmatched_names: list[str],
) -> None:
    """#373.1: update == build when an HDL edit changes loop bounds or
    ambiguity matched by a flattened get_cells glob."""
    src = fixtures_dir / "sdc_flattened_globs"
    sv = (src / "globs.sv").read_text()
    (tmp_path / "globs.sv").write_text(sv)
    shutil.copy(src / "globs.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    (tmp_path / "globs.sv").write_text(sv)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert (
        sorted(
            "@".join(
                [
                    str(e["reader_id"]).split("::process:")[1].split(".")[0],
                    *e.get("instances", ()),
                ]
            )
            for e in payload.get("cdc_suppressed", ())
        )
        == waived
    )
    assert [r["name"] for r in payload.get("unmatched_names", [])] == unmatched_names


# -- #373.2: registers folded into their instance's flattened name -----------


def _edit_folded_rename_reg(p: Path) -> None:
    # Renaming msync's flop q -> q2 makes u_top_u_sync_q_reg match no net.
    _replace(
        p,
        "folded.sv",
        "output logic q, output logic [1:0] qv",
        "output logic q2, output logic [1:0] qv",
    )
    _replace(
        p,
        "folded.sv",
        "always_ff @(posedge clk) q <= d;\n  always_ff @(posedge clk) qv",
        "always_ff @(posedge clk) q2 <= d;\n  always_ff @(posedge clk) qv",
    )
    _replace(p, "folded.sv", ".q(q), .qv(qv)", ".q2(q), .qv(qv)")


def _edit_folded_disambiguate(p: Path) -> None:
    # Renaming u_x_y -> u_w makes u_x_y_z_q_reg unambiguous (u_x/y_z/q_reg).
    _replace(p, "folded.sv", "xb u_x_y(", "xb u_w(")


@pytest.mark.parametrize(
    ("edit", "waived_mods", "unmatched"),
    [
        (
            _edit_folded_rename_reg,
            ["gsync@top.gen_blk[0].u_sync"],
            ["u_top_u_sync_q_reg", "u_x_y_z_q_reg"],
        ),
        (_edit_folded_disambiguate, ["csync", "gsync@top.gen_blk[0].u_sync", "msync"], []),
        (_edit_unrelated, ["gsync@top.gen_blk[0].u_sync", "msync"], ["u_x_y_z_q_reg"]),
    ],
    ids=["rename-reg", "disambiguate-folded-reg", "unrelated"],
)
def test_incremental_matches_full_flattened_folded_reg(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived_mods: list[str],
    unmatched: list[str],
) -> None:
    """#373.2: update == build when an HDL edit renames a folded register or
    disambiguates a folded register name on a clean SDC file."""
    src = fixtures_dir / "sdc_flattened_folded_reg"
    sv = (src / "folded.sv").read_text()
    (tmp_path / "folded.sv").write_text(sv)
    shutil.copy(src / "folded.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    (tmp_path / "folded.sv").write_text(sv)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert (
        sorted(
            "@".join(
                [
                    str(e["reader_id"]).split("::process:")[1].split(".")[0],
                    *e.get("instances", ()),
                ]
            )
            for e in payload.get("cdc_suppressed", ())
        )
        == waived_mods
    )
    assert [r["name"] for r in payload.get("unmatched_names", [])] == unmatched


# -- #373.3: Quartus `:` and custom hierarchy separators ---------------------


def _edit_sep_remove_reset(p: Path) -> None:
    # Removing `set_hierarchy_separator /` keeps `|` active so `gen_if|u_gi` resolves.
    _replace(p, "sep.sdc", "set_hierarchy_separator /\n", "")


def _edit_sep_rename_utop(p: Path) -> None:
    # Renaming u_top -> u_top2 breaks both `u_top:u_sync` and `u_top|u_sync|q_reg|D`.
    _replace(p, "sep.sv", "mid u_top(", "mid u_top2(")


@pytest.mark.parametrize(
    ("edit", "waived_mods", "unmatched"),
    [
        (
            _edit_sep_remove_reset,
            ["gsync@top.gen_blk[0].u_sync", "hsync", "isync", "msync"],
            [],
        ),
        (
            _edit_sep_rename_utop,
            ["gsync@top.gen_blk[0].u_sync", "hsync"],
            ["gen_if|u_gi", "u_top:u_sync", "u_top|u_sync|q_reg|D"],
        ),
        (
            _edit_unrelated,
            ["gsync@top.gen_blk[0].u_sync", "hsync", "msync"],
            ["gen_if|u_gi"],
        ),
    ],
    ids=["remove-sep-reset", "rename-utop", "unrelated"],
)
def test_incremental_matches_full_hierarchy_separators(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived_mods: list[str],
    unmatched: list[str],
) -> None:
    """#373.3: update == build when editing set_hierarchy_separator or HDL targets."""
    src = fixtures_dir / "sdc_hierarchy_separators"
    sv = (src / "sep.sv").read_text()
    sdc = (src / "sep.sdc").read_text()
    (tmp_path / "sep.sv").write_text(sv)
    (tmp_path / "sep.sdc").write_text(sdc)
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    (tmp_path / "sep.sv").write_text(sv)
    (tmp_path / "sep.sdc").write_text(sdc)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert (
        sorted(
            "@".join(
                [
                    str(e["reader_id"]).split("::process:")[1].split(".")[0],
                    *e.get("instances", ()),
                ]
            )
            for e in payload.get("cdc_suppressed", ())
        )
        == waived_mods
    )
    assert [r["name"] for r in payload.get("unmatched_names", [])] == unmatched


def test_incremental_matches_full_config_hierarchy_separator(
    tmp_path: Path,
    fixtures_dir: Path,
) -> None:
    """#373.3: changing [sdc] hierarchy_separator invalidates and re-links cleanly."""
    src = fixtures_dir / "sdc_hierarchy_separators"
    shutil.copy(src / "sep.sv", tmp_path / "sep.sv")
    shutil.copy(src / "clocks.sdc", tmp_path / "clocks.sdc")
    (tmp_path / "c.sdc").write_text("set_false_path -to [get_cells u_top|u_sync]\n")

    run_build(tmp_path, options=BuildOptions(hierarchy_separator="/"))
    run_update(
        tmp_path,
        options=BuildOptions(bounded_link=_BOUNDED_LINK, hierarchy_separator="|"),
    )
    inc_pipe = _clock_summary(tmp_path)
    run_build(tmp_path, options=BuildOptions(hierarchy_separator="|"))
    full_pipe = _clock_summary(tmp_path)
    assert inc_pipe == full_pipe
    pipe_payload = json.loads(inc_pipe or "{}")
    assert [
        str(e["reader_id"]).split("::process:")[1].split(".")[0]
        for e in pipe_payload.get("cdc_suppressed", ())
    ] == ["msync"]
    assert pipe_payload.get("unmatched_names", []) == []

    # Switching back to "/" drops the waiver and re-reports u_top|u_sync.
    run_update(
        tmp_path,
        options=BuildOptions(bounded_link=_BOUNDED_LINK, hierarchy_separator="/"),
    )
    inc_slash = _clock_summary(tmp_path)
    run_build(tmp_path, options=BuildOptions(hierarchy_separator="/"))
    assert inc_slash == _clock_summary(tmp_path)
    slash_payload = json.loads(inc_slash or "{}")
    assert slash_payload.get("cdc_suppressed", ()) == []
    assert [r["name"] for r in slash_payload.get("unmatched_names", [])] == ["u_top|u_sync"]


# -- #387: Quartus-form get_nets on one array element ------------------------


def _edit_net_elements_resize(p: Path) -> None:
    # N = 3 -> 2: u:1 still names an element; u[2] is gone.
    _replace(p, "array.sv", "parameter N = 3", "parameter N = 2")


def _edit_net_elements_out_of_range(p: Path) -> None:
    # N = 3 -> 1: u:1 is past the array, so it names no net.
    _replace(p, "array.sv", "parameter N = 3", "parameter N = 1")


def _edit_net_elements_retarget(p: Path) -> None:
    # The SDC alone changes (the HDL is clean): u:1 -> u:2.
    _replace(p, "c.sdc", "{u:1:a_q}", "{u:2:a_q}")


def _edit_net_elements_past_cap(p: Path) -> None:
    # N = 3 -> 65: past the element cap, so the array is not split.
    _replace(p, "array.sv", "parameter N = 3", "parameter N = 65")


@pytest.mark.parametrize(
    ("edit", "waived", "listed", "said"),
    [
        (_edit_net_elements_resize, ["leaf@top.u[1]"], ["leaf@top.u[0]"], []),
        (_edit_net_elements_out_of_range, [], ["leaf"], ["u:1:a_q"]),
        (_edit_net_elements_retarget, ["leaf@top.u[2]"], ["leaf@top.u[0]@top.u[1]"], []),
        (_edit_net_elements_past_cap, [], ["leaf"], ["u:1:a_q"]),
    ],
    ids=["resize-array", "out-of-range", "retarget", "past-cap"],
)
def test_incremental_matches_full_net_elements(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    """#387: update == build when an edit changes how an array a
    Quartus-form get_nets object names one element of is split: resized,
    the element past the array, past the element cap, or the SDC alone
    retargeted to another element."""
    src = fixtures_dir / "sdc_net_elements"
    shutil.copy(src / "array.sv", tmp_path / "array.sv")
    shutil.copy(src / "array.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")

    def end(e: dict[str, Any]) -> str:
        module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
        return "@".join([module, *e.get("instances", ())])

    assert sorted(end(e) for e in payload.get("cdc_suppressed", ())) == waived
    assert sorted(end(e) for e in payload["cdc_suspects"]) == listed
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #388: Vivado-form get_nets through an array element / generate scope -----

_NET_PATHS_SDC = (
    "create_clock -name a -period 5 [get_ports ca]\n"
    "create_clock -name b -period 7 [get_ports cb]\n"
    "set_false_path -through [get_nets {u[1]/a_q}]\n"
)


def _edit_net_paths_retarget(p: Path) -> None:
    # The SDC alone changes (the HDL is clean): u[1] -> u[2].
    _replace(p, "c.sdc", "{u[1]/a_q}", "{u[2]/a_q}")


def _edit_net_paths_every(p: Path) -> None:
    # The SDC alone changes: one element -> every element.
    _replace(p, "c.sdc", "{u[1]/a_q}", "{u[*]/a_q}")


@pytest.mark.parametrize(
    ("edit", "waived", "listed", "said"),
    [
        (_edit_net_elements_resize, ["leaf@top.u[1]"], ["leaf@top.u[0]"], []),
        (_edit_net_elements_out_of_range, [], ["leaf"], ["u[1]/a_q"]),
        (_edit_net_paths_retarget, ["leaf@top.u[2]"], ["leaf@top.u[0]@top.u[1]"], []),
        (_edit_net_paths_every, ["leaf"], [], []),
        (_edit_net_elements_past_cap, [], ["leaf"], ["u[1]/a_q"]),
    ],
    ids=["resize-array", "out-of-range", "retarget", "every", "past-cap"],
)
def test_incremental_matches_full_net_paths(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    """#388: update == build for a Vivado-form get_nets path naming one
    element of an instance array when an edit resizes the array, moves the
    element past it or past the element cap, or retargets the SDC alone."""
    shutil.copy(fixtures_dir / "sdc_net_elements" / "array.sv", tmp_path / "array.sv")
    (tmp_path / "c.sdc").write_text(_NET_PATHS_SDC)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")

    def end(e: dict[str, Any]) -> str:
        module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
        return "@".join([module, *e.get("instances", ())])

    assert sorted(end(e) for e in payload.get("cdc_suppressed", ())) == waived
    assert sorted(end(e) for e in payload["cdc_suspects"]) == listed
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #394: a generate-scope instance beside a same-named instance array -------


def _edit_generate_scope_rename_block(p: Path) -> None:
    # Renaming the block g -> h makes g.u/q_reg/D name nothing.
    _replace(p, "shadow.sv", "begin : g", "begin : h")


def _edit_generate_scope_drop_array(p: Path) -> None:
    # Without the array, g.u is leaf's only instance.
    _replace(p, "shadow.sv", "  leaf u [2:0] (.ca(ca), .cb(cb), .d(d[2:0]), .q(q[2:0]));\n", "")


def _edit_generate_scope_retarget(p: Path) -> None:
    # The SDC alone changes (the HDL is clean): g.u -> every array element.
    _replace(p, "c.sdc", "g.u/q_reg/D", "{u[*]/q_reg/D}")


@pytest.mark.parametrize(
    ("edit", "waived", "listed", "said"),
    [
        (_edit_generate_scope_rename_block, [], ["leaf"], ["g.u/q_reg/D"]),
        (_edit_generate_scope_drop_array, ["leaf"], [], []),
        # g.u reads top.g.u (#393; top.u before), the array top.u.
        (_edit_generate_scope_retarget, ["leaf@top.u"], ["leaf@top.g.u"], []),
        (_edit_unrelated, ["leaf@top.g.u"], ["leaf@top.u"], []),
    ],
    ids=["rename-block", "drop-array", "retarget", "unrelated"],
)
def test_incremental_matches_full_generate_scope(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    """#394: update == build for g.u/q_reg/D beside the instance array u
    when an edit renames the block, drops the array, or retargets the SDC
    alone."""
    src = fixtures_dir / "sdc_generate_scope"
    shutil.copy(src / "shadow.sv", tmp_path / "shadow.sv")
    shutil.copy(src / "shadow.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")

    def end(e: dict[str, Any]) -> str:
        module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
        return "@".join([module, *e.get("instances", ())])

    assert sorted(end(e) for e in payload.get("cdc_suppressed", ())) == waived
    assert sorted(end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe")) == listed
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #401: a plain path u/... beside a generate-scope instance g.u -------------------


def _edit_plain_scope_drop_top(p: Path) -> None:
    # Without top.u, u/q_reg/D names only the generate copy: no net.
    _replace(p, "plain.sv", "  leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));\n", "")


def _edit_plain_scope_wrap_top(p: Path) -> None:
    # top.u moves into a block h: both copies are in generate scopes.
    _replace(
        p,
        "plain.sv",
        "  leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));\n",
        "  if (1) begin : h\n    leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));\n  end\n",
    )


def _edit_plain_scope_drop_block(p: Path) -> None:
    # Without the block g, top.u is leaf's only instance.
    _replace(
        p,
        "plain.sv",
        "  if (1) begin : g\n    leaf u (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));\n  end\n",
        "",
    )


@pytest.mark.parametrize(
    ("edit", "waived", "listed", "said"),
    [
        (_edit_plain_scope_drop_top, [], ["leaf"], ["u/q_reg/D"]),
        (_edit_plain_scope_wrap_top, [], ["leaf"], ["u/q_reg/D"]),
        (_edit_plain_scope_drop_block, ["leaf"], [], []),
        (_edit_unrelated, ["leaf@top.u"], ["leaf@top.g.u"], []),  # top.u before #393
    ],
    ids=["drop-top", "wrap-top", "drop-block", "unrelated"],
)
def test_incremental_matches_full_plain_generate_scope(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    """#401: update == build for u/q_reg/D beside the generate copy g.u when
    an edit drops top.u, moves it into a block, or drops the block."""
    src = fixtures_dir / "sdc_plain_generate_scope"
    shutil.copy(src / "plain.sv", tmp_path / "plain.sv")
    shutil.copy(src / "pins.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")

    def end(e: dict[str, Any]) -> str:
        module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
        return "@".join([module, *e.get("instances", ())])

    assert sorted(end(e) for e in payload.get("cdc_suppressed", ())) == waived
    assert sorted(end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe")) == listed
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #427: a plain path u/... into an instance array u [1:0] ------------------------


def _edit_array_add_index(p: Path) -> None:
    # The SDC object gains the every-element index: both elements waived.
    _replace(p, "c.sdc", "[get_nets u/a_q]", "[get_nets {u[*]/a_q}]")


def _edit_array_drop_index(p: Path) -> None:
    # The index is dropped: the object names no element again.
    _replace(p, "c.sdc", "[get_nets {u[*]/a_q}]", "[get_nets u/a_q]")


def _edit_array_to_scalar(p: Path) -> None:
    # u is no longer an array: u/a_q names it.
    _replace(
        p,
        "array.sv",
        "leaf u [1:0] (.ca(ca), .cb(cb), .d(d), .q(q));",
        "leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));",
    )


def _edit_scalar_to_array(p: Path) -> None:
    # The other way: a scalar u becomes an array, which u/a_q no longer names.
    _replace(
        p,
        "array.sv",
        "leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));",
        "leaf u [1:0] (.ca(ca), .cb(cb), .d(d), .q(q));",
    )


@pytest.mark.parametrize(
    ("start", "edit", "waived", "listed", "said"),
    [
        ("plain", _edit_array_add_index, ["leaf"], [], []),
        ("star", _edit_array_drop_index, [], ["leaf"], [("u/a_q", "u[*]/a_q")]),
        ("plain", _edit_array_to_scalar, ["leaf"], [], []),
        ("scalar", _edit_scalar_to_array, [], ["leaf"], [("u/a_q", "u[*]/a_q")]),
        ("plain", _edit_unrelated, [], ["leaf"], [("u/a_q", "u[*]/a_q")]),
    ],
    ids=["add-index", "drop-index", "array-to-scalar", "scalar-to-array", "unrelated"],
)
def test_incremental_matches_full_plain_instance_array(
    tmp_path: Path,
    fixtures_dir: Path,
    start: str,
    edit: Callable[[Path], None],
    waived: list[str],
    listed: list[str],
    said: list[tuple[str, str | None]],
) -> None:
    """#427: update == build for -through [get_nets u/a_q] into the instance
    array u [1:0] when an edit adds or drops the SDC object's index, or turns
    the array into a plain instance or back."""
    src = fixtures_dir / "sdc_plain_instance_array"
    shutil.copy(src / "array.sv", tmp_path / "array.sv")
    sdc = (src / "clocks.sdc").read_text()
    obj = "{u[*]/a_q}" if start == "star" else "u/a_q"
    (tmp_path / "c.sdc").write_text(sdc + f"set_false_path -through [get_nets {obj}]\n")
    if start == "scalar":
        _edit_array_to_scalar(tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")

    def end(e: dict[str, Any]) -> str:
        module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
        return "@".join([module, *e.get("instances", ())])

    assert sorted(end(e) for e in payload.get("cdc_suppressed", ())) == waived
    assert sorted(end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe")) == listed
    assert [(r["name"], r.get("indexed")) for r in payload.get("unmatched_names", [])] == said


@pytest.mark.parametrize(
    ("obj", "edited", "waived", "listed", "said"),
    [
        ("g.u/a_q", "{g[*].u/a_q}", ["leaf"], [], []),
        ("{g[*].u/a_q}", "g.u/a_q", [], ["leaf"], [("g.u/a_q", "g[*].u/a_q")]),
        ("g/u/a_q", "{g[0]/u/a_q}", ["leaf@top.g[0].u"], ["leaf@top.g[1].u"], []),
    ],
    ids=["add-index", "drop-index", "add-one-index"],
)
def test_incremental_matches_full_plain_generate_loop(
    tmp_path: Path,
    fixtures_dir: Path,
    obj: str,
    edited: str,
    waived: list[str],
    listed: list[str],
    said: list[tuple[str, str | None]],
) -> None:
    """#427: update == build for -through [get_nets g.u/a_q] into the
    generate loop g when the SDC object gains or loses the loop's index."""
    src = fixtures_dir / "sdc_plain_instance_array"
    shutil.copy(src / "gloop.sv", tmp_path / "gloop.sv")
    sdc = (src / "clocks.sdc").read_text()
    (tmp_path / "c.sdc").write_text(sdc + f"set_false_path -through [get_nets {obj}]\n")
    run_build(tmp_path)
    _replace(tmp_path, "c.sdc", f"[get_nets {obj}]", f"[get_nets {edited}]")
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")

    def end(e: dict[str, Any]) -> str:
        module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
        return "@".join([module, *e.get("instances", ())])

    assert sorted(end(e) for e in payload.get("cdc_suppressed", ())) == waived
    assert sorted(end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe")) == listed
    assert [(r["name"], r.get("indexed")) for r in payload.get("unmatched_names", [])] == said


_BOX_TOP = "bbcell u_bb (.A(a), .Y(y));"
_BOX_IN_G = f"if (1) begin : g\n    {_BOX_TOP}\n  end"


@pytest.mark.parametrize(
    ("design", "obj", "old", "new", "waived", "listed", "said"),
    [
        ("plain.sv", "u_bb/A", _BOX_TOP, _BOX_IN_G, [], ["a"], ["u_bb/A"]),
        ("plain.sv", "g/u_bb/A", _BOX_TOP, _BOX_IN_G, ["a"], [], []),
        ("gen.sv", "u_bb/A", _BOX_IN_G, _BOX_TOP, ["a"], [], []),
        ("gen.sv", "g/u_bb/A", _BOX_IN_G, _BOX_TOP, [], ["a"], ["g/u_bb/A"]),
        # A loop's own net becomes the module's.
        ("loop.sv", "{h[0].u_in/A}", "    logic n;\n", "", ["n"], ["a", "b"], []),
        # Another copy is bound to the net the object names.
        ("both.sv", "g.u_bb/A", ".A(b)", ".A(a)", ["a"], ["b"], []),
        (
            "both.sv",
            "g.u_bb/A",
            "module top",
            "module other; endmodule\nmodule top",
            ["b"],
            ["a"],
            [],
        ),
    ],
    ids=["into-g", "into-g-named", "out-of-g", "out-of-g-named", "loop-net", "rebind", "unrelated"],
)
def test_incremental_matches_full_black_box_scope(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    obj: str,
    old: str,
    new: str,
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    """#416: update == build for a false path on a black-box pin when an edit
    moves the cell into or out of a generate block, or its net."""
    src = fixtures_dir / "sdc_black_box_scope"
    shutil.copy(src / design, tmp_path / design)
    sdc = (src / "clocks.sdc").read_text()
    (tmp_path / "c.sdc").write_text(sdc + f"set_false_path -through [get_pins {obj}]\n")
    run_build(tmp_path)
    _replace(tmp_path, design, old, new)
    if design == "loop.sv":
        _replace(tmp_path, design, "  logic a, b;", "  logic a, b, n;")
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert sorted(e["signal_name"] for e in payload.get("cdc_suppressed", ())) == waived
    names = [e["signal_name"] for e in payload["cdc_suspects"] if not e.get("declared_safe")]
    assert sorted(names) == listed
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #413: the -source objects of a generated clock ---------------------------


_U = "gleaf u (.ca(ca), .cg(cg2), .d(d[1]), .q(q[1]));"


@pytest.mark.parametrize(
    ("design", "sdc", "edited", "old", "new", "listed", "said"),
    [
        # The SDC alone changes: the group moves to g's copy, or to none.
        ("gdom.sv", "unsafe.sdc", "c.sdc", "u/div", "g.u/div", ["a_q@top.u"], []),
        ("gdom.sv", "scope.sdc", "c.sdc", "g.u/div", "u/div", ["a_q@top.g.u@top.u"], []),
        # The design alone changes: the block, the register or the instance
        # the object names is renamed.
        (
            "gdom.sv",
            "scope.sdc",
            "gdom.sv",
            "begin : g",
            "begin : h",
            ["a_q@top.h.u@top.u"],
            ["g.u/div"],
        ),
        ("gen.sv", "register.sdc", "gen.sv", "div", "dv", ["a_q@top.p1@top.p2"], ["p1/div_reg/Q"]),
        ("gen.sv", "register.sdc", "gen.sv", "gleaf p1", "gleaf p3", None, ["p1/div_reg/Q"]),
        ("gdom.sv", "scope.sdc", "gdom.sv", _U, f"{_U} // touched", ["a_q@top.u"], []),
    ],
    ids=["sdc-to-g", "sdc-to-top", "block", "register", "instance", "unrelated"],
)
def test_incremental_matches_full_generated_source(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    sdc: str,
    edited: str,
    old: str,
    new: str,
    listed: list[str] | None,
    said: list[str],
) -> None:
    """#413: update == build for a same-clock group whose -source object an
    edit moves to another copy, or leaves with none."""
    src = fixtures_dir / "sdc_generated_source"
    shutil.copy(src / design, tmp_path / design)
    shutil.copy(src / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    f = tmp_path / edited
    f.write_text(f.read_text().replace(old, new))
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    signature = _signature(_graph(tmp_path))
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert signature == _signature(_graph(tmp_path))
    payload = json.loads(incremental or "{}")
    ends = ["@".join([e["signal_name"], *e.get("instances", ())]) for e in payload["cdc_suspects"]]
    assert sorted(ends) == (listed or ["a_q@top.p2@top.p3"])
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #402: the create_clock CLOCKED_BY promotion of a bound clock object ------


def _clocked_by(root: Path) -> list[tuple[str, str, float, str | None]]:
    graph = _graph(root)
    return sorted(
        (src, dst, float(d["confidence"]), d["attrs"].get("evidence"))
        for src, dst, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CLOCKED_BY
    )


def _edit_promotion_drop_v_clock(p: Path) -> None:
    # The SDC alone changes: g.u/div constrains one copy of two.
    _replace(p, "c.sdc", "create_clock -name e -period 3 [get_nets v/div]\n", "")


def _edit_promotion_drop_v(p: Path) -> None:
    # Without v, g.u is dleaf's only instance (v/div names nothing).
    _replace(
        p, "beside_inst.sv", "  dleaf v (.ca(ca), .cb(cb), .pre(pre), .d(d[0]), .q(q[0]));\n", ""
    )


def _edit_promotion_add_w(p: Path) -> None:
    # A third, unconstrained copy w.
    _replace(
        p,
        "beside_inst.sv",
        "  dleaf v (",
        "  dleaf w (.ca(ca), .cb(cb), .pre(pre), .d(d[2]), .q(q[2]));\n  dleaf v (",
    )


@pytest.mark.parametrize(
    ("edit", "promoted"),
    [
        (_edit_promotion_drop_v_clock, False),
        (_edit_promotion_drop_v, True),
        (_edit_promotion_add_w, False),
        (_edit_unrelated, True),
    ],
    ids=["drop-v-clock", "drop-v", "add-w", "unrelated"],
)
def test_incremental_matches_full_clock_promotion(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], promoted: bool
) -> None:
    """#402: update == build for g.u/div + v/div (every copy constrained,
    promoted) when an edit drops the v clock, drops v, or adds a third
    copy: the CLOCKED_BY edges and the clock payload."""
    src = fixtures_dir / "sdc_clock_promotion"
    shutil.copy(src / "beside_inst.sv", tmp_path / "beside_inst.sv")
    shutil.copy(src / "both.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    edges = _clocked_by(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert edges == _clocked_by(tmp_path)
    div = [(conf, ev) for _s, dst, conf, ev in edges if dst.endswith("dleaf.div")]
    assert div == [(1.0, "sdc_create_clock") if promoted else (0.4, "ambiguous_sensitivity")]


# -- #403: set_case_analysis / create_clock on a register's output pin --------------


def _edit_reg_pin_rename_sel(p: Path) -> None:
    # The flop sel is renamed: p1/sel_reg/Q names no register.
    _replace(p, "case.sv", "logic a_q, sel, m;", "logic a_q, sl, m;")
    _replace(p, "case.sv", "sel <= s;", "sl <= s;")
    _replace(p, "case.sv", "assign m = sel ?", "assign m = sl ?")


def _edit_reg_pin_rename_p1(p: Path) -> None:
    # The instance p1 is renamed: p1/sel_reg/Q names no instance.
    _replace(p, "case.sv", "cleaf p1 (", "cleaf p3 (")


def _edit_reg_pin_sdc_p2(p: Path) -> None:
    # The SDC alone changes: the tie moves to p2's flop.
    _replace(p, "c.sdc", "p1/sel_reg/Q", "p2/sel_reg/Q")


def _edit_reg_pin_sdc_input(p: Path) -> None:
    # The SDC alone changes: the input pin D ties nothing.
    _replace(p, "c.sdc", "p1/sel_reg/Q", "p1/sel_reg/D")


@pytest.mark.parametrize(
    ("edit", "listed", "said"),
    [
        (_edit_reg_pin_rename_sel, ["cleaf@top.p1@top.p2"], ["p1/sel_reg/Q"]),
        (_edit_reg_pin_rename_p1, ["cleaf@top.p2@top.p3"], ["p1/sel_reg/Q"]),
        (_edit_reg_pin_sdc_p2, ["cleaf@top.p1"], []),
        (_edit_reg_pin_sdc_input, ["cleaf@top.p1@top.p2"], ["p1/sel_reg/D"]),
        (_edit_unrelated, ["cleaf@top.p2"], []),
    ],
    ids=["rename-sel", "rename-p1", "sdc-p2", "sdc-input", "unrelated"],
)
def test_incremental_matches_full_register_output_pin_case(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    listed: list[str],
    said: list[str],
) -> None:
    """#403: update == build for set_case_analysis on p1/sel_reg/Q when an
    edit renames the flop or the instance, or moves the tie in the SDC."""
    src = fixtures_dir / "sdc_register_output_pins"
    shutil.copy(src / "case.sv", tmp_path / "case.sv")
    shutil.copy(src / "case.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")

    def end(e: dict[str, Any]) -> str:
        module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
        return "@".join([module, *e.get("instances", ())])

    assert sorted(end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe")) == listed
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


def _edit_reg_pin_rename_div(p: Path) -> None:
    # The divider flop is renamed: p1/div_reg/Q names no register.
    _replace(p, "clock.sv", "logic div, a_q, s1;", "logic dv, a_q, s1;")
    _replace(p, "clock.sv", "div <= ~div;", "dv <= ~dv;")
    _replace(p, "clock.sv", "posedge div)", "posedge dv)")


def _edit_reg_pin_sdc_clock_pin(p: Path) -> None:
    # The SDC alone changes: a clock on the flop's clock pin clocks nothing.
    _replace(p, "c.sdc", "p1/div_reg/Q", "p1/div_reg/CK")


def _edit_reg_pin_sdc_both(p: Path) -> None:
    # The SDC alone changes: the clock also names p2's flop.
    _replace(p, "c.sdc", "[get_pins p1/div_reg/Q]", "[get_pins {p1/div_reg/Q p2/div_reg/Q}]")


@pytest.mark.parametrize(
    ("edit", "waived", "said"),
    [
        (_edit_reg_pin_rename_div, [], ["p1/div_reg/Q"]),
        (_edit_reg_pin_sdc_clock_pin, [], ["p1/div_reg/CK"]),
        (_edit_reg_pin_sdc_both, ["dleaf@top.p1@top.p2"], []),
        (_edit_unrelated, ["dleaf@top.p1"], []),
    ],
    ids=["rename-div", "sdc-clock-pin", "sdc-both", "unrelated"],
)
def test_incremental_matches_full_register_output_pin_clock(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    said: list[str],
) -> None:
    """#403: update == build for create_clock on p1/div_reg/Q, the
    CLOCKED_BY promotion included, when an edit renames the flop or the SDC
    moves the clock."""
    src = fixtures_dir / "sdc_register_output_pins"
    shutil.copy(src / "clock.sv", tmp_path / "clock.sv")
    shutil.copy(src / "clock.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    edges = _clocked_by(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert edges == _clocked_by(tmp_path)
    payload = json.loads(incremental or "{}")

    def end(e: dict[str, Any]) -> str:
        module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
        return "@".join([module, *e.get("instances", ())])

    assert sorted(end(e) for e in payload.get("cdc_suppressed", ())) == waived
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #393: instance labels with their generate scopes -----------------------------


def _edit_labels_add_construct(p: Path) -> None:
    # A new generate construct ahead of the others renumbers every unnamed
    # block (genblk1 -> genblk2, ...), the labels with them.
    _replace(p, "unnamed.sv", "  for (genvar i", "  if (0) begin : z\n  end\n  for (genvar i")


def _edit_labels_name_block(p: Path) -> None:
    # The unnamed if block gets a label: genblk2.u -> n.u.
    _replace(p, "unnamed.sv", "  if (1) begin\n", "  if (1) begin : n\n")


def _edit_labels_rename_case_item(p: Path) -> None:
    # c1 becomes c2: c1.u/q_reg/D names nothing.
    _replace(p, "unnamed.sv", "begin : c1", "begin : c2")


@pytest.mark.parametrize(
    ("edit", "waived", "listed"),
    [
        (
            _edit_labels_add_construct,
            ["leaf@top.c1.u"],
            ["leaf@top.genblk2[*].u@top.genblk3.u@top.genblk4.u"],
        ),
        (
            _edit_labels_name_block,
            ["leaf@top.c1.u"],
            ["leaf@top.genblk1[*].u@top.genblk3.u@top.n.u"],
        ),
        (_edit_labels_rename_case_item, [], ["leaf"]),
        (
            _edit_unrelated,
            ["leaf@top.c1.u"],
            ["leaf@top.genblk1[*].u@top.genblk2.u@top.genblk3.u"],
        ),
    ],
    ids=["add-construct", "name-block", "rename-case-item", "unrelated"],
)
def test_incremental_matches_full_generate_labels(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    listed: list[str],
) -> None:
    """#393: update == build for the generate-scope labels of unnamed.sv
    when an edit renumbers its unnamed blocks, names one, or renames the
    waived block."""
    src = fixtures_dir / "cdc_generate_labels"
    shutil.copy(src / "unnamed.sv", tmp_path / "unnamed.sv")
    shutil.copy(src / "unnamed.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")

    def end(e: dict[str, Any]) -> str:
        module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
        return "@".join([module, *e.get("instances", ())])

    assert sorted(end(e) for e in payload.get("cdc_suppressed", ())) == waived
    assert sorted(end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe")) == listed


# -- #419: an unnamed generate block matched by its §27.6 name only ---------------


def _edit_unnamed_add_construct(p: Path) -> None:
    # A construct ahead of the others renumbers the unnamed blocks: the loop
    # becomes genblk2 (named with no index, so it waives no iteration, #427;
    # waived whole before), the first if genblk3 (tied).
    _replace(p, "three.sv", "  for (genvar i", "  if (0) begin : z\n  end\n  for (genvar i")


def _edit_unnamed_name_block(p: Path) -> None:
    # genblk2 gets a label: genblk2.u/q_reg/D names nothing.
    f = p / "three.sv"
    f.write_text(f.read_text().replace("  if (1) begin\n", "  if (1) begin : n\n", 1))


def _edit_unnamed_sdc_block(p: Path) -> None:
    # The SDC alone changes: genblk7 (no block) becomes the loop genblk1,
    # every iteration ([*]: a loop step with no index names none, #427).
    _replace(p, "c.sdc", "[get_pins genblk7.u/q_reg/D]", "[get_pins {genblk1[*].u/q_reg/D}]")


@pytest.mark.parametrize(
    ("edit", "waived", "listed", "said"),
    [
        (
            _edit_unnamed_add_construct,
            [],
            ["cleaf@top.genblk2[*].u@top.genblk4.u"],
            ["genblk2.u/q_reg/D", "genblk7.u/q_reg/D"],
        ),
        (
            _edit_unnamed_name_block,
            [],
            ["cleaf@top.genblk1[*].u@top.n.u"],
            ["genblk2.u/q_reg/D", "genblk7.u/q_reg/D"],
        ),
        (_edit_unnamed_sdc_block, ["cleaf@top.genblk1[*].u@top.genblk2.u"], [], []),
        (
            _edit_unrelated,
            ["cleaf@top.genblk2.u"],
            ["cleaf@top.genblk1[*].u"],
            ["genblk7.u/q_reg/D"],
        ),
    ],
    ids=["add-construct", "name-block", "sdc-block", "unrelated"],
)
def test_incremental_matches_full_unnamed_blocks(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    """#419: update == build when an edit renumbers the unnamed blocks of
    three.sv, names one, or the SDC names another: a genblk<n> step follows
    the block that has that name now."""
    src = fixtures_dir / "sdc_unnamed_blocks"
    shutil.copy(src / "three.sv", tmp_path / "three.sv")
    shutil.copy(src / "three.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")

    def end(e: dict[str, Any]) -> str:
        module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
        return "@".join([module, *e.get("instances", ())])

    assert sorted(end(e) for e in payload.get("cdc_suppressed", ())) == waived
    assert sorted(end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe")) == listed
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #391: a -to / -from pin of a hierarchical instance ----------------------------


def _edit_hier_pin_add(p: Path) -> None:
    _replace(p, "c.sdc", "[get_ports cb]\n", "[get_ports cb]\nset_false_path -to [get_pins u/q]\n")


def _edit_hier_pin_add_joint(p: Path) -> None:
    _replace(
        p,
        "c.sdc",
        "[get_ports cb]\n",
        "[get_ports cb]\nset_false_path -from [get_clocks a] -to [get_pins u/q]\n",
    )


def _edit_hier_pin_remove(p: Path) -> None:
    _replace(p, "c.sdc", "set_false_path -from [get_pins v/d]\n", "")


def _edit_hier_pin_flop(p: Path) -> None:
    # q_reg no longer drives q: no flop is behind u/q.
    _replace(p, "plain.sv", "always_ff @(posedge cb) q <= a_q;", "assign q = a_q;")


@pytest.mark.parametrize(
    ("sdc", "edit", "said"),
    [
        ("clocks.sdc", _edit_hier_pin_add, [("u/q", "u/q_reg/D")]),
        ("clocks.sdc", _edit_hier_pin_add_joint, [("u/q", "u/q_reg/D")]),
        ("single.sdc", _edit_hier_pin_remove, [("u/q", "u/q_reg/D")]),
        ("single.sdc", _edit_hier_pin_flop, [("u/q", None), ("v/d", None)]),
        ("single.sdc", _edit_unrelated, [("u/q", "u/q_reg/D"), ("v/d", "v/a_q_reg")]),
    ],
    ids=["add", "add-joint", "remove", "flop-gone", "unrelated"],
)
def test_incremental_matches_full_hier_pins(
    tmp_path: Path,
    fixtures_dir: Path,
    sdc: str,
    edit: Callable[[Path], None],
    said: list[tuple[str, str | None]],
) -> None:
    """#391: update == build after adding and removing a hierarchical-pin
    false path (alone and joint) and after the flop behind the pin goes;
    the crossings stay listed throughout."""
    src = fixtures_dir / "sdc_hier_pins"
    shutil.copy(src / "plain.sv", tmp_path / "plain.sv")
    shutil.copy(src / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert payload.get("cdc_suppressed", []) == []
    assert [(r["name"], r.get("flop")) for r in payload.get("unmatched_names", [])] == said


# -- #429: a hierarchical pin with logic before the flop ---------------------


def _edit_pin_direct(p: Path) -> None:
    # The flop reads the pin's port itself: the crossing is on d again.
    _replace(p, "buf.sv", "  assign t = d;\n", "")
    _replace(p, "buf.sv", "q <= t;", "q <= d;")


def _edit_pin_buffered(p: Path) -> None:
    _replace(p, "buf.sv", "  logic t;\n", "  logic t;\n  assign t = d;\n")
    _replace(p, "buf.sv", "q <= d;", "q <= t;")


def _edit_pin_feeds_out(p: Path) -> None:
    # The flop moves out of u: the path leaves the instance, not covered.
    _replace(p, "buf.sv", "  always_ff @(posedge cb) q <= t;", "  assign q = t;")
    _replace(p, "buf.sv", ".q(q0));", ".q(y));\n  logic y;\n  always_ff @(posedge cb) q0 <= y;")


@pytest.mark.parametrize("sdc", ["pathpins.sdc", "pathpins_joint.sdc"])
def test_incremental_matches_full_pin_past_logic(
    tmp_path: Path, fixtures_dir: Path, sdc: str
) -> None:
    """#429: update == build when the assign between ``u/d`` and the flop
    turns into a direct read and back (waived throughout), and when the flop
    moves out of ``u``, past ``u/q`` (listed)."""
    src = fixtures_dir / "sdc_hier_pins"
    shutil.copy(src / "buf.sv", tmp_path / "buf.sv")
    shutil.copy(src / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    for edit, net, waived in (
        (_edit_unrelated, "t", True),
        (_edit_pin_direct, "d", True),
        (_edit_pin_buffered, "t", True),
        (_edit_pin_feeds_out, "q", sdc == "pathpins_joint.sdc"),
    ):
        edit(tmp_path)
        _update(tmp_path)
        incremental = _clock_summary(tmp_path)
        run_build(tmp_path)
        assert incremental == _clock_summary(tmp_path)
        payload = json.loads(incremental or "{}")
        done = [e["signal_name"] for e in payload.get("cdc_suppressed", [])]
        left = [e["signal_name"] for e in payload["cdc_suspects"]]
        assert (done, left) == (([net], []) if waived else ([], [net]))


# -- #515: a pin of an instance names the paths that pass it ---------------


def _edit_pin_to_net(p: Path) -> None:
    _replace(p, "c.sdc", "[get_pins u/d]", "[get_nets a_q]")


def _edit_pin_other_copy(p: Path) -> None:
    _replace(p, "c.sdc", "[get_pins u/d]", "[get_pins v/d]")


def _edit_pin_rebound(p: Path) -> None:
    # u/d leaves the net of a_q: no crossing passes it.
    _replace(p, "direct.sv", "leaf u (.cb(cb), .d(a_q)", "leaf u (.cb(cb), .d(d)")


@pytest.mark.parametrize("sdc", ["through.sdc", "to.sdc", "joint.sdc"])
@pytest.mark.parametrize(
    ("edit", "listed"),
    [
        (_edit_unrelated, 2),
        (_edit_pin_to_net, 0),
        (_edit_pin_other_copy, 2),
        (_edit_pin_rebound, 2),
    ],
)
def test_incremental_matches_full_pin_through(
    tmp_path: Path, fixtures_dir: Path, sdc: str, edit: Callable[[Path], None], listed: int
) -> None:
    """#515: update == build when a pin object becomes a net or the other
    copy's pin, and when the pin leaves the net."""
    src = fixtures_dir / "sdc_pin_through"
    shutil.copy(src / "direct.sv", tmp_path / "direct.sv")
    shutil.copy(src / sdc, tmp_path / "c.sdc")
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert len(payload["cdc_suspects"]) == listed


# -- #517: a crossing that several registers launch ------------------------


def _edit_second_register(p: Path) -> None:
    _replace(p, "base.sv", "assign m = a1_q;", "assign m = a1_q ^ a2_q;")


def _edit_first_register_only(p: Path) -> None:
    _replace(p, "base.sv", "assign m = a1_q ^ a2_q;", "assign m = a1_q;")


def _edit_waive_the_other(p: Path) -> None:
    _replace(p, "c.sdc", "a1_q_reg", "a2_q_reg")


def test_incremental_matches_full_waived_launchers(tmp_path: Path, fixtures_dir: Path) -> None:
    """#517: update == build as the crossing loses and gains its second
    register, and as the SDC waives the other one."""
    src = fixtures_dir / "sdc_waive_launchers"
    shutil.copy(src / "base.sv", tmp_path / "base.sv")
    shutil.copy(src / "one.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    for edit, waived in (
        (_edit_first_register_only, None),
        (_edit_second_register, "top.always@4"),
        (_edit_waive_the_other, "top.always@5"),
        (_edit_unrelated, "top.always@5"),
    ):
        edit(tmp_path)
        _update(tmp_path)
        incremental = _clock_summary(tmp_path)
        run_build(tmp_path)
        assert incremental == _clock_summary(tmp_path)
        listed = json.loads(incremental or "{}")["cdc_suspects"]
        assert [e["waived_launchers"] for e in listed] == ([[waived]] if waived else [])


def test_incremental_matches_full_waived_bits(tmp_path: Path, fixtures_dir: Path) -> None:
    """#722: update == build as another flop reaches the bit whose own is waived."""
    src = fixtures_dir / "sdc_waived_bits"
    shutil.copy(src / "assigns.sv", tmp_path / "t.sv")
    shutil.copy(src / "assigns.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    own, both = "assign w[1] = a1;", "assign w[1] = a1 ^ a0;"
    for file, old, new, count in (
        ("t.sv", own, both, 2),
        ("t.sv", both, own, 1),
        ("c.sdc", "a1_reg", "a0_reg", 2),
        ("c.sdc", "a0_reg", "a1_reg", 1),
    ):
        _replace(tmp_path, file, old, new)
        _update(tmp_path)
        incremental = _clock_summary(tmp_path)
        run_build(tmp_path)
        assert incremental == _clock_summary(tmp_path)
        assert json.loads(incremental or "{}")["cdc_suspect_count"] == count


# -- #516: instances a shared module merges --------------------------------


def _edit_one_instance(p: Path) -> None:
    _replace(p, "base.sv", "  dst v (.cb(cb), .d(y), .q(q2));\n", "")


def _edit_second_instance(p: Path) -> None:
    _replace(p, "base.sv", ".q(q1));\n", ".q(q1));\n  dst v (.cb(cb), .d(y), .q(q2));\n")


def _edit_name_the_other(p: Path) -> None:
    _replace(p, "c.sdc", "[get_nets x]", "[get_nets y]")


def test_incremental_matches_full_merged_instances(tmp_path: Path, fixtures_dir: Path) -> None:
    """#516: update == build as the second instance goes and comes back, and as
    the SDC names the other one's net."""
    src = fixtures_dir / "sdc_merged_instances"
    shutil.copy(src / "base.sv", tmp_path / "base.sv")
    shutil.copy(src / "net.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    for edit, listed in (
        (_edit_one_instance, []),
        (_edit_second_instance, ["y"]),
        (_edit_name_the_other, ["x"]),
        (_edit_unrelated, ["x"]),
    ):
        edit(tmp_path)
        _update(tmp_path)
        incremental = _clock_summary(tmp_path)
        run_build(tmp_path)
        assert incremental == _clock_summary(tmp_path)
        payload = json.loads(incremental or "{}")
        assert [e["signal_name"] for e in payload["cdc_suspects"]] == listed


# -- #583: a port object, with a module that two instances share --------------


def _edit_port_one_instance(p: Path) -> None:
    _replace(p, "outs.sv", "  dst v (.cb(cb), .d(y_o), .q(q2));\n", "")


def _edit_port_second_instance(p: Path) -> None:
    second = "  dst v (.cb(cb), .d(y_o), .q(q2));\n"
    _replace(p, "outs.sv", ".q(q1));\n", f".q(q1));\n{second}")


def _edit_no_false_path(p: Path) -> None:
    _replace(p, "c.sdc", "set_false_path -to [get_ports x_o]\n", "")


def _edit_false_path(p: Path) -> None:
    with (p / "c.sdc").open("a") as sdc:
        sdc.write("set_false_path -to [get_ports x_o]\n")


def test_incremental_matches_full_port_copies(tmp_path: Path, fixtures_dir: Path) -> None:
    """#583: update == build as the second instance and the SDC line go and
    come back."""
    src = fixtures_dir / "sdc_port_copies"
    shutil.copy(src / "outs.sv", tmp_path / "outs.sv")
    shutil.copy(src / "to.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    for edit, waived, listed in (
        (_edit_port_one_instance, ["d"], []),
        (_edit_port_second_instance, ["x_o"], ["y_o"]),
        (_edit_no_false_path, [], ["d"]),
        (_edit_false_path, ["x_o"], ["y_o"]),
        (_edit_unrelated, ["x_o"], ["y_o"]),
    ):
        edit(tmp_path)
        _update(tmp_path)
        incremental = _clock_summary(tmp_path)
        run_build(tmp_path)
        assert incremental == _clock_summary(tmp_path)
        payload = json.loads(incremental or "{}")
        assert [e["signal_name"] for e in payload.get("cdc_suppressed", [])] == waived
        assert [e["signal_name"] for e in payload["cdc_suspects"]] == listed


# -- #584: a module that two top-level units share ---------------------------


def _edit_no_second_top(p: Path) -> None:
    (p / "top2.sv").unlink()


def _edit_second_top(p: Path) -> None:
    (p / "top2.sv").write_text(
        "module top2(input logic ca, cb, d, output logic q);\n  logic y_q;\n"
        "  always_ff @(posedge ca) y_q <= d;\n  dst v (.cb(cb), .d(y_q), .q(q));\nendmodule\n"
    )


def _edit_no_cell_path(p: Path) -> None:
    _replace(p, "c.sdc", "set_false_path -to [get_cells u]\n", "")


def _edit_cell_path(p: Path) -> None:
    with (p / "c.sdc").open("a") as sdc:
        sdc.write("set_false_path -to [get_cells u]\n")


def test_incremental_matches_full_two_tops(tmp_path: Path, fixtures_dir: Path) -> None:
    """#584: update == build as the second top and the SDC line go and come
    back. Without the line both rows bear one name of the shared net."""
    src = fixtures_dir / "sdc_tops_apart"
    text = (src / "two.sv").read_text()
    (tmp_path / "two.sv").write_text(text[: text.index("\nmodule top2")])
    _edit_second_top(tmp_path)
    shutil.copy(src / "cell.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    for edit, waived, listed in (
        (_edit_no_second_top, ["d"], []),
        (_edit_second_top, ["x_q"], ["y_q"]),
        (_edit_no_cell_path, [], ["y_q", "y_q"]),
        (_edit_cell_path, ["x_q"], ["y_q"]),
        (_edit_unrelated, ["x_q"], ["y_q"]),
    ):
        edit(tmp_path)
        _update(tmp_path)
        incremental = _clock_summary(tmp_path)
        run_build(tmp_path)
        assert incremental == _clock_summary(tmp_path)
        payload = json.loads(incremental or "{}")
        assert [e["signal_name"] for e in payload.get("cdc_suppressed", [])] == waived
        assert [e["signal_name"] for e in payload["cdc_suspects"]] == listed


# -- #521: an SDC path that fits instances of two modules --------------------


def _edit_second_p(p: Path) -> None:
    _replace(p, "no_top.sv", "  wrap w ", "  leaf p (.ca(ca), .cb(cb), .d(d), .q(q));\n  wrap w ")


def _edit_no_second_p(p: Path) -> None:
    _replace(p, "no_top.sv", "  leaf p (.ca(ca), .cb(cb), .d(d), .q(q));\n  wrap w ", "  wrap w ")


def _edit_full_path(p: Path) -> None:
    _replace(p, "c.sdc", "{p/q_reg}", "{w/p/q_reg}")


def _edit_module_of_p(p: Path) -> None:
    _replace(p, "no_top.sv", "  other p ", "  leaf p ")


def _edit_short_path(p: Path) -> None:
    _replace(p, "c.sdc", "{w/p/q_reg}", "{p/q_reg}")


def test_incremental_matches_full_ambiguous_modules(tmp_path: Path, fixtures_dir: Path) -> None:
    """#521, #647: update == build as the design gets a ``p`` at the top level
    beside the one in ``w``, the SDC names the other, both become one module, and
    the one at the top level goes."""
    src = fixtures_dir / "sdc_ambiguous_modules"
    shutil.copy(src / "no_top.sv", tmp_path / "no_top.sv")
    shutil.copy(src / "regs.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    assert not json.loads(_clock_summary(tmp_path) or "{}").get("cdc_suppressed")
    for edit, waived in (
        (_edit_second_p, ["leaf"]),
        (_edit_full_path, ["other"]),
        (_edit_module_of_p, ["wrap.p"]),
        (_edit_short_path, ["top.p"]),
        (_edit_unrelated, ["top.p"]),
        (_edit_no_second_p, []),
    ):
        edit(tmp_path)
        _update(tmp_path)
        incremental = _clock_summary(tmp_path)
        run_build(tmp_path)
        assert incremental == _clock_summary(tmp_path)
        rows = json.loads(incremental or "{}").get("cdc_suppressed", [])
        modules = [e["driver_id"].rsplit(":", 1)[-1].split(".")[0] for e in rows]
        labels = [i for e, m in zip(rows, modules, strict=True) for i in e["instances"] or [m]]
        assert labels == waived


# -- #521: a get_cells name without a path -----------------------------------


def _edit_wrap_alone(p: Path) -> None:
    text = (p / "no_top.sv").read_text()
    (p / "no_top.sv").write_text(text[: text.index("module top")])
    (p / "top.sv").write_text(text[text.index("module top") :])


def _edit_drop_top(p: Path) -> None:
    (p / "top.sv").unlink()


def _edit_top_again(p: Path) -> None:
    (p / "top.sv").write_text(
        "module top(input logic ca, cb, d, output logic q);\n"
        "  wrap w (.ca(ca), .cb(cb), .d(d), .q(q));\nendmodule\n"
    )


def _edit_every_level(p: Path) -> None:
    _replace(p, "c.sdc", "[get_cells p]", "[get_cells -hierarchical p]")


def _edit_top_level(p: Path) -> None:
    _replace(p, "c.sdc", "[get_cells -hierarchical p]", "[get_cells p]")


def _edit_p_in_top(p: Path) -> None:
    _replace(p, "top.sv", "  wrap w ", "  leaf p (.ca(ca), .cb(cb), .d(d), .q());\n  wrap w ")


def test_incremental_matches_full_top_level_cells(tmp_path: Path, fixtures_dir: Path) -> None:
    """#521: update == build as the unit that holds ``p`` stops being the top
    level and becomes it again, though its own file does not change."""
    shutil.copy(fixtures_dir / "sdc_ambiguous_modules/no_top.sv", tmp_path / "no_top.sv")
    shutil.copy(fixtures_dir / "sdc_top_level_cells/plain.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    for edit, waived in (
        (_edit_wrap_alone, []),
        (_edit_drop_top, ["other"]),
        (_edit_top_again, []),
        (_edit_every_level, ["other"]),
        (_edit_top_level, []),
        (_edit_p_in_top, ["leaf"]),
        (_edit_every_level, ["leaf", "other"]),
    ):
        edit(tmp_path)
        _update(tmp_path)
        incremental = _clock_summary(tmp_path)
        run_build(tmp_path)
        assert incremental == _clock_summary(tmp_path)
        rows = json.loads(incremental or "{}").get("cdc_suppressed", [])
        assert sorted(e["driver_id"].rsplit(":", 1)[-1].split(".")[0] for e in rows) == waived


# -- #582: a register, pin or net name without a path ------------------------


def test_incremental_matches_full_top_level_names(tmp_path: Path, fixtures_dir: Path) -> None:
    """#582: update == build as the top level gets a ``sel``, a ``div`` and an
    ``a_q`` and loses them, and as the SDC says ``-hierarchical``."""
    src = fixtures_dir / "sdc_top_level_names"
    blocks, own = (src / "base.sv").read_text().split("module top", 1)
    none = (src / "no_top.sv").read_text().split("module top", 1)[1]
    (tmp_path / "blocks.sv").write_text(blocks)
    (tmp_path / "top.sv").write_text("module top" + none)
    shutil.copy(src / "plain.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    every = (src / "every.sdc").read_text()
    for name, text, tied in (
        ("top.sv", "module top" + own, ["top.sel"]),
        ("c.sdc", every, ["m1.sel", "m2.sel", "top.sel"]),
        ("top.sv", "module top" + none, ["m1.sel", "m2.sel"]),
        ("c.sdc", (src / "pins.sdc").read_text(), []),
        ("top.sv", "module top" + own, ["top.sel"]),
    ):
        (tmp_path / name).write_text(text)
        _update(tmp_path)
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        payload = json.loads(incremental[1] or "{}")
        assert payload.get("static_nets", []) == tied
        waived = [e["signal_id"].rsplit(":", 1)[-1] for e in payload.get("cdc_suppressed", [])]
        assert waived == [net.replace(".sel", ".a_q") for net in tied]


# -- #647: a path that starts further down than the top level ----------------


def test_incremental_matches_full_path_from_top(tmp_path: Path, fixtures_dir: Path) -> None:
    """#647: update == build as the unit that holds ``p`` becomes the top level and
    stops being it, and as the SDC says ``-hierarchical`` and writes the full path."""
    src = fixtures_dir / "sdc_path_from_top"
    blocks, top = (src / "issue.sv").read_text().split("module top", 1)
    (tmp_path / "blocks.sv").write_text(blocks)
    (tmp_path / "top.sv").write_text("module top" + top)
    low = (src / "low.sdc").read_text()
    (tmp_path / "c.sdc").write_text(low)
    run_build(tmp_path)
    every = low.replace("[get_nets p/r]", "[get_pins -hierarchical p/r_reg/Q]")
    for name, text, waived in (
        ("top.sv", "module top; endmodule\n", [[]]),
        ("top.sv", "module top" + top, []),
        ("c.sdc", every, [[]]),
        ("c.sdc", (src / "top.sdc").read_text(), [["top.x.p"]]),
        ("c.sdc", low, []),
    ):
        (tmp_path / name).write_text(text)
        _update(tmp_path)
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        payload = json.loads(incremental[1] or "{}")
        assert [e.get("instances", []) for e in payload.get("cdc_suppressed", [])] == waived


@pytest.mark.parametrize(
    ("line", "at_top", "alone"),
    [
        ("set_false_path -through [get_nets y/p/r]", ["mid.p"], ["mid.p"]),
        ("set_false_path -through [get_nets p/r]", ["top.p"], []),
        ("set_false_path -from [get_cells p_r_reg]", ["top.p"], []),
        ("set_false_path -through [get_pins p/u_bb/A]", ["top.p"], []),
    ],
)
def test_incremental_matches_full_path_at_both_levels(
    tmp_path: Path, fixtures_dir: Path, line: str, at_top: list[str], alone: list[str]
) -> None:
    """#647: update == build as ``top`` loses the ``p`` it has beside the one in
    ``mid`` and gets it again; the SDC and the module of ``p`` do not change."""
    src = fixtures_dir / "sdc_path_from_top"
    blocks, top = (src / "both.sv").read_text().split("module top", 1)
    (tmp_path / "blocks.sv").write_text(blocks)
    (tmp_path / "top.sv").write_text("module top" + top)
    (tmp_path / "c.sdc").write_text((src / "clocks.sdc").read_text() + line + "\n")
    p = "  leaf p (.ca(ca), .cb(cb), .d(d), .q());\n"
    run_build(tmp_path)
    for old, new, waived in ((p, "", alone), ("  mid y ", p + "  mid y ", at_top)):
        _replace(tmp_path, "top.sv", old, new)
        _assert_took_incremental_link(_update_report(tmp_path))
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        payload = json.loads(incremental[1] or "{}")
        assert [i for e in payload.get("cdc_suppressed", []) for i in e["instances"]] == waived


@pytest.mark.parametrize(
    ("line", "source"),
    [
        ("set_false_path -through [get_nets p/r]", "set_false_path"),
        ("set_false_path -through [get_pins p/u_bb/A]", "set_false_path"),
        ("set_case_analysis 0 [get_nets p/r]", "set_case_analysis"),
        ("create_clock -name k -period 9 [get_nets p/dv]", "sdc_clock"),
    ],
)
def test_incremental_matches_full_path_of_another_top(
    tmp_path: Path, fixtures_dir: Path, line: str, source: str
) -> None:
    """#647: update == build as the testbench that has a ``p`` at its top level goes
    and comes back, beside the one that has the chip's further down, and as the one
    of the chip goes: the warnings, too."""
    src = fixtures_dir / "sdc_path_from_top"
    text, unit_tb = (src / "benches.sv").read_text().split("module unit_tb", 1)
    blocks, chip_tb = text.split("module chip_tb", 1)
    (tmp_path / "blocks.sv").write_text(blocks)
    (tmp_path / "chip_tb.sv").write_text("module chip_tb" + chip_tb)
    (tmp_path / "unit_tb.sv").write_text("module unit_tb" + unit_tb)
    (tmp_path / "c.sdc").write_text((src / "clocks.sdc").read_text() + line + "\n")
    run_build(tmp_path)
    empty = "module {}; endmodule\n"
    for name, new, said in (
        ("unit_tb", empty.format("unit_tb"), [source]),  # only further down
        ("unit_tb", "module unit_tb" + unit_tb, ["sdc_other_top"]),
        ("chip_tb", empty.format("chip_tb"), []),  # chip is a top level itself
        ("chip_tb", "module chip_tb" + chip_tb, ["sdc_other_top"]),
    ):
        (tmp_path / f"{name}.sv").write_text(new)
        report = _update_report(tmp_path)
        _assert_took_incremental_link(report)
        updated = [w for w in report.build.warnings if "SDC" in w]
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        built = [w for w in run_build(tmp_path).warnings if "SDC" in w]
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        assert updated == built
        payload = json.loads(incremental[1] or "{}")
        assert [e["source"] for e in payload.get("unmatched_names", [])] == said


def test_incremental_matches_full_path_beside_a_swapped_clock(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#647 with #639 and #651: update == build as a unit that instantiates the design
    and one with a ``p`` of its own come, and as the branches stop swapping the clock."""
    src = fixtures_dir / "sdc_path_from_top"
    text = (src / "swap.sv").read_text()
    shutil.copy(src / "swap.sdc", tmp_path)
    (tmp_path / "swap.sv").write_text(text)
    (tmp_path / "tb.sv").write_text("module tb; endmodule\n")
    run_build(tmp_path)
    ports, bind = "(input logic ca, cb, d);", "(.ca(ca), .cb(cb), .d(d));"
    benches = f"module tb {ports} chip u {bind} endmodule\n"
    benches += f"module unit_tb {ports} leaf p {bind} endmodule\n"
    same = text.replace("    .ca(cb),\n", "    .ca(ca),\n")
    assert same != text
    for name, new, only, tops in (
        ("tb.sv", benches, True, 1),
        ("swap.sv", same, False, 1),
        ("tb.sv", "module tb; endmodule\n", False, 0),
        ("swap.sv", text, True, 0),
    ):
        (tmp_path / name).write_text(new)
        report = _update_report(tmp_path)
        _assert_took_incremental_link(report)
        updated = [w for w in report.build.warnings if "SDC" in w]
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        built = [w for w in run_build(tmp_path).warnings if "SDC" in w]
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        assert updated == built
        assert sum("names only what the top level of unit_tb" in w for w in built) == tops
        assert ("ifdef_compiles" in json.loads(incremental[1] or "{}")) == only


# -- #531: a clock name in braces --------------------------------------------


def test_incremental_matches_full_braced_clock_name(tmp_path: Path, fixtures_dir: Path) -> None:
    """#531: update == build as the clock a ``set_clock_groups`` of another file
    names is renamed, loses its braces and gets the name back."""
    src = fixtures_dir / "sdc_braced_clock_name"
    shutil.copy(src / "base.sv", tmp_path / "base.sv")
    lines = (src / "groups.sdc").read_text().splitlines(keepends=True)
    (tmp_path / "clocks.sdc").write_text("".join(lines[:3]))
    (tmp_path / "groups.sdc").write_text(lines[3])
    run_build(tmp_path)
    for old, new, missed in (
        ('"b\\[0\\]"', "{b[1]}", ["b[0]"]),
        ("{b[1]}", "{b[0]}", []),
        ("{b[0]}", "b", ["b[0]"]),
        ("-name b ", "-name b\\[0\\] ", []),
    ):
        _replace(tmp_path, "clocks.sdc", old, new)
        _update(tmp_path)
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        payload = json.loads(incremental[1] or "{}")
        assert [u["name"] for u in payload.get("unmatched_names", [])] == missed
        (entry,) = [e for e in payload["cdc_suspects"] if e["signal_name"] == "a_q"]
        assert entry.get("declared_async", False) is not bool(missed)


# -- #532: a clock object that defines the clock on no net --------------------


@pytest.mark.parametrize("option", ["-hierarchical ", ""])
def test_incremental_matches_full_clock_objects(
    tmp_path: Path, fixtures_dir: Path, option: str
) -> None:
    """#532: update == build as a second instance ``p``, of the same module and of
    another, makes the path of a clock object fit two, and goes again. Without
    ``-hierarchical`` the object names the one in ``top`` all along (#647)."""
    text = (fixtures_dir / "sdc_clock_objects" / "paths.sv").read_text()
    cut = text.index("module w(")
    (tmp_path / "units.sv").write_text(text[:cut])
    one = "  other p (.ck(ck), .d(d), .q(q), .sq(sq));\n"
    assert one in text
    (tmp_path / "tops.sv").write_text(text[cut:].replace("other p (", "other y ("))
    (tmp_path / "c.sdc").write_text(
        "create_clock -name a -period 5 [get_ports ca]\n"
        f"create_clock -name k -period 10 [get_nets {option}p/div]\n"
        "set_clock_groups -asynchronous -group a -group k\n"
    )
    run_build(tmp_path)
    for old, new, source in (
        ("other y (", "other p (", "sdc_clock"),
        ("other p (", "leaf p (", "sdc_clock_copies"),
        ("leaf p (.ck(ck)", "leaf y (.ck(ck)", ""),
    ):
        _replace(tmp_path, "tops.sv", old, new)
        _update(tmp_path)
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        payload = json.loads(incremental[1] or "{}")
        source = source if option else ""
        assert [u["source"] for u in payload.get("unmatched_names", [])] == [source] * bool(source)
        declared = any(e.get("declared_async") for e in payload["cdc_suspects"])
        assert declared is (source != "sdc_clock")
        if not option:  # never the other one's
            rows = [e for e in payload["cdc_suspects"] if e.get("declared_async")]
            assert {i for e in rows for i in e["instances"]} <= {"leaf", "top.p"}


# -- #533: a -source on the clock pin of a register ---------------------------


@pytest.mark.parametrize("ratio", [1, 2])
def test_incremental_matches_full_source_clock_pin(
    tmp_path: Path, fixtures_dir: Path, ratio: int
) -> None:
    """#533: update == build as the register that a ``-source`` clock pin names
    gets another clock, a second one and its first again, under a clean SDC file."""
    leaf, top = (
        (fixtures_dir / "sdc_source_clock_pin" / "copies.sv").read_text().split("\nmodule top")
    )
    (tmp_path / "leaf.sv").write_text(leaf.replace("input logic ck,", "input logic ck, alt,"))
    (tmp_path / "top.sv").write_text(
        f"module top{top}".replace(".ck(ca)", ".ck(ca), .alt(cb)").replace(
            ".ck(cb)", ".ck(cb), .alt(ca)"
        )
    )
    (tmp_path / "c.sdc").write_text(
        "create_clock -name a -period 5 [get_ports ca]\n"
        "create_clock -name b -period 7 [get_ports cb]\n"
        f"create_generated_clock -name dv -divide_by {ratio} -source [get_pins p/div_reg/CK] "
        "[get_pins p/div_reg/Q]\n"
        "set_false_path -from [get_clocks -include_generated_clocks a] -to [get_clocks a]\n"
    )

    def found() -> bool:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        rows = [e for e in payload["cdc_suspects"] if e["signal_name"] == "r"]
        if ratio == 1:
            return payload.get("same_clock_suppressed_count") == 1
        return any(e.get("declared_async") for e in rows)

    run_build(tmp_path)
    assert found()
    flop = "always_ff @(posedge ck) div <= ~div;"
    other = "always_ff @(posedge alt) div <= ~div;"
    both = f"{flop}\n  {other}"
    for old, new, named in ((flop, other, False), (other, both, False), (both, flop, True)):
        _replace(tmp_path, "leaf.sv", old, new)
        _update(tmp_path)
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        assert found() is named
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #530: a flattened name that keeps the brackets of an element -------------


def test_incremental_matches_full_flat_name_index(tmp_path: Path, fixtures_dir: Path) -> None:
    """#530: update == build as HDL edits make ``m_s_reg[0]`` and its three
    neighbours in a clean SDC file the bits of the register ``s``, two of them
    instances ``s_reg``, and all bits again."""
    text = (fixtures_dir / "sdc_flat_name_index" / "shadow.sv").read_text()
    leaf, mid, top = text.split("\nmodule ")[-3:]
    (tmp_path / "leaf.sv").write_text(f"module {leaf}")
    (tmp_path / "mid.sv").write_text(f"module {mid}\n".replace("leaf s_reg ", "leaf v "))
    (tmp_path / "top.sv").write_text(f"module {top}")
    sdc = (fixtures_dir / "sdc_flat_name_index" / "shadow.sdc").read_text()
    names = " ".join(f"m_s_reg[{bit}]" for bit in range(4))
    (tmp_path / "c.sdc").write_text(sdc.replace("m_s_reg[0]", names))

    def waived() -> list[str]:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return [
            i
            for e in payload.get("cdc_suppressed", [])
            for i in e.get("instances") or [e["signal_name"]]
        ]

    run_build(tmp_path)
    assert waived() == ["b_q"]
    for old, new, names in (
        ("leaf v ", "leaf s_reg ", ["mid.s_reg[0]", "mid.s_reg[1]"]),
        ("leaf s_reg ", "leaf v ", ["b_q"]),
    ):
        _replace(tmp_path, "mid.sv", old, new)
        _update(tmp_path)
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        assert waived() == names
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #529: an instance whose own name holds a / -------------------------------


def test_incremental_matches_full_slash_names(tmp_path: Path, fixtures_dir: Path) -> None:
    """#529: update == build as HDL edits make ``m/u1[0]`` of a clean SDC file the
    instance ``\\m/u1[0]``, the element ``u1[0]`` of ``m``, and nothing."""
    text = (fixtures_dir / "sdc_slash_names" / "both.sv").read_text()
    leaf, mid, top = text.split("\nmodule ")[-3:]
    (tmp_path / "leaf.sv").write_text(f"module {leaf}\n")
    (tmp_path / "mid.sv").write_text(f"module {mid}\n")
    (tmp_path / "top.sv").write_text(f"module {top}".replace("mid m ", "mid x "))
    clocks = (fixtures_dir / "sdc_slash_names" / "both.sdc").read_text().splitlines()[:2]
    (tmp_path / "c.sdc").write_text(
        "\n".join([*clocks, "set_false_path -to [get_cells {m/u1[0]/q_reg}]\n"])
    )

    def waived() -> list[str]:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return [i for e in payload.get("cdc_suppressed", []) for i in e["instances"]]

    run_build(tmp_path)
    assert waived() == ["top.\\m/u1[0]"]
    for old, new, names in (
        ("mid x ", "mid m ", ["mid.u1[0]"]),
        ("mid m ", "mid x ", ["top.\\m/u1[0]"]),
        ("leaf \\m/u1[0] ", "leaf v ", []),
        ("leaf v ", "leaf \\m/u1[0] ", ["top.\\m/u1[0]"]),
    ):
        _replace(tmp_path, "top.sv", old, new)
        _update(tmp_path)
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        assert waived() == names
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #609: an object query that is not read ----------------------------------


def test_incremental_matches_full_unread_query(tmp_path: Path, fixtures_dir: Path) -> None:
    """#609: update == build as the ``-from`` of a false path becomes a query that is
    not read, and one that is again."""
    src = fixtures_dir / "sdc_unread_queries"
    shutil.copy(src / "top.sv", tmp_path / "top.sv")
    (tmp_path / "c.sdc").write_text(
        (src / "clocks.sdc").read_text()
        + "set_false_path -from [get_cells a_q_reg] -to [get_clocks B]\n"
    )
    run_build(tmp_path)
    for old, new, listed in (
        ("[get_cells a_q_reg]", "[get_registers a_q]", {"a_q", "b_q", "c_q"}),
        ("[get_registers a_q]", "[all_clocks]", {"a_q", "c_q"}),
        ("[all_clocks]", "[get_cells a_q_reg]", {"b_q", "c_q"}),
    ):
        _replace(tmp_path, "c.sdc", old, new)
        _update(tmp_path)
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        payload = json.loads(incremental[1] or "{}")
        assert {e["signal_name"] for e in payload["cdc_suspects"]} == listed


# -- #518: a false path to a pin that a path only passes ---------------------


def _edit_flop_in_pass(p: Path) -> None:
    _replace(
        p,
        "mixed.sv",
        "  assign o = ~d;\n",
        "  logic o_q;\n  always_ff @(posedge cb) o_q <= t;\n  assign o = o_q;\n",
    )


def _edit_no_flop_in_pass(p: Path) -> None:
    _replace(
        p,
        "mixed.sv",
        "  logic o_q;\n  always_ff @(posedge cb) o_q <= t;\n  assign o = o_q;\n",
        "  assign o = ~d;\n",
    )


def _edit_through_pin(p: Path) -> None:
    _replace(p, "c.sdc", "-to [get_pins u/d]", "-through [get_pins u/d]")


def test_incremental_matches_full_pin_feed_through(tmp_path: Path, fixtures_dir: Path) -> None:
    """#518: update == build as a flop inside ``u`` ends the path past the pin
    and goes again, and as the SDC says ``-through``."""
    src = fixtures_dir / "sdc_pin_feed_through"
    shutil.copy(src / "mixed.sv", tmp_path / "mixed.sv")
    shutil.copy(src / "to.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    assert _fed_nets(tmp_path) == [["w"]]
    for edit, fed in (
        (_edit_flop_in_pass, []),
        (_edit_no_flop_in_pass, [["w"]]),
        (_edit_through_pin, []),
        (_edit_unrelated, []),
    ):
        edit(tmp_path)
        _update(tmp_path)
        incremental = _clock_summary(tmp_path)
        run_build(tmp_path)
        assert incremental == _clock_summary(tmp_path)
        assert _fed_nets(tmp_path) == fed


def _fed_nets(root: Path) -> list[list[str]]:
    rows = json.loads(_clock_summary(root) or "{}").get("unmatched_names", [])
    return [r["listed"] for r in rows if r["source"] == "sdc_pin_feed_through"]


# -- #522: false paths on an inout pin, and before a reset ------------------


def _edit_pad_drives(p: Path) -> None:
    _replace(p, "io.sv", "  assign t = ~d;\n", "  assign d = q;\n  assign t = ~d;\n")


def _edit_pad_reads(p: Path) -> None:
    _replace(p, "io.sv", "  assign d = q;\n", "")


def _edit_inout_to_input(p: Path) -> None:
    _replace(p, "io.sv", "inout wire d", "input wire d")


def _edit_from_the_pin(p: Path) -> None:
    _replace(p, "c.sdc", "-to [get_pins u/d]", "-from [get_pins u/d]")


def _edit_input_to_inout(p: Path) -> None:
    _replace(p, "io.sv", "input wire d", "inout wire d")


def test_incremental_matches_full_inout_pin(tmp_path: Path, fixtures_dir: Path) -> None:
    """#522: update == build as the pin becomes an input and an inout again,
    and as the SDC names it in ``-from``."""
    src = fixtures_dir / "sdc_inout_reset_pins"
    shutil.copy(src / "io.sv", tmp_path / "io.sv")
    shutil.copy(src / "to.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    for edit, waived, source in (
        (_edit_pad_drives, 1, None),
        (_edit_pad_reads, 1, None),
        (_edit_inout_to_input, 1, None),
        (_edit_from_the_pin, 0, "sdc_pin_direction"),
        (_edit_input_to_inout, 0, "sdc_pin_feed_through"),
        (_edit_unrelated, 0, "sdc_pin_feed_through"),
    ):
        edit(tmp_path)
        _update(tmp_path)
        incremental = _clock_summary(tmp_path)
        run_build(tmp_path)
        assert incremental == _clock_summary(tmp_path)
        payload = json.loads(incremental or "{}")
        assert payload["cdc_suppressed_count"] == waived
        assert [r["source"] for r in payload.get("unmatched_names", [])] == (
            [source] if source else []
        )


def _edit_reset_to_data(p: Path) -> None:
    _replace(p, "rcap.sv", "@(posedge cb or posedge r) if (r)", "@(posedge cb) if (r)")


def _edit_data_to_reset(p: Path) -> None:
    _replace(p, "rcap.sv", "@(posedge cb) if (r)", "@(posedge cb or posedge r) if (r)")


def test_incremental_matches_full_reset_past_a_pin(tmp_path: Path, fixtures_dir: Path) -> None:
    """#522: the note for a path into a reset goes and comes back as ``r``
    becomes data."""
    src = fixtures_dir / "sdc_inout_reset_pins"
    shutil.copy(src / "rcap.sv", tmp_path / "rcap.sv")
    shutil.copy(src / "reset.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    assert _fed_nets(tmp_path) == [["r"]]
    for edit in (_edit_reset_to_data, _edit_data_to_reset, _edit_unrelated):
        edit(tmp_path)
        _update(tmp_path)
        incremental = _clock_summary(tmp_path)
        run_build(tmp_path)
        assert incremental == _clock_summary(tmp_path)
        assert _fed_nets(tmp_path) == ([] if edit is _edit_reset_to_data else [["r"]])


# -- #523: a half false path through a net before logic ---------------------


def _edit_half_direct(p: Path) -> None:
    _replace(p, "half.sv", "  assign m = ~a_q;\n", "  assign m = a_q;\n")


def _edit_half_other_register(p: Path) -> None:
    _replace(p, "half.sv", "q <= m;", "q2 <= m;")
    _replace(p, "half.sv", "output logic q, y", "output logic q2, y")


def _edit_half_register_back(p: Path) -> None:
    _replace(p, "half.sv", "q2 <= m;", "q <= m;")
    _replace(p, "half.sv", "output logic q2, y", "output logic q, y")


def _edit_half_second_reader(p: Path) -> None:
    _replace(p, "half.sv", "endmodule\n\nmodule top(", "endmodule\n\nmodule top(output logic z, ")
    _replace(p, "half.sv", "q <= m;", "q <= m;\n  always_ff @(posedge cb) z <= ~a_q;")


def test_incremental_matches_full_half_through(tmp_path: Path, fixtures_dir: Path) -> None:
    """#523: the note for a half goes and comes with the crossings past logic."""
    src = fixtures_dir / "sdc_half_through"
    shutil.copy(src / "half.sv", tmp_path / "half.sv")
    shutil.copy(src / "both.sdc", tmp_path / "c.sdc")
    run_build(tmp_path)
    for edit, said in (
        (_edit_unrelated, []),
        (_edit_half_other_register, ["a_q"]),
        (_edit_half_register_back, []),
        (_edit_half_direct, []),
        (_edit_half_second_reader, ["a_q"]),
    ):
        edit(tmp_path)
        _update(tmp_path)
        incremental = _clock_summary(tmp_path)
        run_build(tmp_path)
        assert incremental == _clock_summary(tmp_path)
        payload = json.loads(incremental or "{}")
        halves = [
            u["name"]
            for u in payload.get("unmatched_names", [])
            if u["source"] == "sdc_half_false_path"
        ]
        assert halves[-1:] == said


# -- #423: SDC objects naming VHDL names in any case -------------------------

_VHDL_CASE_SDC = (
    "create_clock -name a -period 5 [get_ports CA]\n"
    "create_clock -name b -period 7 [get_ports CB]\n"
    "set_false_path -through [get_nets U_X/Y_Z/N]\n"
)


def _edit_vhdl_case_relabel(p: Path) -> None:
    # U_X becomes u_X: the same VHDL label, so U_X/Y_Z/N still names it.
    _replace(p, "up.vhd", "U_X : entity", "u_X : entity")


def _edit_vhdl_case_rename(p: Path) -> None:
    # U_X becomes U_Q: U_X/Y_Z/N names nothing, said.
    _replace(p, "up.vhd", "U_X : entity", "U_Q : entity")


def _edit_vhdl_case_signal(p: Path) -> None:
    # The leaf's N becomes n (case only): still named.
    _replace(p, "up.vhd", "signal N :", "signal n :")


def _edit_vhdl_case_retarget(p: Path) -> None:
    # The SDC alone changes (the HDL is clean): U_X -> u_w.
    _replace(p, "c.sdc", "[get_nets U_X/Y_Z/N]", "[get_nets u_w/y_Z/n]")


@pytest.mark.parametrize(
    ("edit", "waived", "said"),
    [
        (_edit_vhdl_case_relabel, ["rtl.u_x.y_z"], []),
        (_edit_vhdl_case_rename, [], ["U_X/Y_Z/N"]),
        (_edit_vhdl_case_signal, ["rtl.u_x.y_z"], []),
        (_edit_vhdl_case_retarget, ["rtl.u_w.y_z"], []),
        (_edit_unrelated, ["rtl.u_x.y_z"], []),
    ],
    ids=["relabel-case", "rename", "signal-case", "retarget", "unrelated"],
)
def test_incremental_matches_full_sdc_vhdl_case(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    waived: list[str],
    said: list[str],
) -> None:
    """#423: update == build when an edit changes the case of a VHDL label
    or signal an SDC path names in another case (the binding stays), renames
    it (said), or retargets the SDC alone."""
    shutil.copy(fixtures_dir / "sdc_vhdl_case" / "up.vhd", tmp_path / "up.vhd")
    (tmp_path / "c.sdc").write_text(_VHDL_CASE_SDC)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    payload = json.loads(incremental or "{}")
    assert (
        sorted(i for e in payload.get("cdc_suppressed", ()) for i in e.get("instances", ()))
        == waived
    )
    assert [r["name"] for r in payload.get("unmatched_names", [])] == said


# -- #422: conditionals that share a line with code ---------------------------------

_INLINE_TOP = (
    '`include "defs.svh"\n'
    "module top(input logic a);\n"
    "`ifdef A\n"
    "  sub w (.a(a));\n"
    "`else\n"
    "  sub u (.a(a));\n"
    "`endif\n"
    "  sub v (.a(a));\n"
    "endmodule\n"
)
_INLINE_ONE_LINE = "`ifdef A sub w (.a(a)); `else sub u (.a(a)); `endif\n"


def _inline_join(p: Path) -> None:
    # The multi-line conditional becomes one line (and the file one line shorter).
    text = (p / "top.sv").read_text()
    multi = "`ifdef A\n  sub w (.a(a));\n`else\n  sub u (.a(a));\n`endif\n"
    (p / "top.sv").write_text(text.replace(multi, _INLINE_ONE_LINE))


def _inline_to_header(p: Path) -> None:
    _inline_join(p)
    _replace(p, "top.sv", "module top(input logic a);\n`ifdef", "module top(input logic a); `ifdef")


def _inline_remove(p: Path) -> None:
    _inline_join(p)
    _replace(p, "top.sv", _INLINE_ONE_LINE, "")


def _inline_define_in_header(p: Path) -> None:
    # Only the included header changes: A becomes defined for top.sv's line.
    _inline_join(p)
    _update(p)
    (p / "defs.svh").write_text("`define A\n")


def _inline_swap_branches(p: Path) -> None:
    _inline_to_header(p)
    _update(p)
    _replace(p, "top.sv", "`ifdef A", "`ifndef A")


def _inline_instances(root: Path) -> list[tuple[str, bool]]:
    return sorted(
        (d["name"], bool(d["attrs"].get("conditional")))
        for _, d in _graph(root).nodes(data=True)
        if d["kind"].name == "INSTANCE"
    )


@pytest.mark.parametrize(
    ("edit", "instances"),
    [
        (_inline_join, [("u", False), ("v", False), ("w", True)]),
        (_inline_to_header, [("u", False), ("v", False), ("w", True)]),
        (_inline_remove, [("v", False)]),
        (_inline_define_in_header, [("v", False), ("w", False)]),
        (_inline_swap_branches, [("u", True), ("v", False), ("w", False)]),
    ],
    ids=["join", "to-header", "remove", "define-in-header", "swap-branches"],
)
def test_incremental_matches_full_one_line_conditionals(
    tmp_path: Path, edit: Callable[[Path], None], instances: list[tuple[str, bool]]
) -> None:
    """#422: update == build when a conditional moves onto one line (on its
    own or after the module header), goes away, flips its sense, or its
    macro gets defined in an included header."""
    (tmp_path / "sub.sv").write_text("module sub(input logic a);\nendmodule\n")
    (tmp_path / "defs.svh").write_text("// no defines\n")
    (tmp_path / "top.sv").write_text(_INLINE_TOP)
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    assert _inline_instances(tmp_path) == instances


@pytest.mark.parametrize("layout", ["own", "header"])
def test_incremental_matches_full_one_line_conditional_define_change(
    tmp_path: Path, layout: str
) -> None:
    """#422: a -D change on a one-line conditional: update (with the new
    defines) == build (with them)."""
    (tmp_path / "sub.sv").write_text("module sub(input logic a);\nendmodule\n")
    (tmp_path / "defs.svh").write_text("// no defines\n")
    (tmp_path / "top.sv").write_text(_INLINE_TOP)
    _inline_join(tmp_path) if layout == "own" else _inline_to_header(tmp_path)
    run_build(tmp_path, options=BuildOptions(defines={"A": ""}))
    after = BuildOptions(defines={"B": ""}, bounded_link=_BOUNDED_LINK)
    run_update(tmp_path, options=after)
    incremental = _signature(_graph(tmp_path))
    run_build(tmp_path, options=BuildOptions(defines={"B": ""}))
    assert incremental == _signature(_graph(tmp_path))
    assert _inline_instances(tmp_path) == [("u", False), ("v", False)]


# -- #434: directives inside a /* */ comment --------------------------------------

_COMMENT_COND = "`ifdef A\n  sub w (.a(a));\n`else\n  sub u (.a(a));\n`endif\n"
_COMMENT_BOTH = [("u", False), ("v", False), ("w", True)]


def _comment_out(p: Path) -> None:
    _replace(p, "top.sv", _COMMENT_COND, f"/*\n{_COMMENT_COND}*/\n")


def _comment_out_back(p: Path) -> None:
    _comment_out(p)
    _update(p)
    _replace(p, "top.sv", f"/*\n{_COMMENT_COND}*/\n", _COMMENT_COND)


def _comment_ifdef_only(p: Path) -> None:
    # The issue's shape: only the `ifdef is commented out, with no `endif.
    _replace(p, "top.sv", _COMMENT_COND, "/*\n`ifdef A\n*/\n  sub w (.a(a));\n")


def _comment_define(p: Path) -> None:
    (p / "defs.svh").write_text("`define A\n")
    _update(p)
    (p / "defs.svh").write_text("/* off:\n`define A\n*/\n")


def _comment_define_back(p: Path) -> None:
    _comment_define(p)
    _update(p)
    (p / "defs.svh").write_text("`define A\n")


def _comment_include(p: Path) -> None:
    # A header no file includes parses alone where it sorts: after top.sv, so
    # its `define does not reach top.sv once the `include is commented out.
    (p / "zdefs.svh").write_text("`define A\n")
    _replace(p, "top.sv", '"defs.svh"', '"zdefs.svh"')
    _update(p)
    _replace(p, "top.sv", '`include "zdefs.svh"\n', '/*\n`include "zdefs.svh"\n*/\n')


def _comment_include_back(p: Path) -> None:
    _comment_include(p)
    _update(p)
    _replace(p, "top.sv", '/*\n`include "zdefs.svh"\n*/\n', '`include "zdefs.svh"\n')


@pytest.mark.parametrize(
    ("edit", "instances"),
    [
        (_comment_out, [("v", False)]),
        (_comment_out_back, _COMMENT_BOTH),
        (_comment_ifdef_only, [("v", False), ("w", False)]),
        (_comment_define, _COMMENT_BOTH),
        (_comment_define_back, [("v", False), ("w", False)]),
        (_comment_include, _COMMENT_BOTH),
        (_comment_include_back, [("v", False), ("w", False)]),
    ],
    ids=[
        "conditional",
        "conditional-back",
        "ifdef-only",
        "define",
        "define-back",
        "include",
        "include-back",
    ],
)
def test_incremental_matches_full_commented_out_directives(
    tmp_path: Path, edit: Callable[[Path], None], instances: list[tuple[str, bool]]
) -> None:
    """#434: update == build when a directive is commented out with
    ``/* */`` lines around it, and when it comes back."""
    (tmp_path / "sub.sv").write_text("module sub(input logic a);\nendmodule\n")
    (tmp_path / "defs.svh").write_text("// no defines\n")
    (tmp_path / "top.sv").write_text(_INLINE_TOP)
    run_build(tmp_path)
    edit(tmp_path)
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    assert _inline_instances(tmp_path) == instances


def test_macro_named_in_a_comment_is_no_dependency(tmp_path: Path) -> None:
    """#434 / #446: a macro a later file only names inside a ``/* */``
    comment does not re-parse that file when it is defined."""
    (tmp_path / "a.sv").write_text("module a;\nendmodule\n")
    (tmp_path / "b.sv").write_text("/* set\n`ifdef M\n  `M */\nmodule b;\nendmodule\n")
    run_build(tmp_path)
    (tmp_path / "a.sv").write_text("`define M 1\nmodule a;\nendmodule\n")
    report = run_update(tmp_path, options=BuildOptions(bounded_link=_BOUNDED_LINK))
    assert report.reparsed == {"a.sv": "changed"}
    _assert_incremental_matches_full(tmp_path, "macro named in a comment")


# -- #485: a macro named in a string literal ------------------------------------


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("", '`define URL "http://example.com"\n'),
        ('`define URL "http://example.com"\n', ""),
        ("`define URL a\n", '`define URL "http://example.com"\n'),
    ],
    ids=["defined", "removed", "changed"],
)
def test_macro_named_in_a_string_is_no_dependency(
    tmp_path: Path, fixtures_dir: Path, before: str, after: str
) -> None:
    """update == build when the macro changes, and the file is not parsed again."""
    design = (fixtures_dir / "preproc_strings" / "cdc.sv").read_text().splitlines(True)
    (tmp_path / "b.sv").write_text("".join(line for line in design if "`define" not in line))
    (tmp_path / "a.sv").write_text(f"{before}module a;\nendmodule\n")
    run_build(tmp_path)
    (tmp_path / "a.sv").write_text(f"{after}module a;\nendmodule\n")
    report = run_update(tmp_path, options=BuildOptions(bounded_link=_BOUNDED_LINK))
    assert report.reparsed == {"a.sv": "changed"}
    _assert_incremental_matches_full(tmp_path, "macro named in a string")
    suspects = json.loads(dict(_summaries(tmp_path))["clock_domains"])["cdc_suspects"]
    assert [s["signal_name"] for s in suspects] == ["a_q"]


@pytest.mark.parametrize("back", [False, True], ids=["quoted", "back"])
def test_incremental_matches_full_macro_use_moves_into_a_string(tmp_path: Path, back: bool) -> None:
    """An edit puts a macro use into quotes, or takes the quotes away."""
    texts = [
        "module b;\n  initial $display(`MSG);\nendmodule\n",
        'module b;\n  initial $display("`MSG");\nendmodule\n',
    ]
    (tmp_path / "a.sv").write_text('`define MSG "hello"\nmodule a;\nendmodule\n')
    (tmp_path / "b.sv").write_text(texts[back])
    run_build(tmp_path)
    (tmp_path / "b.sv").write_text(texts[not back])
    _assert_incremental_matches_full(tmp_path, "macro use in quotes")


# -- #432: `define / `undef / `include behind code on a line ------------------------

_MID_CFG = "module cfg(input logic a);\nendmodule\n"
_MID_HEADER = "module top(input logic a);"
_MID_INCLUDE = ' `include "body.svh" sub v (.a(a));'


def _mid_project(root: Path) -> None:
    """top.sv includes body.svh behind its module header and tests ``A``,
    which nothing defines yet; cfg.sv compiles before it."""
    (root / "sub.sv").write_text("module sub(input logic a);\nendmodule\n")
    (root / "cfg.sv").write_text(_MID_CFG)
    (root / "body.svh").write_text("  sub w (.a(a));\n")
    (root / "top.sv").write_text(
        f"{_MID_HEADER}{_MID_INCLUDE}\n"
        "`ifdef A\n  sub x (.a(a));\n`else\n  sub u (.a(a));\n`endif\nendmodule\n"
    )


def _mid_define(p: Path) -> None:
    _replace(p, "top.sv", _MID_HEADER, f"{_MID_HEADER} `undef B `define A")
    _replace(p, "top.sv", f"`define A{_MID_INCLUDE}", f"`define A\n{_MID_INCLUDE}")


def _mid_define_back(p: Path) -> None:
    before = (p / "top.sv").read_text()
    _mid_define(p)
    _update(p)
    (p / "top.sv").write_text(before)


def _mid_define_earlier(p: Path) -> None:
    _replace(p, "cfg.sv", "logic a);", "logic a); `define A \\\n  1")


def _mid_define_earlier_back(p: Path) -> None:
    _mid_define_earlier(p)
    _update(p)
    (p / "cfg.sv").write_text(_MID_CFG)


def _mid_undef_earlier(p: Path) -> None:
    _replace(p, "cfg.sv", "module cfg", "`define A\nmodule cfg")
    _update(p)
    _replace(p, "cfg.sv", "logic a);", "logic a); `undef A")


def _mid_edit_header(p: Path) -> None:
    (p / "body.svh").write_text("  sub w2 (.a(a));\n")


def _mid_header_defines(p: Path) -> None:
    (p / "body.svh").write_text("  sub w (.a(a)); `define A\n")


def _mid_drop_include(p: Path) -> None:
    _replace(p, "top.sv", _MID_INCLUDE, " sub v (.a(a));")
    (p / "body.svh").write_text("`define HDR_ONLY\n")


def _mid_add_include(p: Path) -> None:
    _replace(p, "top.sv", _MID_INCLUDE, " sub v (.a(a));")
    _update(p)
    _replace(p, "top.sv", " sub v (.a(a));", _MID_INCLUDE)


_MID_X, _MID_U = [("x", False)], [("u", False), ("x", True)]
_MID_VW = [("v", False), ("w", False)]


@pytest.mark.parametrize(
    ("edit", "instances", "reparsed"),
    [
        (_mid_define, [*_MID_VW, *_MID_X], {"top.sv": "changed"}),
        (_mid_define_back, [*_MID_VW, *_MID_U], {"top.sv": "changed"}),
        (
            _mid_define_earlier,
            [*_MID_VW, *_MID_X],
            {"cfg.sv": "changed", "top.sv": "`A now defined"},
        ),
        (
            _mid_define_earlier_back,
            [*_MID_VW, *_MID_U],
            {"cfg.sv": "changed", "top.sv": "`A no longer defined"},
        ),
        (
            _mid_undef_earlier,
            [*_MID_VW, *_MID_U],
            {"cfg.sv": "changed", "top.sv": "`A no longer defined"},
        ),
        (_mid_edit_header, [("v", False), ("w2", False), *_MID_U], None),
        (_mid_header_defines, [*_MID_VW, *_MID_X], None),
        (_mid_drop_include, [("v", False), *_MID_U], None),
        (_mid_add_include, [*_MID_VW, *_MID_U], None),
    ],
    ids=[
        "define",
        "define-back",
        "define-in-earlier-file",
        "define-in-earlier-file-back",
        "undef-in-earlier-file",
        "edit-header",
        "define-in-header",
        "drop-include",
        "add-include",
    ],
)
def test_incremental_matches_full_midline_directives(
    tmp_path: Path,
    edit: Callable[[Path], None],
    instances: list[tuple[str, bool]],
    reparsed: dict[str, str] | None,
) -> None:
    """#432: update == build when a directive behind code comes or goes, in
    the file, in an earlier one or in the header it includes; the files that
    depend on it are re-parsed (*reparsed*: exactly these)."""
    _mid_project(tmp_path)
    run_build(tmp_path)
    assert _inline_instances(tmp_path) == sorted([*_MID_VW, *_MID_U])
    edit(tmp_path)
    report = _update_report(tmp_path)
    assert report.full_rebuild_reason is None
    if reparsed is None:  # body.svh changed, or the `include of it did
        assert "top.sv" in report.reparsed
    else:
        assert report.reparsed == reparsed
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    assert _inline_instances(tmp_path) == sorted(instances)


# -- #433: directives in the text of a macro ------------------------------------------

_MB_CFG = "module cfg(input logic a);\nendmodule\n"
_MB_PICK = "`define PICK `ifdef A sub w (.a(a)); `else sub u (.a(a)); `endif\n"


def _mb_project(root: Path) -> None:
    """top.sv uses two macros of an earlier file: PICK, the only reader of
    ``A``, and BODY, which includes body.svh."""
    (root / "a_cfg.sv").write_text(_MB_CFG)
    (root / "b_macros.sv").write_text(
        f'{_MB_PICK}`define BODY `include "body.svh"\nmodule macros;\nendmodule\n'
    )
    (root / "body.svh").write_text("  sub v (.a(a));\n")
    (root / "sub.sv").write_text("module sub(input logic a);\nendmodule\n")
    (root / "top.sv").write_text("module top(input logic a);\n  `PICK\n  `BODY\nendmodule\n")


def _mb_define(p: Path) -> None:
    _replace(p, "a_cfg.sv", "module cfg", "`define A\nmodule cfg")


def _mb_define_back(p: Path) -> None:
    _mb_define(p)
    _update(p)
    (p / "a_cfg.sv").write_text(_MB_CFG)


def _mb_define_in_macro(p: Path) -> None:
    _replace(p, "a_cfg.sv", "module cfg", "`define ON `define A\n`ON\nmodule cfg")


def _mb_edit_macro(p: Path) -> None:
    _replace(p, "b_macros.sv", "`ifdef A", "`ifndef A")


def _mb_drop_conditional(p: Path) -> None:
    _replace(p, "b_macros.sv", _MB_PICK, "`define PICK sub u (.a(a));\n")


def _mb_edit_header(p: Path) -> None:
    (p / "body.svh").write_text("  sub v2 (.a(a));\n")


def _mb_header_reads(p: Path) -> None:
    """The header, reached only through BODY, starts to test ``A`` too."""
    (p / "body.svh").write_text("`ifndef A\n  sub v (.a(a));\n`endif\n")
    _update(p)
    _mb_define(p)


def _mb_drop_use(p: Path) -> None:
    _replace(p, "top.sv", "  `BODY\n", "")
    (p / "body.svh").write_text("`define HDR_ONLY\n")


_MB_ALT = [("u", False), ("w", True)]


@pytest.mark.parametrize(
    ("edit", "instances", "reparsed"),
    [
        (
            _mb_define,
            [("v", False), ("w", False)],
            {"a_cfg.sv": "changed", "top.sv": "`A now defined"},
        ),
        (
            _mb_define_back,
            [("v", False), *_MB_ALT],
            {"a_cfg.sv": "changed", "top.sv": "`A no longer defined"},
        ),
        (
            _mb_define_in_macro,
            [("v", False), ("w", False)],
            {"a_cfg.sv": "changed", "top.sv": "`A now defined"},
        ),
        (
            _mb_edit_macro,
            [("u", True), ("v", False), ("w", False)],
            {"b_macros.sv": "changed", "top.sv": "uses `PICK"},
        ),
        (
            _mb_drop_conditional,
            [("u", False), ("v", False)],
            {"b_macros.sv": "changed", "top.sv": "uses `PICK"},
        ),
        (_mb_edit_header, [("v2", False), *_MB_ALT], None),
        (_mb_header_reads, [("w", False)], None),
        (_mb_drop_use, _MB_ALT, None),
    ],
    ids=[
        "define",
        "define-back",
        "define-in-a-macro",
        "edit-macro",
        "drop-conditional",
        "edit-header",
        "header-reads",
        "drop-use",
    ],
)
def test_incremental_matches_full_macro_body_directives(
    tmp_path: Path,
    edit: Callable[[Path], None],
    instances: list[tuple[str, bool]],
    reparsed: dict[str, str] | None,
) -> None:
    """#433: update == build when a name that only a macro's text tests is
    set, the macro changes, or the header its text includes does; the files
    that depend on it are re-parsed (*reparsed*: exactly these)."""
    _mb_project(tmp_path)
    run_build(tmp_path)
    assert _inline_instances(tmp_path) == [("u", False), ("v", False), ("w", True)]
    edit(tmp_path)
    report = _update_report(tmp_path)
    assert report.full_rebuild_reason is None
    if reparsed is None:
        assert "top.sv" in report.reparsed
    else:
        assert report.reparsed == reparsed
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    assert _inline_instances(tmp_path) == sorted(instances)


def test_incremental_matches_full_macro_body_define_change(tmp_path: Path) -> None:
    """#433: a -D change on a name only a macro's text tests."""
    _mb_project(tmp_path)
    run_build(tmp_path, options=BuildOptions(defines={"A": ""}))
    assert _inline_instances(tmp_path) == [("v", False), ("w", False)]
    run_update(tmp_path, options=BuildOptions(defines={"B": ""}, bounded_link=_BOUNDED_LINK))
    incremental = _signature(_graph(tmp_path))
    run_build(tmp_path, options=BuildOptions(defines={"B": ""}))
    assert incremental == _signature(_graph(tmp_path))
    assert _inline_instances(tmp_path) == [("u", False), ("v", False)]


# -- #484: headers that only a text tried instead of the both-branches one includes ------

_FI_SYNC = "  always_ff @(posedge clk_b) begin s <= a_q; q <= s; end\n"
_FI_RAW = "  always_ff @(posedge clk_b) q <= a_q;\n"
#: With it, resolving `ifdef FAST parses no better, so that text is rejected.
_FI_BROKEN = "  assign = ;\n  assign = ;\nendmodule endmodule ( (\n"
_FI_OTHER = "module other(input logic a);\nendmodule\n"


def _fi_top(fixtures_dir: Path, shape: str = "fallback-only", name: str = "top") -> str:
    """top.sv, or one like it. *shape*: ``both-texts`` includes body.svh in the
    both-branches text too; ``issue`` is the issue's file, whose skipped branch
    defines a name that an `` `ifndef `` around the include tests. Since #493
    that is one of the first kind."""
    text = (fixtures_dir / "preproc_fallback_includes" / "top.sv").read_text()
    text = text.replace("module top", f"module {name}")
    if shape == "both-texts":
        return text.replace('`define HDR "fast.svh"\n', "")
    if shape == "issue":
        text = text.replace('`define HDR "fast.svh"', "`define NO_BODY")
        return text.replace("`include `HDR", "`ifndef NO_BODY\n`include `HDR\n`endif")
    return text


def _fi_project(
    root: Path,
    fixtures_dir: Path,
    body: str | None,
    shape: str = "fallback-only",
    vhdl: bool = False,
) -> BuildOptions:
    (root / "top.sv").write_text(_fi_top(fixtures_dir, shape))
    (root / "other.sv").write_text(_FI_OTHER)
    shutil.copy(fixtures_dir / "preproc_fallback_includes" / "fast.svh", root)
    _fi_write(root, "body.svh", body)
    if vhdl:  # the link is then never incremental
        (root / "e.vhd").write_text("entity e is end e;\narchitecture a of e is begin end a;\n")
    return BuildOptions(bounded_link=_BOUNDED_LINK)


def _fi_write(root: Path, name: str, text: str | None) -> None:
    if text is None:
        (root / name).unlink(missing_ok=True)
    else:
        (root / name).write_text(text)


def _fi_crossing(root: Path) -> list[str]:
    """How each reader of a_q synchronizes it."""
    payload = json.loads(_clock_summary(root) or "{}")
    return [
        (e.get("synchronizer") or {}).get("kind") or e["why"]
        for e in payload["cdc_suspects"]
        if e["signal_name"] == "a_q"
    ]


def _fi_expected(body: str | None) -> list[str]:
    return {_FI_SYNC: ["n_flop"], _FI_RAW: ["no_synchronizer"]}.get(body or "", [])


@pytest.mark.parametrize("vhdl", [False, True], ids=["sv", "with-vhdl"])
@pytest.mark.parametrize("shape", ["fallback-only", "both-texts", "issue"])
@pytest.mark.parametrize(
    "bodies",
    [
        # Edited, removed, added back, and broken so that the text that
        # includes it is rejected; then the way back.
        [_FI_SYNC, _FI_RAW, None, _FI_SYNC, _FI_BROKEN, _FI_RAW],
        # Only a rejected text includes it before the first edit.
        [_FI_BROKEN, _FI_SYNC, _FI_BROKEN, None, _FI_BROKEN],
        # There is no such header at first.
        [None, _FI_RAW, None],
    ],
    ids=["edit-remove-add", "rejected-first", "created"],
)
def test_incremental_matches_full_fallback_only_header(
    tmp_path: Path, fixtures_dir: Path, bodies: list[str | None], shape: str, vhdl: bool
) -> None:
    """#484: an edit of a header that only the text in use, or only a rejected
    one, includes re-parses the including file. On main the bounded path failed
    with KeyError: 'kind' and the other one kept the old crossing."""
    options = _fi_project(tmp_path, fixtures_dir, bodies[0], shape, vhdl)
    run_build(tmp_path, options=options)
    assert _fi_crossing(tmp_path) == _fi_expected(bodies[0])
    for number, body in enumerate(bodies[1:], start=1):
        _fi_write(tmp_path, "body.svh", body)
        report = run_update(tmp_path, options=options)
        assert report.full_rebuild_reason is None
        assert "top.sv" in report.reparsed and "other.sv" not in report.reparsed
        _assert_tables_match_build(tmp_path, options, f"edit {number}")
        assert _fi_crossing(tmp_path) == _fi_expected(body)
    assert run_update(tmp_path, options=options).up_to_date
    # An edit that does not touch the header leaves the file alone.
    (tmp_path / "other.sv").write_text(_FI_OTHER + "// touched\n")
    assert run_update(tmp_path, options=options).reparsed == {"other.sv": "changed"}


@pytest.mark.parametrize("shape", ["fallback-only", "both-texts", "issue"])
def test_incremental_matches_full_fallback_only_nested_header(
    tmp_path: Path, fixtures_dir: Path, shape: str
) -> None:
    """#484: a header that the header includes, removed and created too."""
    options = _fi_project(tmp_path, fixtures_dir, '`include "in.svh"\n', shape)
    (tmp_path / "in.svh").write_text(_FI_SYNC)
    run_build(tmp_path, options=options)
    for number, body in enumerate([_FI_RAW, None, _FI_SYNC], start=1):
        _fi_write(tmp_path, "in.svh", body)
        assert "top.sv" in run_update(tmp_path, options=options).reparsed
        _assert_tables_match_build(tmp_path, options, f"edit {number}")
        assert _fi_crossing(tmp_path) == _fi_expected(body)


def test_incremental_matches_full_created_nested_header(tmp_path: Path) -> None:
    """#484: the same without a conditional: top.sv splices the header whose
    include resolves now, and was not parsed again."""
    (tmp_path / "top.sv").write_text(
        'module top(input logic clk_b, a_q, output logic q);\n`include "body.svh"\nendmodule\n'
    )
    (tmp_path / "body.svh").write_text('`include "in.svh"\n')
    options = BuildOptions(bounded_link=_BOUNDED_LINK)
    run_build(tmp_path, options=options)
    (tmp_path / "in.svh").write_text(_FI_RAW)
    assert run_update(tmp_path, options=options).reparsed == {
        "in.svh": "added",
        "body.svh": "include 'in.svh' now resolvable",
        "top.sv": "includes body.svh",
    }
    _assert_tables_match_build(tmp_path, options, "created")


def test_fallback_only_header_has_an_includes_edge(tmp_path: Path, fixtures_dir: Path) -> None:
    """#484: the include of the text in use is in the graph, so ``impact`` finds
    the file; that of a rejected text is a dependency only."""
    from hdl_kgraph.graph.analysis import impact_radius

    options = _fi_project(tmp_path, fixtures_dir, _FI_SYNC)
    run_build(tmp_path, options=options)
    graph = _graph(tmp_path)
    edges = graph.get_edge_data("file:top.sv", "file:body.svh").values()
    assert [(d["kind"], d["confidence"], d["attrs"]) for d in edges] == [
        (EdgeKind.INCLUDES, 1.0, {"line": 13})
    ]
    assert "file:top.sv" in {n.node_id for n in impact_radius(graph, ["file:body.svh"])}
    recorded = {"included": ["body.svh"], "unresolved": []}
    assert json.loads(_macro_deps(tmp_path)["top.sv"])["fallback"] == recorded
    assert "fallback" not in json.loads(_macro_deps(tmp_path)["other.sv"])

    (tmp_path / "body.svh").write_text(_FI_BROKEN)
    run_build(tmp_path, options=options)
    assert not _graph(tmp_path).has_edge("file:top.sv", "file:body.svh")
    assert json.loads(_macro_deps(tmp_path)["top.sv"])["fallback"] == recorded


def test_fallback_only_header_that_is_missing_warns(tmp_path: Path, fixtures_dir: Path) -> None:
    """#484: the text in use names a header that is not there: a stub and a
    warning, as for any include."""
    options = _fi_project(tmp_path, fixtures_dir, None)
    report = run_build(tmp_path, options=options)
    assert 'top.sv:13: cannot resolve `include "body.svh"' in report.preproc_warnings
    assert report.includes_unresolved == 1
    assert _graph(tmp_path).has_edge("file:top.sv", "unresolved:include_file:body.svh")


def test_fallback_only_header_keeps_its_macros_for_later_files(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#484: such a header stays a unit of its own, so a file compiled after it
    still sees the macros it defines, and a parallel build gives the same."""
    options = _fi_project(tmp_path, fixtures_dir, "`define W 8\n" + _FI_SYNC)
    (tmp_path / "later.sv").write_text("module later(input logic [`W-1:0] a);\nendmodule\n")
    (tmp_path / "files.f").write_text("top.sv\nbody.svh\nlater.sv\n")
    options.filelists = [tmp_path / "files.f"]
    report = run_build(tmp_path, options=options)
    assert "included" not in report.skipped
    (port,) = [d for _, d in _graph(tmp_path).nodes(data=True) if d["qualified_name"] == "later.a"]
    assert port["attrs"]["type_text"] == "input logic [8-1:0]"
    options.jobs = 3
    _assert_tables_match_build(tmp_path, options, "a parallel build")


@pytest.mark.parametrize("reverse", [False, True], ids=["drops", "takes"])
def test_incremental_matches_full_header_unit_under_a_fallback(
    tmp_path: Path, fixtures_dir: Path, reverse: bool
) -> None:
    """#484: a.sv stops or starts including body.svh in its both-branches text,
    so the header becomes, or is no longer, a unit of its own, while top.sv
    splices it by its fallback text and is not edited."""
    options = _fi_project(tmp_path, fixtures_dir, _FI_SYNC)
    texts = [_fi_top(fixtures_dir, "both-texts", "a"), _fi_top(fixtures_dir, name="a")]
    if reverse:
        texts.reverse()
    (tmp_path / "a.sv").write_text(texts[0])
    run_build(tmp_path, options=options)
    (tmp_path / "a.sv").write_text(texts[1])
    report = run_update(tmp_path, options=options)
    assert report.full_rebuild_reason is None
    assert report.reparsed["body.svh"] == ("now included" if reverse else "no longer included")
    assert report.reparsed.get("top.sv") == ("includes body.svh" if _BOUNDED_LINK else None)
    _assert_tables_match_build(tmp_path, options, "a.sv")


def test_incremental_matches_full_header_unit_in_a_filelist(tmp_path: Path) -> None:
    """#484: the same without a conditional: a filelist names the header
    between its two includers, and the first one drops the include. The bounded
    path failed with KeyError: 'kind'."""
    text = "module {0}(input logic clk_b, a_q, output logic q);\n{1}endmodule\n"
    include = '`include "body.svh"\n'
    (tmp_path / "a.sv").write_text(text.format("a", include))
    (tmp_path / "m.sv").write_text(text.format("m", include))
    (tmp_path / "body.svh").write_text(_FI_RAW)
    (tmp_path / "files.f").write_text("a.sv\nbody.svh\nm.sv\n")
    options = BuildOptions(filelists=[tmp_path / "files.f"], bounded_link=_BOUNDED_LINK)
    run_build(tmp_path, options=options)
    for change in ("", include):
        (tmp_path / "a.sv").write_text(text.format("a", change))
        assert run_update(tmp_path, options=options).full_rebuild_reason is None
        _assert_tables_match_build(tmp_path, options, f"a.sv with {change!r}")


def test_incremental_matches_full_header_takes_its_own_file_node(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#484: top.sv owned the FILE node of a header it spliced by its fallback
    text. When it stops, the header's own unit has two, the parser's and a
    minimal one for the macro it defines, and the first one counts."""
    options = _fi_project(tmp_path, fixtures_dir, f"`define BODY\n{_FI_SYNC}")
    text = _fi_top(fixtures_dir)
    (tmp_path / "top.sv").write_text(
        text.replace("`include `HDR", "`ifndef NO_BODY\n`include `HDR\n`endif")
    )
    (tmp_path / "a_cfg.sv").write_text("// nothing\n")
    (tmp_path / "files.f").write_text("a_cfg.sv\ntop.sv\nbody.svh\nfast.svh\n")
    options.filelists = [tmp_path / "files.f"]
    run_build(tmp_path, options=options)
    (tmp_path / "a_cfg.sv").write_text("`define NO_BODY\n")
    assert run_update(tmp_path, options=options).reparsed["top.sv"] == "`NO_BODY now defined"
    _assert_tables_match_build(tmp_path, options, "a_cfg.sv")


@pytest.mark.parametrize("edit", [False, True], ids=["stale", "edit"])
def test_update_repairs_a_database_without_fallback_includes(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, edit: bool
) -> None:
    """#484: a database written before the fix does not say which headers the
    other texts include, and its last update may have left it stale. The next
    update parses the files that fell back again, once, and no other."""
    options = _fi_project(tmp_path, fixtures_dir, _FI_SYNC)
    run_build(tmp_path, options=options)
    current = json.loads(_macro_deps(tmp_path)["top.sv"])
    for key in ("fallback", "includes", "headers"):  # the last two came with #543
        del current[key]
    _set_macro_deps(tmp_path, "top.sv", json.dumps(current, sort_keys=True))
    with contextlib.closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
        conn.execute("DELETE FROM edges WHERE kind = 'includes'")
    (tmp_path / "body.svh").write_text(_FI_RAW)
    expected = {"top.sv": "fallback includes not recorded"}
    if edit:
        expected["body.svh"] = "changed"
    else:
        # What an update on the in-memory path did before the fix.
        with monkeypatch.context() as before:
            before.setattr(
                SqliteStore, "load_units_without_fallback_includes", lambda self, note: []
            )
            before.setattr(SqliteStore, "load_units_without_include_records", lambda self: [])
            old = BuildOptions(bounded_link=False)
            assert run_update(tmp_path, options=old).reparsed == {"body.svh": "changed"}
            assert run_update(tmp_path, options=old).up_to_date
        assert _fi_crossing(tmp_path) == ["n_flop"]
    report = run_update(tmp_path, options=options)
    assert report.full_rebuild_reason is None
    assert report.reparsed == expected
    _assert_tables_match_build(tmp_path, options, "repair")
    assert _fi_crossing(tmp_path) == ["no_synchronizer"]
    assert run_update(tmp_path, options=options).up_to_date


# -- #453: conditionals on an expression over macro names ------------------------------

_EX_CFG = "module cfg(input logic a);\nendmodule\n"


def _ex_project(root: Path) -> None:
    """top.sv tests ``A`` and ``B`` in one expression, and guard.svh, which it
    includes, ``G`` and ``H``; nothing defines them yet, and a_cfg.sv compiles
    before it."""
    (root / "a_cfg.sv").write_text(_EX_CFG)
    (root / "sub.sv").write_text("module sub(input logic a);\nendmodule\n")
    (root / "guard.svh").write_text("`ifndef (G || H)\n`define G\n  sub v (.a(a));\n`endif\n")
    (root / "top.sv").write_text(
        'module top(input logic a);\n`include "guard.svh"\n'
        "`ifdef (A && B)\n  sub w (.a(a));\n`else\n  sub u (.a(a));\n`endif\nendmodule\n"
    )


def _ex_define(*names: str) -> Callable[[Path], None]:
    def edit(p: Path) -> None:
        (p / "a_cfg.sv").write_text("".join(f"`define {name}\n" for name in names) + _EX_CFG)

    return edit


def _ex_or(p: Path) -> None:
    _replace(p, "top.sv", "A && B", "A || B")
    _update(p)
    _ex_define("A")(p)


def _ex_unreadable(p: Path) -> None:
    _replace(p, "top.sv", "(A && B)", "(A && )")


_EX_V, _EX_W = ("v", False), ("w", False)
_EX_OPEN = [("u", False), ("w", True)]


@pytest.mark.parametrize(
    ("before", "edit", "instances", "reason"),
    [
        # The second name starts and stops being defined, with the first one
        # defined (it decides the branch) and not (`A && B` is false anyway).
        (_ex_define("A"), _ex_define("A", "B"), [_EX_V, _EX_W], "`B now defined"),
        (_ex_define("A", "B"), _ex_define("A"), [*_EX_OPEN, _EX_V], "`B no longer defined"),
        (None, _ex_define("B"), [*_EX_OPEN, _EX_V], "`B now defined"),
        (_ex_define("B"), _ex_define(), [*_EX_OPEN, _EX_V], "`B no longer defined"),
        # `A || B` is true already.
        (_ex_or, _ex_define("A", "B"), [_EX_V, _EX_W], "`B now defined"),
        # The second name of the include guard.
        (None, _ex_define("H"), _EX_OPEN, "`H now defined"),
        (_ex_define("H"), _ex_define(), [*_EX_OPEN, _EX_V], "`H no longer defined"),
        # Not readable: counts as false.
        (None, _ex_unreadable, [*_EX_OPEN, _EX_V], "changed"),
    ],
    ids=[
        "define-second",
        "undefine-second",
        "define-second-skipped",
        "undefine-second-skipped",
        "define-second-settled",
        "define-guard-name",
        "undefine-guard-name",
        "unreadable",
    ],
)
def test_incremental_matches_full_expression_conditionals(
    tmp_path: Path,
    before: Callable[[Path], None] | None,
    edit: Callable[[Path], None],
    instances: list[tuple[str, bool]],
    reason: str,
) -> None:
    """#453: update == build when any name of an expression is set or unset in
    an earlier file, also one the others decide without."""
    _ex_project(tmp_path)
    if before is not None:
        before(tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    report = _update_report(tmp_path)
    assert report.full_rebuild_reason is None
    cfg = {} if reason == "changed" else {"a_cfg.sv": "changed"}
    assert report.reparsed == {**cfg, "top.sv": reason}
    _assert_incremental_matches_full(tmp_path, reason)
    assert _inline_instances(tmp_path) == sorted(instances)


# -- #408: both-branches text that does not parse falls back to select mode ------

_FB_BODY = "  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));\nendmodule\n"
_FB_STUB = "`ifdef TB_STUB\n  assign q = d;\nendmodule\n`else\n" + _FB_BODY + "`endif\n"
_FB_HEADER_STUB = '`ifdef TB_STUB\n`include "z_stub.svh"\n`else\n' + _FB_BODY + "`endif\n"


def _fb_add_stub(p: Path) -> None:
    _replace(p, "top.sv", _FB_BODY, _FB_STUB)


def _fb_remove_stub(p: Path) -> None:
    _fb_add_stub(p)
    _update(p)
    _replace(p, "top.sv", _FB_STUB, _FB_BODY)


def _fb_stub_in_header(p: Path) -> None:
    # The stub's endmodule lives in a header the skipped branch includes
    # (named to sort after top.sv, so it is spliced, not parsed on its own).
    (p / "z_stub.svh").write_text("  assign q = d;\nendmodule\n")
    _replace(p, "top.sv", _FB_BODY, _FB_HEADER_STUB)


def _fb_header_stops_closing(p: Path) -> None:
    # Only the header changes; its INCLUDES edge (kept from the both-branches
    # record) makes top.sv dirty, and the fallback is no longer needed.
    _fb_stub_in_header(p)
    _update(p)
    (p / "z_stub.svh").write_text("  assign q = d;\n")


def _fb_other_file(p: Path) -> None:
    # A clean fallback unit is replayed from its stored record.
    _fb_add_stub(p)
    _update(p)
    _replace(p, "leaf.sv", "q <= a_q;", "q <= ~a_q;")


def _fb_view(root: Path) -> tuple[list[str], list[str]]:
    graph = _graph(root)
    instances = sorted(
        d["qualified_name"] for _, d in graph.nodes(data=True) if d["kind"].name == "INSTANCE"
    )
    _g, files, _m = SqliteStore(default_db_path(root)).load()
    warnings = sorted(w for f in files for w in f.warnings)
    return instances, warnings


@pytest.mark.parametrize(
    ("edit", "warned"),
    [
        (_fb_add_stub, 2),
        (_fb_remove_stub, 0),
        (_fb_stub_in_header, 2),
        (_fb_header_stops_closing, 0),
        (_fb_other_file, 2),
    ],
    ids=["add-stub", "remove-stub", "stub-in-header", "header-stops-closing", "other-file"],
)
def test_incremental_matches_full_select_fallback(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], warned: int
) -> None:
    """#408: update == build (graph, file warnings, clock summary) when a
    stub branch that breaks the both-branches text comes, goes, or moves to
    a header, and when another file changes beside a fallback unit."""
    shutil.copy(fixtures_dir / "preproc_fallback" / "leaf.sv", tmp_path / "leaf.sv")
    (tmp_path / "top.sv").write_text(
        "module top(input logic ca, cb, d, output logic q);\n" + _FB_BODY
    )
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = (_signature(_graph(tmp_path)), _fb_view(tmp_path), _clock_summary(tmp_path))
    report = run_build(tmp_path)
    assert incremental == (
        _signature(_graph(tmp_path)),
        _fb_view(tmp_path),
        _clock_summary(tmp_path),
    )
    assert report.parse_error_count == 0
    instances, warnings = _fb_view(tmp_path)
    assert instances == ["top.u"]
    assert len(warnings) == warned


def _fb_fix_error(p: Path) -> None:
    # The only real error goes: the file falls back cleanly.
    _replace(p, "top.sv", "  assign = ;\n", "  wire w = a;\n")


def _fb_other_error(p: Path) -> None:
    # A macro only the skipped branch defines: a new error in the selected
    # branches, and as many as before, so the both-branches text stays.
    _replace(p, "top.sv", "  assign q = d;\n", "`define AND &\n")
    _replace(p, "top.sv", "  assign = ;\n", "  wire w = a `AND a;\n  assign = ;\n")


def _fb_no_stub(p: Path) -> None:
    # No conditional left: no fallback to try, the real error stays.
    _replace(p, "top.sv", _FB_STUB, _FB_BODY)


def _fb_leaf_only(p: Path) -> None:
    # The clean unit's errors and warnings are carried forward.
    _replace(p, "leaf.sv", "q <= a_q;", "q <= ~a_q;")


@pytest.mark.parametrize(
    ("edit", "errors", "instances", "warned"),
    [
        (_fb_fix_error, 0, ["top.u"], ["; pass the compile's defines"]),
        (_fb_other_error, 2, [], ["parse no better (2 error(s) there)"]),
        (_fb_no_stub, 1, ["top.u"], []),
        (_fb_leaf_only, 1, ["top.u"], ["; 1 error(s) remain: top.sv:13: "]),
    ],
    ids=["fix-error", "other-error", "no-stub", "other-file"],
)
def test_incremental_matches_full_partial_fallback(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    errors: int,
    instances: list[str],
    warned: list[str],
) -> None:
    """#441: update == build (graph, file warnings and errors, clock summary)
    when a file that fell back with a real error left is edited."""
    shutil.copy(fixtures_dir / "preproc_fallback" / "leaf.sv", tmp_path / "leaf.sv")
    shutil.copy(fixtures_dir / "preproc_fallback" / "broken.sv", tmp_path / "top.sv")

    def view() -> tuple[object, ...]:
        _g, files, _m = SqliteStore(default_db_path(tmp_path)).load()
        found = sorted((f.path, f.parse_error_count, f.parse_errors) for f in files)
        return _signature(_graph(tmp_path)), _fb_view(tmp_path), found, _clock_summary(tmp_path)

    assert run_build(tmp_path).parse_error_count == 1
    assert _fb_view(tmp_path)[0] == ["top.u"]
    edit(tmp_path)
    _update(tmp_path)
    incremental = view()
    report = run_build(tmp_path)
    assert incremental == view()
    assert report.parse_error_count == errors
    found, warnings = _fb_view(tmp_path)
    assert found == instances
    fallback = [w for w in warnings if w.startswith("top.sv: both-branches text")]
    assert len(fallback) == len(warned)
    assert all(part in w for part, w in zip(warned, fallback, strict=True))


@pytest.mark.parametrize(
    ("before", "after", "instances"),
    [
        ({}, {"TB_STUB": ""}, []),
        ({"TB_STUB": ""}, {}, ["top.u"]),
        ({}, {"OTHER": ""}, ["top.u"]),
    ],
    ids=["none-to-stub", "stub-to-none", "none-to-other"],
)
def test_incremental_matches_full_select_fallback_define_change(
    tmp_path: Path,
    fixtures_dir: Path,
    before: dict[str, str],
    after: dict[str, str],
    instances: list[str],
) -> None:
    """#408: toggling defines on a fallback unit: update == build."""
    shutil.copy(fixtures_dir / "preproc_fallback" / "leaf.sv", tmp_path / "leaf.sv")
    shutil.copy(fixtures_dir / "preproc_fallback" / "stub.sv", tmp_path / "top.sv")
    run_build(tmp_path, options=BuildOptions(defines=before))
    run_update(tmp_path, options=BuildOptions(defines=after, bounded_link=_BOUNDED_LINK))
    incremental = (_signature(_graph(tmp_path)), _fb_view(tmp_path))
    run_build(tmp_path, options=BuildOptions(defines=after))
    assert incremental == (_signature(_graph(tmp_path)), _fb_view(tmp_path))
    assert _fb_view(tmp_path)[0] == instances


# -- #440: only the conditionals that break a file fall back ------------------


def _fc_break_other(p: Path) -> None:
    # The balanced conditional of `other` now closes the module early too.
    _replace(p, "top.sv", "\n`else\n  leaf u_alt", "\nendmodule\n`else\n  leaf u_alt")


def _fc_repair_other(p: Path) -> None:
    _fc_break_other(p)
    _update(p)
    _replace(p, "top.sv", "\nendmodule\n`else\n  leaf u_alt", "\n`else\n  leaf u_alt")


def _fc_repair_first(p: Path) -> None:
    # Nothing breaks the text any more: no fallback, `top.u` as before.
    _replace(p, "top.sv", "  assign q = d;\nendmodule\n`else", "  wire w = d;\n`else")
    _replace(p, "top.sv", ".q(q));\nendmodule\n`endif", ".q(q));\n`endif\nendmodule")


def _fc_edit_alternative(p: Path) -> None:
    # The branch that the file-wide fallback dropped.
    _replace(p, "top.sv", "fast_leaf u_alt", "leaf u_new")


def _fc_other_file(p: Path) -> None:
    _replace(p, "fast_leaf.sv", "q <= d;", "q <= ~d;")


@pytest.mark.parametrize(
    ("edit", "instances", "named"),
    [
        (
            _fc_break_other,
            ["other.u_alt", "top.u"],
            "(`ifdef TB_STUB at top.sv:4, `ifdef FAST at top.sv:13); ",
        ),
        (
            _fc_repair_other,
            ["other.u_alt", "other.u_alt", "top.u"],
            "(`ifdef TB_STUB at top.sv:4); ",
        ),
        (_fc_repair_first, ["other.u_alt", "other.u_alt", "top.u"], None),
        (
            _fc_edit_alternative,
            ["other.u_alt", "other.u_new", "top.u"],
            "(`ifdef TB_STUB at top.sv:4); ",
        ),
        (
            _fc_other_file,
            ["other.u_alt", "other.u_alt", "top.u"],
            "(`ifdef TB_STUB at top.sv:4); ",
        ),
    ],
    ids=["break-other", "repair-other", "repair-first", "edit-alternative", "other-file"],
)
def test_incremental_matches_full_fallback_conditionals(
    tmp_path: Path,
    fixtures_dir: Path,
    edit: Callable[[Path], None],
    instances: list[str],
    named: str | None,
) -> None:
    """#440: update == build (graph, file warnings, clock summary) when one of
    two conditionals of a file breaks the text, or stops doing so."""
    for source, name in (
        ("leaf.sv", "leaf.sv"),
        ("fast_leaf.sv", "fast_leaf.sv"),
        ("two_conditionals.sv", "top.sv"),
    ):
        shutil.copy(fixtures_dir / "preproc_fallback" / source, tmp_path / name)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = (_signature(_graph(tmp_path)), _fb_view(tmp_path), _clock_summary(tmp_path))
    report = run_build(tmp_path)
    found = _fb_view(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), found, _clock_summary(tmp_path))
    assert report.parse_error_count == 0
    assert found[0] == instances
    fallback = [w for w in found[1] if "both-branches text does not parse" in w]
    assert len(fallback) == (named is not None)
    assert named is None or named in fallback[0]


@pytest.mark.parametrize("kind", ["fast_leaf", "`undef"])
def test_incremental_matches_full_macro_only_the_fallback_reads(
    tmp_path: Path, fixtures_dir: Path, kind: str
) -> None:
    """#440: the skipped branch sets KIND, and the use behind it reads the one
    an earlier file defines, in the text the file falls back to and, since #511,
    in the both-branches text. Before, an edit of that one did not re-parse the
    file."""
    for name in ("leaf.sv", "fast_leaf.sv"):
        shutil.copy(fixtures_dir / "preproc_fallback" / name, tmp_path / name)
    (tmp_path / "a.sv").write_text("`define KIND leaf\n")
    (tmp_path / "top.sv").write_text(
        "module top;\n`ifdef TB_STUB\n`define KIND leaf\nendmodule\n`else\n"
        "  leaf u ();\nendmodule\n`endif\nmodule other;\n  `KIND v ();\nendmodule\n"
    )
    run_build(tmp_path)
    _replace(
        tmp_path, "a.sv", "`define KIND leaf", "" if kind == "`undef" else f"`define KIND {kind}"
    )
    report = run_update(tmp_path, options=BuildOptions(bounded_link=_BOUNDED_LINK))
    assert report.reparsed == {"a.sv": "changed", "top.sv": "uses `KIND"}
    incremental = (_signature(_graph(tmp_path)), _fb_view(tmp_path))
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _fb_view(tmp_path))


# -- #442: a branch that closes its module through a macro ---------------------


@pytest.mark.parametrize("empties", [True, False], ids=["to-empty", "to-endmodule"])
@pytest.mark.parametrize("where", ["top.sv", "macros.svh", "a.sv"])
def test_incremental_matches_full_structural_macro(
    tmp_path: Path, fixtures_dir: Path, where: str, empties: bool
) -> None:
    """update == build (graph, file warnings, clock summary) when the macro at
    the end of a skipped branch stops standing for ``endmodule``, or starts to:
    one of the file itself, of a header, or of an earlier file."""
    shutil.copy(fixtures_dir / "preproc_fallback" / "leaf.sv", tmp_path / "leaf.sv")
    closes, empty = "`define END_STUB endmodule\n", "`define END_STUB\n"
    head = {"top.sv": closes, "macros.svh": '`include "macros.svh"\n'}.get(where, "")
    stub = (fixtures_dir / "preproc_structural_macro" / "stub.sv").read_text()
    (tmp_path / "top.sv").write_text(stub.replace(closes, head))
    if where != "top.sv":
        (tmp_path / where).write_text(closes)
    before, after = (closes, empty) if empties else (empty, closes)
    if not empties:
        _replace(tmp_path, where, closes, empty)
    run_build(tmp_path)
    assert len(_fb_view(tmp_path)[1]) == (2 if empties else 0)
    _replace(tmp_path, where, before, after)
    _update(tmp_path)
    incremental = (_signature(_graph(tmp_path)), _fb_view(tmp_path), _clock_summary(tmp_path))
    report = run_build(tmp_path)
    instances, warnings = _fb_view(tmp_path)
    assert incremental == (
        _signature(_graph(tmp_path)),
        (instances, warnings),
        _clock_summary(tmp_path),
    )
    assert report.parse_error_count == 0
    assert instances == ["top.u"]
    assert len([w for w in warnings if "closes a design unit" in w]) == (not empties)
    assert len(warnings) == (0 if empties else 2)


# -- #447: a non-ANSI `output reg` port ---------------------------------------

_NA = "nonansi_ports"


def _na_to_typed(p: Path) -> None:
    # The control spelling becomes the variable-typed declaration.
    _replace(p, "child.v", "  output q;\n  reg q;\n", "  output reg q;\n")


def _na_to_control(p: Path) -> None:
    _replace(p, "child.v", "  output reg q;\n", "  output q;\n  reg q;\n")


def _na_same_clock(p: Path) -> None:
    # x is now read on clk_a: no crossing, the instance still drives x.
    _replace(p, "top.v", "always @(posedge clk_b)", "always @(posedge clk_a)")


def _na_view(root: Path) -> tuple[str | None, list[str]]:
    """q's direction and the DRIVES sources of top.x."""
    graph = _graph(root)
    direction = graph.nodes["child.v::port:child.q"]["attrs"].get("direction")
    (x,) = (n for n, a in graph.nodes(data=True) if a.get("qualified_name") == "top.x")
    return direction, [
        graph.nodes[s]["qualified_name"]
        for s, _d, data in graph.in_edges(x, data=True)
        if data["kind"] is EdgeKind.DRIVES
    ]


@pytest.mark.parametrize(
    ("control", "edit", "listed"),
    [
        (True, _na_to_typed, [("q", "clk_b")]),
        (False, _na_to_control, [("q", "clk_b")]),
        (False, _na_same_clock, []),
    ],
    ids=["control-to-typed", "typed-to-control", "same-clock"],
)
def test_incremental_matches_full_nonansi_output_reg(
    tmp_path: Path,
    fixtures_dir: Path,
    control: bool,
    edit: Callable[[Path], None],
    listed: list[tuple[str, str]],
) -> None:
    """#447: update == build (graph, port direction and instance dataflow,
    clock summary) when child.v's ``output q; reg q;`` becomes ``output reg
    q;`` (and back): the DRIVES edge into top.x, in another file, follows."""
    for f in (fixtures_dir / _NA / "hier").iterdir():
        shutil.copy(f, tmp_path / f.name)
    if control:
        _na_to_control(tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = (_signature(_graph(tmp_path)), _na_view(tmp_path), _clock_summary(tmp_path))
    run_build(tmp_path)
    assert incremental == (
        _signature(_graph(tmp_path)),
        _na_view(tmp_path),
        _clock_summary(tmp_path),
    )
    assert _na_view(tmp_path) == ("output", ["top.u_child"])
    payload = json.loads(incremental[2] or "{}")
    assert [(s["signal_name"], s["reader_domain"]) for s in payload["cdc_suspects"]] == listed


# -- #436: VHDL extended identifiers are case-sensitive ------------------------


def _ext_signals(root: Path) -> list[str]:
    return sorted(
        d["qualified_name"]
        for _n, d in _graph(root).nodes(data=True)
        if d["kind"] is NodeKind.SIGNAL
    )


@pytest.mark.parametrize(
    ("design", "edit", "signals", "waived"),
    [
        # The SDC file names U_X/\N_Ext\ and U_X/\n*: another line waives it.
        ("ext", ("\\N_Ext\\", "\\n_ext\\"), ["rtl.\\n_ext\\", "rtl.plain"], ["\\n_ext\\"]),
        ("ext", ("\\N_Ext\\", "n_ext"), ["rtl.n_ext", "rtl.plain"], []),
        # The two signals of one architecture trade places.
        ("two", ("\\N\\", "\\m\\"), ["rtl.\\m\\", "rtl.\\n\\"], []),
        ("two", None, ["rtl.\\N\\", "rtl.\\n\\"], ["\\n\\"]),
    ],
    ids=["other-case", "to-basic", "rename", "swap"],
)
def test_incremental_matches_full_extended_identifiers(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    edit: tuple[str, str] | None,
    signals: list[str],
    waived: list[str],
) -> None:
    """#436: update == build (graph and clock summary, NetworkX == SQL) when a
    signal's extended identifier changes case only."""
    src = fixtures_dir / "sdc_vhdl_extended"
    for name in (f"{design}.vhd", f"{design}.sdc"):
        shutil.copy(src / name, tmp_path / name)
    run_build(tmp_path)
    before = _ext_signals(tmp_path)
    vhd = tmp_path / f"{design}.vhd"
    text = vhd.read_text()
    if edit is None:
        new = text.replace("\\N\\", "\\@\\").replace("\\n\\", "\\N\\").replace("\\@\\", "\\n\\")
    else:
        new = text.replace(*edit)
    assert new != text
    for content, expected in ((new, signals), (text, before)):
        vhd.write_text(content)
        _update(tmp_path)
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        if content is new:
            payload = json.loads(incremental[1] or "{}")
            assert [s["signal_name"] for s in payload.get("cdc_suppressed", ())] == waived
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        assert _ext_signals(tmp_path) == expected


def test_incremental_matches_full_extended_unit_and_port(tmp_path: Path) -> None:
    r"""#436: an entity renamed from ``\Leaf\`` to ``\leaf\``, and its port
    ``\P\`` to ``\p\``, in another file than the instance."""
    leaf = "entity \\Leaf\\ is port (\\P\\ : in bit); end entity;\n"
    (tmp_path / "leaf.vhd").write_text(leaf)
    (tmp_path / "top.vhd").write_text(
        "entity top is port (s : in bit); end entity;\narchitecture a of top is begin\n"
        "  u : entity work.\\Leaf\\ port map (\\P\\ => s);\nend architecture;\n"
    )
    run_build(tmp_path)

    def bound() -> list[str]:
        graph = _graph(tmp_path)
        return sorted(
            {
                v
                for _u, v, d in graph.edges(data=True)
                if d["kind"] in (EdgeKind.INSTANTIATES, EdgeKind.CONNECTS)
            }
        )

    full = ["leaf.vhd::entity:\\Leaf\\", "leaf.vhd::port:\\Leaf\\.\\P\\"]
    assert bound() == full
    for text, expected in (
        (leaf.replace("\\P\\", "\\p\\"), full[:1]),
        (leaf.replace("\\Leaf\\", "\\leaf\\"), []),
        (leaf, full),
    ):
        (tmp_path / "leaf.vhd").write_text(text)
        _update(tmp_path)
        incremental = _signature(_graph(tmp_path))
        assert [v for v in bound() if v in full] == expected
        run_build(tmp_path)
        assert incremental == _signature(_graph(tmp_path))


# -- #450: a port's redeclaration is part of the port -------------------------


def _rd_drop(p: Path) -> None:
    _replace(p, "m.v", "  output [7:0] q;\n  reg [7:0] q;\n", "  output q;\n")


def _rd_add(p: Path) -> None:
    _replace(p, "m.v", "  output q;\n", "  output [7:0] q;\n  reg [7:0] q;\n")


def _rd_typed(p: Path) -> None:
    _replace(p, "m.v", "  output [7:0] q;\n  reg [7:0] q;\n", "  output reg [7:0] q;\n")


def _rd_add_back(p: Path) -> None:
    _replace(p, "m.v", "  output reg [7:0] q;\n", "  output [7:0] q;\n  reg [7:0] q;\n")


def _rd_reverse(p: Path) -> None:
    _replace(p, "m.v", "  output [7:0] q;\n  reg [7:0] q;\n", "  reg [7:0] q;\n  output [7:0] q;\n")


def _rd_view(root: Path) -> tuple[list[tuple], list[tuple]]:
    """The nodes named q with their type, and the SDC objects' nodes."""
    graph = _graph(root)
    nodes = [
        (n, d["attrs"].get("type_text")) for n, d in graph.nodes(data=True) if d["name"] == "q"
    ]
    bound = [
        (dst, d["confidence"])
        for _s, dst, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONSTRAINS and graph.nodes[dst]["name"] == "q"
    ]
    return sorted(nodes), sorted(bound)


_RD_PORT = "m.v::port:m.q"
_RD_WIDE = ([(_RD_PORT, "reg [7:0]")], [(_RD_PORT, 1.0)])


@pytest.mark.parametrize(
    ("start", "edit", "view", "kind"),
    [
        (None, _rd_drop, ([(_RD_PORT, None)], [(_RD_PORT, 1.0)]), "n_flop"),
        (_rd_drop, _rd_add, _RD_WIDE, "multi_bit_n_flop"),
        (None, _rd_typed, _RD_WIDE, "multi_bit_n_flop"),
        (_rd_typed, _rd_add_back, _RD_WIDE, "multi_bit_n_flop"),
        (None, _rd_reverse, _RD_WIDE, "multi_bit_n_flop"),
    ],
    ids=["remove", "add", "to-typed", "from-typed", "reverse"],
)
def test_incremental_matches_full_nonansi_redeclaration(
    tmp_path: Path,
    fixtures_dir: Path,
    start: Callable[[Path], None] | None,
    edit: Callable[[Path], None],
    view: tuple[list[tuple], list[tuple]],
    kind: str,
) -> None:
    """#450: update == build (graph, clock summary) when a port gains, loses
    or moves its redeclaration, and with it the width that decides whether a
    2-flop synchronizes the crossing; the clean SDC file's get_nets follows."""
    for f in (fixtures_dir / "nonansi_redecl" / "multibit").iterdir():
        shutil.copy(f, tmp_path / f.name)
    # A hold-only false path waives nothing (#280): the crossing stays listed.
    with (tmp_path / "c.sdc").open("a") as sdc:
        sdc.write("set_false_path -hold -through [get_nets q]\n")
    if start is not None:
        start(tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    _update(tmp_path)
    incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    assert _rd_view(tmp_path) == view
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    (entry,) = json.loads(incremental[1] or "{}")["cdc_suspects"]
    assert entry["synchronizer"]["kind"] == kind


# -- #444: a non-ANSI port follows the branch a define-less compile selects ---

_PB_LIST = "module sync(\n`{0} FPGA\n"
_PB_BODY = "en;\n`{0} FPGA\n"


def _pb_swap_list(p: Path) -> None:
    _replace(p, "sync.v", _PB_LIST.format("ifdef"), _PB_LIST.format("ifndef"))


def _pb_swap_list_back(p: Path) -> None:
    _replace(p, "sync.v", _PB_LIST.format("ifndef"), _PB_LIST.format("ifdef"))


def _pb_swap_body(p: Path) -> None:
    _replace(p, "sync.v", _PB_BODY.format("ifndef"), _PB_BODY.format("ifdef"))


def _pb_swap_body_back(p: Path) -> None:
    _replace(p, "sync.v", _PB_BODY.format("ifdef"), _PB_BODY.format("ifndef"))


def _pb_view(root: Path) -> tuple[list[str], str, list[str]]:
    """sync's ports by index, q's direction, and the edges between top.x and
    the instance (in another, clean, file)."""
    graph = _graph(root)
    ports = {
        d["attrs"]["index"]: d
        for _, d in graph.nodes(data=True)
        if d["kind"].value == "port" and d["file"] == "sync.v"
    }
    names = [ports[i]["name"] for i in range(5)]
    (q,) = (d for d in ports.values() if d["name"] == "q")
    x = "top.v::signal:top.x"
    kinds = [
        d["kind"].value for u, v, d in graph.edges(data=True) if x in (u, v) and "u_sync" in u + v
    ]
    return names, q["attrs"]["direction"], kinds


_PB_OTHER = ["clk_b", "clk_a", "q", "d", "en"]
_PB_SELECTED = ["clk_a", "clk_b", "d", "q", "en"]


@pytest.mark.parametrize(
    ("start", "edit", "view"),
    [
        (None, _pb_swap_list, (_PB_OTHER, "output", ["reads"])),
        (_pb_swap_list, _pb_swap_list_back, (_PB_SELECTED, "output", ["drives"])),
        (None, _pb_swap_body, (_PB_SELECTED, "input", ["reads"])),
        (_pb_swap_body, _pb_swap_body_back, (_PB_SELECTED, "output", ["drives"])),
    ],
    ids=["swap-list", "swap-list-back", "swap-body", "swap-body-back"],
)
def test_incremental_matches_full_nonansi_port_branches(
    tmp_path: Path,
    fixtures_dir: Path,
    start: Callable[[Path], None] | None,
    edit: Callable[[Path], None],
    view: tuple[list[str], str, list[str]],
) -> None:
    """#444: update == build (graph, clock summary) when the branches of a
    port list, or of a port's body declaration, trade places: the positional
    connections of the clean top.v follow the selected one."""
    for f in (fixtures_dir / "nonansi_branches" / "order").iterdir():
        shutil.copy(f, tmp_path / f.name)
    if start is not None:
        start(tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    assert _update_report(tmp_path).full_rebuild_reason is None
    incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    assert _pb_view(tmp_path) == view
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #487: positional bindings depend on the branches of the child's lists ------


def _pp_plain(p: Path) -> None:
    """Every compile has scan_en and EXTRA."""
    _replace(
        p, "cap.sv", "`ifdef SCAN\n  input logic scan_en,\n`endif\n", "  input logic scan_en,\n"
    )
    _replace(
        p,
        "leaf.sv",
        "`ifdef BIG\n  parameter int EXTRA = 1,\n`endif\n",
        "  parameter int EXTRA = 1,\n",
    )


def _pp_conditional(p: Path) -> None:
    _replace(
        p, "cap.sv", "  input logic scan_en,\n", "`ifdef SCAN\n  input logic scan_en,\n`endif\n"
    )
    _replace(
        p,
        "leaf.sv",
        "  parameter int EXTRA = 1,\n",
        "`ifdef BIG\n  parameter int EXTRA = 1,\n`endif\n",
    )


def _pp_drop(p: Path) -> None:
    _replace(p, "cap.sv", "`ifdef SCAN\n  input logic scan_en,\n`endif\n", "")
    _replace(p, "leaf.sv", "`ifdef BIG\n  parameter int EXTRA = 1,\n`endif\n", "")


def _pp_connection(p: Path) -> None:
    _replace(p, "top.sv", "u_cap(clk_b,", "u_cap(\n`ifdef SIM\n clk_a,\n`else\n clk_b,\n`endif\n")
    _replace(p, "leaf_top.sv", "#(8)", "#(\n`ifdef SIM\n 4,\n`endif\n 8)")


def _pp_view(root: Path) -> tuple[list[tuple[str, str, float]], int, str | None]:
    """What u_cap and u_leaf (in clean files) bind, the number of crossings,
    and the select mark of u_leaf's sliced actual (#369: W is 8)."""
    graph = _graph(root)
    bound = sorted(
        (
            graph.nodes[v]["name"],
            d["attrs"].get("expr_text", d["attrs"].get("value_text")),
            d["confidence"],
        )
        for u, v, d in graph.edges(data=True)
        if d["kind"] in (EdgeKind.CONNECTS, EdgeKind.PARAMETERIZES) and v.split(":")[-1] != "leaf.a"
    )
    (select,) = (
        d["attrs"].get("select")
        for u, _, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.READS and graph.nodes[u]["name"] == "u_leaf"
    )
    return bound, len(json.loads(_clock_summary(root))["cdc_suspects"]), select


_PP_RIGHT = [("W", "8", 0.8), ("clk", "clk_b", 0.8), ("d", "a_q", 0.8), ("q", "q", 0.8)]
_PP_SHIFTED = [("EXTRA", "8", 0.8), ("clk", "a_q", 0.8), ("d", "q", 0.8), ("scan_en", "clk_b", 0.8)]
# `clk_a` stands in the place of `clk_b`, whatever ports SCAN adds (#579).
_PP_ALTERNATIVE = [("EXTRA", "4", 0.6), ("clk", "clk_a", 0.6)]


@pytest.mark.parametrize(
    ("start", "edit", "view"),
    [
        (None, _pp_plain, (_PP_SHIFTED, 0, None)),
        (_pp_plain, _pp_conditional, (_PP_RIGHT, 1, "static")),
        (None, _pp_drop, (_PP_RIGHT, 1, "static")),
        (None, _pp_connection, (sorted(_PP_RIGHT + _PP_ALTERNATIVE), 1, "static")),
    ],
    ids=["child-loses", "child-gains", "child-drops-port", "connection-gains"],
)
def test_incremental_matches_full_positional_bindings(
    tmp_path: Path,
    fixtures_dir: Path,
    start: Callable[[Path], None] | None,
    edit: Callable[[Path], None],
    view: tuple[list[tuple[str, str, float]], int, str | None],
) -> None:
    """#487: update == build (graph, clock summary) when a port or parameter
    of the child, or a connection, gains or loses its `ifdef: the clean caller
    is linked again."""
    for f in (fixtures_dir / "positional_ports" / "hier").iterdir():
        shutil.copy(f, tmp_path / f.name)
    if start is not None:
        start(tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    assert _update_report(tmp_path).full_rebuild_reason is None
    incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    assert _pp_view(tmp_path) == view
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #508: a blank positional connection keeps its place ------------------------


_BLANK, _FULL = "u_cap(, clk_b", "u_cap(1'b1, clk_b"
_NO_EN = ("module cap(input logic en, ", "module cap(")


@pytest.mark.parametrize(
    ("start", "name", "edit", "actuals", "crossings"),
    [
        ((_BLANK, _FULL), "top.sv", (_FULL, _BLANK), ["", "clk_b", "a_q", "q"], 1),
        (None, "top.sv", (_BLANK, _FULL), ["1'b1", "clk_b", "a_q", "q"], 1),
        # Without the blank every connection moves to the port before.
        (None, "top.sv", (_BLANK, "u_cap(clk_b"), ["clk_b", "a_q", "q"], 0),
        ((_BLANK, "u_cap(clk_b"), "top.sv", ("u_cap(clk_b", _BLANK), ["", "clk_b", "a_q", "q"], 1),
        # The blank's port goes: the clean caller's connections move, too.
        (None, "cap.sv", _NO_EN, ["", "clk_b", "a_q", "q"], 0),
    ],
    ids=["gains", "filled", "loses", "inserted", "port-goes"],
)
def test_incremental_matches_full_blank_connections(
    tmp_path: Path,
    fixtures_dir: Path,
    start: tuple[str, str] | None,
    name: str,
    edit: tuple[str, str],
    actuals: list[str],
    crossings: int,
) -> None:
    for f in (fixtures_dir / "blank_connections" / "hier").iterdir():
        shutil.copy(f, tmp_path / f.name)
    if start is not None:
        _replace(tmp_path, "top.sv", *start)
    run_build(tmp_path)
    _replace(tmp_path, name, *edit)
    assert _update_report(tmp_path).full_rebuild_reason is None
    graph = _graph(tmp_path)
    bound = sorted(
        (d["attrs"]["position"], d["attrs"]["expr_text"])
        for _, _, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONNECTS
    )
    assert [actual for _, actual in bound] == actuals
    assert len(json.loads(_clock_summary(tmp_path))["cdc_suspects"]) == crossings
    incremental = (_signature(graph), _clock_summary(tmp_path))
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #509: the unpacked dimensions of a net count for its width ----------------


_UW_ARRAY = "clk, input logic d [7:0], output logic q [7:0]);\n  logic s [7:0];"
_UW_BIT = "clk, input logic d, output logic q);\n  logic s;"
_UW_ONE = "clk, input logic d [0:0], output logic q [0:0]);\n  logic s [0:0];"


@pytest.mark.parametrize(
    ("start", "edit", "kind"),
    [
        (_UW_BIT, _UW_ARRAY, "multi_bit_n_flop"),
        (_UW_ARRAY, _UW_BIT, "n_flop"),
        (_UW_ARRAY, _UW_ONE, "n_flop"),
    ],
    ids=["added", "removed", "one-element"],
)
def test_incremental_matches_full_unpacked_width(
    tmp_path: Path, fixtures_dir: Path, start: str, edit: str, kind: str
) -> None:
    """#509: update == build when the array port of the synchronizer the
    crossing enters gains or loses its dimension; the top is clean."""
    for f in (fixtures_dir / "unpacked_width" / "hier").iterdir():
        shutil.copy(f, tmp_path / f.name)
    if start != _UW_ARRAY:
        _replace(tmp_path, "sync.sv", _UW_ARRAY, start)
    run_build(tmp_path)
    _replace(tmp_path, "sync.sv", start, edit)
    report = _update_report(tmp_path)
    assert (report.full_rebuild_reason, list(report.reparsed)) == (None, ["sync.sv"])
    incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    (crossing,) = json.loads(incremental[1])["cdc_suspects"]
    assert crossing["synchronizer"]["kind"] == kind
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #548: one constant element of a register crosses as one bit ---------------


def _ce_second_added(p: Path) -> None:
    _replace(p, "mid.sv", "pick u_b", "pick #(.K(2)) u_b")


def _ce_second_removed(p: Path) -> None:
    _replace(p, "mid.sv", "pick #(.K(2)) u_b", "pick u_b")


def _ce_default(p: Path) -> None:
    _replace(p, "pick.sv", "K = 1", "K = 3")


def _ce_defparam(p: Path) -> None:
    (p / "other.sv").write_text("module other;\n  defparam top.u_mid.u_a.K = 2;\nendmodule\n")


def _ce_undefparam(p: Path) -> None:
    (p / "other.sv").write_text("module other;\nendmodule\n")


def _ce_whole_reader(p: Path) -> None:
    (p / "other.sv").write_text(
        "module other(input logic clk, input logic [7:0] r, output logic [7:0] o);\n"
        "  always_ff @(posedge clk) o <= r;\nendmodule\n"
    )


def _ce_box(p: Path) -> None:
    _replace(p, "top.sv", "  mid u_mid", "  other u_other (.clk(cb), .r(bus), .o());\n  mid u_mid")


def _ce_other(text: str) -> Callable[[Path], None]:
    """other.sv holds *text*: a file that nothing of the crossing is in."""

    def edit(p: Path) -> None:
        (p / "other.sv").write_text(text)

    return edit


_ce_reference = _ce_other(
    "module other(input logic clk, output logic o);\n"
    "  always_ff @(posedge clk) o <= top.u_launch.a_q[2];\nendmodule\n"
)
#: Of the port the register comes to; no node or edge but the module says so.
_ce_function = _ce_other(
    "module other;\n  function logic f();\n    return top.u_mid.r[2];\n  endfunction\nendmodule\n"
)
_ce_package = _ce_other(
    "package other;\n  function logic f();\n    return top.bus[2];\n  endfunction\nendpackage\n"
)
_ce_emptied = _ce_other("package other;\nendpackage\n")


def _ce_watch(value: str) -> Callable[[Path], None]:
    def edit(p: Path) -> None:
        (p / "watch.vhd").write_text(
            "entity watch is port (o : out bit); end entity;\n"
            f"architecture a of watch is begin\n  o <= {value};\nend architecture;\n"
        )

    return edit


_ce_external = _ce_watch("<<signal .top.BUS : bit_vector(7 downto 0)>>(2)")
_ce_no_external = _ce_watch("'0'")


@pytest.mark.parametrize(
    ("start", "edit", "one_bit"),
    [
        ((), _ce_second_added, False),
        ((_ce_second_added,), _ce_second_removed, True),
        # Both readers then pick bit 3, or u_b alone keeps its override.
        ((), _ce_default, True),
        ((_ce_second_added,), _ce_default, False),
        # In a file of its own: nothing of the crossing is parsed again.
        ((_ce_undefparam,), _ce_defparam, False),
        ((_ce_defparam,), _ce_undefparam, True),
        ((), _ce_defparam, False),
        # A black box's connection, then the module that is behind it.
        ((), _ce_box, False),
        ((_ce_box,), _ce_whole_reader, False),
        ((_ce_whole_reader,), _ce_box, False),
        ((_ce_box, _ce_whole_reader), _ce_undefparam, False),
        # A hierarchical reference in a file of its own.
        ((), _ce_reference, False),
        ((_ce_reference,), _ce_undefparam, True),
        ((_ce_undefparam,), _ce_function, False),
        ((_ce_function,), _ce_undefparam, True),
        ((_ce_emptied,), _ce_package, False),
        ((_ce_package,), _ce_emptied, True),
        ((), _ce_external, False),
        ((_ce_external,), _ce_no_external, True),
    ],
    ids=[
        "second_added",
        "second_removed",
        "default",
        "default_and_override",
        "defparam_added",
        "defparam_removed",
        "defparam_file_added",
        "box_added",
        "box_defined",
        "whole_reader_added",
        "whole_reader_loses_its_ports",
        "reference_added",
        "reference_removed",
        "reference_in_a_function_added",
        "reference_in_a_function_removed",
        "reference_in_a_package_added",
        "reference_in_a_package_removed",
        "external_name_added",
        "external_name_removed",
    ],
)
def test_incremental_matches_full_constant_element(
    tmp_path: Path,
    fixtures_dir: Path,
    start: tuple[Callable[[Path], None], ...],
    edit: Callable[[Path], None],
    one_bit: bool,
) -> None:
    """#548: update == build when an edit elsewhere adds or removes the read of
    a second element, or changes which one is read."""
    for f in (fixtures_dir / "constant_element" / "hier").iterdir():
        shutil.copy(f, tmp_path / f.name)
    for step in start:
        step(tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    assert _update_report(tmp_path).full_rebuild_reason is None
    incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    kinds = {
        (entry["synchronizer"] or {}).get("kind")
        for entry in json.loads(incremental[1] or "")["cdc_suspects"]
    }
    assert ("n_flop" in kinds, "multi_bit_n_flop" in kinds) == (one_bit, not one_bit)
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #514: a signal declared by a type name counts as wide ---------------------


_TW_NAMED, _TW_BIT = "pair_t a_q, s1, s2;", "logic a_q, s1, s2;"


@pytest.mark.parametrize(
    ("start", "edit", "kind"),
    [(_TW_BIT, _TW_NAMED, "multi_bit_n_flop"), (_TW_NAMED, _TW_BIT, "n_flop")],
    ids=["named", "scalar"],
)
def test_incremental_matches_full_typedef_width(
    tmp_path: Path, fixtures_dir: Path, start: str, edit: str, kind: str
) -> None:
    """#514: update == build when a declaration gains or loses its type name,
    and when only the package changes what the name stands for."""
    for name in ("types.sv", "named.sv"):
        shutil.copy(fixtures_dir / "typedef_width" / name, tmp_path / name)
    if start != _TW_NAMED:
        _replace(tmp_path, "named.sv", _TW_NAMED, start)
    run_build(tmp_path)
    _replace(tmp_path, "named.sv", start, edit)
    assert _update_report(tmp_path).full_rebuild_reason is None
    incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    kinds = {
        entry["signal_id"].rpartition(":")[2]: entry["synchronizer"]["kind"]
        for entry in json.loads(incremental[1])["cdc_suspects"]
    }
    assert kinds["packed_struct.a_q"] == kind
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    _replace(tmp_path, "types.sv", "logic valid; logic [2:0] tag;", "logic valid;")
    assert _update_report(tmp_path).full_rebuild_reason is None
    incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #510: arguments of a skipped `ifdef branch --------------------------------


_SA_ARG = "`ifdef DBG\n      input logic dbg,\n`endif\n"


def _sa_drop(p: Path) -> None:
    _replace(p, "pkg.sv", _SA_ARG, "")


def _sa_restore(p: Path) -> None:
    text = (p / "pkg.sv").read_text()
    (p / "pkg.sv").write_text(
        text.replace("      output logic y1,\n", "      output logic y1,\n" + _SA_ARG)
    )


def _sa_always(p: Path) -> None:
    _replace(p, "pkg.sv", _SA_ARG, "      input logic dbg,\n")


def _sa_conditional(p: Path) -> None:
    _replace(p, "pkg.sv", "      input logic dbg,\n", _SA_ARG)


def _sa_other_macro(p: Path) -> None:
    _replace(p, "pkg.sv", "`ifdef DBG", "`ifdef TRACE")


_SA_CALLS = {"pkg_written", "pkg_inherits", "pkg_inherits_named", "pkg_plain"}


@pytest.mark.parametrize(
    ("start", "edit", "listed"),
    [
        (None, _sa_drop, _SA_CALLS),
        (_sa_drop, _sa_restore, _SA_CALLS),
        (None, _sa_other_macro, _SA_CALLS),
        # With dbg in every compile, `written(d, y, a_q)` drives no a_q. By
        # name, q1 is an input as dbg is.
        (None, _sa_always, {"pkg_plain"}),
        (_sa_always, _sa_conditional, _SA_CALLS),
    ],
    ids=["dropped", "added", "other_macro", "in_every_compile", "conditional"],
)
def test_incremental_matches_full_subroutine_args(
    tmp_path: Path,
    fixtures_dir: Path,
    start: Callable[[Path], None] | None,
    edit: Callable[[Path], None],
    listed: set[str],
) -> None:
    """#510: update == build when only the package file changes which of its
    tasks' arguments are of a skipped branch; the calls are in another file."""
    for f in (fixtures_dir / "subroutine_args" / "hier").iterdir():
        shutil.copy(f, tmp_path / f.name)
    if start is not None:
        start(tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    assert _update_report(tmp_path).full_rebuild_reason is None
    incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    crossings = {
        entry["signal_id"].rpartition(":")[2].partition(".")[0]
        for entry in json.loads(incremental[1] or "")["cdc_suspects"]
    }
    assert crossings - {"pkg_sync"} == listed
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


@pytest.mark.parametrize(
    ("old", "new", "listed"),
    [
        ("input logic dbg", "output logic dbg", True),
        ("output logic y1", "input logic y1", False),
    ],
    ids=["skipped_direction", "inherited_direction"],
)
def test_incremental_matches_full_subroutine_direction(
    tmp_path: Path, fixtures_dir: Path, old: str, new: str, listed: bool
) -> None:
    """#510: q1 takes its direction from y1, whatever the skipped dbg has."""
    shutil.copy(fixtures_dir / "subroutine_args" / "hidden.sv", tmp_path / "t.sv")
    run_build(tmp_path)
    _replace(tmp_path, "t.sv", old, new)
    assert _update_report(tmp_path).full_rebuild_reason is None
    incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    crossings = {
        entry["signal_id"].rpartition(":")[2]
        for entry in json.loads(incremental[1] or "")["cdc_suspects"]
    }
    assert ("inherits_named.a_q" in crossings) is listed
    assert "written_ordered.a_q" in crossings
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #435: ids of same-named declarations on one line come from the source -----


def _nc_header_lines(p: Path) -> None:
    f = p / "defs.svh"
    f.write_text("// one\n// two\n" + f.read_text())


def _nc_macro_rows(p: Path) -> None:
    _replace(p, "cdc.svh", "`define LEAF(I) leaf", "`define LEAF(I) \\\n  leaf")


def _nc_macro_longer(p: Path) -> None:
    _replace(p, "cdc.svh", ".ca(ca)", ".ca((ca))")


def _nc_move_line(p: Path) -> None:
    _replace(p, "cdc.sv", "  `LEAF(3)", "\n    `LEAF(3)")


_NC_U = ["top.u", "top.u@10", "top.u@10:126"]
_NC_W = ["top.w", "top.w@11", "top.w@11:21"]


@pytest.mark.parametrize(
    ("edit", "ids"),
    [
        (_nc_header_lines, [*_NC_U, *_NC_W]),
        (_nc_macro_rows, [*_NC_U, *_NC_W]),
        (_nc_macro_longer, [*_NC_U, *_NC_W]),
        (_nc_move_line, [*_NC_U, "top.w", "top.w@12", "top.w@12:23"]),
    ],
    ids=["header-lines", "macro-rows", "macro-longer", "own-line"],
)
def test_incremental_matches_full_source_column_ids(
    tmp_path: Path, fixtures_dir: Path, edit: Callable[[Path], None], ids: list[str]
) -> None:
    """#435: update == build (graph, clock summary) after an edit of an
    included header, which renames no node of the includer; an edit of the
    includer itself moves its ids as a build does."""
    for name in ("cdc.sv", "cdc.svh", "cdc.sdc", "defs.svh"):
        shutil.copy(fixtures_dir / "node_id_column" / name, tmp_path / name)
    source = (tmp_path / "cdc.sv").read_text().split("\n", 2)
    # Same line count: the ids are the fixture's.
    (tmp_path / "cdc.sv").write_text("\n".join(['`include "defs.svh"', *source[1:]]))

    def instances() -> list[str]:
        found = [n for n, d in _graph(tmp_path).nodes(data=True) if d["kind"].value == "instance"]
        return sorted(n.removeprefix("cdc.sv::instance:") for n in found)

    run_build(tmp_path)
    assert instances() == [*_NC_U, *_NC_W]
    edit(tmp_path)
    assert _update_report(tmp_path).full_rebuild_reason is None
    incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    assert instances() == ids
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    assert json.loads(incremental[1] or "{}")["cdc_suspects"]


# -- #489: the same in the other languages ------------------------------------------


@pytest.mark.parametrize(
    ("name", "end"),
    [
        ("processes.vhd", "end process; "),
        ("assigns.vhd", "; "),
        ("overloads.c", "); "),
        ("overloads.cpp", "){} "),
        ("actions.sln", "; } "),
    ],
)
@pytest.mark.parametrize("joined", [False, True], ids=["split", "joined"])
def test_incremental_matches_full_declarations_of_one_line(
    tmp_path: Path, fixtures_dir: Path, name: str, end: str, joined: bool
) -> None:
    """update == build when the line of several same-named declarations is split,
    and when the lines are joined."""
    line = (fixtures_dir / "node_id_column" / name).read_text()
    split = line.replace(end, f"{end.rstrip()}\n")
    assert split.count("\n") >= line.count("\n") + 3
    before, after = (split, line) if joined else (line, split)
    (tmp_path / name).write_text(before)
    run_build(tmp_path)
    (tmp_path / name).write_text(after)
    _update(tmp_path)
    updated = _tables(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #443: in discovery order, a header is parsed in its includer ---------------


def _io_view(root: Path) -> tuple[list[str], list[tuple], str]:
    """Instances, per-file outcome (skipped/errors/warnings), and the stored order."""
    graph, files, meta = SqliteStore(default_db_path(root)).load()
    instances = sorted(
        d["qualified_name"] for _, d in graph.nodes(data=True) if d["kind"].name == "INSTANCE"
    )
    outcome = sorted(
        (f.path, f.skipped_reason, f.parse_error_count, tuple(f.warnings)) for f in files
    )
    return instances, outcome, meta.get("include_order", "")


def _io_write(p: Path, name: str, text: str) -> None:
    (p / name).write_text(text)


_IO_TOP = "module top(input logic ca, cb, d, output logic q);\n{body}endmodule\n"
_IO_GUARDED = (
    "`ifndef {guard}\n`define {guard}\n  leaf {inst} (.ca(ca), .cb(cb), .d(d), .q(q));\n`endif\n"
)


def _io_edit_header(p: Path) -> None:
    _io_write(p, "body.svh", _IO_GUARDED.format(guard="BODY_SVH", inst="u2"))


def _io_drop_include(p: Path) -> None:
    _io_write(p, "guarded.sv", _IO_TOP.format(body=""))


def _io_readd_include(p: Path) -> None:
    _io_write(p, "guarded.sv", _IO_TOP.format(body='`include "body.svh"\n'))


def _io_rename_to_late(p: Path) -> None:
    (p / "body.svh").rename(p / "zbody.svh")
    _io_write(p, "guarded.sv", _IO_TOP.format(body='`include "zbody.svh"\n'))


def _io_rename_to_early(p: Path) -> None:
    (p / "zbody.svh").rename(p / "body.svh")
    _io_write(p, "guarded.sv", _IO_TOP.format(body='`include "body.svh"\n'))


def _io_second_includer(p: Path) -> None:
    _io_write(
        p,
        "other.sv",
        'module other(input logic ca, cb, d, output logic q);\n`include "body.svh"\nendmodule\n',
    )


def _io_header_includes_header(p: Path) -> None:
    _io_write(p, "aa_inner.svh", "  logic inner_w;\n")
    _io_write(
        p,
        "body.svh",
        '`ifndef BODY_SVH\n`define BODY_SVH\n`include "aa_inner.svh"\n'
        "  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));\n`endif\n",
    )


@pytest.mark.parametrize(
    "edits",
    [
        [_io_edit_header],
        [_io_drop_include, _io_readd_include],
        [_io_rename_to_late, _io_rename_to_early],
        [_io_second_includer, _io_edit_header],
        [_io_header_includes_header, _io_edit_header],
    ],
    ids=["edit-header", "drop-then-readd", "rename-across", "second-includer", "nested"],
)
def test_incremental_matches_full_include_order(
    tmp_path: Path, fixtures_dir: Path, edits: list[Callable[[Path], None]]
) -> None:
    """#443: update == build when a header that sorts before its includer is
    edited, loses and regains its include, is renamed across the sort
    boundary (zbody.svh <-> body.svh), gains a second includer, or includes
    a header of its own."""
    for name in ("leaf.sv", "guarded.sv", "body.svh"):
        shutil.copy(fixtures_dir / "include_order" / name, tmp_path / name)
    run_build(tmp_path)
    assert "top.u" in _io_view(tmp_path)[0]
    for step, edit in enumerate(edits):
        edit(tmp_path)
        _update(tmp_path)
        incremental = (_signature(_graph(tmp_path)), _io_view(tmp_path))
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _io_view(tmp_path)), f"step {step}"


def _io_macro_project(p: Path, include: bool) -> None:
    """defs.svh sorts first and is used by name in a_user.sv, which does not
    include it; z_inc.sv, sorting last, includes it or not."""
    _io_write(p, "defs.svh", "`define DW 3\n")
    _io_write(p, "a_user.sv", "module a_user(output logic [`DW-1:0] o);\nendmodule\n")
    _io_write(
        p, "z_inc.sv", ('`include "defs.svh"\n' if include else "") + "module z_inc;\nendmodule\n"
    )


@pytest.mark.parametrize("include_first", [False, True], ids=["add-include", "drop-include"])
def test_incremental_matches_full_when_a_macro_header_moves(
    tmp_path: Path, include_first: bool
) -> None:
    """#443: a header used by name in a file that sorts between it and its
    includer: adding or dropping the include moves it across that file, which
    must then be re-parsed (its `DW changes meaning) for update == build."""
    _io_macro_project(tmp_path, include_first)
    run_build(tmp_path)
    _io_macro_project(tmp_path, not include_first)
    _update(tmp_path)
    incremental = (_signature(_graph(tmp_path)), _io_view(tmp_path))
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _io_view(tmp_path))


# -- #446: nodes a header splices into an includer belong to that includer -----

_HP_INCLUDE = '`include "zbody.svh"\n'
_HP_FILELIST = "leaf.sv\nguarded_late.sv\nother.sv\n"


def _hp_project(
    tmp_path: Path, fixtures_dir: Path, guarded: bool, filelist: bool
) -> tuple[Path, BuildOptions]:
    """The #446 layout: top (guarded_late.sv) and other (other.sv) both
    include zbody.svh, which instantiates leaf; guarded or not."""
    src = fixtures_dir / "header_provenance" / ("guarded" if guarded else "unguarded")
    for name in ("guarded_late.sv", "leaf.sv", "other.sv", "zbody.svh"):
        shutil.copy(src / name, tmp_path / name)
    if not filelist:
        return tmp_path, BuildOptions()
    (tmp_path / "files.f").write_text(_HP_FILELIST)
    return tmp_path, BuildOptions(filelists=[tmp_path / "files.f"])


def _hp_drop(p: Path, name: str) -> None:
    f = p / name
    f.write_text(f.read_text().replace(_HP_INCLUDE, ""))


def _hp_add(p: Path, name: str) -> None:
    f = p / name
    f.write_text(f.read_text().replace("endmodule", _HP_INCLUDE + "endmodule"))


def _hp_instances(root: Path) -> list[str]:
    return sorted(
        d["qualified_name"]
        for _, d in _graph(root).nodes(data=True)
        if d["kind"].name == "INSTANCE"
    )


def _hp_dangling(root: Path) -> list[tuple[str, str, str]]:
    """Edges whose endpoint has no node row (#446's add direction left one)."""
    import sqlite3

    conn = sqlite3.connect(default_db_path(root))
    try:
        return conn.execute(
            "SELECT src, dst, kind FROM edges WHERE src NOT IN (SELECT id FROM nodes) "
            "OR dst NOT IN (SELECT id FROM nodes)"
        ).fetchall()
    finally:
        conn.close()


def _hp_check(root: Path, options: BuildOptions, label: str) -> dict[str, str]:
    """update, then build: same graph, same subsystems, no dangling edge.
    Returns the files the update re-parsed."""
    report = run_update(root, options=dataclasses.replace(options, bounded_link=_BOUNDED_LINK))
    assert report.full_rebuild_reason is None, label
    assert _hp_dangling(root) == [], label
    incremental = (_signature(_graph(root)), _subsystems(root), _hp_instances(root))
    run_build(root, options=options)
    assert incremental == (_signature(_graph(root)), _subsystems(root), _hp_instances(root)), label
    return report.reparsed


# Each case: (guarded, file edited, start without its include, instances after).
_HP_CASES = [
    # Unguarded: both includers splice the body, so each owns its own `u`.
    (False, "guarded_late.sv", False, ["other.u"]),
    (False, "guarded_late.sv", True, ["other.u", "top.u"]),
    # Guarded: only the first includer splices the body (other.sv sorts later).
    (True, "guarded_late.sv", False, ["other.u"]),
    (True, "guarded_late.sv", True, ["top.u"]),
    # Guarded, the second includer: its include stays empty either way.
    (True, "other.sv", False, ["top.u"]),
    (True, "other.sv", True, ["top.u"]),
]


@pytest.mark.parametrize("filelist", [False, True], ids=["discovery", "filelist"])
@pytest.mark.parametrize(
    ("guarded", "edited", "add", "after"),
    _HP_CASES,
    ids=[
        "unguarded-drop",
        "unguarded-add",
        "guarded-drop-first",
        "guarded-add-first",
        "guarded-drop-second",
        "guarded-add-second",
    ],
)
def test_incremental_matches_full_header_provenance(
    tmp_path: Path,
    fixtures_dir: Path,
    guarded: bool,
    edited: str,
    add: bool,
    after: list[str],
    filelist: bool,
) -> None:
    """#446: dropping or adding the `include of an unchanged header in one of
    its includers removes or adds that includer's spliced nodes (owned by the
    unit, though their `file` is the header), and re-parses another includer
    whose include guard it set or stops setting. update == build, both link
    paths, with and without a filelist; no KeyError, no dangling edge."""
    root, options = _hp_project(tmp_path, fixtures_dir, guarded, filelist)
    if add:
        _hp_drop(root, edited)
    run_build(root, options=options)
    (_hp_add if add else _hp_drop)(root, edited)
    _hp_check(root, options, f"{'add' if add else 'drop'} in {edited}")
    assert _hp_instances(root) == after
    # And back again.
    (_hp_drop if add else _hp_add)(root, edited)
    _hp_check(root, options, f"undo in {edited}")


@pytest.mark.parametrize("add", [False, True], ids=["drop", "add"])
def test_incremental_matches_full_header_single_includer(
    tmp_path: Path, fixtures_dir: Path, add: bool
) -> None:
    """#446 control: a header with one includer behaves as before."""
    root, options = _hp_project(tmp_path, fixtures_dir, True, False)
    (root / "other.sv").write_text(
        "module other(input logic a, output logic y);\n  assign y = a;\nendmodule\n"
    )
    if add:
        _hp_drop(root, "guarded_late.sv")
    run_build(root)
    (_hp_add if add else _hp_drop)(root, "guarded_late.sv")
    _hp_check(root, options, "single includer")
    assert _hp_instances(root) == (["top.u"] if add else [])


@pytest.mark.parametrize("guarded", [False, True], ids=["unguarded", "guarded"])
def test_incremental_matches_full_header_edit(
    tmp_path: Path, fixtures_dir: Path, guarded: bool
) -> None:
    """#446 control: editing the shared header re-parses both includers."""
    root, options = _hp_project(tmp_path, fixtures_dir, guarded, False)
    run_build(root)
    f = root / "zbody.svh"
    f.write_text(f.read_text().replace("leaf u ", "leaf u2 "))
    reparsed = _hp_check(root, options, "edit header")
    assert {"guarded_late.sv", "other.sv"} <= set(reparsed)


@pytest.mark.parametrize("filelist", [False, True], ids=["discovery", "filelist"])
@pytest.mark.parametrize("guarded", [False, True], ids=["unguarded", "guarded"])
def test_header_provenance_unrelated_edit_reparses_one_file(
    tmp_path: Path, fixtures_dir: Path, guarded: bool, filelist: bool
) -> None:
    """#446 precision: an edit that keeps the include (and so the guard)
    re-parses only the edited file, not the header's other includers."""
    root, options = _hp_project(tmp_path, fixtures_dir, guarded, filelist)
    run_build(root, options=options)
    f = root / "guarded_late.sv"
    f.write_text(f.read_text() + "// touched\n")
    assert _hp_check(root, options, "touch first includer") == {"guarded_late.sv": "changed"}
    f = root / "leaf.sv"
    f.write_text(f.read_text() + "// touched\n")
    assert _hp_check(root, options, "touch leaf") == {"leaf.sv": "changed"}


@pytest.mark.parametrize("add", [False, True], ids=["drop", "add"])
def test_incremental_matches_full_define_only_header(
    tmp_path: Path, fixtures_dir: Path, add: bool
) -> None:
    """#446: a define-only header a.sv includes sets `USE_LEAF, which b.sv
    (later, no include) tests. Dropping or adding the include re-parses b.sv
    by its recorded macro state: its `leaf u` goes or comes, as in a build."""
    for name in ("a.sv", "b.sv", "defs.svh", "leaf.sv"):
        shutil.copy(fixtures_dir / "header_provenance" / "defines" / name, tmp_path / name)
    if add:
        f = tmp_path / "a.sv"
        f.write_text(f.read_text().replace('`include "defs.svh"\n', ""))
    run_build(tmp_path)
    f = tmp_path / "a.sv"
    if add:
        f.write_text(f.read_text().replace("endmodule", '`include "defs.svh"\nendmodule'))
    else:
        f.write_text(f.read_text().replace('`include "defs.svh"\n', ""))
    reparsed = _hp_check(tmp_path, BuildOptions(), "define-only header")
    assert reparsed["b.sv"] == ("`USE_LEAF now defined" if add else "`USE_LEAF no longer defined")
    # Without defines both `ifdef branches are kept: b.u stays, at the
    # alternative marked conditional when USE_LEAF is not defined.
    (b_u,) = [d for _, d in _graph(tmp_path).nodes(data=True) if d["qualified_name"] == "b.u"]
    assert bool(b_u["attrs"].get("conditional")) is not add


def test_update_that_fails_after_the_write_is_not_up_to_date(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#446: the file hashes commit with the delta, so an update that fails
    after it (the summary refresh crashed on main) must leave the database
    marked unfinished: the next update rebuilds and matches a build, instead
    of reporting it up to date with a dangling edge."""
    import hdl_kgraph.pipeline as pipeline

    root, options = _hp_project(tmp_path, fixtures_dir, False, False)
    run_build(root)
    _hp_drop(root, "guarded_late.sv")

    def boom(store: SqliteStore) -> None:
        raise RuntimeError("summary refresh failed")

    monkeypatch.setattr(pipeline, "_refresh_test_covers_from_db", boom)
    with pytest.raises(RuntimeError, match="summary refresh failed"):
        run_update(root, options=BuildOptions(bounded_link=_BOUNDED_LINK))
    monkeypatch.undo()
    report = run_update(root, options=BuildOptions(bounded_link=_BOUNDED_LINK))
    assert not report.up_to_date
    assert report.full_rebuild_reason == "the previous update did not finish"
    incremental = _signature(_graph(root))
    run_build(root)
    assert incremental == _signature(_graph(root))
    # A finished update clears the mark.
    assert run_update(root, options=BuildOptions(bounded_link=_BOUNDED_LINK)).up_to_date


def test_v10_database_rebuilds_once_on_update(tmp_path: Path, fixtures_dir: Path) -> None:
    """#446: v10 rows carry no unit and no macro state, so a v10 database is
    rebuilt (not migrated) by its first update, then updates incrementally."""
    import sqlite3
    from contextlib import closing

    root, _ = _hp_project(tmp_path, fixtures_dir, True, False)
    run_build(root)
    # Close it: an open handle blocks the rebuild's swap on Windows.
    with closing(sqlite3.connect(default_db_path(root))) as conn, conn:
        conn.execute("UPDATE meta SET value = '10' WHERE key = 'schema_version'")
    _hp_drop(root, "guarded_late.sv")
    report = run_update(root, options=BuildOptions(bounded_link=_BOUNDED_LINK))
    assert report.full_rebuild_reason is not None
    _hp_add(root, "guarded_late.sv")
    assert run_update(root).full_rebuild_reason is None


# -- #424: a path step that names no instance -----------------------------------


def _ni_rename_u2(p: Path) -> None:
    _replace(p, "d.sv", "leaf u2 (", "leaf nosuch (")


def _ni_add_unit(p: Path) -> None:
    # An instance nosuch of another module in a new file: d.sv is clean.
    (p / "other.sv").write_text(
        "module sub(input logic i);\nendmodule\nmodule other(input logic i);\n"
        "  sub nosuch (.i(i));\nendmodule\n"
    )


def _ni_add_s_reg(p: Path) -> None:
    _replace(p, "d.sv", "leaf u (", "leaf s_reg (")


@pytest.mark.parametrize(
    ("design", "obj", "add", "named", "waived"),
    [
        ("two.sv", "-to [get_cells nosuch/q_reg]", _ni_rename_u2, ["leaf.q", "top.q"], True),
        ("two.sv", "-through [get_nets nosuch/a_q]", _ni_rename_u2, ["leaf.a_q"], True),
        ("two.sv", "-through [get_nets nosuch/a_q]", _ni_add_unit, ["leaf.a_q"], False),
        ("two.sv", "-through [get_nets {n*/a_q}]", _ni_rename_u2, ["leaf.a_q"], True),
        ("noshadow.sv", "-to [get_cells g/s_reg/q_reg]", _ni_add_s_reg, ["leaf.q"], True),
    ],
    ids=["register", "net", "other-file", "glob", "scope"],
)
def test_incremental_matches_full_path_no_instance(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    obj: str,
    add: Callable[[Path], None],
    named: list[str],
    waived: bool,
) -> None:
    """#424: update == build (graph and clock summary) when an edit adds the
    instance a clean SDC file's path names, and when it goes again: the path
    binds its net only while each of its steps names something."""
    src = fixtures_dir / "sdc_path_no_instance"
    shutil.copy(src / design, tmp_path / "d.sv")
    text = (src / design).read_text()
    (tmp_path / "c.sdc").write_text((src / "clocks.sdc").read_text() + f"set_false_path {obj}\n")

    def check(targets: list[str], suppressed: bool) -> None:
        graph = _graph(tmp_path)
        bound = sorted(
            dst.rsplit(":", 1)[-1]
            for _s, dst, d in graph.edges(data=True)
            if d["kind"] is EdgeKind.CONSTRAINS and d["attrs"]["line_span"][0] == 3
        )
        assert bound == targets
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        assert bool(payload.get("cdc_suppressed_count")) is suppressed
        assert ("unmatched_names" in payload) is not suppressed

    def update(targets: list[str], suppressed: bool) -> None:
        report = _update_report(tmp_path)
        _assert_took_incremental_link(report)
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        check(targets, suppressed)
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))

    run_build(tmp_path)
    check([], False)
    add(tmp_path)
    update(named, waived)
    (tmp_path / "d.sv").write_text(text)
    (tmp_path / "other.sv").unlink(missing_ok=True)
    update([], False)


def test_incremental_matches_full_clock_on_no_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    """#424: the same for the object of a ``create_clock``: it backs the clock
    ``div`` (0.4 to 1.0) only while its path names instances."""
    design = fixtures_dir / "sdc_clock_promotion" / "pair.sv"
    shutil.copy(design, tmp_path / "d.sv")
    (tmp_path / "c.sdc").write_text(
        (fixtures_dir / "sdc_path_no_instance" / "clocks.sdc").read_text()
        + "create_clock -name z -period 3 [get_nets {nosuch*/div}]\n"
    )

    def confidence() -> float:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        (div,) = [d for d in payload["domains"] if d["clock"] == "div"]
        return float(div["min_confidence"])

    run_build(tmp_path)
    assert confidence() == 0.4
    for old, new, expected in (("u", "nosuch", 1.0), ("nosuch", "u", 0.4)):
        for i in range(2):
            _replace(tmp_path, "d.sv", f"dleaf {old}{i} (", f"dleaf {new}{i} (")
        _assert_took_incremental_link(_update_report(tmp_path))
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        assert confidence() == expected
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #418: a glob step that matches a real instance and reads as flattened names -------


def _edit_glob_leaf_b_n(p: Path) -> None:
    # u_x_y/z holds n too: the flattened u_x_y_z reads two ways.
    _replace(p, "d.sv", "  logic m;\n", "  logic m, n;\n  assign n = m;\n")


def _edit_glob_real_n(p: Path) -> None:
    # The real u_x_y holds n itself: it decides.
    _replace(p, "d.sv", "module mid_b (", "module mid_b (output logic n, ")


def _edit_glob_rename_real(p: Path) -> None:
    # No u_x_* instance is left; the flattened u_x_y_z still matches.
    _replace(p, "d.sv", "mid_b u_x_y ", "mid_b u_w ")


def _edit_glob_drop_flat(p: Path) -> None:
    _replace(p, "d.sv", "leaf_a y_z ", "leaf_b y_z ")


def _edit_glob_parse_vend(p: Path) -> None:
    # The black box gets a definition: its pins are ports of a parsed unit.
    (p / "vend.sv").write_text("module vend (input logic A, output logic Y);\nendmodule\n")


def _edit_glob_real_box(p: Path) -> None:
    # A real u_x_b whose pin A decides, in place of the flattened u_x_bb.
    _replace(p, "d.sv", "  leaf_b u_x_y (", "  vend u_x_b (.A(d0), .Y());\n  leaf_b u_x_y (")


@pytest.mark.parametrize(
    ("design", "obj", "edit", "before", "after"),
    [
        ("leaf", "[get_nets {u_x_*/n}]", _edit_glob_leaf_b_n, ["u_x/y_z"], []),
        ("leaf", "[get_nets {u_x_*/n}]", _edit_glob_real_n, ["u_x/y_z"], ["", ""]),
        ("leaf", "[get_nets {u_x_*/n}]", _edit_glob_rename_real, ["u_x/y_z"], ["u_x/y_z"]),
        ("leaf", "[get_pins {u_x_*/n_reg/Q}]", _edit_glob_drop_flat, ["u_x/y_z"], []),
        ("leaf", "[get_nets {u_x_*/n}]", _edit_unrelated, ["u_x/y_z"], ["u_x/y_z"]),
        ("box", "[get_pins {u_x_*/A}]", _edit_glob_parse_vend, [], ["u_x/bb"]),
        ("box", "[get_pins {u_x_*/A}]", _edit_glob_real_box, [], []),
    ],
    ids=["second-holds", "real-holds", "real-gone", "none-holds", "unrelated", "parse", "real-box"],
)
def test_incremental_matches_full_glob_flattened(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    obj: str,
    edit: Callable[[Path], None],
    before: list[str],
    after: list[str],
) -> None:
    """#418: update == build (nodes, edges, clock_domains) when an HDL edit
    changes which reading of a glob holds the object."""
    topic = "sdc_flattened_leaf" if design == "leaf" else "sdc_glob_flattened"
    text = (fixtures_dir / topic / f"{design}.sv").read_text()
    clocks = (fixtures_dir / topic / "clocks.sdc").read_text()
    (tmp_path / "c.sdc").write_text(f"{clocks}set_false_path -through {obj}\n")

    def vias() -> list[str]:
        graph = _graph(tmp_path)
        return sorted(
            "/".join(graph.nodes[v]["name"] for v in data["attrs"].get("via") or ())
            for _src, _dst, data in graph.edges(data=True)
            if data["kind"] is EdgeKind.CONSTRAINS and data["attrs"]["line_span"][0] == 3
        )

    (tmp_path / "d.sv").write_text(text)
    run_build(tmp_path)
    assert vias() == before
    edit(tmp_path)
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    assert vias() == after
    _assert_incremental_matches_full(tmp_path, edit.__name__)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    assert vias() == after


# -- #415: a register name beside a same-named instance in a generate block --------------

_SHADOW_BLOCK = "  if (1) begin : g\n    leaf s_reg (.ca(ca), .cb(cb), .d(e), .q(q));\n  end\n"
_SHADOW_OWN = "  leaf s_reg (.ca(ca), .cb(cb), .d(e), .q(q));\n"


@pytest.mark.parametrize(
    ("design", "block", "own", "obj", "register", "instance"),
    [
        ("flop.sv", _SHADOW_BLOCK, _SHADOW_OWN, "[get_cells s_reg]", ["top.s"], ["top.s_reg"]),
        ("flop.sv", _SHADOW_BLOCK, _SHADOW_OWN, "[get_pins s_reg/D]", ["top.s"], []),
        (
            "flop.vhd",
            "  g : if true generate\n    s_reg : entity work.leaf"
            " port map (ca => ca, cb => cb, d => e, q => q);\n  end generate;\n",
            "  s_reg : entity work.leaf port map (ca => ca, cb => cb, d => e, q => q);\n",
            "[get_cells s_reg]",
            ["rtl.s"],
            ["rtl.s_reg"],
        ),
        ("scopes.sv", _SHADOW_BLOCK, _SHADOW_OWN, "[get_cells u/s_reg]", ["mid.s"], ["mid.s_reg"]),
        ("scopes.sv", _SHADOW_BLOCK, _SHADOW_OWN, "[get_cells u_s_reg]", ["mid.s"], ["mid.s_reg"]),
    ],
    ids=["cells", "pins", "vhdl", "path", "flattened"],
)
def test_incremental_matches_full_register_shadow(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    block: str,
    own: str,
    obj: str,
    register: list[str],
    instance: list[str],
) -> None:
    """#415: update == build (graph and clock summary) when an HDL edit moves
    ``s_reg`` out of its generate block, where it wins over the register of
    the flop ``s``, and back into it."""
    src = fixtures_dir / "sdc_register_shadow"
    shutil.copy(src / design, tmp_path / design)
    line = f"set_false_path -to {obj}\n"
    (tmp_path / "c.sdc").write_text((src / "clocks.sdc").read_text() + line)

    def check(targets: list[str]) -> None:
        graph = _graph(tmp_path)
        bound = sorted(
            dst.rsplit(":", 1)[-1]
            for _s, dst, d in graph.edges(data=True)
            if d["kind"] is EdgeKind.CONSTRAINS and d["attrs"]["line_span"][0] == 3
        )
        assert bound == targets
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        assert payload.get("cdc_suppressed_count", 0) == len(targets)
        assert ("unmatched_names" in payload) is (not targets)

    run_build(tmp_path)
    check(register)
    text = (src / design).read_text()
    assert block in text
    for edited, targets in ((text.replace(block, own), instance), (text, register)):
        (tmp_path / design).write_text(edited)
        report = _update_report(tmp_path)
        if design.endswith(".sv"):  # VHDL is linked in full
            _assert_took_incremental_link(report)
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        check(targets)
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #412: a Quartus register path of one instance step ----------------------------------

_ONE_LEVEL_P1 = "  cleaf p1 (.ca(ca), .cb(cb), .d(d[0]), .s(s[0]), .q(q[0]));\n"


@pytest.mark.parametrize(
    "line",
    [
        "set_false_path -from [get_cells {p1:a_q_reg}]",
        "set_false_path -to [get_pins {p1:q_reg:D}]",
        "set_case_analysis 0 [get_pins {p1:sel_reg/Q}]",
    ],
)
@pytest.mark.parametrize(
    "edited",
    [
        _ONE_LEVEL_P1.replace(" p1 ", " p3 "),
        "  if (1) begin : g\n" + _ONE_LEVEL_P1 + "  end\n",
    ],
    ids=["renamed", "in-a-generate-block"],
)
def test_incremental_matches_full_quartus_one_level(
    tmp_path: Path, fixtures_dir: Path, line: str, edited: str
) -> None:
    """#412: update == build when an HDL edit takes away the instance ``p1``
    that the one-step path ``p1:a_q_reg`` names (the object then matches no
    net), and gives it back."""
    text = (fixtures_dir / "sdc_register_output_pins" / "case.sv").read_text()
    assert _ONE_LEVEL_P1 in text
    (tmp_path / "case.sv").write_text(text)
    clocks = (fixtures_dir / "sdc_quartus_one_level" / "case.sdc").read_text().split("set_")[0]
    (tmp_path / "c.sdc").write_text(clocks + line + "\n")

    def check(named: bool) -> None:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        assert ("unmatched_names" not in payload) is named
        copies = [c for e in payload["cdc_suspects"] for c in e.get("instances", ())]
        assert (copies == ["top.p2"]) is named

    run_build(tmp_path)
    check(True)
    for source, named in ((text.replace(_ONE_LEVEL_P1, edited), False), (text, True)):
        (tmp_path / "case.sv").write_text(source)
        _assert_took_incremental_link(_update_report(tmp_path))
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        check(named)
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #478: Quartus's entity:instance name below a path --------------------------------------

_ENTITY_S_REG = "  leaf s_reg (.ca(ca), .cb(cb), .d(d), .q(q[0]));\n"


@pytest.mark.parametrize("obj", ["m:leaf:s_reg", "w:m:leaf:s_reg", "w_m/leaf:s_reg"])
@pytest.mark.parametrize(
    ("old", "new"),
    [
        (_ENTITY_S_REG, ""),
        (_ENTITY_S_REG, _ENTITY_S_REG.replace("leaf", "other")),
        ("  mid m (", "  bare m ("),
    ],
    ids=["removed", "another-unit", "path-above"],
)
def test_incremental_matches_full_quartus_entity(
    tmp_path: Path, fixtures_dir: Path, obj: str, old: str, new: str
) -> None:
    """#478: update == build when an HDL edit takes away the instance
    ``s_reg`` of the unit ``leaf`` under ``m`` (the path then names the
    register of ``m/leaf``), and gives it back. Each module is in its own
    file, so the edit is in another one than the register's."""
    text = (fixtures_dir / "sdc_quartus_entity" / "deep.sv").read_text()
    modules = ["module " + part for part in text.split("\nmodule ")[1:]]
    mid = next(m for m in modules if m.startswith("module mid("))
    modules.append(mid.replace("module mid(", "module bare(").replace(_ENTITY_S_REG, ""))
    for n, module in enumerate(modules):
        if obj.startswith("m:") and module.startswith("module top"):
            continue  # m is an instance of the top level
        (tmp_path / f"m{n}.sv").write_text(module.rstrip() + "\n")
    (at,) = [n for n, module in enumerate(modules) if old in module]
    clocks = (fixtures_dir / "sdc_quartus_entity" / "deep.sdc").read_text().split("set_")[0]
    (tmp_path / "c.sdc").write_text(f"{clocks}set_false_path -to [get_cells {{{obj}}}]\n")

    def check(waived: bool) -> None:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        assert ("unmatched_names" not in payload) is waived
        assert payload.get("cdc_suppressed_count", 0) == int(waived)

    run_build(tmp_path)
    check(False)
    edited = modules[at].replace(old, new).rstrip() + "\n"
    for source, waived in ((edited, True), (modules[at].rstrip() + "\n", False)):
        (tmp_path / f"m{at}.sv").write_text(source)
        _assert_took_incremental_link(_update_report(tmp_path))
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        check(waived)
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #474: an index in a path step is no glob class ------------------------------------------

_INDEXED_U10 = "  leaf u10 (.ca(ca), .cb(cb), .d(d), .s(s), .q());\n"


@pytest.mark.parametrize("obj", ["cells {u1[0]}", "cells {u1[0]/q_reg}", "nets {u1[0]/a_q}"])
@pytest.mark.parametrize(
    ("new", "waived"),
    [
        ("", []),
        (_INDEXED_U10 + _INDEXED_U10.replace("u10", "u1 [1:0]"), ["top.u1[0]"]),
        (_INDEXED_U10 + _INDEXED_U10.replace("u10", "u1"), []),
        (_INDEXED_U10 + _INDEXED_U10.replace("u10", "\\u1[0] "), ["top.\\u1[0]"]),
    ],
    ids=["u10-gone", "array", "scalar", "escaped"],
)
def test_incremental_matches_full_indexed_step(
    tmp_path: Path, fixtures_dir: Path, obj: str, new: str, waived: list[str]
) -> None:
    """#474: update == build when an HDL edit adds the array ``u1`` (or a name
    that holds the index) beside ``u10``, or takes ``u10`` away, and back:
    ``u1[0]`` of a clean SDC file never names ``u10``. The register and net
    are in another file than the edit."""
    src = fixtures_dir / "sdc_indexed_step"
    leaf, top = (src / "base.sv").read_text().split("module top")
    top = "module top" + top
    (tmp_path / "leaf.sv").write_text(leaf)
    (tmp_path / "top.sv").write_text(top)
    option = "-through" if obj.startswith("nets") else "-to"
    line = f"set_false_path {option} [get_{obj}]\n"
    (tmp_path / "c.sdc").write_text((src / "clocks.sdc").read_text() + line)

    def check(copies: list[str]) -> None:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        done = [i for e in payload.get("cdc_suppressed", []) for i in e.get("instances", ["?"])]
        assert done == copies
        assert ("unmatched_names" in payload) is not bool(copies)

    run_build(tmp_path)
    check([])
    assert top.count(_INDEXED_U10) == 1
    for source, copies in ((top.replace(_INDEXED_U10, new), waived), (top, [])):
        (tmp_path / "top.sv").write_text(source)
        _assert_took_incremental_link(_update_report(tmp_path))
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        check(copies)
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #513: Quartus's entity:instance in front of the last step -------------------------------


@pytest.mark.parametrize(
    "obj", ["cells {leaf:p:q_reg}", "nets {leaf:p:a_q}", "cells {leaf:p}", "cells {m:leaf:p}"]
)
def test_incremental_matches_full_entity_step(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    """#513: update == build when HDL edits change the unit of the instance
    ``p`` and rename the instance ``leaf``: the object of a clean SDC file has
    two readings and names nothing, one and names it, or none."""
    src = fixtures_dir / "sdc_quartus_entity_mid"
    leaf, other, wrap, mid, top = (src / "mid.sv").read_text().rsplit("\nmodule ", 4)
    for name, module in (("leaf", leaf), ("other", other), ("wrap", wrap), ("mid", mid)):
        (tmp_path / f"{name}.sv").write_text(module if name == "leaf" else f"module {module}\n")
    if "m:" in obj:  # else mid is the top level
        (tmp_path / "top.sv").write_text(f"module {top}")
    option = "-through" if obj.startswith("nets") else "-to"
    line = f"set_false_path {option} [get_{obj}]\n"
    (tmp_path / "c.sdc").write_text((src / "clocks.sdc").read_text() + line)

    def check(named: bool) -> None:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        assert bool(payload.get("cdc_suppressed")) is named
        assert ("unmatched_names" in payload) is not named

    run_build(tmp_path)
    check(False)
    for old, new, named in (
        ("leaf p ", "other p ", True),
        ("wrap leaf ", "wrap w ", False),
        ("wrap w ", "wrap leaf ", True),
        ("other p ", "leaf p ", False),
    ):
        _replace(tmp_path, "mid.sv", old, new)
        _assert_took_incremental_link(_update_report(tmp_path))
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        check(named)
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #475: a Design Compiler bit beside an instance array -----------------------------------


@pytest.mark.parametrize(
    "obj",
    ["cells -hierarchical s_reg_0_", "pins -hierarchical s_reg_0_/D", "cells m/s_reg_0_"],
)
def test_incremental_matches_full_dc_bit_instance(
    tmp_path: Path, fixtures_dir: Path, obj: str
) -> None:
    """#475: update == build when an HDL edit adds the instance array ``s_reg``
    beside the register ``s``, puts its indexes past 0 and 1 and removes it: the
    objects of a clean SDC file name the register's two bits, the elements or
    nothing, and the bits again."""
    src = fixtures_dir / "sdc_dc_bit_instance"
    text = (src / "mid.sv").read_text()
    leaf, mid, top = text.rsplit("\nmodule ", 2)
    array = next(x for x in mid.splitlines(keepends=True) if x.startswith("  leaf s_reg "))
    (tmp_path / "leaf.sv").write_text(leaf)
    (tmp_path / "mid.sv").write_text(f"module {mid.replace(array, '')}\n")
    (tmp_path / "top.sv").write_text(f"module {top}")
    line = f"set_false_path -to [get_{obj}]\n"
    line += line.replace("_0_", "_1_")  # both bits of the register (#692)
    (tmp_path / "c.sdc").write_text((src / "clocks.sdc").read_text() + line)

    def check(waived: list[str]) -> None:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        assert [
            i
            for e in payload.get("cdc_suppressed", [])
            for i in e.get("instances") or [e["signal_name"]]
        ] == waived
        assert ("unmatched_names" in payload) is not bool(waived)

    run_build(tmp_path)
    check(["a_q"])
    element = [] if obj.startswith("pins") else ["mid.s_reg[0]", "mid.s_reg[1]"]
    past = array.replace("[1:0]", "[3:2]")
    for old, new, waived in (
        ("endmodule", array + "endmodule", element),
        (array, past, ["a_q"]),
        (past, array, element),
        (array, "", ["a_q"]),
    ):
        _replace(tmp_path, "mid.sv", old, new)
        _assert_took_incremental_link(_update_report(tmp_path))
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        check(waived)
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #477: an ambiguous path with a glob net, or a u in two modules --------------------------


@pytest.mark.parametrize("second", ["m1", "m2"])
@pytest.mark.parametrize(
    "obj", ["nets -hierarchical {u:a_q}", "nets -hierarchical {u:a_*}", "cells {u_a_*_reg}"]
)
def test_incremental_matches_full_ambiguous_path(
    tmp_path: Path, fixtures_dir: Path, obj: str, second: str
) -> None:
    """#477: update == build when an HDL edit adds a second parent with its own
    ``u`` (the same module or another) and removes it: the object of a clean
    SDC file names the one ``u``, then nothing (with ``-hierarchical``, each copy
    of a ``u`` in the same module), then the one again."""
    src = fixtures_dir / "sdc_ambiguous_glob_leaf"
    text = (src / "parents.sv").read_text()
    leaf, m1, m2, top = text.rsplit("\nmodule ", 3)
    y = next(line for line in top.splitlines(keepends=True) if line.startswith("  m2 y "))
    for name, module in (("leaf", leaf), ("m1", m1), ("m2", m2), ("top", top.replace(y, ""))):
        if name == "m2" != second:
            continue  # it would be a top-level module with a u of its own
        text = module if name == "leaf" else f"module {module}\n"
        (tmp_path / f"{name}.sv").write_text(text)
    option = "-through" if obj.startswith("nets") else "-from"
    line = f"set_false_path {option} [get_{obj}]\n"
    (tmp_path / "c.sdc").write_text((src / "clocks.sdc").read_text() + line)

    def check(named: bool) -> None:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        assert bool(payload.get("cdc_suppressed")) is named
        assert bool(payload["cdc_suspects"]) is not named
        assert ("unmatched_names" in payload) is not named

    run_build(tmp_path)
    check(True)
    y = y.replace("m2 y", f"{second} y")
    every = second == "m1" and "-hierarchical" in obj  # one u in one module: each copy
    for old, new, named in (("endmodule", y + "endmodule", every), (y, "", True)):
        _replace(tmp_path, "top.sv", old, new)
        _assert_took_incremental_link(_update_report(tmp_path))
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        check(named)
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #479: a flattened name in another case --------------------------------------------------


@pytest.mark.parametrize(
    "obj",
    ["cells m_u", "cells m_u_q_reg", "cells m/u/q_reg", "nets m_u/a_q", "nets m/u/a_q"],
)
def test_incremental_matches_full_flattened_case(
    tmp_path: Path, fixtures_dir: Path, obj: str
) -> None:
    """#479: update == build when HDL edits rename the SV instances ``M`` and
    ``U`` to ``m`` and ``u`` and back: a flattened name in a clean SDC file
    names them in their own case only."""
    src = fixtures_dir / "sdc_flattened_case"
    text = (src / "base.sv").read_text()
    leaf, mid, top = text.rsplit("\nmodule ", 2)
    files = {"leaf.sv": leaf, "mid.sv": f"module {mid}", "top.sv": f"module {top}"}
    for name, module in files.items():
        (tmp_path / name).write_text(module)
    option = "-through" if obj.startswith("nets") else "-to"
    line = f"set_false_path {option} [get_{obj}]\n"
    (tmp_path / "c.sdc").write_text((src / "clocks.sdc").read_text() + line)

    def check(copies: list[str]) -> None:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        assert [i for e in payload.get("cdc_suppressed", []) for i in e["instances"]] == copies
        assert ("unmatched_names" in payload) is not bool(copies)

    run_build(tmp_path)
    check([])
    for name, old, new, copies in (
        ("mid.sv", "leaf U ", "leaf u ", []),
        ("top.sv", "mid M ", "mid m ", ["mid.u"]),
        ("mid.sv", "leaf u ", "leaf U ", []),
    ):
        _replace(tmp_path, name, old, new)
        _assert_took_incremental_link(_update_report(tmp_path))
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        check(copies)
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #437: a register pin in any case ----------------------------------------------------


@pytest.mark.parametrize(
    ("design", "cell"),
    [("sdc_register_pin_case/inp.sv", "u/q_reg"), ("sdc_vhdl_case/up.vhd", "u_x/y_z/q_reg")],
    ids=["sv", "vhdl"],
)
def test_incremental_matches_full_register_pin_case(
    tmp_path: Path, fixtures_dir: Path, design: str, cell: str
) -> None:
    """#437: update == build for an SDC edit from ``/D`` to ``/d`` and on to
    a pin that names nothing."""
    shutil.copy(fixtures_dir / design, tmp_path)
    clocks = (
        "create_clock -name a -period 5 [get_ports ca]\n"
        "create_clock -name b -period 7 [get_ports cb]\n"
    )
    payloads = []
    for n, (pin, waived) in enumerate((("D", 1), ("d", 1), ("Ena", 1), ("sclr", 0), ("d", 1))):
        line = f"set_false_path -to [get_pins {cell}/{pin}]\n"
        (tmp_path / "c.sdc").write_text(clocks + line)
        if n:
            _update_report(tmp_path)
            incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        run_build(tmp_path)
        full = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        assert not n or incremental == full
        payloads.append(json.loads(full[1] or "{}"))
        assert len(payloads[-1].get("cdc_suppressed", [])) == waived
    assert payloads[0] == payloads[1] == payloads[2] == payloads[4]


def test_incremental_matches_full_real_pin_beside_a_register(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#437: ``{u*/s_reg/d}`` names the port ``d`` of the instance u1/s_reg;
    renaming that port in the HDL leaves the flop s of u2, and back."""
    text = (fixtures_dir / "sdc_register_pin_case" / "real.sv").read_text()
    renamed = text
    for old, new in (
        ("cb, d, output logic q);\n  always_ff", "cb, e, output logic q);\n  always_ff"),
        ("q <= d;\nendmodule\nmodule one", "q <= e;\nendmodule\nmodule one"),
        ("leaf s_reg (.cb(cb), .d(x)", "leaf s_reg (.cb(cb), .e(x)"),
    ):
        assert renamed.count(old) == 1
        renamed = renamed.replace(old, new)
    (tmp_path / "real.sv").write_text(text)
    (tmp_path / "c.sdc").write_text(
        "create_clock -name a -period 5 [get_ports ca]\n"
        "create_clock -name b -period 7 [get_ports cb]\n"
        "set_false_path -to [get_pins {u*/s_reg/d}]\n"
    )

    def named() -> set[str]:
        return {
            dst.split("::")[-1]
            for _src, dst, data in _graph(tmp_path).edges(data=True)
            if data["kind"] is EdgeKind.CONSTRAINS and data["attrs"].get("query") == "registers"
        }

    run_build(tmp_path)
    assert named() == set()
    for source, registers in ((renamed, {"signal:two.s"}), (text, set())):
        (tmp_path / "real.sv").write_text(source)
        _assert_took_incremental_link(_update_report(tmp_path))
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        assert named() == registers
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #417: a net with its instance path folded into its name ------------------------------

_FOLDED_REAL = "  logic m_u_a_q;\n  always_ff @(posedge ca) m_u_a_q <= d[0];\n"


@pytest.mark.parametrize(
    ("obj", "old", "new", "after", "hint"),
    [
        # A real net of that name: it wins.
        ("m_u_a_q", "  mid m (", _FOLDED_REAL + "  mid m (", [("top.m_u_a_q", "")], None),
        # A second reading, mid's own u_a_q: ambiguous.
        ("m_u_a_q", "  leaf u (", "  logic u_a_q;\n  leaf u (", [], ["m/u/a_q", "m/u_a_q"]),
        # Under the path m it is a real net, which wins.
        ("m/u_a_q", "  leaf u (", "  logic u_a_q;\n  leaf u (", [("mid.u_a_q", "")], None),
        # An instance of that name.
        ("m_u_a_q", "  mid m (", "  leaf m_u_a_q ();\n  mid m (", [], None),
        # The only reading goes.
        ("m_u_a_q", "  leaf u (", "  leaf w (", [], None),
    ],
    ids=["real-net", "second-reading", "real-under-path", "real-instance", "reading-gone"],
)
def test_incremental_matches_full_folded_net(
    tmp_path: Path,
    fixtures_dir: Path,
    obj: str,
    old: str,
    new: str,
    after: list[tuple[str, str]],
    hint: list[str] | None,
) -> None:
    """#417: update == build (graph and clock summary) when an HDL edit
    changes what a folded net name of a clean SDC file names, and back."""
    src = fixtures_dir / "sdc_folded_net"
    text = (src / "net.sv").read_text()
    (tmp_path / "net.sv").write_text(text)
    line = f"set_false_path -through [get_nets {obj}]\n"
    (tmp_path / "c.sdc").write_text((src / "clocks.sdc").read_text() + line)

    def check(nets: list[tuple[str, str]], flattened: list[str] | None) -> None:
        graph = _graph(tmp_path)
        bound = sorted(
            (
                dst.rsplit(":", 1)[-1],
                "/".join(graph.nodes[v]["name"] for v in d["attrs"].get("via") or ()),
            )
            for _s, dst, d in graph.edges(data=True)
            if d["kind"] is EdgeKind.CONSTRAINS and d["attrs"]["line_span"][0] == 3
        )
        assert bound == nets
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        rows = payload.get("unmatched_names", [])
        assert [row.get("flattened") for row in rows if not nets] == ([] if nets else [flattened])

    run_build(tmp_path)
    folded = [("leaf.a_q", "m/u")]
    check(folded, None)
    assert text.count(old) == 1
    for edited, nets, flattened in ((text.replace(old, new), after, hint), (text, folded, None)):
        (tmp_path / "net.sv").write_text(edited)
        _assert_took_incremental_link(_update_report(tmp_path))
        incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
        check(nets, flattened)
        run_build(tmp_path)
        assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


# -- #482: an ANSI port that continues the one before it has its type ----------


def _ap_drop(p: Path) -> None:
    _replace(p, "m.sv", "output reg [7:0] y, q", "output reg y, q")


def _ap_add(p: Path) -> None:
    _replace(p, "m.sv", "output reg y, q", "output reg [7:0] y, q")


def _ap_spell(p: Path) -> None:
    _replace(p, "m.sv", "output reg [7:0] y, q", "output reg [7:0] y, output reg [7:0] q")


def _ap_shorten(p: Path) -> None:
    _replace(p, "m.sv", "output reg [7:0] y, output reg [7:0] q", "output reg [7:0] y, q")


def _ap_scalar(p: Path) -> None:
    _replace(p, "m.sv", "output reg [7:0] y, q", "output reg [7:0] y, output reg q")


def _ap_view(root: Path) -> tuple[str | None, str]:
    """The type of m.q and what the 2-flop behind it is."""
    (q,) = (d for _, d in _graph(root).nodes(data=True) if d["qualified_name"] == "m.q")
    (entry,) = json.loads(_clock_summary(root) or "{}")["cdc_suspects"]
    return q["attrs"].get("type_text"), entry["synchronizer"]["kind"]


@pytest.mark.parametrize(
    ("start", "edit", "view"),
    [
        (None, _ap_drop, ("output reg", "n_flop")),
        (_ap_drop, _ap_add, ("output reg [7:0]", "multi_bit_n_flop")),
        (None, _ap_spell, ("output reg [7:0]", "multi_bit_n_flop")),
        (_ap_spell, _ap_shorten, ("output reg [7:0]", "multi_bit_n_flop")),
        (None, _ap_scalar, ("output reg", "n_flop")),
    ],
    ids=["drop-range", "add-range", "spell-out", "shorten", "own-type"],
)
def test_incremental_matches_full_continued_ansi_port(
    tmp_path: Path,
    fixtures_dir: Path,
    start: Callable[[Path], None] | None,
    edit: Callable[[Path], None],
    view: tuple[str, str],
) -> None:
    """#482: update == build (graph, clock summary) when the range of the first
    port of `output reg [7:0] y, q` comes or goes: q's follows it."""
    shutil.copytree(fixtures_dir / "ansi_ports" / "multibit", tmp_path, dirs_exist_ok=True)
    if start is not None:
        start(tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    assert _update_report(tmp_path).full_rebuild_reason is None
    incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    assert _ap_view(tmp_path) == view
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


def test_update_of_a_database_without_continued_port_types_matches_full(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#482: a database built before holds q without a type, in the graph and
    in the unit's stored parse result: an update must not reuse either, also
    when another file is the one that changed."""
    parse = SystemVerilogParser.parse

    def old_parse(self: SystemVerilogParser, *args: Any, **kwargs: Any) -> Any:
        ir = parse(self, *args, **kwargs)
        for node in ir.nodes:
            if node.kind is NodeKind.PORT and node.name == "q":
                node.attrs.pop("type_text", None)
        return ir

    shutil.copytree(fixtures_dir / "ansi_ports" / "multibit", tmp_path, dirs_exist_ok=True)
    (tmp_path / "other.sv").write_text("module other (input logic a);\nendmodule\n")
    monkeypatch.setattr(SystemVerilogParser, "parse", old_parse)
    db = run_build(tmp_path).db_path
    monkeypatch.undo()
    assert _ap_view(tmp_path) == (None, "n_flop")  # the unsafe reading of main
    # `set_meta` closes its handle, which an update on Windows needs.
    SqliteStore(db).set_meta(PORT_DECLS_META, "merged")
    _replace(tmp_path, "other.sv", "logic a", "logic b")
    report = _update_report(tmp_path)
    assert report.full_rebuild_reason == "database predates typed continued ANSI ports"
    updated = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    assert _ap_view(tmp_path) == ("output reg [7:0]", "multi_bit_n_flop")
    run_build(tmp_path)
    assert updated == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    assert _update_report(tmp_path).up_to_date


# -- #488: an ANSI port continues no port of another `ifdef branch --------------

_BR_SKIPPED = "`ifdef DBG\n  input logic dbg,\n`endif\n"
_BR_ELSE = "`ifdef DBG\n  input logic dbg,\n`else\n  output logic [1:0] s,\n`endif\n"


def _br_direction(p: Path) -> None:
    _replace(p, "crossing.sv", "  input logic dbg", "  output logic dbg")


def _br_direction_back(p: Path) -> None:
    _replace(p, "crossing.sv", "  output logic dbg", "  input logic dbg")


def _br_add_else(p: Path) -> None:
    _replace(p, "crossing.sv", _BR_SKIPPED, _BR_ELSE)


def _br_swap(p: Path) -> None:
    _replace(p, "crossing.sv", "`ifdef DBG", "`ifndef DBG")


def _br_view(root: Path) -> tuple[object, object, list[str]]:
    """Direction and type of m.q, and the crossings listed."""
    (q,) = (d for _, d in _graph(root).nodes(data=True) if d["qualified_name"] == "m.q")
    suspects = json.loads(_clock_summary(root) or "{}")["cdc_suspects"]
    return q["attrs"]["direction"], q["attrs"]["type_text"], [e["signal_name"] for e in suspects]


_BR_LISTED = ("output", "output logic", ["v"])


@pytest.mark.parametrize(
    ("start", "edit", "view"),
    [
        (None, _br_direction, _BR_LISTED),
        (_br_direction, _br_direction_back, _BR_LISTED),
        (None, _br_add_else, ("output", "output logic [1:0]", ["v"])),
        (None, _br_swap, ("input", "input logic", [])),
        (_br_swap, lambda p: _replace(p, "crossing.sv", "`ifndef", "`ifdef"), _BR_LISTED),
    ],
    ids=["skipped-direction", "skipped-direction-back", "add-else", "select", "unselect"],
)
def test_incremental_matches_full_port_behind_a_skipped_branch(
    tmp_path: Path,
    fixtures_dir: Path,
    start: Callable[[Path], None] | None,
    edit: Callable[[Path], None],
    view: tuple[object, object, list[str]],
) -> None:
    """#488: update == build (graph, clock summary) when the direction in a
    skipped branch changes (q keeps its own), and when the branch becomes the
    selected one (q follows it)."""
    shutil.copy(fixtures_dir / "ansi_port_branches" / "crossing.sv", tmp_path)
    if start is not None:
        start(tmp_path)
    run_build(tmp_path)
    edit(tmp_path)
    assert _update_report(tmp_path).full_rebuild_reason is None
    incremental = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    assert _br_view(tmp_path) == view
    run_build(tmp_path)
    assert incremental == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))


@pytest.mark.parametrize(
    ("reading", "type_text", "reason"),
    [
        ("merged", None, "database predates typed continued ANSI ports"),
        ("inherited", "input logic", "database predates ANSI ports continued per `ifdef branch"),
        (None, None, "database predates typed non-ANSI ports"),
    ],
    ids=["before-482", "before-488", "before-450"],
)
def test_update_of_a_database_with_a_skipped_branchs_direction_matches_full(
    tmp_path: Path,
    fixtures_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    reading: str | None,
    type_text: str | None,
    reason: str,
) -> None:
    """#488: a database built before holds q as an input, in the graph and in
    the unit's stored parse result, which hides the crossing: an update must
    not reuse either, also when another file is the one that changed."""
    parse = SystemVerilogParser.parse

    def old_parse(self: SystemVerilogParser, *args: Any, **kwargs: Any) -> Any:
        ir = parse(self, *args, **kwargs)
        for node in ir.nodes:
            if node.qualified_name == "m.q":
                node.attrs |= {"direction": "input", "type_text": type_text}
                if type_text is None:
                    del node.attrs["type_text"]
        return ir

    shutil.copy(fixtures_dir / "ansi_port_branches" / "crossing.sv", tmp_path)
    (tmp_path / "other.sv").write_text("module other (input logic a);\nendmodule\n")
    monkeypatch.setattr(SystemVerilogParser, "parse", old_parse)
    db = run_build(tmp_path).db_path
    monkeypatch.undo()
    assert json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspects"] == []  # missed
    # Both close their handle, which an update on Windows needs.
    if reading is None:
        SqliteStore(db).delete_meta(PORT_DECLS_META)
    else:
        SqliteStore(db).set_meta(PORT_DECLS_META, reading)
    _replace(tmp_path, "other.sv", "logic a", "logic b")
    report = _update_report(tmp_path)
    assert report.full_rebuild_reason == reason
    updated = (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    assert _br_view(tmp_path) == _BR_LISTED
    run_build(tmp_path)
    assert updated == (_signature(_graph(tmp_path)), _clock_summary(tmp_path))
    assert _update_report(tmp_path).up_to_date


# -- #454: an update that changes no row keeps the design-wide summaries --------
# `tests/test_update_summary_refresh.py` counts what runs; here every table must
# be what a build stores, whether the refresh ran or not.


def _tables(root: Path) -> dict[str, list[tuple[Any, ...]]]:
    """Every table as sorted rows, but for the time and the timings of the run."""
    with contextlib.closing(sqlite3.connect(default_db_path(root))) as conn:
        names = [n for (n,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return {
            name: sorted(
                (
                    row
                    for row in conn.execute(f"SELECT * FROM {name}")
                    if name != "meta" or row[0] not in ("built_at", "build_stats")
                ),
                key=repr,
            )
            for name in names
        }


def _refresh_clock(p: Path) -> None:
    _replace(p, "top.sv", "`CAP_CLK", "clk_a")


#: ``(file, old, new)``, whether the summaries are kept, and the settings after.
_REFRESH_EDITS: dict[str, tuple[Callable[[Path], None], bool, dict[str, Any]]] = {
    "comment": (lambda p: _replace(p, "top.sv", "// the capture side", "// c"), True, {}),
    "sdc-comment": (lambda p: _replace(p, "c.sdc", "# the launch clock", "# c"), True, {}),
    "header-comment": (lambda p: _replace(p, "clk_def.svh", "// the", "// a"), True, {}),
    "moved-lines": (lambda p: _replace(p, "top.sv", "// the capture side", "\n"), False, {}),
    "clock": (_refresh_clock, False, {}),
    "sdc": (lambda p: _replace(p, "c.sdc", "[get_ports clk_a]", "[get_ports d]"), False, {}),
    "sdc-false-path": (
        lambda p: _replace(
            p,
            "c.sdc",
            "[get_ports clk_a]\n",
            "[get_ports clk_a]\ncreate_clock -name b -period 7 [get_ports clk_b]\n"
            "set_false_path -from [get_clocks a] -to [get_clocks b]\n",
        ),
        False,
        {},
    ),
    "sdc-removed": (lambda p: (p / "c.sdc").unlink(), False, {}),
    "cdc-static": (lambda p: None, False, {"static": ["launch_q"]}),
    "cdc-same-clock": (lambda p: None, False, {"same_clock": [["clk_a", "clk_b"]]}),
    "cdc-async-groups": (lambda p: None, False, {"async_groups": "all"}),
    "cdc-and-comment": (
        lambda p: _replace(p, "top.sv", "// the capture side", "// c"),
        False,
        {"same_clock": [["clk_a", "clk_b"]]},
    ),
    "header": (lambda p: _replace(p, "clk_def.svh", "clk_b", "clk_a"), False, {}),
    "file-added": (_edit_unrelated, False, {}),
    "file-removed": (lambda p: (p / "tb.sv").unlink(), False, {}),
}


@pytest.mark.parametrize("name", list(_REFRESH_EDITS))
def test_update_matches_build_whether_or_not_it_keeps_the_summaries(
    tmp_path: Path, fixtures_dir: Path, name: str
) -> None:
    edit, kept, settings = _REFRESH_EDITS[name]
    root = tmp_path / "src"
    shutil.copytree(fixtures_dir / "update_refresh", root)
    run_build(root)
    original = _tables(root)
    sources = {f.name: f.read_text() for f in root.iterdir() if f.is_file()}

    def check(options: dict[str, Any], kept: bool, label: str) -> None:
        report = run_update(root, options=BuildOptions(bounded_link=_BOUNDED_LINK, **options))
        assert report.full_rebuild_reason is None
        assert report.build is not None and report.build.summaries_kept is kept, label
        updated = _tables(root)
        run_build(root, options=BuildOptions(**options))
        assert updated == _tables(root), label

    edit(root)
    check(settings, kept, name)
    # A second update starts from what the first one kept or recomputed.
    _refresh_clock(root) if name != "clock" else _touch_comment(root)
    check(settings, name == "clock", f"{name}, then another edit")
    # The edits reverted, the settings with them.
    for f in root.iterdir():
        if f.is_file() and f.name not in sources:
            f.unlink()
    for file, text in sources.items():
        (root / file).write_text(text)
    check({}, False, f"{name}, reverted")
    assert _tables(root) == original
    if name in ("clock", "header", "cdc-same-clock", "cdc-and-comment"):
        # Not vacuous: the edit moves the crossing the summary lists.
        edit(root)
        run_build(root, options=BuildOptions(**settings))
        assert _tables(root)["summaries"] != original["summaries"]


def test_updates_in_a_row_match_a_build(tmp_path: Path, fixtures_dir: Path) -> None:
    """No build in between: a kept summary is the last one an update stored."""
    root = tmp_path / "src"
    shutil.copytree(fixtures_dir / "update_refresh", root)
    run_build(root)
    kept = []
    for old, new in (
        ("// the capture side", "// c"),
        ("`CAP_CLK", "clk_a"),
        ("// c", "// d"),
        ("clk_a or negedge", "clk_b or negedge"),
        ("// d", "// e"),
    ):
        _replace(root, "top.sv", old, new)
        report = _update_report(root)
        assert report.build is not None
        kept.append(report.build.summaries_kept)
    assert kept == [True, False, True, False, True]
    updated = _tables(root)
    run_build(root)
    assert updated == _tables(root)


# -- #494: a partial graph never becomes the whole database ---------------------
# The bounded link hands `save_incremental` the delta alone. Where that cannot be
# applied in place (no WAL, or the database changed underneath) it must rebuild;
# the in-memory link has the whole graph, so it saves that.

_CROSSING = """module {0}(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic s;
  always_ff @(posedge clk_a) s <= d;
  always_ff @(posedge clk_b) q <= s;
endmodule
"""


def _two_crossings(root: Path) -> None:
    root.mkdir()
    for name in "ab":
        (root / f"{name}.sv").write_text(_CROSSING.format(name))


def _crossings(root: Path) -> list[str]:
    summary = _clock_summary(root)
    assert summary is not None
    return sorted(s["signal_id"] for s in json.loads(summary)["cdc_suspects"])


def _edit_and_match_build(root: Path, reason: str | None) -> None:
    """A comment edit's update rebuilds for *reason* on the bounded path (the
    in-memory one never has to), and stores what a build does."""
    f = root / "a.sv"
    f.write_text(f.read_text() + "// comment\n")
    report = _update_report(root)
    assert report.full_rebuild_reason == (reason if _BOUNDED_LINK else None)
    updated = _tables(root)
    assert _crossings(root) == ["a.sv::signal:a.s", "b.sv::signal:b.s"]
    assert _update_report(root).up_to_date
    run_build(root)
    assert updated == _tables(root)


def test_update_without_wal_matches_a_build(tmp_path: Path, no_wal: Callable[[], None]) -> None:
    root = tmp_path / "src"
    _two_crossings(root)
    run_build(root)
    assert not SqliteStore(default_db_path(root)).in_wal_mode()
    for _ in range(2):
        _edit_and_match_build(root, NOT_WAL_REASON)


@pytest.mark.skipif(sys.platform == "win32", reason="SQLite has no unix-dotfile VFS on Windows")
def test_update_on_a_vfs_without_shared_memory_matches_a_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same with SQLite's own refusal, which ``no_wal`` stands in for."""
    real = sqlite3.connect

    def connect(database: Any, uri: bool = False, **kwargs: Any) -> sqlite3.Connection:
        name = f"{database}&vfs=unix-dotfile" if uri else f"file:{database}?vfs=unix-dotfile"
        return real(name, uri=True, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    root = tmp_path / "src"
    _two_crossings(root)
    run_build(root)
    assert not SqliteStore(default_db_path(root)).in_wal_mode()
    for _ in range(2):
        _edit_and_match_build(root, NOT_WAL_REASON)


def test_updates_in_a_row_without_wal_match_a_build(
    tmp_path: Path, fixtures_dir: Path, no_wal: Callable[[], None]
) -> None:
    """No build in between, over edits of the HDL, the header, the SDC and the
    file set (#494)."""
    root = tmp_path / "src"
    shutil.copytree(fixtures_dir / "update_refresh", root)
    run_build(root)
    for name in ("comment", "clock", "sdc", "header-comment", "file-added", "file-removed"):
        _REFRESH_EDITS[name][0](root)
        report = _update_report(root)
        assert report.full_rebuild_reason == (NOT_WAL_REASON if _BOUNDED_LINK else None), name
        assert _update_report(root).up_to_date, name
    updated = _tables(root)
    run_build(root)
    assert updated == _tables(root)


@pytest.mark.skipif(sys.platform == "win32", reason="open handles block os.replace on Windows")
def test_update_without_wal_passes_a_reader(tmp_path: Path, no_wal: Callable[[], None]) -> None:
    """The rebuild swaps the file, so a reader in a transaction does not block it
    (a write in place would) and keeps its snapshot."""
    if not _BOUNDED_LINK:
        pytest.skip("the in-memory path marks the old database, which a reader blocks")
    root = tmp_path / "src"
    _two_crossings(root)
    run_build(root)
    with contextlib.closing(sqlite3.connect(default_db_path(root))) as reader:
        reader.execute("BEGIN")
        before = reader.execute("SELECT * FROM files").fetchall()
        _edit_and_match_build(root, NOT_WAL_REASON)
        assert reader.execute("SELECT * FROM files").fetchall() == before


@pytest.mark.parametrize("wal_again", [False, True], ids=["no-wal", "wal-again"])
def test_update_repairs_a_database_that_lost_its_clean_files(
    tmp_path: Path,
    wal_again: bool,
    no_wal: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#494: a database an earlier version cut down to the delta, whether SQLite
    can enable WAL by now or not."""
    root = tmp_path / "src"
    _two_crossings(root)

    def cut_down(self: SqliteStore, graph: Any, files: Any, **kwargs: Any) -> None:
        graph.graph.pop(PARTIAL_GRAPH)
        for scope in ("touched_files", "affected_srcs", "summary_inputs"):
            del kwargs[scope]
        self.save(graph, files, **kwargs)
        self.begin_summary_refresh()

    run_build(root)
    with monkeypatch.context() as old_version:
        old_version.setattr(SqliteStore, "in_wal_mode", lambda self: True)
        old_version.setattr(SqliteStore, "save_incremental", cut_down)
        _replace(root, "a.sv", "logic s;", "logic s; // old")
        run_update(root, options=BuildOptions(bounded_link=True))
    assert _crossings(root) == ["a.sv::signal:a.s"]
    if wal_again:
        no_wal()

    report = _update_report(root)
    assert report.full_rebuild_reason == (NOT_WAL_REASON if _BOUNDED_LINK else None)
    updated = _tables(root)
    run_build(root)
    assert updated == _tables(root)
    assert SqliteStore(default_db_path(root)).in_wal_mode() is wal_again


def test_update_whose_database_goes_before_the_write_matches_a_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#494, with WAL: nothing is left to apply the delta to."""
    import hdl_kgraph.pipeline as pipeline

    root = tmp_path / "src"
    _two_crossings(root)
    run_build(root)
    save, inputs = SqliteStore.save_incremental, pipeline.summary_inputs

    def gone(self: SqliteStore, *args: Any, **kwargs: Any) -> None:
        self.db_path.unlink()
        save(self, *args, **kwargs)

    def gone_sooner(options: BuildOptions) -> str:
        default_db_path(root).unlink(missing_ok=True)
        return inputs(options)

    for target, name, fake in (
        (SqliteStore, "save_incremental", gone),
        (pipeline, "summary_inputs", gone_sooner),  # before the unfinished mark
    ):
        with monkeypatch.context() as patch:
            patch.setattr(target, name, fake)
            f = root / "a.sv"
            f.write_text(f.read_text() + "// comment\n")
            report = _update_report(root)
        assert report.full_rebuild_reason == (
            "the database was removed during the update" if _BOUNDED_LINK else None
        )
        updated = _tables(root)
        assert _update_report(root).up_to_date
        run_build(root)
        assert updated == _tables(root)


def test_update_whose_database_changes_before_the_write_matches_a_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#494, with WAL: another version replaced the database meanwhile."""
    root = tmp_path / "src"
    _two_crossings(root)
    run_build(root)
    save = SqliteStore.save_incremental

    def other_version(self: SqliteStore, *args: Any, **kwargs: Any) -> None:
        self.set_meta("schema_version", "10")
        save(self, *args, **kwargs)

    f = root / "a.sv"
    f.write_text(f.read_text() + "// comment\n")
    with monkeypatch.context() as patch:
        patch.setattr(SqliteStore, "save_incremental", other_version)
        report = _update_report(root)
    if _BOUNDED_LINK:
        assert report.full_rebuild_reason is not None
        assert report.full_rebuild_reason.startswith("the database changed during the update: ")
        assert "schema version '10'" in report.full_rebuild_reason
    else:
        assert report.full_rebuild_reason is None
    updated = _tables(root)
    run_build(root)
    assert updated == _tables(root)


# -- #493: a macro that only a skipped branch defines is open for a test --------

_SD_SKIPPED = "`ifdef FAST\n`define NO_BODY\n`endif\n"
_SD_SELECTED = "`ifndef FAST\n`define NO_BODY\n`endif\n"
_SD_ALWAYS = "`define NO_BODY\n"
_SD_UNDEF = "`define NO_BODY\n`ifdef FAST\n`undef NO_BODY\n`endif\n"


def _sd_project(root: Path, fixtures_dir: Path, config: str) -> None:
    """a_cfg.sv holds *config*; b_top.sv behind it tests NO_BODY, and so does
    z_late.sv, with a stored unit between them that neither sets nor tests it."""
    fixtures = fixtures_dir / "preproc_skipped_define"
    (root / "a_cfg.sv").write_text(config)
    shutil.copy(fixtures / "b_top.sv", root)
    (root / "m_mid.sv").write_text("module mid (input logic a);\nendmodule\n")
    late = (fixtures / "wrong_side.sv").read_text()
    assert _SD_SKIPPED in late
    (root / "z_late.sv").write_text(late.replace(_SD_SKIPPED, ""))


def _sd_view(root: Path) -> list[tuple[str, float]]:
    suspects = json.loads(_clock_summary(root) or "{}")["cdc_suspects"]
    return sorted((s["file"], s["confidence"]) for s in suspects)


def _sd_matches_build(root: Path) -> None:
    updated = (_signature(_graph(root)), _clock_summary(root))
    run_build(root)
    assert updated == (_signature(_graph(root)), _clock_summary(root))


_SD_LISTED = [("b_top.sv", 1.0), ("z_late.sv", 1.0)]
_SD_ALTERNATIVE = [("b_top.sv", 0.6), ("z_late.sv", 0.6)]


@pytest.mark.parametrize(
    ("before", "after", "view", "late"),
    [
        # Open either way: no other unit reads differently.
        ("", _SD_SKIPPED, _SD_LISTED, None),
        (_SD_SKIPPED, "", _SD_LISTED, None),
        (_SD_SKIPPED, _SD_ALWAYS, [], "`NO_BODY now defined"),
        (_SD_ALWAYS, _SD_SKIPPED, _SD_LISTED, "`NO_BODY no longer defined"),
        ("", _SD_ALWAYS, [], "`NO_BODY now defined"),
        (_SD_ALWAYS, _SD_UNDEF, _SD_ALTERNATIVE, "`NO_BODY changed"),
        (_SD_UNDEF, _SD_ALWAYS, [], "`NO_BODY changed"),
        (_SD_SKIPPED, _SD_UNDEF, _SD_ALTERNATIVE, "`NO_BODY now defined"),
        # #755: a compile with FAST has the crossing.
        ("", _SD_SELECTED, _SD_ALTERNATIVE, "`NO_BODY now defined"),
        (_SD_SELECTED, "", _SD_LISTED, "`NO_BODY no longer defined"),
        (_SD_SELECTED, _SD_ALWAYS, [], "`NO_BODY changed"),
        (_SD_ALWAYS, _SD_SELECTED, _SD_ALTERNATIVE, "`NO_BODY changed"),
        (_SD_SELECTED, _SD_UNDEF, _SD_ALTERNATIVE, "`NO_BODY changed"),
    ],
    ids=[
        "gain",
        "lose",
        "to-always",
        "to-skipped",
        "gain-always",
        "gain-undef",
        "lose-undef",
        "define-to-undef",
        "gain-selected",
        "lose-selected",
        "selected-to-always",
        "always-to-selected",
        "selected-to-undef",
    ],
)
def test_incremental_matches_full_macro_of_a_skipped_branch(
    tmp_path: Path,
    fixtures_dir: Path,
    before: str,
    after: str,
    view: list[tuple[str, float]],
    late: str | None,
) -> None:
    """#493: update == build when an earlier file gains or loses a skipped
    `` `define ``, and when it moves between a skipped branch and selected
    code: the units that test the macro are parsed again, if they read
    differently."""
    _sd_project(tmp_path, fixtures_dir, before)
    run_build(tmp_path)
    (tmp_path / "a_cfg.sv").write_text(after)
    report = _update_report(tmp_path)
    assert report.full_rebuild_reason is None
    assert _sd_view(tmp_path) == view
    changed = {"a_cfg.sv": "changed"}
    if late is not None:
        changed |= {"b_top.sv": late, "z_late.sv": late}
    assert report.reparsed == changed
    _sd_matches_build(tmp_path)


@pytest.mark.parametrize(
    "config", [_SD_SKIPPED, _SD_SELECTED, _SD_UNDEF], ids=["skipped", "selected", "undef"]
)
def test_incremental_replays_the_branch_of_a_stored_macro(
    tmp_path: Path, fixtures_dir: Path, config: str
) -> None:
    """#493: the file that sets the macro is not parsed, only its stored events
    are replayed: a changed file behind it must find the macro as a build does."""
    _sd_project(tmp_path, fixtures_dir, config)
    run_build(tmp_path)
    view = _sd_view(tmp_path)
    _replace(tmp_path, "z_late.sv", "a_q <= d;", "a_q <= !d;")
    report = _update_report(tmp_path)
    assert (report.full_rebuild_reason, report.reparsed) == (None, {"z_late.sv": "changed"})
    assert _sd_view(tmp_path) == view
    _sd_matches_build(tmp_path)


def test_incremental_matches_full_define_moved_within_the_testing_file(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#493: the same in one file, there and back; and its own skipped
    `` `define `` does not hide that it depends on the file before it."""
    shutil.copy(fixtures_dir / "preproc_skipped_define" / "plain.sv", tmp_path)
    (tmp_path / "a_cfg.sv").write_text("")
    run_build(tmp_path)
    for old, new, view in (
        ("`ifdef FAST", "`ifndef FAST", [("plain.sv", 0.6)]),
        ("`ifndef FAST", "`ifdef FAST", [("plain.sv", 1.0)]),
    ):
        _replace(tmp_path, "plain.sv", old, new)
        assert _update_report(tmp_path).full_rebuild_reason is None
        assert _sd_view(tmp_path) == view
        _sd_matches_build(tmp_path)
    (tmp_path / "a_cfg.sv").write_text(_SD_ALWAYS)
    assert _update_report(tmp_path).reparsed == {
        "a_cfg.sv": "changed",
        "plain.sv": "`NO_BODY now defined",
    }
    assert _sd_view(tmp_path) == []
    _sd_matches_build(tmp_path)


def test_incremental_matches_full_header_of_a_skipped_and_a_selected_place(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#493: a guarded header that a skipped branch includes first is read
    again at the selected place, whichever of the two is edited."""
    module = (fixtures_dir / "preproc_skipped_define" / "file_guard.sv").read_text()
    guarded = module.split("`endif\n", 1)[1]
    assert guarded.startswith("`ifndef FILE_GUARD_SV\n")
    (tmp_path / "h.svh").write_text(guarded)
    (tmp_path / "a.sv").write_text('`ifdef FAST\n`include "h.svh"\n`endif\n')
    (tmp_path / "b.sv").write_text('`include "h.svh"\nmodule b (input logic a);\nendmodule\n')
    run_build(tmp_path)
    for name, old, new in (
        ("b.sv", "logic a", "logic c"),
        ("a.sv", "`ifdef FAST", "`ifndef FAST"),
        ("a.sv", "`ifndef FAST", "`ifdef FAST"),
        ("h.svh", "a_q <= d", "a_q <= !d"),
    ):
        _replace(tmp_path, name, old, new)
        assert _update_report(tmp_path).full_rebuild_reason is None
        assert [file for file, _ in _sd_view(tmp_path)] == ["h.svh"]
        _sd_matches_build(tmp_path)


@pytest.mark.parametrize("change", [True, False], ids=["another-file", "no-change"])
def test_update_of_a_database_without_the_branch_of_a_macro_matches_full(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, change: bool
) -> None:
    """#493: a database built before misses the crossings and its stored events
    do not say which branch a macro is from: it is rebuilt, once."""
    change_now = Preprocessor._change

    def old_change(self: Preprocessor, op: Any, name: str, macro: Any = None) -> MacroEvent:
        change_now(self, op, name, macro)
        for frame in self._cond:
            frame.macros.clear()
            frame.names.clear()
        return MacroEvent(op=op, name=name, macro=macro)

    _sd_project(tmp_path, fixtures_dir, _SD_SKIPPED)
    monkeypatch.setattr(Preprocessor, "_change", old_change)
    db = run_build(tmp_path).db_path
    monkeypatch.undo()
    assert _sd_view(tmp_path) == []  # missed
    SqliteStore(db).delete_meta(MACRO_READING_META)
    if change:
        _replace(tmp_path, "m_mid.sv", "logic a", "logic b")
    report = _update_report(tmp_path)
    assert report.full_rebuild_reason == "database predates macros defined per `ifdef branch"
    assert _sd_view(tmp_path) == _SD_LISTED
    _sd_matches_build(tmp_path)
    assert _update_report(tmp_path).up_to_date


@pytest.mark.parametrize("case", ["defines", "no-macros"])
def test_update_keeps_an_older_database_no_skipped_branch_can_concern(
    tmp_path: Path, fixtures_dir: Path, case: str
) -> None:
    """#493: built with defines, or without any macro, it is right as it is; the
    update marks it as read the new way."""
    _sd_project(tmp_path, fixtures_dir, _SD_SKIPPED if case == "defines" else "")
    options = BuildOptions(
        defines={"OTHER": ""} if case == "defines" else {}, bounded_link=_BOUNDED_LINK
    )
    store = SqliteStore(run_build(tmp_path, options=options).db_path)
    store.delete_meta(MACRO_READING_META)
    _replace(tmp_path, "m_mid.sv", "logic a", "logic b")
    report = run_update(tmp_path, options=options)
    assert (report.full_rebuild_reason, report.reparsed) == (None, {"m_mid.sv": "changed"})
    assert MACRO_READING_META in store.load_meta()


# -- #511: a use of a macro has the text a compile without defines has -----------


_MT_PLAIN = "`define CAP_CLK clk_b\n"
_MT_SKIPPED = _MT_PLAIN + "`ifdef FPGA\n`define CAP_CLK clk_a\n`endif\n"
_MT_SKIPPED_DATA = _MT_PLAIN + "`ifdef FPGA\n`define CAP_CLK d\n`endif\n"
_MT_UNDEF = _MT_PLAIN + "`ifdef FPGA\n`undef CAP_CLK\n`endif\n"
_MT_SELECTED = _MT_PLAIN + "`ifndef FPGA\n`define CAP_CLK clk_a\n`endif\n"
_MT_ONLY_SKIPPED = "`ifdef FPGA\n`define CAP_CLK clk_a\n`endif\n"


def _mt_project(root: Path, fixtures_dir: Path, config: str) -> None:
    """a_config.sv holds *config*; b_top.sv uses CAP_CLK, and so does z_late.sv
    behind a skipped `` `define `` of its own."""
    fixtures = fixtures_dir / "preproc_macro_text" / "files"
    (root / "a_config.sv").write_text(config)
    shutil.copy(fixtures / "b_top.sv", root)
    late = (fixtures / "b_top.sv").read_text().replace("module top", "module late")
    (root / "z_late.sv").write_text(_MT_ONLY_SKIPPED + late)


_MT_LISTED = [("b_top.sv", 1.0), ("z_late.sv", 1.0)]


@pytest.mark.parametrize(
    ("before", "after", "view"),
    [
        (_MT_PLAIN, _MT_SKIPPED, _MT_LISTED),
        (_MT_SKIPPED, _MT_PLAIN, _MT_LISTED),
        (_MT_SKIPPED, _MT_SKIPPED_DATA, _MT_LISTED),
        (_MT_PLAIN, _MT_UNDEF, _MT_LISTED),
        (_MT_UNDEF, _MT_SKIPPED, _MT_LISTED),
        (_MT_SKIPPED, _MT_SELECTED, []),
        (_MT_SELECTED, _MT_SKIPPED, _MT_LISTED),
        (_MT_ONLY_SKIPPED, _MT_SKIPPED, _MT_LISTED),
        (_MT_SKIPPED, _MT_ONLY_SKIPPED, []),
        # b_top.sv then has no text at all, z_late.sv its own.
        (_MT_SKIPPED, "", []),
        ("", _MT_SKIPPED, _MT_LISTED),
    ],
    ids=[
        "gain",
        "lose",
        "other_text",
        "undef",
        "undef_to_define",
        "to_selected",
        "to_skipped",
        "gain_plain",
        "lose_plain",
        "lose_all",
        "gain_all",
    ],
)
def test_incremental_matches_full_macro_text_of_a_skipped_branch(
    tmp_path: Path,
    fixtures_dir: Path,
    before: str,
    after: str,
    view: list[tuple[str, float]],
) -> None:
    """#511: update == build when an earlier file gains, changes or loses a
    skipped `` `define `` of a macro, or the text beside it."""
    _mt_project(tmp_path, fixtures_dir, before)
    run_build(tmp_path)
    (tmp_path / "a_config.sv").write_text(after)
    assert _update_report(tmp_path).full_rebuild_reason is None
    assert _sd_view(tmp_path) == view
    _sd_matches_build(tmp_path)


def test_incremental_replays_both_texts_of_a_stored_macro(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#511: the file with the skipped branch is not parsed, only its stored
    events are replayed."""
    _mt_project(tmp_path, fixtures_dir, _MT_SKIPPED)
    run_build(tmp_path)
    for name in ("b_top.sv", "z_late.sv"):
        _replace(tmp_path, name, "a_q <= d;", "a_q <= !d;")
        report = _update_report(tmp_path)
        assert (report.full_rebuild_reason, report.reparsed) == (None, {name: "changed"})
        assert _sd_view(tmp_path) == _MT_LISTED
        _sd_matches_build(tmp_path)


@pytest.mark.parametrize("edited", [False, True], ids=["no-change", "another-file"])
def test_update_of_a_database_with_the_last_text_matches_full(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, edited: bool
) -> None:
    """#511: a database built before misses the crossings: it is rebuilt, once."""
    _mt_project(tmp_path, fixtures_dir, _MT_SKIPPED)
    (tmp_path / "m_mid.sv").write_text("module mid (input logic a);\nendmodule\n")
    with monkeypatch.context() as patched:
        patched.setattr(Preprocessor, "_macro", lambda self, name: self.macros.last(name))
        store = SqliteStore(run_build(tmp_path).db_path)
    assert _sd_view(tmp_path) == []  # missed
    store.set_meta(MACRO_READING_META, "per-branch")
    if edited:
        _replace(tmp_path, "m_mid.sv", "logic a", "logic b")
    report = _update_report(tmp_path)
    assert report.full_rebuild_reason == "database predates macro texts kept per `ifdef branch"
    assert _sd_view(tmp_path) == _MT_LISTED
    _sd_matches_build(tmp_path)
    assert _update_report(tmp_path).up_to_date


@pytest.mark.parametrize("case", ["defines", "selected-only", "no-macros"])
def test_update_keeps_an_older_database_without_a_skipped_text(
    tmp_path: Path, fixtures_dir: Path, case: str
) -> None:
    """#511: built with defines, or without a macro of a skipped branch, it is
    right as it is; the update marks it as read the new way."""
    _mt_project(tmp_path, fixtures_dir, _MT_SKIPPED if case == "defines" else _MT_PLAIN)
    if case != "defines":
        (tmp_path / "z_late.sv").unlink()
    if case == "no-macros":
        (tmp_path / "a_config.sv").write_text("")
        _replace(tmp_path, "b_top.sv", "`CAP_CLK", "clk_b")
    options = BuildOptions(
        defines={"OTHER": ""} if case == "defines" else {}, bounded_link=_BOUNDED_LINK
    )
    store = SqliteStore(run_build(tmp_path, options=options).db_path)
    store.set_meta(MACRO_READING_META, "per-branch")
    assert run_update(tmp_path, options=options).up_to_date
    _replace(tmp_path, "b_top.sv", "a_q <= d;", "a_q <= !d;")
    report = run_update(tmp_path, options=options)
    assert (report.full_rebuild_reason, report.reparsed) == (None, {"b_top.sv": "changed"})
    assert store.load_meta()[MACRO_READING_META] == MACRO_READING


# -- #497, #512: one header in like-named modules of several files ---------------
# The header's nodes were stored once, with a DECLARES edge from each module, and
# their names resolved in the module compiled last. Since #512 each module has its
# own copy of them, so the crossing is listed whichever module has it.


def _sh_project(root: Path, fixtures_dir: Path, files: dict[str, str]) -> None:
    """*files*: name in the project -> fixture."""
    for name, fixture in files.items():
        shutil.copy(fixtures_dir / "update_shared_header" / fixture, root / name)


def _sh_same(*names: str) -> dict[str, str]:
    return {name: name for name in names}


def _node_id_set(root: Path) -> set[str]:
    with contextlib.closing(sqlite3.connect(default_db_path(root))) as conn:
        return {row[0] for row in conn.execute("SELECT id FROM nodes")}


def _sh_check(root: Path, listed: list[str], options: BuildOptions | None = None) -> None:
    """The update after an edit keeps the crossing(s) and equals a build."""
    options = options or BuildOptions(bounded_link=_BOUNDED_LINK)
    report = run_update(root, options=options)
    assert (report.full_rebuild_reason, report.up_to_date) == (None, False)
    assert _crossings(root) == listed
    updated = _tables(root)
    run_build(root, options=options)
    assert _crossings(root) == listed
    assert updated == _tables(root)


_SH_THREE = _sh_same("a.sv", "b.sv", "c.sv", "cap.svh")
_SH_INST = _sh_same("a.sv", "c.sv", "ff.sv") | {"cap.svh": "cap_inst.svh"}


@pytest.mark.parametrize(
    ("files", "edited"),
    [
        *((_sh_same("a.sv", "c.sv", "cap.svh"), f) for f in ("a.sv", "c.sv", "cap.svh")),
        *((_SH_INST, f) for f in ("ff.sv", "a.sv", "c.sv", "cap.svh")),
        *((_SH_THREE, f) for f in ("a.sv", "b.sv", "c.sv", "cap.svh")),
    ],
    ids=lambda v: (
        v
        if isinstance(v, str)
        else f"{len([f for f in v if f in 'a.svb.svc.sv'])}-files"
        + ("-instance" if v is _SH_INST else "")
    ),
)
def test_update_resolves_a_shared_header_in_its_modules(
    tmp_path: Path, fixtures_dir: Path, files: dict[str, str], edited: str
) -> None:
    """#497: the crossing is only in the last file's module; a comment in any
    file, here or in a module the header instantiates, must not hide it."""
    _sh_project(tmp_path, fixtures_dir, files)
    run_build(tmp_path)
    # Into the one `ff` of both modules' instances go both nets `a_q`, as when the
    # instance is written in the files: the entry has the name of the first.
    listed = ["a.sv::signal:top.a_q" if "ff.sv" in files else "c.sv::signal:top.a_q"]
    assert _crossings(tmp_path) == listed
    _replace(tmp_path, edited, "\n", "\n// c\n") if edited.endswith("h") else (
        tmp_path / edited
    ).write_text((tmp_path / edited).read_text() + "// c\n")
    _sh_check(tmp_path, listed)


def test_updates_of_a_shared_header_in_a_row_match_a_build(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#497, #512: no build in between. The last module moves on: its file drops the
    header and takes it back, is renamed, removed and restored, and what drives
    `a_q` in another one changes."""
    _sh_project(tmp_path, fixtures_dir, _SH_THREE)
    run_build(tmp_path)
    a, b, c = (tmp_path / f"{n}.sv" for n in "abc")
    text = c.read_text()
    in_b, in_c = "b.sv::signal:top.a_q", "c.sv::signal:top.a_q"
    steps: list[tuple[Callable[[], object], list[str]]] = [
        (lambda: a.write_text(a.read_text() + "// c\n"), [in_c]),
        (lambda: b.write_text(b.read_text() + "// c\n"), [in_c]),
        (lambda: c.write_text(text.replace('`include "cap.svh"', "")), []),
        (lambda: b.write_text(b.read_text().replace("clk_b) a_q", "clk_a) a_q")), [in_b]),
        (lambda: a.write_text(a.read_text() + "// d\n"), [in_b]),
        (lambda: c.write_text(text), [in_b, in_c]),
        (lambda: c.write_text(text.replace("module top", "module other")), [in_b, in_c]),
        (lambda: c.unlink(), [in_b]),
        (lambda: a.write_text(a.read_text() + "// e\n"), [in_b]),
        (lambda: c.write_text(text), [in_b, in_c]),
        # One module is left with the header (#512), then two again.
        (lambda: (a.unlink(), c.unlink()), [in_b]),
        (lambda: c.write_text(text), [in_b, in_c]),
    ]
    for number, (edit, listed) in enumerate(steps):
        edit()
        assert _update_report(tmp_path).full_rebuild_reason is None
        updated = _tables(tmp_path)
        listed = [s.replace("top.", "other.") if number == 6 and s == in_c else s for s in listed]
        assert _crossings(tmp_path) == listed, number
        fresh = tmp_path.parent / f"{tmp_path.name}-{number}.db"
        run_build(tmp_path, db_path=fresh)
        with contextlib.closing(sqlite3.connect(fresh)) as conn:
            for table in ("nodes", "edges", "file_irs", "ref_index", "summaries"):
                rows = sorted(conn.execute(f"SELECT * FROM {table}").fetchall(), key=repr)
                assert updated[table] == rows, (number, table)


@pytest.mark.parametrize("edited", ["a.sv", "b.sv", "c.sv"])
def test_update_resolves_a_shared_header_in_any_filelist_order(
    tmp_path: Path, fixtures_dir: Path, edited: str
) -> None:
    """#497, #512: `a.sv` is compiled last; the crossing in `c.sv` stays listed."""
    _sh_project(tmp_path, fixtures_dir, _SH_THREE)
    (tmp_path / "files.f").write_text("b.sv\nc.sv\na.sv\ncap.svh\n")
    options = BuildOptions(filelists=[tmp_path / "files.f"], bounded_link=_BOUNDED_LINK)
    run_build(tmp_path, options=options)
    listed = ["c.sv::signal:top.a_q"]
    assert _crossings(tmp_path) == listed
    (tmp_path / edited).write_text((tmp_path / edited).read_text() + "// c\n")
    _sh_check(tmp_path, listed, options)


@pytest.mark.parametrize("edited", ["a.sv", "c.sv"])
def test_update_keeps_a_shared_headers_own_net(
    tmp_path: Path, fixtures_dir: Path, edited: str
) -> None:
    """#497: the header declares the net its processes share. Each module has one
    (#512), and the header reads the `a_q` of `a.sv` on another clock."""
    _sh_project(tmp_path, fixtures_dir, _sh_same("a.sv", "c.sv") | {"cap.svh": "cap_net.svh"})
    run_build(tmp_path)
    (tmp_path / edited).write_text((tmp_path / edited).read_text() + "// c\n")
    copies = [f"cap.svh::signal:top.h_q@in:{name}" for name in ("a.sv", "c.sv")]
    _sh_check(tmp_path, ["a.sv::signal:top.a_q", *copies])


@pytest.mark.parametrize("edited", ["net_a.sv", "net_b.sv", "net_drv.svh"])
def test_update_keeps_a_clean_files_reference_to_a_shared_net(
    tmp_path: Path, fixtures_dir: Path, edited: str
) -> None:
    """#497: a clean file's process reads a net of a header that the edited file
    includes too. The in-memory link removed the net, put it back, and lost the
    clean file's edge to it, and with it the crossing."""
    _sh_project(
        tmp_path, fixtures_dir, _sh_same("net_a.sv", "net_b.sv", "net_drv.svh", "net_cap.svh")
    )
    run_build(tmp_path)
    (tmp_path / edited).write_text((tmp_path / edited).read_text() + "// c\n")
    _sh_check(tmp_path, ["net_drv.svh::signal:top.h_q@in:net_b.sv"])


def test_update_keeps_a_header_of_modules_with_different_names(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#497: unchanged: each module has the header's nodes to itself."""
    _sh_project(tmp_path, fixtures_dir, _sh_same("a.sv", "c.sv", "cap.svh"))
    _replace(tmp_path, "a.sv", "module top", "module other")
    run_build(tmp_path)
    (tmp_path / "a.sv").write_text((tmp_path / "a.sv").read_text() + "// c\n")
    _sh_check(tmp_path, ["c.sv::signal:top.a_q"])


@pytest.mark.parametrize("edited", ["arr_a.sv", "arr_b.sv", "arr.sdc"])
def test_update_reads_a_shared_array_in_each_module(
    tmp_path: Path, fixtures_dir: Path, edited: str
) -> None:
    """#497: the SDC pin names an element only the last module's array has, so it
    waives the crossing there. It waived the first module's before #512."""
    _sh_project(tmp_path, fixtures_dir, _sh_same("arr_a.sv", "arr_b.sv", "arr.svh", "arr.sdc"))
    run_build(tmp_path)
    comment = "# c\n" if edited.endswith(".sdc") else "// c\n"
    (tmp_path / edited).write_text((tmp_path / edited).read_text() + comment)
    _sh_check(tmp_path, ["arr_a.sv::signal:top.a_q"])


def test_update_of_like_named_modules_in_many_files_matches_a_build(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#497: a comment in `inc.sv` of a directory whose files all define `t`."""
    shutil.copytree(fixtures_dir / "preproc_midline", tmp_path / "src")
    root = tmp_path / "src"
    run_build(root)
    (root / "inc.sv").write_text((root / "inc.sv").read_text() + "// c\n")
    assert _update_report(root).full_rebuild_reason is None
    updated = _tables(root)
    run_build(root)
    assert updated == _tables(root)


@pytest.mark.parametrize("edit", [False, True], ids=["no-change", "another-file"])
def test_update_repairs_a_shared_header_read_in_the_wrong_module(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, edit: bool
) -> None:
    """#497: what an earlier update stored: one process for the three modules,
    which reads the first one's `a_q`. The next one parses the files that share
    it again, once."""
    _sh_project(tmp_path, fixtures_dir, _SH_THREE | {"ff.sv": "ff.sv"})
    store = SqliteStore(run_build(tmp_path).db_path)
    with monkeypatch.context() as before:

        def first(rows: Any, order: Any) -> str | None:
            return min((scope for scope, _unit in rows), default=None)

        before.setattr(builder, "declaring_scope", first)
        before.setattr(bounded_link, "declaring_scope", first)
        # Before #512 the modules had no copies of their own.
        before.setattr(builder, "split_header_copies", list)
        before.setattr(pipeline, "split_header_copies", list)
        before.setattr(pipeline, "stale_units", lambda *_: {})
        before.setattr(pipeline.StoredCopies, "stale", lambda self: {})
        before.setattr(pipeline.StoredCopies, "rename", lambda self, ir: ir)
        run_build(tmp_path)
        (tmp_path / "a.sv").write_text((tmp_path / "a.sv").read_text() + "// c\n")
        _update(tmp_path)
    assert _crossings(tmp_path) == []  # hidden
    store.delete_meta(HEADER_SCOPE_META)
    if edit:
        (tmp_path / "ff.sv").write_text((tmp_path / "ff.sv").read_text() + "// c\n")
    report = _update_report(tmp_path)
    assert report.full_rebuild_reason is None
    why = "shared header's module not recorded"
    assert report.reparsed == {"a.sv": why, "b.sv": why, "c.sv": why} | (
        {"ff.sv": "changed"} if edit else {}
    )
    assert _crossings(tmp_path) == ["c.sv::signal:top.a_q"]
    updated = _tables(tmp_path)
    assert _update_report(tmp_path).up_to_date
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


def test_update_of_an_older_database_without_a_shared_header_reparses_nothing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#497: the control: nothing to doubt, so nothing more than the edit."""
    _sh_project(tmp_path, fixtures_dir, _sh_same("c.sv", "cap.svh", "ff.sv"))
    store = SqliteStore(run_build(tmp_path).db_path)
    store.delete_meta(HEADER_SCOPE_META)
    assert _update_report(tmp_path).up_to_date
    (tmp_path / "ff.sv").write_text((tmp_path / "ff.sv").read_text() + "// c\n")
    assert _update_report(tmp_path).reparsed == {"ff.sv": "changed"}
    assert HEADER_SCOPE_META in store.load_meta()


@pytest.mark.parametrize("gone", ["file", "include", "name"])
def test_update_copies_a_header_when_a_second_module_takes_it(
    tmp_path: Path, fixtures_dir: Path, gone: str
) -> None:
    """#512: the ids of the header's nodes in the unchanged `c.sv` change with the
    other module of the name, so `c.sv` is parsed again; when it comes, by its
    file, its `include or its name, and when it goes. No other edit does that."""
    _sh_project(tmp_path, fixtures_dir, _SH_THREE | {"ff.sv": "ff.sv"})
    (tmp_path / "b.sv").unlink()
    a, text = tmp_path / "a.sv", (tmp_path / "a.sv").read_text()
    lone = {
        "file": None,
        "include": text.replace('  `include "cap.svh"\n', ""),
        "name": text.replace("module top", "module other"),
    }[gone]
    changed = {"file": "added", "include": "changed", "name": "changed"}[gone]

    def step(content: str | None, reparsed: dict[str, str], copies: bool) -> None:
        a.unlink() if content is None else a.write_text(content)
        report = _update_report(tmp_path)
        assert (report.full_rebuild_reason, report.reparsed) == (None, reparsed)
        _assert_took_incremental_link(report)
        own = "cap.svh::process:top.always@1"
        assert (own in _node_id_set(tmp_path)) is not copies
        assert (f"{own}@in:c.sv" in _node_id_set(tmp_path)) is copies
        assert _crossings(tmp_path) == ["c.sv::signal:top.a_q"]
        said = [w for w in report.build.warnings if "each with cap.svh included in it" in w]
        assert len(said) == copies
        updated = _tables(tmp_path)
        run_build(tmp_path)
        assert updated == _tables(tmp_path)

    if lone is None:
        a.unlink()
    else:
        a.write_text(lone)
    run_build(tmp_path)
    comes = "another module top includes cap.svh too"
    goes = "no other module top includes cap.svh any more"
    step(text, {"a.sv": changed, "c.sv": comes}, True)
    step(text + "// c\n", {"a.sv": "changed"}, True)
    step(lone, {"c.sv": goes} | ({"a.sv": "changed"} if lone else {}), False)
    if lone is not None:
        step(lone + "// c\n", {"a.sv": "changed"}, False)


def test_update_copies_a_header_in_every_unit_of_a_module(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#512: `m1.sv` and `m2.sv` include the file of one module `top`, `z.sv`
    defines another. Both hold the copy, and it stays when the first drops it."""
    _sh_project(tmp_path, fixtures_dir, {"top.svh": "c.sv", "z.sv": "a.sv", "cap.svh": "cap.svh"})
    for name in ("m1.sv", "m2.sv"):
        (tmp_path / name).write_text('`include "top.svh"\n')
    z, text = tmp_path / "z.sv", (tmp_path / "z.sv").read_text()
    z.unlink()
    run_build(tmp_path)
    copy = "cap.svh::process:top.always@1@in:top.svh"
    steps: list[tuple[Callable[[], object], bool]] = [
        (lambda: z.write_text(text), True),
        (lambda: (tmp_path / "m1.sv").write_text("// nothing\n"), True),
        (lambda: (tmp_path / "m1.sv").write_text('`include "top.svh"\n// c\n'), True),
        (lambda: (tmp_path / "m1.sv").unlink(), True),
        (lambda: z.write_text(text.replace("module top", "module other")), False),
        (lambda: z.write_text(text), True),
        # No file includes it now, so it is parsed by itself.
        (lambda: (tmp_path / "m2.sv").unlink(), True),
        (lambda: (tmp_path / "top.svh").unlink(), False),
    ]
    for number, (edit, copied) in enumerate(steps):
        edit()
        _assert_took_incremental_link(_update_report(tmp_path))
        assert (copy in _node_id_set(tmp_path), number) == (copied, number)
        updated = _tables(tmp_path)
        fresh = tmp_path.parent / f"{tmp_path.name}-{number}.db"
        run_build(tmp_path, db_path=fresh)
        with contextlib.closing(sqlite3.connect(fresh)) as conn:
            for table in ("nodes", "edges", "file_irs", "ref_index", "summaries"):
                rows = sorted(conn.execute(f"SELECT * FROM {table}").fetchall(), key=repr)
                assert updated[table] == rows, (number, table)


def test_update_of_a_package_task_a_shared_header_calls(tmp_path: Path, fixtures_dir: Path) -> None:
    """#512: the header's process is parsed again with the task's new body in each
    module, once, and not taken for one of an unchanged file. (The header is no
    source file of the build, so its own name is not among the parsed ones.)"""
    shutil.copy(fixtures_dir / "package_task_sync" / "sync_pkg.sv", tmp_path / "a_pkg.sv")
    (tmp_path / "cap.inc").write_text(
        "  logic s1, s2;\n  always_ff @(posedge clk_b) sync_pkg::sync2(a_q, s1, s2);\n"
        "  assign q = s2;\n"
    )
    _sh_project(tmp_path, fixtures_dir, _sh_same("a.sv", "c.sv"))
    for name in ("a.sv", "c.sv"):
        _replace(tmp_path, name, "cap.svh", "cap.inc")
    run_build(tmp_path)
    _replace(tmp_path, "a_pkg.sv", "s2 = s1; s1 = d;", "s1 = d; s2 = s1;")
    report = _update_report(tmp_path)
    assert report.full_rebuild_reason is None
    assert set(report.reparsed) == {"a_pkg.sv", "a.sv", "c.sv"}
    assert _crossings(tmp_path) == ["c.sv::signal:top.a_q"]
    updated = _tables(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


def test_update_reads_no_other_file_for_like_named_modules_that_share_nothing(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#512: the header all of them include has macros only. An edit costs a look
    at the module names, not the stored parse results of the other files."""
    _sh_project(tmp_path, fixtures_dir, _SH_THREE)
    (tmp_path / "cap.svh").write_text("`define WIDTH 4\n")
    run_build(tmp_path)
    read: list[set[str]] = []
    load = SqliteStore.load_units_for

    def spy(self: SqliteStore, paths: set[str]) -> Any:
        read.append(set(paths))
        return load(self, paths)

    monkeypatch.setattr(SqliteStore, "load_units_for", spy)
    (tmp_path / "a.sv").write_text((tmp_path / "a.sv").read_text() + "// c\n")
    assert _update_report(tmp_path).reparsed == {"a.sv": "changed"}
    assert read == []


# -- #581: an edited filelist ----------------------------------------------------

_FL_FILES = {
    # `cap.svh` goes to the first unit that includes it; `soc` is defined twice.
    "a.sv": 'module m_a(input logic clk, d);\n  logic q;\n  `include "cap.svh"\nendmodule\n',
    "b.sv": 'module m_b(input logic clk, d);\n  logic q;\n  `include "cap.svh"\nendmodule\n',
    "cap.svh": "  always_ff @(posedge clk) q <= d;\n",
    "c.sv": "module soc(input logic clk, d);\n  m_a u(.clk(clk), .d(d));\nendmodule\n",
    "d.sv": "module soc(input logic clk, d);\n  m_b u(.clk(clk), .d(d));\nendmodule\n",
    "e.sv": "module e;\nendmodule\n",
    "def.sv": "`define WIDE\nmodule def;\nendmodule\n",
    "use.sv": "module use_it;\n`ifdef WIDE\n  e u();\n`endif\nendmodule\n",
    "g.f": "c.sv\nd.sv\n",
}


def _fl_update(root: Path, before: str, after: str, nested: str | None = None) -> Any:
    """Build with the filelist *before*, update with *after* and compare every
    table with a build's. A second update finds nothing to do."""
    for name, text in _FL_FILES.items():
        (root / name).write_text(text)
    options = BuildOptions(filelists=[root / "files.f"], bounded_link=_BOUNDED_LINK)
    (root / "files.f").write_text(before.replace(" ", "\n") + "\n")
    run_build(root, options=options)
    (root / "files.f").write_text(after.replace(" ", "\n") + "\n")
    if nested is not None:
        (root / "g.f").write_text(nested.replace(" ", "\n") + "\n")
    report = run_update(root, options=options)
    assert report.full_rebuild_reason is None
    updated = _tables(root)
    again = run_update(root, options=options)
    assert again.up_to_date
    run_build(root, options=options)
    built = _tables(root)
    assert {name for name in built if updated[name] != built[name]} == set()
    return report


@pytest.mark.parametrize(
    ("before", "after", "nested"),
    [
        ("a.sv b.sv", "b.sv a.sv", None),
        ("b.sv a.sv", "a.sv b.sv", None),
        ("a.sv b.sv c.sv d.sv", "d.sv c.sv b.sv a.sv", None),
        ("def.sv use.sv e.sv", "use.sv def.sv e.sv", None),
        ("use.sv def.sv e.sv", "def.sv use.sv e.sv", None),
        ("a.sv -f g.f b.sv", "-f g.f a.sv b.sv", None),
        ("a.sv -f g.f b.sv", "a.sv -f g.f b.sv", "d.sv c.sv"),
        # With a file that comes or goes at the same time.
        ("a.sv b.sv", "e.sv b.sv a.sv", None),
        ("a.sv e.sv b.sv", "b.sv a.sv", None),
    ],
)
def test_update_after_a_filelist_is_reordered(
    tmp_path: Path, before: str, after: str, nested: str | None
) -> None:
    """#581: the files compile in another order. No file has changed, so nothing
    is parsed again but what reads another macro; everything is linked again."""
    report = _fl_update(tmp_path, before, after, nested)
    skipped = "the filelist compiles the files in another order"
    assert report.build.incremental_link_skipped == skipped
    assert set(report.reparsed) <= {"use.sv", "e.sv"}


@pytest.mark.parametrize(
    ("before", "after", "nested"),
    [
        ("a.sv b.sv", "a.sv e.sv b.sv", None),
        ("a.sv b.sv", "e.sv a.sv b.sv", None),
        ("a.sv e.sv b.sv", "a.sv b.sv", None),
        ("a.sv b.sv", "a.sv b.sv a.sv", None),
        ("a.sv b.sv", "a.sv -v b.sv", None),
        ("a.sv b.sv", "+libext+.v a.sv b.sv", None),
        ("a.sv b.sv", "a.sv -f g.f b.sv", None),
        ("a.sv -f g.f b.sv", "a.sv b.sv", None),
        ("a.sv -f g.f b.sv", "a.sv -f g.f b.sv", "c.sv"),
        ("a.sv b.sv", "a.sv gone.sv b.sv", None),
        ("a.sv gone.sv b.sv", "a.sv b.sv", None),
    ],
)
def test_update_after_a_filelist_is_edited(
    tmp_path: Path, before: str, after: str, nested: str | None
) -> None:
    """#581: the filelist's own node, edges and hash were kept as first built."""
    report = _fl_update(tmp_path, before, after, nested)
    _assert_took_incremental_link(report)
    assert set(report.reparsed) <= {"c.sv", "d.sv", "e.sv", "gone.sv"}


def test_update_after_a_comment_in_a_filelist(tmp_path: Path) -> None:
    """#581: links nothing and computes no summary again."""
    report = _fl_update(tmp_path, "a.sv b.sv c.sv", "//comment a.sv b.sv c.sv")
    _assert_took_incremental_link(report)
    assert report.reparsed == {}
    assert report.build.refs_reresolved == 0
    assert report.build.summaries_kept


def test_update_lists_the_order_of_a_reordered_filelist(tmp_path: Path) -> None:
    """#581: the edges of the filelist, as the issue shows them."""
    _fl_update(tmp_path, "a.sv b.sv", "b.sv a.sv")
    with contextlib.closing(sqlite3.connect(default_db_path(tmp_path))) as conn:
        rows = conn.execute("SELECT dst, attrs FROM edges WHERE src = 'filelist:files.f'")
        order = {dst: json.loads(attrs)["order"] for dst, attrs in rows}
    assert order == {"file:b.sv": 0, "file:a.sv": 1}


# -- #540: an instance array whose widths another file's override decides ---------


def _pa_project(root: Path, fixtures_dir: Path, top: str) -> None:
    # `wrap` instantiates `mid` too, and its parameter would count.
    for name in ("sync.sv", "mid.sv", *(["wrap.sv"] if top == "top_wrap" else [])):
        shutil.copy(fixtures_dir / "update_param_array" / name, root / name)
    shutil.copy(fixtures_dir / "update_param_array" / f"{top}.sv", root / "top.sv")


def _pa_selects(root: Path) -> list[str | None]:
    """The `select` of what `mid`'s array reads and drives."""
    with contextlib.closing(sqlite3.connect(default_db_path(root))) as conn:
        rows = conn.execute(
            "SELECT json_extract(attrs, '$.select') FROM edges "
            "WHERE src = 'mid.sv::instance:mid.u' AND kind IN ('reads', 'drives') "
            "AND dst IN ('mid.sv::signal:mid.a_q', 'mid.sv::port:mid.q')"
        )
        return [select for (select,) in rows]


def _pa_edit(root: Path, name: str, old: str, new: str, selects: list[str | None]) -> Any:
    """An edit after which the update equals a build and reads the array so."""
    _replace(root, name, old, new)
    report = _update_report(root)
    _assert_took_incremental_link(report)
    assert report.reparsed == {name: "changed"}
    assert _pa_selects(root) == selects
    updated = _tables(root)
    run_build(root)
    assert updated == _tables(root)
    return report


_SPLIT: list[str | None] = ["static", "static"]
_WHOLE: list[str | None] = [None, None]


@pytest.mark.parametrize("one", ["mid #(.K(1)) m", "mid #(1) m", "mid m"])
@pytest.mark.parametrize("two", ["mid #(.K(2)) m", "mid #(2) m"])
def test_update_follows_an_override_into_an_instance_array(
    tmp_path: Path, fixtures_dir: Path, one: str, two: str
) -> None:
    """#540: there and back. The array is in a file that does not change."""
    _pa_project(tmp_path, fixtures_dir, "top")
    _replace(tmp_path, "top.sv", "mid #(.K(1)) m", one)
    run_build(tmp_path)
    assert _pa_selects(tmp_path) == _WHOLE
    _pa_edit(tmp_path, "top.sv", one, two, _SPLIT)
    assert _crossings(tmp_path) == ["sync.sv::port:sync.d"]
    _pa_edit(tmp_path, "top.sv", two, one, _WHOLE)
    assert _crossings(tmp_path) == ["mid.sv::signal:mid.a_q"]


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("top.sv", "#(.N(1)) w", "#(.N(2)) w"),
        ("top.sv", "#(.N(1)) w", "#(.N(1 + 1)) w"),
        ("wrap.sv", "#(.K(N)) m", "#(.K(N * 2)) m"),
        ("wrap.sv", "#(.K(N)) m", "#(.K(2)) m"),
    ],
)
def test_update_follows_an_override_over_two_levels(
    tmp_path: Path, fixtures_dir: Path, name: str, old: str, new: str
) -> None:
    """#540: `wrap` hands its parameter on to `mid`."""
    _pa_project(tmp_path, fixtures_dir, "top_wrap")
    run_build(tmp_path)
    _pa_edit(tmp_path, name, old, new, _SPLIT)
    _pa_edit(tmp_path, name, new, old, _WHOLE)


def test_update_follows_a_default_into_an_instance_array(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#540: the default of the parameter `wrap` hands on, which nothing sets."""
    _pa_project(tmp_path, fixtures_dir, "top_wrap")
    _replace(tmp_path, "top.sv", "#(.N(1)) ", "")
    run_build(tmp_path)
    _pa_edit(tmp_path, "wrap.sv", "parameter N = 1", "parameter N = 2", _SPLIT)
    _pa_edit(tmp_path, "wrap.sv", "parameter N = 2", "localparam N = 1", _WHOLE)


def test_update_follows_an_instance_that_comes_or_goes(tmp_path: Path, fixtures_dir: Path) -> None:
    """#540: the parameter counts only if all instances of the module agree."""
    _pa_project(tmp_path, fixtures_dir, "top_wrap")
    _replace(tmp_path, "top.sv", "#(.N(1)) w", "#(.N(2)) w")
    run_build(tmp_path)
    assert _pa_selects(tmp_path) == _SPLIT
    other = "  mid m2 (.ca(ca), .cb(cb), .d(d), .q());\nendmodule"
    _pa_edit(tmp_path, "top.sv", "endmodule", other, _WHOLE)
    _pa_edit(tmp_path, "top.sv", other, "endmodule", _SPLIT)


def test_update_counts_an_instance_of_a_header_by_itself(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#540: no file includes the header, so its instance is in no module."""
    _pa_project(tmp_path, fixtures_dir, "top")
    _replace(tmp_path, "top.sv", "#(.K(1)) m", "#(.K(2)) m")
    (tmp_path / "body.svh").write_text("  sync s ();\n")
    run_build(tmp_path)
    assert _pa_selects(tmp_path) == _SPLIT
    _pa_edit(tmp_path, "body.svh", "  sync s ();", "  mid #(.K(4)) m ();", _WHOLE)
    _pa_edit(tmp_path, "body.svh", "  mid #(.K(4)) m ();", "", _SPLIT)


def test_update_resolves_no_array_again_without_such_an_override(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#540: the array's references are resolved again for a changed override of
    the module it stands in only."""
    _pa_project(tmp_path, fixtures_dir, "top")
    (tmp_path / "top.sv").write_text(
        (tmp_path / "top.sv").read_text() + "module aside;\n  sync #(1) s ();\nendmodule\n"
    )
    run_build(tmp_path)

    def references(old: str, new: str) -> int:
        return int(
            _pa_edit(tmp_path, "top.sv", old, new, _pa_selects(tmp_path)).build.refs_reresolved
        )

    same = references("module aside;", "module aside;  // c")
    assert references("sync #(1) s", "sync #(2) s") == same
    assert references("  sync #(2) s ();", "  logic n;\n  sync #(2) s ();") == same
    _replace(tmp_path, "top.sv", "#(.K(1)) m", "#(.K(2)) m")
    report = _update_report(tmp_path)
    # The array's INSTANTIATES, PARAMETERIZES and three CONNECTS.
    assert report.build.refs_reresolved == same + 5


# -- #496: how an update rates a reference to an undeclared net ------------------
# The net is a stub that the module of the instance declares. When only the
# instantiated module's file changes, the stub is in the graph already.


def _un_project(root: Path, fixtures_dir: Path, files: dict[str, str]) -> None:
    """*files*: name in the project -> fixture."""
    for name, fixture in files.items():
        shutil.copy(fixtures_dir / "update_undeclared_net" / fixture, root / name)


def _un_rates(root: Path) -> list[tuple[str, str, float]]:
    """``(kind, net, confidence)`` of the references to undeclared nets."""
    with contextlib.closing(sqlite3.connect(default_db_path(root))) as conn:
        return sorted(
            conn.execute(
                "SELECT kind, substr(dst, 19), confidence FROM edges "
                "WHERE dst LIKE 'unresolved:signal:%' AND kind != 'declares'"
            )
        )


def _un_crossings(root: Path) -> list[tuple[str, float]]:
    clocks = json.loads(SqliteStore(default_db_path(root)).load_summary("clock_domains") or "{}")
    return [(row["reader_id"], row["confidence"]) for row in clocks["cdc_suspects"]]


_UN_RATED = {
    "top": [("reads", "top.n", 0.6)],
    "top_out": [("drives", "top.n", 0.6)],
    "top_wild": [("reads", "top.a", 0.6)],
    "top_two": [("reads", "top.n", 0.6)] * 2,
    "two_flops": [("drives", "top.n", 0.6), ("reads", "top.n", 0.6)],
    "process": [("clocked_by", "top.ck", 0.6), ("reads", "top.n", 0.6)],
    "decl": [],
}


@pytest.mark.parametrize("top", list(_UN_RATED))
def test_incremental_matches_full_when_an_undeclared_net_is_rated_again(
    tmp_path: Path, fixtures_dir: Path, top: str
) -> None:
    """#496: after a comment in the module of the instance, a second one, and
    one in each other file, the references stay ambiguous. (`decl`: control.)"""
    files = {"flop.sv": "flop.sv", "leaf.sv": "leaf.sv", "leaf_b.sv": "leaf_b.sv"}
    _un_project(tmp_path, fixtures_dir, files | {"a_pkg.sv": "pkg.sv", "top.sv": f"{top}.sv"})
    run_build(tmp_path)
    assert _un_rates(tmp_path) == _UN_RATED[top]
    for name in ("leaf.sv", "leaf.sv", "flop.sv", "leaf_b.sv", "a_pkg.sv", "top.sv"):
        path = tmp_path / name
        path.write_text(path.read_text() + "// c\n")
        report = _update_report(tmp_path)
        _assert_took_incremental_link(report)
        assert (_un_rates(tmp_path), name) == (_UN_RATED[top], name)
    updated = _tables(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


def test_incremental_lists_the_crossing_on_an_undeclared_net_as_ambiguous(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#496: it was listed at 0.8 after a comment in `ff.sv`."""
    _un_project(tmp_path, fixtures_dir, {"ff.sv": "flop.sv", "top.sv": "two_flops.sv"})
    run_build(tmp_path)
    before = _un_crossings(tmp_path)
    assert [confidence for _, confidence in before] == [0.6]
    for _ in range(2):
        (tmp_path / "ff.sv").write_text((tmp_path / "ff.sv").read_text() + "// c\n")
        _assert_took_incremental_link(_update_report(tmp_path))
        assert _un_crossings(tmp_path) == before
        updated = _tables(tmp_path)
        run_build(tmp_path)
        assert updated == _tables(tmp_path)


def test_update_rates_the_undeclared_nets_of_an_older_database_again(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#496: an update before may have stored 0.8. The next one, with no change,
    parses the files with such a reference again, once."""
    _un_project(
        tmp_path,
        fixtures_dir,
        {"ff.sv": "flop.sv", "leaf.sv": "leaf.sv", "top.sv": "two_flops.sv"},
    )
    run_build(tmp_path)
    built = _tables(tmp_path)
    db = default_db_path(tmp_path)
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (UNDECLARED_NETS_META,))
    assert _update_report(tmp_path).up_to_date  # nothing is rated too high
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "UPDATE edges SET confidence = 0.8 "
            "WHERE dst LIKE 'unresolved:signal:%' AND kind != 'declares'"
        )
    report = _update_report(tmp_path)
    assert report.reparsed == {"top.sv": "confidence of an undeclared net too high"}
    assert report.full_rebuild_reason is None
    assert _tables(tmp_path) == built
    assert _update_report(tmp_path).up_to_date


# -- #495: an undeclared net on a port that comes or goes ------------------------
# The net is a stub without a file, declared by the module that names it. That
# module's file is clean when only the port, its module or its file changes.


def _un_nets(root: Path) -> list[tuple[str, str]]:
    """``(module, net)`` of the DECLARES edges to undeclared nets."""
    with contextlib.closing(sqlite3.connect(default_db_path(root))) as conn:
        return sorted(
            conn.execute(
                "SELECT src, dst FROM edges WHERE kind = 'declares' "
                "AND dst LIKE 'unresolved:signal:%'"
            )
        )


def _un_check(root: Path, nets: list[tuple[str, str]]) -> None:
    report = _update_report(root)
    assert (report.full_rebuild_reason, report.up_to_date) == (None, False)
    _assert_took_incremental_link(report)
    assert _hp_dangling(root) == []
    assert _un_nets(root) == nets
    updated = _tables(root)
    run_build(root)
    assert _un_nets(root) == nets
    assert updated == _tables(root)


_UN_EDITS: dict[str, Callable[[str], str | None]] = {
    "delete-file": lambda text: None,
    "remove-port": lambda text: text.replace("input logic a, ", "").replace("= a", "= 1'b0"),
    "rename-port": lambda text: text.replace("logic a", "logic a_i").replace("= a", "= a_i"),
    "rename-module": lambda text: text.replace("module leaf", "module other"),
}


@pytest.mark.parametrize("edit", list(_UN_EDITS))
@pytest.mark.parametrize("top", ["top", "top_out", "top_wild", "decl"])
def test_incremental_matches_full_when_an_undeclared_nets_port_goes_or_comes(
    tmp_path: Path, fixtures_dir: Path, top: str, edit: str
) -> None:
    """#495: the port, its module or its file goes, and comes back. It failed
    with ``KeyError: 'kind'`` one way, and left the net's DECLARES edge out the
    other. (`top_out` keeps its output port `y`, except with its module.)"""
    _un_project(tmp_path, fixtures_dir, {"leaf.sv": "leaf.sv", "top.sv": f"{top}.sv"})
    leaf = tmp_path / "leaf.sv"
    text = leaf.read_text()
    run_build(tmp_path)
    name = {"decl": None, "top_wild": "a"}.get(top, "n")
    nets = [("top.sv::module:top", f"unresolved:signal:top.{name}")] if name else []
    assert _un_nets(tmp_path) == nets
    gone = _UN_EDITS[edit](text)
    if gone is None:
        leaf.unlink()
    else:
        leaf.write_text(gone)
    after = nets
    if top == "top_wild" and edit == "rename-port":
        after = [("top.sv::module:top", "unresolved:signal:top.a_i")]
    elif top != "top_out" or edit in ("delete-file", "rename-module"):
        after = []
    _un_check(tmp_path, after)
    leaf.write_text(text)
    _un_check(tmp_path, nets)


@pytest.mark.parametrize("like_named", [False, True], ids=["one-module", "like-named-modules"])
def test_incremental_matches_full_when_one_of_two_ports_of_an_undeclared_net_goes(
    tmp_path: Path, fixtures_dir: Path, like_named: bool
) -> None:
    """#495: the net stays while one port is left. Two files may define the
    module: only the one with that port still declares it."""
    files = {"leaf.sv": "leaf.sv", "leaf_b.sv": "leaf_b.sv"}
    tops = {"a.sv": "like_a.sv", "b.sv": "like_b.sv"} if like_named else {"a.sv": "top_two.sv"}
    _un_project(tmp_path, fixtures_dir, files | tops)
    run_build(tmp_path)
    net = "unresolved:signal:top.n"
    both = [(f"{name}::module:top", net) for name in tops]
    assert _un_nets(tmp_path) == both
    first, second = tmp_path / "leaf.sv", tmp_path / "leaf_b.sv"
    text, text_b = first.read_text(), second.read_text()
    first.write_text(text.replace("logic a", "logic a_i").replace("= a", "= a_i"))
    _un_check(tmp_path, both[1:] if like_named else both)
    second.write_text(text_b.replace("logic a", "logic a_i").replace("= !a", "= !a_i"))
    _un_check(tmp_path, [])
    second.write_text(text_b)
    _un_check(tmp_path, both[1:] if like_named else both)
    first.write_text(text)
    _un_check(tmp_path, both)


def test_incremental_shows_the_crossing_an_undeclared_net_held_back(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#495: the failed update left the summaries of before the edit, where the
    crossing was synchronized."""
    _un_project(tmp_path, fixtures_dir, {"leaf.sv": "leaf_sync.sv", "top.sv": "cross.sv"})
    run_build(tmp_path)
    assert _unsynchronized(tmp_path) == set()
    _un_project(tmp_path, fixtures_dir, {"leaf.sv": "leaf_flop.sv"})
    _un_check(tmp_path, [])
    assert _unsynchronized(tmp_path) == {"leaf.always@2"}


def test_update_with_a_vhdl_file_drops_an_undeclared_net(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#495: the control: such a design is linked whole."""
    _un_project(tmp_path, fixtures_dir, {"leaf.sv": "leaf.sv", "top.sv": "top.sv"})
    (tmp_path / "e.vhd").write_text("entity e is end e;\narchitecture a of e is begin end a;\n")
    run_build(tmp_path)
    (tmp_path / "leaf.sv").unlink()
    assert _update_report(tmp_path).full_rebuild_reason is None
    assert _un_nets(tmp_path) == []
    updated = _tables(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


def test_update_adds_the_edge_an_earlier_update_left_out(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#495: a database whose last update added the port lacks the net's edge.
    The next update parses the file again, once; and any later one with a change
    settles every such edge, whatever the change is."""
    _un_project(
        tmp_path, fixtures_dir, {"leaf.sv": "leaf.sv", "top.sv": "top.sv", "z.sv": "leaf_b.sv"}
    )
    run_build(tmp_path)
    nets = _un_nets(tmp_path)
    built = _tables(tmp_path)

    def lose_edge() -> None:
        with contextlib.closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
            conn.execute(
                "DELETE FROM edges WHERE dst LIKE 'unresolved:signal:%' AND kind = 'declares'"
            )
        assert _un_nets(tmp_path) == []

    lose_edge()
    SqliteStore(default_db_path(tmp_path)).set_meta(UNDECLARED_NETS_META, "ambiguous")
    report = _update_report(tmp_path)
    assert report.reparsed == {"top.sv": "module of an undeclared net not recorded"}
    assert report.full_rebuild_reason is None
    assert _tables(tmp_path) == built
    assert _update_report(tmp_path).up_to_date
    lose_edge()
    (tmp_path / "z.sv").write_text((tmp_path / "z.sv").read_text() + "// c\n")
    _un_check(tmp_path, nets)


def test_update_rebuilds_instead_of_storing_a_dangling_edge(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#495: should a write leave an edge to a missing node all the same, it is
    rolled back and the update rebuilds."""
    _un_project(tmp_path, fixtures_dir, {"leaf.sv": "leaf.sv", "top.sv": "top.sv"})
    run_build(tmp_path)
    monkeypatch.setattr(sqlite_store, "_diff_stub_edges", lambda *args: ([], []))
    (tmp_path / "leaf.sv").unlink()
    report = _update_report(tmp_path)
    assert report.full_rebuild_reason == (
        "the update would leave a declares edge from top.sv::module:top "
        "to the missing unresolved:signal:top.n"
    )
    assert _hp_dangling(tmp_path) == []
    updated = _tables(tmp_path)
    assert _update_report(tmp_path).up_to_date
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #543: a header that is no source file of the build ---------------------------
# Nothing in the `files` table tells its content: it has another suffix, a
# filelist does not name it, or an exclude pattern matches it.


def _uh_write(root: Path, fixtures_dir: Path, files: dict[str, str | None]) -> None:
    """*files*: path in the project -> fixture, or None to remove it."""
    for name, fixture in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if fixture is None:
            path.unlink()
        else:
            shutil.copy(fixtures_dir / "update_unlisted_header" / fixture, path)


class _Uh(NamedTuple):
    files: dict[str, str]
    edit: dict[str, str | None]
    changes: ChangeSet
    reparsed: dict[str, str]
    before: int  # unsynchronized crossings
    after: int
    exclude: tuple[str, ...] = ()


_UH_LISTED = {"list.f": "list.f", "top.sv": "top_svh.sv"}
_UH_CASES = {
    "suffix": _Uh(
        {"top.sv": "top_inc.sv", "body.inc": "sync.inc"},
        {"body.inc": "flop.inc"},
        ChangeSet(changed=["body.inc"]),
        {"top.sv": "includes body.inc"},
        0,
        1,
    ),
    "nested": _Uh(
        {"top.sv": "top_outer.sv", "outer.inc": "outer.inc", "body.inc": "sync.inc"},
        {"body.inc": "flop.inc"},
        ChangeSet(changed=["body.inc"]),
        {"top.sv": "includes outer.inc"},
        0,
        1,
    ),
    "not-in-filelist": _Uh(
        _UH_LISTED | {"inc/body.svh": "sync.inc"},
        {"inc/body.svh": "flop.inc"},
        ChangeSet(changed=["inc/body.svh"]),
        {"top.sv": "includes inc/body.svh"},
        0,
        1,
    ),
    "created": _Uh(
        _UH_LISTED,
        {"inc/body.svh": "flop.inc"},
        ChangeSet(added=["inc/body.svh"]),
        {"top.sv": "include 'body.svh' now resolvable"},
        0,
        1,
    ),
    "removed": _Uh(
        _UH_LISTED | {"inc/body.svh": "flop.inc"},
        {"inc/body.svh": None},
        ChangeSet(removed=["inc/body.svh"]),
        {"top.sv": "includes inc/body.svh"},
        1,
        0,
    ),
    "found-earlier": _Uh(
        _UH_LISTED | {"inc/body.svh": "sync.inc"},
        {"first/body.svh": "flop.inc"},
        ChangeSet(added=["first/body.svh"]),
        {"top.sv": "include 'body.svh' now reads first/body.svh"},
        0,
        1,
    ),
    "excluded": _Uh(
        {"top.sv": "top_svh.sv", "body.svh": "sync.inc"},
        {"body.svh": "flop.inc"},
        ChangeSet(changed=["body.svh"]),
        {"body.svh": "changed", "top.sv": "includes body.svh"},
        0,
        1,
        exclude=("body.*",),
    ),
    "macro": _Uh(
        {"a.sv": "user_a.sv", "top.sv": "user_b.sv", "sync.inc": "define_sync.inc"},
        {"sync.inc": "define_flop.inc"},
        ChangeSet(changed=["sync.inc"]),
        {"a.sv": "includes sync.inc", "top.sv": "uses `SYNC"},
        0,
        1,
    ),
    "listed": _Uh(  # the control: a source file
        {"top.sv": "top_svh.sv", "body.svh": "sync.inc"},
        {"body.svh": "flop.inc"},
        ChangeSet(changed=["body.svh"]),
        {"body.svh": "changed", "top.sv": "includes body.svh"},
        0,
        1,
    ),
    # #534: the filelist names the header, so the database has a record of it
    # (with no content) also while it is missing.
    "listed-first-created": _Uh(
        {"list.f": "list_first.f", "top.sv": "top_svh.sv"},
        {"inc/body.svh": "flop.inc"},
        ChangeSet(changed=["inc/body.svh"]),
        {"inc/body.svh": "changed", "top.sv": "include 'body.svh' now resolvable"},
        0,
        1,
    ),
    "listed-last-created": _Uh(
        {"list.f": "list_last.f", "top.sv": "top_svh.sv"},
        {"inc/body.svh": "flop.inc"},
        ChangeSet(changed=["inc/body.svh"]),
        {"inc/body.svh": "changed", "top.sv": "include 'body.svh' now resolvable"},
        0,
        1,
    ),
    "listed-nested-created": _Uh(
        {"list.f": "list_nested.f", "top.sv": "top_outer_svh.sv", "inc/outer.svh": "outer.svh"},
        {"inc/body.svh": "flop.inc"},
        ChangeSet(changed=["inc/body.svh"]),
        {
            "inc/body.svh": "changed",
            "inc/outer.svh": "include 'body.svh' now resolvable",
            "top.sv": "include 'body.svh' now resolvable",
        },
        0,
        1,
    ),
    "listed-first-edited": _Uh(
        {"list.f": "list_first.f", "top.sv": "top_svh.sv", "inc/body.svh": "sync.inc"},
        {"inc/body.svh": "flop.inc"},
        ChangeSet(changed=["inc/body.svh"]),
        {"inc/body.svh": "changed", "top.sv": "includes inc/body.svh"},
        0,
        1,
    ),
    "listed-first-removed": _Uh(
        {"list.f": "list_first.f", "top.sv": "top_svh.sv", "inc/body.svh": "flop.inc"},
        {"inc/body.svh": None},
        ChangeSet(removed=["inc/body.svh"]),
        {"inc/body.svh": "removed", "top.sv": "includes inc/body.svh"},
        1,
        0,
    ),
    # #535: a new file is found before the one in use, and the include names it
    # by a macro, which the include-aware order of files (#443) cannot read.
    "macro-name-found-earlier": _Uh(
        {"rtl/top.sv": "top_hdr.sv", "inc/body.svh": "sync.inc"},
        {"rtl/body.svh": "flop.inc"},
        ChangeSet(added=["rtl/body.svh"]),
        {
            "rtl/body.svh": "added",
            "rtl/top.sv": "include 'body.svh' now reads rtl/body.svh",
        },
        0,
        1,
    ),
    "macro-name-of-an-earlier-file": _Uh(
        {
            "rtl/a.sv": "define_hdr.sv",
            "rtl/top.sv": "top_hdr_elsewhere.sv",
            "inc/body.svh": "sync.inc",
        },
        {"rtl/body.svh": "flop.inc"},
        ChangeSet(added=["rtl/body.svh"]),
        {
            "rtl/body.svh": "added",
            "rtl/top.sv": "include 'body.svh' now reads rtl/body.svh",
        },
        0,
        1,
    ),
    "macro-name-in-a-header": _Uh(
        {
            "rtl/top.sv": "top_hdr_outer.sv",
            "outer/outer_hdr.svh": "outer_hdr.svh",
            "vendor/body.svh": "sync.inc",
        },
        {"outer/body.svh": "flop.inc"},
        ChangeSet(added=["outer/body.svh"]),
        {
            "outer/body.svh": "added",
            "rtl/top.sv": "include 'body.svh' now reads outer/body.svh",
            "vendor/body.svh": "no longer included",
        },
        0,
        1,
    ),
    "macro-name-first-removed": _Uh(
        {"rtl/top.sv": "top_hdr.sv", "rtl/body.svh": "flop.inc", "inc/body.svh": "sync.inc"},
        {"rtl/body.svh": None},
        ChangeSet(removed=["rtl/body.svh"]),
        {"rtl/top.sv": "includes rtl/body.svh"},
        1,
        0,
    ),
    "macro-name-created": _Uh(
        {"rtl/top.sv": "top_hdr.sv"},
        {"rtl/body.svh": "flop.inc"},
        ChangeSet(added=["rtl/body.svh"]),
        {
            "rtl/body.svh": "added",
            "rtl/top.sv": "include 'body.svh' now resolvable",
        },
        0,
        1,
    ),
    "macro-name-unrelated-added": _Uh(
        {"rtl/top.sv": "top_hdr.sv", "inc/body.svh": "sync.inc"},
        {"rtl/other.svh": "other.svh"},
        ChangeSet(added=["rtl/other.svh"]),
        {"rtl/other.svh": "added"},
        0,
        0,
    ),
    "macro-name-added-later-in-the-search": _Uh(
        {"rtl/top.sv": "top_hdr.sv", "rtl/body.svh": "sync.inc"},
        {"inc/body.svh": "flop.inc"},
        ChangeSet(added=["inc/body.svh"]),
        {"inc/body.svh": "added"},
        0,
        0,
    ),
    "literal-found-earlier": _Uh(  # the control
        {"rtl/top.sv": "top_svh.sv", "inc/body.svh": "sync.inc"},
        {"rtl/body.svh": "flop.inc"},
        ChangeSet(added=["rtl/body.svh"]),
        {
            "inc/body.svh": "include order changed",
            "rtl/body.svh": "added",
            "rtl/top.sv": "includes inc/body.svh",
        },
        0,
        1,
    ),
}


@pytest.mark.parametrize("name", list(_UH_CASES))
def test_incremental_matches_full_after_an_edit_of_an_unlisted_header(
    tmp_path: Path, fixtures_dir: Path, name: str
) -> None:
    case = _UH_CASES[name]
    _uh_write(tmp_path, fixtures_dir, dict(case.files))
    filelists = [tmp_path / "list.f"] if "list.f" in case.files else []

    def options() -> BuildOptions:
        return BuildOptions(
            filelists=filelists, exclude=list(case.exclude), bounded_link=_BOUNDED_LINK
        )

    db = default_db_path(tmp_path)
    run_build(tmp_path, options=options())
    assert len(_unsynchronized(tmp_path)) == case.before
    assert scan_changes(tmp_path, db, options()) == ChangeSet()
    assert run_update(tmp_path, options=options()).up_to_date

    _uh_write(tmp_path, fixtures_dir, case.edit)
    assert scan_changes(tmp_path, db, options()) == case.changes
    report = run_update(tmp_path, options=options())
    assert (report.reparsed, report.full_rebuild_reason) == (case.reparsed, None)
    assert len(_unsynchronized(tmp_path)) == case.after
    assert scan_changes(tmp_path, db, options()) == ChangeSet()
    updated = _tables(tmp_path)
    assert run_update(tmp_path, options=options()).up_to_date
    run_build(tmp_path, options=options())
    assert updated == _tables(tmp_path)


def test_a_listed_header_that_is_removed_and_comes_back(tmp_path: Path, fixtures_dir: Path) -> None:
    """#534: after the ``update`` in between, the header is one never read."""
    header = "inc/body.svh"
    files = {"list.f": "list_first.f", "top.sv": "top_svh.sv", header: "flop.inc"}
    _uh_write(tmp_path, fixtures_dir, dict(files))
    options = BuildOptions(filelists=[tmp_path / "list.f"], bounded_link=_BOUNDED_LINK)
    run_build(tmp_path, options=options)
    built = _tables(tmp_path)
    _uh_write(tmp_path, fixtures_dir, {header: None})
    run_update(tmp_path, options=options)
    assert _unsynchronized(tmp_path) == set()
    _uh_write(tmp_path, fixtures_dir, {header: "flop.inc"})
    report = run_update(tmp_path, options=options)
    assert report.reparsed == {header: "changed", "top.sv": "include 'body.svh' now resolvable"}
    assert len(_unsynchronized(tmp_path)) == 1
    assert _tables(tmp_path) == built


def test_update_of_a_header_outside_the_root(tmp_path: Path, fixtures_dir: Path) -> None:
    """#543: a header of an ``--incdir`` beside the build root."""
    root, vendor = tmp_path / "rtl", tmp_path / "vendor"
    _uh_write(root, fixtures_dir, {"top.sv": "top_inc.sv", "../vendor/body.inc": "sync.inc"})
    options = BuildOptions(incdirs=[vendor], bounded_link=_BOUNDED_LINK)
    run_build(root, options=options)
    _uh_write(vendor, fixtures_dir, {"body.inc": "flop.inc"})
    changes = scan_changes(root, default_db_path(root), options)
    assert changes == ChangeSet(changed=["../vendor/body.inc"])
    report = run_update(root, options=options)
    assert report.reparsed == {"top.sv": "includes ../vendor/body.inc"}
    updated = _tables(root)
    run_build(root, options=options)
    assert updated == _tables(root)
    assert len(_unsynchronized(root)) == 1


def test_update_records_the_headers_of_an_older_database_once(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#543: a database from before does not tell what an include read, so the
    files with one are parsed again, also with no change; others are not."""
    _uh_write(tmp_path, fixtures_dir, {"top.sv": "top_inc.sv", "body.inc": "sync.inc"})
    (tmp_path / "missing.sv").write_text('`include "no.svh"\nmodule missing;\nendmodule\n')
    (tmp_path / "other.sv").write_text("module other;\nendmodule\n")
    run_build(tmp_path)
    with contextlib.closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
        conn.execute(
            "UPDATE file_irs SET macro_deps = json_remove(macro_deps, '$.includes', '$.headers') "
            "WHERE json_extract(macro_deps, '$.includes') IS NOT NULL"
        )
    _uh_write(tmp_path, fixtures_dir, {"body.inc": "flop.inc"})
    report = _update_report(tmp_path)
    why = "included files not recorded"
    assert (report.reparsed, report.full_rebuild_reason) == (
        {"missing.sv": why, "top.sv": why},
        None,
    )
    assert len(_unsynchronized(tmp_path)) == 1
    updated = _tables(tmp_path)
    assert _update_report(tmp_path).up_to_date
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


def test_update_sees_a_header_edited_while_the_build_ran(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#543: the hash is of the text that was parsed, not of the file later."""
    _uh_write(tmp_path, fixtures_dir, {"top.sv": "top_inc.sv", "body.inc": "sync.inc"})
    preprocess = Preprocessor.preprocess

    def then_edit(self: Preprocessor, path: Path, text: str | None = None) -> PreprocessedFile:
        result = preprocess(self, path, text)
        _uh_write(tmp_path, fixtures_dir, {"body.inc": "flop.inc"})
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Preprocessor, "preprocess", then_edit)
        run_build(tmp_path)
    assert _unsynchronized(tmp_path) == set()
    assert _update_report(tmp_path).reparsed == {"top.sv": "includes body.inc"}
    assert len(_unsynchronized(tmp_path)) == 1


def test_update_with_a_macro_named_fallback(tmp_path: Path) -> None:
    """The record of the macros a file reads was taken for the one of its
    fallback texts (#484): every update failed with ``KeyError: 'fallback'``."""
    (tmp_path / "a.sv").write_text("`ifdef fallback\nmodule a;\nendmodule\n`endif\n")
    run_build(tmp_path)
    (tmp_path / "b.sv").write_text("module b;\nendmodule\n")
    assert _update_report(tmp_path).reparsed == {"b.sv": "added"}
    updated = _tables(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #520: port connections that are expressions ----------------------------

_PORT_SV = "cap u (.cb(cb), .d(a_q), .q(q));"
_PORT_VHDL = "u : entity work.cap port map (cb => cb, d => a_q, q => q);"


@pytest.mark.parametrize(
    ("name", "old", "new", "before", "after"),
    [
        ("top.sv", _PORT_SV, "cap u (.cb(cb), .d(~a_q), .q(q));", (1, 0), (1, 0)),
        ("top.sv", _PORT_SV, "sync u (cb, {v[1]}, q);", (1, 0), (1, 0)),
        ("top.sv", _PORT_SV, "sync u (cb, en & d, q);", (1, 0), (0, 0)),
        ("top.sv", _PORT_SV, "rcap u (cb, !r_q, 1'b1, q);", (1, 0), (1, 1)),
        (
            "top.sv",
            _PORT_SV,
            "src u (ca, d, {x, y}); always_ff @(posedge cb) q <= x;",
            (1, 0),
            (1, 0),
        ),
        ("top.vhd", _PORT_VHDL, _PORT_VHDL.replace("a_q", "not a_q"), (1, 0), (1, 0)),
        ("top.vhd", _PORT_VHDL, _PORT_VHDL.replace("a_q", "s.a"), (1, 0), (1, 0)),
        ("top.vhd", _PORT_VHDL, _PORT_VHDL.replace("a_q", "not en"), (1, 0), (0, 0)),
    ],
    ids=["inverted", "bit", "no_register", "reset", "output", "vhdl", "vhdl_record", "vhdl_none"],
)
@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
def test_incremental_matches_full_port_expressions(
    tmp_path: Path,
    fixtures_dir: Path,
    name: str,
    old: str,
    new: str,
    before: tuple[int, int],
    after: tuple[int, int],
    back: bool,
) -> None:
    """#520: update == build when a connection becomes an expression, or a name
    again, whose module is in a file the edit does not touch."""

    def counts() -> tuple[int, int]:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return payload["cdc_suspect_count"], payload.get("rdc_count", 0)

    for source in {"cells.sv", name}:
        shutil.copy(fixtures_dir / "port_expression" / source, tmp_path)
    if back:
        _replace(tmp_path, name, old, new)
        old, new, before, after = new, old, after, before
    run_build(tmp_path)
    assert counts() == before
    _replace(tmp_path, name, old, new)
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert counts() == after
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
def test_incremental_matches_full_package_constant_select(
    tmp_path: Path, fixtures_dir: Path, back: bool
) -> None:
    """#520: `v[sel_pkg::BIT]` is wiring, of one bit (#587), for an update as for a build."""

    def verdicts() -> list[str]:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return [(e["synchronizer"] or {"kind": e["why"]})["kind"] for e in payload["cdc_suspects"]]

    for source in ("cells.sv", "top.sv"):
        shutil.copy(fixtures_dir / "port_expression" / source, tmp_path)
    edits = [_PORT_SV, "sync u (cb, v[sel_pkg::BIT], q);"]
    expected = [["no_synchronizer"], ["n_flop"]]
    if back:
        _replace(tmp_path, "top.sv", *edits)
        edits.reverse()
        expected.reverse()
    run_build(tmp_path)
    assert verdicts() == expected[0]
    _replace(tmp_path, "top.sv", *edits)
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert verdicts() == expected[1]
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


def test_incremental_matches_full_port_expression_cells(tmp_path: Path, fixtures_dir: Path) -> None:
    """#520: a port becomes an output, or goes away, in the file of the module;
    the expression on it is in one the edit does not touch."""
    for source in ("cells.sv", "forms.sv"):
        shutil.copy(fixtures_dir / "port_expression" / source, tmp_path)
    run_build(tmp_path)
    for old, new in (
        ("input logic ca, d, output logic [1:0] q);", "input logic ca, d, inout logic [1:0] q);"),
        ("input logic cb, input logic [1:0] d,", "input logic cb, input logic [1:0] e, d,"),
        ("module sync (input logic cb, d,", "module sync (input logic cb, output logic d,"),
        ("module rcap (", "module rcap_old ("),
    ):
        _replace(tmp_path, "cells.sv", old, new)
        _update(tmp_path)
        updated = _tables(tmp_path)
        run_build(tmp_path)
        assert updated == _tables(tmp_path), new


# -- #574: selects in VHDL port maps ---------------------------------------

_SELECT_MAP = "u : entity work.sync port map (c => cb, d => q(1), q => r);"


@pytest.mark.parametrize(
    ("old", "new", "before", "after"),
    [
        (_SELECT_MAP, _SELECT_MAP.replace("q(1)", "w"), "n_flop", None),
        (_SELECT_MAP, _SELECT_MAP.replace("q(1)", "q(idx)"), "n_flop", "logic_before_sync"),
        (_SELECT_MAP, _SELECT_MAP.replace("q(1)", "f(1)"), "n_flop", None),
        (
            _SELECT_MAP,
            f"g : for i in 0 to 3 generate {_SELECT_MAP.replace('q(1)', 'q(i)')} end generate;",
            "n_flop",
            "multi_bit_n_flop",
        ),
        # Only the declaration changes: the name is another thing.
        ("signal q, o, v, rst :", "signal o, v, rst :", "n_flop", "unknown"),
        ("idx : in integer;", "\\idx\\ : in integer;", "n_flop", "n_flop"),
    ],
    ids=["name", "run_time", "function", "loop", "undeclared", "index"],
)
@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
def test_incremental_matches_full_vhdl_port_selects(
    tmp_path: Path,
    fixtures_dir: Path,
    old: str,
    new: str,
    before: str | None,
    after: str | None,
    back: bool,
) -> None:
    """#574: update == build when a VHDL select on a port comes or goes."""

    def verdict() -> str | None:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        kinds = {
            (e["synchronizer"] or {"kind": e.get("why")})["kind"]
            for e in payload["cdc_suspects"]
            if e["signal_name"] == "d"
        }
        assert len(kinds) <= 1
        return next(iter(kinds), None)

    shutil.copy(fixtures_dir / "port_expression" / "selects.vhd", tmp_path)
    if back:
        _replace(tmp_path, "selects.vhd", old, new)
        old, new, before, after = new, old, after, before
    run_build(tmp_path)
    assert verdict() == before
    _replace(tmp_path, "selects.vhd", old, new)
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert verdict() == after
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize("assigned", [False, True], ids=["port", "assigned"])
@pytest.mark.parametrize("actual", ["q(K)", "q(K - 1)", "q(L)", "not q(K)", "x", "not x"])
@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("K : integer := 2", "K : integer := 1"),
        ("K : integer := 2", "K2 : integer := 2"),
        ("L : integer := K", "L : integer := 0"),
        ("alias x : std_logic is ps;", "signal x : std_logic;"),
    ],
    ids=["value", "gone", "another", "alias"],
)
def test_incremental_matches_full_vhdl_port_constants(
    tmp_path: Path, fixtures_dir: Path, actual: str, old: str, new: str, assigned: bool
) -> None:
    """#803: what an actual names changes in a package of another file."""
    shutil.copy(fixtures_dir / "port_expression" / "selects.vhd", tmp_path)
    (tmp_path / "pk.vhd").write_text(
        "library ieee; use ieee.std_logic_1164.all;\npackage pk is\n  signal ps : std_logic;\n"
        "  constant K : integer := 2;\n  constant L : integer := K;\n"
        "  alias x : std_logic is ps;\nend package;\n"
    )
    form = _SELECT_MAP.replace("q(1)", "w") if assigned else _SELECT_MAP.replace("q(1)", actual)
    form = f"w <= {actual}; {form}" if assigned else form
    _replace(tmp_path, "selects.vhd", _SELECT_MAP, form)
    _replace(tmp_path, "selects.vhd", "entity top is", "use work.pk.all;\nentity top is")
    run_build(tmp_path)
    for before, after in ((old, new), (new, old)):
        _replace(tmp_path, "pk.vhd", before, after)
        _update(tmp_path)
        updated = _tables(tmp_path)
        run_build(tmp_path)
        assert updated == _tables(tmp_path)


# -- #606: an inverter in front of a synchronizer -----------------------------

_INV_SV = "sync u (.c(cb), .d(~a_q), .q(q));"
_INV_ASSIGN = "assign n = ~a_q; sync u (.c(cb), .d(n), .q(q));"
_INV_STAGE = "logic m; always_ff @(posedge cb) begin m <= ~a_q; q <= ~m; end"
_INV_CELL = "INVX1 g (a_q, n); sync u (.c(cb), .d(n), .q(q));"


@pytest.mark.parametrize(
    ("body", "old", "new", "verdict"),
    [
        (_INV_SV, "~a_q", "~a_q & b_q", "logic_before_sync"),
        (_INV_ASSIGN, "n = ~a_q", "n = ~a_q & b_q", "logic_before_sync"),
        (_INV_STAGE, "m <= ~a_q", "m <= ~a_q & b_q", "logic_in_chain"),
        (_INV_STAGE, "q <= ~m", "q <= ~m & e", "logic_in_chain"),
        (_INV_CELL, "assign Y = ~A;", 'assign Y = ~A & $test$plusargs("x");', "logic_before_sync"),
        (_INV_SV, "~a_q", "a_q", "n_flop"),
        (_INV_SV, "~a_q", "!v[1]", "n_flop"),
        ("sync u (.c(cb), .d(!v), .q(q));", "[3:0] v, g_q", "v; logic [3:0] g_q", None),
        (None, "not a", "not a and b", "logic_in_chain"),
    ],
    ids=["port", "assign", "first", "second", "cell", "copy", "bit", "width", "vhdl"],
)
@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
def test_incremental_matches_full_inverter(
    tmp_path: Path,
    fixtures_dir: Path,
    body: str | None,
    old: str,
    new: str,
    verdict: str | None,
    back: bool,
) -> None:
    """#606: update == build when logic joins an inverter, or leaves it."""

    def verdicts() -> set[str]:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return {
            (e["synchronizer"] or {"kind": e.get("why")})["kind"] for e in payload["cdc_suspects"]
        }

    name = "top.vhd" if body is None else "top.sv"
    shutil.copy(fixtures_dir / "cdc_inverter" / name, tmp_path)
    if body is not None:
        # The cells in a file of their own, so that an edit leaves one alone.
        cells, top = (tmp_path / name).read_text().split("module top (")
        (tmp_path / "cells.sv").write_text(cells)
        (tmp_path / name).write_text("module top (" + top.replace(_INV_SV, body))
        if old in cells:
            name = "cells.sv"
    # `!v` of a bus is logic; of one bit it is an inverter.
    expected = [{"n_flop"}, {verdict}] if verdict else [{"logic_before_sync"}, {"n_flop"}]
    if back:
        _replace(tmp_path, name, old, new)
        old, new = new, old
        expected.reverse()
    run_build(tmp_path)
    assert verdicts() == expected[0]
    _replace(tmp_path, name, old, new)
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert verdicts() == expected[1]
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- reads that hid a crossing --------------------------------------------------

_MEMBER = "always_ff @(posedge cb) q <= (s.a);"
_RESET_FF = "  always_ff @(posedge cb or negedge r_q[0]) if (!r_q[0]) q <= 1'b0; else q <= d;\n"
_RESET_PORTS = (
    "  ff u_bus (.cb(cb), .rst_n(bus_q[1]), .d(d), .q(y));\n"
    "  ff_bus u_part (.cb(cb), .rst_n(bus_q), .d(d), .q(z));\n"
)
_RESET_PORT = "  ff u (.cb(cb), .rst_n(n), .d(d), .q(q));\n"

#: ``(fixture, body or None, old, new, verdicts before, after)``: the line of the
#: fixture the tests edit replaced by the body, then the edit *old* -> *new*.
_HIDDEN_CASES = {
    # #620: a member the grammar takes for a method.
    "member": ("cdc_member/top.sv", None, "(s.a)", "(d)", {"no_synchronizer"}, set()),
    "member_logic": (
        "cdc_member/top.sv", None, "(s.a)", "(s.a & d)", {"no_synchronizer"}, {"logic_in_chain"},
    ),
    "member_port": (
        "cdc_member/top.sv", (_MEMBER, "sync u (.cb(cb), .d(d), .q(q));"), ".d(d)", ".d((s.a))",
        set(), {"multi_bit_n_flop"},
    ),
    # #622: a bit of a register as the reset, in a process and on a port.
    "reset_bit": (
        "cdc_reset_bit/top.sv", (_RESET_PORTS, ""), "negedge r_q[0]) if (!r_q[0])",
        "negedge arst_n) if (!arst_n)", {"no_synchronizer"}, set(),
    ),
    "reset_bit_logic": (
        "cdc_reset_bit/top.sv", (_RESET_PORTS, ""), "(!r_q[0]) q <= 1'b0; else q",
        "(!r_q[0]) q <= 1'b0; else if (r_q[1]) q", {"no_synchronizer"}, {"logic_in_chain"},
    ),
    "reset_bit_port": (
        "cdc_reset_bit/top.sv", (_RESET_FF + _RESET_PORTS, _RESET_PORT),
        ".rst_n(n)", ".rst_n(r_q[0])", set(), {"no_synchronizer"},
    ),
    # #631: the clock is the edge the body does not read.
    "async_control": (
        "cdc_async_control/top.sv", None, "if (!en_q || i) q <= 0; else q <= a_q;",
        "q <= a_q;", {"no_synchronizer"}, set(),
    ),
    "async_control_read": (
        "cdc_async_control/top.sv", ("if (!en_q || i) q <= 0; else q <= a_q;", "q <= a_q;"),
        "en_q) q <= a_q;", "en_q) if (!en_q || i) q <= 0; else q <= a_q;", set(),
        {"no_synchronizer"},
    ),
    # #641: a register read as data that is a reset, too, or drives another.
    "reset_data": (
        "cdc_reset_data/top.sv", None, "c = a_q & e;", "c = e;", {"logic_before_sync"}, set(),
    ),
    "reset_tree": (
        "cdc_reset_data/top.sv",
        ("assign c = a_q & e;", "assign r2 = a_q & e; assign c = r2;"
         " always_ff @(posedge ca or negedge r2) if (!r2) y <= 0; else y <= e;"),
        "assign c = r2;", "assign c = a_q;", set(), {"no_synchronizer"},
    ),
    # #651: a buffer on a reset and on data, which another instance or the only
    # reset flop makes a shared one.
    "shared_buffer": (
        "cdc_shared_reset_buffer/top.sv", None, ".i(x), .o(w)", ".i(e), .o(w)",
        {"logic_before_sync"}, set(),
    ),
    "shared_buffer_reset": (
        "cdc_shared_reset_buffer/top.sv", ("bf u1(.i(r_q), .o(rb));", "bf u1(.i(x), .o(rb));"),
        "bf u2(.i(x), .o(w));", "assign w = rb;", {"logic_before_sync"}, set(),
    ),
    # #656: an edit of one use of a synchronizer cell changes its verdict only.
    "shared_synchronizer": (
        "cdc_shared_synchronizer/top.sv", None, "b_q & e", "b_q",
        {"n_flop", "logic_before_sync"}, {"n_flop"},
    ),
    "shared_flop": (
        "cdc_shared_synchronizer/top.sv",
        ("sync2 u1(.ck(cb), .d(a_q), .q(w1));\n  sync2 u2(.ck(cb), .d(b_q & e), .q(w2));",
         "sync1 u1(.ck(cb), .d(a_q), .q(w1));\n  sync1 u2(.ck(cb), .d(b_q), .q(w2));"),
        "assign y2 = w2;", "always_ff @(posedge cb) y2 <= w2;",
        {"n_flop", "no_synchronizer"}, {"n_flop"},
    ),
    "shared_synchronizer_use": (
        "cdc_shared_synchronizer/top.sv", ("b_q & e", "b_q"), "assign y2 = w2;",
        "sync2 u3(.ck(cb), .d(a_q | b_q), .q(y2));", {"n_flop"}, {"n_flop", "logic_before_sync"},
    ),
    "shared_synchronizer_in_block": (
        "cdc_shared_synchronizer/blocks.sv", ("a_q & e", "a_q"),
        "always_ff @(posedge cb) a_q <= d;", "assign a_q = r | e;",
        {"n_flop", "logic_before_sync"}, {"n_flop", "logic_before_sync"},
    ),
    # #685: logic behind the first flop of a cell on one bit of a vector.
    "synchronizer_bits": (
        "cdc_synchronizer_bits/top.sv", None, "z <= ov[0] & pe;", "z <= ov[0];",
        {"n_flop", "logic_in_chain", "no_synchronizer"},
        {"n_flop", "logic_in_chain", "no_synchronizer"},
    ),
    "synchronizer_bits_enable": (
        "cdc_synchronizer_bits/top.sv", None, "if (en[1])", "if (en[0])",
        {"n_flop", "logic_in_chain", "no_synchronizer"}, {"n_flop", "logic_in_chain", "handshake"},
    ),
    # #688: a bit of a clock register read as data, the clock bit and another one.
    "clock_register_bit": (
        "cdc_clock_register_bit/top.sv", ("sub u(.v(h), .d(d), .q(y));", ""),
        "always_ff @(posedge g[1]) z <= g[2];", "always_ff @(posedge g[e]) z <= g[2];",
        {"no_synchronizer"}, set(),
    ),
    # #658: a buffer on a clock and on data, which has no plain net on a port.
    "shared_clock_buffer": (
        "cdc_shared_clock_buffer/top.sv", None, ".i(a_q & e)", ".i(d & e)",
        {"logic_before_sync"}, set(),
    ),
    "shared_clock_buffer_clock": (
        "cdc_shared_clock_buffer/top.sv", None, "bf u1(.i(cb), .o(k));", "assign k = ca;",
        {"logic_before_sync"}, set(),
    ),
    # #646: a VHDL clock edge without an edge function, and a test of data.
    "vhdl_event": (
        "vhdl_classic_edge/top.vhd", None, "if cb'event and cb = '1' then", "if cb = '1' then",
        {"no_synchronizer"}, set(),
    ),
    "vhdl_wait": (
        "vhdl_classic_edge/top.vhd",
        ("(cb) begin if cb'event and cb = '1' then q <= a_q; end if;",
         "begin wait until cb = '1'; q <= a_q;"),
        "cb = '1';", "cb = '1' for 5 ns;", {"no_synchronizer"}, set(),
    ),
    # #625: the second bit gates the launching clock, or the capturing one.
    "element_gate": (
        "cdc_element_clock/top.sv", None, ".ck(ca), .en(g_en)", ".ck(cb), .en(g_en)",
        {"n_flop"}, {"multi_bit_n_flop"},
    ),
    "element_mux": (
        "cdc_element_clock/top.sv", (".ck(ca), .en(g_en), .g(g));", ".ck(h), .en(g_en), .g(g));"
        " assign h = d ? ca : cc; logic z; always_ff @(posedge h) z <= d;"),
        "ca : cc", "ca : cb", {"n_flop"}, {"multi_bit_n_flop"},
    ),
    # #624: a VHDL signal named like a library's object, a selected assignment.
    "vhdl_name": (
        "vhdl_library_names/top.vhd", None, "m <= error;", "m <= en;", {"no_synchronizer"}, set(),
    ),
    "vhdl_declared": (
        "vhdl_library_names/top.vhd", ("m <= error;", "m <= en;"),
        "error : std_logic;", "read : std_logic;", set(), set(),
    ),
    "vhdl_select": (
        "vhdl_library_names/top.vhd",
        ("m <= error;", "with en select m <= d when '1', '0' when others;"),
        "m <= d when", "m <= error when", set(), {"logic_before_sync"},
    ),
    # #621: a bus that holds a bit or shifts it, directly and through a net.
    "hold": (
        "cdc_hold/top.sv", ("if (en) q <= a_q; else q <= q;", "s <= {s[1], a_q};"),
        "s[1]", "s[0]", {"no_synchronizer"}, {"n_flop"},
    ),
    "hold_net": (
        "cdc_hold/top.sv",
        ("if (en) q <= a_q; else q <= q;", "if (en) s[0] <= a_q; else s <= t; assign t = s;"),
        "t = s;", "t = {s[0], a_q};", {"no_synchronizer"}, {"n_flop", "logic_in_chain"},
    ),
    # #623: the index of an `assign` target, a constant or a register.
    "index_target": (
        "cdc_index_target/top.sv", None, "assign w[i]", "assign w[K]",
        {"logic_before_sync"}, set(),
    ),
    "index_member": (
        "cdc_index_target/top.sv", ("assign w[i] = e;", "assign n = sa[K].a;"),
        "sa[K].a", "sa[i].a", set(), {"logic_before_sync"},
    ),
}  # fmt: skip


@pytest.mark.parametrize("case", _HIDDEN_CASES)
@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
def test_incremental_matches_full_hidden_crossing(
    tmp_path: Path, fixtures_dir: Path, case: str, back: bool
) -> None:
    """update == build when an edit makes such a crossing or takes it away."""
    fixture, body, old, new, before, after = _HIDDEN_CASES[case]

    def verdicts() -> set[str]:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return {
            (e["synchronizer"] or {"kind": e.get("why")})["kind"]
            for e in payload.get("cdc_suspects", [])
        }

    name = Path(fixture).name
    shutil.copy(fixtures_dir / fixture, tmp_path)
    if body is not None:
        _replace(tmp_path, name, *body)
    if back:
        _replace(tmp_path, name, old, new)
        old, new, before, after = new, old, after, before
    run_build(tmp_path)
    assert verdicts() == before
    _replace(tmp_path, name, old, new)
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert verdicts() == after
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #538: `undefineall in an earlier file ------------------------------------

_UA_FILES = {
    "a_cfg.sv": "`define ALT\n`define W 2\n",
    "b_mid.sv": "module mid;\nendmodule\n",
    "c_far.sv": "module far(output logic [`W-1:0] o);\nendmodule\n",
}
_UA_ALL = "`undefineall\n"
_UA_SKIPPED = "`ifdef Q\n`undefineall\n`endif\n"


@pytest.mark.parametrize("defines", [[], ["ALT"], ["Q"]], ids=["none", "ALT", "Q"])
@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("b_mid.sv", "endmodule\n", "endmodule\n" + _UA_ALL),
        ("b_mid.sv", "endmodule\n", "endmodule\n" + _UA_SKIPPED),
        ("a_cfg.sv", "`define W 2\n", "`define W 2\n" + _UA_ALL),
        ("a_cfg.sv", "`define ALT\n", _UA_ALL + "`define ALT\n"),
        ("top.sv", "`undefineall\n", ""),
    ],
    ids=["own-file", "skipped", "behind", "before", "reader"],
)
@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
@pytest.mark.parametrize("kept", [False, True], ids=["reads", "undefineall-too"])
def test_incremental_matches_full_undefineall(
    tmp_path: Path,
    fixtures_dir: Path,
    name: str,
    old: str,
    new: str,
    back: bool,
    kept: bool,
    defines: list[str],
) -> None:
    """#538: update == build when a file gains or loses `` `undefineall ``, with
    files behind it that are not edited: one that tests a macro, one that uses
    one, and *kept*, one that has an `` `undefineall `` itself, whose replay has
    to act on the macros of the new table."""
    for file, text in _UA_FILES.items():
        (tmp_path / file).write_text(text)
    text = (fixtures_dir / "undefineall" / "top.sv").read_text()
    (tmp_path / "top.sv").write_text(
        text if kept or name == "top.sv" else text.replace(_UA_ALL, "")
    )
    (tmp_path / "z_last.sv").write_text("`ifdef ALT\nmodule alt;\nendmodule\n`endif\n")
    if back:
        _replace(tmp_path, name, old, new)
        old, new = new, old
        if not old:  # put the line back in front of the module
            old, new = "module top", _UA_ALL + "module top"
    options = BuildOptions(defines=dict.fromkeys(defines), bounded_link=_BOUNDED_LINK)
    run_build(tmp_path, options=options)
    _replace(tmp_path, name, old, new)
    report = run_update(tmp_path, options=options)
    assert report.full_rebuild_reason is None
    updated = _tables(tmp_path)
    run_build(tmp_path, options=options)
    assert updated == _tables(tmp_path)


def test_update_lists_the_crossing_an_undefineall_uncovers(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    (tmp_path / "a_cfg.sv").write_text("`define ALT\n")
    top = (fixtures_dir / "undefineall" / "top.sv").read_text().replace(_UA_ALL, "")
    (tmp_path / "top.sv").write_text(top)

    def crossings() -> list[str]:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return [e["signal_name"] for e in payload["cdc_suspects"]]

    run_build(tmp_path)
    assert crossings() == []
    (tmp_path / "a_cfg.sv").write_text("`define ALT\n" + _UA_ALL)
    _update(tmp_path)
    assert crossings() == ["a_q"]
    (tmp_path / "a_cfg.sv").write_text("`define ALT\n")
    _update(tmp_path)
    assert crossings() == []


# -- #629: user-defined primitives ----------------------------------------------

_UDP_FF = """primitive cell_x(q, d, ck); output q; reg q; input d, ck;
table 0 r:?:0; 1 r:?:1; ? f:?:-; * ?:?:-; endtable endprimitive
"""
_UDP_LOGIC = """primitive cell_x(q, d, ck); output q; input d, ck;
table 0 ?:0; 1 0:0; 1 1:1; endtable endprimitive
"""
_UDP_MODULE = "module cell_x(output logic q, input d, ck); assign q = d; endmodule\n"
_UDP_TOP = """module top(input logic ca, cb, d, output logic q);
  logic a_q; wire w;
  always_ff @(posedge ca) a_q <= d;
  cell_x u(w, a_q, cb);
  always_ff @(posedge cb) q <= w;
endmodule
module bystander(input logic a, output logic b); other v(b, a, a); endmodule
"""
_UDP_FILES: dict[str, dict[str, str]] = {
    "none": {},
    "flop": {"u.v": _UDP_FF},
    "logic": {"u.v": _UDP_LOGIC},
    "module": {"u.v": _UDP_MODULE},
    "renamed": {"u.v": _UDP_FF.replace("cell_x", "other")},
    "twice": {"u.v": _UDP_FF, "u2.v": _UDP_FF},
    "differing": {"u.v": _UDP_FF, "u2.v": _UDP_LOGIC},
    "both": {"u.v": _UDP_FF, "u2.v": _UDP_MODULE},
    "header": {"u.vh": _UDP_FF, "u.v": '`include "u.vh"\n', "u2.v": '`include "u.vh"\n'},
    "header-once": {"u.vh": _UDP_FF, "u2.v": '`include "u.vh"\n'},
    "header-unused": {"u.vh": _UDP_FF, "u2.v": "module lone; endmodule\n"},
    "defined": {"u.v": "`define SIM\n`ifdef SIM\n" + _UDP_FF + "`endif\n"},
    "conditional": {"u.v": "`ifdef SIM\n" + _UDP_FF + "`endif\n"},
}


def _put_udp_files(root: Path, files: dict[str, str]) -> None:
    for name in ("u.v", "u2.v", "u.vh"):
        if name in files:
            (root / name).write_text(files[name])
        else:
            (root / name).unlink(missing_ok=True)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        *((state, other) for state in _UDP_FILES for other in ("none", "flop") if state != other),
        ("none", "logic"),
        ("none", "both"),
        ("none", "header"),
        ("flop", "module"),
        ("flop", "logic"),
        ("flop", "both"),
        ("flop", "twice"),
        ("flop", "header"),
        ("header", "header-once"),
        ("header-once", "header-unused"),
        ("header-unused", "header"),
    ],
    ids="-to-".join,
)
def test_incremental_matches_full_primitives(tmp_path: Path, before: str, after: str) -> None:
    """The file of the instance does not change: only what its name is does."""
    (tmp_path / "top.sv").write_text(_UDP_TOP)
    _put_udp_files(tmp_path, _UDP_FILES[before])
    run_build(tmp_path)

    def crossings() -> list[str]:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return sorted(e["signal_name"] for e in payload["cdc_suspects"])

    _put_udp_files(tmp_path, _UDP_FILES[after])
    _update(tmp_path)
    updated, listed = _tables(tmp_path), crossings()
    run_build(tmp_path)
    assert (updated, listed) == (_tables(tmp_path), crossings())
    if after in ("flop", "logic", "header", "both"):
        assert listed == {"flop": ["a_q"], "header": ["a_q"], "logic": ["w"]}.get(after, listed)
        assert listed


@pytest.mark.parametrize("state", ["flop", "both", "header"])
def test_incremental_matches_full_an_instance_of_a_primitive(tmp_path: Path, state: str) -> None:
    """The file of the primitive does not change: the update reads what it does."""
    top = tmp_path / "top.sv"
    top.write_text(_UDP_TOP)
    _put_udp_files(tmp_path, _UDP_FILES[state])
    run_build(tmp_path)
    line = "cell_x u(w, a_q, cb);"
    for new in ("cell_x u(w, a_q, ~cb);", "assign w = a_q;", "cell_x (w, a_q, ca);", line):
        top.write_text(_UDP_TOP.replace(line, new))
        _update(tmp_path)
        updated = _tables(tmp_path)
        run_build(tmp_path)
        assert updated == _tables(tmp_path)


def test_only_the_instances_of_a_changed_primitive_are_parsed_again(tmp_path: Path) -> None:
    (tmp_path / "top.sv").write_text(_UDP_TOP)
    (tmp_path / "far.sv").write_text("module far(input a, output b); buf (b, a); endmodule\n")
    (tmp_path / "u.v").write_text(_UDP_FF)
    run_build(tmp_path)
    options = BuildOptions(bounded_link=_BOUNDED_LINK)
    (tmp_path / "u.v").write_text("// the same\n" + _UDP_FF)
    report = run_update(tmp_path, options=options)
    assert (sorted(report.reparsed), report.full_rebuild_reason) == (["u.v"], None)
    (tmp_path / "u.v").write_text(_UDP_LOGIC)
    report = run_update(tmp_path, options=options)
    assert report.full_rebuild_reason is None
    assert report.reparsed == {
        "top.sv": "has an instance of primitive cell_x",
        "u.v": "changed",
    }


def test_incremental_matches_full_a_primitive_in_a_header_of_the_instance(tmp_path: Path) -> None:
    (tmp_path / "u.vh").write_text(_UDP_FF)
    (tmp_path / "top.sv").write_text('`include "u.vh"\n' + _UDP_TOP)
    (tmp_path / "z.sv").write_text(_UDP_TOP.replace("top", "z"))
    run_build(tmp_path)
    for text in (_UDP_LOGIC, _UDP_FF, ""):
        (tmp_path / "u.vh").write_text(text)
        _update(tmp_path)
        updated = _tables(tmp_path)
        run_build(tmp_path)
        assert updated == _tables(tmp_path)


# -- #569: a bit select as the first positional connection ---------------------


@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
@pytest.mark.parametrize(
    ("file", "old", "new", "listed"),
    [
        ("top.sv", "cap u (q[2], cb);", "", (True, False)),
        ("top.sv", "cap u (q[2], cb);", "cap u (q[2], ca);", (True, False)),
        ("top.sv", "cap u (q[2], cb);", "two u (q[2], cb);", (True, False)),
        (
            "top.sv",
            "cap u (q[2], cb);",
            "cap #(2) u [1:0] (q[i], cb), v ({q[1]}, cb);",
            (True, True),
        ),
        ("cap.sv", "input logic d, c,", "input logic c, d,", (True, False)),
        ("cap.sv", "module cap ", "module other ", (True, False)),
    ],
    ids=["gone", "clock", "primitive", "form", "ports", "target"],
)
def test_incremental_matches_full_bit_select_instance(
    tmp_path: Path,
    fixtures_dir: Path,
    file: str,
    old: str,
    new: str,
    listed: tuple[bool, bool],
    back: bool,
) -> None:
    text = (fixtures_dir / "bit_select_instance" / "top.sv").read_text()
    cap, rest = text.split("primitive two")
    (tmp_path / "cap.sv").write_text(cap)
    (tmp_path / "top.sv").write_text("primitive two" + rest)

    def crossing() -> bool:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return "d" in {e["signal_name"] for e in payload["cdc_suspects"]}

    before = (tmp_path / file).read_text()
    assert before.count(old) == 1
    after = before.replace(old, new)
    if back:
        before, after, listed = after, before, listed[::-1]
        (tmp_path / file).write_text(before)
    run_build(tmp_path)
    assert crossing() is listed[0]
    (tmp_path / file).write_text(after)
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert crossing() is listed[1]
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #577: attributes in a positional connection list --------------------------


@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
@pytest.mark.parametrize(
    ("new", "listed"),
    [
        ("cap u (cb, a_q, q);", True),
        ("cap u (cb, (* k *) , q);", False),
        ("cap u (cb, a_q, (* k *) );", True),
        ("blank u ((* k *) , cb, a_q, q);", True),
        ("cap u (cb,\n`ifdef X\n (* k *) d,\n`else\n (* k *) a_q,\n`endif\n q);", True),
    ],
    ids=["none", "open", "last", "first", "ifdef"],
)
def test_incremental_matches_full_connection_attributes(
    tmp_path: Path, fixtures_dir: Path, new: str, listed: bool, back: bool
) -> None:
    cells, top = (fixtures_dir / "connection_attribute" / "top.sv").read_text().split("module top")
    (tmp_path / "cells.sv").write_text(cells)
    old = "cap u (cb, (* k *) a_q, q);"
    assert top.count(old) == 1
    texts = ["module top" + top, "module top" + top.replace(old, new)]
    expected = [True, listed]
    if back:
        texts.reverse()
        expected.reverse()

    def crossing() -> bool:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return [(e["signal_name"], e["confidence"]) for e in payload["cdc_suspects"]] == [
            ("d", 1.0)
        ]

    (tmp_path / "top.sv").write_text(texts[0])
    run_build(tmp_path)
    assert crossing() is expected[0]
    (tmp_path / "top.sv").write_text(texts[1])
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert crossing() is expected[1]
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #735: `ifdef branches of a list that end without a comma ------------------


@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
@pytest.mark.parametrize(
    ("file", "old", "new"),
    [
        ("top.sv", ".c(ca), .q, .d\n", ".c(ca), .d, .q(q)\n"),
        ("top.sv", ".c(ca), .q, .d\n", ".c(ca), .*\n"),
        ("top.sv", ".c(ca), .q, .d\n", "1'b0, ca, d, q\n"),
        ("top.sv", ".c(ca), .q, .d\n", ".c(ca), .q, .d,\n"),
        ("top.sv", "    c, d, q\n", "    .*\n"),
        ("dst.sv", "input logic t, input logic c\n", "input logic t, c\n"),
    ],
    ids=["paren", "wildcard", "ordered", "comma", "other", "header"],
)
def test_incremental_matches_full_branch_ends(
    tmp_path: Path, fixtures_dir: Path, file: str, old: str, new: str, back: bool
) -> None:
    """The crossing is listed before and after a change of the last connection."""
    dst, top = (fixtures_dir / "branch_ends" / "top.sv").read_text().split("module top")
    texts = {"dst.sv": dst, "top.sv": "module top" + top}
    for name, text in texts.items():
        (tmp_path / name).write_text(text)
    assert texts[file].count(old) == 1
    versions = [texts[file], texts[file].replace(old, new)]
    if back:
        versions.reverse()
    for number, text in enumerate(versions):
        (tmp_path / file).write_text(text)
        if number:
            _update(tmp_path)
        else:
            run_build(tmp_path)
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        if ".q, .d,\n" not in text:  # a comma too many is no valid list
            assert [e.get("only_with") for e in payload["cdc_suspects"]] == ["X"]
    updated = _tables(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #763: branches in front of the ports of an instance -----------------------


@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
@pytest.mark.parametrize(
    ("file", "old", "new"),
    [
        ("top.sv", "`ifdef FAST\n  one u_open (", "`ifdef FAST\n  two u_open ("),
        ("top.sv", "`ifdef FAST\n  one u_open (", "`ifdef WIDE\n  one u_open ("),
        ("top.sv", "    .c(cb), .d(a), .q(q[0])", "    .c(ca), .d(a), .q(q[0])"),
        ("top.sv", "`ifdef FAST\n  held\n`else\n  free\n`endif", "  held"),
        ("cells.sv", "  always_ff @(posedge c) q <= d;\nendmodule\n\nmodule two", "MOVED"),
        ("cells.sv", "module two ", "module other "),
    ],
    ids=["module", "macro", "port", "whole", "cell", "gone"],
)
def test_incremental_matches_full_instance_branches(
    tmp_path: Path, fixtures_dir: Path, file: str, old: str, new: str, back: bool
) -> None:
    src = fixtures_dir / "instance_branches"
    for path in sorted(src.iterdir()):
        shutil.copy(path, tmp_path / path.name)
    if new == "MOVED":
        new = "  logic m;\n  always_ff @(posedge c) {q, m} <= {m, d};\nendmodule\n\nmodule two"
    text = (src / file).read_text()
    assert text.count(old) == 1
    versions = [text, text.replace(old, new)]
    if back:
        versions.reverse()
    (tmp_path / file).write_text(versions[0])
    run_build(tmp_path)
    (tmp_path / file).write_text(versions[1])
    _update(tmp_path)
    updated = _tables(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #723: registers of one instance on the nets of another --------------------


@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("extra.sv", ".i1(b), .ra(a)", ".i1(a), .ra(a)"),
        ("extra.sv", ".i0(i0), .i1(o)", ".i0(o), .i1(i0)"),
        ("names.sv", "  m2 u2 (.c(cb), .d(d));\n", ""),
        ("names.sv", "s <= u1.rb", "s <= u0.rb"),
    ],
    ids=["port", "swapped", "instance", "name"],
)
def test_incremental_matches_full_joined_drivers(
    tmp_path: Path, fixtures_dir: Path, name: str, old: str, new: str, back: bool
) -> None:
    text = (fixtures_dir / "joined_instance_drivers" / name).read_text()
    assert text.count(old) == 1
    # A file per module, of which one changes.
    versions = [
        {f"{part.split()[1]}.sv": part for part in re.split(r"^(?=module )", v, flags=re.M)[1:]}
        for v in (text, text.replace(old, new))
    ]
    if back:
        versions.reverse()
    for file, part in versions[0].items():
        (tmp_path / file).write_text(part)
    run_build(tmp_path)
    for file, part in versions[1].items():
        if part != versions[0][file]:
            (tmp_path / file).write_text(part)
    _update(tmp_path)
    updated = _tables(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #579: positional connections of `ifdef branches ---------------------------


@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
@pytest.mark.parametrize(
    ("file", "old", "new"),
    [
        # The branch goes, or gets another connection.
        ("top.sv", "`ifdef X\n         a_q,\n`else\n         b_q,\n`endif", "b_q,"),
        ("top.sv", "`ifdef X\n         a_q,", "`ifdef X\n         b_q,"),
        # Ports in front of `d`: another one with X, or one for every compile.
        ("cap.sv", "input logic c, d,", "input logic c,\n`ifdef X\n input logic t,\n`endif\n d,"),
        ("cap.sv", "input logic c, d,", "input logic c, t, d,"),
        # Only the branches of a port change, not its index.
        (
            "cap.sv",
            "output logic q",
            "\n`ifdef X\n output logic q\n`else\n output logic q\n`endif\n",
        ),
    ],
    ids=["branch", "net", "conditional-port", "port", "copies"],
)
def test_incremental_matches_full_positional_branches(
    tmp_path: Path, fixtures_dir: Path, file: str, old: str, new: str, back: bool
) -> None:
    cap, top = (fixtures_dir / "positional_branches" / "top.sv").read_text().split("module top")
    texts = {"cap.sv": cap, "top.sv": "module top" + top}
    for name, text in texts.items():
        (tmp_path / name).write_text(text)
    assert texts[file].count(old) == 1
    versions = [texts[file], texts[file].replace(old, new)]
    if back:
        versions.reverse()

    def crossing() -> bool:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return "d" in {e["signal_name"] for e in payload["cdc_suspects"]}

    listed = []
    for text in versions:
        (tmp_path / file).write_text(text)
        if not listed:
            run_build(tmp_path)
        else:
            _update(tmp_path)
        listed.append(crossing())
    updated = _tables(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)
    assert listed[1 if back else 0]  # the fixture as it is


# -- #639: `ifdef branches that connect another clock, reset or signal (#640) --


@pytest.mark.parametrize("back", [False, True], ids=["added", "removed"])
@pytest.mark.parametrize("port", ["c", "r", "d"])
@pytest.mark.parametrize("named", [True, False], ids=["name", "position"])
def test_incremental_matches_full_branch_clocks(
    tmp_path: Path, port: str, named: bool, back: bool
) -> None:
    """An edit puts the clock, the reset or the data of an instance into two branches."""
    (tmp_path / "cap.sv").write_text(
        "module cap (input logic c, r, d, output logic q);\n"
        "  always_ff @(posedge c or negedge r) if (!r) q <= 0; else q <= d;\nendmodule\n"
    )
    nets = {"c": "cb", "r": "rb", "d": "b_q", "q": "q"}

    def top(branches: bool) -> str:
        parts = []
        for name, net in nets.items():
            lines = [f".{name}({n})" if named else n for n in (net.replace("b", "a", 1), net)]
            chosen = f"\n`ifdef X\n{lines[0]}\n`else\n{lines[1]}\n`endif\n"
            parts.append(chosen if branches and name == port else lines[1])
        return (
            "module top (input logic ca, cb, d, output logic q);\n  logic a_q, b_q, ra, rb;\n"
            "  always_ff @(posedge ca) a_q <= d;\n"
            "  always_ff @(posedge cb) b_q <= d;\n  always_ff @(posedge ca) ra <= d;\n"
            f"  always_ff @(posedge cb) rb <= d;\n  cap u ({', '.join(parts)});\nendmodule\n"
        )

    listed = []
    for branches in (True, False) if back else (False, True):
        (tmp_path / "top.sv").write_text(top(branches))
        if not listed:
            run_build(tmp_path)
        else:
            _update(tmp_path)
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        listed.append((branches, "only_with" in str(payload["cdc_suspects"])))
        assert payload.get("ifdef_compiles") == (["X"] if branches else None)
    assert listed[0] == listed[0][:1] * 2 and listed[1] == listed[1][:1] * 2
    updated = _tables(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize("back", [False, True], ids=["added", "removed"])
@pytest.mark.parametrize("what", ["assign", "instance", "other instance"])
def test_incremental_matches_full_branch_clock_nets(tmp_path: Path, what: str, back: bool) -> None:
    """An edit lets another clock drive a net in a branch (#689), or connects it there to an
    instance of a module whose crossing another instance has (#687)."""
    text = (Path(__file__).parent / "fixtures/branch_clock_nets/top.sv").read_text()
    clock = {
        "assign": "assign k = ca;",
        "instance": "bufm u_x (.i(ca), .o(j));",
        "other instance": "`ifdef X\n    .ca(ca),",
    }[what]
    assert text.count(clock) == 1
    edited = text.replace(clock, clock.replace("(ca)", "(cb)").replace("= ca", "= cb"))
    counts = []
    for version in (text, edited) if back else (edited, text):
        (tmp_path / "top.sv").write_text(version)
        if not counts:
            run_build(tmp_path)
        else:
            _update(tmp_path)
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        counts.append(sum("only_with" in row for row in payload["cdc_suspects"]))
    assert counts == ([3, 2] if back else [2, 3])
    updated = _tables(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize("counts", [(0, 1, 9, 3, 0), (9, 0, 9)], ids=["more", "past-the-limit"])
def test_incremental_matches_full_branches_that_come_and_go(
    tmp_path: Path, counts: tuple[int, ...]
) -> None:
    """Edits put the data of more and fewer instances into branches (#640), also more
    than are analysed one by one, beside a false path on one of the signals."""
    (tmp_path / "cap.sv").write_text(
        "module cap (input logic c, d, output logic q);\n"
        "  always_ff @(posedge c) q <= d;\nendmodule\n"
    )
    (tmp_path / "top.sdc").write_text("set_false_path -to [get_ports b_o]\n")

    def top(count: int) -> str:
        text = (
            "module top (input logic ca, cb, d, output logic a_q, b_o, output logic [8:0] q);\n"
            "  always_ff @(posedge ca) a_q <= d;\n  always_ff @(posedge ca) b_o <= d;\n"
        )
        for n in range(9):
            branch = f"\n`ifdef M{n}\n  .d(a_q),\n`else\n  .d(b_o),\n`endif\n"
            text += f"  cap u{n} (.c(cb), {branch if n < count else '.d(b_o), '}.q(q[{n}]));\n"
        return text + "endmodule\n"

    for step, count in enumerate(counts):
        (tmp_path / "top.sv").write_text(top(count))
        if step:
            _update(tmp_path)
            updated = _tables(tmp_path)
            run_build(tmp_path)
            assert updated == _tables(tmp_path)
        else:
            run_build(tmp_path)
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        assert bool(payload["cdc_suspects"]) == bool(count)
        labels = payload.get("ifdef_compiles", [])
        assert len(labels) == {0: 0, 1: 1, 3: 7, 9: 9}[count]
        assert any("a choice of" in label for label in labels) == (count == 9)


# -- #720: a `.*` leaves out the ports connected by name --

_WILDCARD_TOP = """module top (input logic c, ca, i, output logic q);
  logic d;
  always_ff @(posedge c) d <= i;
  cap u (LIST);
endmodule
"""


@pytest.mark.parametrize("back", [False, True], ids=["there", "back"])
@pytest.mark.parametrize(
    ("ports", "lists"),
    [
        (("c, d", "c, d"), (".q, .*", ".q, .c(ca), .*")),  # another connection
        (("c, d", "c, d"), (".*", ".*,\n`ifdef X\n .c(ca),\n`endif\n .q(q)")),
        (("ck, d", "c, ck, d"), (".ck(ca), .c(ca), .*",) * 2),  # another port
        (("c", "c, d"), (".c(ca), .*",) * 2),
    ],
    ids=["named", "branch", "the-port-by-name", "a-port-of-the-wildcard"],
)
def test_incremental_matches_full_wildcard_and_names(
    tmp_path: Path, ports: tuple[str, str], lists: tuple[str, str], back: bool
) -> None:
    """An edit of the instance or of its module changes what a `.*` connects."""
    for at, step in enumerate((1, 0) if back else (0, 1)):
        names = ports[step]
        clock = "ck" if "ck" in names else "c"
        data = "d" if "d" in names else "1'b0"
        (tmp_path / "cap.sv").write_text(
            f"module cap (input logic {names}, output logic q);\n"
            f"  always_ff @(posedge {clock}) q <= {data};\nendmodule\n"
        )
        (tmp_path / "top.sv").write_text(_WILDCARD_TOP.replace("LIST", lists[step]))
        if at:
            _update(tmp_path)
        else:
            run_build(tmp_path)
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        assert payload["cdc_suspect_count"] == (step or clock == "ck")
    updated = _tables(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #526: another version of the tool wrote the database ----------------------


@pytest.mark.parametrize("version", ["0.0.1", None], ids=["version", "sources"])
def test_update_after_an_upgrade_matches_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str | None
) -> None:
    """The old tool misses the clock `cb`, so it lists no crossing. No file
    changes, and the graph is wrong too, not only the summary."""
    (tmp_path / "top.sv").write_text(
        "module top(input logic ca, cb, d, output logic q);\n  logic a_q;\n"
        "  always_ff @(posedge ca) a_q <= d;\n  always_ff @(posedge cb) q <= a_q;\nendmodule\n"
    )
    real = SystemVerilogParser.parse

    def old_parse(self: SystemVerilogParser, *args: Any, **kwargs: Any) -> Any:
        ir = real(self, *args, **kwargs)
        ir.unresolved_refs = [r for r in ir.unresolved_refs if r.target_name != "cb"]
        return ir

    with monkeypatch.context() as old:
        old.setattr(SystemVerilogParser, "parse", old_parse)
        run_build(tmp_path)
    assert _listed_pairs(tmp_path) == []
    assert _update_report(tmp_path).up_to_date  # the same tool has nothing to do
    store = SqliteStore(default_db_path(tmp_path))
    store.set_meta(TOOL_META, "other sources")
    if version is not None:
        store.set_meta("tool_version", version)
    assert "the tool" in (_update_report(tmp_path).full_rebuild_reason or "")
    assert _listed_pairs(tmp_path) == ["ca -> cb"]
    updated = _signature(_graph(tmp_path)), _summaries(tmp_path)
    assert _update_report(tmp_path).up_to_date  # once
    run_build(tmp_path)
    assert updated == (_signature(_graph(tmp_path)), _summaries(tmp_path))


def test_flattened_globs_are_matched_anew_by_each_link(tmp_path: Path) -> None:
    """#600: the flattened names kept during a link are not kept for the next:
    an edit of a loop bound changes what ``g_[23]__u_s`` names."""
    rtl = (
        "module sync(input logic clk, input logic d, output logic q);\n"
        "  always_ff @(posedge clk) q <= d;\n"
        "endmodule\n"
        "module top(input logic ca, input logic cb, input logic d, output logic [3:0] q);\n"
        "  logic a;\n"
        "  always_ff @(posedge ca) a <= d;\n"
        "  for (genvar i = 0; i < 2; i++) begin : g\n"
        "    sync u_s(.clk(cb), .d(a), .q(q[i]));\n"
        "  end\n"
        "endmodule\n"
    )
    top = tmp_path / "top.sv"
    top.write_text(rtl)
    (tmp_path / "c.sdc").write_text(
        "set_false_path -to [get_cells {g_[23]__u_s}]\n"
        "set_false_path -from [get_clocks x] -to [get_cells {g_[23]__u_s}]\n"
        "set_false_path -to [get_cells g_*__u_nope]\n"
    )
    run_build(tmp_path)
    before = _summaries(tmp_path)
    top.write_text(rtl.replace("i < 2", "i < 4"))
    _assert_incremental_matches_full(tmp_path, "a loop bound edit")
    assert _summaries(tmp_path) != before
    top.write_text(rtl.replace("i < 2", "i < 4") + "// a comment\n")
    _assert_incremental_matches_full(tmp_path, "a comment edit")


def test_an_increment_edited_in_and_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#660: ``s++`` is the only write of the register, so the edit decides
    whether the crossing is listed. A database from before is built again."""
    sub = (
        "module count(input logic ck, output logic [3:0] s);\n"
        "  always_ff @(posedge ck) s++;\n"
        "endmodule\n"
    )
    top = (
        "module top(input logic ca, input logic cb, output logic [3:0] y);\n"
        "  logic [3:0] s;\n"
        "  count u(.ck(ca), .s(s));\n"
        "  always_ff @(posedge cb) y <= s;\n"
        "endmodule\n"
    )
    count = tmp_path / "count.sv"
    count.write_text(sub.replace("s++;", ";"))
    (tmp_path / "top.sv").write_text(top)
    run_build(tmp_path)
    assert _listed_pairs(tmp_path) == []
    for text, listed in (
        (sub, ["ck -> cb"]),
        (sub.replace("s++;", "for (int i = 0; i < 4; i++) ;"), []),
        (sub.replace("s++;", "{<<{s}} <= 4'd3;"), ["ck -> cb"]),
    ):
        count.write_text(text)
        _assert_incremental_matches_full(tmp_path, text)
        assert _listed_pairs(tmp_path) == listed
    count.write_text(sub)
    with monkeypatch.context() as old:
        old.setattr(
            systemverilog,
            "_ASSIGNMENT_TYPES",
            frozenset({"nonblocking_assignment", "operator_assignment", "net_assignment"}),
        )
        run_build(tmp_path)
    assert _listed_pairs(tmp_path) == []
    SqliteStore(default_db_path(tmp_path)).set_meta(TOOL_META, "other sources")
    assert "the tool" in (_update_report(tmp_path).full_rebuild_reason or "")
    assert _listed_pairs(tmp_path) == ["ck -> cb"]


def test_the_source_of_a_clock_bit_edited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#661: what drives ``ck[1]`` in one file decides whether the crossing in
    another is listed. A database from before has no parts and is built again."""
    make = (
        "module make(input logic ca, input logic cb, output logic [1:0] o);\n"
        "  assign o = {cb, ca};\n"
        "endmodule\n"
    )
    top = (
        "module leaf(input logic c, input logic d, output logic q);\n"
        "  always_ff @(posedge c) q <= d;\n"
        "endmodule\n"
        "module top(input logic ca, input logic cb, input logic d, output logic y);\n"
        "  logic [1:0] ck, s;\n"
        "  make u_make(.ca(ca), .cb(cb), .o(ck));\n"
        "  for (genvar i = 0; i < 2; i++) begin : g\n"
        "    leaf u(.c(ck[i]), .d(d), .q(s[i]));\n"
        "  end\n"
        "  always_ff @(posedge ck[0]) y <= s[1];\n"
        "endmodule\n"
    )
    maker = tmp_path / "make.sv"
    maker.write_text(make.replace("{cb, ca}", "{ca, ca}"))
    (tmp_path / "top.sv").write_text(top)
    run_build(tmp_path)
    assert _listed_pairs(tmp_path) == []
    for text, listed in (
        (make, ["cb -> ca"]),
        (make.replace("assign o = {cb, ca};", "assign o[0] = ca; assign o[1] = ca;"), []),
        (make.replace("assign o = {cb, ca};", "assign o[0] = ca; assign o[1] = cb;"), ["cb -> ca"]),
    ):
        maker.write_text(text)
        _assert_incremental_matches_full(tmp_path, text)
        assert _listed_pairs(tmp_path) == listed
    with monkeypatch.context() as old:
        old.setattr(systemverilog._Walker, "_clock_parts", lambda *_args: None)
        old.setattr(systemverilog._Walker, "_part_copy", lambda *_args: None)
        run_build(tmp_path)
    assert _listed_pairs(tmp_path) != ["cb -> ca"]
    SqliteStore(default_db_path(tmp_path)).set_meta(TOOL_META, "other sources")
    assert "the tool" in (_update_report(tmp_path).full_rebuild_reason or "")
    assert _listed_pairs(tmp_path) == ["cb -> ca"]


def test_the_writer_of_a_bit_edited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#632: which clock writes ``v[1]`` in one file, and which bit another reads,
    decide the rows. A database from before has no parts and is built again."""
    make = (
        "module make(input logic ca, input logic cb, input logic d, output logic [1:0] o);\n"
        "  always_ff @(posedge ca) o[0] <= d;\n"
        "  always_ff @(posedge cb) o[1] <= d;\n"
        "endmodule\n"
    )
    top = (
        "module top(input logic ca, input logic cb, input logic d, output logic y, z);\n"
        "  logic [1:0] v;\n"
        "  make u_make(.ca(ca), .cb(cb), .d(d), .o(v));\n"
        "  always_ff @(posedge ca) y <= v[0];\n"
        "  always_ff @(posedge cb) z <= v[1];\n"
        "endmodule\n"
    )
    maker, reader = tmp_path / "make.sv", tmp_path / "top.sv"
    maker.write_text(make)
    reader.write_text(top)
    run_build(tmp_path)
    assert _listed_pairs(tmp_path) == []
    for file, text, listed in (
        (maker, make.replace("o[1]", "o[2]").replace("o[0]", "o[1]"), ["ca -> cb", "cb -> ca"]),
        (maker, make.replace("cb) o[1]", "ca) o[1]"), ["ca -> cb"]),
        (maker, make, []),
        (reader, top.replace("z <= v[1]", "z <= v[0]"), ["ca -> cb"]),
        (reader, top.replace("z <= v[1]", "z <= v[d]"), ["ca -> cb"]),
        (reader, top.replace("  logic [1:0] v", "  localparam K = 1;\n  logic [K:0] v"), []),
        (reader, top, []),
    ):
        file.write_text(text)
        _assert_incremental_matches_full(tmp_path, text)
        assert _listed_pairs(tmp_path) == listed
    with monkeypatch.context() as old:
        old.setattr(systemverilog, "_known_parts", lambda _parts: {})
        run_build(tmp_path)
    assert _listed_pairs(tmp_path) == ["ca -> cb", "cb -> ca"]
    SqliteStore(default_db_path(tmp_path)).set_meta(TOOL_META, "other sources")
    assert "the tool" in (_update_report(tmp_path).full_rebuild_reason or "")
    assert _listed_pairs(tmp_path) == []


def test_what_a_register_glob_names_edited(tmp_path: Path) -> None:
    """#705: only the names and the widths of the registers change, not the SDC."""
    (tmp_path / "c.sdc").write_text(
        "create_clock -name a -period 5 [get_ports ca]\n"
        "create_clock -name b -period 7 [get_ports cb]\n"
        "set_false_path -from [get_cells {u/ab_reg* u/v_reg[1?]}]\n"
    )
    leaf = (
        "module leaf(input logic ca, cb, d, output logic q, r);\n"
        "  logic ab_reg2;\n  logic [12:3] v;\n"
        "  always_ff @(posedge ca) ab_reg2 <= d;\n"
        "  always_ff @(posedge ca) v <= {10{d}};\n"
        "  always_ff @(posedge cb) q <= ab_reg2;\n"
        "  always_ff @(posedge cb) r <= v[12];\nendmodule\n"
    )
    (tmp_path / "leaf.sv").write_text(leaf)
    (tmp_path / "top.sv").write_text(
        "module top(input logic ca, cb, d, output logic q, r);\n  leaf u (.*);\nendmodule\n"
    )
    run_build(tmp_path)
    assert _listed_pairs(tmp_path) == []
    for text, rows in (
        (leaf.replace("ab_reg2", "ab2"), 1),
        (leaf.replace("v[12]", "v[9]"), 1),
        (leaf.replace("v[12]", "v[2]").replace("[12:3] v", "[9:0] v"), 1),
        (leaf.replace("[12:3] v", "word_t v"), 1),  # not known
        (leaf.replace("always_ff @(posedge ca) v", "assign v").replace("v <=", "v ="), 0),
        (leaf, 0),
    ):
        (tmp_path / "leaf.sv").write_text(text)
        _assert_incremental_matches_full(tmp_path, text)
        assert _listed_pairs(tmp_path) == ["ca -> cb"] * rows, text


def test_a_vhdl_component_binding_edited(tmp_path: Path) -> None:
    """#686: the specification or the configuration alone decides which entity an
    instance is of, also when the entity's file comes later."""
    head = "library ieee; use ieee.std_logic_1164.all;\n"
    ports = "port (cb, d : in std_logic; q : out std_logic)"

    def leaf(name: str) -> str:
        return (
            f"{head}entity {name} is {ports}; end;\narchitecture rtl of {name} is begin\n"
            "  process (cb) begin if rising_edge(cb) then q <= d; end if; end process;\nend;\n"
        )

    def top(spec: str = "") -> str:
        return (
            f"{head}entity top is port (ca, cb, d : in std_logic; q : out std_logic); end;\n"
            f"architecture str of top is\n  component c is {ports}; end component;\n"
            f"  signal a : std_logic;\n  {spec}\nbegin\n"
            "  process (ca) begin if rising_edge(ca) then a <= d; end if; end process;\n"
            "  g : for i in 0 to 1 generate\n"
            "    u : c port map (cb => cb, d => a, q => open);\n  end generate;\nend;\n"
        )

    def cfg(bound: str) -> str:
        return f"configuration cfg of top is for str\n  {bound}\nend for; end;\n"

    (tmp_path / "top.vhd").write_text(top())
    (tmp_path / "cfg.vhd").write_text("")
    run_build(tmp_path)
    assert _listed_pairs(tmp_path) == []
    spec, one = "for all : c use entity work.e1;", "for g(0) for u : c use entity work.%s; end for;"
    for file, text, listed in (
        ("top.vhd", top(spec), []),
        ("e1.vhd", leaf("e1"), ["ca -> cb"]),
        ("top.vhd", top(), []),
        ("cfg.vhd", cfg(f"{one % 'e2'} end for;"), []),
        ("e2.vhd", leaf("e2"), ["ca -> cb"]),
        (
            "cfg.vhd",
            cfg(f"{one % 'e2'} end for; {one.replace('0', '1') % 'e1'} end for;"),
            ["ca -> cb"] * 2,
        ),
        ("cfg.vhd", cfg("for g for u : c use open; end for; end for;"), []),
        ("top.vhd", top(spec), []),
        ("cfg.vhd", "", ["ca -> cb"]),
    ):
        (tmp_path / file).write_text(text)
        _assert_incremental_matches_full(tmp_path, text)
        assert _listed_pairs(tmp_path) == listed


def test_a_vhdl_object_alias_edited(tmp_path: Path) -> None:
    """#691: an alias that comes, goes or names another object, in the file that uses it
    and in that of the entity or of a package alone."""
    head = "library ieee; use ieee.std_logic_1164.all;\n"

    def ent(alias: str = "") -> str:
        return (
            f"{head}use work.pk.all;\nentity top is port (cks : in std_logic_vector(1 downto 0);\n"
            f"  d, n : in std_logic; o : out std_logic); {alias} end;\n"
        )

    def pkg(alias: str = "") -> str:
        return f"{head}package pk is signal ps, pt : std_logic; {alias} end;\n"

    def arch(alias: str = "", read: str = "q") -> str:
        return (
            f"{head}architecture rtl of top is\n  signal q, r : std_logic; {alias}\nbegin\n"
            "  process (cks) begin if rising_edge(cks(0)) then q <= d; ps <= d; end if;"
            " end process;\n"
            f"  process (cks) begin if rising_edge(cks(1)) then o <= {read}; end if;"
            " end process;\nend;\n"
        )

    files = {"a_top.vhd": arch(read="x"), "ent.vhd": ent(), "pk.vhd": pkg()}
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    run_build(tmp_path)
    assert _listed_pairs(tmp_path) == []
    crossing = ["cks[0] -> cks[1]"]
    for file, text, listed in (
        ("a_top.vhd", arch("alias x is q;", "x"), crossing),
        ("a_top.vhd", arch("alias x is r;", "x"), []),
        ("a_top.vhd", arch(read="x"), []),
        ("pk.vhd", pkg("alias x is ps;"), crossing),
        ("pk.vhd", pkg("alias x is pt;"), []),
        ("ent.vhd", ent("alias x is ps;"), crossing),
        ("ent.vhd", ent("alias x is n;"), []),
        ("ent.vhd", ent("alias y : std_logic_vector(0 to 1) is cks;"), []),
        ("a_top.vhd", arch(read="q").replace("cks(1)", "y(0)"), crossing),
        ("ent.vhd", ent("alias y : std_logic_vector(1 downto 0) is cks;"), []),
    ):
        (tmp_path / file).write_text(text)
        _assert_incremental_matches_full(tmp_path, f"{file}: {text}")
        assert _listed_pairs(tmp_path) == listed, text


def test_a_vhdl_component_port_order_edited(tmp_path: Path) -> None:
    """#696: only the declaration of the component changes, in the architecture or in
    a package of another file."""
    head = "library ieee; use ieee.std_logic_1164.all;\n"

    def component(ports: str) -> str:
        return f"component ea is port ({ports} : in std_logic; q : out std_logic); end component;"

    def top(decl: str = "") -> str:
        return (
            f"{head}use work.pk.all;\n"
            "entity top is port (ca, cb, d : in std_logic; q : out std_logic); end;\n"
            f"architecture rtl of top is signal a : std_logic; {decl}\nbegin\n"
            "  process (ca) begin if rising_edge(ca) then a <= d; end if; end process;\n"
            "  u : ea port map (a, cb, q);\nend;\n"
        )

    (tmp_path / "ea.vhd").write_text(
        f"{head}entity ea is port (ck, d : in std_logic; q : out std_logic); end;\n"
        "architecture rtl of ea is begin\n"
        "  process (ck) begin if rising_edge(ck) then q <= d; end if; end process;\nend;\n"
    )
    (tmp_path / "pk.vhd").write_text("")
    (tmp_path / "top.vhd").write_text(top())
    run_build(tmp_path)
    assert _listed_pairs(tmp_path) == []
    for file, text, listed in (
        ("pk.vhd", f"package pk is {component('d, ck')} end;\n", ["ca -> ck"]),
        ("pk.vhd", f"package pk is {component('ck, d')} end;\n", []),
        ("top.vhd", top(component("d, ck")), ["ca -> ck"]),
        ("top.vhd", top(component("ck, d")), []),
        ("pk.vhd", f"package pk is {component('d, ck')} end;\n", []),
        ("top.vhd", top(), ["ca -> ck"]),
        ("pk.vhd", "", []),
    ):
        (tmp_path / file).write_text(text)
        _assert_incremental_matches_full(tmp_path, f"{file}: {text}")
        assert _listed_pairs(tmp_path) == listed, text


def test_a_vhdl_component_generic_edited(tmp_path: Path) -> None:
    """#697: only the default of a component, or the generic map of a binding, changes."""
    leaf = Path(__file__).parent / "fixtures" / "vhdl_component_generics" / "leaf.vhd"
    head = "library ieee; use ieee.std_logic_1164.all;\n"
    (tmp_path / "c.sdc").write_text(
        "create_clock -name a -period 5 [get_ports ca]\n"
        "create_clock -name b -period 7 [get_ports cb]\n"
        "set_false_path -to [get_cells {u/g[0].f/qr_reg}]\n"
    )

    def package(default: str) -> str:
        return (
            f"{head}package pk is component gc is generic (w : integer := {default});\n"
            "  port (ck, d : in std_logic; q : out std_logic_vector(3 downto 0));\n"
            "end component; end;\n"
        )

    def config(value: str) -> str:
        return (
            "configuration cf of top is for rtl\n"
            f"  for u : gc use entity work.ge generic map (n => {value}); end for;\n"
            "end for; end;\n"
        )

    (tmp_path / "leaf.vhd").write_text(leaf.read_text())
    (tmp_path / "pk.vhd").write_text(package("1"))
    (tmp_path / "cf.vhd").write_text(config("w"))
    (tmp_path / "top.vhd").write_text(
        f"{head}use work.pk.all;\nentity top is port (ca, cb, d : in std_logic;\n"
        "  m : out std_logic_vector(3 downto 0)); end;\n"
        "architecture rtl of top is signal a : std_logic; begin\n"
        "  process (ca) begin if rising_edge(ca) then a <= d; end if; end process;\n"
        "  u : gc port map (ck => cb, d => a, q => m);\nend;\n"
    )
    run_build(tmp_path)
    assert _listed_pairs(tmp_path) == []
    for file, text, listed in (
        ("pk.vhd", package("4"), ["ca -> ck"]),
        ("pk.vhd", package("1"), []),
        ("cf.vhd", config("w + 1"), ["ca -> ck"]),
        ("cf.vhd", config("1"), []),
        ("cf.vhd", config("k"), ["ca -> ck"]),  # not known
        ("cf.vhd", config("w"), []),
    ):
        (tmp_path / file).write_text(text)
        _assert_incremental_matches_full(tmp_path, f"{file}: {text}")
        assert _listed_pairs(tmp_path) == listed, text


# -- #573: variables of a package and of $unit --------------------------------

_PACKAGE_FILES = {
    "pk.sv": "package pk;\n  logic v;\n  logic [7:0] w;\n  localparam K = 2;\nendpackage\n",
    "outer.sv": "package outer;\n  import pk::*;\n  export pk::*;\nendpackage\n",
    "unit.svh": "logic u;\n",
    "wr.sv": (
        "module wr(input logic c, d);\n"
        "  always_ff @(posedge c) begin pk::v <= d; pk::w <= {8{d}}; end\nendmodule\n"
    ),
    "rd.sv": (
        '`include "unit.svh"\n'
        "module rd(input logic c, e, d, output logic q, s, output logic [7:0] r);\n"
        "  import outer::*;\n  logic m;\n  logic [7:0] n;\n"
        "  always_ff @(posedge e) u <= d;\n"
        "  always_ff @(posedge c) begin m <= v; q <= m; n <= w; r <= n; s <= u; end\nendmodule\n"
    ),
    "sink.sv": (
        "module sink(input logic c, d, output logic q);\n"
        "  always_ff @(posedge c) q <= d;\nendmodule\n"
    ),
    "top.sv": (
        "module top(input logic ca, cb, d, output logic q, p, s, output logic [7:0] r);\n"
        "  wr u_w(.c(ca), .d);\n  rd u_r(.c(cb), .e(ca), .d, .q, .s, .r);\n"
        "  sink u_f(.c(cb), .d(pk::v), .q(p));\nendmodule\n"
    ),
}


def _write_package_files(root: Path) -> None:
    for name, text in _PACKAGE_FILES.items():
        (root / name).write_text(text)


def _package_crossings(root: Path) -> list[tuple[str, str]]:
    payload = json.loads(_clock_summary(root) or "{}")
    return sorted(
        (e["signal_name"], e["synchronizer"]["kind"] if e["synchronizer"] else e["why"])
        for e in payload["cdc_suspects"]
    )


_ALL = [
    ("u", "no_synchronizer"),
    ("v", "n_flop"),
    ("v", "no_synchronizer"),
    ("w", "multi_bit_n_flop"),
]


@pytest.mark.parametrize("back", [False, True], ids=["there", "back"])
@pytest.mark.parametrize(
    ("file", "old", "new", "without"),
    [
        ("pk.sv", "logic v;", "logic [3:0] v;", [("v", "n_flop")]),  # wider
        ("pk.sv", "logic v;", "logic z;", [("v", "n_flop"), ("v", "no_synchronizer")]),
        ("pk.sv", "logic v;", "localparam v = 1;", [("v", "n_flop"), ("v", "no_synchronizer")]),
        ("pk.sv", "logic v;", "const logic v = 1;", [("v", "n_flop"), ("v", "no_synchronizer")]),
        ("pk.sv", "logic v;", "// moved\n\n  logic v;", []),
        ("pk.sv", "package pk;", "package pq;", _ALL[1:]),
        ("pk.sv", None, None, _ALL[1:]),
        ("outer.sv", "  export pk::*;\n", "", [("v", "n_flop"), _ALL[3]]),
        ("outer.sv", None, None, [("v", "n_flop"), _ALL[3]]),
        ("outer.sv", "export pk::*;", "export pk::v;", [_ALL[3]]),
        ("wr.sv", "pk::v <= d;", "", [("v", "n_flop"), ("v", "no_synchronizer")]),
        ("wr.sv", None, None, _ALL[1:]),
        ("rd.sv", "m <= v;", "m <= pk::v;", []),
        ("rd.sv", "  import outer::*;\n", "", [("v", "n_flop"), _ALL[3]]),
        ("rd.sv", "logic m;", "logic m, v;", [("v", "n_flop")]),
        ("top.sv", ".d(pk::v)", ".d(pk::w[pk::K])", [("v", "no_synchronizer")]),
        ("unit.svh", "logic u;", "logic u2;", []),
        ("sink.sv", "endmodule", "endmodule // same", []),
    ],
)
def test_incremental_matches_full_package_variables(
    tmp_path: Path, file: str, old: str | None, new: str | None, without: list, back: bool
) -> None:
    """The units that use a package mean other nets once its file is edited, comes or
    goes, and none of them is parsed again."""
    _write_package_files(tmp_path)
    path, text = tmp_path / file, _PACKAGE_FILES[file]

    def edit() -> None:
        if old is None:
            path.unlink()
        else:
            assert text.count(old) == 1
            path.write_text(text.replace(old, new or ""))

    if back:
        edit()
        run_build(tmp_path)
        path.write_text(text)
    else:
        run_build(tmp_path)
        edit()
    _update(tmp_path)
    updated, listed = _tables(tmp_path), _package_crossings(tmp_path)
    if back:
        assert listed == _ALL
    else:
        assert not set(without) & set(listed)
        assert without or listed == _ALL
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


def test_only_an_edit_of_the_package_links_the_design_as_a_whole(tmp_path: Path) -> None:
    _write_package_files(tmp_path)
    run_build(tmp_path)
    options = BuildOptions(bounded_link=_BOUNDED_LINK)
    for file, whole in [("rd.sv", False), ("top.sv", False), ("pk.sv", True), ("wr.sv", False)]:
        path = tmp_path / file
        path.write_text(path.read_text() + "// edited\n")
        report = run_update(tmp_path, options=options)
        assert report.build is not None
        assert report.build.incremental_link is not whole, file


@pytest.mark.parametrize("seed", range(6))
def test_random_edits_of_package_variables(tmp_path: Path, seed: int) -> None:
    """Each update of a random sequence of edits is as a fresh build."""
    rng = random.Random(573 + seed)
    _write_package_files(tmp_path)
    run_build(tmp_path)
    names = ["pk::v", "v", "pk::w", "w", "u", "$unit::u", "outer::v", "pk::K", "gone::v", "m"]
    kinds = ["logic {};", "logic [3:0] {};", "localparam {} = 1;", "const logic {} = 0;", ""]
    for step in range(5):
        file = rng.choice(sorted(_PACKAGE_FILES))
        path = tmp_path / file
        if path.exists() and rng.random() < 0.2:
            path.unlink()
        elif file == "pk.sv":
            rows = [rng.choice(kinds).format(n) for n in ("v", "w")]
            path.write_text(f"package pk; {' '.join(rows)} localparam K = 2; endpackage\n")
        elif file in ("rd.sv", "wr.sv", "top.sv"):
            text = _PACKAGE_FILES[file]
            for name in ("pk::v", "m <= v", "n <= w", "u <="):
                if name in text and rng.random() < 0.5:
                    head = name.rpartition("<= ")[0]
                    other = rng.choice(names)
                    text = text.replace(
                        name, "u <=" if name == "u <=" else head + "<= " * bool(head) + other
                    )
            if rng.random() < 0.3:
                text = text.replace(
                    "import outer::*;", rng.choice(["import pk::*;", "import pk::v;"])
                )
            path.write_text(text)
        else:
            path.write_text(_PACKAGE_FILES[file] + f"// {step}\n")
        _update(tmp_path)
        updated = _tables(tmp_path)
        run_build(tmp_path)
        assert updated == _tables(tmp_path), (seed, step, file)


# -- #571: hierarchical names ---------------------------------------------------

_NAMED_FILES = {
    "pr.sv": (
        "module pr(input logic c, d);\n  logic q;\n  always_ff @(posedge c) q <= d;\nendmodule\n"
    ),
    "ch.sv": (
        "module ch(input logic c, output logic r);\n"
        "  always_ff @(posedge c) r <= top.a_q;\nendmodule\n"
    ),
    "mid.sv": (
        "module mid(input logic ca, cb, d, output logic r);\n"
        "  pr u_p(.c(ca), .d);\n  ch u_c(.c(cb), .r);\nendmodule\n"
    ),
    "top.sv": (
        "module top(input logic ca, cb, d, output logic s, r);\n"
        "  logic a_q, m;\n  always_ff @(posedge ca) a_q <= d;\n"
        "  mid u_m(.ca, .cb, .d, .r);\n"
        "  always_ff @(posedge cb) begin m <= u_m.u_p.q; s <= m; end\nendmodule\n"
    ),
    "sink.sv": (
        "module sink(input logic c, d, output logic q);\n"
        "  always_ff @(posedge c) q <= d;\nendmodule\n"
    ),
}
_A_Q, _Q = ("a_q", "no_synchronizer"), ("q", "n_flop")


def _write_named_files(root: Path) -> None:
    for name, text in _NAMED_FILES.items():
        (root / name).write_text(text)


@pytest.mark.parametrize("back", [False, True], ids=["there", "back"])
@pytest.mark.parametrize(
    ("file", "old", "new", "rows"),
    [
        ("pr.sv", "logic q;", "logic q2;", [_A_Q]),
        ("pr.sv", "logic q;", "// moved\n\n  logic q;", [_A_Q, _Q]),
        ("pr.sv", "module pr", "module px", [_A_Q]),
        ("pr.sv", None, None, [_A_Q]),
        ("ch.sv", "top.a_q", "u_p.q", [_Q, ("q", "no_synchronizer")]),
        ("ch.sv", "top.a_q", "c", [_Q]),
        ("ch.sv", None, None, [_Q]),
        ("mid.sv", "u_p(", "u_p2(", [_A_Q]),
        ("mid.sv", "ch u_c(.c(cb)", "ch u_c(.c(ca)", [_Q]),
        # `ch` alone is a top level of its own, which still names `top`.
        ("mid.sv", "  ch u_c(.c(cb), .r);\n", "", [_A_Q, _Q]),
        ("mid.sv", None, None, [_A_Q]),
        ("top.sv", "a_q, m", "a_r, m", [_Q]),
        ("top.sv", "u_m.u_p.q", "u_m.u_p.zz", [_A_Q]),
        ("top.sv", "module top", "module tip", [_Q]),
        ("top.sv", "mid u_m(", "mid u_n(", [_A_Q]),
        ("sink.sv", "module sink", "module glbl", [_A_Q, _Q]),
    ],
)
def test_incremental_matches_full_hier_names(
    tmp_path: Path, file: str, old: str | None, new: str | None, rows: list, back: bool
) -> None:
    """A name means another net once a unit on its path is edited, comes or goes,
    although the file that holds the name is not parsed again."""
    _write_named_files(tmp_path)
    path, text = tmp_path / file, _NAMED_FILES[file]

    def edit() -> None:
        if old is None:
            path.unlink()
        else:
            assert text.count(old) == 1
            path.write_text(text.replace(old, new or ""))

    if back:
        edit()
        run_build(tmp_path)
        path.write_text(text)
    else:
        run_build(tmp_path)
        edit()
    _update(tmp_path)
    updated, listed = _tables(tmp_path), _package_crossings(tmp_path)
    assert sorted(listed) == sorted([_A_Q, _Q] if back else rows)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


def test_only_an_edit_on_the_path_of_a_name_links_the_design_as_a_whole(tmp_path: Path) -> None:
    _write_named_files(tmp_path)
    run_build(tmp_path)
    options = BuildOptions(bounded_link=_BOUNDED_LINK)
    for file, whole in [("sink.sv", False), ("pr.sv", True), ("mid.sv", True), ("top.sv", True)]:
        path = tmp_path / file
        path.write_text(path.read_text() + "// edited\n")
        report = run_update(tmp_path, options=options)
        assert report.build is not None
        assert report.build.incremental_link is not whole, file
        updated = _tables(tmp_path)
        assert sorted(_package_crossings(tmp_path)) == [_A_Q, _Q], file
        run_build(tmp_path)
        assert updated == _tables(tmp_path), file


def test_a_new_file_with_a_name(tmp_path: Path) -> None:
    """The first hierarchical name of a design comes with an update."""
    _write_named_files(tmp_path)
    for file in ("ch.sv", "top.sv"):
        (tmp_path / file).unlink()
    run_build(tmp_path)
    for file in ("ch.sv", "top.sv"):
        (tmp_path / file).write_text(_NAMED_FILES[file])
        _update(tmp_path)
        updated = _tables(tmp_path)
        run_build(tmp_path)
        assert updated == _tables(tmp_path), file
    assert sorted(_package_crossings(tmp_path)) == [_A_Q, _Q]


@pytest.mark.parametrize("seed", range(6))
def test_random_edits_of_hier_names(tmp_path: Path, seed: int) -> None:
    """Each update of a random sequence of edits is as a fresh build."""
    rng = random.Random(571 + seed)
    _write_named_files(tmp_path)
    run_build(tmp_path)
    names = ["u_m.u_p.q", "top.u_m.u_p.q", "u_p.q", "top.a_q", "mid.u_p.q", "glbl.q", "gone.q"]
    for step in range(5):
        file = rng.choice(sorted(_NAMED_FILES))
        path, text = tmp_path / file, _NAMED_FILES[file]
        if path.exists() and rng.random() < 0.2:
            path.unlink()
        else:
            for old in ("u_m.u_p.q", "top.a_q"):
                if rng.random() < 0.5:
                    text = text.replace(old, rng.choice(names))
            for old, new in (("logic q;", "logic q3;"), ("a_q, m", "a_r, m"), ("sink", "glbl")):
                if rng.random() < 0.3:
                    text = text.replace(old, new)
            path.write_text(text + f"// {step}\n")
        _update(tmp_path)
        updated = _tables(tmp_path)
        run_build(tmp_path)
        assert updated == _tables(tmp_path), (seed, step, file)


# -- #704: variables of a package in its subroutines -----------------------------

_SUB_FILES = {
    "o.sv": (
        "package o;\n  logic z, y;\n  function logic g(); return z; endfunction\nendpackage\n"
    ),
    "pk.sv": "package pk;\n  function logic h(); return o::g(); endfunction\nendpackage\n",
    "wr.sv": (
        "module wr(input logic c, d);\n"
        "  always_ff @(posedge c) begin o::z <= d; o::y <= d; end\nendmodule\n"
    ),
    "rd.sv": (
        "module rd(input logic c, output logic q);\n"
        "  always_ff @(posedge c) q <= pk::h();\nendmodule\n"
    ),
    "as.sv": (
        "module as(input logic c, output logic q);\n  wire w = pk::h();\n"
        "  always_ff @(posedge c) q <= w;\nendmodule\n"
    ),
    "top.sv": (
        "module top(input logic ca, cb, d, output logic q, p);\n"
        "  wr u_w(.c(ca), .d);\n  rd u_r(.c(cb), .q);\n  as u_a(.c(cb), .q(p));\nendmodule\n"
    ),
}
_BOTH = [("w", "logic_before_sync"), ("z", "logic_in_chain")]


@pytest.mark.parametrize("edited", ["pk.sv", "rd.sv"])
def test_an_update_follows_an_import_in_a_function(tmp_path: Path, edited: str) -> None:
    """The function imports the package in its own body: the package gets the variable
    with an edit, or the function the import."""
    pk = "package pk;\n  logic v;\nendpackage\n"
    rd = (
        "module rd(input logic c, d, output logic q);\n  function logic f(input logic a);\n"
        "    import pk::*;\n    return a & v;\n  endfunction\n  wire w = f(d);\n"
        "  always_ff @(posedge c) q <= w;\nendmodule\n"
    )
    files = {
        "pk.sv": pk,
        "rd.sv": rd,
        "wr.sv": "module wr(input logic c, d);\n  always_ff @(posedge c) pk::v <= d;\nendmodule\n",
        "top.sv": "module top(input logic ca, cb, d, output logic q);\n"
        "  wr u_w(.c(ca), .d);\n  rd u_r(.c(cb), .d, .q);\nendmodule\n",
    }
    old = {"pk.sv": pk.replace("logic v", "logic u"), "rd.sv": rd.replace("import pk::*;", "")}
    for name, text in {**files, edited: old[edited]}.items():
        (tmp_path / name).write_text(text)
    run_build(tmp_path)
    assert _package_crossings(tmp_path) == []
    (tmp_path / edited).write_text(files[edited])
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert len(_package_crossings(tmp_path)) == 1
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize("back", [False, True], ids=["there", "back"])
@pytest.mark.parametrize(
    ("file", "old", "new", "rows"),
    [
        ("o.sv", "return z;", "return 1'b0;", []),
        ("o.sv", "return z;", "return y;", [_BOTH[0], ("y", "logic_in_chain")]),
        ("o.sv", "function logic g()", "function logic g2()", []),
        ("o.sv", None, None, []),
        ("pk.sv", "o::g()", "1'b0", []),
        ("pk.sv", "o::g()", "o::y", [_BOTH[0], ("y", "logic_in_chain")]),
        ("pk.sv", None, None, []),
        ("rd.sv", "pk::h()", "o::g()", _BOTH),
        ("as.sv", "pk::h()", "1'b0", [_BOTH[1]]),
        ("wr.sv", "o::z <= d;", "", []),
    ],
)
def test_incremental_matches_full_package_subroutines(
    tmp_path: Path, file: str, old: str | None, new: str | None, rows: list, back: bool
) -> None:
    """What a package's function reads changes the callers in other files, also through
    a function of a third file, although none of them is edited."""
    for name, text in _SUB_FILES.items():
        (tmp_path / name).write_text(text)
    path, text = tmp_path / file, _SUB_FILES[file]

    def edit() -> None:
        if old is None:
            path.unlink()
        else:
            assert text.count(old) == 1
            path.write_text(text.replace(old, new or ""))

    if back:
        edit()
        run_build(tmp_path)
        path.write_text(text)
    else:
        run_build(tmp_path)
        edit()
    _update(tmp_path)
    updated, listed = _tables(tmp_path), _package_crossings(tmp_path)
    assert sorted(listed) == sorted(_BOTH if back else rows)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #571: external names of VHDL -----------------------------------------------------

_LIB = "library ieee; use ieee.std_logic_1164.all;\n"
_EXTERNAL_FILES = {
    "pr.vhd": _LIB + "entity pr is port (c, d : in std_logic); end;\n"
    "architecture a of pr is signal q : std_logic; begin\n"
    "process (c) begin if rising_edge(c) then q <= d; end if; end process; end;\n",
    "ch.vhd": _LIB + "entity ch is port (c : in std_logic; r : out std_logic); end;\n"
    "architecture a of ch is begin\nprocess (c) begin if rising_edge(c) then "
    "r <= <<signal ^.^.a_q : std_logic>>; end if; end process; end;\n",
    "pk.vhd": _LIB
    + "package pk is\n  alias x : std_logic is <<signal .top.u_p.q : std_logic>>;\nend;\n",
    "top.vhd": _LIB + "use work.pk.all;\n"
    "entity top is port (ca, cb, d : in std_logic; r, s : out std_logic); end;\n"
    "architecture a of top is signal a_q : std_logic; begin\n"
    "u_p : entity work.pr port map (c => ca, d => d);\n"
    "process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;\n"
    "b : block begin u_c : entity work.ch port map (c => cb, r => r); end block;\n"
    "process (cb) begin if rising_edge(cb) then s <= x; end if; end process; end;\n",
}


@pytest.mark.parametrize("back", [False, True], ids=["there", "back"])
@pytest.mark.parametrize(
    ("file", "old", "new", "rows"),
    [
        ("pr.vhd", "signal q ", "signal q2 ", ["a_q"]),
        ("pr.vhd", "architecture a", "-- moved\n\narchitecture a", ["a_q", "q"]),
        ("pr.vhd", None, None, ["a_q"]),
        ("ch.vhd", "^.^.a_q", "^.a_q", ["q"]),
        ("ch.vhd", "^.^.a_q", "^.^.u_p.q", ["q", "q"]),
        ("ch.vhd", None, None, ["q"]),
        ("pk.vhd", "u_p.q", "a_q", ["a_q", "a_q"]),
        ("pk.vhd", None, None, ["a_q"]),
        ("top.vhd", "b : block begin", "", None),
        ("top.vhd", "u_p : entity", "u_x : entity", ["a_q"]),
        ("top.vhd", "c => cb, r", "c => ca, r", ["q"]),
        ("top.vhd", "signal a_q", "signal a_r", ["q"]),
    ],
)
def test_incremental_matches_full_external_names(
    tmp_path: Path, file: str, old: str | None, new: str | None, rows: list[str] | None, back: bool
) -> None:
    """A name means another net once a unit on its path is edited, or the package that
    has an alias of it."""
    for name, text in _EXTERNAL_FILES.items():
        (tmp_path / name).write_text(text)
    path, text = tmp_path / file, _EXTERNAL_FILES[file]
    edited = None if old is None or new is None else text.replace(old, new)
    if rows is None and edited is not None:
        edited, rows = edited.replace(" end block;", ""), ["q"]
    run_build(tmp_path)
    assert [n for n, _why in _package_crossings(tmp_path)] == ["a_q", "q"]
    if edited is None:
        path.unlink()
    else:
        assert edited != text
        path.write_text(edited)
    if back:
        _update(tmp_path)
        path.write_text(text)
    _update(tmp_path)
    updated, listed = _tables(tmp_path), _package_crossings(tmp_path)
    assert sorted(n for n, _why in listed) == (["a_q", "q"] if back else rows)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #572: nets of interface ports ----------------------------------------------------

_INTERFACE_FILES = {
    "bif.sv": "interface bif(input logic ck); logic q, r;\n"
    "modport s(input .x(q), .y(r)); endinterface\n",
    "src.sv": "module src(input logic c, d, bif b);\nalways_ff @(posedge c) b.q <= d; endmodule\n",
    "dst.sv": "module dst(input logic c, bif.s b, output logic o);\n"
    "always_ff @(posedge c) o <= b.x; endmodule\n",
    "mid.sv": "module mid(input logic c, interface b, output logic o);\n"
    "dst z(.c, .b(b), .o); endmodule\n",
    "top.sv": "module top(input logic ca, cb, d, output logic s);\n"
    "bif one(.ck(ca)); bif two(.ck(cb)); src a(.c(ca), .d, .b(one));\n"
    "src e(.c(cb), .d, .b(two)); mid m(.c(cb), .b(one), .o(s)); endmodule\n",
}


@pytest.mark.parametrize("back", [False, True], ids=["there", "back"])
@pytest.mark.parametrize(
    ("file", "old", "new", "rows"),
    [
        ("bif.sv", ".x(q), .y(r)", ".x(r), .y(q)", []),
        ("bif.sv", "logic q, r;", "logic r; logic [1:0] q;", ["q"]),
        ("bif.sv", "logic q, r;", "logic q2, r;", []),
        ("bif.sv", "interface bif", "// moved\n\ninterface bif", ["q"]),
        ("bif.sv", None, None, []),
        ("src.sv", "b.q", "b.r", []),
        ("src.sv", None, None, []),
        ("dst.sv", "b.x", "b.y", []),
        ("dst.sv", None, None, []),
        ("mid.sv", ".b(b)", ".b()", []),
        ("mid.sv", "interface b", "bif b", ["q"]),
        ("mid.sv", None, None, []),
        ("top.sv", ".b(one), .o", ".b(two), .o", []),
        ("top.sv", "mid m(.c(cb)", "mid m(.c(ca)", []),
        ("top.sv", ".c(cb), .d, .b(two)", ".c(ca), .d, .b(two)", ["q"]),
    ],
)
def test_incremental_matches_full_interface_ports(
    tmp_path: Path, file: str, old: str | None, new: str | None, rows: list[str], back: bool
) -> None:
    """The nets behind a port follow an edit of the interface or of a unit on the way."""
    for name, text in _INTERFACE_FILES.items():
        (tmp_path / name).write_text(text)
    path, text = tmp_path / file, _INTERFACE_FILES[file]
    run_build(tmp_path)
    assert [n for n, _why in _package_crossings(tmp_path)] == ["q"]
    if old is None or new is None:
        path.unlink()
    else:
        assert text.count(old) == 1
        path.write_text(text.replace(old, new))
    if back:
        _update(tmp_path)
        path.write_text(text)
    _update(tmp_path)
    updated, listed = _tables(tmp_path), _package_crossings(tmp_path)
    assert [n for n, _why in listed] == (["q"] if back else rows)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize("back", [False, True], ids=["there", "back"])
def test_incremental_matches_full_when_a_type_becomes_an_interface(
    tmp_path: Path, back: bool
) -> None:
    (tmp_path / "dst.sv").write_text(
        "module dst(input logic c, t_e b, output logic o);\n"
        "always_ff @(posedge c) o <= b.q; endmodule\n"
    )
    (tmp_path / "top.sv").write_text(
        "module top(input logic ca, cb, d, output logic s); t_e x(); dst z(cb, x, s);\n"
        "always_ff @(posedge ca) x.q <= d; endmodule\n"
    )
    unit = tmp_path / "t_e.sv"
    text = "interface t_e; logic q; endinterface\n"
    if back:
        unit.write_text(text)
    run_build(tmp_path)
    assert len(_package_crossings(tmp_path)) == back
    if back:
        unit.unlink()
    else:
        unit.write_text(text)
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert len(_package_crossings(tmp_path)) == (not back)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #578: instances that a `bind` adds -------------------------------------------------

_BIND_FILES = {
    "core.sv": "module core(input logic ca, cb, d); logic a_q, b_q;\n"
    "always_ff @(posedge ca) a_q <= d; always_ff @(posedge cb) b_q <= d; endmodule\n",
    "mon.sv": "module mon(input logic c, d); logic q;\nalways_ff @(posedge c) q <= d; endmodule\n",
    "other.sv": "module other(input logic ca, cb, d); logic a_q; assign a_q = d; endmodule\n",
    "top.sv": "module top(input logic ca, cb, d); core x(.*); other y(.*); endmodule\n",
    "z.sv": "bind core mon u(.c(cb), .d(a_q));\n",
}


@pytest.mark.parametrize("back", [False, True], ids=["there", "back"])
@pytest.mark.parametrize(
    ("file", "old", "new", "rows"),
    [
        ("core.sv", "ca) a_q", "cb) a_q", []),
        ("core.sv", "logic a_q", "logic [1:0] a_q", ["a_q"]),
        ("core.sv", "module core", "// moved\n\nmodule core", ["a_q"]),
        ("core.sv", "module core", "module core2", []),
        ("core.sv", None, None, []),
        ("mon.sv", "q <= d", "q <= 0", []),
        ("mon.sv", None, None, []),
        ("other.sv", "assign a_q = d;", "", ["a_q"]),
        ("top.sv", "core x(.*);", "", ["a_q"]),
        ("top.sv", "endmodule", "endmodule\nbind top.x mon v(ca, b_q);", ["a_q", "b_q"]),
        ("z.sv", ".d(a_q)", ".d(b_q)", []),
        ("z.sv", "bind core", "bind other", []),
        ("z.sv", "bind core", "bind top.x", ["a_q"]),
        ("z.sv", "bind core", "bind nope", []),
        ("z.sv", None, None, []),
    ],
)
def test_incremental_matches_full_bind(
    tmp_path: Path, file: str, old: str | None, new: str | None, rows: list[str], back: bool
) -> None:
    """A bound instance follows an edit of the directive, of its target and of what is bound."""
    for name, text in _BIND_FILES.items():
        (tmp_path / name).write_text(text)
    path, text = tmp_path / file, _BIND_FILES[file]
    run_build(tmp_path)
    assert [n for n, _why in _package_crossings(tmp_path)] == ["a_q"]
    if old is None or new is None:
        path.unlink()
    else:
        assert text.count(old) == 1
        path.write_text(text.replace(old, new))
    if back:
        _update(tmp_path)
        path.write_text(text)
    _update(tmp_path)
    updated, listed = _tables(tmp_path), _package_crossings(tmp_path)
    assert [n for n, _why in listed] == (["a_q"] if back else rows)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #721: calls and clocking blocks of an interface --------------------------------------

_CALL_FILES = {
    "bif.sv": "interface bif(input logic ck); logic d, e;\n"
    "task put(input logic a); d <= a; endtask\n"
    "function logic get(); return d; endfunction\n"
    "clocking cb0 @(posedge ck); input d; endclocking endinterface\n",
    "leaf.sv": "module leaf(input logic c, d); logic a_q, n_q;\n"
    "always_ff @(posedge c) a_q <= d;\nfunction logic f(); return a_q; endfunction endmodule\n",
    "tx.sv": "module tx(bif b, input logic ca, d); always_ff @(posedge ca) b.put(d); endmodule\n",
    "rx.sv": "module rx(bif b, input logic cb, output logic q, p);\n"
    "always_ff @(posedge cb) q <= b.get(); always_ff @(posedge cb) p <= b.cb0.d; endmodule\n",
    "ev.sv": "module ev(bif b, output logic r); always @(b.cb0) r <= b.d; endmodule\n",
    "top.sv": "module top(input logic ca, cb, d, output logic q, p, r, s); bif i(.ck(cb));\n"
    "tx t(.b(i), .*); rx y(.b(i), .*); ev z(.b(i), .r); leaf u(.c(ca), .d);\n"
    "always_ff @(posedge cb) s <= u.f(); endmodule\n",
}


@pytest.mark.parametrize("back", [False, True], ids=["there", "back"])
@pytest.mark.parametrize(
    ("file", "old", "new", "rows"),
    [
        ("bif.sv", "d <= a", "e <= a", ["a_q"]),
        ("bif.sv", "return d", "return e", ["a_q", "d", "d"]),
        ("bif.sv", "input d;", "input d = e;", ["a_q", "d", "d"]),
        ("bif.sv", "task put(input", "task put(output", ["a_q", "d", "d", "d"]),
        ("bif.sv", "interface bif", "// moved\n\ninterface bif", ["a_q", "d", "d", "d"]),
        ("bif.sv", "task put", "task put2", ["a_q"]),
        ("bif.sv", "clocking cb0", "clocking cb1", ["a_q", "d"]),
        ("bif.sv", "@(posedge ck)", "@(ck)", ["a_q", "d", "d"]),
        ("bif.sv", None, None, ["a_q"]),
        ("ev.sv", "@(b.cb0)", "@(b.d)", ["a_q", "d", "d"]),
        ("leaf.sv", "return a_q", "return n_q", ["d", "d", "d"]),
        ("leaf.sv", "return a_q", "return 0", ["d", "d", "d"]),
        ("leaf.sv", None, None, ["d", "d", "d"]),
        ("tx.sv", "b.put(d)", "b.d <= d", ["a_q", "d", "d", "d"]),
        ("rx.sv", "b.get()", "b.d", ["a_q", "d", "d", "d"]),
        ("rx.sv", "b.cb0.d", "0", ["a_q", "d", "d"]),
        ("top.sv", "leaf u(.c(ca)", "leaf u(.c(cb)", ["d", "d", "d"]),
        ("top.sv", "u.f()", "u.v.f()", ["d", "d", "d"]),
    ],
)
def test_incremental_matches_full_interface_calls(
    tmp_path: Path, file: str, old: str | None, new: str | None, rows: list[str], back: bool
) -> None:
    """A call follows an edit of the interface or module that declares the subroutine."""
    for name, text in _CALL_FILES.items():
        (tmp_path / name).write_text(text)
    path, text = tmp_path / file, _CALL_FILES[file]
    run_build(tmp_path)
    assert [n for n, _why in _package_crossings(tmp_path)] == ["a_q", "d", "d", "d"]
    if old is None or new is None:
        path.unlink()
    else:
        assert text.count(old) == 1
        path.write_text(text.replace(old, new))
    if back:
        _update(tmp_path)
        path.write_text(text)
    _update(tmp_path)
    updated, listed = _tables(tmp_path), _package_crossings(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)
    assert [n for n, _why in listed] == (["a_q", "d", "d", "d"] if back else rows)


_INDEX_FILES = {
    "leaf.sv": "module leaf(input c, d); logic r; always_ff @(posedge c) r <= d; endmodule\n",
    "bif.sv": "interface bif(); logic d; endinterface\n",
    "mid.sv": "module mid #(parameter K = 1, parameter N = 2)\n"
    "(input ca, cb, x, output logic q, p);\n"
    "logic [2:0] k; assign k = {ca, cb, ca}; localparam L = 1;\n"
    "for (genvar j = 0; j < N; j++) begin : g leaf u(.c(k[j]), .d(x)); end\n"
    "bif i[2](); always_ff @(posedge ca) i[0].d <= x; always_ff @(posedge cb) i[1].d <= x;\n"
    "always_ff @(posedge cb) q <= g[K].u.r; always_ff @(posedge cb) p <= i[L].d;\nendmodule\n",
    "sub.sv": "module sub #(parameter M = 1) (input ca, cb, x); mid #(.K(M)) y(.ca, .cb, .x);"
    " endmodule\n",
    "top.sv": "module top(input ca, cb, x); sub #(.M(1)) z(.ca, .cb, .x); endmodule\n",
}


@pytest.mark.parametrize("back", [False, True])
@pytest.mark.parametrize(
    ("file", "old", "new", "rows"),
    [
        ("top.sv", ".M(1)", ".M(0)", ["r"]),
        ("top.sv", ".M(1)", ".M(x)", ["r"]),
        ("sub.sv", ".K(M)", ".K(1 - M)", ["r"]),
        ("mid.sv", "g[K]", "g[0]", ["r"]),
        ("mid.sv", "g[K]", "g[$bits(x)]", ["r"]),
        ("mid.sv", "L = 1", "L = 0", ["d"]),
        ("mid.sv", "L = 1", "L = $bits(x)", ["d"]),
        ("mid.sv", "i[0].d", "i[1 - 1].d", []),
        ("mid.sv", "i[2]", "i[1]", []),
        ("mid.sv", "k[j]", "k[1 - j]", ["r"]),
        ("mid.sv", "N = 2", "N = 1", []),
        ("mid.sv", "N = 2", "N = 3", []),
        ("bif.sv", "logic d;", "logic d, e;", []),
        ("leaf.sv", None, None, []),
    ],
)
def test_incremental_matches_full_path_index(
    tmp_path: Path, file: str, old: str | None, new: str | None, rows: list[str], back: bool
) -> None:
    """The element that a name means follows the parameters, those of a unit above, too."""
    for name, text in _INDEX_FILES.items():
        (tmp_path / name).write_text(text)
    path, text = tmp_path / file, _INDEX_FILES[file]
    run_build(tmp_path)
    assert _package_crossings(tmp_path) == []
    if old is None or new is None:
        path.unlink()
    else:
        assert text.count(old) == 1
        path.write_text(text.replace(old, new))
    if back:
        _update(tmp_path)
        path.write_text(text)
    _update(tmp_path)
    updated, listed = _tables(tmp_path), _package_crossings(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)
    assert [n for n, _why in listed] == ([] if back else rows)


@pytest.mark.parametrize("inside", [True, False], ids=["leaves", "enters"])
def test_incremental_matches_full_modport_branch(tmp_path: Path, inside: bool) -> None:
    """An entry of a modport that moves into a branch or out of one (#541)."""

    def text(branch: bool) -> str:
        entry = "`ifdef S\n input dbg,\n`endif\n" if branch else " input dbg,\n"
        return (
            "interface axis_if; logic tvalid, tready, dbg; logic [7:0] tdata;\n"
            f"modport master (output\n tvalid,\n{entry} tdata, input tready);\nendinterface\n"
        )

    path = tmp_path / "bus.sv"
    path.write_text(text(inside))
    (tmp_path / "top.sv").write_text("module top; axis_if b(); endmodule\n")
    run_build(tmp_path)
    path.write_text(text(not inside))
    _update(tmp_path)
    updated = _tables(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize("back", [False, True])
@pytest.mark.parametrize(
    ("file", "text", "way"),
    [
        ("bus.sv", None, "output"),
        ("bus.sv", "typedef logic bus_if;\n", "output"),
        ("bus.sv", "interface bus_if; logic v, w; endinterface\n", None),
        (
            "c.sv",
            "module c(output logic q, input logic i, bus_if b); assign q = 0; endmodule\n",
            None,
        ),
        ("c.sv", "module c(output logic q, logic b); assign q = 0; endmodule\n", "output"),
        ("top.sv", "module top; endmodule\n", None),
        ("new.sv", "interface bus_if; endinterface\n", None),
    ],
)
def test_incremental_matches_full_interface_port_direction(
    tmp_path: Path, file: str, text: str | None, way: str | None, back: bool
) -> None:
    """The direction of ``bus_if b`` follows what ``bus_if`` is (#542)."""
    files = {
        "bus.sv": "interface bus_if; logic v; endinterface\n",
        "c.sv": "module c(output logic q, bus_if b); assign q = 0; endmodule\n",
        "top.sv": "module top; bus_if i(); logic q; c u(.q, .b(i)); endmodule\n",
    }
    for name, held in files.items():
        (tmp_path / name).write_text(held)
    run_build(tmp_path)
    path = tmp_path / file
    if text is None:
        path.unlink()
    else:
        path.write_text(text)
    if back:
        _update(tmp_path)
        if file in files:
            path.write_text(files[file])
        else:
            path.unlink()
    _update(tmp_path)
    updated = _tables(tmp_path)
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    (port,) = (d for _n, d in graph.nodes(data=True) if d["qualified_name"] == "c.b")
    assert port["attrs"].get("direction") == (None if back else way)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #587: constants of packages as indices -----------------------------------

_SHARED_K = "  parameter int K = 2;\n"


@pytest.mark.parametrize(
    ("file", "old", "new", "before", "after", "whole"),
    [
        # The value alone needs no link of the whole design.
        ("pk.sv", "ZERO = 0", "ZERO = 1", "n_flop", "multi_bit_n_flop", False),
        ("pk.sv", "ZERO = 0", "ONE = 1", "n_flop", "multi_bit_n_flop", True),
        ("pk.sv", _SHARED_K, _SHARED_K + "  int U;\n", "n_flop", "n_flop", True),
        (
            "pk.sv",
            "  parameter int ZERO = 0;\n",
            "  int ZERO;\n",
            "n_flop",
            "multi_bit_n_flop",
            True,
        ),
        ("top.sv", "import pk::ZERO;", "import other::*;", "n_flop", "multi_bit_n_flop", False),
        ("pk.sv", None, None, "n_flop", "multi_bit_n_flop", True),
    ],
    ids=["value", "name", "more", "variable", "import", "file"],
)
@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
def test_incremental_matches_full_shared_constants(
    tmp_path: Path,
    fixtures_dir: Path,
    file: str,
    old: str | None,
    new: str | None,
    before: str,
    after: str,
    whole: bool,
    back: bool,
) -> None:
    """update == build when what an index means changes in another file."""

    def verdicts() -> set[str]:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return {
            (e["synchronizer"] or {"kind": e["why"]})["kind"]
            for e in payload["cdc_suspects"]
            if ".two_places." in f".{e['driver_id'].split(':')[-1]}"
        }

    for name in ("again.sv", "pk.sv", "top.sv"):
        shutil.copy(fixtures_dir / "cdc_shared_constants" / name, tmp_path)
    path = tmp_path / file
    text = path.read_text()

    def edit(there: bool) -> None:
        if not there:
            path.write_text(text)
        elif old is None or new is None:
            path.unlink()
        else:
            _replace(tmp_path, file, old, new)

    edit(back)
    run_build(tmp_path)
    assert (after if back else before) in verdicts()
    edit(not back)
    report = _update_report(tmp_path)
    assert report.build is not None
    if not back:
        assert report.build.incremental_link is not whole
    updated = _tables(tmp_path)
    assert (before if back else after) in verdicts()
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize("seed", range(6))
def test_random_edits_of_shared_constants(tmp_path: Path, seed: int) -> None:
    """Each update of a random sequence of edits is as a fresh build."""
    rng = random.Random(587 + seed)
    rows = [
        "parameter int {} = {};",
        "typedef enum {{Z{0}, {0}}} e_{0};",
        "int {};",
        "logic [7:0] {};",
        "",
        "export pk::{};",
    ]

    def package(name: str) -> str:
        items = [rng.choice(rows).format(n, rng.randint(0, 3)) for n in "KL"]
        return f"package {name}; import pk::*; {' '.join(items)} endpackage\n"

    def unit(name: str) -> str:
        index = rng.choice(["K", "L", "K + 1", "pk::K", "pj::L", "$unit::K", "M"])
        head = rng.choice(["", "localparam int K = 1;\n", "localparam int M = 2;\n"])
        imports = rng.choice(
            ["import pk::*;", "import pj::*;", "import pk::K;", "", "import gone::*;"]
        )
        return (
            f"{head}module {name} (input logic ca, cb, input logic [7:0] d, output logic r, t);\n"
            f"  {imports} logic [7:0] q; logic s, u; always_ff @(posedge ca) q <= d;\n"
            f"  always_ff @(posedge cb) begin s <= q[{index}]; r <= s; end\n"
            f"  always_ff @(posedge cb) begin u <= q[1]; t <= u; end\nendmodule\n"
        )

    makers = {
        "pk.sv": lambda: package("pk").replace("import pk::*; ", "").replace("export pk", "// "),
        "pj.sv": lambda: package("pj"),
        "a.sv": lambda: unit("a"),
        "b.sv": lambda: unit("b"),
    }
    for name, make in makers.items():
        (tmp_path / name).write_text(make())
    run_build(tmp_path)
    for step in range(6):
        name = rng.choice(sorted(makers))
        path = tmp_path / name
        if path.exists() and rng.random() < 0.2:
            path.unlink()
        else:
            path.write_text(makers[name]())
        _update(tmp_path)
        updated = _tables(tmp_path)
        run_build(tmp_path)
        assert updated == _tables(tmp_path), (step, name)


def test_incremental_matches_full_comments(tmp_path: Path, fixtures_dir: Path) -> None:
    """#588: a comment that comes or goes in an expression changes nothing."""

    def crossings() -> list[tuple[str, str]]:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return sorted(
            (e["signal_name"], (e["synchronizer"] or {"kind": e["why"]})["kind"])
            for e in payload["cdc_suspects"]
        )

    shutil.copy(fixtures_dir / "cdc_comments" / "top.sv", tmp_path)
    run_build(tmp_path)
    before = crossings()
    assert {kind for _name, kind in before} == {"gray", "n_flop"}
    for old, new in (
        ("b ^ /* gray */ (b", "b ^ (b"),
        ("b ^  // gray\n", "b ^\n"),
        ("*)  // first stage\n", "*) // no reset // here\n"),
        ("b ^ (b", "b /* and */ ^ (b"),
    ):
        _replace(tmp_path, "top.sv", old, new)
        _update(tmp_path)
        updated = _tables(tmp_path)
        assert crossings() == before
        run_build(tmp_path)
        assert updated == _tables(tmp_path), new


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("parameter type T = logic, parameter int K", "parameter int K"),
        ("type T = logic, U = logic, parameter", "type U = logic, T = logic, parameter"),
        ("T = logic, U = logic, parameter int A", "T = logic, parameter int B = 0, A"),
        ("parameter int A = 0, int K = 0", "parameter int K = 0, type A = logic"),
        ("#(parameter type T = logic, U", "#(localparam type T = logic, U"),
    ],
    ids=["gone", "swapped", "value", "behind", "local"],
)
@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
def test_incremental_matches_full_type_parameters(
    tmp_path: Path, fixtures_dir: Path, old: str, new: str, back: bool
) -> None:
    """#586: the overrides stand in a file that the edit does not touch."""
    for name in ("el.sv", "top.sv"):
        shutil.copy(fixtures_dir / "type_parameter" / name, tmp_path)
    if back:
        _replace(tmp_path, "el.sv", old, new)
        old, new = new, old
    run_build(tmp_path)
    before = _tables(tmp_path)
    _replace(tmp_path, "el.sv", old, new)
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert updated != before
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize(
    ("old", "new", "listed"),
    [
        ("o[i] <= d[i+2];", "begin o[i] <= d[i+2]; #1; end", True),
        ("for (i = 0; i < 2; i = i + 1) o[i]", "for (; i < 2; i = i + 1) o[i]", True),
        ("i = i + 1) o[i]", "i++) o[i]", False),
    ],
)
@pytest.mark.parametrize("back", [False, True])
def test_incremental_matches_full_shared_loop_variable(
    tmp_path: Path, fixtures_dir: Path, old: str, new: str, listed: bool, back: bool
) -> None:
    """`i` of two loops becomes a crossing, or none, with an edit of one loop (#750)."""

    def crosses() -> bool:
        payload = json.loads(_clock_summary(tmp_path) or "{}")
        return any(":two_loops.i" in e["signal_id"] for e in payload["cdc_suspects"])

    shutil.copy(fixtures_dir / "cdc_shared_loop_variable" / "top.sv", tmp_path)
    if back:
        _replace(tmp_path, "top.sv", old, new)
        old, new = new, old
    run_build(tmp_path)
    assert crosses() is (listed and back)
    _replace(tmp_path, "top.sv", old, new)
    run_update(tmp_path)
    updated = _tables(tmp_path)
    assert crosses() is (listed and not back)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize(
    ("old", "new", "listed"),
    [
        (".K(2)", ".K(1)", True),
        ("  rx #(.K(3)) u1 (cb, w, q[1]);", "", False),
        (".K(3)", ".K(d)", True),
        ("endmodule", "  defparam u1.K = 1;\nendmodule", True),
    ],
    ids=["value", "one", "unknown", "defparam"],
)
@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
def test_incremental_matches_full_parameter_values(
    tmp_path: Path, fixtures_dir: Path, old: str, new: str, listed: bool, back: bool
) -> None:
    """#753: the select stands in a file that the edit of an instance does not touch."""

    def crosses() -> bool:
        return bool(json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspects"])

    text = (fixtures_dir / "cdc_parameter_values" / "top.sv").read_text()
    unit, top = text.split("endmodule\n", 1)
    (tmp_path / "rx.sv").write_text(unit + "endmodule\n")
    (tmp_path / "top.sv").write_text(top)
    if back:
        _replace(tmp_path, "top.sv", old, new)
        old, new = new, old
    run_build(tmp_path)
    assert crosses() is (listed and back)
    if old:
        _replace(tmp_path, "top.sv", old, new)
    else:
        (tmp_path / "top.sv").write_text(top)
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert crosses() is (listed and not back)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (".I(0)", ".I(1)"),
        ("    .I(0)\n", ""),
        ("`ifdef X\n    .I(0)\n`else\n    .I(1)\n`endif\n", ""),
    ],
    ids=["value", "default", "none"],
)
@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
def test_incremental_matches_full_override_branches(
    tmp_path: Path, fixtures_dir: Path, old: str, new: str, back: bool
) -> None:
    """#760: the override of a skipped branch stands in another file than the select."""

    def crosses() -> bool:
        return bool(json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspects"])

    text = (fixtures_dir / "cdc_override_branches" / "top.sv").read_text()
    unit, top = text.split("endmodule\n", 1)
    assert old in top
    tops = [top, top.replace(old, new)]
    if back:
        tops.reverse()
    (tmp_path / "w.sv").write_text(unit + "endmodule\n")
    (tmp_path / "top.sv").write_text(tops[0])
    run_build(tmp_path)
    assert crosses() is not back
    (tmp_path / "top.sv").write_text(tops[1])
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert crosses() is back
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize(
    ("old", "new", "crosses"),
    [
        ("t = v[1];", "t = v[2];", False),
        ("y = t;", "y = v[1];", True),
        ("    automatic logic t;\n", "", None),
    ],
    ids=["value", "in_place", "undeclared"],
)
@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
def test_incremental_matches_full_process_variables(
    tmp_path: Path, fixtures_dir: Path, old: str, new: str, crosses: bool | None, back: bool
) -> None:
    """#767: the variable of a process gets another value, or goes."""
    text = (fixtures_dir / "cdc_process_variables" / "top.sv").read_text()
    assert old in text
    texts = [text, text.replace(old, new)]
    if back:
        texts.reverse()
    (tmp_path / "top.sv").write_text(texts[0])
    run_build(tmp_path)
    (tmp_path / "top.sv").write_text(texts[1])
    _update(tmp_path)
    updated = _tables(tmp_path)
    rows = json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspects"]
    if back or crosses is not None:
        assert bool(rows) is (back or crosses)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
def test_incremental_matches_full_process_variable_index(tmp_path: Path, back: bool) -> None:
    """#767: the index in a variable of the process turns from a constant into a net."""

    def kind() -> str | None:
        (row,) = json.loads(_clock_summary(tmp_path) or "{}")["cdc_suspects"]
        return (row["synchronizer"] or {}).get("kind")

    text = (
        "module top(input logic ca, cb, input logic [3:0] d, output logic q);\n"
        "  logic [3:0] a; logic s;\n  always_ff @(posedge ca) a <= d;\n"
        "  always_ff @(posedge cb) begin\n    automatic int g; g = 2; s <= a[g]; q <= s;\n"
        "  end\nendmodule\n"
    )
    texts = [(text, "multi_bit_n_flop"), (text.replace("g = 2;", "g = d[1:0];"), None)]
    if back:
        texts.reverse()
    (tmp_path / "top.sv").write_text(texts[0][0])
    run_build(tmp_path)
    assert kind() == texts[0][1]
    (tmp_path / "top.sv").write_text(texts[1][0])
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert kind() == texts[1][1]
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


@pytest.mark.parametrize("back", [False, True])
def test_incremental_matches_full_generate_stages(tmp_path: Path, back: bool) -> None:
    """A stage in a generate loop follows an edit of its index (#749)."""
    path = tmp_path / "top.sv"
    text = (
        "module top(input logic ca, cb, input logic [1:0] s, input logic [3:0] d,\n"
        "           output logic [3:0] o);\n"
        "  logic [3:0] w, m;\n"
        "  always_ff @(posedge ca) w <= d;\n"
        "  for (genvar g = 0; g < 4; g++) begin : l\n"
        "    always_ff @(posedge cb) begin m[g] <= w[g]; o[g] <= m[g]; end\n"
        "  end\n"
        "endmodule\n"
    )
    path.write_text(text)
    run_build(tmp_path)
    assert _package_crossings(tmp_path) == [("w", "multi_bit_n_flop")]
    path.write_text(text.replace("w[g]", "w[s]"))
    if back:
        _update(tmp_path)
        path.write_text(text)
    _update(tmp_path)
    updated, listed = _tables(tmp_path), _package_crossings(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)
    assert listed == [("w", "multi_bit_n_flop" if back else "logic_in_chain")]


@pytest.mark.parametrize("step", [1, 0])
def test_incremental_matches_full_generate_index(tmp_path: Path, step: int) -> None:
    """A stage in a generate loop follows a parameter that another file sets (#773)."""
    (tmp_path / "leaf.sv").write_text(
        "module leaf #(parameter K = 1) (input logic ca, cb, input logic [3:0] d,\n"
        "                                output logic [3:0] o);\n"
        "  logic [3:0] w, m;\n"
        "  always_ff @(posedge ca) w <= d;\n"
        "  for (genvar g = 0; g < 4; g++) begin : l\n"
        "    always_ff @(posedge cb) begin m[g] <= w[3-K*g]; o[g] <= m[g]; end\n"
        "  end\n"
        "endmodule\n"
    )
    path = tmp_path / "top.sv"
    text = (
        "module top(input logic ca, cb, input logic [3:0] d, output logic [3:0] o);\n"
        "  leaf #(.K({})) u(.ca, .cb, .d, .o);\n"
        "endmodule\n"
    )
    path.write_text(text.format(1 - step))
    run_build(tmp_path)
    path.write_text(text.format(step))
    _update(tmp_path)
    updated, listed = _tables(tmp_path), _package_crossings(tmp_path)
    run_build(tmp_path)
    assert updated == _tables(tmp_path)
    assert listed == [("w", "multi_bit_n_flop" if step else "logic_in_chain")]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("({v[1], s.b} == 2'b11)", "({v[1], (s.b)} == 2'b11)"),
        ("({v[1], s.b} == 2'b11)", "({v[1], s.b} == )"),
        ("({v[1], s.b} == 2'b11)", "d"),
        ("sub u_sub (.i(({d, s.a, s.b})), .o(u));", "sub u_sub (.i(({d, d, d})), .o(u));"),
    ],
    ids=["by_hand", "wrong", "no_list", "port"],
)
@pytest.mark.parametrize("back", [False, True], ids=["forth", "back"])
def test_incremental_matches_full_member_lists(
    tmp_path: Path, fixtures_dir: Path, old: str, new: str, back: bool
) -> None:
    """#757: a statement with a list that the grammar rejects comes or goes."""
    text = (fixtures_dir / "member_lists" / "top.sv").read_text()
    assert old in text
    texts = [text, text.replace(old, new, 1)]
    if back:
        texts.reverse()
    (tmp_path / "top.sv").write_text(texts[0])
    run_build(tmp_path)
    before = _tables(tmp_path)
    (tmp_path / "top.sv").write_text(texts[1])
    _update(tmp_path)
    updated = _tables(tmp_path)
    assert updated != before
    run_build(tmp_path)
    assert updated == _tables(tmp_path)


# -- #821: a mux select moved onto or off the synchronized control -------------


@pytest.mark.parametrize("back", [False, True], ids=["off_sync", "onto_sync"])
def test_incremental_matches_full_gate_qualifier(
    tmp_path: Path, fixtures_dir: Path, back: bool
) -> None:
    """#821: the hold mux of ``next`` selects on ``s2`` (a ``handshake``) or on
    the raw ``v_a`` (unsynchronized); ``update`` must flip it like ``build``."""
    text = (fixtures_dir / "cdc_gate_qualifier" / "top.sv").read_text()
    old = "wire [7:0] next = s2 ? data_a : dout;"
    assert old in text
    texts = [text, text.replace(old, "wire [7:0] next = v_a ? data_a : dout;", 1)]
    if back:
        texts.reverse()
    (tmp_path / "top.sv").write_text(texts[0])
    run_build(tmp_path)
    (tmp_path / "top.sv").write_text(texts[1])
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    entries = json.loads(incremental or "{}")["cdc_suspects"]
    sync = {e["signal_name"]: e["synchronizer"] for e in entries}["next"]
    assert (sync is not None and sync["kind"] == "handshake") is back


# -- #823: a flop moved onto or off another reset domain -----------------------


@pytest.mark.parametrize("back", [False, True], ids=["onto_source_reset", "off_it"])
def test_incremental_matches_full_reset_data(
    tmp_path: Path, fixtures_dir: Path, back: bool
) -> None:
    """#823: ``q`` reads ``a`` under ``rst_b_n`` (listed) or ``rst_a_n`` (not);
    ``update`` must flip it like ``build``."""
    text = (fixtures_dir / "rdc_reset_data" / "top.sv").read_text()
    old = "always @(posedge clk or negedge rst_b_n) if (!rst_b_n) q <= 1'b0; else q <= a;"
    assert old in text
    new = old.replace("rst_b_n", "rst_a_n")
    texts = [text, text.replace(old, new, 1)]
    if back:
        texts.reverse()
    (tmp_path / "top.sv").write_text(texts[0])
    run_build(tmp_path)
    (tmp_path / "top.sv").write_text(texts[1])
    _update(tmp_path)
    incremental = _clock_summary(tmp_path)
    run_build(tmp_path)
    assert incremental == _clock_summary(tmp_path)
    entries = json.loads(incremental or "{}")["rdc_data_crossings"]
    listed = ("top.always@7", "top.always@8") in {(e["launcher"], e["reader"]) for e in entries}
    assert listed is back
