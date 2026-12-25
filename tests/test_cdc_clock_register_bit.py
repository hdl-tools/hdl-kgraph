"""A register of which one bit is a clock (#688).

``always_ff @(posedge g[1]) z <= g[2];`` listed nothing: all of ``g`` counted as a
clock net, and a clock read as data is no crossing. Only the bits that are clocks
count so now. Every form is compared with a clock register of its own.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import bits, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_FIXTURE = "cdc_clock_register_bit"
_HEAD = "module top(input logic ca, cb, d, input logic [1:0] e, output logic z, y);\n"
_FF = "module ff(input logic ck, d, output logic q); always_ff @(posedge ck) q <= d; endmodule\n"
_G = "logic [2:0] g; always_ff @(posedge ca) g <= {e, d};\n"
Rows = set[tuple[str, str, str]]


def _build(root: Path, text: str, sdc: str = "", name: str = "top.sv") -> dict[str, Any]:
    root.mkdir(exist_ok=True)
    (root / name).write_text(text)
    (root / "c.sdc").write_text(sdc)
    assert run_build(root).parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    shown = json.dumps(payload, ensure_ascii=False)
    assert bits.BIT_MARK not in shown
    return payload


def _rows(payload: dict[str, Any]) -> Rows:
    assert payload["cdc_analysis"] == "complete"
    return {
        (e["signal_name"], e["driver_domain"].split(".")[-1], e["reader_domain"].split(".")[-1])
        for e in payload["cdc_suspects"]
    }


def _design(body: str, extra: str = "") -> str:
    return f"{_HEAD}{body}\nendmodule\n{extra}"


_G2: Rows = {("g", "ca", "g[1]")}


@pytest.mark.parametrize(
    ("reader", "rows"),
    [
        ("always_ff @(posedge g[1]) z <= g[2];", _G2),
        ("always_ff @(posedge g[1]) z <= ^g[2:1];", _G2),
        ("always_ff @(posedge g[1]) z <= ^g;", _G2),
        ("always_ff @(posedge g[1]) if (g[0]) z <= d;", _G2),
        ("always_ff @(posedge g[1]) z <= g[e];", _G2),  # it may be another bit
        # The clock read as data, as for a register of its own.
        ("always_ff @(posedge g[1]) z <= g[1];", set()),
        ("always_ff @(posedge g[1]) z <= g[1:1];", set()),
        ("always_ff @(posedge g[1]) z <= d; always_ff @(posedge cb) y <= g[1];", set()),
        # Which bit is the clock is not known: all of them count as one.
        ("always_ff @(posedge g[e]) z <= g[2];", set()),
        # Another domain, and two bits that are clocks.
        (
            "always_ff @(posedge g[1]) z <= d; always_ff @(posedge cb) y <= g[2];",
            {("g", "ca", "cb")},
        ),
        ("always_ff @(posedge g[1]) z <= g[0]; always_ff @(posedge g[0]) y <= g[1];", set()),
        (
            "always_ff @(posedge g[1]) z <= g[2]; always_ff @(posedge g[0]) y <= g[2];",
            {("g", "ca", "g[0]"), ("g", "ca", "g[1]")},
        ),
        # On ports, beside a process that is clocked by the bit.
        (
            "always_ff @(posedge g[1]) z <= d; ff u(.ck(g[1]), .d(g[2]), .q(y));",
            {("d", "ca", "ck")},
        ),
        ("always_ff @(posedge g[1]) z <= d; ff u(.ck(g[1]), .d(g[1]), .q(y));", set()),
        (
            "always_ff @(posedge g[1]) z <= d; ff u(.ck(g[1]), .d(g[2] & d), .q(y));",
            {("d", "ca", "ck")},
        ),
    ],
)
def test_only_the_bits_that_are_clocks_are_no_data(tmp_path: Path, reader: str, rows: Rows) -> None:
    assert _rows(_build(tmp_path, _design(_G + reader, _FF))) == rows


@pytest.mark.parametrize(
    ("body", "rows"),
    [
        # A ripple counter: each bit reads itself only.
        (
            "logic [2:0] g; always_ff @(posedge ca) g[0] <= ~g[0];\n"
            "always_ff @(posedge g[0]) g[1] <= ~g[1];\nalways_ff @(posedge g[1]) g[2] <= ~g[2];",
            set(),
        ),
        (
            "logic [2:0] g; always_ff @(posedge ca) g[0] <= ~g[0];\n"
            "for (genvar i = 1; i < 3; i++) always_ff @(posedge g[i-1]) g[i] <= ~g[i];",
            set(),
        ),
        # Its last bit read on the first clock.
        (
            "logic [2:0] g; always_ff @(posedge ca) g[0] <= ~g[0];\n"
            "always_ff @(posedge g[0]) g[1] <= ~g[1];\nalways_ff @(posedge g[1]) g[2] <= ~g[2];\n"
            "always_ff @(posedge ca) z <= g[2];",
            {("g", "g[1]", "ca")},
        ),
        # Two bits that are clocks, driven by cells: one read in logic on a port.
        (
            "logic [2:0] g; ff a(.ck(cb), .d(d), .q(g[1])); ff b(.ck(cb), .d(d), .q(g[2]));\n"
            "always_ff @(posedge g[1]) z <= d; always_ff @(posedge g[2]) z <= d;\n"
            "ff c(.ck(g[1]), .d(g[1] & d), .q(y));",
            {("d", "cb", "g[1]")},
        ),
        # A bit that is a clock behind a port only is data elsewhere, also from a cell.
        (
            "logic [1:0] g; ff a(.ck(ca), .d(d), .q(g[0])); always_ff @(posedge ca) g[1] <= d;\n"
            "ff b(.ck(g[0]), .d(g[1]), .q(y)); always_ff @(posedge ca) z <= g[0];",
            {("d", "ca", "g[0]")},
        ),
        # The bit is assigned: the register behind it writes no other bit.
        (
            "logic [1:0] g; logic s; always_ff @(posedge cb) s <= d; assign g[0] = s;\n"
            "always_ff @(posedge ca) g[1] <= ~g[1]; always_ff @(posedge g[0]) z <= d;",
            set(),
        ),
        # A vector of one bit is a clock as a whole.
        (
            "logic [0:0] g; always_ff @(posedge ca) g <= d; always_ff @(posedge g[0]) z <= g;",
            set(),
        ),
        # Cells drive the bits.
        (
            "logic [2:0] g; ff a(.ck(ca), .d(d), .q(g[1])); ff b(.ck(ca), .d(d), .q(g[2]));\n"
            "always_ff @(posedge g[1]) z <= g[2];",
            _G2,
        ),
        (
            "logic [2:0] g; ff a(.ck(ca), .d(d), .q(g[1])); ff b(.ck(cb), .d(d), .q(g[2]));\n"
            "always_ff @(posedge g[1]) z <= g[1];",
            set(),
        ),
    ],
)
def test_the_bits_of_one_register(tmp_path: Path, body: str, rows: Rows) -> None:
    assert _rows(_build(tmp_path, _design(body, _FF))) == rows


@pytest.mark.parametrize(
    ("ports", "body", "rows"),
    [
        ("input logic [2:0] v", "always_ff @(posedge v[1]) q <= v[2];", {("v", "ca", "v[1]")}),
        ("input logic [0:2] v", "always_ff @(posedge v[1]) q <= v[0];", {("v", "ca", "v[1]")}),
        ("input logic [2:0] v", "always_ff @(posedge v[1]) q <= v[1];", set()),
        (
            "input logic [2:0] v",
            "always_ff @(posedge v[1]) q <= v[2]; logic r; always_ff @(posedge v[0]) r <= v[2];",
            {("v", "ca", "v[0]"), ("v", "ca", "v[1]")},
        ),
    ],
)
def test_the_register_is_connected_to_the_module_that_reads_it(
    tmp_path: Path, ports: str, body: str, rows: Rows
) -> None:
    """The bit that is a clock is followed through the port on its own (#661), and
    with it the connection of the other bits was gone."""
    sub = f"module sub({ports}, output logic q);\n{body}\nendmodule\n"
    text = _design(f"{_G}sub u(.v(g), .q(z));", sub)
    assert _rows(_build(tmp_path, text)) == rows


@pytest.mark.parametrize("target", ["{g[1]}", "k"])
@pytest.mark.parametrize(
    ("command", "listed"),
    [
        ("create_clock -name N -period 9 [get_nets {}]", True),
        # The documented rule: one clock with its source only when nothing is divided.
        ("create_generated_clock -name N -source [get_ports ca] -divide_by 1 [get_nets {}]", False),
        ("create_generated_clock -name N -source [get_ports ca] -divide_by 2 [get_nets {}]", True),
    ],
)
def test_a_declared_clock_is_read_as_for_a_register_of_its_own(
    tmp_path: Path, target: str, command: str, listed: bool
) -> None:
    clock = "g[1]" if target != "k" else "k"
    own = "logic k; always_ff @(posedge ca) k <= d;\n"
    text = _design(f"{_G}{own}always_ff @(posedge {clock}) z <= g[2];")
    sdc = "create_clock -name A -period 5 [get_ports ca]\n" + command.replace("{}", target) + "\n"
    payload = _build(tmp_path, text, sdc)
    assert len(payload["cdc_suspects"]) == int(listed)


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(tmp_path, (fixtures_dir / _FIXTURE / "top.sv").read_text())
    assert _rows(payload) == {("g", "ca", "ck"), ("v", "ca", "v[1]"), ("d", "ca", "ck")}


@pytest.mark.parametrize(
    ("read", "listed"), [("g(2)", True), ("g(1)", False), ("g(2 downto 2)(2)", True)]
)
def test_vhdl(tmp_path: Path, fixtures_dir: Path, read: str, listed: bool) -> None:
    """A VHDL process reads its clock, too: only its parts tell the two apart."""
    text = (fixtures_dir / _FIXTURE / "top.vhd").read_text()
    assert text.count("z <= g(2)") == 1
    payload = _build(tmp_path, text.replace("z <= g(2)", f"z <= {read}"), name="top.vhd")
    assert _rows(payload) == (_G2 if listed else set())


@pytest.mark.parametrize(
    ("constraint", "left"),
    [
        ("set_false_path -from [get_pins {g_reg[0]/Q}]", 1),
        ("set_false_path -from [get_cells {g_reg[2]}]", 1),
        ("set_false_path -through [get_nets {g[2]}]", 1),
        ("set_false_path -from [get_pins {g_reg[0]/Q g_reg[2]/Q}]", 0),
        ("set_false_path -from [get_pins {g_reg[*]/Q}]", 0),
        ("set_false_path -from [get_pins {g_reg[2]/Q}] -to [get_cells y_reg]", 1),
        ("set_false_path -from [get_pins {g_reg[2]/Q}] -to [get_cells z_reg]", 2),
        # The clock bit is on no crossing, and is no way of one.
        ("set_false_path -from [get_pins {g_reg[1]/Q}]", 2),
        ("set_case_analysis 0 [get_nets {g[1]}]", 2),
        ("set_case_analysis 0 [get_nets {g[2]}]", 2),
    ],
)
@pytest.mark.parametrize("apart", [False, True], ids=["bits", "nets"])
def test_a_constraint_on_one_bit(tmp_path: Path, constraint: str, left: int, apart: bool) -> None:
    """Beside a clock bit as in a register of its own (#692, #693)."""
    body = _G + "always_ff @(posedge g[1]) z <= g[0]; always_ff @(posedge g[1]) y <= g[2];"
    if apart:
        body = (
            "logic g0, g1, g2; always_ff @(posedge ca) begin g0 <= d; g1 <= e[0]; g2 <= e[1]; end\n"
            "always_ff @(posedge g1) z <= g0; always_ff @(posedge g1) y <= g2;"
        )
        for bit in "012":
            constraint = constraint.replace(f"g_reg[{bit}]", f"g{bit}_reg")
            constraint = constraint.replace(f"g[{bit}]", f"g{bit}")
        constraint = constraint.replace("g_reg[*]/Q", "g0_reg/Q g1_reg/Q g2_reg/Q")
    sdc = f"create_clock -name a -period 5 [get_ports ca]\n{constraint}\n"
    assert _build(tmp_path, _design(body), sdc)["cdc_suspect_count"] == left
