"""Case analysis evaluates a mux with a tied select (#236).

#222 lets a net tied by SDC ``set_case_analysis`` (or ``[cdc] static``, #237)
hand no domain on. A ``?:`` mux whose select is tied still read both data
inputs, though, so the unpicked one kept handing its domain to the mux
output. The parser now records, per process, what a select tied to 0 or 1
does not pick (``select_drops``); the CDC bridge and the RDC walk drop those
reads under the ties, and count what that hides.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "tied_mux"
_SV = "tied_mux.sv"
_SDC = "tied_mux.sdc"
_CLOCKS = (
    "create_clock -name tck -period 100 [get_ports tck]\n"
    "create_clock -name clk -period 10 [get_ports clk]\n"
    "create_clock -name aclk -period 7 [get_ports aclk]\n"
)


# -- the parser fact ---------------------------------------------------------- #


def _drops(src: str) -> dict[str, list[list[Any]]]:
    text = (
        "module m(input logic s, a, b, c, w, output logic y, z, q);\n"
        "  logic [7:0] v, k;\n" + src + "\nendmodule\n"
    )
    ir = SystemVerilogParser().parse(Path("m.sv"), text)
    return {
        n.name: n.attrs["select_drops"]
        for n in ir.nodes
        if n.kind is NodeKind.PROCESS and "select_drops" in n.attrs
    }


def test_a_ternary_records_the_operand_each_value_does_not_pick() -> None:
    assert _drops("assign y = s ? a : b;") == {"assign@3": [["s", "0", ["a"]], ["s", "1", ["b"]]]}
    # Negated and compared selects, nested muxes, a declaration initializer.
    assert _drops("assign y = !s ? a : (c == 1'b0 ? b : w);") == {
        "assign@3": [
            ["c", "0", ["w"]],
            ["c", "1", ["b"]],
            ["s", "0", ["b", "c", "w"]],
            ["s", "1", ["a"]],
        ]
    }
    assert _drops("wire x = s != 0 ? a : b;") == {
        "assign@3": [["s", "0", ["a"]], ["s", "1", ["b"]]]
    }
    # A name read outside the unpicked operand is still read.
    assert _drops("assign y = s ? a : (a & b);") == {
        "assign@3": [["a", "0", ["b"]], ["s", "1", ["b"]]]
    }
    # A select of a bus, or a non-1-bit comparison, is no select test.
    assert _drops("assign y = v[0] ? a : b;") == {}
    assert _drops("assign y = (v == 8'h3) ? a : b;") == {}


def test_if_and_case_in_an_always_comb() -> None:
    got = _drops(
        "always_comb begin\n"
        "  if (s == 1'b0) y = a; else if (c) y = b; else y = w;\n"
        "  case (s) 1'b0: z = c; default: z = a; endcase\n"
        "end"
    )
    # s = 0 takes the first arm and the 0 item: b and w are not read; a and c
    # still are (the case's default, the else-if condition). s = 1 skips the
    # first arm, but the else-if condition is not decided by s.
    assert got == {"always@3": [["s", "0", ["b", "w"]]]}
    # No default: a value no item matches picks none.
    assert _drops("always_comb case (s) 1'b1: z = a; endcase") == {"always@3": [["s", "0", ["a"]]]}
    # A case on a bus with wide labels is not evaluated.
    assert _drops("always_comb case (v) 8'd0: z = a; default: z = b; endcase") == {}


def test_and_or_folding() -> None:
    # An AND chain with an operand tied to make it 0; a logical OR made 1.
    assert _drops("assign y = a & b & s;") == {
        "assign@3": [["a", "0", ["b", "s"]], ["b", "0", ["a", "s"]], ["s", "0", ["a", "b"]]]
    }
    assert _drops("assign y = !s || a;") == {"assign@3": [["a", "1", ["s"]], ["s", "0", ["a"]]]}
    # A bitwise OR is not folded (a 1-bit 1 sets only bit 0 of a wider result),
    # nor an AND with ``~s`` (sized to the other operand before inverting).
    assert _drops("assign k = v | s;") == {}
    assert _drops("assign k = v & ~s;") == {"assign@3": [["v", "0", ["s"]]]}  # no ``s`` entry
    # Gate primitives: scalar terminals, ``~`` included.
    assert _drops("and g (y, a, s);") == {"and@3": [["a", "0", ["s"]], ["s", "0", ["a"]]]}
    assert _drops("or g (y, a, ~s);") == {"or@3": [["a", "1", ["s"]], ["s", "0", ["a"]]]}
    assert _drops("xor g (y, a, s);") == {}


# -- the analysis --------------------------------------------------------------- #


def _build(
    tmp_path: Path,
    fixtures_dir: Path,
    *names: str,
    sdc: str | None = None,
    static: list[str] | None = None,
) -> dict[str, Any]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    for name in names:
        (tmp_path / name).write_text((fixtures_dir / _DIR / name).read_text())
    if sdc is not None:
        (tmp_path / "extra.sdc").write_text(_CLOCKS + sdc)
    options = BuildOptions(static=static or [])
    run_build(tmp_path, options=options)
    db = default_db_path(tmp_path)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert payload == summary.clock_summary(graph, (), static or [])
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload  # NetworkX / SQL parity
    return payload


def _crossings(payload: dict[str, Any]) -> set[tuple[str, str]]:
    return {(e["signal_name"], e["driver_domain"]) for e in payload["cdc_suspects"]}


def _rdc_launchers(payload: dict[str, Any]) -> list[str]:
    return sorted(name for e in payload.get("rdc_crossings", []) for name in e["launchers"])


_UNTIED = {
    ("y", "aclk"),
    ("y", "tck"),
    ("z", "aclk"),
    ("z", "tck"),
    ("t", "aclk"),
    ("t", "tck"),
    ("w", "tck"),
    ("rst_n", "tck"),
}


def test_without_a_tie_every_operand_is_followed(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(tmp_path, fixtures_dir, _SV)
    assert _crossings(payload) == _UNTIED
    assert payload["cdc_suspect_count"] == 8
    # The scan-mode register and the scan reset both reach rst_n's flop.
    assert _rdc_launchers(payload) == ["tm_dft.always@7", "tm_dft.always@9"]
    assert not any(k.startswith("static_") or k.startswith("rdc_static") for k in payload)


def test_a_select_tied_to_0_passes_only_the_functional_operand(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """The issue's acceptance: ``assign y = scan_mode ? scan_d : func_d;`` with
    ``set_case_analysis 0`` on ``scan_mode`` passes only ``func_d``'s domain;
    so do the ``if``, the ``case`` and the AND gate. The DFT reset mux no
    longer reaches the scan reset."""
    payload = _build(tmp_path, fixtures_dir, _SV, _SDC)
    assert _crossings(payload) == {("y", "aclk"), ("z", "aclk"), ("t", "aclk")}
    assert payload["static_nets"] == ["tm_dft.scan_mode_o"]
    assert payload["static_suppressed_count"] == 5
    assert payload["static_suppressed"] == [
        "tm_top.rst_n",
        "tm_top.t",
        "tm_top.w",
        "tm_top.y",
        "tm_top.z",
    ]
    # Counts add up to the untied run.
    assert payload["cdc_suspect_count"] + payload["static_suppressed_count"] == len(_UNTIED)
    # RDC: #222 stopped at the tied select (one launcher hidden); the scan
    # reset, the unpicked operand, is not followed either (both hidden).
    assert "rdc_crossings" not in payload
    assert payload["rdc_static_suppressed_count"] == 2


def test_a_select_tied_to_1_passes_only_the_scan_operand(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    sdc = "set_case_analysis 1 [get_pins u_dft/scan_mode_o]\n"
    payload = _build(tmp_path, fixtures_dir, _SV, sdc=sdc)
    # scan_mode & scan_d is scan_d: nothing to drop there.
    assert _crossings(payload) == {
        ("y", "tck"),
        ("z", "tck"),
        ("t", "tck"),
        ("w", "tck"),
        ("rst_n", "tck"),
    }
    assert payload["static_suppressed"] == ["tm_top.t", "tm_top.y", "tm_top.z"]
    assert payload["cdc_suspect_count"] + payload["static_suppressed_count"] == len(_UNTIED)
    # Only the scan reset launches the DFT reset now; the tied select does not.
    assert _rdc_launchers(payload) == ["tm_dft.always@9"]
    assert payload["rdc_static_suppressed_count"] == 1


def test_a_config_tie_is_a_tie_to_0(tmp_path: Path, fixtures_dir: Path) -> None:
    by_config = _build(tmp_path / "cfg", fixtures_dir, _SV, static=["u_dft/scan_mode_o"])
    by_sdc = _build(tmp_path / "sdc", fixtures_dir, _SV, _SDC)
    for key in ("cdc_suspects", "static_suppressed_count", "rdc_static_suppressed_count"):
        assert by_config[key] == by_sdc[key]


def test_a_select_tied_both_ways_is_not_evaluated(tmp_path: Path, fixtures_dir: Path) -> None:
    """Two constraints tying the select to 0 and to 1: still tied (#222), but
    which operand it picks is unknown, so both are followed."""
    sdc = (
        "set_case_analysis 0 [get_pins u_dft/scan_mode_o]\n"
        "set_case_analysis 1 [get_nets scan_mode]\n"
    )
    payload = _build(tmp_path, fixtures_dir, _SV, sdc=sdc)
    assert _crossings(payload) == _UNTIED
    assert "static_suppressed_count" not in payload
    assert payload["rdc_static_suppressed_count"] == 1  # the select itself, as #222


@pytest.mark.parametrize("value", ["0", "1"])
def test_the_rdc_view_adds_up_by_crossing(tmp_path: Path, fixtures_dir: Path, value: str) -> None:
    """RDC crossings (reset, launcher, domains) listed with the tie plus those
    it hides are the untied ones."""
    free = _build(tmp_path / "free", fixtures_dir, _SV)
    sdc = f"set_case_analysis {value} [get_pins u_dft/scan_mode_o]\n"
    tied = _build(tmp_path / value, fixtures_dir, _SV, sdc=sdc)
    assert len(_rdc_launchers(tied)) + tied["rdc_static_suppressed_count"] == len(
        _rdc_launchers(free)
    )


# -- synchronous resets (#238) ------------------------------------------------ #


def test_sync_resets_through_a_tied_mux(tmp_path: Path, fixtures_dir: Path) -> None:
    """``srst_n`` (the CDC report's) keeps only ``func_q``'s domain under the
    tie. ``rst_c_n``'s picked operand is a TCK register three processes away:
    out of the CDC report's one-process reach once the scan reset is not
    picked, so the RDC view lists it — the CDC bridge and the RDC view's
    ``_cdc_launch_domains`` drop the same reads, and the crossing is listed
    in exactly one view."""
    free = _build(tmp_path / "free", fixtures_dir, "tied_sync.sv")
    assert _crossings(free) == {("srst_n", "aclk"), ("srst_n", "tck"), ("rst_c_n", "tck")}
    assert "rdc_crossings" not in free
    tied = _build(tmp_path / "tied", fixtures_dir, "tied_sync.sv", _SDC)
    assert _crossings(tied) == {("srst_n", "aclk")}
    assert tied["static_suppressed"] == ["ts_top.rst_c_n", "ts_top.srst_n"]
    assert tied["cdc_suspect_count"] + tied["static_suppressed_count"] == 3
    (entry,) = tied["rdc_crossings"]
    assert entry["why"] == "sync_reset_no_synchronizer"
    assert entry["resets"] == ["ts_top.rst_c_n"]
    assert entry["launchers"] == ["ts_top.always@24"]  # deep_q, not the scan reset
    assert "rdc_static_suppressed_count" not in tied
