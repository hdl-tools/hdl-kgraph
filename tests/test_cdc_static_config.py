"""``[cdc] static``: quasi-static nets tied from the config (#237).

A design without SDC (or whose SDC lacks the DFT ties) lists its quasi-static
nets in ``hdl-kgraph.toml``. Each entry has exactly the effect of the
equivalent ``set_case_analysis 0 [get_nets <entry>]`` — same pattern rules
(but a name without a path that one net has is tied wherever that net is, for
which the SDC line needs ``-hierarchical`` since #582), same CDC and RDC
payload, byte for byte — and is stored with the build so the SQL fallback and
``update`` see the same set.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildConfig, BuildOptions, ConfigError, resolve_build_options
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, configured_static

_SV = "case_analysis/case_scan.sv"
_RDC_SV = "rdc/rdc_scan.sv"


def _payload(db: Path, options: BuildOptions) -> dict:
    """The stored clock payload, checked against the NetworkX oracle and the
    SQL fallback (which reads the list from the database)."""
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert payload == summary.clock_summary(graph, options.top, options.static)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload  # NetworkX / SQL parity
    return payload


def _build(
    root: Path,
    fixtures_dir: Path,
    sv: str = _SV,
    *,
    sdc: str | None = None,
    options: BuildOptions | None = None,
) -> str:
    """Build *sv* (plus an SDC of *sdc*) under *root*; the stored payload text."""
    options = options or BuildOptions()
    root.mkdir(parents=True, exist_ok=True)
    (root / "design.sv").write_text((fixtures_dir / sv).read_text())
    if sdc is not None:
        (root / "ties.sdc").write_text(sdc)
    run_build(root, options=options)
    db = default_db_path(root)
    _payload(db, options)
    return SqliteStore(db).load_summary("clock_domains") or ""


# -- the config entry is the SDC line ------------------------------------------


@pytest.mark.parametrize(
    ("static", "sdc"),
    [
        (["u_dft/scan_mode_o"], "set_case_analysis 0 [get_pins u_dft/scan_mode_o]\n"),
        (["u_dft/tap_scan"], "set_case_analysis 1 [get_nets u_dft/tap_scan]\n"),
        # An ambiguous bare name: only the top-level one.
        (["d"], "set_case_analysis 0 [get_nets d]\n"),
        # An ambiguous bare name on no top: none.
        (["scan_mode_o"], "set_case_analysis 0 [get_pins scan_mode_o]\n"),
        # A bare name matching one net.
        (["key_eff"], "set_case_analysis 0 [get_nets -hierarchical key_eff]\n"),
        # Globs on the path and on the leaf.
        (["u_d*/scan_mode_o"], "set_case_analysis 0 [get_pins u_d*/scan_mode_o]\n"),
        (["u_dft/scan_*"], "set_case_analysis 0 [get_pins u_dft/scan_*]\n"),
        # A bit select degrades to the net, as in SDC.
        (["u_dft/tap_scan[0]"], "set_case_analysis 0 [get_nets u_dft/tap_scan[0]]\n"),
        # A path that does not exist ties nothing.
        (["u_core/scan_mode_o"], "set_case_analysis 0 [get_pins u_core/scan_mode_o]\n"),
        # Several entries, one per object of a list.
        (
            ["u_dft/tap_scan", "d"],
            "set_case_analysis 1 [get_nets u_dft/tap_scan]\nset_case_analysis 0 [get_nets d]\n",
        ),
    ],
    ids=[
        "pin-path",
        "net-path",
        "ambiguous-top",
        "ambiguous-none",
        "unique",
        "path-glob",
        "leaf-glob",
        "bit-select",
        "wrong-path",
        "two",
    ],
)
def test_config_tie_is_byte_identical_to_the_sdc_line(
    tmp_path: Path, fixtures_dir: Path, static: list[str], sdc: str
) -> None:
    by_sdc = _build(tmp_path / "sdc", fixtures_dir, sdc=sdc)
    by_config = _build(tmp_path / "cfg", fixtures_dir, options=BuildOptions(static=static))
    if "unmatched_names" not in by_sdc:
        assert by_config == by_sdc
        return
    # A tie that resolves to no net is named (#254) by where it came from;
    # everything else is byte-identical.
    cfg, sdc_payload = json.loads(by_config), json.loads(by_sdc)
    assert [r["name"] for r in cfg.pop("unmatched_names")] == [
        r["name"] for r in sdc_payload.pop("unmatched_names")
    ]
    assert cfg == sdc_payload


def test_config_tie_hides_and_counts_like_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = json.loads(
        _build(tmp_path, fixtures_dir, options=BuildOptions(static=["u_dft/scan_mode_o"]))
    )
    assert {e["signal_name"] for e in payload["cdc_suspects"]} == {"scan_mode_i", "dbg_eff"}
    assert payload["static_nets"] == ["ca_dft.scan_mode_o"]
    assert payload["static_suppressed_count"] == 1
    assert payload["static_suppressed"] == ["ca_core.key_eff"]


def test_a_configured_top_decides_an_ambiguous_name(tmp_path: Path, fixtures_dir: Path) -> None:
    options = BuildOptions(top=["ca_dbg"], static=["scan_mode_o"])
    by_config = _build(tmp_path / "cfg", fixtures_dir, options=options)
    by_sdc = _build(
        tmp_path / "sdc",
        fixtures_dir,
        sdc="set_case_analysis 0 [get_nets scan_mode_o]\n",
        options=BuildOptions(top=["ca_dbg"]),
    )
    assert by_config == by_sdc
    assert json.loads(by_config)["static_nets"] == ["ca_dbg.scan_mode_o"]


def test_dot_separator_and_whitespace(tmp_path: Path, fixtures_dir: Path) -> None:
    """``u_dft.scan_mode_o`` is ``u_dft/scan_mode_o``."""
    dotted = _build(
        tmp_path / "dot", fixtures_dir, options=BuildOptions(static=[" u_dft.scan_mode_o "])
    )
    slashed = _build(
        tmp_path / "slash", fixtures_dir, options=BuildOptions(static=["u_dft/scan_mode_o"])
    )
    assert dotted == slashed
    assert json.loads(dotted)["static_nets"] == ["ca_dft.scan_mode_o"]


def test_config_and_sdc_ties_merge(tmp_path: Path, fixtures_dir: Path) -> None:
    both = _build(
        tmp_path / "both",
        fixtures_dir,
        sdc="set_case_analysis 0 [get_nets d]\n",
        options=BuildOptions(static=["u_dft/tap_scan", "d"]),  # `d` in both: once
    )
    sdc_only = _build(
        tmp_path / "sdc",
        fixtures_dir,
        sdc="set_case_analysis 1 [get_nets u_dft/tap_scan]\nset_case_analysis 0 [get_nets d]\n",
    )
    assert both == sdc_only
    assert json.loads(both)["static_nets"] == ["ca_dft.tap_scan", "ca_top.d"]


def test_rdc_view_honours_the_config_tie(tmp_path: Path, fixtures_dir: Path) -> None:
    """#225: a config-tied net stops the RDC walk like an SDC tie."""
    by_config = _build(
        tmp_path / "cfg",
        fixtures_dir,
        _RDC_SV,
        options=BuildOptions(static=["u_tap/scan_mode_o"]),
    )
    by_sdc = _build(
        tmp_path / "sdc",
        fixtures_dir,
        _RDC_SV,
        sdc="set_case_analysis 0 [get_pins u_tap/scan_mode_o]\n",
    )
    assert by_config == by_sdc
    payload = json.loads(by_config)
    assert payload["rdc_static_suppressed_count"] == 1
    assert "rdc_crossings" not in payload


def test_list_is_stored_with_the_build(tmp_path: Path, fixtures_dir: Path) -> None:
    _build(tmp_path, fixtures_dir, options=BuildOptions(static=["u_dft/tap_scan", "d", "d"]))
    with SqliteStore(default_db_path(tmp_path))._connect() as conn:
        assert configured_static(conn) == ["d", "u_dft/tap_scan"]  # sorted, deduplicated
        # The SQL fallback takes an explicit list over the stored one.
        assert "static_nets" not in clock_summary_sql(conn, static=[])


def test_no_list_no_keys(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = json.loads(_build(tmp_path, fixtures_dir))
    assert not any(k.startswith("static_") for k in payload)


# -- update (update == build: tests/test_incremental_equivalence.py) ----------


def test_update_with_the_same_list_is_up_to_date(tmp_path: Path, fixtures_dir: Path) -> None:
    _build(tmp_path, fixtures_dir, options=BuildOptions(static=["d", "u_dft/tap_scan"]))
    # Order does not matter.
    report = run_update(tmp_path, options=BuildOptions(static=["u_dft/tap_scan", "d"]))
    assert report.up_to_date


# -- the config file -----------------------------------------------------------


def test_config_file_parses_the_list(tmp_path: Path) -> None:
    path = tmp_path / "hdl-kgraph.toml"
    path.write_text('[cdc]\nstatic = ["u_dft_ctrl/scan_mode_o", "u_tap/*_o"]\nother = 1\n')
    config = BuildConfig.load(path)
    assert config.cdc_static == ["u_dft_ctrl/scan_mode_o", "u_tap/*_o"]
    assert config.warnings == ["unknown key [cdc].other ignored"]
    assert resolve_build_options(config).static == ["u_dft_ctrl/scan_mode_o", "u_tap/*_o"]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[cdc]\nstatic = "u_dft/scan_mode_o"\n', "[cdc].static must be a list of strings"),
        ("[cdc]\nstatic = [1]\n", "[cdc].static must be a list of strings"),
        ('cdc = "x"\n', "[cdc] must be a table"),
    ],
)
def test_config_file_rejects_a_bad_list(tmp_path: Path, text: str, message: str) -> None:
    path = tmp_path / "hdl-kgraph.toml"
    path.write_text(text)
    with pytest.raises(ConfigError, match=message.replace("[", r"\[").replace("]", r"\]")):
        BuildConfig.load(path)


def test_cli_build_reads_the_config(tmp_path: Path, fixtures_dir: Path) -> None:
    from click.testing import CliRunner

    from hdl_kgraph.cli.main import main

    (tmp_path / "design.sv").write_text((fixtures_dir / _SV).read_text())
    (tmp_path / "hdl-kgraph.toml").write_text('[cdc]\nstatic = ["u_dft/scan_mode_o"]\n')
    result = CliRunner().invoke(main, ["build", str(tmp_path)])
    assert result.exit_code == 0, result.output
    db = default_db_path(tmp_path)
    payload = _payload(db, BuildOptions(static=["u_dft/scan_mode_o"]))
    assert payload["static_nets"] == ["ca_dft.scan_mode_o"]
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert result.output.startswith(
        "note: 1 crossing(s) NOT listed: launched through a net tied by set_case_analysis "
        "or [cdc] static (ca_dft.scan_mode_o)"
    )
    # Editing only the config: `update` applies it.
    (tmp_path / "hdl-kgraph.toml").write_text("[cdc]\nstatic = []\n")
    result = CliRunner().invoke(main, ["update", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "up to date" not in result.output
    assert "static_nets" not in _payload(db, BuildOptions())


def test_config_case_refs_groups_per_pattern() -> None:
    refs = clocks.config_case_refs(
        ["a/x", "y*", "", "a/"], lambda leaf, glob: {"x": ["n1"], "y*": ["n2", "n3"]}[leaf]
    )
    assert refs == [
        ("config:cdc.static:0", "nets", "a/x", "n1", "0"),
        ("config:cdc.static:1", "nets", "y*", "n2", "0"),
        ("config:cdc.static:1", "nets", "y*", "n3", "0"),
    ]
