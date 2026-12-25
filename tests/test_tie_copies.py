"""A ``set_case_analysis`` value behind plain copies and inversions (#428).

``assign sel = ~scan;`` with ``scan`` tied to 0 is a select tied to 1, as is what
an ``always_comb``, a ``buf`` / ``not`` gate or a cell of one hands on. Any other
logic, a vector and a net with a second driver are not. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.cli.query import _cdc_static_note
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_OPTIONS = BuildOptions(top=["top"])
_CLOCKS = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""
#: `sel` picks the register of clock a when it is 1.
_LEAF = """primitive udp_inv (o, i); output o; input i; table 0 : 1; 1 : 0; endtable endprimitive
module inv(input logic i, output logic o); assign o = ~i; endmodule
module buffer(input logic i, output logic o); assign o = i; endmodule
module nibble(input logic [3:0] i, output logic o); assign o = i; endmodule
module leaf(input logic ca, cb, d, e, f, output logic q);
  typedef logic [3:0] nib_t;
  logic a_q, y, t, sel;
  logic [3:0] v;
  %s
  assign y = sel ? a_q : f;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= y;
endmodule
module top(input logic ca, cb, d, e, f, output logic q);
  leaf u (.*);
endmodule
"""


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _tied(root: Path, body: str, sdc: str) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "top.sv").write_text(_LEAF % body)
    (root / "top.sdc").write_text(_CLOCKS + sdc + "\n")
    run_build(root, options=_OPTIONS)
    return _payload(root)


def _fixture(root: Path, fixtures_dir: Path, sdc: str) -> dict[str, Any]:
    shutil.copytree(fixtures_dir / "tie_copies", root)
    (root / "ties.sdc").write_text(_CLOCKS + sdc + "\n")
    run_build(root, options=_OPTIONS)
    return _payload(root)


def _nets(payload: dict[str, Any]) -> list[str]:
    return sorted(e["signal_name"] for e in payload["cdc_suspects"])


_CARRIED = [
    ("assign sel = e;", 0),
    ("assign sel = ~e;", 1),
    ("assign sel = !(~(e));", 0),
    ("wire t2 = ~e; assign sel = t2;", 1),
    ("assign t = e; assign sel = ~t;", 1),
    ("always_comb sel = e;", 0),
    ("always_comb begin t = ~e; sel = ~t; end", 0),
    ("always @(*) sel <= ~e;", 1),
    ("always_comb {sel} = e;", 0),
    ("buf g (sel, e);", 0),
    ("not g (sel, e);", 1),
    ("not g (t, sel, e);", 1),
    ("udp_inv g (sel, e);", 1),
    ("buffer g (.i(e), .o(sel));", 0),
    ("inv g (.i(e), .o(t)); inv h (.i(t), .o(sel));", 0),
    ("for (genvar k = 0; k < 1; k++) assign sel = ~e;", 1),
    ("logic [0:0] one; assign one = e; assign sel = one;", 0),
]
_NOT_CARRIED = [
    "assign sel = e & d;",
    "assign sel = e ? 1'b1 : 1'b0;",
    "assign sel = {e};",
    "assign sel = e; assign sel = d;",
    "assign sel = e; buffer g (.i(d), .o(sel));",
    "assign v = e; assign sel = v;",
    "assign v[0] = e; assign sel = v[0];",
    "nib_t n; assign n = e; assign sel = n;",
    "int n; assign n = ~e; assign sel = n;",
    "logic n [2]; assign n[0] = e; assign sel = n[0];",
    "nibble g (.i(e), .o(sel));",
    "buffer g (.i(e), .o(v)); assign sel = v;",
    "bufif1 g (sel, e, d);",
    "if (1) begin assign sel = e; end",
    "always_comb if (d) sel = e; else sel = 1'b1;",
    "always_comb begin sel = e; sel = sel | d; end",
    "always_comb begin sel = e; sel ^= d; end",
    "always_latch if (d) sel = e;",
    "always_ff @(posedge ca) sel <= e;",
    "initial sel = e;",
    "assign sel = ~~e;",
    "not g (sel, ~e);",
    "udp_inv g (sel, ~e);",
    "buffer g (.i(~e), .o(sel));",
    "`ifdef GATED\n assign sel = d;\n`else\n assign sel = e;\n`endif",
]


@pytest.mark.parametrize("net", ["get_ports e", "get_nets u/e", "get_pins u/e"])
@pytest.mark.parametrize(("body", "hidden_at"), _CARRIED)
def test_a_copy_or_inversion_carries_the_value(
    body: str, hidden_at: int, net: str, tmp_path: Path
) -> None:
    for value in (0, 1):
        payload = _tied(tmp_path / str(value), body, f"set_case_analysis {value} [{net}]")
        hidden = int(value == hidden_at)
        assert payload["cdc_suspect_count"] == 1 - hidden
        assert payload.get("static_suppressed_count", 0) == hidden
        assert payload["static_derived"]


@pytest.mark.parametrize("body", _NOT_CARRIED)
def test_other_logic_does_not(body: str, tmp_path: Path) -> None:
    for value in (0, 1):
        payload = _tied(tmp_path / str(value), body, f"set_case_analysis {value} [get_ports e]")
        assert payload["cdc_suspect_count"] == 1
        assert "static_suppressed_count" not in payload


@pytest.mark.parametrize(
    ("body", "carried"),
    [
        ("buffer g (.i(e), .o(sel));", True),
        ("buffer g (.i(e), .o(sel)); nosource n (.i(sel & d));", True),
        ("buffer g (.i(e), .o(sel)); nosource n (.i(v[sel]));", True),
        ("buffer g (.i(e), .o(sel)); nosource n (.i());", True),
        ("if (P) begin buffer g (.i(e), .o(sel)); end else begin nosource g (.o(sel)); end", False),
        ("assign sel = e; nosource n (.o(sel));", False),
        ("assign sel = e; nosource n [1:0] (.o(sel));", False),
        ("assign sel = e; nosource n (sel);", False),
        ("assign sel = e; nosource n (.sel);", False),
        ("assign sel = e; nosource n (.*);", False),
        ("assign sel = e; nosource n (.o({t, sel}));", False),
        ("buffer g (.i(e), .o(sel)); empty n (.i(d), .o(sel));", False),
        ("buffer g (.i(e), .o(sel)); pad n (.io(sel));", False),
        ("buffer g (.i(e), .o(sel)); around n (.o(sel));", False),
        ("around n (.o(t)); buffer g (.i(e), .o(sel));", True),
    ],
)
def test_a_net_that_may_have_a_driver_without_source(
    body: str, carried: bool, tmp_path: Path
) -> None:
    body = f"parameter P = 1; {body}"
    more = """
module empty(input logic i, output logic o); endmodule
module pad(inout wire io); endmodule
module around(output logic o); logic sel; nosource n (.o(o), .p(sel)); endmodule
"""
    left = 0
    for value in (0, 1):
        root = tmp_path / str(value)
        root.mkdir()
        (root / "more.sv").write_text(more)
        left += _tied(root, body, f"set_case_analysis {value} [get_ports e]")["cdc_suspect_count"]
    assert left == (1 if carried else 2)


@pytest.mark.parametrize("name", ["get_nets {u/v}", "get_nets {u/v[3]}", "get_pins u/v_reg_3_/Q"])
@pytest.mark.parametrize(
    "body",
    [
        "logic [3:0] w; assign w = v; assign sel = w; assign t = ~v;",
        "assign sel = v;",
        "assign sel = v[3];",
        "assign sel = ~v[0];",
        "nibble g (.i(v), .o(sel));",
        "nibble g (.i(~v), .o(sel));",
        "buffer g (.i(v), .o(sel));",
        "buffer g (.i(v[3]), .o(sel));",
        "not g (sel, v[0]);",
    ],
)
def test_a_tie_on_a_vector_does_not_travel(body: str, name: str, tmp_path: Path) -> None:
    """One bit of it says nothing of a copy, and the analysis has one node for all."""
    for value in (0, 1):
        payload = _tied(
            tmp_path / str(value),
            f"always_ff @(posedge cb) v <= {{4{{d}}}}; {body}",
            f"set_case_analysis {value} [{name}]",
        )
        assert payload["cdc_suspect_count"] == 1
        assert payload["static_nets"] == ["leaf.v"]
        assert "static_derived" not in payload


def test_a_tie_of_the_user_wins(tmp_path: Path) -> None:
    sdc = "set_case_analysis 0 [get_ports e]\nset_case_analysis 1 [get_nets u/sel]"
    payload = _tied(tmp_path / "r", "assign sel = e;", sdc)
    assert payload["cdc_suspect_count"] == 1
    assert "static_derived" not in payload


def test_two_values_carry_none(tmp_path: Path) -> None:
    sdc = "set_case_analysis 0 [get_ports e]\nset_case_analysis 1 [get_ports e]"
    payload = _tied(tmp_path / "r", "assign sel = e;", sdc)
    assert payload["cdc_suspect_count"] == 1
    assert "static_derived" not in payload


def test_the_counts_add_up_and_only_the_selects_with_the_value_count(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    free = _fixture(tmp_path / "free", fixtures_dir, "")
    tied = _fixture(tmp_path / "tied", fixtures_dir, "set_case_analysis 0 [get_ports scan]")
    assert free["cdc_suspect_count"] == 11
    assert tied["cdc_suspect_count"] + tied["static_suppressed_count"] == 11
    # `lane` is on `twice` and on `vec[1]`: the value stays in front of its port.
    assert _nets(tied) == ["y", "y6", "y7", "y8"]
    assert tied["static_nets"] == ["top.scan"]
    assert tied["static_derived_count"] == 6
    assert tied["static_derived"] == [
        "top.comb",
        "top.copy",
        "top.gate",
        "top.inverted",
        "top.twice",
    ]
    # The reset of a scan multiplexer (#225).
    assert free["rdc_count"] == 1
    assert "rdc_count" not in tied
    assert tied["rdc_static_suppressed_count"] == 1
    assert (
        "by plain copies and inversions of them, top.comb, top.copy, top.gate, "
        "top.inverted, top.twice, +1 more)"
    ) in _cdc_static_note(tied)


def test_a_cell_on_another_net_keeps_its_crossing(tmp_path: Path) -> None:
    """`inv` and `lane` are on the tied net and on `g`: that one is not tied."""
    root = tmp_path / "r"
    root.mkdir()
    (root / "top.sv").write_text(
        """module inv(input logic i, output logic o); assign o = ~i; endmodule
module lane(input logic ca, cb, d, f, s, output logic q);
  logic a_q, y, n;
  assign n = ~s;
  assign y = n ? a_q : f;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= y;
endmodule
module top(input logic ca, cb, d, f, e, g, output logic q1, q2, q3, q4);
  logic s1, s2, a_q, y1, y2;
  inv u1 (.i(e), .o(s1));
  inv u2 (.i(g), .o(s2));
  always_ff @(posedge ca) a_q <= d;
  assign y1 = s1 ? a_q : f;
  assign y2 = s2 ? a_q : f;
  always_ff @(posedge cb) begin q1 <= y1; q2 <= y2; end
  lane l1 (.ca, .cb, .d, .f, .s(e), .q(q3));
  lane l2 (.ca, .cb, .d, .f, .s(g), .q(q4));
endmodule
"""
    )
    (root / "top.sdc").write_text(_CLOCKS + "set_case_analysis 1 [get_ports e]\n")
    run_build(root, options=_OPTIONS)
    payload = _payload(root)
    listed = [(e["signal_name"], e.get("instances")) for e in payload["cdc_suspects"]]
    assert listed == [("y", ["top.l2"]), ("y2", [])]
    assert payload["static_derived"] == ["top.l1.n", "top.u1.o"]


def test_update_equals_build_when_a_buffer_becomes_a_gate(tmp_path: Path) -> None:
    root = tmp_path / "r"
    before = _tied(root, "assign sel = e;", "set_case_analysis 0 [get_ports e]")
    assert before["cdc_suspect_count"] == 0
    (root / "top.sv").write_text(_LEAF % "assign sel = e | d;")
    run_update(root, options=_OPTIONS)
    updated = _payload(root)
    assert updated["cdc_suspect_count"] == 1
    assert "static_derived" not in updated
    run_build(root, options=_OPTIONS)
    assert _payload(root) == updated
    (root / "top.sv").write_text(_LEAF % "assign sel = e;")
    run_update(root, options=_OPTIONS)
    assert _payload(root) == before


def test_the_moves_a_process_records() -> None:
    text = """module m(input logic a, b, output logic x, y, z, w);
  assign x = ~a;
  always_comb begin y = a; z = !b; end
  assign w = a;
  if (1) assign z = ~a;
endmodule
"""
    ir = SystemVerilogParser().parse(Path("m.sv"), text)
    moves = {n.name: n.attrs.get("moves") for n in ir.nodes if n.kind is NodeKind.PROCESS}
    assert moves == {
        "assign@2": [["x", "a", True]],
        "always@3": [["y", "a", False], ["z", "b", True]],
        "assign@4": None,  # in `net_aliases`
        "assign@5": None,
    }
