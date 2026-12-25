"""#639 beside the other rules of the clock summary: SDC waivers (#583, #584),
registers that are also resets (#641), single bits (#622) and two tops.

Each design is built without defines and as each of its compiles. What the first
lists must be what the compiles list together: nothing hidden, nothing waived that a
compile does not waive, and nothing that no compile has.
"""

from __future__ import annotations

import json
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.clocks import CdcIndex, join_compiles
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CELLS = """\
module cap (input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule
module rcap (input logic c, r, d, output logic q);
  always_ff @(posedge c or negedge r) if (!r) q <= 1'b0; else q <= d;
endmodule
"""
_TOP = """\
module {name} (input logic ca, cb, cc, e, i, output logic x_o, y_o, rst_q, output logic [3:0] q);
  logic [1:0] v;
  logic both;
  always_ff @(posedge ca) x_o <= i;
  always_ff @(posedge ca) y_o <= i;
  always_ff @(posedge ca) rst_q <= i;
  always_ff @(posedge ca) v <= {{v[0], i}};
  assign both = rst_q & e;
{body}
endmodule
"""


def _clock(port: str, one: str, other: str, define: str = "X") -> str:
    return f"\n`ifdef {define}\n .{port}({one}),\n`else\n .{port}({other}),\n`endif\n"


#: ``cap`` on ``cb`` with X and on ``ca``, the clock of its data, without.
_SWAPPED = f"cap u ({_clock('c', 'cb', 'ca')} .d(x_o), .q(q[0]));"
_FIXED = "cap w (.c(cb), .d(y_o), .q(q[1]));"


def _payload(root: Path, text: str, sdc: str, *defines: str) -> dict[str, Any]:
    """The clock summary; both builders agree on it."""
    root.mkdir(parents=True)
    (root / "top.sv").write_text(text)
    if sdc:
        (root / "top.sdc").write_text(sdc + "\n")
    report = run_build(root, options=BuildOptions(defines=dict.fromkeys(defines)))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return json.loads(json.dumps(payload))


def _listed(payload: dict[str, Any], key: str = "cdc_suspects") -> set[tuple[str, str, str]]:
    """The crossings, one for each instance."""
    return {
        (s["driver_id"].split("process:")[1], s["reader_id"].split("process:")[1], instance)
        for s in payload[key]
        for instance in s["instances"] or ["*"]
    }


def _launched(payload: dict[str, Any], text: str) -> set[str]:
    """The registers that launch the crossings."""
    lines = text.split("\n")
    places = {int(driver.split("@")[1]) for driver, *_ in _listed(payload)}
    return {lines[place - 1].split(") ")[1].split(" <=")[0] for place in places}


def _resets(payload: dict[str, Any]) -> set[str]:
    return {name for row in payload.get("rdc_crossings", []) for name in row["launchers"]}


def _compare(root: Path, text: str, sdc: str = "", defines: str = "X") -> dict[str, Any]:
    """The payload without defines, which has what the compiles have together."""
    without = _payload(root / "without", text, sdc)
    crossings: set[tuple[str, str, str]] = set()
    resets: set[str] = set()
    for count in range(len(defines) + 1):
        for taken in combinations(defines, count):
            real = _payload(root / ("with" + "".join(taken)), text, sdc, *(taken or ("NONE",)))
            assert "ifdef_compiles" not in real
            crossings |= _listed(real)
            resets |= _resets(real)
    # A real compile has no instance where all of them are alike; without defines it
    # is told apart if another compile does (#687).
    alike = {(driver, reader) for driver, reader, instance in crossings if instance == "*"}
    listed = {(d, r, "*" if (d, r) in alike else instance) for d, r, instance in _listed(without)}
    assert listed == crossings
    assert _resets(without) == resets
    return without


def _only_with(payload: dict[str, Any], key: str = "cdc_suspects") -> set[str | None]:
    return {s.get("only_with") for s in payload[key]}


@pytest.mark.parametrize(
    ("path", "listed"),
    [
        ("", {"x_o", "y_o"}),
        ("-to [get_ports x_o]", {"y_o"}),
        ("-to [get_ports y_o]", {"x_o"}),
        ("-from [get_cells x_o_reg]", {"y_o"}),
        ("-through [get_nets y_o]", {"x_o"}),
        ("-to [get_cells u]", {"y_o"}),
        ("-to [get_pins w/d]", {"x_o"}),
        ("-from [get_ports e] -to [get_ports x_o]", {"x_o", "y_o"}),
    ],
)
def test_a_false_path_waives_its_own_crossing(tmp_path: Path, path: str, listed: set[str]) -> None:
    text = _CELLS + _TOP.format(name="top", body=f"{_SWAPPED}\n{_FIXED}")
    payload = _compare(tmp_path, text, path and f"set_false_path {path}")
    assert _launched(payload, text) == listed
    if "x_o" not in listed:
        assert "X" in _only_with(payload, "cdc_suppressed")


@pytest.mark.parametrize(
    ("path", "listed"),
    [
        ("", {"x_o", "z_q"}),
        ("-from [get_cells x_o_reg]", {"z_q"}),
        ("-through [get_nets n1]", {"z_q"}),
        ("-through [get_nets n2]", {"x_o"}),
        ("-to [get_cells u1]", {"z_q"}),
        ("-to [get_pins u2/d]", {"x_o"}),
    ],
)
def test_two_tops_are_told_apart(tmp_path: Path, path: str, listed: set[str]) -> None:
    """``cap`` stands under both, on a clock per branch: another one in each."""
    one = f"logic n1;\nassign n1 = x_o;\ncap u1 ({_clock('c', 'cb', 'ca')} .d(n1), .q(q[0]));"
    two = f"logic n2;\nassign n2 = z_q;\ncap u2 ({_clock('c', 'cc', 'ca', 'Y')} .d(n2), .q(q[0]));"
    reg = "logic z_q;\nalways_ff @(posedge ca) z_q <= i;\n"
    text = _CELLS + _TOP.format(name="one", body=one)
    text += _TOP.format(name="two", body=reg + two).replace("x_o", "t_o")
    payload = _compare(tmp_path, text, path and f"set_false_path {path}", "XY")
    assert _launched(payload, text) == listed
    assert _only_with(payload) == {{"x_o": "X", "z_q": "Y"}[register] for register in listed}
    clocks = {s["reader_domain"] for s in payload["cdc_suspects"]}
    assert clocks == {{"x_o": "cb", "z_q": "cc"}[register] for register in listed}


@pytest.mark.parametrize("path", ["", "-from [get_cells y_o_reg]", "-from [get_cells rst_q_reg]"])
def test_a_register_that_is_also_a_reset(tmp_path: Path, path: str) -> None:
    """Its data crossing behind logic stays beside its reset crossing (#641)."""
    swap = _clock("c", "cb", "ca")
    body = f"rcap r ({swap} .r(rst_q), .d(e), .q(q[0]));\ncap u ({swap} .d(both), .q(q[1]));"
    text = _CELLS + _TOP.format(name="top", body=body)
    payload = _compare(tmp_path, text, path and f"set_false_path {path}")
    waived = "rst_q" in path
    assert _launched(payload, text) == (set() if waived else {"rst_q"})
    assert bool(_resets(payload)) == (not waived)


@pytest.mark.parametrize("path", ["", "-to [get_ports x_o]"])
@pytest.mark.parametrize("port", ["r", "d"])
def test_one_bit_of_a_register(tmp_path: Path, port: str, path: str) -> None:
    """A bit as the reset (#622) or as the data, on another clock with X."""
    nets = {"r": "e", "d": "e"} | {port: "v[1]"}
    swap = _clock("c", "cb", "ca")
    body = f"rcap u ({swap} .r({nets['r']}), .d({nets['d']}), .q(q[0]));\n{_FIXED}"
    text = _CELLS + _TOP.format(name="top", body=body)
    payload = _compare(tmp_path, text, path and f"set_false_path {path}")
    assert "v" in _launched(payload, text)
    assert bool(_resets(payload)) == (port == "r")


def test_one_bit_as_the_reset_of_a_branch(tmp_path: Path) -> None:
    """The reset itself is swapped: a bit with X, a net without."""
    body = f"rcap u (.c(cb), {_clock('r', 'v[1]', 'rst_q')} .d(e), .q(q[0]));"
    payload = _compare(tmp_path, _CELLS + _TOP.format(name="top", body=body))
    assert len(_resets(payload)) == 2
    assert {row.get("only_with") for row in payload["rdc_crossings"]} == {None, "X"}


def test_a_process_with_two_clocks_in_a_branch_only(tmp_path: Path) -> None:
    """Its crossings are missing, so the analysis is partial with X only."""
    cell = "module two (input logic c, k, d, output logic q);\n"
    cell += "  always @(posedge c or posedge k) q <= d;\nendmodule\n"
    body = f"two u ({_clock('k', 'cb', 'ca')} .c(ca), .d(e), .q(q[0]));"
    text = cell + _TOP.format(name="top", body=body)
    assert _payload(tmp_path / "other", text, "", "NONE")["cdc_analysis"] == "complete"
    real, payload = _payload(tmp_path / "x", text, "", "X"), _payload(tmp_path / "all", text, "")
    assert real["cdc_analysis"] == payload["cdc_analysis"] == "partial"
    assert payload["ambiguous_processes"] == real["ambiguous_processes"]


def test_the_notes_of_the_other_compiles_are_joined() -> None:
    def index(*rows: tuple[str, str]) -> CdcIndex:
        found = CdcIndex({}, {}, {}, {}, {})
        found.unmatched = [{"source": source, "name": name} for source, name in rows]
        return found

    default = index(("static", "s"), ("set_false_path", "p"), ("set_false_path", "r"))
    default.capped = [("n", "a", "p1", "b")]
    others = [
        index(("static", "t"), ("set_false_path", "p"), ("sdc_undecided_false_path", "w")),
        index(("set_false_path", "p"), ("set_false_path", "z"), ("sdc_port_waiver", "v")),
    ]
    others[0].capped = [("n", "c", "p1", "b"), ("m", "a", "p1", "b")]
    others[1].capped = [("m", "c", "p1", "b")]
    others[1].ambiguous_roots = {"p2": ["a", "b"]}
    join_compiles(default, others)
    assert [row["name"] for row in default.unmatched] == ["s", "p", "v", "w"]
    assert default.capped == [("n", "a", "p1", "b"), ("m", "a", "p1", "b")]
    assert default.ambiguous_roots == {"p2": ["a", "b"]}
