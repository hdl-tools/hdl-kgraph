"""A ``set_false_path`` naming clocks on one side only (#315).

``set_false_path -from [get_clocks a]`` covers every path launched by ``a``,
``-to [get_clocks b]`` every path captured by ``b``. Both used to pair
nothing and were silently ignored. They are now clock-level declarations
like ``-from a -to [get_clocks *]`` (#276), in their direction only: a
synchronized crossing they cover is suppressed, an unsynchronized one stays
listed with ``declared_async``. The half and one-edge rules (#280, #297,
#305, #307) apply to them as to the two-sided form. A command that names
the other side with anything (a ``-through``, a ``-to`` cell) is not
one-sided. CDC and RDC alike, NetworkX == stored == SQL.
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

_DIR = "sdc_one_sided_clock_false_path"

#: The crossings of os.sv, as ``(net, capture, synchronized)``.
_AB = ("a_q", "cb", False)
_AB_SYNC = ("a_q", "cb", True)
_BA = ("b_q", "ca", False)

_HALF_WARNING = (
    "c.sdc: {count} set_false_path command(s) with only one of -setup/-hold or "
    "-rise/-fall, or with an object named only by -rise_* or only by -fall_* "
    "options (line {line}); the other check, transition or edge is still "
    "timed, so they waive no crossing (false paths on the same objects that "
    "together cover both do)"
)


def _built(
    root: Path, fixtures_dir: Path, sv: str, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and false path warnings of *sv* with the fixture
    *sdc_name* plus *sdc*, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / sv, root / sv)
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "path" in w]


def _listed(payload: dict[str, Any]) -> dict[tuple[str, str, bool], bool]:
    """``(net, capture, synchronized)`` -> ``declared_async`` of the listed
    CDC suspects."""
    return {
        (e["signal_name"], e["reader_domain"], bool(e.get("synchronizer"))): e.get(
            "declared_async", False
        )
        for e in payload["cdc_suspects"]
        if not e.get("declared_safe")
    }


def _rdc(payload: dict[str, Any]) -> dict[tuple[str, ...], bool]:
    """The capture domains of the listed reset-domain crossings ->
    ``declared_async``."""
    return {
        tuple(e["reset_domains"]): e.get("declared_async", False)
        for e in payload.get("rdc_crossings", [])
    }


_NONE = {_AB: False, _AB_SYNC: False, _BA: False}
#: a -> b declared: the synchronized crossing suppressed, the other listed
#: declared_async; b -> a untouched.
_A_TO_B = {_AB: True, _BA: False}
_B_TO_A = {_AB: False, _AB_SYNC: False, _BA: True}


@pytest.mark.parametrize(
    ("options", "listed"),
    [
        ("", _NONE),
        ("-from [get_clocks a] -to [get_clocks b]", _A_TO_B),
        ("-from [get_clocks a] -to [get_clocks *]", _A_TO_B),
        ("-from [get_clocks a]", _A_TO_B),
        ("-to [get_clocks b]", _A_TO_B),
        # The other direction only.
        ("-from [get_clocks b]", _B_TO_A),
        ("-to [get_clocks a]", _B_TO_A),
        # Several clocks on the one side: both directions.
        ("-from [get_clocks {a b}]", {_AB: True, _BA: True}),
    ],
    ids=[
        "none",
        "two-sided",
        "to-every-clock",
        "from-only",
        "to-only",
        "from-other-clock",
        "to-other-clock",
        "from-both-clocks",
    ],
)
def test_issue_table_cdc(
    tmp_path: Path, fixtures_dir: Path, options: str, listed: dict[tuple[str, str, bool], bool]
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "os.sv", sdc)
    assert _listed(payload) == listed
    assert warnings == []
    assert "unmatched_names" not in payload


@pytest.mark.parametrize(
    ("options", "listed"),
    [
        ("", {("cb",): False, ("ca",): False}),
        ("-from [get_clocks a] -to [get_clocks b]", {("cb",): True, ("ca",): False}),
        ("-from [get_clocks a]", {("cb",): True, ("ca",): False}),
        ("-to [get_clocks b]", {("cb",): True, ("ca",): False}),
        ("-to [get_clocks a]", {("cb",): False, ("ca",): True}),
    ],
    ids=["none", "two-sided", "from-only", "to-only", "to-other-clock"],
)
def test_issue_rows_rdc(
    tmp_path: Path, fixtures_dir: Path, options: str, listed: dict[tuple[str, ...], bool]
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, _w = _built(tmp_path, fixtures_dir, "rdc.sv", sdc)
    assert _rdc(payload) == listed


@pytest.mark.parametrize(
    ("sdc", "listed", "half_lines"),
    [
        # Half a one-sided false path waives nothing alone, and is said (#307) ...
        ("set_false_path -from [get_clocks a] -setup\n", _NONE, [3]),
        ("set_false_path -rise_from [get_clocks a]\n", _NONE, [3]),
        # ... both halves do, one-sided or not (#280, #297, #305) ...
        (
            "set_false_path -from [get_clocks a] -setup\n"
            "set_false_path -from [get_clocks a] -hold\n",
            _A_TO_B,
            [],
        ),
        (
            "set_false_path -to [get_clocks b] -hold\nset_false_path -to [get_clocks b] -setup\n",
            _A_TO_B,
            [],
        ),
        (
            "set_false_path -rise_from [get_clocks a]\nset_false_path -fall_from [get_clocks a]\n",
            _A_TO_B,
            [],
        ),
        # ... a two-sided half completes the a -> b pair, but the one-sided
        # -setup still leaves a -> a hold timed.
        (
            "set_false_path -from [get_clocks a] -setup\n"
            "set_false_path -from [get_clocks a] -to [get_clocks b] -hold\n",
            _A_TO_B,
            [3],
        ),
        # Halves in different directions complete nothing.
        (
            "set_false_path -from [get_clocks a] -setup\nset_false_path -to [get_clocks a] -hold\n",
            _NONE,
            [3, 4],
        ),
    ],
    ids=[
        "setup",
        "rise-from",
        "setup-hold",
        "to-hold-setup",
        "rise-fall-from",
        "with-two-sided-half",
        "different-directions",
    ],
)
def test_half_and_one_edge_rules(
    tmp_path: Path,
    fixtures_dir: Path,
    sdc: str,
    listed: dict[tuple[str, str, bool], bool],
    half_lines: list[int],
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "os.sv", sdc)
    assert _listed(payload) == listed
    if half_lines:
        lines = ", ".join(str(n) for n in half_lines)
        assert warnings == [_HALF_WARNING.format(count=len(half_lines), line=lines)]
    else:
        assert warnings == []
    rows = [u for u in payload.get("unmatched_names", []) if u["source"] == "sdc_half_false_path"]
    assert [u["line"] for u in rows] == half_lines


@pytest.mark.parametrize(
    ("sdc", "listed", "said"),
    [
        # A -through or -to naming something else narrows the command: it is
        # not one-sided, and the object that matches nothing is said.
        ("set_false_path -from [get_clocks a] -through [get_pins x/y]\n", _NONE, "x/y"),
        ("set_false_path -from [get_clocks a] -to [get_cells r]\n", _NONE, "r"),
        ("set_false_path -through [get_pins x/y] -to [get_clocks b]\n", _NONE, "x/y"),
        # A clock that names nothing pairs nothing.
        ("set_false_path -from [get_clocks nope]\n", _NONE, "nope"),
    ],
    ids=["from-through", "from-to-cell", "through-to", "unknown-clock"],
)
def test_other_side_named_is_not_one_sided(
    tmp_path: Path,
    fixtures_dir: Path,
    sdc: str,
    listed: dict[tuple[str, str, bool], bool],
    said: str,
) -> None:
    payload, _w = _built(tmp_path, fixtures_dir, "os.sv", sdc)
    assert _listed(payload) == listed
    assert [u["name"] for u in payload["unmatched_names"]] == [said]


def test_clock_with_a_port_in_one_option(tmp_path: Path, fixtures_dir: Path) -> None:
    """``-from [list [get_clocks a] [get_ports e]]``: the clock is not
    dropped for the port beside it (it was before #315): it declares a ->
    every clock. The port's net (e) is on no crossing."""
    payload, warnings = _built(
        tmp_path,
        fixtures_dir,
        "os.sv",
        "set_false_path -from [list [get_clocks a] [get_ports e]]\n",
    )
    assert _listed(payload) == _A_TO_B
    assert warnings == []


@pytest.mark.parametrize(("sdc_name", "listed"), [("from.sdc", _A_TO_B), ("to.sdc", _A_TO_B)])
def test_fixture_sdc(
    tmp_path: Path,
    fixtures_dir: Path,
    sdc_name: str,
    listed: dict[tuple[str, str, bool], bool],
) -> None:
    """The parity fixtures: each matches the two-sided both.sdc."""
    payload, warnings = _built(tmp_path, fixtures_dir, "os.sv", "", sdc_name)
    both, _w = _built(tmp_path / "both", fixtures_dir, "os.sv", "", "both.sdc")
    assert _listed(payload) == _listed(both) == listed
    assert warnings == []


def test_async_groups_all() -> None:
    """With ``async_groups = "all"`` a one-sided clock false path suppresses
    the unsynchronized crossing too, like the two-sided one."""
    ends = ("a_q", "ca", "cb")
    safe = clocks.DeclaredSafe(set(), set(), set(), clocks.FalsePaths(["ca", "cb"]))
    attrs = {"set_type": "false_path", "from": ["a"]}
    safe.paths.add("fp", attrs, [("from", "a", frozenset({"ca"}), True)])
    pairs, roots = safe.paths.covered()
    safe = clocks.DeclaredSafe(set(), pairs, roots, safe.paths)
    assert clocks.sdc_verdict(safe, *ends, True) == (False, True)
    assert clocks.sdc_verdict(safe, *ends, True, "all") == (True, False)
    assert clocks.sdc_verdict(safe, *ends, False) == (True, False)
    assert clocks.sdc_verdict(safe, "b_q", "cb", "ca", True) == (False, False)


@pytest.mark.parametrize(
    ("attrs", "objects", "pairs"),
    [
        # -from a: a -> every clock.
        ({"from": ["a"]}, [("from", "a", {"ca"})], {("ca", "ca"), ("ca", "cb"), ("ca", "cc")}),
        # -to b: every clock -> b.
        ({"to": ["b"]}, [("to", "b", {"cb"})], {("ca", "cb"), ("cb", "cb"), ("cc", "cb")}),
        # Two-sided: only the named pair.
        (
            {"from": ["a"], "to": ["b"]},
            [("from", "a", {"ca"}), ("to", "b", {"cb"})],
            {("ca", "cb")},
        ),
        # The other side named by an object that is not a clock: nothing.
        ({"from": ["a"], "to": ["r"]}, [("from", "a", {"ca"})], set()),
        ({"from": ["a"], "through": ["x"]}, [("from", "a", {"ca"})], set()),
        ({"from": ["r"], "to": ["b"]}, [("to", "b", {"cb"})], set()),
    ],
    ids=["from", "to", "two-sided", "to-other", "through-other", "from-other"],
)
def test_add_false_path_pairs(
    attrs: dict[str, Any],
    objects: list[tuple[str, str, set[str]]],
    pairs: set[tuple[str, str]],
) -> None:
    cover: clocks.EdgeCover[tuple[str, str]] = clocks.EdgeCover()
    full = {"set_type": "false_path", **attrs}
    clocks.add_false_path_pairs(cover, full, objects, "fp", ["ca", "cb", "cc"])
    assert cover.covered() == pairs
    # Without every_clock (the old call), a one-sided command pairs nothing.
    old: clocks.EdgeCover[tuple[str, str]] = clocks.EdgeCover()
    clocks.add_false_path_pairs(old, full, objects, "fp")
    assert old.covered() == (
        pairs if "from" in attrs and "to" in attrs and len(objects) == 2 else set()
    )
