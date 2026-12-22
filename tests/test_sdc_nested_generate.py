"""``if``-generate and ``case``-generate nested inside ``for``-generate (#371).

Per-element expansion creates copies only for iterations where every enclosing
``if`` / ``case`` generate condition holds; iterations where a condition is
false match no net (``matches no net; it waives nothing``), and iterations
whose condition cannot be evaluated stay undecided rather than waiving a
phantom copy.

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

_DIR = "sdc_nested_generate"
_ALL_SV = sorted(["sync_c", "sync_e", "sync_n", "sync_u"])
_ALL_VHD = sorted(["rtl_c", "rtl_e", "rtl_n", "rtl_u"])


def _built(
    root: Path, fixtures_dir: Path, hdl: str, sdc: str, sdc_name: str = "clocks.sdc"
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
        # #371 SV if (j == 0): j=0 exists alone (nothing left listed!), j=1 does not exist.
        (
            "set_false_path -to [get_cells {outer[0].inner.u_sn}]\n",
            ["sync_n@top.outer[0].inner.u_sn"],
            [],
            [],
        ),
        (
            "set_false_path -to [get_cells {outer[1].inner.u_sn}]\n",
            [],
            [],
            [_no_net("outer[1].inner.u_sn")],
        ),
        # Boundary: wildcard names every existing iteration.
        (
            "set_false_path -to [get_cells {outer[*].inner.u_sn}]\n",
            ["sync_n"],
            [],
            [],
        ),
        # SV else branch (exists for j == 1 only).
        (
            "set_false_path -to [get_cells {outer[1].inner_e.u_se}]\n",
            ["sync_e@top.outer[1].inner_e.u_se"],
            [],
            [],
        ),
        (
            "set_false_path -to [get_cells {outer[0].inner_e.u_se}]\n",
            [],
            [],
            [_no_net("outer[0].inner_e.u_se")],
        ),
        # SV case (k) 0, 2: k=0 and k=2 exist; k=1 does not exist.
        (
            "set_false_path -to [get_cells {couter[0].cg.u_sc}]\n",
            ["sync_c@top.couter[0].cg.u_sc"],
            ["sync_c@top.couter[2].cg.u_sc"],
            [],
        ),
        (
            "set_false_path -to [get_cells {couter[1].cg.u_sc}]\n",
            [],
            [],
            [_no_net("couter[1].cg.u_sc")],
        ),
        # SV unknown condition (j == UNK): stays undecided, never waives a phantom copy.
        (
            "set_false_path -to [get_cells {outer[0].unk_if.u_su}]\n",
            [],
            [],
            [_undecided()],
        ),
    ],
    ids=[
        "sv-if-exists",
        "sv-if-absent",
        "sv-if-wildcard",
        "sv-else-exists",
        "sv-else-absent",
        "sv-case-exists",
        "sv-case-absent",
        "sv-unknown-cond",
    ],
)
def test_nested_generate_sv(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    waived: list[str],
    listed_override: list[str],
    said: list[str],
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "nested.sv", line)
    assert _waived(payload) == sorted(waived)
    replaced = {e.split("@")[0] for e in [*waived, *listed_override]}
    expected_listed = sorted([*(m for m in _ALL_SV if m not in replaced), *listed_override])
    assert _listed(payload) == expected_listed
    assert warnings == said


@pytest.mark.parametrize(
    ("line", "waived", "listed_override", "said"),
    [
        # #371 VHDL if j = 0: j=0 exists alone (nothing left listed!), j=1 does not exist.
        (
            "set_false_path -to [get_cells {outer[0]/inner/u_sn}]\n",
            ["rtl_n@rtl.outer[0].inner.u_sn"],
            [],
            [],
        ),
        (
            "set_false_path -to [get_cells {outer[1]/inner/u_sn}]\n",
            [],
            [],
            [_no_net("outer[1]/inner/u_sn")],
        ),
        # Boundary: wildcard names every existing iteration.
        (
            "set_false_path -to [get_cells {outer[*]/inner/u_sn}]\n",
            ["rtl_n"],
            [],
            [],
        ),
        # VHDL else generate (exists for j = 1 only).
        (
            "set_false_path -to [get_cells {outer[1]/inner/u_se}]\n",
            ["rtl_e@rtl.outer[1].inner.u_se"],
            [],
            [],
        ),
        (
            "set_false_path -to [get_cells {outer[0]/inner/u_se}]\n",
            [],
            [],
            [_no_net("outer[0]/inner/u_se")],
        ),
        # VHDL case k generate when 0 | 2 => (exists for k = 0 and k = 2 only).
        (
            "set_false_path -to [get_cells {couter[0]/cg/u_sc}]\n",
            ["rtl_c@rtl.couter[0].cg.u_sc"],
            ["rtl_c@rtl.couter[2].cg.u_sc"],
            [],
        ),
        (
            "set_false_path -to [get_cells {couter[1]/cg/u_sc}]\n",
            [],
            [],
            [_no_net("couter[1]/cg/u_sc")],
        ),
        # VHDL unknown condition (j = UNK): stays undecided.
        (
            "set_false_path -to [get_cells {outer[0]/unk_if/u_su}]\n",
            [],
            [],
            [_undecided()],
        ),
    ],
    ids=[
        "vhd-if-exists",
        "vhd-if-absent",
        "vhd-if-wildcard",
        "vhd-else-exists",
        "vhd-else-absent",
        "vhd-case-exists",
        "vhd-case-absent",
        "vhd-unknown-cond",
    ],
)
def test_nested_generate_vhdl(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    waived: list[str],
    listed_override: list[str],
    said: list[str],
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "nested.vhd", line)
    assert _waived(payload) == sorted(waived)
    replaced = {e.split("@")[0] for e in [*waived, *listed_override]}
    expected_listed = sorted([*(m for m in _ALL_VHD if m not in replaced), *listed_override])
    assert _listed(payload) == expected_listed
    assert warnings == said


def test_nested_generate_sv_case_default_and_array(tmp_path: Path) -> None:
    """SV ``case ... default:``, ``else if``, and an instance array inside a
    conditional generate inside a ``for`` loop."""
    (tmp_path / "m.sv").write_text(
        "module s1(input logic clk, input logic d, output logic q);\n"
        "  always_ff @(posedge clk) q <= d;\n"
        "endmodule\n"
        "module s2(input logic clk, input logic d, output logic q);\n"
        "  always_ff @(posedge clk) q <= d;\n"
        "endmodule\n"
        "module s3(input logic clk, input logic d, output logic q);\n"
        "  always_ff @(posedge clk) q <= d;\n"
        "endmodule\n"
        "module top(input logic clk_a, input logic clk_b, input logic d,\n"
        "           output logic [2:0] q1, output logic [2:0] q2, output logic [1:0] q3);\n"
        "  logic a_q;\n"
        "  always_ff @(posedge clk_a) a_q <= d;\n"
        "  for (genvar i = 0; i < 3; i++) begin : g\n"
        "    if (i == 0) begin : b0\n"
        "      s1 u_a [1:0] (.clk(clk_b), .d(a_q), .q(q3));\n"
        "    end else if (i == 1) begin : b1\n"
        "      s2 u_b (.clk(clk_b), .d(a_q), .q(q1[i]));\n"
        "    end\n"
        "    case (i)\n"
        "      0: ;\n"
        "      default: begin : cd\n"
        "        s3 u_d (.clk(clk_b), .d(a_q), .q(q2[i]));\n"
        "      end\n"
        "    endcase\n"
        "  end\n"
        "endmodule\n"
    )
    (tmp_path / "c.sdc").write_text(
        "create_clock -name ca -period 10 [get_ports clk_a]\n"
        "create_clock -name cb -period 7 [get_ports clk_b]\n"
        "set_false_path -to [get_cells {g[0].b0.u_a[1]}]\n"
        "set_false_path -to [get_cells {g[1].b1.u_b}]\n"
        "set_false_path -to [get_cells {g[0].cd.u_d}]\n"
        "set_false_path -to [get_cells {g[2].cd.u_d}]\n"
    )
    report = run_build(tmp_path, options=BuildOptions())
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert _waived(payload) == [
        "s1@top.g[0].b0.u_a[1]",
        "s2@top.g[1].b1.u_b",
        "s3@top.g[2].cd.u_d",
    ]
    assert _listed(payload) == ["s1@top.g[0].b0.u_a[0]", "s3@top.g[1].cd.u_d"]
    assert [w for w in report.warnings if "set_false_path" in w] == [_no_net("g[0].cd.u_d", 5)]


def test_nested_generate_vhdl_elsif_and_case_others(tmp_path: Path) -> None:
    """VHDL ``elsif ... generate``, ``case ... when 0 to 1 =>`` range choice,
    and ``when others =>`` alternative."""
    (tmp_path / "v.vhd").write_text(
        "library ieee; use ieee.std_logic_1164.all;\n"
        "entity s1 is port (clk, d : in std_logic; q : out std_logic); end entity;\n"
        "architecture a1 of s1 is begin\n"
        "  process(clk) begin if rising_edge(clk) then q <= d; end if; end process;\n"
        "end architecture;\n"
        "library ieee; use ieee.std_logic_1164.all;\n"
        "entity s2 is port (clk, d : in std_logic; q : out std_logic); end entity;\n"
        "architecture a2 of s2 is begin\n"
        "  process(clk) begin if rising_edge(clk) then q <= d; end if; end process;\n"
        "end architecture;\n"
        "library ieee; use ieee.std_logic_1164.all;\n"
        "entity top is\n"
        "  port (clk_a, clk_b, d : in std_logic; q1, q2 : out std_logic_vector(2 downto 0));\n"
        "end entity;\n"
        "architecture rtl of top is\n"
        "  signal a_q : std_logic;\n"
        "begin\n"
        "  process(clk_a) begin if rising_edge(clk_a) then a_q <= d; end if; end process;\n"
        "  g : for i in 0 to 2 generate\n"
        "    gi : if i = 0 generate\n"
        "    elsif i = 1 generate\n"
        "      u1 : entity work.s1 port map (clk => clk_b, d => a_q, q => q1(i));\n"
        "    end generate;\n"
        "    gc : case i generate\n"
        "      when 0 to 1 =>\n"
        "      when others =>\n"
        "        u2 : entity work.s2 port map (clk => clk_b, d => a_q, q => q2(i));\n"
        "    end generate;\n"
        "  end generate;\n"
        "end architecture;\n"
    )
    (tmp_path / "c.sdc").write_text(
        "create_clock -name ca -period 10 [get_ports clk_a]\n"
        "create_clock -name cb -period 7 [get_ports clk_b]\n"
        "set_false_path -to [get_cells {g[1]/gi/u1}]\n"
        "set_false_path -to [get_cells {g[0]/gi/u1}]\n"
        "set_false_path -to [get_cells {g[2]/gc/u2}]\n"
        "set_false_path -to [get_cells {g[1]/gc/u2}]\n"
    )
    report = run_build(tmp_path, options=BuildOptions())
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert _waived(payload) == ["a1@rtl.g[1].gi.u1", "a2@rtl.g[2].gc.u2"]
    assert _listed(payload) == []
    assert [w for w in report.warnings if "set_false_path" in w] == [
        _no_net("g[0]/gi/u1", 4),
        _no_net("g[1]/gc/u2", 6),
    ]
