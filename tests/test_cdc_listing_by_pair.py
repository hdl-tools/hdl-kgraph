"""Which CDC entries a cut ``clock_domains`` list shows (#217).

``cdc_suspects`` is capped at :data:`summary.MAX_CDC_ENTRIES`. Cut by name,
one busy clock pair could fill the list and push every crossing of another
pair out. A cut list is now picked round-robin over (clock pair, reason)
groups inside each listing tier (#207), configured-top groups first (#204),
and says per group how many entries it left out (``cdc_suspects_omitted``).
Since #234 launch processes come before groups; every entry here has one
launch process, so these pin the group round-robin itself
(``test_cdc_listing_order.py`` covers several).
An uncut list is exactly what it was.
"""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build, run_update
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_SYNC = {"kind": "n_flop", "stages": 2, "confidence": 1.0, "evidence": "structure"}
_UNSAFE = {"kind": "multi_bit_n_flop", "stages": 2, "confidence": 1.0, "evidence": "structure"}


def _occurrence(name: str, pair: str = "a_clk>b_clk", **overrides: Any) -> dict[str, Any]:
    driver, reader = pair.split(">")
    base: dict[str, Any] = {
        "signal_id": f"f.sv::signal:m.{name}",
        "signal_name": name,
        "file": "f.sv",
        "line": 3,
        "driver_id": "f.sv::process:m.always@4",
        "driver_domain": driver,
        "reader_id": "f.sv::process:m.always@5",
        "reader_domain": reader,
        "confidence": 1.0,
        "declared_safe": False,
        "driver_instance": None,
        "reader_instance": None,
        "synchronizer": None,
        "unsynchronized": {"reason": "no_synchronizer", "via": None},
        "conditional": None,
        "site": None,
    }
    return base | overrides


def _scoped(name: str, clocks: tuple[str, str], configured: bool, top: str) -> dict[str, Any]:
    """A per-instance occurrence of a crossing in module ``m`` under *top*."""
    return _occurrence(
        name,
        driver_id="f.sv::process:m.always@4",
        reader_instance=f"{top}.u_m",
        site={
            "scope_id": "f.sv::module:m",
            "scope": "m",
            "driver_domain": "clk_a_i",
            "reader_domain": "clk_b_i",
            "driver_path": [],
            "reader_path": [],
        },
        placement={
            "use": [f"f.sv::module:{top}", [f"{top}.u_m"], []],
            "site": f"{top}.u_m",
            "full": f"{top}.u_m",
            "design": f"{top}.u_m",
            "configured": configured,
            "clocks": list(clocks),
        },
    )


def _payload(suspects: list[dict[str, Any]]) -> dict[str, Any]:
    return summary.assemble_clock_payload("complete", [], suspects, [], [])


def _names(payload: dict[str, Any], key: str = "cdc_suspects") -> list[str]:
    return [s["signal_name"] for s in payload[key]]


def _busy() -> list[dict[str, Any]]:
    """Ten crossings of one pair, named to sort first, and three other groups."""
    return [
        *(_occurrence(f"a{i:02}") for i in range(10)),
        _occurrence("x_other", pair="c_clk>d_clk"),
        _occurrence("y_other", pair="c_clk>d_clk"),
        _occurrence(
            "z_glitch", unsynchronized={"reason": "logic_before_sync", "via": "m.assign@9"}
        ),
        _occurrence("w_bus", synchronizer=_UNSAFE),
    ]


# -- round-robin over (clock pair, reason) groups -------------------------------


def test_every_group_is_listed_when_the_groups_fit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 4)
    payload = _payload(_busy())
    # Cut by name, the list was a00..a03. One per group, in listing order.
    assert _names(payload) == ["a00", "w_bus", "x_other", "z_glitch"]
    assert payload["cdc_suspects_truncated"] is True
    assert payload["cdc_suspects_omitted"] == {
        "a_clk -> b_clk: no_synchronizer": 9,
        "c_clk -> d_clk: no_synchronizer": 1,
    }
    # The rows and the listed entries add up to every entry.
    assert (
        len(payload["cdc_suspects"]) + sum(payload["cdc_suspects_omitted"].values())
        == (payload["cdc_group_count"])
    )


def test_rounds_take_the_next_entry_of_each_group(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 7)
    payload = _payload(_busy())
    # Round 1: a00, w_bus, x_other, z_glitch. Round 2: a01, y_other (the
    # others are exhausted). Round 3: a02. In listing (name) order.
    assert _names(payload) == ["a00", "a01", "a02", "w_bus", "x_other", "y_other", "z_glitch"]
    assert payload["cdc_suspects_omitted"] == {"a_clk -> b_clk: no_synchronizer": 7}


def test_the_reason_splits_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    """The unsafe bit-by-bit synchronizer and each `why` are groups of their own."""
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 1)
    payload = _payload(_busy())
    # Groups go by pair, then reason: logic_before_sync is the first.
    assert _names(payload) == ["z_glitch"]
    assert list(payload["cdc_suspects_omitted"].items()) == [
        ("a_clk -> b_clk: multi_bit_n_flop", 1),
        ("a_clk -> b_clk: no_synchronizer", 10),
        ("c_clk -> d_clk: no_synchronizer", 2),
    ]
    # The group map is capped on its own, first groups first.
    monkeypatch.setattr(summary, "MAX_CDC_OMITTED_GROUPS", 2)
    assert list(_payload(_busy())["cdc_suspects_omitted"]) == [
        "a_clk -> b_clk: multi_bit_n_flop",
        "a_clk -> b_clk: no_synchronizer",
    ]


def test_the_tiers_keep_their_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """Synchronized and not-counted entries never displace an unsynchronized one."""
    suspects = [
        *(_occurrence(f"u{i}") for i in range(3)),
        _occurrence("a_sync", pair="c_clk>d_clk", synchronizer=_SYNC, unsynchronized=None),
        _occurrence("b_sync", pair="e_clk>f_clk", synchronizer=_SYNC, unsynchronized=None),
        _occurrence("a_alt", pair="g_clk>h_clk", conditional={"alternative": "n_flop"}),
    ]
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 2)
    assert _names(_payload(suspects)) == ["u0", "u1"]
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 4)
    payload = _payload(suspects)
    assert _names(payload) == ["u0", "u1", "u2", "a_sync"]
    # Only unsynchronized entries are broken down; none was left out here.
    assert payload["cdc_suspects_truncated"] is True
    assert "cdc_suspects_omitted" not in payload
    assert payload["cdc_group_count"] - payload["unsynchronized_group_count"] == 3


def test_configured_top_groups_go_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """#204: a testbench pair sorting first by name cannot take the slot."""
    suspects = [
        _scoped("a_tb", ("aa_tb.clk_x", "aa_tb.clk_y"), configured=False, top="aa_tb"),
        _scoped("z_soc", ("soc.core_clk", "soc.cpu_clk"), configured=True, top="soc"),
        _occurrence("m_plain", pair="p_clk>q_clk"),
    ]
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 1)
    payload = _payload(suspects)
    assert _names(payload) == ["z_soc"]
    assert payload["cdc_suspects"][0]["clock_pairs"] == {"soc.core_clk -> soc.cpu_clk": 1}
    assert list(payload["cdc_suspects_omitted"]) == [
        "aa_tb.clk_x -> aa_tb.clk_y: no_synchronizer",
        "p_clk -> q_clk: no_synchronizer",
    ]
    # With no configured top, by pair name.
    for s in suspects:
        if s.get("placement"):
            s["placement"]["configured"] = False
    assert _names(_payload(suspects)) == ["a_tb"]


def test_a_cut_list_is_input_order_free(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 5)
    occurrences = [o | {"reader_instance": f"t{i}.u"} for o in _busy() for i in range(3)]
    expected = _payload(occurrences)
    assert expected["cdc_suspects_truncated"] is True
    for seed in range(5):
        shuffled = list(occurrences)
        random.Random(seed).shuffle(shuffled)
        assert _payload(shuffled) == expected


def test_a_cut_suppressed_list_is_picked_the_same_way(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 2)
    payload = _payload([o | {"declared_safe": True} for o in _busy()])
    assert _names(payload, "cdc_suppressed") == ["w_bus", "z_glitch"]
    assert payload["cdc_suppressed_truncated"] is True
    assert sum(payload["cdc_suppressed_omitted"].values()) == len(_busy()) - 2
    assert "cdc_suspects_omitted" not in payload


# -- an uncut list is what it was -----------------------------------------------


def test_an_uncut_list_is_unchanged() -> None:
    suspects = _busy()
    payload = _payload(suspects)
    assert "cdc_suspects_truncated" not in payload
    assert "cdc_suspects_omitted" not in payload
    assert "cdc_suppressed_omitted" not in payload
    # Same entries in the same order as the plain listing order.
    expected = [summary.compact_suspect(g) for g in summary.group_suspects(suspects)]
    assert payload["cdc_suspects"] == expected


def test_counts_do_not_depend_on_the_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    counts = (
        "cdc_suspect_count",
        "unsynchronized_count",
        "cdc_site_count",
        "cdc_group_count",
        "unsynchronized_group_count",
        "conditional_excluded_count",
    )
    full = _payload(_busy())
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 3)
    cut = _payload(_busy())
    assert {k: cut[k] for k in counts} == {k: full[k] for k in counts}
    # Every listed entry is an entry of the full list, unchanged.
    assert all(entry in full["cdc_suspects"] for entry in cut["cdc_suspects"])


# -- both builders, update and the CLI agree -----------------------------------

_PARITY_SETS = [
    ["cdc_unsync_reason.sv", "two_clock_cdc.sv"],
    ["cdc_branch_sync.sv", "cdc_multi_top.sv", "multi_instance_clock.sv", "sync_gray_fifo.sv"],
    ["cdc_multi_top.sv", "cdc_multi_top_extra.sv"],
]


def _copy(tmp_path: Path, fixtures_dir: Path, names: list[str]) -> None:
    for name in names:
        shutil.copy(fixtures_dir / name, tmp_path / name)


@pytest.mark.parametrize("names", _PARITY_SETS, ids=lambda n: "+".join(n))
def test_sql_matches_the_oracle_on_a_cut_list(
    tmp_path: Path, fixtures_dir: Path, names: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 2)
    _copy(tmp_path, fixtures_dir, names)
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph)
    assert oracle["cdc_suspects_truncated"] is True
    assert oracle["cdc_suspects_omitted"]
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == oracle
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == oracle


def test_sql_matches_the_oracle_with_a_configured_top(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 1)
    names = ["cdc_reuse.sv", "cdc_reuse_tb.sv", "cdc_reuse_tb_fifo.sv", "cdc_multi_top.sv"]
    _copy(tmp_path, fixtures_dir, names)
    run_build(tmp_path, options=BuildOptions(top=["rp_bank", "mt_soc"]))
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    oracle = summary.clock_summary(graph, ["mt_soc", "rp_bank"])
    assert oracle["cdc_suspects_truncated"] is True
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == oracle
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == oracle


def test_update_stores_what_build_stores(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 2)
    _copy(tmp_path, fixtures_dir, _PARITY_SETS[0])
    (tmp_path / "extra.sv").write_text(
        "module extra(input logic a, output logic y);\n  assign y = a;\nendmodule\n"
    )
    run_build(tmp_path)
    built = SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains")
    assert built is not None and "cdc_suspects_omitted" in json.loads(built)
    (tmp_path / "extra.sv").write_text((tmp_path / "extra.sv").read_text() + "// touch\n")
    run_update(tmp_path, options=BuildOptions(bounded_link=True))
    assert SqliteStore(default_db_path(tmp_path)).load_summary("clock_domains") == built


def test_query_cdc_names_what_was_left_out(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(summary, "MAX_CDC_ENTRIES", 1)
    _copy(tmp_path, fixtures_dir, _PARITY_SETS[0])
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    payload = GraphQuery(db).clock_domains()
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert (
        "listing 1 crossing(s), spread over clock pairs (`query cdc --all` lists every one);"
        " not listed:" in result.output
    )
    for group, n in payload["cdc_suspects_omitted"].items():
        assert f"{n:4} x {group}" in result.output
