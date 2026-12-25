"""A synchronizer written in place in a generate loop (#749).

`m[g] <= w[g]; o[g] <= m[g];` read as `logic_in_chain`: the genvar in the select counted
as a run-time index, a mux. In each iteration it is a constant.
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
from hdl_kgraph.storage.summaries import clock_summary_sql, reset_summary_sql

_MANY, _ONE = "multi_bit_n_flop", "n_flop"
_LOGIC, _BEFORE, _NONE = "logic_in_chain", "logic_before_sync", "no_synchronizer"
_LOOP = "for (genvar g = 0; g < 4; g++) begin : l"
_TWO = "always_ff @(posedge cb) begin m[g] <= w[g]; o[g] <= m[g]; end"
_SYNC = (
    "module sync1(input logic c, d, output logic q); logic s;\n"
    "  always_ff @(posedge c) begin s <= d; q <= s; end\nendmodule\n"
)


def _payload(root: Path) -> dict[str, Any]:
    """The clock summary of the design in *root*. Both builders agree with the stored
    one."""
    assert run_build(root).parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph = store.load()[0]
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
        assert reset_summary_sql(conn) == summary.reset_summary(graph)
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _kinds(root: Path) -> list[str]:
    return sorted(
        (e["synchronizer"] or {"kind": e["why"]})["kind"] for e in _payload(root)["cdc_suspects"]
    )


def _of(root: Path, body: str, launch: str = "always_ff @(posedge ca) w <= d;") -> list[str]:
    (root / "top.sv").write_text(
        f"{_SYNC}module top(input logic ca, cb, rn, en, input logic [1:0] i,\n"
        "  input logic [3:0] d, x, output logic [3:0] o, y);\n"
        f"  logic [3:0] w, m, t;\n  {launch}\n  {body}\nendmodule\n"
    )
    return _kinds(root)


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    shutil.copy(fixtures_dir / "cdc_generate_loop_synchronizer" / "top.sv", tmp_path)
    assert _kinds(tmp_path) == [_MANY]


@pytest.mark.parametrize(
    "body",
    [
        f"{_LOOP} {_TWO} end",
        f"{_LOOP} logic m; always_ff @(posedge cb) begin m <= w[g]; o[g] <= m; end end",
        f"{_LOOP} always_ff @(posedge cb) m[g] <= w[g]; always_ff @(posedge cb) o[g] <= m[g]; end",
        f"{_LOOP} always_ff @(posedge cb) begin m[g] <= w[3-g]; o[g] <= m[g]; end end",
        f"{_LOOP} always_ff @(posedge cb or negedge rn) if (!rn) begin m[g] <= 0; o[g] <= 0; end"
        " else begin m[g] <= w[g]; o[g] <= m[g]; end end",
        f"{_LOOP} if (g < 2) begin : a {_TWO} end end",
        "for (genvar h = 0; h < 2; h++) begin : k for (genvar g = 0; g < 2; g++) begin : l\n"
        "  always_ff @(posedge cb) begin m[2*h+g] <= w[2*h+g]; o[2*h+g] <= m[2*h+g]; end\n"
        "end end",
        f"{_LOOP} assign t[g] = w[g]; sync1 u(cb, t[g], o[g]); end",
        f"{_LOOP} wire t = w[g]; sync1 u(cb, t, o[g]); end",
        f"{_LOOP} always_comb t[g] = w[g]; sync1 u(cb, t[g], o[g]); end",
        f"{_LOOP} logic [1:0] s; always_ff @(posedge cb) s <= {{s[0], w[g]}};\n"
        "  assign o[g] = s[1]; end",
        "always_ff @(posedge cb) m <= w; always_ff @(posedge cb) o <= t;\n"
        "for (genvar g = 0; g < 4; g++) assign t[g] = m[g];",
        # Right before, too.
        "always_ff @(posedge cb) begin m <= w; o <= m; end",
        f"{_LOOP} sync1 u(cb, w[g], o[g]); end",
    ],
)
def test_two_flops_per_bit(tmp_path: Path, body: str) -> None:
    assert _of(tmp_path, body) == [_MANY]


def test_the_bits_written_out(tmp_path: Path) -> None:
    text = "\n".join(_TWO.replace("[g]", f"[{n}]") for n in range(4))
    assert set(_of(tmp_path, text)) == {_MANY}


def test_the_launch_in_the_loop(tmp_path: Path) -> None:
    launch = f"{_LOOP}r always_ff @(posedge ca) w[g] <= d[g]; end"
    assert _of(tmp_path, f"{_LOOP} {_TWO} end", launch) == [_MANY]


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        ("always_ff @(posedge cb) if (en) begin m[g] <= w[g]; o[g] <= m[g]; end", _MANY),
        ("always_ff @(posedge cb) o[g] <= w[g];", _NONE),
    ],
)
def test_the_verdict_of_the_whole_vector(tmp_path: Path, body: str, kind: str) -> None:
    for at, text in enumerate((f"{_LOOP} {body} end", body.replace("[g]", ""))):
        root = tmp_path / str(at)
        root.mkdir()
        assert _of(root, text) == [kind]


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        (f"{_LOOP} always_ff @(posedge cb) begin m[g] <= w[i]; o[g] <= m[g]; end end", _LOGIC),
        (f"{_LOOP} always_ff @(posedge cb) begin m[g] <= w[i+g]; o[g] <= m[g]; end end", _LOGIC),
        (f"{_LOOP} always_ff @(posedge cb) begin m[g] <= w[g]; o[g] <= m[i]; end end", _LOGIC),
        (
            f"{_LOOP} always_ff @(posedge cb) begin m[g] <= w[g] & x[g]; o[g] <= m[g]; end end",
            _LOGIC,
        ),
        (
            f"{_LOOP} always_ff @(posedge cb) begin m[g] <= w[g]; o[g] <= m[g] ^ x[g]; end end",
            _LOGIC,
        ),
        (f"{_LOOP} assign t[g] = w[g] & x[g]; sync1 u(cb, t[g], o[g]); end", _BEFORE),
        (f"{_LOOP} assign t[g] = w[i]; sync1 u(cb, t[g], o[g]); end", _BEFORE),
        (f"{_LOOP} {_TWO} assign y[g] = m[g] & x[g]; end", _LOGIC),
        # How many stages it has depends on the iterations.
        (
            "always_ff @(posedge cb) m[0] <= w[0]; assign o = m;\n"
            "for (genvar g = 1; g < 4; g++) begin : l always_ff @(posedge cb) m[g] <= m[g-1]; end",
            _LOGIC,
        ),
        (
            f"{_LOOP} always_ff @(posedge cb) begin m[g] <= m[0]; m[g] <= w[g]; end\n"
            "  assign o[g] = m[g]; end",
            _LOGIC,
        ),
        (f"{_LOOP} wire t = w[i]; sync1 u(cb, t, o[g]); end", _BEFORE),
        # A net of the loop hides its variable.
        (f"{_LOOP} if (1) begin : k logic [1:0] g; assign g = i; {_TWO} end end", _LOGIC),
        # In the task, `g` is the net of the module.
        (
            "logic [1:0] g; assign g = i;\n"
            "task t1; m[g] <= w[g]; o[g] <= m[g]; endtask\n"
            "for (genvar g = 0; g < 4; g++) begin : l always_ff @(posedge cb) t1(); end",
            _LOGIC,
        ),
    ],
)
def test_what_stays_as_it_was(tmp_path: Path, body: str, kind: str) -> None:
    assert _of(tmp_path, body) == [kind]


def test_one_bit_per_iteration(tmp_path: Path) -> None:
    """Each iteration has a register of its own of one bit, as with a module."""
    body = (
        f"{_LOOP} logic a, b; always_ff @(posedge ca) a <= d[g];\n"
        "  always_ff @(posedge cb) begin b <= a; o[g] <= b; end end"
    )
    module = f"{_LOOP} logic a; always_ff @(posedge ca) a <= d[g];\n  sync1 u(cb, a, o[g]); end"
    assert _of(tmp_path, body, "") == [_ONE]
    assert _of(tmp_path, module, "") == [_ONE]
