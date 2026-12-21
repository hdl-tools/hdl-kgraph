"""A ``-through`` net on the combinational path between the launching flop
and the crossing net (#327).

In SDC, ``-through [get_nets m1]`` covers every path that passes ``m1``. A
crossing on ``m2`` launched by ``a_q`` through ``assign m1 = ~a_q; assign m2
= m1 ^ d;`` passes ``m1``, but #314 matched a ``-through`` net only against
the crossing net and the launching register's net, so the crossing stayed
listed with no note, and a lone ``-through [get_nets m1]`` (keyed on ``m1``)
never met it either. A ``-through`` net on those combinational paths (over
continuous assigns and combinational always blocks) now matches when every
path from the launching register passes through the option's nets, and is
undecided (a ``sdc_undecided_false_path`` entry, with the warning) when only
some do, or when the walk is cut at :data:`clocks.MAX_THROUGH_STEPS`. A net
off those paths (an input that feeds the same logic, an unrelated net)
still matches nothing and says nothing; ``-through`` on the crossing net or
the launching register's net is unchanged. CDC and RDC alike, NetworkX ==
stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_through_comb"

#: The crossings of chain.sv, as ``(net, launch, capture)``.
_M2 = ("m2", "clk_a", "clk_b")  # a_q -> m1 (assign) -> m2
_C2 = ("c2", "clk_a", "clk_b")  # a_q -> c1 (always_comb) -> c2
_ALL = [_C2, _M2]
#: The crossing of reconv.sv: a_q -> p1 -> m and a_q -> p2 -> m.
_M = ("m", "clk_a", "clk_b")


def _undecided_line(lines: str) -> str:
    """The build warning for the undecided false paths on *lines* of c.sdc."""
    count = len(lines.split(", "))
    return (
        f"c.sdc: {count} set_false_path command(s) the graph cannot match to a crossing "
        f"(line {lines}): a -from or -to net is one of several nets its register process "
        "drives, a -through net is on only some of the combinational paths into the "
        "crossing net, or an instance object is a -through one or stands for flops it cannot "
        "tell from those of other instances, so the crossings they may waive stay listed"
    )


def _built(root: Path, fixtures_dir: Path, sv: str, sdc: str) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and false-path warnings of *sv* with ``clocks.sdc``
    plus *sdc*, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / sv, root / sv)
    text = (fixtures_dir / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "set_false_path" in w]


def _listed(payload: dict[str, Any]) -> list[tuple[str, str, str]]:
    """``(net, launch, capture)`` of the listed suspects, sorted."""
    return sorted(
        (e["signal_name"], e["driver_domain"], e["reader_domain"])
        for e in payload["cdc_suspects"]
        if not e.get("declared_safe")
    )


def _names(payload: dict[str, Any]) -> list[tuple[str, str]]:
    return [(r["source"], r["name"]) for r in payload.get("unmatched_names", [])]


@pytest.mark.parametrize(
    ("options", "listed"),
    [
        ("", _ALL),
        # The issue: a -through on the assign between a_q and m2.
        ("-from [get_clocks ca] -through [get_nets m1] -to [get_clocks cb]", [_C2]),
        ("-through [get_nets m1] -to [get_clocks cb]", [_C2]),
        # The issue's single option: its cover is on m1, the crossing on m2.
        ("-through [get_nets m1]", [_C2]),
        # Through a combinational always block.
        ("-from [get_clocks ca] -through [get_nets c1] -to [get_clocks cb]", [_M2]),
        ("-through [get_nets c1]", [_M2]),
        ("-through [get_nets {m1 c1}]", []),
        # The other options must still match.
        ("-from [get_clocks cb] -through [get_nets m1] -to [get_clocks cb]", _ALL),
        ("-from [get_clocks ca] -through [get_nets m1] -to [get_clocks ca]", _ALL),
        # Unchanged: the crossing net, the launching register's net.
        ("-from [get_clocks ca] -through [get_nets m2] -to [get_clocks cb]", [_C2]),
        ("-from [get_clocks ca] -through [get_nets a_q] -to [get_clocks cb]", []),
        ("-through [get_nets m2]", [_C2]),
        # A lone -through on the launching register's net: every path out of
        # a_q passes it, so the crossings past it are covered too.
        ("-through [get_nets a_q]", []),
        # Off a_q's paths: d feeds m2 and c2 from outside, o is unrelated.
        ("-from [get_clocks ca] -through [get_nets d] -to [get_clocks cb]", _ALL),
        ("-through [get_nets d]", _ALL),
        ("-from [get_clocks ca] -through [get_nets o] -to [get_clocks cb]", _ALL),
        ("-through [get_nets o]", _ALL),
    ],
    ids=[
        "none",
        "joint",
        "through-to",
        "lone",
        "joint-always-comb",
        "lone-always-comb",
        "lone-both",
        "wrong-launch",
        "wrong-capture",
        "joint-crossing-net",
        "joint-launch-net",
        "lone-crossing-net",
        "lone-launch-net",
        "joint-off-path-input",
        "lone-off-path-input",
        "joint-unrelated",
        "lone-unrelated",
    ],
)
def test_through_comb_net(
    tmp_path: Path, fixtures_dir: Path, options: str, listed: list[tuple[str, str, str]]
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "chain.sv", sdc)
    assert _listed(payload) == sorted(listed)
    assert warnings == []
    assert "unmatched_names" not in payload


@pytest.mark.parametrize(
    ("sdc", "names", "lines"),
    [
        # Only the path through p1 passes p1: the path through p2 is timed.
        (
            "set_false_path -from [get_clocks ca] -through [get_nets p1] -to [get_clocks cb]\n",
            [("sdc_undecided_false_path", "ca p1 cb")],
            "3",
        ),
        ("set_false_path -through [get_nets p1]\n", [("sdc_undecided_false_path", "p1")], "3"),
        # Each of two commands covers some of the paths: both are said.
        (
            "set_false_path -through [get_nets p1]\nset_false_path -through [get_nets p2]\n",
            [("sdc_undecided_false_path", "p1"), ("sdc_undecided_false_path", "p2")],
            "3, 4",
        ),
    ],
    ids=["joint", "lone", "two-lone"],
)
def test_reconvergent_path_is_undecided(
    tmp_path: Path, fixtures_dir: Path, sdc: str, names: list[tuple[str, str]], lines: str
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "reconv.sv", sdc)
    assert _listed(payload) == [_M]
    assert _names(payload) == names
    assert warnings == [_undecided_line(lines)]


@pytest.mark.parametrize(
    "sdc",
    [
        # One option naming both paths' nets: every path passes one.
        "set_false_path -from [get_clocks ca] -through [get_nets {p1 p2}] -to [get_clocks cb]\n",
        "set_false_path -through [get_nets {p1 p2}]\n",
    ],
    ids=["joint", "lone"],
)
def test_reconvergent_paths_all_named_are_waived(
    tmp_path: Path, fixtures_dir: Path, sdc: str
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "reconv.sv", sdc)
    assert _listed(payload) == []
    assert warnings == []
    assert "unmatched_names" not in payload


def test_reconvergent_off_path_is_not_said(tmp_path: Path, fixtures_dir: Path) -> None:
    # e feeds p2 from outside: no path from a_q passes it.
    sdc = "set_false_path -from [get_clocks ca] -through [get_nets e] -to [get_clocks cb]\n"
    payload, warnings = _built(tmp_path, fixtures_dir, "reconv.sv", sdc)
    assert _listed(payload) == [_M]
    assert warnings == []
    assert "unmatched_names" not in payload


@pytest.mark.parametrize(
    ("sdc", "listed", "names"),
    [
        # Two halves on m1 complete each other on m2's crossing too.
        (
            "set_false_path -setup -through [get_nets m1]\n"
            "set_false_path -hold -through [get_nets m1]\n",
            [_C2],
            [],
        ),
        # A half alone stays timed, said as before.
        (
            "set_false_path -setup -through [get_nets m1]\n",
            _ALL,
            [("sdc_half_false_path", "m1")],
        ),
    ],
    ids=["halves", "half"],
)
def test_through_comb_halves(
    tmp_path: Path,
    fixtures_dir: Path,
    sdc: str,
    listed: list[tuple[str, str, str]],
    names: list[tuple[str, str]],
) -> None:
    payload, _w = _built(tmp_path, fixtures_dir, "chain.sv", sdc)
    assert _listed(payload) == sorted(listed)
    assert _names(payload) == names


@pytest.mark.parametrize(
    "options",
    [
        "-from [get_clocks ca] -through [get_nets u/m1] -to [get_clocks cb]",
        "-through [get_nets u/m1]",
    ],
    ids=["joint", "lone"],
)
def test_through_comb_net_in_instance(tmp_path: Path, fixtures_dir: Path, options: str) -> None:
    sdc = f"set_false_path {options}\n"
    payload, warnings = _built(tmp_path, fixtures_dir, "hier.sv", sdc)
    assert _listed(payload) == []
    assert warnings == []


@pytest.mark.parametrize(
    ("sv", "listed", "names"),
    [
        ("chain.sv", [_C2], []),
        ("reconv.sv", [_M], [("sdc_undecided_false_path", "p1")]),
        ("hier.sv", [], []),
    ],
    ids=["chain", "reconv", "hier"],
)
def test_fixture_sdc(
    tmp_path: Path,
    fixtures_dir: Path,
    sv: str,
    listed: list[tuple[str, str, str]],
    names: list[tuple[str, str]],
) -> None:
    root = tmp_path / "r"
    root.mkdir()
    shutil.copy(fixtures_dir / _DIR / sv, root / sv)
    shutil.copy(fixtures_dir / _DIR / sv.replace(".sv", ".sdc"), root / "c.sdc")
    run_build(root, options=BuildOptions())
    payload = json.loads(SqliteStore(default_db_path(root)).load_summary("clock_domains") or "{}")
    assert _listed(payload) == listed
    assert _names(payload) == names


def test_through_comb_net_in_instance_unwaived(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, _w = _built(tmp_path, fixtures_dir, "hier.sv", "")
    assert _listed(payload) == [("y", "clk_a", "clk_b")]


def _rdc(payload: dict[str, Any]) -> list[tuple[str, ...]]:
    return [tuple(e["reset_domains"]) for e in payload.get("rdc_crossings", [])]


@pytest.mark.parametrize(
    ("options", "rdc"),
    [
        ("", [("clk_b",)]),
        # The reset tree: r_q -> r_m1 -> r_m, the reset of q.
        ("-from [get_clocks ca] -through [get_nets r_m1] -to [get_clocks cb]", []),
        ("-through [get_nets r_m1]", []),
        # Unchanged: the reset net itself.
        ("-from [get_clocks ca] -through [get_nets r_m] -to [get_clocks cb]", []),
        # Off the path: e gates the reset from outside.
        ("-from [get_clocks ca] -through [get_nets e] -to [get_clocks cb]", [("clk_b",)]),
    ],
    ids=["none", "joint", "lone", "reset-net", "off-path"],
)
def test_through_comb_net_rdc(
    tmp_path: Path, fixtures_dir: Path, options: str, rdc: list[tuple[str, ...]]
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "rdc.sv", sdc)
    assert _rdc(payload) == rdc
    assert warnings == []


@pytest.mark.parametrize(
    ("options", "listed", "names"),
    [
        # Past the bound the paths are not known (the walk stops before
        # m1): the command is said.
        (
            "-from [get_clocks ca] -through [get_nets m1] -to [get_clocks cb]",
            _ALL,
            [("sdc_undecided_false_path", "ca m1 cb")],
        ),
        ("-through [get_nets m1]", _ALL, [("sdc_undecided_false_path", "m1")]),
        # The crossing net needs no walk: m2's crossing is waived. c2's walk
        # is cut too, so whether m2 is on its paths is not known.
        (
            "-from [get_clocks ca] -through [get_nets m2] -to [get_clocks cb]",
            [_C2],
            [("sdc_undecided_false_path", "ca m2 cb")],
        ),
        # Nor does the launch net: every path leaves through it.
        ("-from [get_clocks ca] -through [get_nets a_q] -to [get_clocks cb]", [], []),
    ],
    ids=["joint", "lone", "crossing-net", "launch-net"],
)
def test_walk_bound_is_undecided(
    tmp_path: Path,
    fixtures_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    options: str,
    listed: list[tuple[str, str, str]],
    names: list[tuple[str, str]],
) -> None:
    monkeypatch.setattr(clocks, "MAX_THROUGH_STEPS", 1)
    payload, warnings = _built(tmp_path, fixtures_dir, "chain.sv", f"set_false_path {options}\n")
    assert _listed(payload) == sorted(listed)
    assert _names(payload) == names
    assert warnings == ([_undecided_line("3")] if names else [])


def _index(
    reads: dict[str, list[str]], drives: dict[str, list[str]], clocked: set[str]
) -> clocks.CdcIndex:
    readers: dict[str, list[str]] = {}
    drivers: dict[str, list[str]] = {}
    for proc, nets in reads.items():
        for n in nets:
            readers.setdefault(n, []).append(proc)
    for proc, nets in drives.items():
        for n in nets:
            drivers.setdefault(n, []).append(proc)
    return clocks.CdcIndex(
        proc_domain={p: ("clk", 1.0) for p in clocked},
        reads={p: [(n, 1.0, n) for n in nets] for p, nets in reads.items()},
        drives={p: [(n, 1.0, n) for n in nets] for p, nets in drives.items()},
        readers={k: sorted(v) for k, v in readers.items()},
        drivers={k: sorted(v) for k, v in drivers.items()},
    )


def test_comb_paths_and_states() -> None:
    # ff -> a_q; g1: m1 = ~a_q; g2: m2 = m1 ^ d; g3: x = d (feeds nothing).
    index = _index(
        {"g1": ["a_q"], "g2": ["m1", "d"], "g3": ["d"]},
        {"ff": ["a_q"], "g1": ["m1"], "g2": ["m2"], "g3": ["x"]},
        {"ff"},
    )
    cone, nets, edges, known, cut = clocks.comb_paths(index, "m2", frozenset({"a_q"}))
    assert (cone, nets, known, cut) == ({"a_q", "m1", "d"}, {"a_q", "m1"}, True, False)
    assert edges == {("a_q", "m1"), ("m1", "m2")}
    ends = clocks.crossing_ends(index, "m2", "ca", "cb", "ff", (), through=True)
    assert ends.through_nets == {"a_q", "m1"}
    state = clocks._net_state
    assert state("through", frozenset({"m1"}), ends) == clocks.MATCH
    assert state("through", frozenset({"d"}), ends) == clocks.NO_MATCH
    assert state("through", frozenset({"x"}), ends) == clocks.NO_MATCH
    # Without *through* the ends are as before #327.
    assert clocks.crossing_ends(index, "m2", "ca", "cb", "ff", ()).through_nets == frozenset()


def test_comb_paths_unresolved_is_undecided() -> None:
    # m2's logic reads only y, which no launch net reaches: the path from
    # ff is not found, so a -through in the cone cannot be decided.
    index = _index(
        {"g2": ["y"]},
        {"ff": ["a_q"], "g2": ["m2"]},
        {"ff"},
    )
    cone, nets, _e, known, cut = clocks.comb_paths(index, "m2", frozenset({"a_q"}))
    assert (cone, nets, known, cut) == ({"y"}, frozenset(), False, False)
    ends = clocks.crossing_ends(index, "m2", "ca", "cb", "ff", (), through=True)
    assert clocks._net_state("through", frozenset({"y"}), ends) == clocks.UNDECIDED
    assert clocks._net_state("through", frozenset({"a_q"}), ends) == clocks.MATCH
    assert clocks._net_state("through", frozenset({"z"}), ends) == clocks.NO_MATCH
