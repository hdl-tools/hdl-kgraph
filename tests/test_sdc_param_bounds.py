"""Loop and array bounds resolved from parameters, localparams, generics and
instantiation overrides; unknown bounds stay undecided instead of waiving a
phantom element (#370).

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_param_bounds"
_ALL = sorted(["async_", "gsync", "lsync", "msync", "psync", "usync"])


def _built(
    root: Path,
    fixtures_dir: Path,
    sdc: str,
    hdl: str = "params.sv",
    sdc_name: str = "clocks.sdc",
) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / hdl, root / hdl)
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "set_false_path" in w]


def _ends(entries: list[dict[str, Any]]) -> list[str]:
    out = []
    for e in entries:
        module = str(e["reader_id"]).split("::process:")[1].split(".")[0]
        out.append("@".join([module, *e.get("instances", ())]))
    return sorted(out)


def _listed(payload: dict[str, Any]) -> list[str]:
    return _ends([e for e in payload["cdc_suspects"] if not e.get("declared_safe")])


def _waived(payload: dict[str, Any]) -> list[str]:
    return _ends(list(payload.get("cdc_suppressed", ())))


def _no_net(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing"


def _undecided(lines: str = "3", count: int = 1) -> str:
    return (
        f"c.sdc: {count} set_false_path command(s) the graph cannot match to a crossing "
        f"(line {lines}): "
        "a -from or -to net is one of several nets its register process drives, a -through "
        "net or instance is on only some of the combinational paths into the crossing net, or "
        "an instance object stands for flops it cannot tell from those of other instances, so "
        "the crossings they may waive stay listed"
    )


@pytest.mark.parametrize(
    ("line", "waived", "listed_override", "said"),
    [
        # Reference: literal loop gen_blk (0..1).
        (
            "set_false_path -to [get_cells {gen_blk[1].u_sync}]\n",
            ["gsync@top.gen_blk[1].u_sync"],
            ["gsync@top.gen_blk[0].u_sync"],
            [],
        ),
        (
            "set_false_path -to [get_cells {gen_blk[5].u_sync}]\n",
            [],
            [],
            [_no_net("gen_blk[5].u_sync")],
        ),
        # #370: parameter-bounded loop gen_p (N = 2 -> 0..1).
        (
            "set_false_path -to [get_cells {gen_p[1].u_sync}]\n",
            ["psync@top.gen_p[1].u_sync"],
            ["psync@top.gen_p[0].u_sync"],
            [],
        ),
        (
            "set_false_path -to [get_cells {gen_p[5].u_sync}]\n",
            [],
            [],
            [_no_net("gen_p[5].u_sync")],
        ),
        # #370: localparam-bounded loop gen_l (L = 2 -> 0..1).
        (
            "set_false_path -to [get_cells {gen_l[1].u_sync}]\n",
            ["lsync@top.gen_l[1].u_sync"],
            ["lsync@top.gen_l[0].u_sync"],
            [],
        ),
        (
            "set_false_path -to [get_cells {gen_l[7].u_sync}]\n",
            [],
            [],
            [_no_net("gen_l[7].u_sync")],
        ),
        # #370: localparam-sized instance array u_pa [L-1:0] (0..1).
        (
            "set_false_path -to [get_cells {u_pa[1]}]\n",
            ["async_@top.u_pa[1]"],
            ["async_@top.u_pa[0]"],
            [],
        ),
        (
            "set_false_path -to [get_cells {u_pa[7]}]\n",
            [],
            [],
            [_no_net("u_pa[7]")],
        ),
        # #370: instantiation override mid #(.M(3)) -> gen_m (0..2).
        (
            "set_false_path -to [get_cells {u_mid/gen_m[2].u_sync}]\n",
            ["msync@mid.gen_m[2].u_sync"],
            ["msync@mid.gen_m[0].u_sync@mid.gen_m[1].u_sync"],
            [],
        ),
        (
            # Below the top level, so by -hierarchical (#521).
            "set_false_path -to [get_cells -hierarchical {gen_m[2].u_sync}]\n",
            ["msync@mid.gen_m[2].u_sync"],
            ["msync@mid.gen_m[0].u_sync@mid.gen_m[1].u_sync"],
            [],
        ),
        (
            "set_false_path -to [get_cells {u_mid/gen_m[3].u_sync}]\n",
            [],
            [],
            [_no_net("u_mid/gen_m[3].u_sync")],
        ),
        # #370: unknown bound U -> undecided, never waives a phantom copy.
        (
            "set_false_path -to [get_cells {gen_u[1].u_sync}]\n",
            [],
            [],
            [_undecided()],
        ),
        (
            "set_false_path -to [get_cells {gen_u[99].u_sync}]\n",
            [],
            [],
            [_undecided()],
        ),
    ],
    ids=[
        "literal-in-range",
        "literal-out-of-range",
        "param-in-range",
        "param-out-of-range",
        "localparam-in-range",
        "localparam-out-of-range",
        "param-array-in-range",
        "param-array-out-of-range",
        "override-in-range",
        "override-unprefixed-in-range",
        "override-out-of-range",
        "unknown-in-range-undecided",
        "unknown-large-undecided",
    ],
)
def test_param_bounds_sv(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    waived: list[str],
    listed_override: list[str],
    said: list[str],
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, line)
    assert _waived(payload) == sorted(waived)
    replaced = {e.split("@")[0] for e in [*waived, *listed_override]}
    expected_listed = sorted([*(m for m in _ALL if m not in replaced), *listed_override])
    assert _listed(payload) == expected_listed
    assert warnings == said


@pytest.mark.parametrize(
    ("line", "waived", "listed", "said"),
    [
        (
            "set_false_path -to [get_cells {gen_v[1]/u_sync}]\n",
            ["rtl@rtl.gen_v[1].u_sync"],
            ["rtl@rtl.gen_v[0].u_sync"],
            [],
        ),
        (
            "set_false_path -to [get_cells {gen_v[5]/u_sync}]\n",
            [],
            ["rtl"],
            [_no_net("gen_v[5]/u_sync")],
        ),
    ],
    ids=["vhdl-generic-in-range", "vhdl-generic-out-of-range"],
)
def test_param_bounds_vhdl(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, line, hdl="vparams.vhd")
    assert _waived(payload) == waived
    assert _listed(payload) == listed
    assert warnings == said


def test_positional_and_conflicting_overrides(tmp_path: Path) -> None:
    """Positional SV parameter override resolves concrete bounds; two
    instances overriding the same module to different values stay undecided
    when referenced without a parent path, and each resolves under its own
    parent path."""
    (tmp_path / "m.sv").write_text(
        "module s(input logic clk, input logic d, output logic q);\n"
        "  always_ff @(posedge clk) q <= d;\n"
        "endmodule\n"
        "module sub #(parameter int K = 1) (\n"
        "    input logic clk_b, input logic d, output logic [3:0] q);\n"
        "  for (genvar i = 0; i < K; i++) begin : g\n"
        "    s u_s(.clk(clk_b), .d(d), .q(q[i]));\n"
        "  end\n"
        "endmodule\n"
        "module top(input logic clk_a, input logic clk_b, input logic d,\n"
        "           output logic [3:0] q0, output logic [3:0] q1);\n"
        "  logic a_q;\n"
        "  always_ff @(posedge clk_a) a_q <= d;\n"
        "  sub #(2) u0(.clk_b(clk_b), .d(a_q), .q(q0));\n"
        "  sub #(3) u1(.clk_b(clk_b), .d(a_q), .q(q1));\n"
        "endmodule\n"
    )
    (tmp_path / "c.sdc").write_text(
        "create_clock -name ca -period 10 [get_ports clk_a]\n"
        "create_clock -name cb -period 12 [get_ports clk_b]\n"
        "set_false_path -to [get_cells -hierarchical {g[1].u_s}]\n"
        "set_false_path -to [get_cells {u0/g[2].u_s}]\n"
    )
    report = run_build(tmp_path, options=BuildOptions())
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    # g[1].u_s without u0/u1 sees conflicting K (2 vs 3) -> undecided;
    # u0/g[2].u_s sees K=2 -> out of range (matches no net).
    assert _waived(payload) == []
    warnings = [w for w in report.warnings if "set_false_path" in w]
    assert warnings == [_no_net("u0/g[2].u_s", 4), _undecided("3")]


def test_vhdl_generic_map_override(tmp_path: Path) -> None:
    """VHDL generic map override resolves loop bounds in the instantiated entity."""
    (tmp_path / "v.vhd").write_text(
        "library ieee; use ieee.std_logic_1164.all;\n"
        "entity vs is port (clk, d : in std_logic; q : out std_logic); end entity;\n"
        "architecture rtl of vs is begin\n"
        "  process(clk) begin if rising_edge(clk) then q <= d; end if; end process;\n"
        "end architecture;\n"
        "library ieee; use ieee.std_logic_1164.all;\n"
        "entity mid is\n"
        "  generic (N : integer := 1);\n"
        "  port (clk_b, d : in std_logic; q : out std_logic_vector(2 downto 0));\n"
        "end entity;\n"
        "architecture rtl of mid is begin\n"
        "  gen_v : for i in 0 to N - 1 generate\n"
        "    u_sync : entity work.vs port map (clk => clk_b, d => d, q => q(i));\n"
        "  end generate;\n"
        "end architecture;\n"
        "library ieee; use ieee.std_logic_1164.all;\n"
        "entity top is\n"
        "  port (clk_a, clk_b, d : in std_logic; q : out std_logic_vector(2 downto 0));\n"
        "end entity;\n"
        "architecture rtl of top is\n"
        "  signal a_q : std_logic;\n"
        "begin\n"
        "  process(clk_a) begin if rising_edge(clk_a) then a_q <= d; end if; end process;\n"
        "  u_mid : entity work.mid generic map (N => 3)\n"
        "    port map (clk_b => clk_b, d => a_q, q => q);\n"
        "end architecture;\n"
    )
    (tmp_path / "c.sdc").write_text(
        "create_clock -name ca -period 10 [get_ports clk_a]\n"
        "create_clock -name cb -period 12 [get_ports clk_b]\n"
        "set_false_path -to [get_cells {u_mid/gen_v[2]/u_sync}]\n"
        "set_false_path -to [get_cells {u_mid/gen_v[3]/u_sync}]\n"
    )
    report = run_build(tmp_path, options=BuildOptions())
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert _waived(payload) == ["rtl@rtl.gen_v[2].u_sync"]
    assert _listed(payload) == ["rtl@rtl.gen_v[0].u_sync@rtl.gen_v[1].u_sync"]
    warnings = [w for w in report.warnings if "set_false_path" in w]
    assert warnings == [_no_net("u_mid/gen_v[3]/u_sync", 4)]


def test_const_expr_evaluator() -> None:
    """Unit coverage for the constant expression evaluator (:mod:`const_expr`)."""
    from hdl_kgraph.graph.const_expr import (
        eval_const_int,
        eval_loop_range,
        parse_array_dims,
        split_array_dims,
    )

    env = {"N": 4, "M": 2}
    # Literals, based literals, identifiers, arithmetic, precedence, parentheses
    assert eval_const_int("42") == 42
    assert eval_const_int("1_000") == 1000
    assert eval_const_int("8'h1f") == 31
    assert eval_const_int("4'b1010") == 10
    assert eval_const_int("'d7") == 7
    assert eval_const_int("'o10") == 8
    assert eval_const_int("N + M * 3", env) == 10
    assert eval_const_int("(N + M) * 3 - 2", env) == 16
    assert eval_const_int("7 / 2") == 3
    assert eval_const_int("7 % 4") == 3
    assert eval_const_int("2 ** 3") == 8
    assert eval_const_int("1 << 3") == 8
    assert eval_const_int("16 >> 2") == 4
    # Unary, bitwise, comparisons, logical, ternary, $clog2
    assert eval_const_int("+5") == 5
    assert eval_const_int("-5") == -5
    assert eval_const_int("~0") == -1
    assert eval_const_int("!0") == 1
    assert eval_const_int("!3") == 0
    assert eval_const_int("(6 & 3) | (1 ^ 2)") == 3
    assert eval_const_int("2 < 3 && 3 <= 3 && 4 > 3 && 4 >= 4") == 1
    assert eval_const_int("2 == 2 && 2 != 3") == 1
    assert eval_const_int("0 || 1") == 1
    assert eval_const_int("N > 2 ? 10 : 20", env) == 10
    assert eval_const_int("N < 2 ? 10 : 20", env) == 20
    assert eval_const_int("$clog2(1)") == 0
    assert eval_const_int("$clog2(8)") == 3
    assert eval_const_int("$clog2(9)") == 4
    # VHDL case-insensitive keywords and operators
    assert eval_const_int("n mod 3", env, ci=True) == 1
    assert eval_const_int("n = 4 and m /= 3", env, ci=True) == 1
    assert eval_const_int("not (n = 5) or (m = 9)", env, ci=True) == 1
    # Error / unknown cases return None safely
    for bad in (
        "",
        "   ",
        "UNKNOWN + 1",
        "1 / 0",
        "1 % 0",
        "1 << 100",
        "1 << -1",
        "2 ** 100",
        "2 ** -1",
        "$clog2(-1)",
        "$clog2 4",
        "$clog2(4",
        "(1 + 2",
        "1 +",
        "1 ? 2",
        "1 ? 2 :",
        "1 @ 2",
        "1 2",
        "1 ||",
        "1 &&",
        "1 |",
        "1 ^",
        "1 &",
        "1 ==",
        "1 <",
        "1 <<",
        "1 *",
        "-",
        "2 **",
        "1 ? : 2",
    ):
        assert eval_const_int(bad, env) is None, f"expected None for {bad!r}"

    # eval_loop_range
    assert eval_loop_range(["0", "<", "N", "+"], env) == (0, 3)
    assert eval_loop_range(["0", "<=", "M", "+"], env) == (0, 2)
    assert eval_loop_range(["N", ">=", "1", "-"], env) == (1, 4)
    assert eval_loop_range(["N", ">", "1", "-"], env) == (2, 4)
    assert eval_loop_range(["3", "<", "2", "+"], env) is None
    assert eval_loop_range(["0", "<", "UNKNOWN", "+"], env) is None
    assert eval_loop_range(["0", "==", "N", "+"], env) is None
    assert eval_loop_range(["0", "<", "N"], env) is None

    # split_array_dims & parse_array_dims
    assert split_array_dims("[N-1:0][M]") == ["N-1:0", "M"]
    assert split_array_dims("") is None
    assert split_array_dims("bad") is None
    assert split_array_dims("[1:0") is None
    assert split_array_dims("][1:0]") is None
    assert parse_array_dims("[N-1:0][M]", env) == [(0, 3), (0, 1)]
    assert parse_array_dims("[(N > 2 ? 3 : 1):0][UNKNOWN-1:0]", env) == [(0, 3), None]
    assert parse_array_dims("[0]", env) == [None]
    assert parse_array_dims("") is None
