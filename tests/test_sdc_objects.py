"""SDC objects resolved like a timing tool resolves them (#271, #269).

* A pin of a black-box cell (a vendor primitive the corpus does not parse)
  names the net bound to that port in the instance's connection list, so a
  clock on ``get_pins u_mmcm/CLKOUT0`` is defined on ``clk_out0`` and its
  ``set_clock_groups`` holds.
* ``get_ports`` that matches only a sub-module's port is said (a
  ``sdc_port`` entry): it is still applied to that port when that names one
  net, and names nothing when the module is analysed per instance.
* A ``set_false_path -from [get_ports d]`` covers paths that start at ``d``,
  not the crossing launched by the first flop: the crossing stays reported.
* An SDC clock's bare object also counts on a unit nothing instantiates, so
  a board wrapper's XDC next to a configured SoC top is not "matches no
  net" (#269); a name that exists, but only outside the top-level units,
  says so instead of "matches no net".
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.cell_paths import CellMatch
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, sdc_backed_clocks_sql

_DIR = "sdc_objects"
_KEYS = ["unmatched_name_count", "unmatched_names"]


def _tree(root: Path, fixtures_dir: Path, sv: str, sdc: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / sv, root / "design.sv")
    if sdc is not None:
        shutil.copy(fixtures_dir / _DIR / sdc, root / Path(sdc).name)
    return root


def _build(root: Path, options: BuildOptions | None = None) -> tuple[list[str], dict]:
    """Build *root*; the warnings and the stored clock payload, checked
    against the NetworkX oracle and the SQL fallback."""
    options = options or BuildOptions()
    report = run_build(root, options=options)
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert payload == summary.clock_summary(
        graph, options.top or (), options.static, clocks.same_clock_groups(options.same_clock)
    )
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload  # NetworkX / SQL parity
    return report.warnings, payload


def _crossings(payload: dict) -> list[tuple[str, str, str, bool]]:
    """``(signal, driver domain, reader domain, covered by SDC)`` of every
    reported and every SDC-suppressed crossing: a listed one is covered when
    a domain-level declaration flags it ``declared_async`` (#276)."""
    return sorted(
        (s["signal_name"], s["driver_domain"], s["reader_domain"], safe or "declared_async" in s)
        for key, safe in (("cdc_suspects", False), ("cdc_suppressed", True))
        for s in payload.get(key, [])
    )


# -- 1. a pin of a black-box cell -----------------------------------------------


def test_a_black_box_pin_names_the_net_bound_to_it(tmp_path: Path, fixtures_dir: Path) -> None:
    """The issue's example: no warning, and the crossing between the two
    MMCM outputs is declared safe by the clock groups."""
    warnings, payload = _build(_tree(tmp_path, fixtures_dir, "black_box.sv", "black_box.sdc"))
    assert not [w for w in warnings if "SDC" in w]
    assert "unmatched_names" not in payload
    assert _crossings(payload) == [("dq", "clk_out0", "clk_out1", True)]


def test_a_black_box_clock_backs_its_clocked_by_edges(tmp_path: Path, fixtures_dir: Path) -> None:
    """The clock backs the CLOCKED_BY edges of the processes it clocks
    (M10, the evidence upgrade), in the full build and in the SQL twin the
    bounded re-link uses."""
    _build(_tree(tmp_path, fixtures_dir, "black_box.sv", "black_box.sdc"))
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    backed = clocks.graph_sdc_backed_clocks(graph)
    assert sorted(graph.nodes[clock]["name"] for _proc, clock in backed) == [
        "clk_out0",
        "clk_out1",
    ]
    with SqliteStore(default_db_path(tmp_path))._connect() as conn:
        assert sdc_backed_clocks_sql(conn) == backed


def test_a_black_box_pin_with_a_wrong_path_still_warns(tmp_path: Path, fixtures_dir: Path) -> None:
    """The cell's instance name is checked like any path, and a black-box
    ``-source`` pin resolves too (no warning for ``u_mmcm/CLKIN1``)."""
    root = _tree(tmp_path, fixtures_dir, "black_box.sv", "black_box_typo.sdc")
    warnings, payload = _build(root)
    assert warnings == [
        "SDC clock 'c1' object 'u_nope/CLKOUT1' (black_box_typo.sdc:3) matches no net"
    ]
    assert payload["unmatched_names"] == [
        {
            "source": "sdc_clock",
            "name": "u_nope/CLKOUT1",
            "clock": "c1",
            "file": "black_box_typo.sdc",
            "line": 3,
        }
    ]
    # c1 is on no net, so its group declares nothing.
    assert _crossings(payload) == [("dq", "clk_out0", "clk_out1", False)]


def test_black_box_pins_follow_the_connection_list() -> None:
    """Only a binding to a plain identifier names a net, in the nearest
    scope enclosing the instance."""

    class _H:
        parents = {"inst": ["gen"], "gen": ["top"], "n_top": ["top"], "n_gen": ["gen"]}

        def declarers(self, ids: list[str]) -> dict[str, list[str]]:
            return {i: self.parents.get(i, []) for i in ids}

    nets = {"a": ["n_top", "n_gen"], "b": ["n_top"]}
    rows = [
        ("inst", "u_x", "O", "a"),
        ("inst", "u_x", "P", " b "),
        ("inst", "u_x", "Q", "a[0]"),
        ("inst", "u_x", "R", "nope"),
    ]
    pins = clocks.black_box_pins(rows, lambda name, _glob: nets.get(name, []), _H())  # type: ignore[arg-type]
    assert pins == [("inst", "O", "n_gen"), ("inst", "P", "n_top")]

    class _Paths:
        """The cell path reader (#416): ``u_*`` and ``u_x`` name inst."""

        def is_vhdl(self, inst: str) -> bool:
            return False

        def matches(self, path: str, cells: Any, leaf: str, suffix: str) -> list[CellMatch]:
            named = path.split("/")[-1] in ("u_x", "u_*")
            return [CellMatch(inst, True, {}, None) for inst in cells if named]

        def same_name(self, nets: Any) -> bool:
            return False

        def splits(self, inst: str, net: str, select: object) -> bool:
            return False

    lookup = clocks.BlackBoxNets(lambda: pins, lambda: _Paths())  # type: ignore[arg-type, return-value]
    assert lookup("u_x/O") == [clocks.BlackBoxNet("n_gen")]
    assert lookup("top/u_*/P[0]") == [clocks.BlackBoxNet("n_top")]
    assert lookup("O") == []
    assert lookup("u_x/o") == []
    assert clocks.object_path(clocks.BLACK_BOX_QUERY, "a/u_x/O") == ["a"]
    assert clocks.object_path("pins", "a/u_x/O") == ["a", "u_x"]
    assert clocks.object_path("ports", "a/u_x/O") == []


# -- 2. get_ports on a sub-module port ------------------------------------------


def test_get_ports_on_one_sub_module_port_is_said_and_applied(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    warnings, payload = _build(_tree(tmp_path, fixtures_dir, "sub_port.sv", "sub_port.sdc"))
    assert warnings == [
        "SDC clock 'b' object 'clk_b' (sub_port.sdc:2): get_ports matches no top-level port, "
        "only a port of psub; the clock is applied to it"
    ]
    assert list(payload)[-2:] == _KEYS
    assert payload["unmatched_names"] == [
        {
            "source": "sdc_port",
            "name": "clk_b",
            "clock": "b",
            "file": "sub_port.sdc",
            "line": 2,
            "declared_in": ["psub"],
        }
    ]
    assert _crossings(payload) == [("src_q", "clk_a", "clk_b", True)]


def test_get_ports_on_a_per_instance_port_names_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    warnings, payload = _build(_tree(tmp_path, fixtures_dir, "sub_port_two.sv", "sub_port.sdc"))
    assert warnings == [
        "SDC clock 'b' object 'clk_b' (sub_port.sdc:2): get_ports matches no top-level port, "
        "only a port of psub in several instances; it names none of them "
        "(name one with get_pins <instance>/clk_b)"
    ]
    assert payload["unmatched_names"][0]["ambiguous"] is True
    assert list(payload["unmatched_names"][0])[-1] == "ambiguous"
    assert _crossings(payload) == [("src_q", "clk_a", "clk_b", False)]
    assert payload["cdc_suspects"][0]["occurrence_count"] == 2
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert result.exit_code == 0, result.output
    assert (
        "note: get_ports matches no top-level port: clk_b (SDC clock b, sub_port.sdc:2; "
        "names no net)." in result.output
    )
    assert "matches no net, so it ties" not in result.output


def test_get_ports_on_a_top_level_port_says_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _tree(tmp_path, fixtures_dir, "sub_port.sv")
    (root / "c.sdc").write_text(
        "create_clock -name a -period 10 [get_ports ca]\n"
        "create_clock -name b -period 10 [get_ports cb]\n"
    )
    warnings, payload = _build(root)
    assert not [w for w in warnings if "SDC" in w]
    assert "unmatched_names" not in payload


# -- 3. a false path from an input port -----------------------------------------


def test_a_false_path_from_an_input_port_leaves_the_flop_crossing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``-from [get_ports d]`` covers the paths starting at ``d`` (into
    ``dq``); the crossing ``dq`` launches on ``ca`` is another path, which
    a timing tool still times. Documented, not followed (#271)."""
    root = _tree(tmp_path, fixtures_dir, "input_false_path.sv", "input_false_path.sdc")
    _warnings, payload = _build(root)
    assert _crossings(payload) == [("dq", "ca", "cb", False)]


# -- #269: a constraint file of another top --------------------------------------


@pytest.mark.parametrize("top", [None, ["soc"], ["board"]], ids=["no-top", "soc", "board"])
def test_a_board_xdc_matches_with_any_top(
    tmp_path: Path, fixtures_dir: Path, top: list[str] | None
) -> None:
    root = _tree(tmp_path, fixtures_dir, "board.sv", "board.xdc")
    warnings, payload = _build(root, BuildOptions(top=top or []))
    assert not [w for w in warnings if "SDC" in w]
    assert "unmatched_names" not in payload


@pytest.mark.parametrize("top", [None, ["soc"], ["board"]], ids=["no-top", "soc", "board"])
def test_a_port_typo_still_warns_with_any_top(
    tmp_path: Path, fixtures_dir: Path, top: list[str] | None
) -> None:
    root = _tree(tmp_path, fixtures_dir, "board.sv", "board_typo.xdc")
    warnings, _payload = _build(root, BuildOptions(top=top or []))
    assert warnings == ["SDC clock 'sys_clk' object 'clkk' (board_typo.xdc:1) matches no net"]


def test_an_ambiguous_static_name_says_where_it_is_declared(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    root = _tree(tmp_path, fixtures_dir, "board.sv")
    options = BuildOptions(top=["soc"], static=["clk"], same_clock=[["clk", "clk_i"]])
    warnings, payload = _build(root, options)
    assert warnings == [
        "[cdc] static pattern 'clk' is declared in 2 modules (board, leaf), none of them "
        "top-level; it ties nothing; name one by its instance path",
        "[cdc] same_clock member 'clk' is declared in 2 modules (board, leaf), none of them "
        "top-level (group: clk, clk_i); name one by its instance path",
    ]
    assert payload["unmatched_names"] == [
        {"source": "static", "name": "clk", "declared_in": ["board", "leaf"]},
        {
            "source": "same_clock",
            "name": "clk",
            "group": ["clk", "clk_i"],
            "declared_in": ["board", "leaf"],
        },
    ]
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(root))])
    assert "clk ([cdc] static, declared only outside the top-level units)" in result.output


def test_an_ambiguous_static_name_ties_nothing_as_before(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """Only the message changes: the payload without the unmatched keys is
    what the same build gives with a typo instead."""
    root = _tree(tmp_path, fixtures_dir, "board.sv")
    _w, payload = _build(root, BuildOptions(top=["soc"], static=["clk"]))
    _w, typo = _build(root, BuildOptions(top=["soc"], static=["clkk"]))
    strip = {k: v for k, v in payload.items() if k not in _KEYS}
    assert strip == {k: v for k, v in typo.items() if k not in _KEYS}
    assert "static_nets" not in payload


def test_declared_in_is_capped() -> None:
    rows = clocks.unmatched_names(
        ["x"],
        [],
        set(),
        [],
        [],
        [],
        case_ambiguous={(clocks.CONFIG_STATIC_ID.format(0), "x"): [f"m{i}" for i in range(7)]},
    )
    assert rows == [
        {
            "source": "static",
            "name": "x",
            "declared_in": ["m0", "m1", "m2", "m3", "m4"],
            "declared_in_count": 7,
        }
    ]
    assert clocks.unmatched_lines({"unmatched_names": rows}) == [
        "[cdc] static pattern 'x' is declared in 7 modules (m0, m1, m2, m3, m4, +2 more), "
        "none of them top-level; it ties nothing; name one by its instance path"
    ]
