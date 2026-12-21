"""``set_false_path -through [get_cells U]``: the paths through an instance's
pins (#340).

Since #329 a ``get_cells`` instance object stands for the flops under it for
``-from`` / ``-to``, but a ``-through`` instance was always undecided (a
``sdc_undecided_false_path`` entry): it waived nothing, even on a crossing
whose only path runs through the instance. Now a ``-through`` instance is
read as the paths through its pins, as timing tools read a hierarchical
cell:

* a crossing from a flop under it to one outside, or from outside into one
  under it, passes through them;
* one between two flops outside passes when every combinational path from
  the launch to the crossing net takes a step of a process under it; only
  some paths leave it undecided, as for a ``-through`` net (#327);
* one between two flops under it does not;
* an instance no crossing passes through (CDC or RDC) is said: it waives
  nothing.

Unchanged: ``-through [get_pins u_buf/po]`` and ``-through [get_nets x]``
(the issue's second row: the net bound to ``u_buf``'s output already waives
the crossing), a ``get_cells`` name that matches nothing, and a joint
command whose options do not meet. NetworkX == stored == SQL.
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
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_through_cells"

#: The crossings of through.sv, as ``signal@reader``.
_PO = "po@top.always@76"  # a_q -> u_buf -> x
_Y = "y@top.always@77"  # b_q -> y, no instance
_M = "m@top.always@78"  # c_q -> u_alt -> z -> m, and c_q -> m
_SQ = "sq@top.always@79"  # launched under u_src
_IO = "io@top.always@80"  # f_q -> u_wrap/u_in -> w
_DD = "dd@dst.always@28"  # e_q captured under u_dst
_E9 = "dd@top.always@81"  # e_q captured in top (e_q also feeds u_dst)
_BM = "bm@both.always@34"  # between two flops under u_both
_RST = "rst_n@rsub.always@46"  # r_n into the reset of the flop under u_rst
_ALL = [_BM, _DD, _E9, _IO, _M, _PO, _RST, _SQ, _Y]


def _built(
    root: Path, fixtures_dir: Path, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and false-path warnings of through.sv with
    *sdc_name* plus *sdc*, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "through.sv", root / "through.sv")
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "set_false_path" in w]


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(
        f"{e['signal_name']}@{e['reader_id'].split(':')[-1]}"
        for e in payload["cdc_suspects"]
        if not e.get("declared_safe")
    )


def _but(*waived: str) -> list[str]:
    return [c for c in _ALL if c not in waived]


def _no_net(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing"


def _no_crossing(name: str, line: int = 3) -> str:
    return (
        f"SDC set_false_path object {name!r} (c.sdc:{line}) names an instance no crossing "
        "passes through; it waives nothing"
    )


def _undecided(line: int = 3) -> str:
    return (
        f"c.sdc: 1 set_false_path command(s) the graph cannot match to a crossing (line {line}): "
        "a -from or -to net is one of several nets its register process drives, a -through "
        "net or instance is on only some of the combinational paths into the crossing net, or "
        "an instance object stands for flops it cannot tell from those of other instances, so "
        "the crossings they may waive stay listed"
    )


@pytest.mark.parametrize(
    ("line", "listed", "rdc", "said"),
    [
        ("", _ALL, 1, []),
        # Boundaries, unchanged: the output pin and the net bound to it
        # (the issue's second row passes on main), no such cell.
        ("-through [get_pins u_buf/po]", _but(_PO), 1, []),
        ("-through [get_nets x]", _but(_PO), 1, []),
        ("-through [get_cells u_nope]", _ALL, 1, [_no_net("u_nope")]),
        # Through the instance's pins (#340): these rows fail before.
        ("-through [get_cells u_buf]", _but(_PO), 1, []),
        ("-through [get_cells u_src]", _but(_SQ), 1, []),
        ("-through [get_cells u_dst]", _but(_DD), 1, []),
        ("-through [get_cells u_wrap]", _but(_IO), 1, []),
        ("-through [get_cells u_wrap/u_in]", _but(_IO), 1, []),
        ("-through [get_cells u_rst]", _but(_RST), 0, []),
        ("-from [get_clocks ca] -through [get_cells u_buf] -to [get_clocks cb]", _but(_PO), 1, []),
        ("-through [get_cells u_*]", [_BM, _E9, _M, _Y], 0, [_undecided()]),
        # On no crossing's path, or only between flops under it: said.
        ("-through [get_cells u_tap]", _ALL, 1, [_no_crossing("u_tap")]),
        ("-through [get_cells u_both]", _ALL, 1, [_no_crossing("u_both")]),
        # On some of the paths only: undecided (as before, for this reason).
        ("-through [get_cells u_alt]", _ALL, 1, [_undecided()]),
        ("-through [get_nets c_q] -through [get_cells u_alt]", _ALL, 1, [_undecided()]),
        # Options that do not meet: nothing waived, nothing to say.
        ("-through [get_cells u_buf] -to [get_clocks ca]", _ALL, 1, []),
        ("-through [get_cells u_buf] -through [get_cells u_src]", _ALL, 1, []),
    ],
    ids=[
        "none",
        "pin",
        "net-bound-to-output",
        "no-such-cell",
        "comb-pass-through",
        "launch-under",
        "capture-under",
        "nested",
        "nested-path",
        "reset-under",
        "joint-clocks",
        "glob",
        "on-no-path",
        "both-ends-under",
        "some-paths",
        "net-then-instance",
        "joint-wrong-clock",
        "two-instances-in-series",
    ],
)
def test_through_cells(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    listed: list[str],
    rdc: int,
    said: list[str],
) -> None:
    sdc = f"set_false_path {line}\n" if line else ""
    payload, warnings = _built(tmp_path, fixtures_dir, sdc)
    assert _listed(payload) == sorted(listed)
    assert len(payload.get("rdc_crossings", [])) == rdc
    assert warnings == said


def test_no_crossing_entry(tmp_path: Path, fixtures_dir: Path) -> None:
    """An instance no crossing passes through is a ``set_false_path`` entry
    with ``query: "cells"`` and ``role: "through"``, and ``query cdc`` names
    it so."""
    payload, _w = _built(tmp_path, fixtures_dir, "set_false_path -through [get_cells u_tap]\n")
    assert payload["unmatched_names"] == [
        {
            "source": "set_false_path",
            "name": "u_tap",
            "file": "c.sdc",
            "line": 3,
            "query": "cells",
            "role": "through",
        }
    ]
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert out.exit_code == 0, out.output
    assert (
        "note: matches no net, so it ties or merges nothing: "
        "u_tap (set_false_path, c.sdc:3, an instance no crossing passes through)." in out.output
    )


def test_half_through_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    """``-setup`` alone through an instance waives nothing (#307)."""
    payload, _w = _built(
        tmp_path, fixtures_dir, "set_false_path -setup -through [get_cells u_buf]\n"
    )
    assert _listed(payload) == _ALL
    assert [r["source"] for r in payload["unmatched_names"]] == ["sdc_half_false_path"]


def test_through_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    """through.sdc (a parity fixture)."""
    payload, warnings = _built(tmp_path, fixtures_dir, "", "through.sdc")
    assert _listed(payload) == [_BM, _E9, _M, _SQ, _Y]
    assert payload.get("rdc_crossings", []) == []
    assert warnings == [_no_crossing("u_tap", 8), _undecided(7)]


def _ends(**kw: Any) -> clocks.CrossingEnds:
    base: dict[str, Any] = {
        "net": "n",
        "launch_root": "ca",
        "capture_root": "cb",
        "launch_nets": frozenset({"a"}),
        "capture_nets": frozenset({"o"}),
        "launcher": "L",
        "capturers": frozenset({"C"}),
    }
    base.update(kw)
    return clocks.CrossingEnds(**base)


def test_through_instance_states() -> None:
    """The match rules, on hand-made ends: a -> (p) -> b -> (q) -> n, and
    a -> (r) -> n around them."""
    state = clocks._through_instance_state
    f = frozenset
    hops = f({("a", "p", "b"), ("b", "q", "n"), ("a", "r", "n")})
    walk = _ends(through_nets=f({"a", "b"}), through_hops=hops, through_known=True)
    # The ends: one under, the other not, passes; both under does not.
    assert state(f({"L"}), f(), _ends()) == clocks.MATCH
    assert state(f({"C"}), f(), _ends()) == clocks.MATCH
    assert state(f({"L", "C"}), f(), _ends()) == clocks.NO_MATCH
    assert state(f(), f({"C"}), _ends()) == clocks.UNDECIDED
    assert state(f({"L"}), f({"C"}), _ends()) == clocks.UNDECIDED
    # No step under it: no match; every path: match; some: undecided.
    assert state(f({"x"}), f(), walk) == clocks.NO_MATCH
    assert state(f({"q", "r"}), f(), walk) == clocks.MATCH
    assert state(f({"p", "r"}), f(), walk) == clocks.MATCH
    assert state(f({"q"}), f(), walk) == clocks.UNDECIDED
    assert state(f({"q"}), f({"r"}), walk) == clocks.UNDECIDED
    # Paths not known (no path from the launch), or the walk cut.
    unknown = _ends(through_nets=f({"a", "b"}), through_hops=hops)
    assert state(f({"q"}), f(), unknown) == clocks.UNDECIDED
    assert state(f({"x"}), f(), unknown) == clocks.NO_MATCH
    cut = _ends(through_cut=True)
    assert state(f({"x"}), f(), cut) == clocks.UNDECIDED
    assert state(f(), f(), cut) == clocks.NO_MATCH


def test_rdc_pass_drops_the_entry() -> None:
    """A -through instance no CDC crossing passes through is said, unless an
    RDC crossing does (:func:`clocks.note_through_passed`)."""
    index = clocks.CdcIndex({}, {}, {}, {}, {})
    rows = [("t1", {}, "c.sdc", 3), ("t2", {}, "c.sdc", 4)]
    misses = clocks.idle_through_misses(index, rows, {("t1", "u_a"), ("t2", "u_b")})
    assert misses == [
        (clocks.IDLE_THROUGH, "u_a", "c.sdc", 3),
        (clocks.IDLE_THROUGH, "u_b", "c.sdc", 4),
    ]
    index.unmatched = clocks.unmatched_names([], [], set(), [], [], [], path_misses=misses)
    clocks.note_through_passed(index, set())
    assert [r["name"] for r in index.unmatched] == ["u_a", "u_b"]
    clocks.note_through_passed(index, {("t1", "u_a")})
    assert index.unmatched == [
        {
            "source": "set_false_path",
            "name": "u_b",
            "file": "c.sdc",
            "line": 4,
            "query": "cells",
            "role": "through",
        }
    ]
