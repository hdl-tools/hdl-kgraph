"""Two flops per bit written in place in a generate loop are two flops (#749).

The index of such a stage is the genvar, one constant per iteration, but it was read
as a run-time index, so the stage was logic.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_MANY, _LOGIC = "multi_bit_n_flop", "logic_in_chain"


def _verdicts(root: Path) -> dict[str, list[str]]:
    """Module -> the verdicts on its crossings. Both builders agree."""
    assert run_build(root).parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    found: dict[str, list[str]] = {}
    for entry in payload["cdc_suspects"]:
        module = entry["driver_id"].rpartition(":")[2].partition(".")[0]
        sync = entry["synchronizer"]
        found.setdefault(module, []).append(sync["kind"] if sync else entry["why"])
    return found


def test_the_forms_of_a_stage_in_a_loop(tmp_path: Path, fixtures_dir: Path) -> None:
    shutil.copy(fixtures_dir / "cdc_generate_stages" / "top.sv", tmp_path)
    assert _verdicts(tmp_path) == {
        "in_place": [_MANY],
        "loop_net": [_MANY],
        "run_time": [_LOGIC],
        "hidden": [_LOGIC],
        "fan_out": [_LOGIC],
        "one_flop": ["no_synchronizer"],
    }


@pytest.mark.parametrize(
    ("body", "verdict"),
    [
        # Lanes: a range that is the same on both sides.
        ("begin m[g*2+:2] <= w[g*2+:2]; o[g*2+:2] <= m[g*2+:2]; end", _MANY),
        ("begin m[g] <= w[g]; o[g] <= m[g] ^ m[0]; end", _LOGIC),
        ("begin m[g] <= w[g+s]; o[g] <= m[g]; end", _LOGIC),
        ("begin m[g] <= w[g]; o[g] <= m[s]; end", _LOGIC),
        # Not one part per iteration.
        ("begin m[g] <= w[g]; o[g] <= m[0]; end", _LOGIC),
        ("begin m[g] <= w[g]; o[g] <= m[g/2]; end", _LOGIC),
        # The argument hides the genvar.
        ("begin t(s); o[g] <= m[g]; end", _LOGIC),
    ],
)
def test_the_index_of_a_stage(tmp_path: Path, body: str, verdict: str) -> None:
    (tmp_path / "top.sv").write_text(
        "module top(input logic ca, cb, input logic [1:0] s, input logic [3:0] d,\n"
        "           output logic [3:0] o);\n"
        "  logic [3:0] w, m;\n"
        "  always_ff @(posedge ca) w <= d;\n"
        "  for (genvar g = 0; g < 2; g++) begin : l\n"
        "    task t(input logic [1:0] g); m[0] <= w[g]; endtask\n"
        f"    always_ff @(posedge cb) {body}\n"
        "  end\n"
        "endmodule\n"
    )
    assert _verdicts(tmp_path) == {"top": [verdict]}


def test_a_net_of_an_outer_loop_fans_out(tmp_path: Path) -> None:
    """``m`` is one flop for all iterations of the inner loop."""
    (tmp_path / "top.sv").write_text(
        "module top(input logic ca, cb, input logic [1:0] d, output logic [1:0][1:0] o);\n"
        "  logic [1:0] w;\n"
        "  always_ff @(posedge ca) w <= d;\n"
        "  for (genvar g = 0; g < 2; g++) begin : l\n"
        "    logic m;\n"
        "    always_ff @(posedge cb) m <= w[g];\n"
        "    for (genvar h = 0; h < 2; h++) begin : k\n"
        "      always_ff @(posedge cb) o[g][h] <= m;\n"
        "    end\n"
        "  end\n"
        "endmodule\n"
    )
    assert _verdicts(tmp_path) == {"top": [_LOGIC]}


def test_data_behind_a_synchronized_request(tmp_path: Path) -> None:
    (tmp_path / "top.sv").write_text(
        "module top(input logic ca, cb, r, input logic [3:0] d, output logic [3:0] o);\n"
        "  logic [3:0] w;\n"
        "  logic r_q, m, req_s;\n"
        "  always_ff @(posedge ca) begin w <= d; r_q <= r; end\n"
        "  always_ff @(posedge cb) begin m <= r_q; req_s <= m; end\n"
        "  for (genvar g = 0; g < 4; g++) begin : l\n"
        "    always_ff @(posedge cb) if (req_s) o[g] <= w[g];\n"
        "  end\n"
        "endmodule\n"
    )
    assert sorted(_verdicts(tmp_path)["top"]) == ["handshake", "n_flop"]
