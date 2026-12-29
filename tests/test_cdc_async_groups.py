"""``[cdc] async_groups``: what SDC clock groups suppress (#276).

``set_clock_groups -asynchronous`` (or ``-exclusive``) and a clock-to-clock
``set_false_path`` tell a timing tool not to time the paths between two
clocks. A CDC review reads them the other way: the clocks are asynchronous,
so every crossing between them needs a synchronizer. By default
(``"synchronized"``) such a declaration suppresses only the crossings with a
recognized synchronizer; an unsynchronized one (an unsafe
``multi_bit_n_flop`` included) stays listed, flagged ``declared_async``. A
``set_false_path`` on an object or endpoint is a deliberate waiver and still
suppresses everything it covers. ``"all"`` restores the behaviour before
#276, byte for byte.
"""

from __future__ import annotations

import json
import sqlite3
import textwrap
from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildConfig, BuildOptions, ConfigError, resolve_build_options
from hdl_kgraph.graph import summary
from hdl_kgraph.merge import run_merge
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, configured_async_groups

_DIR = "async_groups"


#: The CDC entry keys #824 appends after every earlier one.
_REGISTER_KEYS = frozenset(
    {
        "source_registers",
        "source_register_count",
        "destination_registers",
        "destination_register_count",
    }
)


def _without_registers(stored: str) -> str:
    """*stored* without the #824 keys, which ``expected_all.json`` (the payload of
    before #276) predates; every other byte is compared."""
    payload = json.loads(stored)
    for key in ("cdc_suspects", "cdc_suppressed"):
        payload[key] = [
            {k: v for k, v in e.items() if k not in _REGISTER_KEYS} for e in payload[key]
        ]
    return json.dumps(payload)


def _root(tmp_path: Path, fixtures_dir: Path, sdc: str | None = None) -> Path:
    root = tmp_path / "design"
    root.mkdir(parents=True, exist_ok=True)
    (root / "async_groups.sv").write_text((fixtures_dir / _DIR / "async_groups.sv").read_text())
    text = (fixtures_dir / _DIR / "async_groups.sdc").read_text() if sdc is None else sdc
    (root / "async_groups.sdc").write_text(text)
    return root


def _build(root: Path, async_groups: str = "synchronized") -> str:
    """Build *root*; the stored ``clock_domains`` payload text, checked
    against the NetworkX oracle and the SQL fallback (which reads the mode
    from the database's meta)."""
    run_build(root, options=BuildOptions(async_groups=async_groups))
    db = default_db_path(root)
    stored = SqliteStore(db).load_summary("clock_domains")
    assert stored is not None
    graph, _f, _m = SqliteStore(db).load()
    assert json.loads(stored) == summary.clock_summary(graph, async_groups=async_groups)
    with sqlite3.connect(db) as conn:
        assert configured_async_groups(conn) == async_groups
        assert clock_summary_sql(conn) == json.loads(stored)  # NetworkX / SQL parity
    return stored


def _names(entries: list[dict]) -> dict[str, bool]:
    """signal -> ``declared_async`` of a CDC list."""
    return {e["signal_name"]: e.get("declared_async", False) for e in entries}


def test_unsynchronized_crossings_stay_listed(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = json.loads(_build(_root(tmp_path, fixtures_dir)))
    # The 2-flop synchronizer and the endpoint waiver stay suppressed.
    assert _names(payload["cdc_suppressed"]) == {"flag_q": False, "waived_q": False}
    assert all(e["declared_safe"] for e in payload["cdc_suppressed"])
    # The raw crossing and the unsafe multi-bit one are listed, flagged.
    assert _names(payload["cdc_suspects"]) == {"raw_q": True, "bus_q": True}
    assert (payload["cdc_suspect_count"], payload["unsynchronized_count"]) == (2, 2)
    assert payload["cdc_suppressed_count"] == 2
    for entry in payload["cdc_suspects"]:
        assert "declared_safe" not in entry  # false: absent (#207)
        # Appended last, before the #824 registers, which came later.
        assert [k for k in entry if k not in _REGISTER_KEYS][-1] == "declared_async"
    bus = next(e for e in payload["cdc_suspects"] if e["signal_name"] == "bus_q")
    assert bus["synchronizer"]["kind"] == "multi_bit_n_flop"


def test_all_restores_the_payload_byte_for_byte(tmp_path: Path, fixtures_dir: Path) -> None:
    """``expected_all.json`` is the payload the build stored before #276."""
    stored = _without_registers(_build(_root(tmp_path, fixtures_dir), async_groups="all"))
    expected = (fixtures_dir / _DIR / "expected_all.json").read_text().rstrip("\n")
    assert stored == expected
    assert "declared_async" not in stored


def test_without_sdc_nothing_is_flagged(tmp_path: Path, fixtures_dir: Path) -> None:
    sdc = "create_clock -name clk_a -period 10.0 [get_ports clk_a]\n"
    payload = json.loads(_build(_root(tmp_path, fixtures_dir, sdc=sdc)))
    assert _names(payload["cdc_suspects"]) == {
        "raw_q": False,
        "bus_q": False,
        "waived_q": False,
        "flag_q": False,
    }
    assert payload["cdc_suppressed_count"] == 0


@pytest.mark.parametrize(
    ("line", "listed"),
    [
        # A clock-to-clock false path is domain-level, like clock groups.
        (
            "set_false_path -from [get_clocks clk_a] -to [get_clocks clk_b]\n",
            {"raw_q": True, "bus_q": True, "waived_q": True},
        ),
        # The reverse direction does not cover clk_a -> clk_b.
        (
            "set_false_path -from [get_clocks clk_b] -to [get_clocks clk_a]\n",
            {"raw_q": False, "bus_q": False, "waived_q": False, "flag_q": False},
        ),
        # Exclusive groups read like asynchronous ones (#238).
        (
            "set_clock_groups -logically_exclusive -group {clk_a} -group {clk_b}\n",
            {"raw_q": True, "bus_q": True, "waived_q": True},
        ),
        # A bare -asynchronous declares every clock asynchronous.
        ("set_clock_groups -asynchronous\n", {"raw_q": True, "bus_q": True, "waived_q": True}),
    ],
    ids=["clock-false-path", "reverse", "exclusive", "bare"],
)
def test_domain_level_declarations(
    tmp_path: Path, fixtures_dir: Path, line: str, listed: dict[str, bool]
) -> None:
    sdc = (
        "create_clock -name clk_a -period 10.0 [get_ports clk_a]\n"
        "create_clock -name clk_b -period 7.0 [get_ports clk_b]\n" + line
    )
    payload = json.loads(_build(_root(tmp_path, fixtures_dir, sdc=sdc)))
    assert _names(payload["cdc_suspects"]) == listed


def test_ifdef_alternatives_synchronized_in_the_selected_branch_stay_suppressed(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """Both-branches mode (#193): an alternative crossing the selected branch
    synchronizes is not counted as unsynchronized, so the groups suppress it."""
    root = tmp_path / "design"
    root.mkdir()
    (root / "br.sv").write_text((fixtures_dir / "cdc_branch_sync.sv").read_text())
    (root / "br.sdc").write_text(
        "create_clock -name clk_a -period 10.0 [get_ports clk_a]\n"
        "create_clock -name clk_b -period 7.0 [get_ports clk_b]\n"
        "set_clock_groups -asynchronous -group {clk_a} -group {clk_b}\n"
    )
    payload = json.loads(_build(root))
    # Only the raw capture in br_top (the net goes by d_i, its alias root).
    (raw,) = payload["cdc_suspects"]
    assert (raw["signal_name"], raw["declared_async"]) == ("d_i", True)
    assert raw["reader_id"].endswith("br_top.always@45")
    assert payload["conditional_excluded_count"] == 0
    suppressed = payload["cdc_suppressed"]
    assert {bool(e.get("conditional")) for e in suppressed} == {True, False}
    assert not [e for e in suppressed if "declared_async" in e]


def test_endpoint_false_path_waives_an_unsynchronized_crossing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """An object waiver wins over the domain-level rule, with or without groups."""
    sdc = (
        "create_clock -name clk_a -period 10.0 [get_ports clk_a]\n"
        "create_clock -name clk_b -period 7.0 [get_ports clk_b]\n"
        "set_false_path -to [get_nets raw_q]\n"
    )
    payload = json.loads(_build(_root(tmp_path, fixtures_dir, sdc=sdc)))
    assert _names(payload["cdc_suppressed"]) == {"raw_q": False}
    assert "raw_q" not in _names(payload["cdc_suspects"])


def test_query_cdc_shows_the_flag(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    _build(root)
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(root))])
    assert out.exit_code == 0, out.output
    flagged = [line for line in out.output.splitlines() if "[SDC: declared async]" in line]
    assert len(flagged) == 2
    assert all("UNSYNCHRONIZED" in line for line in flagged)


def test_query_rdc_shows_the_flag(tmp_path: Path, fixtures_dir: Path) -> None:
    root = tmp_path / "rdc"
    root.mkdir()
    for name in ("sdc_top.sv", "sdc_top.sdc"):
        (root / name).write_text((fixtures_dir / "rdc_sync" / name).read_text())
    run_build(root)
    out = CliRunner().invoke(main, ["query", "rdc", "--db", str(default_db_path(root))])
    assert out.exit_code == 0, out.output
    assert "UNSYNCHRONIZED(no_synchronizer) [SDC: declared async]  clk_a, clk_c, clk_e -> " in (
        out.output
    )


# -- config ---------------------------------------------------------------------


def test_config_reads_async_groups(tmp_path: Path) -> None:
    path = tmp_path / "hdl-kgraph.toml"
    path.write_text('[cdc]\nasync_groups = "all"\n')
    config = BuildConfig.load(path)
    assert not config.warnings
    assert resolve_build_options(config).async_groups == "all"
    path.write_text("[cdc]\n")
    assert resolve_build_options(BuildConfig.load(path)).async_groups == "synchronized"


@pytest.mark.parametrize("value", ['"none"', "true", '["all"]'])
def test_config_rejects_other_values(tmp_path: Path, value: str) -> None:
    path = tmp_path / "hdl-kgraph.toml"
    path.write_text(f"[cdc]\nasync_groups = {value}\n")
    with pytest.raises(ConfigError, match=r"\[cdc\]\.async_groups must be one of"):
        BuildConfig.load(path)


def test_unknown_meta_value_reads_as_the_default(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    _build(root)
    db = default_db_path(root)
    with sqlite3.connect(db) as conn:
        conn.execute("DELETE FROM meta WHERE key = 'cdc_async_groups'")
        assert configured_async_groups(conn) == "synchronized"
        conn.execute("INSERT INTO meta (key, value) VALUES ('cdc_async_groups', '\"odd\"')")
        assert configured_async_groups(conn) == "synchronized"


# -- update and merge -------------------------------------------------------------


@pytest.mark.parametrize(("before", "after"), [("synchronized", "all"), ("all", "synchronized")])
@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_update_recomputes_on_a_mode_change(
    tmp_path: Path, fixtures_dir: Path, before: str, after: str, bounded: bool
) -> None:
    """A mode change alone re-runs the summaries; update == build."""
    root = _root(tmp_path, fixtures_dir)
    run_build(root, options=BuildOptions(async_groups=before))
    report = run_update(root, options=BuildOptions(async_groups=after, bounded_link=bounded))
    assert not report.up_to_date
    updated = SqliteStore(default_db_path(root)).load_summary("clock_domains")
    assert updated == _build(root, async_groups=after)
    again = run_update(root, options=BuildOptions(async_groups=after, bounded_link=bounded))
    assert again.up_to_date


def test_merge_carries_the_mode(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    src, out = tmp_path / "a.db", tmp_path / "out.db"
    run_build(root, db_path=src, options=BuildOptions(async_groups="all"))
    report = run_merge([src], out)
    assert not report.warnings
    assert SqliteStore(out).load_meta()["cdc_async_groups"] == '"all"'
    built = SqliteStore(src).load_summary("clock_domains")
    assert SqliteStore(out).load_summary("clock_domains") == built
    with sqlite3.connect(out) as conn:
        assert json.dumps(clock_summary_sql(conn)) == built


def test_merge_of_differing_modes_warns(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    db0, db1, out = tmp_path / "p0.db", tmp_path / "p1.db", tmp_path / "out.db"
    run_build(root, db_path=db0, options=BuildOptions(async_groups="all"))
    run_build(root, db_path=db1)
    report = run_merge([db0, db1], out)
    assert len(report.warnings) == 1
    assert "different [cdc] async_groups" in report.warnings[0]
    assert SqliteStore(out).load_meta()["cdc_async_groups"] == '"synchronized"'
    assert SqliteStore(out).load_summary("clock_domains") == SqliteStore(db1).load_summary(
        "clock_domains"
    )


def test_merge_config_sets_the_mode(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _root(tmp_path, fixtures_dir)
    src, out = tmp_path / "a.db", tmp_path / "out.db"
    run_build(root, db_path=src)
    config = tmp_path / "merge.toml"
    config.write_text(textwrap.dedent('[cdc]\nasync_groups = "all"\n'))
    result = CliRunner().invoke(
        main, ["merge", str(src), "--db", str(out), "--config", str(config)]
    )
    assert result.exit_code == 0, result.output
    assert SqliteStore(out).load_meta()["cdc_async_groups"] == '"all"'
    stored = _without_registers(SqliteStore(out).load_summary("clock_domains") or "")
    expected = (fixtures_dir / _DIR / "expected_all.json").read_text().rstrip("\n")
    assert stored == expected
