"""A ``set_false_path`` object naming a hierarchical instance (#329).

Pass 2 binds ``get_cells u_sync`` to the INSTANCE node. Before #329 such an
object took no part in the match and was not reported: the command waived
nothing, silently. Now an instance stands for the flops under it
(``SdcObjects.processes``):

* ``-to [get_cells u_sync]`` covers the crossings whose capturing process is
  in that instance's subtree, ``-from`` those whose launching process is;
* with other options (clocks, nets) it is one option of a joint false path
  (#314);
* ``-through`` with an instance is matched on the paths through its pins
  (#340, ``tests/test_sdc_through_cells.py``): u_comb is on no crossing's
  path (said), the crossing into u_sync passes into it;
* an instance with no flop under it is said: it waives nothing;
* a module analysed once for an instance named and one not is expanded per
  instance (#279), so only the named one's crossings are waived.

``get_cells u_nope``, a glob that matches nothing and a register name
(``u_sync/q_reg``, #316) are unchanged. NetworkX == stored == SQL.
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

_DIR = "sdc_cell_instances"

#: The crossings of cells.sv, by signal name.
_D = "d"  # a_q into the flop of u_sync
_Q = "q"  # the flop of u_src/u_in into r
_R = "rst_n"  # r_n into the reset of the flop of u_rst
_ALL = [_D, _Q, _R]


def _built(
    root: Path, fixtures_dir: Path, sv: str, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and SDC warnings of *sv* with ``clocks.sdc`` plus
    *sdc* (or the fixture *sdc_name* alone when *sdc* is empty), checked
    NetworkX == stored == SQL."""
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
    return payload, [w for w in report.warnings if "set_false_path" in w]


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(e["signal_name"] for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _no_net(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing"


def _no_flop(name: str, line: int = 3) -> str:
    return (
        f"SDC set_false_path object {name!r} (c.sdc:{line}) names an instance with no flop; "
        "it waives nothing"
    )


def _no_crossing(name: str, line: int = 3) -> str:
    return (
        f"SDC set_false_path object {name!r} (c.sdc:{line}) names an instance no crossing "
        "passes through; it waives nothing"
    )


@pytest.mark.parametrize(
    ("line", "listed", "rdc", "said"),
    [
        ("", _ALL, 1, []),
        # Boundaries, unchanged: no such cell, a glob matching none, a
        # register name (#316).
        ("set_false_path -to [get_cells u_nope]", _ALL, 1, [_no_net("u_nope")]),
        ("set_false_path -to [get_cells u_no*]", _ALL, 1, [_no_net("u_no*")]),
        ("set_false_path -to [get_cells u_sync/q_reg]", [_Q, _R], 1, []),
        # The instance stands for its flops (#329): these rows fail before.
        ("set_false_path -to [get_cells u_sync]", [_Q, _R], 1, []),
        ("set_false_path -from [get_cells u_src]", [_D, _R], 1, []),
        ("set_false_path -to [get_cells u_rst]", [_D, _Q], 0, []),
        ("set_false_path -from [get_clocks ca] -to [get_cells u_sync]", [_Q, _R], 1, []),
        ("set_false_path -from [get_cells u_src] -to [get_clocks cb]", [_D, _R], 1, []),
        ("set_false_path -from [get_clocks ca] -to [get_cells u_rst]", [_D, _Q], 0, []),
        # Options that do not meet: nothing waived, nothing to say.
        ("set_false_path -from [get_clocks cb] -to [get_cells u_sync]", _ALL, 1, []),
        ("set_false_path -from [get_cells u_src] -to [get_cells u_sync]", _ALL, 1, []),
        # u_sync holds a flop; it launches no crossing.
        ("set_false_path -from [get_cells u_sync]", _ALL, 1, []),
        # A glob over every instance: the flops of u_sync and u_rst capture.
        ("set_false_path -to [get_cells u_*]", [_Q], 0, []),
        # No flop under it: said (the #329 gap: silent before).
        ("set_false_path -to [get_cells u_comb]", _ALL, 1, [_no_flop("u_comb")]),
        ("set_false_path -from [get_cells u_comb]", _ALL, 1, [_no_flop("u_comb")]),
        # -through an instance (#340; undecided before): u_comb is on no
        # crossing's path, the crossing into u_sync passes into it.
        ("set_false_path -through [get_cells u_comb]", _ALL, 1, [_no_crossing("u_comb")]),
        ("set_false_path -through [get_cells u_sync] -to [get_clocks cb]", [_Q, _R], 1, []),
    ],
    ids=[
        "none",
        "no-such-cell",
        "glob-matching-none",
        "register-name",
        "to-instance",
        "from-nested-instance",
        "to-instance-reset",
        "joint-from-clock",
        "joint-to-clock",
        "joint-reset",
        "joint-wrong-clock",
        "joint-two-instances",
        "from-instance-launching-nothing",
        "glob-instances",
        "to-no-flop",
        "from-no-flop",
        "through-instance",
        "through-instance-joint",
    ],
)
def test_instance_objects(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    listed: list[str],
    rdc: int,
    said: list[str],
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "cells.sv", f"{line}\n" if line else "")
    assert _listed(payload) == sorted(listed)
    assert len(payload.get("rdc_crossings", [])) == rdc
    assert warnings == said


def test_no_flop_entry(tmp_path: Path, fixtures_dir: Path) -> None:
    """The instance with no flop is a ``set_false_path`` entry with
    ``query: "cells"``, and ``query cdc`` names it so."""
    payload, _w = _built(
        tmp_path, fixtures_dir, "cells.sv", "set_false_path -to [get_cells u_comb]\n"
    )
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": "u_comb", "file": "c.sdc", "line": 3, "query": "cells"}
    ]
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert out.exit_code == 0, out.output
    assert (
        "note: matches no net, so it waives nothing: "
        "u_comb (set_false_path, c.sdc:3, an instance with no flop)." in out.output
    )


def test_half_instance_false_path(tmp_path: Path, fixtures_dir: Path) -> None:
    """``-setup`` alone on an instance waives nothing (#307): said as a half."""
    payload, _w = _built(
        tmp_path, fixtures_dir, "cells.sv", "set_false_path -setup -to [get_cells u_sync]\n"
    )
    assert _listed(payload) == _ALL
    assert [r["source"] for r in payload["unmatched_names"]] == ["sdc_half_false_path"]


def test_cells_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    """cells.sdc (a parity fixture): u_sync and u_rst waive theirs, u_comb is
    said twice (no flop, then no crossing passes through it, #340)."""
    payload, warnings = _built(tmp_path, fixtures_dir, "cells.sv", "", "cells.sdc")
    assert _listed(payload) == [_Q]
    assert payload.get("rdc_crossings", []) == []
    assert warnings == [_no_flop("u_comb", 5), _no_crossing("u_comb", 6)]


@pytest.mark.parametrize(
    ("sdc", "sdc_name", "listed"),
    [
        ("", "clocks.sdc", ["d"]),
        # Expanded per instance (#279): only the crossing into u_sync_a goes.
        ("", "split.sdc", ["b_q"]),
        ("set_false_path -to [get_cells u_sync_b]\n", "split.sdc", []),
        ("set_false_path -to [get_cells u_sync_*]\n", "clocks.sdc", []),
    ],
    ids=["none", "one-of-two", "both", "glob"],
)
def test_one_module_two_instances(
    tmp_path: Path, fixtures_dir: Path, sdc: str, sdc_name: str, listed: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "split.sv", sdc, sdc_name)
    assert _listed(payload) == listed
    assert warnings == []


class _Hierarchy:
    """A two-level hierarchy for :meth:`clocks.SdcObjects.processes`: top
    instantiates m as u0 and u1; m declares the process p (unexpanded)."""

    def declarers(self, ids: Any) -> dict[str, list[str]]:
        up = {"p": ["m"], "u0": ["top"], "u1": ["top"]}
        return {i: up[i] for i in ids if i in up}

    def children(self, ids: Any) -> dict[str, list[str]]:
        down = {"m": ["p"], "top": ["u0", "u1"]}
        return {i: down[i] for i in ids if i in down}

    def implementers(self, ids: Any) -> dict[str, list[str]]:
        return {}

    def instances_of(self, ids: Any) -> dict[str, list[str]]:
        return {i: ["u0", "u1"] for i in ids if i == "m"}

    def targets(self, ids: Any) -> dict[str, list[str]]:
        return {i: ["m"] for i in ids if i in ("u0", "u1")}

    def implemented(self, ids: Any) -> dict[str, list[str]]:
        return {}

    def kinds(self, ids: Any) -> dict[str, str]:
        kind = {"p": "process", "m": "module", "top": "module", "u0": "instance", "u1": "instance"}
        return {i: kind[i] for i in ids if i in kind}

    def conditional(self, ids: Any) -> set[str]:
        return set()

    def scoped(self, ids: Any) -> set[str]:
        return set()

    def vhdl(self, ids: Any) -> set[str]:
        return set()


def test_processes_of_a_module_analysed_once() -> None:
    """Without the #279 expansion, a process of a module instantiated as u0
    and u1 in one top is only maybe under u0, surely under both."""
    view = clocks.alias_view([], [], _Hierarchy)
    objects = clocks.SdcObjects(view, _Hierarchy, lambda n: n)
    assert objects.processes(["u0"]) == (frozenset(), frozenset({"p"}))
    assert objects.processes(["u0", "u1"]) == (frozenset({"p"}), frozenset())
    assert objects.processes(["top"]) == (frozenset(), frozenset())
