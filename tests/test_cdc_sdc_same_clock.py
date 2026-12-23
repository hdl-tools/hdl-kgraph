"""SDC generated clocks that are their source's own clock (#250).

``create_generated_clock -divide_by 1`` / ``-multiply_by 1`` (no
``-invert``, ``-edges``, ``-edge_shift`` or ``-duty_cycle``) and
``create_generated_clock -combinational`` say the generated clock is its
source: each reads as one more ``[cdc] same_clock`` group (#248) of its
``-source`` objects and its own, merged with the configured groups and
marked ``"source": "sdc"`` in the payload. Any other ratio, or a phase or
edge change, stays a domain of its own.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_same_clock"
_SV = f"{_DIR}/sdc_same_clock.sv"
_SDC = f"{_DIR}/sdc_same_clock.sdc"

_KEYS = [
    "same_clock_suppressed_count",
    "rdc_same_clock_suppressed_count",
    "same_clock_group_count",
    "same_clock",
]

#: The two groups the fixture's constraints declare.
_SDC_ROWS = [
    {
        "clocks": ["clk_i", "u_mux/clk_o"],
        "domain_count": 2,
        "domains": ["clk_i", "mux_clk"],
        "source": "sdc",
    },
    {
        "clocks": ["u_cmux/clk0_i", "u_cmux/clk_o"],
        "domain_count": 2,
        "domains": ["clk_i", "cmux_clk"],
        "source": "sdc",
    },
]


def _build(
    root: Path,
    fixtures_dir: Path,
    *,
    sdc: str | None = None,
    same_clock: list[list[str]] | None = None,
) -> dict:
    """Build the fixture under *root* with *sdc* (the fixture's constraints
    by default, none for ``""``); the stored payload, checked against the
    NetworkX oracle and the SQL fallback."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "design.sv").write_text((fixtures_dir / _SV).read_text())
    text = (fixtures_dir / _SDC).read_text() if sdc is None else sdc
    if text:
        (root / "clocks.sdc").write_text(text)
    options = BuildOptions(same_clock=clocks.same_clock_groups(same_clock or []))
    run_build(root, options=options)
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert payload == summary.clock_summary(graph, (), (), options.same_clock)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload  # NetworkX / SQL parity
    return payload


def _other_clocks(fixtures_dir: Path) -> str:
    """The fixture's constraints with the two same-clock generated clocks
    made divide-by-3 ones: every clock as before, none declared one."""
    text = (fixtures_dir / _SDC).read_text()
    text = text.replace("-divide_by 1 [get_pins u_mux", "-divide_by 3 [get_pins u_mux")
    return text.replace("-combinational", "-divide_by 3")


def _pairs(payload: dict) -> list[tuple[str, str, str]]:
    return sorted(
        (s["signal_name"], s["driver_domain"], s["reader_domain"]) for s in payload["cdc_suspects"]
    )


# -- the parser keeps what decides it ------------------------------------------


def _clock_attrs(text: str) -> dict[str, dict]:
    ir = SdcParser().parse(Path("c.sdc"), text)
    return {n.name: n.attrs for n in ir.nodes if n.kind is NodeKind.CLOCK}


def test_the_parser_keeps_the_source_and_the_waveform_options() -> None:
    attrs = _clock_attrs(
        "create_generated_clock -name a -source [get_ports clk_i] -divide_by 1 "
        "[get_pins u_mux/clk_o]\n"
        "create_generated_clock -name b -combinational -source u_b/clk0_i [get_pins u_b/clk_o]\n"
        "create_generated_clock -name c -source [get_ports {clk_i clk2_i}] -multiply_by 1 "
        "-invert -edges {1 3 5} -edge_shift {0 0 0} -duty_cycle 50 [get_pins u_c/clk_o]\n"
        "create_clock -name d -period 10 [get_ports clk_i]\n"
    )
    assert attrs["a"] == {
        "generated": True,
        "divide_by": "1",
        "sources": ["clk_i"],
        "objects": ["u_mux/clk_o"],
    }
    assert attrs["b"] == {
        "generated": True,
        "master_source": "u_b/clk0_i",  # a bare name, as before #250
        "sources": ["u_b/clk0_i"],
        "combinational": True,
        "objects": ["u_b/clk_o"],
    }
    assert attrs["c"] == {
        "generated": True,
        "multiply_by": "1",
        "sources": ["clk_i", "clk2_i"],
        "invert": True,
        "edges": "{1 3 5}",
        "edge_shift": "{0 0 0}",
        "duty_cycle": "50",
        "objects": ["u_c/clk_o"],
    }
    # A plain clock adds only its own objects (#264).
    assert attrs["d"] == {"period": "10", "objects": ["clk_i"]}


def test_an_option_value_is_never_the_clock_object() -> None:
    """The clock's own object is the last positional query, not ``-source``'s
    value nor a ``-waveform`` list, wherever they stand."""
    ir = SdcParser().parse(
        Path("c.sdc"),
        "create_generated_clock [get_pins u_mux/clk_o] -name a -source [get_ports clk_i] "
        "-divide_by 1\n"
        "create_clock -name v -period 10 -waveform {0 5}\n",
    )
    refs = [
        (r.src_id.rsplit(":", 1)[-1], r.target_name, r.attrs["role"]) for r in ir.unresolved_refs
    ]
    # The -source object has a ref under a role of its own (#413).
    assert refs == [("a", "u_mux/clk_o", "clock_source"), ("a", "clk_i", "master_source")]
    virtual = {n.name: n.attrs.get("virtual") for n in ir.nodes if n.kind is NodeKind.CLOCK}
    assert virtual == {"a": None, "v": True}


@pytest.mark.parametrize(
    ("attrs", "same"),
    [
        ({"generated": True, "divide_by": "1"}, True),
        ({"generated": True, "multiply_by": "1.0"}, True),
        ({"generated": True, "divide_by": "1", "multiply_by": "1"}, True),
        ({"generated": True, "combinational": True}, True),
        ({"generated": True, "combinational": True, "divide_by": "1"}, True),
        ({"generated": True, "divide_by": "2"}, False),
        ({"generated": True, "divide_by": "1", "multiply_by": "2"}, False),
        ({"generated": True, "combinational": True, "divide_by": "2"}, False),
        ({"generated": True, "divide_by": ""}, False),
        ({"generated": True, "divide_by": "1", "invert": True}, False),
        ({"generated": True, "divide_by": "1", "edges": "{1 2 3}"}, False),
        ({"generated": True, "divide_by": "1", "edge_shift": "{0 0 0}"}, False),
        ({"generated": True, "divide_by": "1", "duty_cycle": "30"}, False),
        ({"generated": True, "combinational": True, "invert": True}, False),
        ({"generated": True}, False),
        ({"divide_by": "1"}, False),
    ],
)
def test_which_generated_clocks_are_their_source(attrs: dict, same: bool) -> None:
    assert clocks.is_sdc_same_clock(attrs) is same


def test_a_group_needs_a_source_and_an_object() -> None:
    one = {"generated": True, "divide_by": "1"}
    assert clocks.sdc_same_clock_groups(
        [
            ({**one, "sources": ["clk_i"]}, ["u/clk_o"]),
            ({**one, "sources": ["clk_i"]}, ["u/clk_o", "clk_i"]),  # the same group
            (one, ["u/clk_o"]),  # no -source
            ({**one, "sources": ["clk_i"]}, []),  # virtual
        ]
    ) == [["clk_i", "u/clk_o"]]


# -- the fixture ----------------------------------------------------------------


def test_without_the_constraints_every_mux_crossing_is_listed(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    for name, sdc in (("none", ""), ("other", _other_clocks(fixtures_dir))):
        payload = _build(tmp_path / name, fixtures_dir, sdc=sdc)
        assert payload["cdc_suspect_count"] == 10
        assert not any(key in payload for key in _KEYS)


def test_divide_by_1_and_combinational_clocks_are_their_source(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    before = _build(tmp_path / "before", fixtures_dir, sdc=_other_clocks(fixtures_dir))
    payload = _build(tmp_path / "sdc", fixtures_dir)
    # The inverted and the divided clock stay reported both ways.
    assert _pairs(payload) == [
        ("blk_rst_n", "clk_i", "div_clk"),
        ("div_q", "div_clk", "clk_i"),
        ("in_q", "clk_i", "div_clk"),
        ("in_q", "clk_i", "inv_clk"),
        ("inv_q", "inv_clk", "clk_i"),
    ]
    assert payload["same_clock_suppressed_count"] == 5
    assert (
        payload["cdc_suspect_count"] + payload["same_clock_suppressed_count"]
        == before["cdc_suspect_count"]
    )
    # The clk_i reset on the mux_clk register is one clock; on div_clk not.
    assert payload["rdc_count"] == 1
    assert payload["rdc_same_clock_suppressed_count"] == 1
    # One grouped entry either way: the mux_clk register drops out of it.
    assert (before["rdc_flop_count"], payload["rdc_flop_count"]) == (2, 1)
    assert payload["rdc_crossings"][0]["reset_domains"] == ["div_clk"]
    assert payload["same_clock_group_count"] == 2
    assert payload["same_clock"] == _SDC_ROWS
    assert list(payload)[-len(_KEYS) :] == _KEYS


def test_sdc_groups_merge_with_the_configured_ones(tmp_path: Path, fixtures_dir: Path) -> None:
    """A configured group sharing a clock with an SDC one is one domain with
    it; the configured groups come first, without ``source``; an SDC group
    already configured is named once, as configured."""
    payload = _build(
        tmp_path / "a",
        fixtures_dir,
        same_clock=[["mux_clk", "div_clk"], ["clk_i", "u_mux/clk_o"]],
    )
    # div_clk joins clk_i through mux_clk: only the inverted clock is left.
    assert _pairs(payload) == [
        ("in_q", "clk_i", "inv_clk"),
        ("inv_q", "inv_clk", "clk_i"),
    ]
    assert "rdc_count" not in payload
    assert payload["rdc_same_clock_suppressed_count"] == 2
    assert payload["same_clock_group_count"] == 3
    assert payload["same_clock"] == [
        {"clocks": ["clk_i", "u_mux/clk_o"], "domain_count": 2, "domains": ["clk_i", "mux_clk"]},
        {"clocks": ["div_clk", "mux_clk"], "domain_count": 2, "domains": ["div_clk", "mux_clk"]},
        _SDC_ROWS[1],
    ]


def test_a_configured_only_payload_carries_no_source(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(tmp_path, fixtures_dir, sdc="", same_clock=[["clk_i", "u_mux/clk_o"]])
    assert payload["same_clock"] == [
        {"clocks": ["clk_i", "u_mux/clk_o"], "domain_count": 2, "domains": ["clk_i", "mux_clk"]}
    ]


def test_an_sdc_exception_keeps_precedence(tmp_path: Path, fixtures_dir: Path) -> None:
    """A crossing ``set_false_path`` declares safe stays in ``cdc_suppressed``."""
    sdc = (fixtures_dir / _SDC).read_text() + "set_false_path -to [get_nets mux_q]\n"
    payload = _build(tmp_path, fixtures_dir, sdc=sdc)
    assert [s["signal_name"] for s in payload["cdc_suppressed"]] == ["mux_q"]
    assert payload["same_clock_suppressed_count"] == 4


def test_the_cli_notes_an_sdc_group(tmp_path: Path, fixtures_dir: Path) -> None:
    from click.testing import CliRunner

    from hdl_kgraph.cli.main import main

    _build(tmp_path, fixtures_dir)
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert result.exit_code == 0, result.output
    assert result.output.startswith(
        "note: 5 crossing(s) NOT listed: between clocks [cdc] same_clock or an SDC "
        "generated clock declares one domain (clk_i = u_mux/clk_o (SDC); "
        "u_cmux/clk0_i = u_cmux/clk_o (SDC))."
    )
