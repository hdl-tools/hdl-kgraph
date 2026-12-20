"""``[cdc] same_clock``: clock nets declared one domain (#248).

The tool keeps a clock mux or a PLL output as a domain of its own, so the
registers on either side of a pass-through cross. ``same_clock`` groups say
which clocks are one in the build being checked: a crossing between two
domains of one group is neither listed nor counted as a suspect, and is
counted in ``same_clock_suppressed_count`` instead (``rdc_same_clock_
suppressed_count`` for reset-domain crossings). Everything else in the
payload reads exactly as without the declaration.
"""

from __future__ import annotations

import json
import re
import textwrap
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildConfig, BuildOptions, ConfigError, resolve_build_options
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, configured_same_clock

_SV = "same_clock/same_clock.sv"
_TWO_MUX = "same_clock/same_clock_two_mux.sv"
_GROUP = [["clk_i", "core_clk"]]

#: The keys the declaration adds, in payload order, all appended last.
_KEYS = [
    "same_clock_suppressed_count",
    "rdc_same_clock_suppressed_count",
    "same_clock_group_count",
    "same_clock",
]


def _build(
    root: Path,
    fixtures_dir: Path,
    sv: str = _SV,
    *,
    same_clock: list[list[str]] | None = None,
    sdc: str | None = None,
    async_groups: str = "synchronized",
) -> dict:
    """Build *sv* under *root*; the stored payload, checked against the
    NetworkX oracle and the SQL fallback (which reads the groups from the
    database)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "design.sv").write_text((fixtures_dir / sv).read_text())
    if sdc is not None:
        (root / "clocks.sdc").write_text(sdc)
    options = BuildOptions(
        same_clock=clocks.same_clock_groups(same_clock or []), async_groups=async_groups
    )
    run_build(root, options=options)
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert payload == summary.clock_summary(graph, (), (), options.same_clock, async_groups)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload  # NetworkX / SQL parity
    return payload


def _pairs(payload: dict) -> list[tuple[str, str, str]]:
    return [
        (s["signal_name"], s["driver_domain"], s["reader_domain"]) for s in payload["cdc_suspects"]
    ]


# -- the fixture: listed without, gone and counted with ------------------------


def test_the_mux_crossings_are_listed_without_a_declaration(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    payload = _build(tmp_path, fixtures_dir)
    assert payload["cdc_suspect_count"] == 5
    assert sorted(_pairs(payload)) == [
        ("core_q", "clk_o", "aux_clk_i"),
        ("core_q", "clk_o", "clk0_i"),
        ("core_rst_n", "clk0_i", "clk_o"),
        ("in_q", "clk0_i", "aux_clk_i"),
        ("in_q", "clk0_i", "clk_o"),
    ]
    assert payload["rdc_count"] == 1
    assert not any(key in payload for key in _KEYS)


def test_a_declared_group_hides_and_counts_its_crossings(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    before = _build(tmp_path / "before", fixtures_dir)
    after = _build(tmp_path / "after", fixtures_dir, same_clock=_GROUP)
    # The third, undeclared clock stays reported both ways.
    assert sorted(_pairs(after)) == [
        ("core_q", "clk_o", "aux_clk_i"),
        ("in_q", "clk0_i", "aux_clk_i"),
    ]
    assert after["cdc_suspect_count"] == 2
    assert after["unsynchronized_count"] == 2
    assert after["same_clock_suppressed_count"] == 3
    assert (
        after["cdc_suspect_count"] + after["same_clock_suppressed_count"]
        == (before["cdc_suspect_count"])
    )
    # The reset launched in clk_i and used in core_clk is one clock too.
    assert "rdc_count" not in after
    assert after["rdc_same_clock_suppressed_count"] == before["rdc_count"] == 1
    assert after["same_clock_group_count"] == 1
    assert after["same_clock"] == [
        {"clocks": ["clk_i", "core_clk"], "domain_count": 2, "domains": ["clk0_i", "clk_o"]}
    ]
    # The new keys come last, in order; every other key is as before.
    assert list(after)[-len(_KEYS) :] == _KEYS
    kept = [s for s in before["cdc_suspects"] if s in after["cdc_suspects"]]
    assert kept == after["cdc_suspects"]
    assert after["domains"] == before["domains"]


def test_a_group_order_and_spelling_do_not_matter(tmp_path: Path, fixtures_dir: Path) -> None:
    one = _build(tmp_path / "a", fixtures_dir, same_clock=_GROUP)
    two = _build(
        tmp_path / "b",
        fixtures_dir,
        same_clock=[[" core_clk", "clk_i", "clk_i"], [], ["core_clk", "clk_i"]],
    )
    assert one == two


def test_a_group_of_unrelated_clocks_hides_nothing_else(tmp_path: Path, fixtures_dir: Path) -> None:
    """A group naming one domain, or nothing, hides nothing and still says
    what it matched."""
    before = _build(tmp_path / "before", fixtures_dir)
    after = _build(
        tmp_path / "after", fixtures_dir, same_clock=[["aux_clk_i"], ["no_such_clk", "u_x/y"]]
    )
    unmatched = ["unmatched_name_count", "unmatched_names"]
    assert {k: v for k, v in after.items() if k not in [*_KEYS, *unmatched]} == before
    assert "same_clock_suppressed_count" not in after
    assert after["same_clock"] == [
        {"clocks": ["aux_clk_i"], "domain_count": 1, "domains": ["aux_clk_i"]},
        {"clocks": ["no_such_clk", "u_x/y"], "domain_count": 0},
    ]
    # The names that match no net are named (#254), last.
    assert list(after)[-2:] == unmatched
    assert [r["name"] for r in after["unmatched_names"]] == ["no_such_clk", "u_x/y"]


def test_groups_sharing_a_clock_are_one_domain(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(
        tmp_path, fixtures_dir, same_clock=[["clk_i", "core_clk"], ["aux_clk_i", "core_clk"]]
    )
    assert payload["cdc_suspect_count"] == 0
    assert payload["same_clock_suppressed_count"] == 5


def test_an_sdc_declaration_keeps_precedence(tmp_path: Path, fixtures_dir: Path) -> None:
    """A crossing an SDC exception declares safe stays in ``cdc_suppressed``."""
    sdc = (
        "create_clock -name ck -period 10 [get_ports clk_i]\n"
        "create_clock -name aux -period 7 [get_ports aux_clk_i]\n"
        "set_clock_groups -asynchronous -group {ck} -group {aux}\n"
    )
    same = [["clk_i", "aux_clk_i"]]
    before = _build(tmp_path / "before", fixtures_dir, sdc=sdc, async_groups="all")
    after = _build(tmp_path / "after", fixtures_dir, sdc=sdc, same_clock=same, async_groups="all")
    assert before["cdc_suppressed_count"] >= 1
    assert after["cdc_suppressed"] == before["cdc_suppressed"]
    assert after["cdc_suspects"] == before["cdc_suspects"]
    assert "same_clock_suppressed_count" not in after
    # By default (#276) the clock groups declare safe only the synchronized
    # crossings; the unsynchronized ones they flag are left to `same_clock`.
    before = _build(tmp_path / "before2", fixtures_dir, sdc=sdc)
    after = _build(tmp_path / "after2", fixtures_dir, sdc=sdc, same_clock=same)
    flagged = [s for s in before["cdc_suspects"] if s.get("declared_async")]
    assert flagged
    assert after["cdc_suppressed"] == before["cdc_suppressed"]
    assert not [s for s in after["cdc_suspects"] if s.get("declared_async")]
    assert after["same_clock_suppressed_count"] >= sum(s["occurrence_count"] for s in flagged)


# -- per instance path ---------------------------------------------------------


@pytest.mark.parametrize(
    ("group", "left"),
    [
        # The path names u_mux_a's copy of the mux output only.
        (["clk_a_i", "u_mux_a/clk_o"], [("b_q", "clk_b_i", "mux_b_clk")]),
        (["clk_b_i", "u_mux_b.clk_o"], [("a_q", "clk_a_i", "mux_a_clk")]),
        # A path that only names u_mux_b's copy hides nothing on the a side.
        (
            ["clk_a_i", "u_mux_b/clk_o"],
            [("a_q", "clk_a_i", "mux_a_clk"), ("b_q", "clk_b_i", "mux_b_clk")],
        ),
        # A bare name or a glob over both instances names both copies.
        (["clk_a_i", "clk_b_i", "clk_o"], []),
        (["clk_a_i", "clk_b_i", "u_mux_*/clk_o"], []),
    ],
)
def test_a_pattern_path_names_one_instance(
    tmp_path: Path, fixtures_dir: Path, group: list[str], left: list[tuple[str, str, str]]
) -> None:
    payload = _build(tmp_path, fixtures_dir, _TWO_MUX, same_clock=[group])
    assert _pairs(payload) == left
    assert payload.get("same_clock_suppressed_count", 0) == 2 - len(left)


# -- config, storage and update ------------------------------------------------


def test_config_reads_same_clock(tmp_path: Path) -> None:
    (tmp_path / "hdl-kgraph.toml").write_text(
        '[cdc]\nsame_clock = [["u_pll/core_clk", "clk_i"], ["b", "a"]]\n'
    )
    config = BuildConfig.load(tmp_path / "hdl-kgraph.toml")
    assert config.cdc_same_clock == [["u_pll/core_clk", "clk_i"], ["b", "a"]]
    assert not config.warnings
    assert resolve_build_options(config).same_clock == [["a", "b"], ["clk_i", "u_pll/core_clk"]]


@pytest.mark.parametrize(
    "value",
    ['["clk_i", "core_clk"]', '[["clk_i", 1]]', "[[]]", '"clk_i"', '[["clk_i"], "x"]'],
)
def test_config_rejects_a_malformed_same_clock(tmp_path: Path, value: str) -> None:
    (tmp_path / "hdl-kgraph.toml").write_text(f"[cdc]\nsame_clock = {value}\n")
    with pytest.raises(ConfigError, match=r"\[cdc\]\.same_clock"):
        BuildConfig.load(tmp_path / "hdl-kgraph.toml")


def test_the_groups_are_stored_with_the_build(tmp_path: Path, fixtures_dir: Path) -> None:
    _build(tmp_path, fixtures_dir, same_clock=[["core_clk", "clk_i"]])
    with SqliteStore(default_db_path(tmp_path))._connect() as conn:
        assert configured_same_clock(conn) == _GROUP


def test_a_same_clock_change_recomputes_without_a_rebuild(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    before = _build(tmp_path, fixtures_dir)
    report = run_update(tmp_path, options=BuildOptions(same_clock=_GROUP))
    assert not report.up_to_date
    assert report.full_rebuild_reason is None
    assert report.build is not None and report.build.reused_files == report.build.parsed_files
    after = json.loads(SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains") or "")
    assert after["same_clock_suppressed_count"] == 3
    # Unchanged again: nothing to do.
    assert run_update(tmp_path, options=BuildOptions(same_clock=_GROUP)).up_to_date
    # Back to none: the first payload again.
    run_update(tmp_path, options=BuildOptions())
    assert json.loads(SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains")) == (
        before
    )


def test_the_cli_reads_the_config_and_notes_what_it_hides(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    from click.testing import CliRunner

    from hdl_kgraph.cli.main import main

    (tmp_path / "design.sv").write_text((fixtures_dir / _SV).read_text())
    (tmp_path / "hdl-kgraph.toml").write_text('[cdc]\nsame_clock = [["core_clk", "clk_i"]]\n')
    result = CliRunner().invoke(main, ["build", str(tmp_path)])
    assert result.exit_code == 0, result.output
    db = default_db_path(tmp_path)
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert result.output.startswith(
        "note: 3 crossing(s) NOT listed: between clocks [cdc] same_clock declares one "
        "domain (clk_i = core_clk)."
    )
    # Editing only the config: `update` applies it, without a re-parse.
    (tmp_path / "hdl-kgraph.toml").write_text("[cdc]\n")
    result = CliRunner().invoke(main, ["update", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "up to date" not in result.output
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    assert payload["cdc_suspect_count"] == 5
    assert not any(key in payload for key in _KEYS)


# -- #251: the documented PLL-stub example -------------------------------------

_PLL_SV = "same_clock_pll/pll_stub_soc.sv"
_DOCS = Path(__file__).resolve().parents[1] / "docs" / "usage"


def _documented_pll_config() -> str:
    """The ``toml`` block of analyses.md's PLL-stub example, dedented."""
    text = (_DOCS / "analyses.md").read_text()
    blocks = [
        textwrap.dedent(body)
        for indent, body in re.findall(r"^( *)```toml\n(.*?)^\1```", text, re.M | re.S)
    ]
    found = [b for b in blocks if "u_pll_sub/ref_clk_o" in b]
    assert len(found) == 1, found
    return found[0]


def test_the_documented_pll_stub_example_holds(tmp_path: Path, fixtures_dir: Path) -> None:
    """The analyses.md example config, as written, on a fixture in the shape
    it describes: every crossing between the reference port, the scan-muxed
    reference and the stub's output goes, the undeclared clock stays."""
    (tmp_path / "hdl-kgraph.toml").write_text(_documented_pll_config())
    config = BuildConfig.load(tmp_path / "hdl-kgraph.toml")
    assert not config.warnings
    groups = config.cdc_same_clock
    assert groups == [["clk_i", "u_pll_sub/ref_clk_o", "u_pll_sub/core_clk"]]
    # build-inputs.md quotes the same group.
    assert f"same_clock = {json.dumps(groups)}" in (_DOCS / "build-inputs.md").read_text()

    before = _build(tmp_path / "before", fixtures_dir, _PLL_SV)
    assert sorted(_pairs(before)) == [
        ("core_q", "core_clk", "out_clk_o"),
        ("core_q", "core_clk", "tck_i"),
        ("core_rst_n", "out_clk_o", "core_clk"),
        ("in_q", "clk_i", "core_clk"),
        ("locked_o", "out_clk_o", "clk_i"),
        ("ref_q", "out_clk_o", "clk_i"),
    ]
    assert before["rdc_count"] == 1  # the core reset, released on the reference

    after = _build(tmp_path / "after", fixtures_dir, _PLL_SV, same_clock=groups)
    assert _pairs(after) == [("core_q", "core_clk", "tck_i")]
    assert after["same_clock_suppressed_count"] == 5
    assert after["rdc_same_clock_suppressed_count"] == 1
    assert "rdc_count" not in after
    assert after["same_clock"] == [
        {
            "clocks": ["clk_i", "u_pll_sub/core_clk", "u_pll_sub/ref_clk_o"],
            "domain_count": 3,
            "domains": ["clk_i", "core_clk", "out_clk_o"],
        }
    ]


def test_without_the_reference_its_crossings_stay(tmp_path: Path, fixtures_dir: Path) -> None:
    """The #248 group alone (the core clock, not the PLL's reference output)
    leaves every crossing to and from the scan-muxed reference."""
    payload = _build(tmp_path, fixtures_dir, _PLL_SV, same_clock=[["clk_i", "u_pll_sub/core_clk"]])
    assert sorted(_pairs(payload)) == [
        ("core_q", "core_clk", "out_clk_o"),
        ("core_q", "core_clk", "tck_i"),
        ("core_rst_n", "out_clk_o", "core_clk"),
        ("locked_o", "out_clk_o", "clk_i"),
        ("ref_q", "out_clk_o", "clk_i"),
    ]
    assert payload["same_clock_suppressed_count"] == 1
    assert payload["rdc_count"] == 1
