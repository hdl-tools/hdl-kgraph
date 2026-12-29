"""Parity tests for the bounded SQL-native summaries (#128 v2).

``storage/summaries.clock_summary_sql`` / ``uvm_summary_sql`` must be byte-identical
to the NetworkX oracles ``graph/summary.clock_summary`` / ``uvm_summary`` — that
equivalence is the whole contract (it lets the out-of-core fallback replace a full
graph load). These tests pin it on the fixtures and exercise the ``GraphQuery`` seam
end-to-end.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import (
    clock_summary_sql,
    power_summary_sql,
    reset_summary_sql,
    uvm_summary_sql,
)

# Fixture sets that exercise clocks/CDC, incl. cross-language net aliasing.
_FIXTURE_SETS = [
    ["two_clock_cdc.sv"],
    ["dataflow.sv"],
    ["two_clock_cdc.sv", "dataflow.sv", "dataflow.vhd"],
    # #176: a module instantiated on two clocks (collapse) and one instantiated
    # under two parents off a single clock (corroborated, must stay silent).
    ["multi_instance_clock.sv"],
    ["shared_leaf_clock.sv"],
    # An instance with two candidate module definitions: the oracle's
    # ``_formal_port`` takes the first match while the SQL join takes both, so
    # this pins that the collapse verdict does not diverge on ambiguity.
    ["uses_dup.sv", "dup_leaf_a.sv", "dup_leaf_b.sv"],
    ["dup_clk_top.sv", "dup_clk_leaf_a.sv", "dup_clk_leaf_b.sv"],
    ["multi_instance_reset.sv"],
    ["multi_instance_clock.sv", "shared_leaf_clock.sv", "two_clock_cdc.sv"],
    # #180: per-instance expansion — into a sub-hierarchy (with the same leaf
    # also used outside it), a mixed same-/cross-clock pair, an unresolvable
    # (recursive) collapse, and the last next to a resolvable one.
    ["multi_instance_nested.sv"],
    ["multi_instance_same_clock.sv"],
    ["multi_instance_recursive.sv"],
    ["multi_instance_recursive.sv", "multi_instance_clock.sv", "two_clock_cdc.sv"],
    ["multi_top_same_dut.sv"],
    ["multi_top_same_dut.sv", "multi_instance_nested.sv", "multi_instance_same_clock.sv"],
    # #180: a testbench tying two clock formals chains the real top's clocks.
    ["multi_top_tied_clocks.sv"],
    ["multi_top_tied_clocks.sv", "multi_top_same_dut.sv"],
    # #190: synchronizer classification (also pinned per fixture in
    # test_cdc_synchronizers.py), next to a per-instance expansion.
    ["sync_gray_fifo.sv", "sync_negative.sv", "sync_handshake.sv", "multi_instance_clock.sv"],
    # #193: one SoC under several tops (grouped by site, one domain entry per
    # declaration, a top in another file), and an `ifdef alternative next to a
    # recognized synchronizer (both-branches mode: the build gives no defines).
    ["cdc_multi_top.sv"],
    ["cdc_multi_top.sv", "cdc_multi_top_extra.sv"],
    ["cdc_branch_sync.sv"],
    ["cdc_branch_sync.sv", "cdc_multi_top.sv", "multi_instance_clock.sv", "sync_gray_fifo.sv"],
    # #198: clocks copied by a whole-net assign — the reproduction, the
    # negatives, an assign buffer expanded per instance, the stub-PLL shape and
    # an `ifdef alternative copy (both-branches mode).
    ["clock_assign_alias.sv"],
    ["clock_assign_negative.sv"],
    ["clock_assign_multi.sv"],
    ["clock_assign_pll_stub.sv", "clock_assign_ifdef.sv"],
    ["clock_assign_multi.sv", "clock_assign_alias.sv", "multi_instance_clock.sv"],
    # ... and a passthrough instantiated only in a generate branch, next to
    # the same shape instantiated unconditionally.
    ["clock_assign_cond_inst.sv", "clock_assign_uncond_inst.sv"],
    # #196/#197: a shared CDC module on several clock pairs, reused under
    # several parents and tops, next to its block testbench.
    ["cdc_reuse.sv"],
    ["cdc_reuse.sv", "cdc_reuse_extra.sv", "cdc_reuse_tb.sv"],
    ["cdc_reuse.sv", "cdc_reuse_tb_fifo.sv"],
    ["cdc_reuse.sv", "cdc_multi_top.sv", "cdc_branch_sync.sv"],
    # #201: resets resolved per instance (a reset local to an expanded module
    # too), a reset buffer, conditional reset copies, a testbench tying two
    # resets, and a pad buffer on both a clock and a reset.
    ["multi_instance_reset_sync.sv", "multi_instance_reset.sv"],
    ["reset_assign_buffer.sv", "reset_assign_cond.sv"],
    ["multi_top_tied_resets.sv", "multi_top_tied_clocks.sv"],
    ["subsystems_pad_buffers.sv", "cdc_multi_top.sv"],
    # #216: gated clocks joined to their source (ICG module per instance,
    # gated from gated, `ifdef arms) next to muxes, a divider, a blackbox cell
    # and disagreeing generate arms; and next to the #198 copies and negatives.
    # (In a subdirectory, so the corpus-wide tests do not copy it.)
    ["clocks/clock_gated.sv"],
    ["clocks/clock_gated.sv", "clock_assign_alias.sv", "clock_assign_negative.sv"],
    # #203: why a crossing is unsynchronized (logic before the synchronizer,
    # a single flop), next to the other reason codes.
    ["cdc_unsync_reason.sv"],
    ["cdc_unsync_reason.sv", "sync_negative.sv", "cdc_branch_sync.sv", "cdc_reuse.sv"],
    # #210: per-top copies of one clock folded (one a per-instance copy of the
    # SoC's own port), next to same-named clocks that must not fold, and the
    # #196/#197 testbenches whose clocks fold too.
    ["clock_fold_tops.sv"],
    ["clock_fold_tops.sv", "clock_fold_tops_tb.sv"],
    ["clock_fold_tops.sv", "clock_fold_tops_tb.sv", "cdc_reuse.sv", "cdc_reuse_tb.sv"],
    ["cdc_reuse.sv", "cdc_reuse_tb.sv", "cdc_reuse_tb_fifo.sv", "cdc_multi_top.sv"],
    # #213: crossings behind several combinational processes (two, three, a
    # loop) and a reset gating data, next to synchronizers, a per-instance
    # expansion and the #203 reasons.
    ["cdc_comb_depth.sv"],
    ["cdc_comb_depth.sv", "cdc_unsync_reason.sv", "sync_gray_fifo.sv", "multi_instance_clock.sv"],
    ["cdc_comb_depth.sv", "multi_instance_reset_sync.sv", "reset_assign_buffer.sv"],
    # #212: resets recognised by the if-template and the widened name rule,
    # and a process with two real clocks reported as skipped ("partial").
    ["reset_domain_word.sv"],
    ["two_clock_process.sv"],
    ["reset_domain_word.sv", "two_clock_process.sv", "multi_instance_clock.sv"],
    # #235: a req/ack bridge's payload captured under the synchronized
    # request (a registered edge detect too), next to captures without it and
    # the #190 handshake.
    ["handshake_bridge/hs_bridge.sv", "handshake_bridge/hs_bridge_negative.sv"],
    ["handshake_bridge/hs_bridge.sv", "sync_handshake.sv", "multi_instance_clock.sv"],
    # #218: async FIFO memories recognized from the pointers (the issue's
    # variants, the SoC shape per instance) next to unprotected memories.
    ["async_fifo/sync_async_fifo.sv", "async_fifo/sync_async_fifo_negative.sv"],
    [
        "async_fifo/sync_async_fifo_soc.sv",
        "async_fifo/sync_async_fifo_sync.sv",
        "sync_gray_fifo.sv",
    ],
    # #224: bit/part-select actuals as directed links — a generate loop of
    # synchronizers, part-selects, a bus with a raw driver too, the
    # per-instance expansion, dynamic selects and a clock bus (negatives), and
    # the combined read data of two FIFOs, a combinational process whose
    # assignments refute part of its process-grained launch; next to #218 and
    # #180 shapes.
    ["bitselect/bitsel_sync.sv"],
    ["bitselect/bitsel_refine.sv", "cdc_comb_depth.sv"],
    ["bitselect/bitsel_dynamic.sv", "bitselect/bitsel_expand.sv"],
    ["bitselect/bitsel_two_fifos.sv", "async_fifo/sync_async_fifo.sv"],
    [
        "bitselect/bitsel_sync.sv",
        "bitselect/bitsel_expand.sv",
        "multi_instance_clock.sv",
        "sync_gray_fifo.sv",
    ],
    # #223: SDC create_clock evidence resolved per instance path (a pad buffer
    # stub and a synchronizer shared by a clock and data; a block testbench
    # path), next to the recursive collapse it must not back.
    ["sdc_instances/sdc_shared_formal.sv", "sdc_instances/sdc_shared_formal.sdc"],
    [
        "sdc_instances/sdc_block_tb.sv",
        "sdc_instances/sdc_block_tb.sdc",
        "sdc_instances/sdc_shared_formal.sv",
        "multi_instance_recursive.sv",
    ],
    # #262: SDC false-path endpoints and pin clocks in one instance of a
    # module expanded per instance path, one analysed once for two
    # instances, one instantiated once, and a top-level net.
    ["sdc_exceptions/sdc_exc.sv", "sdc_exceptions/sdc_exc.sdc"],
    ["sdc_exceptions/sdc_exc.sv", "sdc_exceptions/sdc_exc_clocks.sdc"],
    ["sdc_exceptions/sdc_exc.sv", "sdc_exceptions/sdc_exc_clock_fp.sdc"],
    # #279: SDC clocks naming one instance of a module that makes its own
    # clocks (an MMCM black box or a parsed model): the module is expanded
    # per instance path; a glob naming every instance expands nothing.
    ["sdc_instance_clocks/inst_clk.sv", "sdc_instance_clocks/both.sdc"],
    ["sdc_instance_clocks/inst_clk.sv", "sdc_instance_clocks/u0.sdc"],
    [
        "sdc_instance_clocks/inst_clk.sv",
        "sdc_instance_clocks/mmcm_model.sv",
        "sdc_instance_clocks/nets.sdc",
    ],
    ["sdc_instance_clocks/inst_clk.sv", "sdc_instance_clocks/glob.sdc"],
    [
        "sdc_instance_clocks/inst_clk.sv",
        "sdc_instance_clocks/nest.sv",
        "sdc_instance_clocks/nest.sdc",
    ],
    # #296: an object under a failed guard expands nothing; a case analysis
    # on one instance expands the module and ties that copy; a clock on one
    # instance promotes no CLOCKED_BY edge.
    ["sdc_expansion_gaps/inst_clk.sv", "sdc_expansion_gaps/guard.sdc"],
    ["sdc_expansion_gaps/case_mux.sv", "sdc_expansion_gaps/case_u0.sdc"],
    ["sdc_expansion_gaps/case_mux.sv", "sdc_expansion_gaps/guard_case.sdc"],
    ["sdc_expansion_gaps/ev_clk.sv", "sdc_expansion_gaps/ev_u0.sdc"],
    # #270: clock groups spliced in with {*} from a list built by lappend,
    # and the in-use SoC shape where one group is appended under a condition
    # pass 1 cannot evaluate (left out).
    ["sdc_tcl_expansion/gtop.sv", "sdc_tcl_expansion/expand.sdc"],
    ["sdc_tcl_expansion/gtop.sv", "sdc_tcl_expansion/optional.sdc"],
    # #278: a list filled by a command pass 1 does not follow (append), and
    # a stale non-empty one (regexp): set_clock_groups is not read.
    ["sdc_empty_expansion/gtop.sv", "sdc_empty_expansion/append.sdc"],
    ["sdc_empty_expansion/gtop.sv", "sdc_empty_expansion/stale.sdc"],
    ["sdc_empty_expansion/gtop.sv", "sdc_empty_expansion/literal.sdc"],
    # #283: a clock created under a port guard, and the SoC's group of it
    # spliced in with {*}: read once the top-level port is known.
    ["sdc_port_guards/gtop.sv", "sdc_port_guards/guard.sdc"],
    ["sdc_port_guards/gtop.sv", "sdc_port_guards/groups.sdc"],
    # #295: absence, else, get_nets / get_pins, || and chunk-comparison guards.
    ["sdc_wider_guards/wtop.sv", "sdc_wider_guards/absent.sdc"],
    ["sdc_wider_guards/wtop.sv", "sdc_wider_guards/else.sdc"],
    ["sdc_wider_guards/wtop.sv", "sdc_wider_guards/nets.sdc"],
    ["sdc_wider_guards/wtop.sv", "sdc_wider_guards/pins.sdc"],
    ["sdc_wider_guards/wtop.sv", "sdc_wider_guards/or.sdc"],
    ["sdc_wider_guards/wtop.sv", "sdc_wider_guards/chunk.sdc"],
    # #304: foreach loops over get_* -quiet NAME as existence guards, and a
    # list built in them read per chunk.
    ["sdc_foreach_guards/ftop.sv", "sdc_foreach_guards/loop.sdc"],
    ["sdc_foreach_guards/ftop.sv", "sdc_foreach_guards/list.sdc"],
    ["sdc_foreach_guards/ftop.sv", "sdc_foreach_guards/missing.sdc"],
    # #512: one header in like-named modules of several files: a process, an
    # instance, tasks and generate blocks, and a black-box pin on a false path.
    [
        "update_shared_header/a.sv",
        "update_shared_header/b.sv",
        "update_shared_header/c.sv",
        "update_shared_header/cap.svh",
    ],
    [
        "shared_header_copies/rich_cross.sv",
        "shared_header_copies/rich_same.sv",
        "shared_header_copies/rich.svh",
        "update_shared_header/ff.sv",
    ],
    [
        "shared_header_copies/bb_first.sv",
        "shared_header_copies/bb_last.sv",
        "shared_header_copies/bb.svh",
        "shared_header_copies/bb.sdc",
    ],
    # #276: unsynchronized crossings between asynchronous clock groups stay
    # listed (`declared_async`), CDC and RDC.
    ["async_groups/async_groups.sv", "async_groups/async_groups.sdc"],
    ["rdc_sync/sdc_top.sv", "rdc_sync/sdc_top.sdc"],
    # #280: false paths with only -setup/-hold (or -rise/-fall) waive
    # nothing; both flags of a pair make a full false path. CDC and RDC.
    ["sdc_half_false_path/hfp.sv", "sdc_half_false_path/half.sdc"],
    ["sdc_half_false_path/hfp.sv", "sdc_half_false_path/full.sdc"],
    ["rdc_sync/sdc_top.sv", "sdc_half_false_path/rdc_half.sdc"],
    # #297: objects named only by -rise_* (or -fall_*) options cover one edge;
    # a -rise_* and a -fall_* on the same object waive it. CDC and RDC.
    ["sdc_edge_false_path/edge.sv", "sdc_edge_false_path/one_edge.sdc"],
    ["sdc_edge_false_path/edge.sv", "sdc_edge_false_path/both_edges.sdc"],
    ["sdc_half_false_path/hfp.sv", "sdc_edge_false_path/clocks.sdc"],
    ["rdc_sync/sdc_top.sv", "sdc_edge_false_path/rdc_edge.sdc"],
    # #305: false paths split per check (-setup/-hold) or transition
    # (-rise/-fall) on the same objects or clock pair waive like one plain
    # command; a diagonal split does not. CDC and RDC.
    ["sdc_split_false_path/split.sv", "sdc_split_false_path/split.sdc"],
    ["sdc_split_false_path/split.sv", "sdc_split_false_path/diagonal.sdc"],
    ["sdc_split_false_path/split.sv", "sdc_split_false_path/clocks.sdc"],
    ["rdc_sync/sdc_top.sv", "sdc_split_false_path/rdc_split.sdc"],
    # #314: a false path's -from / -through / -to options matched together,
    # halves combined per crossing, per-instance ends, undecided captures.
    # CDC and RDC.
    ["sdc_joint_false_path/joint.sv", "sdc_joint_false_path/joint.sdc"],
    ["sdc_joint_false_path/rdc.sv", "sdc_joint_false_path/rdc.sdc"],
    ["sdc_joint_false_path/perinst.sv", "sdc_joint_false_path/perinst.sdc"],
    ["sdc_joint_false_path/undecided.sv", "sdc_joint_false_path/undecided.sdc"],
    # #315: a clock false path with only -from or only -to clocks covers
    # every clock on the other side, in its direction only. CDC and RDC.
    ["sdc_one_sided_clock_false_path/os.sv", "sdc_one_sided_clock_false_path/from.sdc"],
    ["sdc_one_sided_clock_false_path/os.sv", "sdc_one_sided_clock_false_path/to.sdc"],
    ["sdc_one_sided_clock_false_path/rdc.sv", "sdc_one_sided_clock_false_path/to.sdc"],
    # #316: synthesized register names (get_cells a_q_reg, get_pins
    # a_q_reg/D) at the flop's end of a crossing, per instance path, a data
    # pin not covering a reset, and a non-flop said. CDC and RDC.
    ["sdc_register_names/regs.sv", "sdc_register_names/regs.sdc"],
    ["sdc_register_names/hier.sv", "sdc_register_names/hier.sdc"],
    ["sdc_register_names/rdc.sv", "sdc_register_names/rdc.sdc"],
    # #328: Design Compiler bits (a vector only), reset pins covering the
    # reset crossing only (CDC and RDC), CE as a data pin, glob stems,
    # -through output pins, and w_reg[0] beside a non-array instance.
    ["sdc_register_forms/forms.sv", "sdc_register_forms/forms.sdc"],
    ["sdc_register_forms/forms.sv", "sdc_register_forms/through.sdc"],
    ["sdc_register_forms/inst.sv", "sdc_register_forms/inst.sdc"],
    # #329: get_cells naming a hierarchical instance stands for the flops
    # under it (-to, a nested -from, a joint one, a reset and its RDC); one
    # with no flop is said, -through one is matched (#340), and a module
    # instantiated twice is expanded for the one named.
    ["sdc_cell_instances/cells.sv", "sdc_cell_instances/cells.sdc"],
    ["sdc_cell_instances/split.sv", "sdc_cell_instances/split.sdc"],
    # #343: get_cells paths (u_top/u_sync, -hierarchical u_a/u_b/u_sync), an
    # array element (undecided), a generate loop (gen_blk[*].u_sync), a path
    # to an instance with no flop and one that matches nothing.
    ["sdc_cell_paths/paths.sv", "sdc_cell_paths/paths.sdc"],
    # #519: registers written as concurrent assignments.
    ["vhdl_register/forms.vhd"],
    ["vhdl_register/reset.vhd"],
    ["vhdl_register/comb.vhd"],
    ["vhdl_register/clear.vhd"],
    # #520: expressions on ports.
    ["port_expression/cells.sv", "port_expression/forms.sv"],
    ["port_expression/cells.sv", "port_expression/top.sv"],
    ["port_expression/top.vhd"],
    # #574: selects in VHDL port maps.
    ["port_expression/selects.vhd"],
    # #606: inverters in front of and inside synchronizers.
    ["cdc_inverter/top.sv"],
    ["cdc_inverter/top.vhd"],
    # #620: struct members the grammar takes for method calls.
    ["cdc_member/top.sv"],
    ["cdc_reset_bit/top.sv"],
    ["cdc_index_target/top.sv"],
    ["cdc_hold/top.sv"],
    ["vhdl_library_names/top.vhd"],
    ["cdc_async_control/top.sv"],
    ["cdc_element_clock/top.sv"],
    ["vhdl_classic_edge/top.vhd"],
    ["cdc_reset_data/top.sv"],
    ["cdc_reset_data/top.vhd"],
    # #651: one buffer module on a reset and on data.
    ["cdc_shared_reset_buffer/top.sv"],
    ["cdc_shared_reset_buffer/top.vhd"],
    # #656: one synchronizer cell, right in one place and wrong in another.
    ["cdc_shared_synchronizer/top.sv"],
    ["cdc_shared_synchronizer/top.vhd"],
    ["cdc_shared_synchronizer/blocks.sv"],
    ["cdc_bit_synchronizers/cells.sv", "cdc_bit_synchronizers/top.sv"],
    ["cdc_bit_synchronizers/cells.sv", "cdc_bit_synchronizers/fifo.sv"],
    ["type_parameter/el.sv", "type_parameter/top.sv"],  # #586
    # #587
    [f"cdc_shared_constants/{name}.sv" for name in ("again", "pk", "top")],
    ["cdc_comments/top.sv"],  # #588
    ["cdc_shared_loop_variable/top.sv"],  # #750
    # Variables of a package and of $unit (#573).
    ["package_nets/pkg.sv", "package_nets/units.sv"],
    ["package_nets/unit.sv", "package_nets/unit.svh"],
    ["package_nets/pkg.vhd", "package_nets/units.vhd"],
    ["package_subroutines/pkg.sv", "package_subroutines/top.sv"],
    ["hier_names/design.sv"],
    ["external_names/design.vhd"],
    ["interface_ports/design.sv"],
    ["bind/design.sv"],
    # #721: subroutines and clocking blocks of an interface and a module.
    [f"interface_calls/{n}" for n in ("bif.sv", "design.sv")],
    # #727: an index of a hierarchical name, constant or not.
    [f"path_index/{n}" for n in ("bif.sv", "design.sv")],
    # #658: one buffer module on a clock and on data, without a plain net there.
    ["cdc_shared_clock_buffer/top.sv"],
    ["cdc_shared_clock_buffer/top.vhd"],
    # #657: a tied net on one instance of a module, and a tied pin.
    ["cdc_tie_instances/top.sv", "cdc_tie_instances/top.sdc"],
    ["cdc_tie_instances/top.vhd", "cdc_tie_instances/top.sdc"],
    # #685: synchronizer cells on the bits of a vector.
    ["cdc_synchronizer_bits/top.sv", "cdc_synchronizer_bits/clocks.sdc"],
    # #688: a register of which one bit is a clock.
    ["cdc_clock_register_bit/top.sv", "cdc_clock_register_bit/clocks.sdc"],
    ["cdc_clock_register_bit/top.vhd"],
    # #579: connections of `ifdef branches that stand for each other.
    ["positional_branches/top.sv"],
    ["positional_branches/commas.sv"],
    # #629: user-defined primitives, declared in another file.
    ["primitives/cells.v", "primitives/top.v"],
    # #639: `ifdef branches that connect another clock or reset to an instance.
    ["branch_clocks/top.sv"],
    ["branch_clock_nets/top.sv"],
    ["branch_signals/top.sv"],
    # #720: `.*` beside connections by name.
    ["wildcard_named/top.sv"],
    # #723: registers of one instance on the nets of another.
    ["joined_instance_drivers/extra.sv"],
    ["joined_instance_drivers/names.sv"],
    # #735: `ifdef branches of a list that end without a comma.
    ["branch_ends/top.sv"],
    # #763: branches in front of the ports of an instance.
    ["instance_branches/cells.sv", "instance_branches/top.sv"],
    # #577: attributes in positional connection lists.
    ["connection_attribute/top.sv"],
    # #569: an instance whose first positional connection is a bit select.
    ["bit_select_instance/top.sv"],
    # #538: `undefineall, also of a macro an earlier file defines.
    ["undefineall/a_cfg.sv", "undefineall/top.sv"],
    # #352: get_cells paths through VHDL generate statements (for, if,
    # nested) under a parent instance: waived, an iteration undecided, a
    # block that is not there matches no net.
    ["vhdl_generate_cells/gen.vhd", "vhdl_generate_cells/gen.sdc"],
    # #423: VHDL instances, nets, ports and registers named in another case
    # (set_false_path, set_case_analysis, create_clock, a generated clock's
    # -source, below a generate label), and mixed-language paths where only
    # the VHDL steps match in any case.
    ["sdc_vhdl_case/up.vhd", "sdc_vhdl_case/upper.sdc"],
    ["sdc_vhdl_case/up.vhd", "sdc_vhdl_case/clock.sdc"],
    ["sdc_vhdl_case/gen.vhd", "sdc_vhdl_case/gen.sdc"],
    ["sdc_vhdl_case/vt.vhd", "sdc_vhdl_case/sleaf.sv", "sdc_vhdl_case/vt.sdc"],
    ["sdc_vhdl_case/st.sv", "sdc_vhdl_case/vleaf.vhd", "sdc_vhdl_case/st.sdc"],
    # #350: register names under an indexed path (u_arr[*]/q_reg), an
    # element (undecided), a generate loop and an if-generate block, and a
    # path that matches nothing.
    ["sdc_register_paths/paths.sv", "sdc_register_paths/paths.sdc"],
    # #351: flattened netlist names: a loop iteration (alone and as a
    # register's instance, undecided), a parent and child folded together
    # and an if-generate block (waived), a real instance of a flattened
    # name, and a name two readings match (named by neither).
    ["sdc_flattened_names/flat.sv", "sdc_flattened_names/flat.sdc"],
    # #349: one element of an array or iteration of a loop, analysed per
    # element: an array of constant size and a loop with literal or
    # parameter-resolved bounds (every element), a register under an element,
    # one past the element cap (undecided) and one that names nothing.
    ["sdc_element_expansion/elements.sv", "sdc_element_expansion/elements.sdc"],
    # #366: {u_arr[*]} and {gen_blk[*].u_sync} expand a shared module per
    # instance path (#279) instead of staying undecided.
    ["sdc_array_wildcard/shared.sv", "sdc_array_wildcard/wildcard.sdc"],
    # #367: register/pin/net path into a module that #180 already expands
    # under another parent still expands along the path's own parent.
    ["sdc_expansion_overlap/overlap.sv", "sdc_expansion_overlap/overlap.sdc"],
    # #370: parameter, localparam, generic and instantiation-override bounds
    # for generate loops and instance arrays (SV and VHDL), plus unknown
    # bounds staying undecided.
    ["sdc_param_bounds/params.sv", "sdc_param_bounds/params.sdc"],
    ["sdc_param_bounds/vparams.vhd", "sdc_param_bounds/vparams.sdc"],
    # #369: per-element slicing of SV instance-array port connections (packed
    # buses, multi-bit formals, parameter-sized arrays, broadcast boundaries).
    ["sdc_array_port_slice/case_a.sv", "sdc_array_port_slice/case_a.sdc"],
    ["sdc_array_port_slice/case_b.sv", "sdc_array_port_slice/case_b.sdc"],
    # #371: if-generate and case-generate nested inside for-generate (SV and VHDL).
    ["sdc_nested_generate/nested.sv", "sdc_nested_generate/nested_sv.sdc"],
    ["sdc_nested_generate/nested.vhd", "sdc_nested_generate/nested_vhd.sdc"],
    # #340: -through get_cells, the paths through the instance's pins: a
    # comb pass-through, a capture under it (and an RDC), a nested path in a
    # joint command, some paths only (undecided), one on no crossing's path.
    ["sdc_through_cells/through.sv", "sdc_through_cells/through.sdc"],
    # #324: a joint false path's -to get_ports object ends at the port, not
    # at the flop that drives it: it waives no crossing. CDC and RDC, and a
    # block-level port.
    ["sdc_port_endpoint/ports.sv", "sdc_port_endpoint/ports.sdc"],
    ["sdc_port_endpoint/rdc.sv", "sdc_port_endpoint/rdc.sdc"],
    ["sdc_port_endpoint/hier.sv", "sdc_port_endpoint/hier.sdc"],
    # #342: a joint false path's -from output port (or -to input port) is
    # no startpoint (endpoint): it waives nothing and is noted. CDC and RDC.
    ["sdc_port_direction/ports.sv", "sdc_port_direction/joint.sdc"],
    ["sdc_port_direction/rdc.sv", "sdc_port_direction/rdc.sdc"],
    # #347: alone too, a top-level -from output port (and a sub-module port
    # on its net) waives nothing and is noted; another sub-module port still
    # waives its own net. CDC and RDC.
    ["sdc_port_direction/hier.sv", "sdc_port_direction/hier.sdc"],
    ["sdc_port_direction/rdc.sv", "sdc_port_direction/rlone.sdc"],
    # #348: a -through output port (joint or alone) waives nothing and is
    # noted, a -through input port is read as its net. CDC and RDC.
    ["sdc_port_direction/ports.sv", "sdc_port_direction/through.sdc"],
    ["sdc_port_direction/rdc.sv", "sdc_port_direction/rthrough.sdc"],
    # #368: a lone dropped get_ports match in [list ...] keeps a same-name
    # get_nets object in the same option.
    ["sdc_port_direction/ports.sv", "sdc_port_direction/lone_list.sdc"],
    # #365: lone -to [get_ports d] on a sub-module (inferred top here; configured
    # top parity checked in test_sql_clock_summary_matches_oracle_configured_sub_top).
    ["sdc_port_direction/sub_top.sv", "sdc_port_direction/sub_top.sdc"],
    # #327: a -through net on the combinational path between the launching
    # flop and the crossing net: waived, undecided on a reconvergent path,
    # inside an instance, and a reset tree (RDC).
    ["sdc_through_comb/chain.sv", "sdc_through_comb/chain.sdc"],
    ["sdc_through_comb/reconv.sv", "sdc_through_comb/reconv.sdc"],
    ["sdc_through_comb/hier.sv", "sdc_through_comb/hier.sdc"],
    ["sdc_through_comb/rdc.sv", "sdc_through_comb/rdc.sdc"],
    # #307: the half false path warning (sdc_half_false_path entries) is
    # said after linking: completed across SDC files, by another name for
    # the same net, or said when left alone.
    ["sdc_split_false_path/split.sv", "sdc_split_warning/rise.sdc", "sdc_split_warning/fall.sdc"],
    ["sdc_split_false_path/split.sv", "sdc_split_warning/alias.sdc"],
    ["sdc_split_false_path/split.sv", "sdc_split_warning/alias_pin.sdc"],
    ["sdc_split_false_path/split.sv", "sdc_split_warning/rise.sdc"],
    # #309: get_* flags dropped (-quiet, -hierarchical, -nocase) or making
    # the command not read (-filter, -of_objects).
    ["sdc_query_flags/qtop.sv", "sdc_query_flags/quiet.sdc"],
    ["sdc_query_flags/qtop.sv", "sdc_query_flags/unknown.sdc"],
    # #326: a unique prefix of a query option (get_clocks -include) reads
    # as the option; an ambiguous one (get_nets -h) is not known.
    ["sdc_query_abbrev/top.sv", "sdc_query_abbrev/abbrev.sdc"],
    ["sdc_query_abbrev/top.sv", "sdc_query_abbrev/ambiguous.sdc"],
    # #311: get_clocks -include_generated_clocks adds the generated clocks
    # (a chain across SDC files) to a group or a clock-to-clock false path;
    # -master_clock, an unknown source and a loop.
    ["sdc_include_generated/gtop.sv", "sdc_include_generated/group.sdc"],
    [
        "sdc_include_generated/chain.sv",
        "sdc_include_generated/clocks.sdc",
        "sdc_include_generated/groups.sdc",
    ],
    [
        "sdc_include_generated/chain.sv",
        "sdc_include_generated/clocks.sdc",
        "sdc_include_generated/fp.sdc",
    ],
    ["sdc_include_generated/chain.sv", "sdc_include_generated/master.sdc"],
    ["sdc_include_generated/chain.sv", "sdc_include_generated/loop.sdc"],
    [
        "sdc_include_generated/chain.sv",
        "sdc_include_generated/clocks.sdc",
        "sdc_include_generated/joint.sdc",
    ],
    [
        "sdc_include_generated/chain.sv",
        "sdc_include_generated/clocks.sdc",
        "sdc_include_generated/from_only.sdc",
    ],
    [
        "sdc_include_generated/chain.sv",
        "sdc_include_generated/clocks.sdc",
        "sdc_include_generated/to_only.sdc",
    ],
    ["rdc_sync/sdc_top.sv", "sdc_include_generated/rdc.sdc"],
    # #325: a flagged group a failed guard turns off does not count as the
    # flag present; one whose guard holds does; an active flagged group
    # beside one turned off still expands.
    ["sdc_guarded_generated/top.sv", "sdc_guarded_generated/off.sdc"],
    ["sdc_guarded_generated/top.sv", "sdc_guarded_generated/on.sdc"],
    ["sdc_guarded_generated/top.sv", "sdc_guarded_generated/mixed.sdc"],
    # #322: undecided false paths and an untraceable generated clock, in
    # UNMATCHED_SOURCES order. CDC and RDC.
    ["sdc_unmatched_order/undecided.sv", "sdc_unmatched_order/c.sdc"],
    ["sdc_unmatched_order/rdc.sv", "sdc_unmatched_order/rdc.sdc"],
    # #227: crossings into a gate enable and an AND-OR mux select at depth,
    # and a `?:` mux select the cap still cuts (`clock_capped_count`), next to
    # the #216 gated clocks and the #213 depth fixture.
    ["clocks/clock_gate_enable_depth.sv"],
    ["clocks/clock_gate_enable_depth.sv", "clocks/clock_gated.sv", "cdc_comb_depth.sv"],
    # #226: synchronous bus-protocol resets (`presetn`, `hresetn`,
    # `s_axi_aresetn`) read by name, a reset net two processes from its
    # register, next to the #212 name/structure resets and the #213 depths.
    ["resets/apb_sync_reset.sv"],
    ["resets/apb_sync_reset.sv", "reset_domain_word.sv", "cdc_comb_depth.sv"],
    # #222: a scan-mode net tied by SDC set_case_analysis (by pin path, by
    # net path, an ambiguous bare port), next to the #213 depths, the #227
    # clock-network cap and a per-instance expansion.
    ["case_analysis/case_scan.sv", "case_analysis/case_scan.sdc"],
    ["case_analysis/case_scan.sv", "case_analysis/case_scan_net.sdc"],
    [
        "case_analysis/case_scan.sv",
        "case_analysis/case_scan.sdc",
        "case_analysis/case_scan_net.sdc",
        "cdc_comb_depth.sv",
        "clocks/clock_gate_enable_depth.sv",
        "multi_instance_clock.sv",
    ],
    # #225: reset-domain crossings — synchronized, raw, deep, after-sync,
    # wrong-domain and per-instance synchronizers; next to the #213 reset
    # depths, the #201 per-instance resets and the #180 expansion.
    ["rdc/rdc_sync.sv"],
    ["rdc/rdc_sync.sv", "cdc_comb_depth.sv", "multi_instance_reset_sync.sv"],
    ["rdc/rdc_sync.sv", "multi_instance_reset.sv", "multi_instance_clock.sv"],
    # ... and a scan reset mux whose select an SDC case analysis ties (#222).
    ["rdc/rdc_scan.sv", "rdc/rdc_scan.sdc", "rdc/rdc_sync.sv"],
    # #236: muxes, if/case and gates with a select tied by case analysis,
    # next to the #222 ties, the #225 scan reset mux and an expansion.
    ["tied_mux/tied_mux.sv", "tied_mux/tied_mux.sdc"],
    ["tied_mux/tied_sync.sv", "tied_mux/tied_mux.sdc", "rdc_sync/sync_reset.sv"],
    [
        "tied_mux/tied_mux.sv",
        "tied_mux/tied_mux.sdc",
        "case_analysis/case_scan.sv",
        "case_analysis/case_scan_net.sdc",
        "rdc/rdc_scan.sv",
        "rdc/rdc_scan.sdc",
        "multi_instance_clock.sv",
    ],
    # #239: gate primitives, task outputs and subroutine bodies as drivers and
    # readers (and their same-domain negatives), resets through them, next to
    # the #224 select links, the #216 gated clocks and the #213 depths.
    ["gate_task/gate_task.sv", "gate_task/gate_task_neg.sv"],
    ["gate_task/gate_task_more.sv", "gate_task/gate_task_reset.sv", "cdc_comb_depth.sv"],
    [
        "gate_task/gate_task.sv",
        "gate_task/gate_task_reset.sv",
        "bitselect/bitsel_sync.sv",
        "clocks/clock_gated.sv",
        "rdc/rdc_sync.sv",
    ],
    # #238: synchronous resets 0-3 processes deep, multi-clock launchers and
    # flops, SDC clock groups / false paths, next to the #225 asynchronous ones.
    ["rdc_sync/sync_reset.sv", "rdc_sync/multi_clock.sv"],
    ["rdc_sync/sdc_top.sv", "rdc_sync/sdc_top.sdc", "rdc_sync/sync_reset.sv"],
    ["rdc_sync/sync_reset.sv", "rdc/rdc_scan.sv", "rdc/rdc_scan.sdc", "rdc/rdc_sync.sv"],
    ["rdc_sync/multi_clock.sv", "two_clock_process.sv", "cdc_comb_depth.sv"],
    # #234: a cut list where one wide launch process competes with another
    # launcher in the same clock pair, alone and next to a scoped crossing.
    ["listing/crowding.sv"],
    ["listing/crowding.sv", "cdc_multi_top.sv", "two_clock_cdc.sv"],
    # #248: clock muxes the tool keeps apart (with no `[cdc] same_clock`
    # declared; _SAME_CLOCK_SETS declares them), one per instance path.
    ["same_clock/same_clock.sv", "same_clock/same_clock_two_mux.sv"],
    # #251: the documented PLL-stub example (reference through a scan mux, a
    # pass-through stub, a generate-picked core clock), undeclared.
    ["same_clock_pll/pll_stub_soc.sv"],
    # #250: SDC generated clocks that are their source (divide-by-1,
    # -combinational) next to a divide-by-2 and an inverted one, alone and
    # next to the #248 muxes and an SDC tie.
    ["sdc_same_clock/sdc_same_clock.sv", "sdc_same_clock/sdc_same_clock.sdc"],
    [
        "sdc_same_clock/sdc_same_clock.sv",
        "sdc_same_clock/sdc_same_clock.sdc",
        "same_clock/same_clock_two_mux.sv",
        "case_analysis/case_scan.sv",
        "case_analysis/case_scan.sdc",
    ],
    # #254: an SDC tie and a generated clock's -source that match no net,
    # and the same file with the names fixed.
    ["cdc_unmatched/unmatched.sv", "cdc_unmatched/unmatched_typo.sdc"],
    ["cdc_unmatched/unmatched.sv", "cdc_unmatched/unmatched_ok.sdc"],
    # #264: SDC clocks whose own objects match no net (a port typo, a
    # dividing generated clock on a missing instance); set_case_analysis in
    # a Tcl loop, and behind a condition on an object query.
    ["sdc_same_clock/sdc_same_clock.sv", "warning_gaps/clock_typo.sdc"],
    ["case_analysis/case_scan.sv", "warning_gaps/case_loop.sdc"],
    ["case_analysis/case_scan.sv", "warning_gaps/case_query.sdc"],
    # #271: clocks on black-box pins (and a wrong cell path next to a
    # black-box -source pin); get_ports on a sub-module port, once and per
    # instance. #269: a board wrapper's XDC next to the SoC.
    ["sdc_objects/black_box.sv", "sdc_objects/black_box.sdc"],
    ["sdc_objects/black_box.sv", "sdc_objects/black_box_typo.sdc"],
    ["sdc_objects/sub_port.sv", "sdc_objects/sub_port.sdc"],
    ["sdc_objects/sub_port_two.sv", "sdc_objects/sub_port.sdc"],
    ["sdc_objects/board.sv", "sdc_objects/board.xdc", "sdc_objects/input_false_path.sv"],
    # #282: set_case_analysis / set_false_path objects on black-box pins
    # (plain identifier actuals resolve, expression actuals do not), CDC and RDC.
    ["sdc_black_box_objects/mux.sv", "sdc_black_box_objects/case_pin.sdc"],
    ["sdc_black_box_objects/expr.sv", "sdc_black_box_objects/case_pin.sdc"],
    ["sdc_black_box_objects/through.sv", "sdc_black_box_objects/through.sdc"],
    ["sdc_black_box_objects/through_expr.sv", "sdc_black_box_objects/through.sdc"],
    ["sdc_black_box_objects/rdc.sv", "sdc_black_box_objects/rdc.sdc"],
    # #281: set_false_path / set_case_analysis get_ports objects on a
    # sub-module port (once and per instance), on a top-level port, false-path
    # objects that name no net, and bus bit selects.
    ["sdc_object_ports/sub_port.sv", "sdc_object_ports/fp_sub.sdc"],
    ["sdc_object_ports/sub_port.sv", "sdc_object_ports/case_sub.sdc"],
    ["sdc_object_ports/sub_port.sv", "sdc_object_ports/fp_top.sdc"],
    ["sdc_object_ports/sub_port.sv", "sdc_object_ports/fp_typo.sdc"],
    ["sdc_object_ports/sub_port_two.sv", "sdc_object_ports/fp_sub.sdc"],
    ["sdc_object_ports/bus.sv", "sdc_object_ports/bus.sdc"],
    # #298: a bracket character class (get_ports / get_pins) is a glob, bit
    # selects still name the bus, and get_clocks false-path objects that
    # name no clock.
    ["sdc_object_names/names.sv", "sdc_object_names/class.sdc"],
    ["sdc_object_names/names.sv", "sdc_object_names/pins.sdc"],
    ["sdc_object_names/names.sv", "sdc_object_names/nomatch.sdc"],
    ["sdc_object_names/names.sv", "sdc_object_names/bits.sdc"],
    ["sdc_object_names/names.sv", "sdc_object_names/clock.sdc"],
    # #294: a get_ports false-path object matching a top-level port and a
    # sub-module port waives a crossing only through the sub-module port (said),
    # also through a get_pins object, through the top-level port, or through
    # sub-module ports bound to it.
    ["sdc_submodule_port_waiver/design.sv", "sdc_submodule_port_waiver/sub.sdc"],
    ["sdc_submodule_port_waiver/design.sv", "sdc_submodule_port_waiver/pins.sdc"],
    ["sdc_submodule_port_waiver/through_top.sv", "sdc_submodule_port_waiver/sub.sdc"],
    ["sdc_submodule_port_waiver/wrapped.sv", "sdc_submodule_port_waiver/sub.sdc"],
    # #585: the same with two and three launching registers.
    ["sdc_port_waiver_launchers/two.sv", "sdc_port_waiver_launchers/first.sdc"],
    ["sdc_port_waiver_launchers/three.sv", "sdc_port_waiver_launchers/last.sdc"],
    ["sdc_port_waiver_launchers/reset.sv", "sdc_port_waiver_launchers/first.sdc"],
    # #252: reset synchronizers renamed by a plain assign (and the negatives:
    # a second driver, a renamed input port, a single stage), alone and next
    # to the #225 synchronizers and the #238 synchronous resets.
    ["rdc_alias/rdc_alias.sv", "rdc_alias/rdc_alias_neg.sv"],
    ["rdc_alias/rdc_alias.sv", "rdc/rdc_sync.sv", "rdc_sync/sync_reset.sv"],
    # #253: named synchronizer flops in one always_ff with an edge detect on a
    # later stage (and the negatives: logic on the first stage, the raw
    # request), alone and next to the #235 req/ack bridge.
    ["edge_detect/edge_single_block.sv", "edge_detect/edge_single_block_neg.sv"],
    ["edge_detect/edge_single_block.sv", "handshake_bridge/hs_bridge.sv"],
    # #261: blocking assignments in a clocked process (data, resets, a
    # handshake request), next to the nonblocking edge-detect chains.
    ["blocking_sync/blocking_data.sv", "blocking_sync/blocking_reset.sv"],
    ["blocking_sync/blocking_handshake.sv", "edge_detect/edge_single_block.sv"],
    # #272: synchronizers written inside tasks (data, resets), next to the
    # #261 blocking-assignment rows they mirror.
    ["task_sync/task_sync.sv", "task_sync/task_sync_reset.sv"],
    ["task_sync/task_sync.sv", "blocking_sync/blocking_data.sv"],
    # #284: package tasks of another file (qualified, wildcard and explicit
    # imports, the refusals) and of the caller's own file.
    [
        "package_task_sync/sync_pkg.sv",
        "package_task_sync/qualified.sv",
        "package_task_sync/wildcard.sv",
        "package_task_sync/explicit.sv",
        "package_task_sync/refused.sv",
    ],
    ["package_task_sync/same_file.sv", "task_sync/task_sync.sv"],
    # #372: ambiguous flattened get_cells name carries flattened readings in
    # unmatched_names.
    ["sdc_flattened_ambiguous/ambig.sv", "sdc_flattened_ambiguous/ambig.sdc"],
    # #392: get_nets / get_pins objects under an ambiguous flattened prefix,
    # on set_false_path, set_case_analysis and create_clock.
    ["sdc_flattened_objects/objs.sv", "sdc_flattened_objects/objs.sdc"],
    # #397: objects under a flattened prefix that only one reading holds,
    # none holds, or both hold.
    ["sdc_flattened_leaf/leaf.sv", "sdc_flattened_leaf/leaf.sdc"],
    # #373.1: globs inside flattened get_cells steps.
    ["sdc_flattened_globs/globs.sv", "sdc_flattened_globs/globs.sdc"],
    # #373.2: registers folded into their instance's flattened name.
    ["sdc_flattened_folded_reg/folded.sv", "sdc_flattened_folded_reg/folded.sdc"],
    # #396: ambiguous net / pin / register objects mark their readings as
    # paths (flattened_instance: false); get_cells instances keep the list.
    ["sdc_flat_hint_wording/hint.sv", "sdc_flat_hint_wording/hint.sdc"],
    # #373.3: Quartus `:` loop/hierarchy form and `set_hierarchy_separator`.
    ["sdc_hierarchy_separators/sep.sv", "sdc_hierarchy_separators/sep.sdc"],
    # #387: Quartus-form get_nets on one array element or loop iteration:
    # the element alone (false path, case analysis, clock; CDC and RDC), and
    # elements not told apart (undecided, tying nothing, naming no net).
    ["sdc_net_elements/array.sv", "sdc_net_elements/array.sdc"],
    ["sdc_net_elements/generate.sv", "sdc_net_elements/generate.sdc"],
    ["sdc_net_elements/bounds.sv", "sdc_net_elements/bounds.sdc"],
    ["sdc_net_elements/case.sv", "sdc_net_elements/case.sdc"],
    ["sdc_net_elements/clock.sv", "sdc_net_elements/clock.sdc"],
    ["sdc_net_elements/rdc.sv", "sdc_net_elements/rdc.sdc"],
    # #388: the same in the Vivado / SV form (u[1]/a_q, g[2].on.w/a_q), next
    # to instances a glob reading of the index would match (u1, u7).
    ["sdc_net_paths/named.sv", "sdc_net_paths/named.sdc"],
    ["sdc_net_elements/case.sv", "sdc_net_paths/case.sdc"],
    ["sdc_net_elements/clock.sv", "sdc_net_paths/clock.sdc"],
    ["sdc_net_elements/rdc.sv", "sdc_net_paths/rdc.sdc"],
    # #394: g.u (and g/u, g_u) beside an instance array u: the generate copy
    # alone (false path pin / cell, VHDL, case analysis, clock; CDC and RDC).
    ["sdc_generate_scope/shadow.sv", "sdc_generate_scope/shadow.sdc"],
    ["sdc_generate_scope/shadow.sv", "sdc_generate_scope/cells.sdc"],
    ["sdc_generate_scope/shadow.vhd", "sdc_generate_scope/vhd.sdc"],
    ["sdc_generate_scope/case.sv", "sdc_generate_scope/case.sdc"],
    ["sdc_generate_scope/clock.sv", "sdc_generate_scope/clock.sdc"],
    ["sdc_generate_scope/rdc.sv", "sdc_generate_scope/rdc.sdc"],
    # #401: a plain u/... beside the generate copy g.u names top.u alone; with
    # no u in top (two if blocks, a loop) it names no net.
    ["sdc_plain_generate_scope/plain.sv", "sdc_plain_generate_scope/pins.sdc"],
    ["sdc_plain_generate_scope/plain.sv", "sdc_plain_generate_scope/cells.sdc"],
    ["sdc_plain_generate_scope/diff.sv", "sdc_plain_generate_scope/diff.sdc"],
    ["sdc_plain_generate_scope/blocks.sv", "sdc_plain_generate_scope/pins.sdc"],
    ["sdc_plain_generate_scope/loop.sv", "sdc_plain_generate_scope/cells.sdc"],
    ["sdc_plain_generate_scope/shadow.vhd", "sdc_plain_generate_scope/vhd.sdc"],
    ["sdc_plain_generate_scope/case.sv", "sdc_plain_generate_scope/case.sdc"],
    ["sdc_plain_generate_scope/clock.sv", "sdc_plain_generate_scope/clock.sdc"],
    ["sdc_plain_generate_scope/rdc.sv", "sdc_plain_generate_scope/rdc.sdc"],
    # #427: a plain step into an instance array or generate loop (u/a_q,
    # get_cells u, Quartus u:a_q, g.u/a_q) names no element and is warned;
    # {u[*]/a_q}, u[1] and globs do.
    ["sdc_plain_instance_array/array.sv", "sdc_plain_instance_array/plain.sdc"],
    ["sdc_plain_instance_array/array.sv", "sdc_plain_instance_array/star.sdc"],
    ["sdc_plain_instance_array/array.sv", "sdc_plain_instance_array/element.sdc"],
    ["sdc_plain_instance_array/array2d.sv", "sdc_plain_instance_array/plain.sdc"],
    ["sdc_plain_instance_array/nested.sv", "sdc_plain_instance_array/nested.sdc"],
    ["sdc_plain_instance_array/loop.sv", "sdc_plain_instance_array/loop.sdc"],
    ["sdc_plain_instance_array/case.sv", "sdc_plain_instance_array/case.sdc"],
    ["sdc_plain_instance_array/clock.sv", "sdc_plain_instance_array/clock.sdc"],
    ["sdc_plain_instance_array/rdc.sv", "sdc_plain_instance_array/rdc.sdc"],
    ["sdc_plain_instance_array/gloop.sv", "sdc_plain_instance_array/gloop.sdc"],
    ["sdc_plain_instance_array/gloop.sv", "sdc_plain_instance_array/star.sdc"],
    # #416: black-box pins in generate scopes, loops, arrays, scoped copies and
    # VHDL, for false paths, case analysis, clocks and RDC.
    ["sdc_black_box_scope/both.sv", "sdc_black_box_scope/plain.sdc"],
    ["sdc_black_box_scope/both.sv", "sdc_black_box_scope/slash.sdc"],
    ["sdc_black_box_scope/both.sv", "sdc_black_box_scope/flat.sdc"],
    ["sdc_black_box_scope/gen.sv", "sdc_black_box_scope/plain.sdc"],
    ["sdc_black_box_scope/gen.sv", "sdc_black_box_scope/slash.sdc"],
    ["sdc_black_box_scope/flat.sv", "sdc_black_box_scope/flat.sdc"],
    ["sdc_black_box_scope/shadow.sv", "sdc_black_box_scope/slash.sdc"],
    ["sdc_black_box_scope/loop.sv", "sdc_black_box_scope/loops.sdc"],
    ["sdc_black_box_scope/loop.sv", "sdc_black_box_scope/part.sdc"],
    ["sdc_black_box_scope/loop.sv", "sdc_black_box_scope/plain.sdc"],
    ["sdc_black_box_scope/loop.vhd", "sdc_black_box_scope/part.sdc"],
    ["sdc_black_box_scope/pin.sv", "sdc_black_box_scope/copy.sdc"],
    ["sdc_black_box_scope/elem.sv", "sdc_black_box_scope/one.sdc"],
    ["sdc_black_box_scope/elem.sv", "sdc_black_box_scope/iter.sdc"],
    ["sdc_black_box_scope/elem.sv", "sdc_black_box_scope/case_elem.sdc"],
    ["sdc_black_box_scope/case.sv", "sdc_black_box_scope/case.sdc"],
    ["sdc_black_box_scope/pll.sv", "sdc_black_box_scope/pll.sdc"],
    ["sdc_black_box_scope/rdc.sv", "sdc_black_box_scope/rdc.sdc"],
    ["sdc_black_box_scope/gen.vhd", "sdc_black_box_scope/vhd.sdc"],
    ["sdc_black_box_scope/plain.vhd", "sdc_black_box_scope/plain.sdc"],
    # #402: the create_clock CLOCKED_BY promotion of a clock object bound
    # through an instance chain (an element, Quartus, a generate copy).
    ["sdc_clock_promotion/array.sv", "sdc_clock_promotion/element.sdc"],
    ["sdc_clock_promotion/array.sv", "sdc_clock_promotion/quartus.sdc"],
    ["sdc_clock_promotion/beside_array.sv", "sdc_clock_promotion/scope.sdc"],
    ["sdc_clock_promotion/beside_array.sv", "sdc_clock_promotion/every.sdc"],
    ["sdc_clock_promotion/beside_inst.sv", "sdc_clock_promotion/scope.sdc"],
    ["sdc_clock_promotion/beside_inst.sv", "sdc_clock_promotion/both.sdc"],
    ["sdc_clock_promotion/unsized.sv", "sdc_clock_promotion/element.sdc"],
    # #403: set_case_analysis / create_clock on a register's output pin
    # (p1/sel_reg/Q) name the net the flop drives; input pins and cells warn.
    ["sdc_register_output_pins/case.sv", "sdc_register_output_pins/case.sdc"],
    ["sdc_register_output_pins/case.sv", "sdc_register_output_pins/unread.sdc"],
    ["sdc_register_output_pins/case_gen.sv", "sdc_register_output_pins/case_gen.sdc"],
    ["sdc_register_output_pins/case_arr.sv", "sdc_register_output_pins/case_arr.sdc"],
    ["sdc_register_output_pins/case_flat.sv", "sdc_register_output_pins/case_flat.sdc"],
    ["sdc_register_output_pins/clock.sv", "sdc_register_output_pins/clock.sdc"],
    ["sdc_register_output_pins/clock_gen.sv", "sdc_register_output_pins/clock_gen.sdc"],
    ["sdc_register_output_pins/clock_arr.sv", "sdc_register_output_pins/clock_arr.sdc"],
    ["sdc_register_output_pins/clock_flat.sv", "sdc_register_output_pins/clock_flat.sdc"],
    # #393: instance labels with their generate scopes (if blocks, an array
    # beside a block, unnamed blocks by their §27.6 names, nested, `ifdef
    # alternatives by line, VHDL, RDC launchers).
    ["cdc_generate_labels/blocks.sv", "cdc_generate_labels/blocks.sdc"],
    ["cdc_generate_labels/beside.sv", "cdc_generate_labels/beside.sdc"],
    ["cdc_generate_labels/unnamed.sv", "cdc_generate_labels/unnamed.sdc"],
    ["cdc_generate_labels/nested.sv", "cdc_generate_labels/nested.sdc"],
    ["cdc_generate_labels/ifdef.sv", "cdc_generate_labels/ifdef.sdc"],
    ["cdc_generate_labels/blocks.vhd", "cdc_generate_labels/vhd.sdc"],
    ["cdc_generate_labels/rdc.sv", "cdc_generate_labels/rdc.sdc"],
    # #391: a -to output pin / -from input pin of a hierarchical instance,
    # alone and joint, plain and array (read as its net, noted with the flop
    # behind it), and an RDC crossing into the flop behind an output pin.
    ["sdc_hier_pins/plain.sv", "sdc_hier_pins/single.sdc"],
    ["sdc_pin_flops/top.sv", "sdc_pin_flops/paths.sdc"],  # #430
    ["sdc_hier_pins/plain.sv", "sdc_hier_pins/joint.sdc"],
    ["sdc_hier_pins/array.sv", "sdc_hier_pins/array.sdc"],
    ["sdc_hier_pins/reset.sv", "sdc_hier_pins/joint.sdc"],
    # #429: a -to input / -from output pin with logic before the flop: waived
    # past the pin (alone, joint, two levels, elements), listed beside it, and
    # undecided where only some paths pass it or a module is analysed once.
    ["sdc_hier_pins/buf.sv", "sdc_hier_pins/pathpins.sdc"],
    ["sdc_hier_pins/comb.sv", "sdc_hier_pins/pathpins.sdc"],
    ["sdc_hier_pins/comb.sv", "sdc_hier_pins/pathpins_joint.sdc"],
    ["sdc_hier_pins/comb.vhd", "sdc_hier_pins/pathpins.sdc"],
    ["sdc_hier_pins/outcomb.sv", "sdc_hier_pins/pathpins_joint.sdc"],
    ["sdc_hier_pins/levels.sv", "sdc_hier_pins/levels.sdc"],
    ["sdc_hier_pins/elements.sv", "sdc_hier_pins/elements.sdc"],
    ["sdc_hier_pins/shares.sv", "sdc_hier_pins/pathpins.sdc"],
    ["sdc_hier_pins/behind.sv", "sdc_hier_pins/pathpins_joint.sdc"],
    ["sdc_hier_pins/converge_one.sv", "sdc_hier_pins/pathpins.sdc"],
    ["sdc_hier_pins/converge_back.sv", "sdc_hier_pins/pathpins.sdc"],
    ["sdc_hier_pins/shared.sv", "sdc_hier_pins/pathpins.sdc"],
    ["sdc_hier_pins/shared_inner.sv", "sdc_hier_pins/pathpins.sdc"],
    ["sdc_hier_pins/shared_out.sv", "sdc_hier_pins/pathpins_joint.sdc"],
    ["sdc_hier_pins/combreset.sv", "sdc_hier_pins/pathpins.sdc"],
    ["sdc_hier_pins/selects.sv", "sdc_hier_pins/pathpins.sdc"],
    ["sdc_hier_pins/selects_out.sv", "sdc_hier_pins/pathpins_joint.sdc"],
    ["sdc_hier_pins/selects_twin.sv", "sdc_hier_pins/pathpins.sdc"],
    # #515: a pin names the paths that pass it, not every one on its net: into
    # one copy, out of a module, by one of two pins, straight through, and into
    # a reset (CDC and RDC).
    ["sdc_pin_through/base.sv", "sdc_pin_through/through.sdc"],
    ["sdc_pin_through/base.sv", "sdc_pin_through/joint.sdc"],
    ["sdc_pin_through/direct.sv", "sdc_pin_through/through.sdc"],
    ["sdc_pin_through/direct.sv", "sdc_pin_through/to.sdc"],
    ["sdc_pin_through/direct.sv", "sdc_pin_through/from.sdc"],
    ["sdc_pin_through/direct.sv", "sdc_pin_through/halves.sdc"],
    ["sdc_pin_through/output.sv", "sdc_pin_through/out_through.sdc"],
    ["sdc_pin_through/output.sv", "sdc_pin_through/out_from.sdc"],
    ["sdc_pin_through/twins.sv", "sdc_pin_through/through.sdc"],
    ["sdc_pin_through/wire.sv", "sdc_pin_through/out_through.sdc"],
    ["sdc_pin_through/reset.sv", "sdc_pin_through/reset.sdc"],
    # #517: a false path from some of the registers that launch a crossing: one,
    # all, by instance, on a reset, the nearest of several depths, past the cap.
    ["sdc_waive_launchers/base.sv", "sdc_waive_launchers/one.sdc"],
    ["sdc_waive_launchers/base.sv", "sdc_waive_launchers/both.sdc"],
    ["sdc_waive_launchers/instances.sv", "sdc_waive_launchers/cell.sdc"],
    ["sdc_waive_launchers/reset.sv", "sdc_waive_launchers/reset.sdc"],
    ["sdc_waive_launchers/depths.sv", "sdc_waive_launchers/depths.sdc"],
    ["sdc_waive_launchers/many.sv", "sdc_waive_launchers/many.sdc"],
    # #722: the registers behind the bits of one vector.
    ["sdc_waived_bits/assigns.sv", "sdc_waived_bits/assigns.sdc"],
    ["sdc_waived_bits/ports.sv", "sdc_waived_bits/ports.sdc"],
    # #516: two instances analysed once, one named by a false path: by net, by
    # instance, by pin, by register, on a reset, by a black-box pin, in two tops.
    ["sdc_merged_instances/base.sv", "sdc_merged_instances/net.sdc"],
    ["sdc_merged_instances/base.sv", "sdc_merged_instances/cell.sdc"],
    ["sdc_merged_instances/base.sv", "sdc_merged_instances/pin.sdc"],
    ["sdc_merged_instances/regs.sv", "sdc_merged_instances/reg.sdc"],
    ["sdc_merged_instances/reset.sv", "sdc_merged_instances/reg.sdc"],
    ["sdc_merged_instances/black_box.sv", "sdc_merged_instances/box.sdc"],
    ["sdc_merged_instances/tops.sv", "sdc_merged_instances/reg.sdc"],
    # #583: the same for a port object: at the top level, in a testbench, two levels
    # down, beside bits and expressions, on an input and a reset; without need.
    ["sdc_port_copies/outs.sv", "sdc_port_copies/to.sdc"],
    ["sdc_port_copies/bench.sv", "sdc_port_copies/from.sdc"],
    ["sdc_port_copies/deep.sv", "sdc_port_copies/to.sdc"],
    ["sdc_port_copies/bits.sv", "sdc_port_copies/to.sdc"],
    ["sdc_port_copies/inputs.sv", "sdc_port_copies/inputs.sdc"],
    ["sdc_port_copies/reset.sv", "sdc_port_copies/to.sdc"],
    ["sdc_port_copies/idle.sv", "sdc_port_copies/to.sdc"],
    ["sdc_port_copies/base.vhd", "sdc_port_copies/to.sdc"],
    # #584: a module that two tops share, with an object of one of them.
    ["sdc_tops_apart/two.sv", "sdc_tops_apart/net.sdc"],
    ["sdc_tops_apart/three.sv", "sdc_tops_apart/cell.sdc"],
    ["sdc_tops_apart/bench.sv", "sdc_tops_apart/chip.sdc"],
    ["sdc_tops_apart/inside.sv", "sdc_tops_apart/pin.sdc"],
    ["sdc_tops_apart/below.sv", "sdc_tops_apart/cell.sdc"],
    ["sdc_tops_apart/ports.sv", "sdc_tops_apart/port.sdc"],
    ["sdc_tops_apart/reset.sv", "sdc_tops_apart/reg.sdc"],
    ["sdc_tops_apart/box.sv", "sdc_tops_apart/box.sdc"],
    # #521: an instance path that fits a p of two modules: a register, a net, by
    # Quartus's chain, a black-box pin; the full path; VHDL; two tops.
    ["sdc_ambiguous_modules/base.sv", "sdc_ambiguous_modules/regs.sdc"],
    ["sdc_ambiguous_modules/same_clocks.sv", "sdc_ambiguous_modules/nets.sdc"],
    ["sdc_ambiguous_modules/base.sv", "sdc_ambiguous_modules/chain.sdc"],
    ["sdc_ambiguous_modules/base.sv", "sdc_ambiguous_modules/one.sdc"],
    ["sdc_ambiguous_modules/cells.sv", "sdc_ambiguous_modules/box.sdc"],
    ["sdc_ambiguous_modules/base.vhd", "sdc_ambiguous_modules/nets.sdc"],
    ["sdc_ambiguous_modules/no_top.sv", "sdc_ambiguous_modules/regs.sdc"],
    ["sdc_ambiguous_modules/same_module.sv", "sdc_ambiguous_modules/regs.sdc"],
    ["sdc_ambiguous_modules/tops.sv", "sdc_ambiguous_modules/chain.sdc"],
    # #521: get_cells names without a path: at two levels, of two modules or of
    # one, only further down (a loop, an array), of two tops, -hierarchical, VHDL.
    ["sdc_ambiguous_modules/base.sv", "sdc_top_level_cells/plain.sdc"],
    ["sdc_ambiguous_modules/base.sv", "sdc_top_level_cells/every.sdc"],
    ["sdc_ambiguous_modules/same_module.sv", "sdc_top_level_cells/from.sdc"],
    ["sdc_ambiguous_modules/tops.sv", "sdc_top_level_cells/plain.sdc"],
    ["sdc_ambiguous_modules/no_top.sv", "sdc_top_level_cells/through.sdc"],
    ["sdc_top_level_cells/deep.sv", "sdc_top_level_cells/plain.sdc"],
    ["sdc_top_level_cells/deep.sv", "sdc_top_level_cells/every.sdc"],
    ["sdc_ambiguous_modules/base.vhd", "sdc_top_level_cells/plain.sdc"],
    # #582: a register, pin and net name without a path, of a false path, a
    # clock and a case analysis: at the top level too, only further down,
    # -hierarchical, globs, VHDL.
    ["sdc_top_level_names/base.sv", "sdc_top_level_names/plain.sdc"],
    ["sdc_top_level_names/base.sv", "sdc_top_level_names/every.sdc"],
    ["sdc_top_level_names/base.sv", "sdc_top_level_names/globs.sdc"],
    ["sdc_top_level_names/no_top.sv", "sdc_top_level_names/plain.sdc"],
    ["sdc_top_level_names/no_top.sv", "sdc_top_level_names/pins.sdc"],
    ["sdc_top_level_names/no_top.sv", "sdc_top_level_names/every.sdc"],
    ["sdc_top_level_names/base.vhd", "sdc_top_level_names/pins.sdc"],
    ["sdc_top_level_names/copies.sv", "sdc_top_level_names/copies.sdc"],
    # #647: a path that starts further down than the top level: a net, a register,
    # flattened, in a generate block, an array and a black-box cell, of a clock and
    # a case analysis, VHDL; the full path; -hierarchical.
    ["sdc_path_from_top/issue.sv", "sdc_path_from_top/low.sdc"],
    ["sdc_path_from_top/issue.sv", "sdc_path_from_top/reg.sdc"],
    ["sdc_path_from_top/issue.sv", "sdc_path_from_top/flat.sdc"],
    ["sdc_path_from_top/issue.sv", "sdc_path_from_top/top.sdc"],
    ["sdc_path_from_top/issue.vhd", "sdc_path_from_top/low.sdc"],
    ["sdc_path_from_top/forms.sv", "sdc_path_from_top/forms.sdc"],
    ["sdc_path_from_top/forms.sv", "sdc_path_from_top/every.sdc"],
    ["sdc_path_from_top/clk.sv", "sdc_path_from_top/clk.sdc"],
    ["sdc_path_from_top/trap.sv", "sdc_path_from_top/trap.sdc"],
    # One that starts at the top level and further down.
    ["sdc_path_from_top/both.sv", "sdc_path_from_top/both.sdc"],
    ["sdc_path_from_top/both.sv", "sdc_path_from_top/both_box.sdc"],
    ["sdc_path_from_top/both.sv", "sdc_path_from_top/both_every.sdc"],
    ["sdc_path_from_top/both.vhd", "sdc_path_from_top/low.sdc"],
    ["sdc_path_from_top/both_clk.sv", "sdc_path_from_top/clk.sdc"],
    # One that a testbench has at the top level and another further down.
    ["sdc_path_from_top/benches.sv", "sdc_path_from_top/both_box.sdc"],
    ["sdc_path_from_top/benches.sv", "sdc_path_from_top/benches.sdc"],
    # Both beside a clock that an `ifdef branch swaps (#639) and a module on a reset
    # and on data (#651).
    ["sdc_path_from_top/swap.sv", "sdc_path_from_top/swap.sdc"],
    # A `leaf` below an instance that is not analysed per instance path (#662).
    ["expand_below/top.sv", "expand_below/paths.sdc"],
    ["expand_below/top.vhd", "expand_below/paths.sdc"],
    # #476: names without the generate block of the net: waivers, clocks and a tie.
    ["sdc_block_nets/top.sv", "sdc_block_nets/names.sdc"],
    ["sdc_block_nets/top.vhd", "sdc_block_nets/names.sdc"],
    # #476: names with the generate block of the net: waivers, clocks and a tie.
    ["sdc_block_paths/top.sv", "sdc_block_paths/names.sdc"],
    ["sdc_block_paths/top.vhd", "sdc_block_paths/names.sdc"],
    # #476: nets of one name in a unit and in its blocks, each with its readers.
    ["generate_block_refs/top.sv"],
    ["generate_block_refs/top.vhd"],
    # ... together with bits (#632, #661) and subroutines (#575, #576).
    [
        "generate_blocks_joined/top.sv",
        "generate_blocks_joined/pkg.sv",
        "generate_blocks_joined/clocks.sdc",
    ],
    # #411: clocks on cells, and with a cell as the -source.
    ["sdc_clock_on_cell/top.sv", "sdc_clock_on_cell/clocks.sdc"],
    # #480: paths through instances that a VHDL configuration binds.
    [f"sdc_vhdl_configuration/{n}" for n in ("leaf.vhd", "mid.vhd", "top.vhd", "cfg.vhd")]
    + ["sdc_vhdl_configuration/paths.sdc"],
    # #686: every kind of binding of a VHDL component, two of them on one instance.
    [f"vhdl_component_bindings/{n}" for n in ("leaf.vhd", "top.vhd", "cfg.vhd", "clocks.sdc")],
    # #691: aliases of nets, of parts of them and of clocks, in three files.
    [f"vhdl_object_aliases/{n}" for n in ("pk.vhd", "ent.vhd", "top.vhd", "clocks.sdc")],
    # #696: components with their ports in another order than the entity or module.
    [
        f"vhdl_component_port_order/{n}"
        for n in ("leaf.vhd", "leaf.sv", "pk.vhd", "top.vhd", "clocks.sdc")
    ],
    # #697: generics from the component's default and the generic map of a binding.
    [
        f"vhdl_component_generics/{n}"
        for n in ("leaf.vhd", "leaf.sv", "pk.vhd", "top.vhd", "clocks.sdc")
    ],
    # #481: names of set_case_analysis in braces, quotes and lists.
    ["sdc_case_spellings/top.sv", "sdc_case_spellings/ties.sdc"],
    # #431: get_pins globs that match pins of an instance and nets in it.
    ["sdc_pin_globs/base.sv", "sdc_pin_globs/globs.sdc"],
    # #589: Design Compiler's bits of arrays, of named types and of nets.
    ["sdc_net_bits/top.sv", "sdc_net_bits/bits.sdc"],
    # #690: a named generate block that is alone in an unnamed one.
    ["sdc_nested_unnamed_blocks/blocks.sv", "sdc_nested_unnamed_blocks/paths.sdc"],
    # #428: selects that are copies and inversions of a tied net.
    ["tie_copies/top.sv", "tie_copies/ties.sdc"],
    # #693: ties on some bits of a vector, and on one that it does not have.
    ["tie_bits/top.sv", "tie_bits/ties.sdc"],
    # #692: false paths on some bits of a vector.
    ["false_path_bits/top.sv", "false_path_bits/paths.sdc"],
    # #767: what a process moves through its own variables.
    ["cdc_process_variables/top.sv"],
    # #757: lists with a struct member, in parentheses.
    ["member_lists/top.sv"],
    # #760: a crossing of the compile of a skipped branch only, by an override.
    ["cdc_override_branches/top.sv"],
    # #753: instances that select different bits by a parameter.
    ["cdc_parameter_values/top.sv"],
    # #705: globs in the bits, and in or behind the `_reg`, of register names.
    ["sdc_name_globs/top.sv", "sdc_name_globs/paths.sdc"],
    # #531: a clock name in braces, in quotes, with an index and escaped; a
    # set_clock_groups object that names no clock, or is a glob.
    ["sdc_braced_clock_name/base.sv", "sdc_braced_clock_name/groups.sdc"],
    ["sdc_braced_clock_name/base.sv", "sdc_braced_clock_name/paths.sdc"],
    ["sdc_braced_clock_name/base.sv", "sdc_braced_clock_name/misses.sdc"],
    # #532: a clock object that fits several copies, apart or analysed as one,
    # names an internal net with get_ports, or has no query.
    ["sdc_clock_objects/paths.sv", "sdc_clock_objects/ambiguous.sdc"],
    ["sdc_clock_objects/one.sv", "sdc_clock_objects/no_net.sdc"],
    ["sdc_clock_objects/apart.sv", "sdc_clock_objects/no_net.sdc"],
    # #533: a -source on the clock pin of a register, flat, an element, in the
    # copy a path names and in VHDL; a -source that matches no net.
    ["sdc_source_clock_pin/flat.sv", "sdc_source_clock_pin/same.sdc"],
    ["sdc_source_clock_pin/copies.sv", "sdc_source_clock_pin/include.sdc"],
    ["sdc_source_clock_pin/flat.vhd", "sdc_source_clock_pin/include.sdc"],
    ["sdc_source_clock_pin/copies.sv", "sdc_source_clock_pin/misses.sdc"],
    # #530: a flattened name with the index of an element or iteration in
    # brackets, exact and globbed; one that also spells a register.
    ["sdc_flat_name_index/array.sv", "sdc_flat_name_index/array.sdc"],
    ["sdc_flat_name_index/array.sv", "sdc_flat_name_index/globs.sdc"],
    ["sdc_flat_name_index/loop.sv", "sdc_flat_name_index/loop.sdc"],
    ["sdc_flat_name_index/loop.vhd", "sdc_flat_name_index/loop.sdc"],
    ["sdc_flat_name_index/shadow.sv", "sdc_flat_name_index/shadow.sdc"],
    # An instance whose own name holds a / (#529).
    ["sdc_slash_names/flat.sv", "sdc_slash_names/flat.sdc"],
    ["sdc_slash_names/flat.sv", "sdc_slash_names/globs.sdc"],
    ["sdc_slash_names/both.sv", "sdc_slash_names/both.sdc"],
    ["sdc_slash_names/two.sv", "sdc_slash_names/two.sdc"],
    ["sdc_slash_names/below.sv", "sdc_slash_names/below.sdc"],
    ["sdc_slash_names/flat.vhd", "sdc_slash_names/vhd.sdc"],
    # #609: commands with a query that is not read, and those read without it.
    ["sdc_unread_queries/top.sv", "sdc_unread_queries/unread.sdc"],
    ["sdc_unread_queries/top.sv", "sdc_unread_queries/left_out.sdc"],
    # #518: a -to input and a -from output pin that the path only passes, past
    # an inverter, a copy, beside flops of its own; into a reset; many nets.
    ["sdc_pin_feed_through/base.sv", "sdc_pin_feed_through/to.sdc"],
    ["sdc_pin_feed_through/base.vhd", "sdc_pin_feed_through/from.sdc"],
    ["sdc_pin_feed_through/copy.sv", "sdc_pin_feed_through/from.sdc"],
    ["sdc_pin_feed_through/direct.sv", "sdc_pin_feed_through/to.sdc"],
    ["sdc_pin_feed_through/mixed.sv", "sdc_pin_feed_through/to.sdc"],
    ["sdc_pin_feed_through/launchers.sv", "sdc_pin_feed_through/to.sdc"],
    ["sdc_pin_feed_through/reset.sv", "sdc_pin_feed_through/from.sdc"],
    ["sdc_pin_feed_through/wide.sv", "sdc_pin_feed_through/to.sdc"],
    ["sdc_pin_feed_through/twins.sv", "sdc_pin_feed_through/to.sdc"],
    # #522: an inout pin with logic behind it, also driven from inside or both
    # sides; a pin whose path ends in a reset.
    ["sdc_inout_reset_pins/io.sv", "sdc_inout_reset_pins/to.sdc"],
    ["sdc_inout_reset_pins/io.vhd", "sdc_inout_reset_pins/from.sdc"],
    ["sdc_inout_reset_pins/pad.sv", "sdc_inout_reset_pins/to.sdc"],
    ["sdc_inout_reset_pins/bus.sv", "sdc_inout_reset_pins/to.sdc"],
    ["sdc_inout_reset_pins/both.sv", "sdc_inout_reset_pins/to.sdc"],
    ["sdc_inout_reset_pins/drive.sv", "sdc_inout_reset_pins/from.sdc"],
    ["sdc_inout_reset_pins/rcap.sv", "sdc_inout_reset_pins/reset.sdc"],
    ["sdc_inout_reset_pins/rsrc.sv", "sdc_inout_reset_pins/reset_from.sdc"],
    # #523: a half -through a net, completed (or not) past logic.
    ["sdc_half_through/half.sv", "sdc_half_through/both.sdc"],
    ["sdc_half_through/half.sv", "sdc_half_through/setup.sdc"],
    ["sdc_half_through/two.sv", "sdc_half_through/both.sdc"],
    # #422: one-line conditionals: three alternatives of an instance on the
    # module header line (both-branches mode), with and without a false path.
    ["preproc_inline/cdc_sameline.sv", "preproc_inline/cdc_sameline.sdc"],
    ["preproc_inline/cdc_sameline.sv"],
    # #419: unnamed generate blocks matched by their §27.6 names only (loops,
    # ifs, a leading-zero name, a nested block, an else-if chain, a case).
    ["sdc_unnamed_blocks/three.sv", "sdc_unnamed_blocks/three.sdc"],
    ["sdc_unnamed_blocks/blocks.sv", "sdc_unnamed_blocks/blocks.sdc"],
    ["sdc_unnamed_blocks/named.sv", "sdc_unnamed_blocks/clocks.sdc"],
    # #408: both-branches text that does not parse, parsed in select mode (a
    # stub branch's endmodule, on its own lines and on one line; two module
    # headers; port lists), and a port both branches declare.
    ["preproc_fallback/leaf.sv", "preproc_fallback/stub.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/inline.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/header.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/ports.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/dup_port.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/broken.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/swallowed.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/alternatives.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/new_error.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/loses.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/same_error.sv"],
    # #440: some conditionals of a file fall back, the others keep their
    # alternatives.
    [
        "preproc_fallback/leaf.sv",
        "preproc_fallback/fast_leaf.sv",
        "preproc_fallback/two_conditionals.sv",
    ],
    ["preproc_fallback/leaf.sv", "preproc_fallback/fast_leaf.sv", "preproc_fallback/localparam.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/fast_leaf.sv", "preproc_fallback/two_broken.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/fast_leaf.sv", "preproc_fallback/together.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/fast_leaf.sv", "preproc_fallback/nested.sv"],
    ["preproc_fallback/leaf.sv", "preproc_fallback/fast_leaf.sv", "preproc_fallback/chain.sv"],
    [
        "preproc_fallback/leaf.sv",
        "preproc_fallback/fast_leaf.sv",
        "preproc_fallback/spliced.sv",
        "preproc_fallback/spliced.svh",
    ],
    ["preproc_fallback/leaf.sv", "preproc_fallback/fast_leaf.sv", "preproc_fallback/macro_text.sv"],
    [
        "preproc_fallback/leaf.sv",
        "preproc_fallback/fast_leaf.sv",
        "preproc_fallback/macro_value.sv",
    ],
    ["preproc_fallback/leaf.sv", "preproc_fallback/fast_leaf.sv", "preproc_fallback/guard_pair.sv"],
    # #442: a skipped branch that closes the module through a macro: beside a
    # real error, with arguments, inside another skipped branch, through a
    # conditional in the macro's text and from a header; and a whole module.
    *(
        ["preproc_fallback/leaf.sv", "preproc_fallback/fast_leaf.sv"]
        + [f"preproc_structural_macro/{name}" for name in names]
        for names in (
            ["stub.sv"],
            ["broken.sv"],
            ["args.sv"],
            ["nested.sv"],
            ["body.sv"],
            ["header.sv", "stub_macros.svh"],
            ["balanced.sv"],
        )
    ),
    # #447: non-ANSI `output reg` / `output logic` ports: a hierarchical
    # crossing through one, and a misdirected -from get_ports on one.
    [
        "nonansi_ports/hier/child.v",
        "nonansi_ports/hier/top.v",
        "nonansi_ports/hier/undriven.v",
        "nonansi_ports/hier/clocks.sdc",
    ],
    ["nonansi_ports/sdc/t.v", "nonansi_ports/sdc/t.sdc"],
    # #450: ports redeclared as a net or variable, one PORT with its type:
    # across a hierarchy, in every form, per scope and `ifdef branch, named by
    # get_nets, and as a multi-bit crossing.
    [
        "nonansi_redecl/hier/child.v",
        "nonansi_redecl/hier/top.v",
        "nonansi_redecl/hier/undriven.v",
        "nonansi_redecl/hier/clocks.sdc",
    ],
    ["nonansi_redecl/forms.sv", "nonansi_redecl/scopes.sv", "nonansi_redecl/branches.sv"],
    ["nonansi_redecl/sdc/m.v", "nonansi_redecl/sdc/c.sdc"],
    ["nonansi_redecl/multibit/m.v", "nonansi_redecl/multibit/c.sdc"],
    # #444: ports that several `ifdef branches declare: in the header, in the
    # body, in an ANSI `elsif chain, and in another order below a positional
    # instance.
    ["nonansi_branches/header.sv"],
    ["nonansi_branches/body.sv", "nonansi_branches/ansi.sv"],
    [f"nonansi_branches/order/{name}" for name in ("sync.v", "top.v", "clocks.sdc")],
    # #482: ANSI ports that continue the one before them: every form, a
    # multi-bit crossing, and an instance array that slices their actual.
    ["ansi_ports/forms.sv"],
    ["ansi_ports/multibit/m.sv", "ansi_ports/multibit/c.sdc"],
    ["ansi_ports/array/top.sv"],
    # #488: ANSI ports that continue one before an `ifdef branch: an input, an
    # output with a crossing behind it, and every form.
    ["ansi_port_branches/lint.sv"],
    ["ansi_port_branches/crossing.sv"],
    ["ansi_port_branches/forms.sv", "ansi_port_branches/debug_ports.svh"],
    # #487: positional connections and parameters, and `ifdef branches in the
    # port list, the connection list or both.
    *(
        [f"positional_ports/{name}"]
        for name in (
            "first.sv",
            "nonansi.v",
            "middle.sv",
            "two.sv",
            "nonansi_two.v",
            "last.sv",
            "named.sv",
            "both.sv",
            "connection.sv",
            "branches.sv",
            "repeated.sv",
            "missing_define.sv",
            "skipped_instance.sv",
            "skipped_unit.sv",
            "params.sv",
        )
    ),
    [f"positional_ports/hier/{n}.sv" for n in ("cap", "top", "leaf", "leaf_top")],
    # #508: blanks in a positional connection list.
    *(
        [f"blank_connections/{name}.sv"]
        for name in (
            "leading",
            "middle",
            "two",
            "generate",
            "array",
            "conditional",
            "skipped_comma",
            "trailing",
            "extra_comma",
            "letters",
            "named",
        )
    ),
    ["blank_connections/vhdl/cap.vhd", "blank_connections/vhdl/top.sv"],
    # #509: nets with unpacked dimensions.
    ["unpacked_width/wide.sv"],
    ["unpacked_width/same.sv"],
    ["unpacked_width/element.sv"],
    ["unpacked_width/hier/sync.sv", "unpacked_width/hier/top.sv"],
    # #548: one constant element of a wide register
    ["constant_element/one_bit.sv"],
    ["constant_element/wide.sv"],
    [
        "constant_element/hier/launch.sv",
        "constant_element/hier/mid.sv",
        "constant_element/hier/pick.sv",
        "constant_element/hier/top.sv",
    ],
    ["constant_element/mixed/launch.vhd", "constant_element/mixed/pick.sv"],
    ["constant_element/vhdl.vhd"],
    ["constant_element/unseen/refs.sv", "constant_element/unseen/external.vhd"],
    # #514: signals declared by a type name.
    ["typedef_width/types.sv", "typedef_width/named.sv"],
    ["typedef_width/types.sv", "typedef_width/same.sv"],
    ["typedef_width/types.sv", "typedef_width/one_bit.sv"],
    # #511: a skipped `ifdef branch gives a macro another text.
    ["preproc_macro_text/hidden.sv"],
    ["preproc_macro_text/same.sv"],
    ["preproc_macro_text/files/a_config.sv", "preproc_macro_text/files/b_top.sv"],
    # #510: task and function arguments of a skipped `ifdef branch.
    ["subroutine_args/hidden.sv"],
    ["subroutine_args/same.sv"],
    ["subroutine_args/same_file.sv"],
    ["subroutine_args/hier/pkg.sv", "subroutine_args/hier/tops.sv"],
    # #575: tasks and functions that both branches of an `ifdef declare.
    ["subroutine_branches/same.sv"],
    ["subroutine_branches/skipped.sv"],
    ["subroutine_branches/unit.sv"],
    ["subroutine_branches/resets.sv"],
    ["subroutine_branches/hier/pkg.sv", "subroutine_branches/hier/tops.sv"],
    # #576: calls of a package's tasks and functions that are not inlined.
    ["package_task_writes/pkg.sv", "package_task_writes/tops.sv"],
    ["package_task_writes/pkg.sv", "package_task_writes/resets.sv"],
    # #493: a macro that only a skipped `ifdef branch defines, tested in the
    # same file (either side, a file guard, an expression, an `elsif chain, the
    # text of a macro), in a later file and from a header; the control.
    *(
        [f"preproc_skipped_define/{name}" for name in names]
        for names in (
            ["plain.sv"],
            ["a_cfg.sv", "b_top.sv"],
            ["else_side.sv"],
            ["wrong_side.sv"],
            ["file_guard.sv"],
            ["expression.sv"],
            ["chain.sv"],
            ["macro_text.sv"],
            ["from_header.sv", "cfg.svh"],
            ["selected.sv"],
        )
    ),
    # #443: headers that sort before their includer, spliced into it (a
    # guarded body, a port list, a stub branch's endmodule), and a late twin.
    ["include_order/leaf.sv", "include_order/guarded.sv", "include_order/body.svh"],
    ["include_order/leaf.sv", "include_order/guarded_late.sv", "include_order/zbody.svh"],
    ["include_order/leaf.sv", "include_order/ports_top.sv", "include_order/ports.svh"],
    ["include_order/leaf.sv", "include_order/stub_top.sv", "include_order/stub.svh"],
    # #446: a header two files include (guarded: spliced into the first only;
    # unguarded: into both), its nodes owned by the including unit.
    [
        f"header_provenance/guarded/{n}"
        for n in ("leaf.sv", "guarded_late.sv", "other.sv", "zbody.svh")
    ],
    [
        f"header_provenance/unguarded/{n}"
        for n in ("leaf.sv", "guarded_late.sv", "other.sv", "zbody.svh")
    ],
    # #413: -source objects of same-clock generated clocks (a plain name next
    # to a generate block's twin, the block's copy, a register's output pin, a
    # black-box pin, the reset view) and of a master chain (array elements,
    # generate scopes, no index).
    ["sdc_generated_source/gdom.sv", "sdc_generated_source/unsafe.sdc"],
    ["sdc_generated_source/gdom.sv", "sdc_generated_source/scope.sdc"],
    ["sdc_generated_source/unnamed.sv", "sdc_generated_source/unsafe.sdc"],
    ["sdc_generated_source/gen.sv", "sdc_generated_source/register.sdc"],
    ["sdc_generated_source/gen.vhd", "sdc_generated_source/register.sdc"],
    ["sdc_generated_source/nested.sv", "sdc_generated_source/unsafe.sdc"],
    ["sdc_generated_source/box.sv", "sdc_generated_source/box.sdc"],
    ["sdc_generated_source/rdc.sv", "sdc_generated_source/scope.sdc"],
    ["sdc_generated_source/chain_gen.sv", "sdc_generated_source/chain_gen.sdc"],
    ["sdc_generated_source/chain_gen.sv", "sdc_generated_source/unindexed.sdc"],
    # #484: a header that only the text used instead of the both-branches one
    # includes: its process is a crossing's reader.
    [
        "preproc_fallback_includes/top.sv",
        "preproc_fallback_includes/body.svh",
        "preproc_fallback_includes/fast.svh",
    ],
    # #483: callers of another file's package task that test and expand macros.
    [f"package_task_macros/{n}" for n in ("a_cfg.sv", "sync_pkg.sv", "tested.sv", "expanded.sv")],
    # #434: directives inside /* */ comments: a commented-out stub in a CDC
    # design, comments that open and close around directives, a header that
    # leaves its comment open.
    ["preproc_comments/cdc.sv"],
    # #485: a macro named in a string literal; the crossing stands behind it.
    ["preproc_strings/cdc.sv"],
    ["preproc_strings/tokens.sv"],
    ["preproc_comments/branches.sv"],
    ["preproc_comments/tail.sv"],
    ["preproc_comments/header.sv", "preproc_comments/open.svh"],
    # #432: directives behind code on their line: a `define that picks the
    # unsynchronized reader and an `include of an instance in a CDC design, and
    # a `define, an `undef and an `include with code on both sides.
    ["preproc_midline/cdc.sv", "preproc_midline/cdc_body.svh"],
    ["preproc_midline/def_cont.sv"],
    ["preproc_midline/undef.sv"],
    ["preproc_midline/inc_code.sv", "preproc_midline/body.svh"],
    # #436: VHDL extended identifiers, told apart by case only (nets, labels,
    # ports, generate loops, black-box pins, clocks, a guard).
    *(
        [f"sdc_vhdl_extended/{n}.vhd", f"sdc_vhdl_extended/{n}.sdc"]
        for n in ("two", "ext", "names", "box", "loop", "div", "ports")
    ),
    ["sdc_vhdl_extended/mixed.vhd", "sdc_vhdl_extended/mixed.sv"],
    # #424: SDC paths with a step that names no instance (false paths, a case
    # analysis, a clock, -source objects).
    *(
        [f"sdc_path_no_instance/{n}.sv", f"sdc_path_no_instance/{n}.sdc"]
        for n in ("two", "noshadow", "div")
    ),
    # #418: globs whose steps match real instances and read as flattened names,
    # and the VHDL twins of the flattened fixtures.
    *(
        [f"sdc_glob_flattened/{n}", f"sdc_glob_flattened/{n.split('.')[0]}.sdc"]
        for n in (
            *("both.sv", "many.sv", "shadow.sv", "scope.sv", "steps.sv"),
            *("box.sv", "boxreal.sv", "clk.sv", "cfg.vhd"),
        )
    ),
    ["sdc_flattened_leaf/leaf.sv", "sdc_flattened_leaf/glob.sdc"],
    ["sdc_flattened_leaf/leaf.vhd", "sdc_flattened_leaf/leaf.sdc"],
    ["sdc_flattened_leaf/leaf.vhd", "sdc_flattened_leaf/glob.sdc"],
    # #417: nets whose instance path is folded into their name.
    *(
        [f"sdc_folded_net/{n}", f"sdc_folded_net/{n.split('.')[0]}.sdc"]
        for n in (
            "net.sv",
            "net.vhd",
            "real.sv",
            "elems.sv",
            "ambig.sv",
            "taken.sv",
            "clk.sv",
            "under.sv",
        )
    ),
    ["sdc_flattened_names/flat.vhd", "sdc_flattened_names/flat_vhdl.sdc"],
    # #415: register names beside a same-named instance in a generate block, or
    # of the scope itself, plain, under paths and flattened.
    *(
        [f"sdc_register_shadow/{n}", f"sdc_register_shadow/{n.split('.')[0]}.sdc"]
        for n in ("flop.sv", "flop.vhd", "array.sv", "loop.sv", "scopes.sv", "ambig.sv", "roles.sv")
    ),
    # #412: Quartus register paths of one instance step (false paths, a case
    # analysis, a clock, a -source object, an ambiguous u, entity:instance).
    ["sdc_register_output_pins/case.sv", "sdc_quartus_one_level/case.sdc"],
    ["sdc_register_output_pins/clock.sv", "sdc_quartus_one_level/clock.sdc"],
    ["sdc_generated_source/gen.sv", "sdc_quartus_one_level/source.sdc"],
    ["sdc_generated_source/nested.sv", "sdc_quartus_one_level/nested.sdc"],
    ["sdc_quartus_one_level/one.sv", "sdc_quartus_one_level/one.sdc"],
    ["sdc_quartus_one_level/entity.sv", "sdc_quartus_one_level/entity.sdc"],
    ["sdc_quartus_one_level/leaf.vhd", "sdc_quartus_one_level/leaf.sdc"],
    # #478: Quartus's entity:instance name below a path, in scopes and arrays,
    # folded and in VHDL.
    ["sdc_quartus_entity/deep.sv", "sdc_quartus_entity/deep.sdc"],
    ["sdc_quartus_entity/scopes.sv", "sdc_quartus_entity/scopes.sdc"],
    ["sdc_quartus_entity/arrays.sv", "sdc_quartus_entity/arrays.sdc"],
    ["sdc_quartus_entity/folded.sv", "sdc_quartus_entity/folded.sdc"],
    ["sdc_quartus_entity/deep.vhd", "sdc_quartus_entity/deep_vhdl.sdc"],
    # #437: register pins in any case (false paths, a reset pin, a case
    # analysis, clocks and a -source object), and a real pin called d.
    ["sdc_register_pin_case/inp.sv", "sdc_register_pin_case/inp.sdc"],
    ["sdc_register_pin_case/real.sv", "sdc_register_pin_case/real.sdc"],
    ["sdc_register_pin_case/real.vhd", "sdc_register_pin_case/real.sdc"],
    ["sdc_vhdl_case/up.vhd", "sdc_register_pin_case/up.sdc"],
    ["sdc_register_names/rdc.sv", "sdc_register_pin_case/reset.sdc"],
    ["sdc_register_output_pins/case.sv", "sdc_register_pin_case/case.sdc"],
    ["sdc_register_output_pins/clock.sv", "sdc_register_pin_case/clock.sdc"],
    # #474: an index in a path step is no glob class: an array that is not
    # there, its element beside u10, one level down, a loop beside a block g0,
    # escaped names that hold an index, real classes, a register's bit beside
    # an instance s_reg0, and a black-box cell.
    ["sdc_indexed_step/base.sv", "sdc_indexed_step/base.sdc"],
    ["sdc_indexed_step/base.vhd", "sdc_indexed_step/base.sdc"],
    ["sdc_indexed_step/array.sv", "sdc_indexed_step/array.sdc"],
    ["sdc_indexed_step/mid.sv", "sdc_indexed_step/mid.sdc"],
    ["sdc_indexed_step/loop.sv", "sdc_indexed_step/loop.sdc"],
    ["sdc_indexed_step/loop.vhd", "sdc_indexed_step/loop.sdc"],
    ["sdc_indexed_step/escaped.sv", "sdc_indexed_step/escaped.sdc"],
    ["sdc_indexed_step/classes.sv", "sdc_indexed_step/classes.sdc"],
    ["sdc_indexed_step/registers.sv", "sdc_indexed_step/registers.sdc"],
    ["sdc_indexed_step/cells.sv", "sdc_indexed_step/cells.sdc"],
    # #420: tied nets and clocks of copies in generate blocks, and three on one line.
    ["cdc_copy_labels/ties.sv", "cdc_copy_labels/ties.sdc"],
    ["cdc_copy_labels/domains.sv", "cdc_copy_labels/domains.sdc"],
    ["cdc_copy_labels/sameline.sv", "cdc_copy_labels/ties.sdc"],
    # #513: Quartus's entity:instance in front of the last step of a path.
    ["sdc_quartus_entity_mid/base.sv", "sdc_quartus_entity_mid/objects.sdc"],
    ["sdc_quartus_entity_mid/base.vhd", "sdc_quartus_entity_mid/objects.sdc"],
    ["sdc_quartus_entity_mid/mid.sv", "sdc_quartus_entity_mid/objects.sdc"],
    ["sdc_quartus_entity_mid/mid.sv", "sdc_quartus_entity_mid/separator.sdc"],
    ["sdc_quartus_entity_mid/elsewhere.sv", "sdc_quartus_entity_mid/objects.sdc"],
    ["sdc_quartus_entity_mid/tie.sv", "sdc_quartus_entity_mid/tie.sdc"],
    ["sdc_quartus_entity_mid/cells.sv", "sdc_quartus_entity_mid/cells.sdc"],
    # #475: a Design Compiler bit that is an instance array element's name too.
    ["sdc_dc_bit_instance/base.sv", "sdc_dc_bit_instance/cells.sdc"],
    ["sdc_dc_bit_instance/mid.sv", "sdc_dc_bit_instance/cells.sdc"],
    ["sdc_dc_bit_instance/block.sv", "sdc_dc_bit_instance/cells.sdc"],
    ["sdc_dc_bit_instance/dims.sv", "sdc_dc_bit_instance/dims.sdc"],
    ["sdc_dc_bit_instance/launch.sv", "sdc_dc_bit_instance/launch.sdc"],
    ["sdc_dc_bit_instance/units.sv", "sdc_dc_bit_instance/units.sdc"],
    # #477: ambiguous paths with a glob net, register or pin, or with a u in two
    # modules; one that names a copy, one whose instance path is the glob, the
    # elements of two arrays, black-box pins, two tops and `ifdef alternatives.
    ["sdc_ambiguous_glob_leaf/base.sv", "sdc_ambiguous_glob_leaf/nets.sdc"],
    ["sdc_ambiguous_glob_leaf/hub.sv", "sdc_ambiguous_glob_leaf/registers.sdc"],
    ["sdc_ambiguous_glob_leaf/parents.sv", "sdc_ambiguous_glob_leaf/one.sdc"],
    ["sdc_ambiguous_glob_leaf/parents.vhd", "sdc_ambiguous_glob_leaf/one.sdc"],
    ["sdc_ambiguous_glob_leaf/parents.sv", "sdc_ambiguous_glob_leaf/steps.sdc"],
    ["sdc_ambiguous_glob_leaf/arrays.sv", "sdc_ambiguous_glob_leaf/arrays.sdc"],
    ["sdc_ambiguous_glob_leaf/cells.sv", "sdc_ambiguous_glob_leaf/cells.sdc"],
    ["sdc_ambiguous_glob_leaf/parents_cells.sv", "sdc_ambiguous_glob_leaf/cells.sdc"],
    ["sdc_ambiguous_glob_leaf/tops.sv", "sdc_ambiguous_glob_leaf/nets.sdc"],
    ["sdc_ambiguous_glob_leaf/alternatives.sv", "sdc_ambiguous_glob_leaf/alternatives.sdc"],
    # #479: flattened names in another case: SV as written, VHDL in any case,
    # a path that crosses languages, a generate label and a black-box cell.
    ["sdc_flattened_case/base.sv", "sdc_flattened_case/base.sdc"],
    ["sdc_flattened_case/base.vhd", "sdc_flattened_case/vhdl.sdc"],
    ["sdc_flattened_case/mixed.sv", "sdc_flattened_case/mixed.vhd", "sdc_flattened_case/mixed.sdc"],
    ["sdc_flattened_case/gen.sv", "sdc_flattened_case/gen.sdc"],
    ["sdc_flattened_case/cells.sv", "sdc_flattened_case/cells.sdc"],
    # #433: directives in the text of a macro: a conditional that picks the
    # unsynchronized reader of a crossing, one behind another macro, one the
    # source closes, and an `include of an instance.
    ["preproc_macro_body/cdc.sv"],
    ["preproc_macro_body/nested.sv"],
    ["preproc_macro_body/open.sv"],
    ["preproc_macro_body/include.sv", "preproc_macro_body/body.svh"],
    # #453: conditionals on an expression: one that picks the unsynchronized
    # reader of a crossing, an `elsif chain, one over several lines, one in a
    # macro's text, and an include guard.
    ["preproc_expr/cdc.sv"],
    ["preproc_expr/elsif.sv"],
    ["preproc_expr/lines.sv"],
    ["preproc_expr/body.sv"],
    ["preproc_expr/guard.sv", "preproc_expr/guard.svh"],
    # #435: three and more same-named declarations on one source line: crossings
    # in three alternatives and in three uses of a macro (with and without an
    # SDC file), alternatives, macros, a header spliced four times, plain text.
    ["node_id_column/cdc.sv", "node_id_column/cdc.svh"],
    ["node_id_column/cdc.sv", "node_id_column/cdc.svh", "node_id_column/cdc.sdc"],
    ["node_id_column/three.sv", "node_id_column/defs.svh"],
    ["node_id_column/four.sv", "node_id_column/defs.svh"],
    ["node_id_column/macros.sv", "node_id_column/macros.svh"],
    ["node_id_column/spliced.sv", "node_id_column/spliced.svh"],
    ["node_id_column/plain.sv"],
    # #489: the same in VHDL, with a crossing into the fourth process of a line.
    ["node_id_column/processes.vhd"],
    ["node_id_column/assigns.vhd"],
    # #497: a header in like-named modules of two files: which module's `N`
    # sizes its instance array must not depend on the builder.
    [
        "update_shared_header/arr_a.sv",
        "update_shared_header/arr_b.sv",
        "update_shared_header/arr.svh",
        "update_shared_header/arr.sdc",
    ],
    [
        "update_shared_header/a.sv",
        "update_shared_header/c.sv",
        "update_shared_header/cap.svh",
    ],
    # #496: a crossing on an undeclared net.
    ["update_undeclared_net/flop.sv", "update_undeclared_net/two_flops.sv"],
    # #495: like-named modules share one undeclared net.
    [
        "update_undeclared_net/leaf.sv",
        "update_undeclared_net/leaf_b.sv",
        "update_undeclared_net/like_a.sv",
        "update_undeclared_net/like_b.sv",
    ],
    # #660: `s++`, `s--` and streaming targets are writes; loop variables are not.
    ["increment_writes/writes.sv", "increment_writes/loops.sv"],
    # #537: a header of a skipped branch that another file includes for real.
    ["include_in_branch/x.svh", "include_in_branch/a.sv", "include_in_branch/b.sv"],
    # #539: a named parameter override per branch decides what an array element reads.
    ["override_branches/top.sv"],
    # #737: `ifdef branches inside a statement, and processes that no compile has together.
    ["branch_in_statement/top.sv"],
    ["preproc_open_define/a_cfg.sv", "preproc_open_define/top.sv"],
    # #771: a macro whose earlier text a branch overrides.
    ["preproc_macro_overrides/a_cfg.sv", "preproc_macro_overrides/top.sv"],
    # #661: clock pins on bits of vectors, through ports, loops, gates and branches.
    ["clock_vector_bits/bits.sv"],
    ["clock_vector_bits/gated.sv", "clock_vector_bits/unknown.sv"],
    ["clock_vector_bits/ports.sv"],
    ["clock_vector_bits/branches.sv"],
    ["clock_vector_bits/bits.vhd"],
    # #632: the bits of a net that a reader takes, in the CDC and the RDC view.
    ["vector_bits/apart.sv"],
    ["vector_bits/whole.sv"],
    ["vector_bits/unrecorded.sv"],
    # #749: synchronizer stages written in place in a generate loop.
    ["cdc_generate_stages/top.sv"],
    # #822: primary inputs launched in their set_input_delay -clock.
    ["sdc_input_delay/top.sv", "sdc_input_delay/top.sdc"],
    ["cdc_quasi_static/top.sv"],
    ["cdc_tied_clock_mux/top.sv", "cdc_tied_clock_mux/top.sdc"],
    ["cdc_gate_qualifier/top.sv"],
    ["cdc_clock_cells/top.sv"],
    # #824: the source and destination registers of each crossing.
    ["cdc_registers/top.sv"],
    ["rdc_reset_data/top.sv"],
    ["rdc_reset_data_qualifier/top.sv"],
    # #823: [rdc] implies (the parity itself runs without the declaration).
    ["rdc_reset_implies/top.sv"],
    # #820: a net read only as an asynchronous reset is no CDC data read.
    ["cdc_async_reset/top.sv", "cdc_async_reset/top_vhdl.vhd"],
]


def _build(tmp_path: Path, fixtures_dir: Path, names: list[str]) -> Path:
    for name in names:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text((fixtures_dir / name).read_text())
    run_build(tmp_path)
    return default_db_path(tmp_path)


@pytest.mark.parametrize("names", _FIXTURE_SETS, ids=lambda n: "+".join(n))
def test_sql_clock_summary_matches_oracle(
    tmp_path: Path, fixtures_dir: Path, names: list[str]
) -> None:
    db = _build(tmp_path, fixtures_dir, names)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        sql = clock_summary_sql(conn)
    assert sql == oracle  # byte-identical: domains, cdc_suspect_count, cdc_suspects


def test_sql_clock_summary_matches_oracle_with_a_configured_top(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """#197: the configured tops reach both builders; the SQL path reads them
    from the database's ``top`` meta key when not given."""
    names = ["cdc_reuse.sv", "cdc_reuse_tb.sv", "cdc_reuse_tb_fifo.sv", "cdc_multi_top.sv"]
    for name in names:
        (tmp_path / name).write_text((fixtures_dir / name).read_text())
    run_build(tmp_path, options=BuildOptions(top=["rp_bank", "mt_soc"]))
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph, ["mt_soc", "rp_bank"])
    assert oracle != summary.clock_summary(graph)  # the tops change the listing
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == oracle
        assert clock_summary_sql(conn, ["mt_soc", "rp_bank"]) == oracle
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == oracle


@pytest.mark.parametrize("tops", [["blk"], ["soc", "blk"]], ids=["blk", "soc+blk"])
def test_sql_clock_summary_matches_oracle_configured_sub_top(
    tmp_path: Path, fixtures_dir: Path, tops: list[str]
) -> None:
    """#365: NetworkX == stored == SQL for lone -to [get_ports <input>] on a
    configured top that is also instantiated by another unit."""
    src = fixtures_dir / "sdc_port_direction"
    (tmp_path / "sub_top.sv").write_text((src / "sub_top.sv").read_text())
    (tmp_path / "sub_top.sdc").write_text((src / "sub_top.sdc").read_text())
    run_build(tmp_path, options=BuildOptions(top=tops))
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph, tops)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == oracle
        assert clock_summary_sql(conn, tops) == oracle
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == oracle


#: #237: fixture sets built with a ``[cdc] static`` list — by path, glob,
#: ambiguous bare name, next to an SDC tie and the RDC scan mux.
_STATIC_SETS = [
    (["case_analysis/case_scan.sv"], ["u_dft/scan_mode_o"]),
    (["case_analysis/case_scan.sv"], ["u_dft/tap_scan", "d", "u_d*/scan_*"]),
    (
        ["case_analysis/case_scan.sv", "case_analysis/case_scan.sdc", "cdc_comb_depth.sv"],
        ["u_dft.tap_scan", "multi_instance_clock_missing"],
    ),
    (["rdc/rdc_scan.sv", "rdc/rdc_sync.sv"], ["u_tap/scan_mode_o"]),
    (["tied_mux/tied_mux.sv", "rdc/rdc_sync.sv"], ["u_dft/scan_mode_o", "scan_mode"]),
    (
        ["rdc/rdc_scan.sv", "case_analysis/case_scan.sv", "multi_instance_clock.sv"],
        ["scan_mode_o", "u_*/scan_mode_o"],
    ),
    # #254: patterns that match no net (a typo, a wrong path, a glob), next
    # to one that does and an SDC tie that does not.
    (
        ["cdc_unmatched/unmatched.sv", "cdc_unmatched/unmatched_typo.sdc"],
        ["scan_mod", "scan_mode", "u_buf/scan_mode", "nope_*"],
    ),
]


@pytest.mark.parametrize(
    ("names", "static"), _STATIC_SETS, ids=lambda v: "+".join(v) if isinstance(v, list) else v
)
def test_sql_clock_summary_matches_oracle_with_cdc_static(
    tmp_path: Path, fixtures_dir: Path, names: list[str], static: list[str]
) -> None:
    """#237: the config list reaches both builders; the SQL path reads it from
    the database's ``cdc_static`` meta key when not given."""
    for name in names:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text((fixtures_dir / name).read_text())
    run_build(tmp_path, options=BuildOptions(static=static))
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph, (), static)
    assert oracle != summary.clock_summary(graph)  # the list changes the payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == oracle
        assert clock_summary_sql(conn, static=static) == oracle
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == oracle


#: #248: fixture sets built with ``[cdc] same_clock`` groups — bare names,
#: a path naming one instance's copy, a glob, overlapping groups, a group
#: matching nothing — next to the RDC scan mux, an SDC tie and an expansion.
_SAME_CLOCK_SETS = [
    (["same_clock/same_clock.sv"], [["clk_i", "core_clk"]]),
    (["same_clock/same_clock.sv"], [["clk_i", "core_clk"], ["aux_clk_i", "core_clk"]]),
    (["same_clock/same_clock_two_mux.sv"], [["clk_a_i", "u_mux_a/clk_o"], ["nothing"]]),
    (
        ["same_clock/same_clock_two_mux.sv", "same_clock/same_clock.sv"],
        [["clk_a_i", "clk_b_i", "u_mux_*.clk_o"], ["clk_i", "u_mux/clk_o"]],
    ),
    (
        ["rdc/rdc_scan.sv", "rdc/rdc_scan.sdc", "rdc/rdc_sync.sv", "multi_instance_clock.sv"],
        [["clk_a", "clk_b"], ["clk*"]],
    ),
    # #251: the documented PLL-stub group, next to the #248 mux fixture.
    (
        ["same_clock_pll/pll_stub_soc.sv", "same_clock/same_clock.sv"],
        [["clk_i", "u_pll_sub/ref_clk_o", "u_pll_sub/core_clk"]],
    ),
    # #250: configured groups merged with the SDC-declared ones (one shared
    # with an SDC group, one the same as an SDC group).
    (
        ["sdc_same_clock/sdc_same_clock.sv", "sdc_same_clock/sdc_same_clock.sdc"],
        [["mux_clk", "div_clk"], ["clk_i", "u_mux/clk_o"]],
    ),
    # #254: members that match no net, one also in an SDC-declared group.
    (
        ["cdc_unmatched/unmatched.sv", "cdc_unmatched/unmatched_typo.sdc"],
        [["clk_a", "clk_z"], ["clk_q", "clk_b"]],
    ),
]


@pytest.mark.parametrize(
    ("names", "same_clock"),
    _SAME_CLOCK_SETS,
    ids=lambda v: "+".join(v) if isinstance(v, list) and isinstance(v[0], str) else repr(v),
)
def test_sql_clock_summary_matches_oracle_with_cdc_same_clock(
    tmp_path: Path, fixtures_dir: Path, names: list[str], same_clock: list[list[str]]
) -> None:
    """#248: the groups reach both builders; the SQL path reads them from the
    database's ``cdc_same_clock`` meta key when not given."""
    for name in names:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text((fixtures_dir / name).read_text())
    run_build(tmp_path, options=BuildOptions(same_clock=same_clock))
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph, (), (), same_clock)
    assert "same_clock" in oracle  # the groups change the payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == oracle
        assert clock_summary_sql(conn, same_clock=same_clock) == oracle
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == oracle


def test_sql_reports_the_degraded_analysis(tmp_path: Path, fixtures_dir: Path) -> None:
    """The bounded SQL path must carry the #176 verdict, not just the oracle.

    ``pipeline._refresh_summaries_and_counts_from_db`` rewrites the stored
    summary from this function after every bounded ``update``; if it omitted
    the field, an update would silently downgrade a degraded payload to one
    that reads as complete. Since #180 the swapped-clock repro is *resolved*,
    so the degraded case is the recursive instantiation the expansion cannot
    bottom out.
    """
    db = _build(tmp_path, fixtures_dir, ["multi_instance_recursive.sv"])
    with SqliteStore(db)._connect() as conn:
        payload = clock_summary_sql(conn)

    assert payload["cdc_analysis"] == "degraded"
    assert payload["cdc_suspect_count"] == 0  # the false zero, labelled
    assert [d["collapsed"] for d in payload["domains"]] == [True]
    ports = {c["port"] for c in payload["alias_collapses"]}
    assert ports == {"rec_swap.lclk", "rec_swap.rclk"}
    assert payload["instance_contexts"] == []


def test_sql_recovers_the_multi_instance_crossings(tmp_path: Path, fixtures_dir: Path) -> None:
    """#180 on the out-of-core path: the swapped-clock repro reports both
    crossings with their instance paths, and is complete."""
    db = _build(tmp_path, fixtures_dir, ["multi_instance_clock.sv"])
    with SqliteStore(db)._connect() as conn:
        payload = clock_summary_sql(conn)

    assert payload["cdc_analysis"] == "complete"
    assert payload["alias_collapses"] == []
    # Absent `collapsed` means false (#207).
    assert not any("collapsed" in d for d in payload["domains"])
    assert {d["qualified_name"] for d in payload["domains"]} == {
        "async_axi_fifo.s_clk_i",
        "async_axi_fifo.m_clk_i",
    }
    assert payload["instance_contexts"] == [
        {
            "module": "cdc_gray_fifo",
            "instance_count": 2,
            "instances": ["async_axi_fifo.u_fwd", "async_axi_fifo.u_rev"],
        }
    ]
    assert payload["cdc_suspect_count"] == 2
    # Both crossings are named by the FIFO's own ports (#193). They stay two
    # entries because their synchronizer verdicts differ, not because of the
    # top-level clocks (s_clk_i -> m_clk_i in u_fwd, m_clk_i -> s_clk_i in u_rev).
    assert {
        (tuple(s["instances"]), s["scope"], s["driver_domain"], s["reader_domain"])
        for s in payload["cdc_suspects"]
    } == {
        (("async_axi_fifo.u_fwd",), "cdc_gray_fifo", "wr_clk_i", "rd_clk_i"),
        (("async_axi_fifo.u_rev",), "cdc_gray_fifo", "wr_clk_i", "rd_clk_i"),
    }


def test_sql_reports_complete_on_ordinary_hierarchy(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir, ["two_clock_cdc.sv"])
    with SqliteStore(db)._connect() as conn:
        payload = clock_summary_sql(conn)

    assert payload["cdc_analysis"] == "complete"
    assert payload["alias_collapses"] == []


@pytest.mark.parametrize("names", _FIXTURE_SETS, ids=lambda n: "+".join(n))
def test_sql_reset_summary_matches_oracle(
    tmp_path: Path, fixtures_dir: Path, names: list[str]
) -> None:
    db = _build(tmp_path, fixtures_dir, names)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.reset_summary(graph)
    with SqliteStore(db)._connect() as conn:
        sql = reset_summary_sql(conn)
    assert sql == oracle  # byte-identical reset groups (alias-merged), via SQL


def test_two_clock_fixture_shape(tmp_path: Path, fixtures_dir: Path) -> None:
    # Sanity: the canonical fixture is two domains + exactly one CDC suspect.
    db = _build(tmp_path, fixtures_dir, ["two_clock_cdc.sv"])
    with SqliteStore(db)._connect() as conn:
        sql = clock_summary_sql(conn)
    assert len(sql["domains"]) == 2
    assert sql["cdc_suspect_count"] == 1


def test_graphquery_falls_back_to_sql_without_summary(tmp_path: Path, fixtures_dir: Path) -> None:
    # Drop the persisted summary so GraphQuery takes the out-of-core SQL path
    # (simulates a pre-v8 / migrated database), and assert it equals the oracle.
    db = _build(tmp_path, fixtures_dir, ["two_clock_cdc.sv", "dataflow.vhd"])
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph)

    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM summaries WHERE name = 'clock_domains'")
    conn.commit()
    conn.close()

    assert SqliteStore(db).load_summary("clock_domains") is None  # fallback armed
    assert GraphQuery(db).clock_domains() == oracle


def test_graphquery_prefers_persisted_summary(tmp_path: Path, fixtures_dir: Path) -> None:
    # With the summary present, GraphQuery serves it directly and still matches.
    db = _build(tmp_path, fixtures_dir, ["two_clock_cdc.sv"])
    graph, _f, _m = SqliteStore(db).load()
    assert GraphQuery(db).clock_domains() == summary.clock_summary(graph)


# --- UVM topology -----------------------------------------------------------

# Fixture sets exercising the EXTENDS-chain role classification + TEST_COVERS.
_UVM_FIXTURE_SETS = [
    ["uvm_tb.sv", "verif_constructs.sv"],
    ["ext_uvm.sv"],
]


@pytest.mark.parametrize("names", _UVM_FIXTURE_SETS, ids=lambda n: "+".join(n))
def test_sql_uvm_summary_matches_oracle(
    tmp_path: Path, fixtures_dir: Path, names: list[str]
) -> None:
    """The bounded subgraph scan equals the NetworkX UVM oracle, byte for byte."""
    db = _build(tmp_path, fixtures_dir, names)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.uvm_summary(graph)
    with SqliteStore(db)._connect() as conn:
        sql = uvm_summary_sql(conn)
    assert sql == oracle  # byte-identical: components + test_covers


def test_graphquery_falls_back_to_sql_uvm_without_summary(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """With the persisted UVM summary deleted, GraphQuery serves it via the bounded
    subgraph fallback (no full load) and still equals the oracle."""
    # Drop the persisted summary so GraphQuery takes the out-of-core subgraph path.
    db = _build(tmp_path, fixtures_dir, ["uvm_tb.sv", "verif_constructs.sv"])
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.uvm_summary(graph)

    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM summaries WHERE name = 'uvm_topology'")
    conn.commit()
    conn.close()

    assert SqliteStore(db).load_summary("uvm_topology") is None  # fallback armed
    assert GraphQuery(db).uvm_topology() == oracle


# --- UPF power domains (M10 second wedge) -----------------------------------


def _build_upf(tmp_path: Path, fixtures_dir: Path) -> Path:
    """The counter design plus its UPF, flattened into one build root."""
    for name in ("top.v", "simple_counter.sv"):
        (tmp_path / name).write_text((fixtures_dir / name).read_text())
    (tmp_path / "power.upf").write_text((fixtures_dir / "upf" / "power.upf").read_text())
    run_build(tmp_path)
    return default_db_path(tmp_path)


def test_sql_power_summary_matches_oracle(tmp_path: Path, fixtures_dir: Path) -> None:
    """The bounded power-domain subgraph scan equals the NetworkX oracle, byte for byte."""
    db = _build_upf(tmp_path, fixtures_dir)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.power_summary(graph)
    with SqliteStore(db)._connect() as conn:
        sql = power_summary_sql(conn)
    assert sql == oracle  # byte-identical: domain_count, isolated_count, domains
    assert sql["domain_count"] == 2 and sql["isolated_count"] == 1


def test_graphquery_falls_back_to_sql_power_without_summary(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """With the persisted power summary deleted, GraphQuery serves it via the bounded
    subgraph fallback (no full load) and still equals the oracle."""
    db = _build_upf(tmp_path, fixtures_dir)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.power_summary(graph)
    assert SqliteStore(db).load_summary("power_domains") is not None  # actually persisted

    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM summaries WHERE name = 'power_domains'")
    conn.commit()
    conn.close()

    assert SqliteStore(db).load_summary("power_domains") is None  # fallback armed
    assert GraphQuery(db).power_domains() == oracle
