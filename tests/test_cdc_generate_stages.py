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
_BEFORE = "logic_before_sync"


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
        "mirrored": [_MANY],
        "halved": [_LOGIC],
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


def _loop(body: str, head: str = "g < 4", before: str = "", top: str = "K = 1") -> str:
    return (
        f"module top #(parameter N = 4, parameter {top}) (input logic ca, cb, x,\n"
        "    input logic [1:0] i, input logic [3:0] d, output logic [3:0] o);\n"
        "  logic [3:0] w, m, t;\n"
        "  always_ff @(posedge ca) w <= d;\n"
        f"  {before}\n"
        f"  for (genvar g = 0; {head}; g++) begin : l\n    {body}\n  end\nendmodule\n"
    )


def _flops(source: str, first: str = "m[g]") -> str:
    return f"always_ff @(posedge cb) begin {first} <= {source}; o[g] <= {first}; end"


@pytest.mark.parametrize(
    ("body", "head", "verdict"),
    [
        (_flops("w[3-g]"), "g < 4", _MANY),
        (_flops("~w[3-g]"), "g < 4", _MANY),
        (_flops("w[N-1-g]"), "g < N", _MANY),
        (_flops("w[g+K]"), "g < N-K", _MANY),
        (_flops("w[2*g]"), "g < 2", _MANY),
        (_flops("w[g]", "m[g+1]"), "g < 3", _MANY),
        (
            "always_ff @(posedge cb) begin m[2*g+:2] <= w[2-2*g+:2]; o[2*g+:2] <= m[2*g+:2]; end",
            "g < 2",
            _MANY,
        ),
        ("logic f; " + _flops("w[3-g]", "f"), "g < 4", _MANY),
        (
            "logic [1:0] s; always_ff @(posedge cb) s <= {s[0], w[3-g]}; assign o[g] = s[1];",
            "g < 4",
            _MANY,
        ),
        ("assign t[g] = w[3-g]; " + _flops("t[g]"), "g < 4", _MANY),
        ("always_comb t[g] = ~w[3-g]; " + _flops("t[g]"), "g < 4", _MANY),
        ("wire n = w[3-g]; " + _flops("n"), "g < 4", _MANY),
        ("if (g < 3) begin : k " + _flops("w[g+1]") + " end", "g < 4", _MANY),
        (
            "always_ff @(posedge cb) begin int j; j = 3-g; m[g] <= w[j]; o[g] <= m[g]; end",
            "g < 4",
            _MANY,
        ),
        # Two iterations take one bit.
        (_flops("w[g/2]"), "g < 4", _LOGIC),
        (_flops("w[g%2]"), "g < 4", _LOGIC),
        (_flops("w[1'(g)]"), "g < 4", _LOGIC),
        (_flops("w[g*(K-1)]"), "g < 4", _LOGIC),
        ("assign t[g] = w[g/2]; " + _flops("t[g]"), "g < 4", _BEFORE),
        ("wire n = w[g/2]; " + _flops("n"), "g < 4", _BEFORE),
        (
            "logic [1:0] n; always_ff @(posedge cb) begin n <= w[g+:2]; o[g] <= n[0]; end",
            "g < 3",
            _LOGIC,
        ),
        (
            "logic [1:0] n; always_ff @(posedge cb) begin n <= {w[g], w[3-g]}; o[g] <= n[0]; end",
            "g < 4",
            _LOGIC,
        ),
        (_flops("x ? w[3-g] : w[g]"), "g < 4", _LOGIC),
        # A flop that another iteration loads.
        ("always_ff @(posedge cb) begin m[g] <= w[g]; o[g] <= m[3-g]; end", "g < 4", _LOGIC),
        # Past the range.
        (_flops("w[g+1]"), "g < 4", _LOGIC),
        (_flops("w[g-1]"), "g < 4", _LOGIC),
        # Not known: a net, a function, another step.
        (_flops("w[g^i]"), "g < 4", _LOGIC),
        (_flops("w[f(g)]"), "g < 4", _LOGIC),
        # Another ``K`` or ``g`` hides the one of the module or the loop.
        ("localparam K = 0; " + _flops("w[g*K]"), "g < 4", _LOGIC),
        (
            "always_ff @(posedge cb) begin : p localparam K = 0; m[g] <= w[g*K]; o[g] <= m[g]; end",
            "g < 4",
            _LOGIC,
        ),
        (
            "always_ff @(posedge cb) begin int K; K = int'(i); m[g] <= w[g*K]; o[g] <= m[g]; end",
            "g < 4",
            _LOGIC,
        ),
        (
            "always_comb begin logic v; v = w[g/2]; t[g] = v; end " + _flops("t[g]"),
            "g < 4",
            _BEFORE,
        ),
    ],
)
def test_the_bits_of_each_iteration(tmp_path: Path, body: str, head: str, verdict: str) -> None:
    """An index is a constant if no two iterations use the same bit (#773)."""
    function = "function automatic int f(int a); return a / 2; endfunction"
    (tmp_path / "top.sv").write_text(_loop(body, head, function))
    assert _verdicts(tmp_path) == {"top": [verdict]}


def test_a_nest_of_loops(tmp_path: Path) -> None:
    text = _loop("for (genvar h = 0; h < 2; h++) begin : k BODY end", "g < 2")
    for index, verdict in (("3-2*g-h", _MANY), ("3-g", _LOGIC), ("g+h", _LOGIC)):
        body = _flops(f"w[{index}]").replace("[g]", "[2*g+h]")
        (tmp_path / "top.sv").write_text(text.replace("BODY", body))
        assert _verdicts(tmp_path) == {"top": [verdict]}, index


def test_a_chain_from_one_iteration_to_the_next(tmp_path: Path) -> None:
    """The number of flops behind ``w`` depends on the iteration."""
    before = "always_ff @(posedge cb) m[0] <= w[0]; assign o = m;"
    body = "always_ff @(posedge cb) m[3-g] <= m[2-g];"
    (tmp_path / "top.sv").write_text(_loop(body, "g < 3", before))
    assert _verdicts(tmp_path) == {"top": [_LOGIC]}


@pytest.mark.parametrize(
    ("instances", "verdict"),
    [
        (("",), _MANY),
        (("#(.K(1))", "#(.K(1))"), _MANY),
        (("#(.K(0))",), _LOGIC),
        (("#(.K(1))", "#(.K(0))"), _LOGIC),
        (("#(.K(5))",), _LOGIC),
    ],
)
def test_a_parameter_of_the_instances(
    tmp_path: Path, instances: tuple[str, ...], verdict: str
) -> None:
    leaf = _loop(_flops("w[g*K]")).replace("module top", "module leaf")
    ports = ".ca, .cb, .x, .i, .d"
    (tmp_path / "leaf.sv").write_text(leaf)
    (tmp_path / "top.sv").write_text(
        "module top(input logic ca, cb, x, input logic [1:0] i, input logic [3:0] d,\n"
        "           output logic [3:0] o0, o1);\n"
        + "".join(f"  leaf {p} u{n}({ports}, .o(o{n}));\n" for n, p in enumerate(instances))
        + "endmodule\n"
    )
    assert _verdicts(tmp_path) == {"leaf": [verdict]}


def test_a_parameter_that_differs_per_branch(tmp_path: Path) -> None:
    before = "\n`ifdef A\n  localparam Q = 1;\n`else\n  localparam Q = 0;\n`endif"
    (tmp_path / "top.sv").write_text(_loop(_flops("w[g*Q]"), before=before))
    assert _verdicts(tmp_path) == {"top": [_LOGIC]}
