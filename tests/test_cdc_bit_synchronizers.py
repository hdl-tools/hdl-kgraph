"""A bus through one synchronizer module of one bit per bit is a bus (#570).

The port of the module has one bit, so each copy used to read as a synchronized bit,
although the copies resolve in different cycles. The bits that cross into one clock are
now put together for each register: several bits are judged like the bus read in place.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "cdc_bit_synchronizers"
_ONE, _MANY = "n_flop", "multi_bit_n_flop"


def _entries(root: Path) -> list[dict[str, Any]]:
    """The crossings of the design in *root*. Both builders agree with the stored
    summary."""
    assert run_build(root).parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    entries: list[dict[str, Any]] = payload["cdc_suspects"]
    return entries


def _of(entries: list[dict[str, Any]], module: str) -> list[dict[str, Any]]:
    """The crossings from the registers of *module*."""
    return [e for e in entries if e["driver_id"].rpartition(":")[2].startswith(f"{module}.")]


def _kinds(entries: list[dict[str, Any]]) -> set[str]:
    return {(e["synchronizer"] or {"kind": e["why"]})["kind"] for e in entries}


def _fixture(fixtures_dir: Path, root: Path, name: str) -> None:
    for each in ("cells.sv", name):
        shutil.copy(fixtures_dir / _DIR / each, root)


@pytest.mark.parametrize("deep", ["", "_deep"])
@pytest.mark.parametrize(
    ("top", "kinds"),
    [
        ("loop", {_MANY}),
        ("array", {_MANY}),
        ("by_hand", {_MANY}),
        ("gray", {"gray"}),
        # No bus: one bit, however often it is taken, and registers of one bit.
        ("one", {_ONE}),
        ("one_twice", {_ONE}),
        ("two_registers", {_ONE}),
    ],
)
def test_one_synchronizer_per_bit(
    tmp_path: Path, fixtures_dir: Path, top: str, kinds: set[str], deep: str
) -> None:
    _fixture(fixtures_dir, tmp_path, "top.sv")
    assert _kinds(_of(_entries(tmp_path), top + deep)) == kinds


@pytest.mark.parametrize("top", ["fifo_loop", "fifo_deep", "fifo_array", "fifo_binary"])
def test_the_pointers_of_a_fifo(tmp_path: Path, fixtures_dir: Path, top: str) -> None:
    """Gray pointers are `gray` and their memory is `async_fifo`; binary ones are a bus."""
    _fixture(fixtures_dir, tmp_path, "fifo.sv")
    entries = _of(_entries(tmp_path), top)
    memory = [e for e in entries if e["signal_name"] == "mem"]
    pointers = [e for e in entries if e["signal_name"] != "mem"]
    assert len(memory) == 1 and len(pointers) == 2
    if top == "fifo_binary":
        assert _kinds(pointers) == {_MANY}
        assert memory[0]["synchronizer"] is None
    else:
        assert (_kinds(pointers), _kinds(memory)) == ({"gray"}, {"async_fifo"})


# -- which bits cross ------------------------------------------------------------- #

_REG = "logic [3:0] q; always_ff @(posedge ca) q <= d;"
_TWO = "sync1 u0 (.clk(cb), .d({}), .q(r[0])); sync1 u1 (.clk({}), .d({}), .q(r[1]));"
_LOOP = "for (genvar g = 0; g < {}; g++) begin : g_bit sync1 u (.clk(cb), .d(q[g]), .q(r[g])); end"


def _top(body: str, params: str = "", before: str = "") -> str:
    ports = "input logic ca, cb, cc, input logic [3:0] d, output logic [3:0] r"
    return f"{before}module top {params}({ports});\n{body}\nendmodule\n"


_PACKAGE = (
    "package p; typedef logic b_t; typedef logic [3:0] w_t;"
    " typedef struct packed {logic irq, ack;} s_t; endpackage\n"
)
_ARRAY = "sync1_wrap u [3:0] (.clk(cb), .d(q), .q(r));"
_SOURCE = (
    "module src (input logic ca, input logic [3:0] d);"
    " logic [3:0] q; always_ff @(posedge ca) q <= d; endmodule\n"
)
_WHOLE = (
    "module own (input logic clk, input logic [3:0] q, output logic o);"
    " sync1 u (.clk, .d(q[{}]), .q(o)); endmodule\n"
)
_ID = _WHOLE.replace("own (", "own #(parameter ID) (").format("ID")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Two status bits that are independent cannot be told from a bus.
        (_top(f"{_REG} {_TWO.format('q[1]', 'cb', 'q[3]')}"), _MANY),
        (_top(f"p::s_t q; always_ff @(posedge ca) q <= d[1:0]; "
              f"{_TWO.format('q.irq', 'cb', 'q.ack')}", before=_PACKAGE), _MANY),
        (_top(f"p::w_t q; always_ff @(posedge ca) q <= d; {_LOOP.format(4)}", before=_PACKAGE),
         _MANY),
        (_top("logic q [4]; for (genvar i = 0; i < 4; i++) always_ff @(posedge ca) q[i] <= d[i]; "
              + _LOOP.format(4)), _MANY),
        # The bits get there in other modules, or through wires.
        (_top(f"{_REG} own a (.clk(cb), .q, .o(r[0])); own2 b (.clk(cb), .q, .o(r[1]));",
              before=_WHOLE.format(0) + _WHOLE.format(2).replace("own", "own2")), _MANY),
        (_top(f"{_REG} own a (.clk(cb), .q, .o(r[0])); own2 b (.clk(cb), .q, .o(r[1]));",
              before=_WHOLE.format(2) + _WHOLE.format(2).replace("own", "own2")), _ONE),
        (_top(f"{_REG} logic [3:0] w; assign w = q; " + _LOOP.format(4).replace("q[g]", "w[g]")),
         _MANY),
        (_top(f"{_REG} logic [3:0] w; assign w = q; sync1 u (.clk(cb), .d(w[1]), .q(r[0]));"
              " sync1 v (.clk(cb), .d(q[1]), .q(r[1]));"), _ONE),
        # An array on a register of a named type: no select says that the bits go apart.
        (_top(f"p::w_t q; always_ff @(posedge ca) q <= d; {_ARRAY}",
              before=_PACKAGE), _MANY),
        (_top(f"p::b_t q; always_ff @(posedge ca) q <= d[0]; {_ARRAY}",
              before=_PACKAGE), _ONE),
        # By hierarchical names (#571).
        (_top("src s (.ca, .d); sync1 u (.clk(cb), .d(s.q[2]), .q(r[0]));", before=_SOURCE), _ONE),
        (_top("src s (.ca, .d); " + _TWO.format("s.q[2]", "cb", "s.q[2]"), before=_SOURCE), _ONE),
        (_top("src s (.ca, .d); " + _TWO.format("s.q[1]", "cb", "s.q[2]"), before=_SOURCE), _MANY),
        (_top("src s (.ca, .d); " + _LOOP.format(4).replace("q[g]), .q", "s.q[g]), .q"),
              before=_SOURCE), _MANY),
        # Bits of one register that get to two clocks: one in each.
        (_top(f"{_REG} {_TWO.format('q[1]', 'cc', 'q[3]')}"), _ONE),
        # A loop of one step takes one bit; one without known bounds is a bus.
        (_top(f"{_REG} {_LOOP.format(1)}"), _ONE),
        (_top(f"{_REG} {_LOOP.format('N')}", "#(parameter N)"), _MANY),
        # One bit whose index has no known value stays one bit, two do not.
        (_top(f"{_REG} sync1 u (.clk(cb), .d(q[K]), .q(r[0]));", "#(parameter K)"), _ONE),
        (_top(f"{_REG} {_TWO.format('q[K]', 'cb', 'q[K]')}", "#(parameter K)"), _ONE),
        (_top(f"{_REG} {_TWO.format('q[K]', 'cb', 'q[M]')}", "#(parameter K, parameter M)"),
         _MANY),
        # Read in place, too (#548): the same bit is one, another one makes it a bus.
        (_top(f"{_REG} logic s; always_ff @(posedge cb) begin s <= q[0]; r[1] <= s; end"
              " sync1 u (.clk(cb), .d(q[0]), .q(r[0]));"), _ONE),
        (_top(f"{_REG} logic s; always_ff @(posedge cb) begin s <= q[1]; r[1] <= s; end"
              " sync1 u (.clk(cb), .d(q[0]), .q(r[0]));"), _MANY),
        # Behind an inverter.
        (_top(f"{_REG} logic [3:0] n; assign n = ~q; " + _LOOP.format(4).replace("q[g]", "n[g]")),
         _MANY),
    ],
    ids=["status_bits", "members", "typedef", "unpacked", "modules", "modules_one_bit", "wire",
         "wire_one_bit", "typed_array", "one_bit_typed_array", "hierarchical", "hierarchical_twice",
         "hierarchical_two", "hierarchical_loop",
         "two_clocks", "one_step", "bounds_unknown", "index_unknown", "index_unknown_twice",
         "two_unknown", "in_place_same", "in_place_other", "inverted"],
)  # fmt: skip
def test_which_bits_cross(tmp_path: Path, fixtures_dir: Path, text: str, expected: str) -> None:
    shutil.copy(fixtures_dir / _DIR / "cells.sv", tmp_path)
    (tmp_path / "t.sv").write_text(text)
    assert _kinds(_entries(tmp_path)) == {expected}


_GRAY = "logic [3:0] b, q; always_ff @(posedge ca) begin b <= b + 1; q <= b ^ (b >> 1); end"
_BIND = "bind top sync1 b{0} (.clk(cb), .d(q[{0}]), .q(r[{0}]));\n"
_CHECKER = (
    "module chk (input logic clk, input logic [3:0] q); logic [3:0] r;"
    f" {_LOOP.format(4).replace('cb', 'clk')} endmodule\n"
    "bind top chk c (.clk(cb), .q(q));\n"
)


@pytest.mark.parametrize(
    ("reg", "body", "after", "expected"),
    [
        (_REG, "", _BIND.format(0) + _BIND.format(1), _MANY),
        (_REG, "", "bind top sync1 b [3:0] (.clk(cb), .d(q), .q(r));\n", _MANY),
        (_REG, "", _CHECKER, _MANY),
        (_GRAY, "", _CHECKER, "gray"),
        (_REG, "", _BIND.format(0), _ONE),
        # The bound one and one that the module has itself.
        (_REG, "sync1 u (.clk(cb), .d(q[0]), .q(r[1]));", _BIND.format(0), _ONE),
        (_REG, "sync1 u (.clk(cb), .d(q[1]), .q(r[1]));", _BIND.format(0), _MANY),
    ],
    ids=["two", "array", "loop", "loop_gray", "one", "one_twice", "one_and_another"],
)
def test_synchronizers_that_a_bind_places(
    tmp_path: Path, fixtures_dir: Path, reg: str, body: str, after: str, expected: str
) -> None:
    """#578: a bound synchronizer takes its bit as one in the module does."""
    shutil.copy(fixtures_dir / _DIR / "cells.sv", tmp_path)
    (tmp_path / "t.sv").write_text(_top(f"{reg} {body}") + after)
    assert _kinds(_entries(tmp_path)) == {expected}


#: Reads the register of the module above it, for a synchronizer or in its own flops.
_READS_UP = (
    "module up (input logic clk, output logic [3:0] r); "
    + _LOOP.format(4).replace("cb", "clk").replace("q[g]", "top.q[g]")
    + " endmodule\n"
)
_SYNC_UP = (
    "module up #(parameter G = 0) (input logic clk, output logic o); logic m;"
    " always_ff @(posedge clk) begin m <= top.q[G]; o <= m; end endmodule\n"
)
_UP_LOOP = "for (genvar g = 0; g < 4; g++) begin : g_up up #(g) u (.clk(cb), .o(r[g])); end"


@pytest.mark.parametrize(
    ("reg", "body", "module", "expected"),
    [
        (_REG, "up u (.clk(cb), .r);", _READS_UP, _MANY),
        (_GRAY, "up u (.clk(cb), .r);", _READS_UP, "gray"),
        (_REG, "up u (.clk(cb), .r);", _READS_UP.replace("q[g]", "q[2]"), _ONE),
        (_REG, _UP_LOOP, _SYNC_UP, _MANY),
        (_GRAY, _UP_LOOP, _SYNC_UP, "gray"),
        # Bound and by name at once.
        (_REG, "", _READS_UP + "bind top up u (.clk(cb), .r(r));\n", _MANY),
    ],
    ids=["port", "port_gray", "port_one_bit", "flop", "flop_gray", "bound"],
)
def test_synchronizers_that_read_the_bit_by_its_path(
    tmp_path: Path, fixtures_dir: Path, reg: str, body: str, module: str, expected: str
) -> None:
    """#571: `top.q[g]` in a module below is a read of that bit of `q`."""
    shutil.copy(fixtures_dir / _DIR / "cells.sv", tmp_path)
    (tmp_path / "t.sv").write_text(_top(f"{reg} {body}") + module)
    assert _kinds(_entries(tmp_path)) == {expected}


def test_a_module_per_instance_with_a_register_of_its_own(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """Each instance hands one bit of its own register on, whatever its index is."""
    shutil.copy(fixtures_dir / _DIR / "cells.sv", tmp_path)
    own = _ID.replace("sync1 u", "logic [3:0] own_q; always_ff @(posedge ca) own_q <= q; sync1 u")
    own = own.replace(".d(q[ID])", ".d(own_q[ID])").replace(
        "(input logic clk", "(input logic ca, clk"
    )
    uses = (
        "own #(0) a (.ca, .clk(cb), .q(d), .o(r[0])); own #(1) b (.ca, .clk(cb), .q(d), .o(r[1]));"
    )
    (tmp_path / "t.sv").write_text(_top(uses, before=own))
    assert _kinds(_entries(tmp_path)) == {_ONE}


@pytest.mark.parametrize(
    ("waiver", "left"),
    [
        ("-from [get_cells {q_reg[0]}]", ["top.u1.u_sync"]),
        ("-to [get_cells u0]", ["top.u1.u_sync"]),
        ("-from [get_cells {q_reg[0] q_reg[1]}]", []),
    ],
)
def test_a_waived_bit_still_counts_for_the_others(
    tmp_path: Path, fixtures_dir: Path, waiver: str, left: list[str]
) -> None:
    """The bits of a register that only bundles them are waived one by one."""
    shutil.copy(fixtures_dir / _DIR / "cells.sv", tmp_path)
    two = _TWO.format("q[0]", "cb", "q[1]").replace("sync1", "sync1_wrap")
    (tmp_path / "t.sv").write_text(_top(f"{_REG} {two}"))
    (tmp_path / "t.sdc").write_text(
        "create_clock -name a -period 10 [get_ports ca]\n"
        f"create_clock -name b -period 7 [get_ports cb]\nset_false_path {waiver}\n"
    )
    entries = _entries(tmp_path)
    assert _kinds(entries) == ({_MANY} if left else set())
    assert [path for e in entries for path in e["instances"]] == left
