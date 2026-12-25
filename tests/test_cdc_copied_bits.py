"""The verdict on a crossing behind a copy of a vector (#664).

``assign w = {v[1], v[0]};`` hands each bit on by itself. A reader of ``w[1]`` is no second
stage of a synchronizer that ends in ``v[0]``, and no enable from it either: the verdicts are
those of the same design with one ``assign`` per bit.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_COPIES = {
    "bits": "assign w[0] = v[0]; assign w[1] = v[1];",
    "whole": "assign w = v;",
    "inverted": "assign w = ~v;",
    "concat": "assign w = {v[1], v[0]};",
    "comb": "always_comb w = v;",
    "comb concat": "always_comb w = {v[1], v[0]};",
    "module": "copy u (.x(v), .y(w));",
    "port": "copy u (.x({v[1], v[0]}), .y({w[1], w[0]}));",
}
_COPY = (
    "module copy (input logic [1:0] x, output logic [1:0] y);\n"
    "  assign y = {x[1], x[0]};\nendmodule\n"
)


def _payload(root: Path) -> dict[str, Any]:
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert json.dumps(clock_summary_sql(conn)) == json.dumps(payload)
    return payload


def _verdicts(root: Path, text: str) -> dict[str, str]:
    """Signal -> the kind of its synchronizer, or why it has none."""
    (root / "top.sv").write_text(text)
    run_build(root)
    return {
        row["signal_name"]: row["synchronizer"]["kind"] if row["synchronizer"] else row["why"]
        for row in _payload(root)["cdc_suspects"]
    }


@pytest.mark.parametrize("copy", _COPIES)
@pytest.mark.parametrize(("bit", "verdict"), [(0, "n_flop"), (1, "no_synchronizer")])
def test_the_second_stage_takes_the_bit(tmp_path: Path, copy: str, bit: int, verdict: str) -> None:
    text = f"""{_COPY}module top (input logic ca, cb, d, output logic q);
  logic a;
  logic [1:0] v, w;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) v[0] <= a;
  always_ff @(posedge cb) v[1] <= d;
  {_COPIES[copy]}
  always_ff @(posedge cb) q <= w[{bit}];
endmodule
"""
    assert _verdicts(tmp_path, text) == {"a": verdict}


@pytest.mark.parametrize("copy", _COPIES)
@pytest.mark.parametrize("clock", ["ca", "cb"])
@pytest.mark.parametrize(("bit", "verdict"), [(0, "handshake"), (1, "no_synchronizer")])
def test_the_enable_is_the_synchronized_bit(
    tmp_path: Path, copy: str, clock: str, bit: int, verdict: str
) -> None:
    text = f"""{_COPY}module top (input logic ca, cb, d, input logic [7:0] i, output logic [7:0] q);
  logic a, m;
  logic [7:0] x;
  logic [1:0] v, w;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge ca) x <= i;
  always_ff @(posedge cb) m <= a;
  always_ff @(posedge cb) v[0] <= m;
  always_ff @(posedge {clock}) v[1] <= d;
  {_COPIES[copy]}
  always_ff @(posedge cb) if (w[{bit}]) q <= x;
endmodule
"""
    found = _verdicts(tmp_path, text)
    if copy == "inverted":
        verdict = "no_synchronizer"  # an inverted enable is no request
    assert (found["a"], found["x"]) == ("n_flop", verdict)


def test_the_enable_of_a_concatenation_of_two_nets(tmp_path: Path) -> None:
    """Of ``w``, only ``w[0]`` comes from the synchronizer."""
    for bit, verdict in ((0, "handshake"), (1, "no_synchronizer")):
        text = f"""module top (input logic ca, cb, d, e, output logic q);
  logic a, m, s, t, x;
  logic [1:0] w;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge ca) x <= d;
  always_ff @(posedge cb) begin m <= a; s <= m; end
  always_ff @(posedge cb) t <= e;
  assign w = {{t, s}};
  always_ff @(posedge cb) if (w[{bit}]) q <= x;
endmodule
"""
        assert _verdicts(tmp_path, text)["x"] == verdict


def test_update_gives_what_a_build_gives(tmp_path: Path) -> None:
    text = """module top (input logic ca, cb, d, e, output logic q);
  logic a, b;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) b <= e;
  logic [1:0] v;
  assign v = {a, b};
  always_ff @(posedge cb) q <= v[0];
endmodule
"""
    (tmp_path / "top.sv").write_text(text)
    run_build(tmp_path)
    for source, listed in (("{b, a}", {"ca"}), ("{a, b}", set()), ("{2{a & b}}", {"ca"})):
        (tmp_path / "top.sv").write_text(text.replace("{a, b}", source))
        run_update(tmp_path)
        updated = _payload(tmp_path)
        assert {row["driver_domain"] for row in updated["cdc_suspects"]} == listed
        run_build(tmp_path)
        assert _payload(tmp_path) == updated
