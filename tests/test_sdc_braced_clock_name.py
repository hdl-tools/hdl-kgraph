"""``create_clock -name {clk_b}`` names the clock ``clk_b`` (#531).

Pass 1 stored the word as written, so the CLOCK node was called ``{clk_b}`` and
no ``get_clocks`` could name it: a ``set_false_path`` said so, and a
``set_clock_groups`` had no effect without a word. Tcl takes the braces, the
quotes and the backslashes out, of the name as of the ``get_clocks`` pattern.
A ``set_clock_groups`` object that names no clock is said now.
NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.parser.tcl import UpfParser
from hdl_kgraph.pipeline import (
    CDC_READING,
    CDC_READING_META,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_braced_clock_name"
_CA = "create_clock -name a -period 5 [get_ports ca]\n"


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _built(root: Path, fixtures: Path, sdc: str) -> tuple[dict[str, Any], list[str]]:
    shutil.copy(fixtures / _DIR / "base.sv", root)
    (root / "c.sdc").write_text(sdc)
    report = run_build(root)
    return _payload(root), [w for w in report.warnings if "SDC" in w]


def _clocks(root: Path) -> list[str]:
    graph, _f, _m = SqliteStore(default_db_path(root)).load()
    return sorted(d["name"] for _n, d in graph.nodes(data=True) if d["kind"] is NodeKind.CLOCK)


def _verdict(payload: dict[str, Any]) -> str:
    """What the SDC says of the crossing on a_q."""
    if any(e["signal_name"] == "a_q" for e in payload.get("cdc_suppressed", [])):
        return "waived"
    (entry,) = [e for e in payload["cdc_suspects"] if e["signal_name"] == "a_q"]
    return "async" if entry.get("declared_async") else "listed"


@pytest.mark.parametrize(
    ("name", "stored", "pattern"),
    [
        ("{clk_b}", "clk_b", "clk_b"),
        ("{clk_b}", "clk_b", "{clk_b}"),
        ("{clk_b}", "clk_b", '"clk_b"'),
        ('"clk_b"', "clk_b", "clk_b"),
        ("clk_b", "clk_b", '"clk_b"'),
        ("{b[0]}", "b[0]", "{b[0]}"),
        ('"b\\[0\\]"', "b[0]", "{b[0]}"),
        ("b\\[0\\]", "b[0]", "{b[0]}"),
        ("{b[0]}", "b[0]", "b\\[0\\]"),
        ("{b[0]}", "b[0]", '"b\\[0\\]"'),
        ("{b[0]}", "b[0]", "{b\\[0\\]}"),
        # Read before, too.
        ("clk_b", "clk_b", "clk_b"),
        ("clk_b", "clk_b", "{clk_b}"),
    ],
)
def test_the_name_without_its_quoting(
    tmp_path: Path, fixtures_dir: Path, name: str, stored: str, pattern: str
) -> None:
    clock = f"{_CA}create_clock -name {name} -period 7 [get_ports cb]\n"
    for line, verdict in (
        ("set_clock_groups -asynchronous -group [get_clocks a] -group [get_clocks {}]", "async"),
        ("set_clock_groups -asynchronous -group a -group {}", "async"),
        ("set_false_path -through [get_nets a_q] -to [get_clocks {}]", "waived"),
    ):
        sdc = clock + line.replace("{}", pattern) + "\n"
        payload, warnings = _built(tmp_path, fixtures_dir, sdc)
        assert (_verdict(payload), warnings) == (verdict, [])
        assert _clocks(tmp_path) == ["a", stored]


@pytest.mark.parametrize("group", ["{a {b[0]}}", '"a b\\[0\\]"', "[get_clocks {a {b[0]}}]"])
def test_a_list_of_names(tmp_path: Path, fixtures_dir: Path, group: str) -> None:
    sdc = (
        f"{_CA}create_clock -name {{b[0]}} -period 7 [get_ports cb]\n"
        f"create_clock -name c -period 3 [get_nets div]\n"
        f"set_clock_groups -asynchronous -group {group} -group c\n"
    )
    payload, warnings = _built(tmp_path, fixtures_dir, sdc)
    declared = {e["signal_name"] for e in payload["cdc_suspects"] if e.get("declared_async")}
    assert (_verdict(payload), declared, warnings) == ("listed", {"q"}, [])


def test_a_clock_named_by_its_port(tmp_path: Path, fixtures_dir: Path) -> None:
    sdc = f"{_CA}create_clock -period 7 [get_ports cb]\nset_clock_groups -async -group a -group cb"
    payload, warnings = _built(tmp_path, fixtures_dir, sdc + "\n")
    assert (_verdict(payload), warnings) == ("async", [])


def test_a_master_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    """``-master_clock {clk_a}`` and ``-name {d[1]}`` of a generated clock."""
    payload, warnings = _built(
        tmp_path, fixtures_dir, (fixtures_dir / _DIR / "groups.sdc").read_text()
    )
    assert _clocks(tmp_path) == ["b[0]", "clk_a", "d[1]"]
    assert (_verdict(payload), warnings) == ("async", [])


@pytest.mark.parametrize(
    ("groups", "name", "said", "row"),
    [
        ("-group [get_clocks a] -group [get_clocks clk_x]", "clk_x", "names no clock", {}),
        ("-group a -group {b[1]}", "b[1]", "names no clock", {}),
        (
            "-group a -group [get_clocks {b*}]",
            "b*",
            "is a pattern, which is not read in a group: name the clocks it matches (b b2)",
            {"matches": ["b", "b2"]},
        ),
    ],
)
def test_a_group_object_that_names_no_clock_is_said(
    tmp_path: Path, fixtures_dir: Path, groups: str, name: str, said: str, row: dict[str, Any]
) -> None:
    clock = f"{_CA}create_clock -name b -period 7 [get_ports cb]\ncreate_clock -name b2 -period 9\n"
    payload, warnings = _built(
        tmp_path, fixtures_dir, f"{clock}set_clock_groups -asynchronous {groups}\n"
    )
    assert _verdict(payload) == "listed"
    assert payload["unmatched_names"] == [
        {"source": "set_clock_groups", "name": name, "file": "c.sdc", "line": 4, **row}
    ]
    assert warnings == [
        f"SDC set_clock_groups object {name!r} (c.sdc:4) {said}; it declares nothing"
    ]
    shown = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert f"note: set_clock_groups declares nothing for: {name} (c.sdc:4; {said})." in shown.output


@pytest.mark.parametrize(
    "line",
    [
        "set_clock_groups -asynchronous",
        "set_clock_groups -group a -group clk_x",
        "if {[llength [get_ports -quiet nope]] > 0} {\n"
        "  set_clock_groups -asynchronous -group a -group clk_x\n}",
    ],
)
def test_a_command_that_declares_nothing_anyway(
    tmp_path: Path, fixtures_dir: Path, line: str
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, f"{_CA}{line}\n")
    assert [
        u for u in payload.get("unmatched_names", []) if u["source"] == "set_clock_groups"
    ] == []
    assert not [w for w in warnings if "set_clock_groups" in w]


@pytest.mark.parametrize("create", ["PD_A", "{PD_A}", '"PD_A"'])
@pytest.mark.parametrize("use", ["PD_A", "{PD_A}", '"PD_A"'])
def test_a_power_domain(create: str, use: str) -> None:
    text = (
        f"create_power_domain {create} -elements {{u_a}}\n"
        f"set_isolation iso -domain {use} -clamp_value 0\n"
    )
    (domain,) = [
        n for n in UpfParser().parse(Path("p.upf"), text).nodes if n.kind is NodeKind.POWER_DOMAIN
    ]
    assert domain.name == "PD_A"
    assert [s["name"] for s in domain.attrs["strategies"]] == ["iso"]


# -- update --------------------------------------------------------------------


def _older(root: Path, sql: str = "") -> None:
    """Make the database at *root* one from before #531."""
    with closing(sqlite3.connect(default_db_path(root))) as conn, conn:
        conn.execute("UPDATE meta SET value = 'top-level-names' WHERE key = ?", (CDC_READING_META,))
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )
        if sql:
            conn.execute(sql)


@pytest.mark.parametrize(
    ("name", "group", "reparsed", "verdict"),
    [
        ("{clk_b}", "clk_b", {"c.sdc": "clock and power domain names not unquoted"}, "async"),
        ("clk_b", '"clk_b"', {"c.sdc": "clock and power domain names not unquoted"}, "async"),
        ("clk_b", "clk_x", {}, "listed"),
    ],
)
def test_update_reads_the_names_again_once(
    tmp_path: Path,
    fixtures_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    group: str,
    reparsed: dict[str, str],
    verdict: str,
) -> None:
    sdc = (
        f"{_CA}create_clock \\\n  -name {name} -period 7 [get_ports cb]\n"
        f"set_clock_groups -asynchronous -group a -group {group}\n"
    )
    shutil.copy(fixtures_dir / _DIR / "base.sv", tmp_path)
    (tmp_path / "c.sdc").write_text(sdc)
    with monkeypatch.context() as patched:
        patched.setattr(clocks, "clock_group_misses", lambda *_a: [])
        run_build(tmp_path)
    _older(tmp_path, "UPDATE nodes SET name = '{clk_b}' WHERE name = 'clk_b'" if reparsed else "")
    report = run_update(tmp_path)
    assert (report.full_rebuild_reason, report.up_to_date, report.reparsed) == (
        None,
        False,
        reparsed,
    )
    payload = _payload(tmp_path)
    assert _verdict(payload) == verdict
    names = [u["name"] for u in payload.get("unmatched_names", [])]
    assert names == ([] if reparsed else ["clk_x"])
    assert SqliteStore(default_db_path(tmp_path)).load_meta()[CDC_READING_META] == CDC_READING
    assert run_update(tmp_path).up_to_date
