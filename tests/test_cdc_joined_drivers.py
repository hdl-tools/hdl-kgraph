"""#723: a register of one instance is no driver of a net of another.

Instances on one clock share the nets at the ports of their module, so a register
could stand as the launching one of a crossing that it does not reach in any instance:
a wrong driver, or a crossing that is none. The modules on the way are now analysed
per instance.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, shared_cells, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "joined_instance_drivers"


def _build(tmp_path: Path, text: str) -> dict[str, Any]:
    """The payload of *text*, on which both builders agree."""
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "t.sv").write_text(text)
    run_build(tmp_path)
    store = SqliteStore(default_db_path(tmp_path))
    graph, _files, _meta = store.load()
    payload: dict[str, Any] = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _rows(payload: dict[str, Any], text: str) -> set[tuple[str, str, str]]:
    """The module of the driver, what it drives, and the module and net of the reader."""
    lines = text.splitlines()

    def named(proc: str) -> str:
        unit, line = proc.split("process:")[1].split(".always@")
        return f"{unit}.{lines[int(line) - 1].split(') ', 1)[1].split(' ')[0]}"

    return {
        (named(s["driver_id"]), named(s["reader_id"]), s["signal_name"])
        for s in payload["cdc_suspects"]
    }


def _text(fixtures_dir: Path, name: str) -> str:
    return (fixtures_dir / _DIR / name).read_text()


def test_no_extra_row(tmp_path: Path, fixtures_dir: Path) -> None:
    text = _text(fixtures_dir, "extra.sv")
    payload = _build(tmp_path, text)
    assert _rows(payload, text) == {("m2.ra", "m3.q1", "n1")}
    assert payload["cdc_suspects"][0]["instances"] == ["top.u1"]


_BOTH = {
    ("m3.rb", "top.s", "rb"),
    ("m2.rb", "m3.q", "rb"),
    ("m3.rb", "m3.q", "rb"),
}


def test_the_driver_of_a_hierarchical_name(tmp_path: Path, fixtures_dir: Path) -> None:
    text = _text(fixtures_dir, "names.sv")
    assert _rows(_build(tmp_path, text), text) == _BOTH


def test_the_same_without_the_second_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    text = _text(fixtures_dir, "names.sv").replace("  m2 u2 (.c(cb), .d(d));\n", "")
    assert _rows(_build(tmp_path, text), text) == _BOTH


_PASS = """module pass (input logic i, output logic o);
  assign o = i;
endmodule
"""


@pytest.mark.parametrize("wrap", [False, True], ids=["direct", "nested"])
def test_a_buffer_in_two_places(tmp_path: Path, wrap: bool) -> None:
    """What goes into one buffer does not come out of the other."""
    cell = "pass"
    text = _PASS
    if wrap:
        text += (
            "module outer (input logic i, output logic o);\n  pass p (.i(i), .o(o));\nendmodule\n"
        )
        cell = "outer"
    text += f"""module top (input logic ca, cb, d, output logic x, y);
  logic a_q, b_q, wa, wb;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= d;
  {cell} u1 (.i(a_q), .o(wa));
  {cell} u2 (.i(b_q), .o(wb));
  always_ff @(posedge ca) x <= wa;
  always_ff @(posedge ca) y <= wb;
endmodule
"""
    assert {row[:2] for row in _rows(_build(tmp_path, text), text)} == {("top.b_q", "top.y")}


_INPUT = """module cell2 (input logic c, d, output logic q);
  logic i;
  assign q = i;
  always_ff @(posedge c) i <= d;
endmodule
module top (input logic ca, cb, d, output logic x);
  logic w0, w1;
  cell2 u0 (.c(ca), .d(d), .q(w0));
  cell2 u1 (.c(ca), .d(w0), .q(w1));
  always_ff @(posedge cb) x <= d;
endmodule
"""


def test_an_input_beside_a_register(tmp_path: Path) -> None:
    """`d` of the design is no output of `u0`, though both go into the port `d`."""
    assert _rows(_build(tmp_path, _INPUT), _INPUT) == set()
    # The register read in place is one.
    text = _INPUT.replace("x <= d", "x <= w0")
    assert {row[:2] for row in _rows(_build(tmp_path / "w", text), text)} == {("cell2.i", "top.x")}


_UNSAFE = """module dst (input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule
module top (input logic ca, cb, d, output logic x, y);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) b_q <= d;
  dst u1 (.c(cb), .d(a_q), .q(x));
  dst u2 (.c(cb), .d(b_q), .q(y));
endmodule
"""


def test_right_drivers_tell_no_instances_apart(tmp_path: Path) -> None:
    """Either register reaches `dst.q` in some instance: one entry, as before."""
    payload = _build(tmp_path, _UNSAFE)
    assert payload["cdc_suspect_count"] == 1
    assert payload["instance_contexts"] == []
    # `b_q` read in place as well is no reason for a row from `a_q`.
    text = _UNSAFE.replace("  dst u1", "  logic z;\n  always_ff @(posedge cb) z <= b_q;\n  dst u1")
    rows = {row[:2] for row in _rows(_build(tmp_path / "z", text), text)}
    assert ("top.b_q", "top.z") in rows and ("top.a_q", "top.z") not in rows


_IDLE = """module buff (input logic d, output logic q);
  assign q = d;
endmodule
module top (input logic ca, cb, d, e, output logic x, q);
  logic a, w;
  always_ff @(posedge ca) a <= d;
%s
  buff s (.d(a), .q(q));
  buff t (.d(w), .q());
  always_ff @(posedge cb) x <= a;
endmodule
"""


@pytest.mark.parametrize(
    ("drive", "apart"),
    [
        ("", []),
        ("  assign w = 1'b0;", []),
        ("  assign w = e;", []),
        ("  logic v; assign v = e & d; assign w = ~v;", []),
        ("  always_ff @(posedge cb) w <= d;", []),  # on the reader's clock
        ("  assign w = a & e;", []),  # the right register once more
        ("  always_ff @(posedge ca) w <= d;", ["buff"]),
        ("  logic v; always_ff @(posedge ca) v <= d; assign w = v & e;", ["buff"]),
    ],
    ids=["open", "tied", "input", "logic", "reader", "same", "register", "behind logic"],
)
def test_only_a_register_that_can_launch_tells_apart(
    tmp_path: Path, drive: str, apart: list[str]
) -> None:
    """No module is analysed per instance for a net that brings no crossing."""
    text = _IDLE % drive
    payload = _build(tmp_path, text)
    assert _rows(payload, text) == {("top.a", "top.x", payload["cdc_suspects"][0]["signal_name"])}
    assert [c["module"] for c in payload["instance_contexts"]] == apart


def test_more_ways_than_are_looked_at(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The instances are told apart all the same."""
    monkeypatch.setattr(shared_cells, "MAX_WAYS", 1)
    text = _text(fixtures_dir, "extra.sv")
    assert _rows(_build(tmp_path, text), text) == {("m2.ra", "m3.q1", "n1")}


@pytest.mark.parametrize("name", ["extra.sv", "names.sv"])
def test_too_many_instances_lose_no_crossing(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    text = _text(fixtures_dir, name)
    right = {row[1] for row in _rows(_build(tmp_path / "all", text), text)}
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 0)
    assert {row[1] for row in _rows(_build(tmp_path / "none", text), text)} >= right
