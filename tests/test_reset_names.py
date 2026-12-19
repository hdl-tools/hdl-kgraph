"""Reset-name recognition, and what misreading it costs downstream.

A reset that is not recognised as one does not merely lose its RESETS edge. In
``@(posedge clk or negedge rst)`` the parser classifies the edge terms: with
the reset unrecognised, *both* terms become clock candidates, so both are
emitted as low-confidence CLOCKED_BY. The process then has two clock domains,
:mod:`hdl_kgraph.graph.clocks` skips it as ambiguous, and it contributes to no
domain at all — so CDC detection goes blind on exactly the modules where clock
crossings live.

That is why these tests assert on the *consequences* (edge kinds, confidence,
domain membership) and not only on the regex.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.parser.base import RESET_NAME_RE
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore

#: Spellings that must be recognised. The suffixed and infixed forms are the
#: regression: `_i`/`_o` port suffixes are a common convention, and an
#: `$`-anchored pattern rejects every one of them.
RESET_NAMES = [
    "rst",
    "rst_n",
    "rstn",
    "reset_n",
    "resetb",
    "arst_n",
    "areset_n",
    "rst_n_i",
    "rst_ni",
    "wr_rst_n_i",
    "rd_rst_n_i",
    "m_rst_sync_n",
    "s_rst_sync_n",
    "clear_i",
    "auto_clear",
    # #212: a domain word between the reset token and the polarity suffix.
    "rst_tck_n",
    "rst_a_n",
    "rst_core_n",
    "rst_sys_n_i",
    # #226: bus-protocol resets — the bus's letter in front of the token.
    "presetn",
    "PRESETn",
    "preset_n",
    "presetn_i",
    "prst_n",
    "s_apb_presetn",
    "hresetn",
    "HRESETn",
    "hrst_n",
    "aresetn",
    "aresetn_i",
    "areset",
    "s_axi_aresetn",
    "m_axi_aresetn",
]

#: Names that must NOT be read as resets — clocks, and words that merely
#: contain the letters.
NON_RESET_NAMES = [
    "clk",
    "clk_i",
    "pclk",
    "aclk",
    "hclk",
    "clock",
    "clk0",
    "ref_clk_i",
    "wr_clk_i",
    "rd_clk_i",
    "m_clk_i",
    "s_clk_i",
    "clkdiv",
    "restart",
    "wrist_data",
    "crystal_en",
    "color_reg",
    # Data named after a reset: no polarity suffix, so still not a reset.
    "rst_count",
    "reset_value",
    "rst_count_o",
    "clear_count",
    "rst_tck",
    # #226: `p`/`h` in front need the polarity suffix — `preset` is a word.
    "preset",
    "preset_i",
    "preset_val",
    "preset_cnt",
    "hreset",
    "prst",
    "hresp",
    "pready",
]


@pytest.mark.parametrize("name", RESET_NAMES)
def test_reset_names_are_recognised(name: str) -> None:
    assert RESET_NAME_RE.search(name), f"{name} should read as a reset"


@pytest.mark.parametrize("name", NON_RESET_NAMES)
def test_non_reset_names_are_not(name: str) -> None:
    assert not RESET_NAME_RE.search(name), f"{name} should not read as a reset"


def test_the_two_parser_backends_share_one_pattern() -> None:
    """They held identical private copies and could drift apart."""
    from hdl_kgraph.parser import systemverilog, vhdl

    assert systemverilog.RESET_NAME_RE is RESET_NAME_RE
    assert vhdl.RESET_NAME_RE is RESET_NAME_RE


@pytest.fixture(scope="module")
def suffixed_graph(tmp_path_factory: pytest.TempPathFactory, fixtures_dir: Path):
    root = tmp_path_factory.mktemp("reset_suffixed")
    shutil.copy(fixtures_dir / "reset_suffixed.sv", root / "reset_suffixed.sv")
    result = CliRunner().invoke(main, ["build", str(root)])
    assert result.exit_code == 0, result.output
    graph, _files, _meta = SqliteStore(root / ".hdl-kgraph" / "graph.db").load()
    return graph


def _targets(graph, kind: EdgeKind) -> set[str]:
    return {
        graph.nodes[dst]["name"]
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is kind
    }


def test_suffixed_resets_become_resets_not_clocks(suffixed_graph) -> None:
    resets = _targets(suffixed_graph, EdgeKind.RESETS)
    clocks = _targets(suffixed_graph, EdgeKind.CLOCKED_BY)

    assert {"wr_rst_n_i", "m_rst_sync_n"} <= resets
    # The regression: these used to appear here, as clock domains.
    assert "wr_rst_n_i" not in clocks
    assert "m_rst_sync_n" not in clocks
    assert clocks == {"wr_clk_i", "rd_clk_i"}


def test_the_clock_keeps_full_confidence(suffixed_graph) -> None:
    """With the reset recognised, the remaining term is the unique clock and is
    resolved evidence — not the 0.4 `ambiguous_sensitivity` fallback."""
    for _src, _dst, data in suffixed_graph.edges(data=True):
        if data["kind"] is EdgeKind.CLOCKED_BY:
            assert data["confidence"] == 1.0
            assert data["attrs"].get("evidence") == "sensitivity"


def test_each_process_has_exactly_one_clock_domain(suffixed_graph) -> None:
    """Two CLOCKED_BY edges on a process make it ambiguous, and the domain
    analysis drops it — the mechanism that emptied `cdc_suspects`."""
    per_process: dict[str, int] = {}
    for src, _dst, data in suffixed_graph.edges(data=True):
        if data["kind"] is EdgeKind.CLOCKED_BY:
            per_process[src] = per_process.get(src, 0) + 1
    assert per_process, "the fixture has two clocked processes"
    assert set(per_process.values()) == {1}


def test_both_clock_domains_are_reported(suffixed_graph) -> None:
    """The payoff: two distinct domains, so a crossing between them is visible
    at all."""
    from hdl_kgraph.graph.clocks import clock_domains

    domains = clock_domains(suffixed_graph)
    names = {n for d in domains for n in d.clock_names}
    assert {"wr_clk_i", "rd_clk_i"} <= names
    assert not any("rst" in n for n in names), "a reset must never head a domain"


# -- #226: a synchronous bus-protocol reset ------------------------------------


@pytest.fixture(scope="module")
def apb_graph(tmp_path_factory: pytest.TempPathFactory, fixtures_dir: Path):
    root = tmp_path_factory.mktemp("apb_sync_reset")
    shutil.copy(fixtures_dir / "resets" / "apb_sync_reset.sv", root / "apb_sync_reset.sv")
    result = CliRunner().invoke(main, ["build", str(root)])
    assert result.exit_code == 0, result.output
    graph, _files, _meta = SqliteStore(root / ".hdl-kgraph" / "graph.db").load()
    return graph


def _process_edges(graph, kind: EdgeKind) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for src, dst, data in graph.edges(data=True):
        if data["kind"] is kind:
            key = graph.nodes[src]["qualified_name"]
            out.setdefault(key, set()).add(graph.nodes[dst]["name"])
    return out


def test_a_sync_protocol_reset_gets_a_reset_edge(apb_graph) -> None:
    """`if (!presetn)` in `always_ff @(posedge pclk)`: one edge term, so the
    if-template cannot apply and the name is the only evidence."""
    resets = _process_edges(apb_graph, EdgeKind.RESETS)
    clocks = _process_edges(apb_graph, EdgeKind.CLOCKED_BY)
    slave = {p for p in clocks if p.startswith("apb_sync_slave.")}
    assert len(slave) == 2
    for proc in slave:
        assert resets[proc] == {"presetn"}
        assert clocks[proc] == {"pclk"}
    for proc, net in (("always@71", "hresetn"), ("always@72", "s_axi_aresetn")):
        assert resets[f"ahb_axi_sync_resets.{proc}"] == {net}
    for _src, dst, data in apb_graph.edges(data=True):
        if data["kind"] is EdgeKind.RESETS and apb_graph.nodes[dst]["name"] == "presetn":
            assert data["attrs"]["evidence"] == "name"
            assert data["attrs"]["is_async"] is False


def test_a_sync_protocol_reset_is_not_a_data_condition(apb_graph) -> None:
    """A reset test is not data the block depends on (the synchronizer facts)."""
    for _node, data in apb_graph.nodes(data=True):
        if data["kind"].name == "PROCESS":
            cond = set((data.get("attrs") or {}).get("cond_reads") or ())
            assert not cond & {"presetn", "hresetn", "s_axi_aresetn"}, data["qualified_name"]


def test_a_sync_protocol_reset_is_not_a_cdc_crossing(apb_graph) -> None:
    """`presetn` is two processes from a sys_clk register: as a reset net it
    takes no domain that far (#213). Read as data, it was a sys_clk -> pclk
    crossing; the genuine `status_q` crossing stays."""
    from hdl_kgraph.graph import summary

    payload = summary.clock_summary(apb_graph)
    crossings = {
        (s["signal_name"], s["driver_domain"], s["reader_domain"]) for s in payload["cdc_suspects"]
    }
    assert crossings == {("status_i", "sys_clk", "pclk")}


def test_vhdl_shares_the_rule(tmp_path: Path) -> None:
    """The VHDL backend reads the same pattern: a process reading `presetn`
    gets the name-evidence RESETS edge."""
    (tmp_path / "apb.vhd").write_text(
        """library ieee;
use ieee.std_logic_1164.all;
entity apb_vhd is
  port (pclk, presetn, d : in std_logic; q : out std_logic);
end entity;
architecture rtl of apb_vhd is
begin
  process (pclk)
  begin
    if rising_edge(pclk) then
      if presetn = '0' then
        q <= '0';
      else
        q <= d;
      end if;
    end if;
  end process;
end architecture;
"""
    )
    result = CliRunner().invoke(main, ["build", str(tmp_path)])
    assert result.exit_code == 0, result.output
    graph, _files, _meta = SqliteStore(tmp_path / ".hdl-kgraph" / "graph.db").load()
    assert "presetn" in _targets(graph, EdgeKind.RESETS)
    assert "presetn" not in _targets(graph, EdgeKind.CLOCKED_BY)
