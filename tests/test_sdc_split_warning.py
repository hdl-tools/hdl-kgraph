"""The half false path warning, said after linking (#307).

A ``set_false_path`` with only one of ``-setup`` / ``-hold`` or ``-rise`` /
``-fall``, or with a one-edge object (#280, #297), is completed by false
paths of any SDC file of the build, and by those naming the same net by
another name (#305). Whether one stays uncovered is known only after
linking, so both builders say it from the same
:class:`hdl_kgraph.graph.clocks.EdgeCover` they waive through, as a
``sdc_half_false_path`` entry of ``unmatched_names``; pass 1 says nothing.

``sdc_split_false_path/split.sv``: ``a_q`` (launched on ``clk_a``, read on
``clk_b``) drives ``u_sub.x``. ``rise.sdc`` declares the clocks and a
``-rise`` false path through ``a_q``, ``fall.sdc`` the ``-fall`` one;
``alias.sdc`` the ``-fall`` one through ``u_sub/x``, the same net.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_split_warning"
_WARNING = (
    "{file}: {n} set_false_path command(s) with only one of -setup/-hold or -rise/-fall, "
    "or with an object named only by -rise_* or only by -fall_* options (line {lines}); "
    "the other check, transition or edge is still timed, so they waive no crossing "
    "(false paths on the same objects that together cover both do)"
)


def _payload(root: Path) -> dict[str, Any]:
    """The stored clock payload of *root*, checked == NetworkX == SQL."""
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert summary.clock_summary(graph) == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _halves(warnings: list[str]) -> list[str]:
    return [w for w in warnings if "set_false_path command" in w]


def _setup(root: Path, fixtures_dir: Path, sdcs: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / "sdc_split_false_path" / "split.sv", root / "split.sv")
    for name, text in sdcs.items():
        (root / name).write_text(text)
    return root


def _fixture(fixtures_dir: Path, name: str) -> str:
    return (fixtures_dir / _DIR / name).read_text()


@pytest.mark.parametrize(
    ("files", "warned"),
    [
        # The issue's rows: completed in one file, across files, by another
        # name for the same net.
        ({"rise.sdc": None, "fall.sdc": None}, []),
        ({"alias.sdc": None}, []),
        # The -rise one alone stays timed on falling data.
        ({"rise.sdc": None}, [("rise.sdc", 1, "3")]),
    ],
    ids=["across-files", "alias", "alone"],
)
def test_split_warning(
    tmp_path: Path,
    fixtures_dir: Path,
    files: dict[str, None],
    warned: list[tuple[str, int, str]],
) -> None:
    root = _setup(tmp_path, fixtures_dir, {n: _fixture(fixtures_dir, n) for n in files})
    report = run_build(root)
    payload = _payload(root)
    expected = [_WARNING.format(file=f, n=n, lines=lines) for f, n, lines in warned]
    assert _halves(report.warnings) == expected
    assert _halves(clocks.unmatched_lines(payload)) == expected
    listed = payload.get("cdc_suspects", [])
    assert len(listed) == (2 if warned else 0)
    rows = [u for u in payload.get("unmatched_names", []) if u["source"] == "sdc_half_false_path"]
    assert rows == [
        {"source": "sdc_half_false_path", "name": "a_q", "file": f, "line": 3}
        for f, _n, _l in warned
    ]


def test_a_pin_completes_only_the_crossings_that_pass_it(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """A -fall half on ``get_pins u_sub/x`` keeps to the pin (#515): with the
    -rise one on the net it waives the crossing into ``u_sub``, and a_q -> s1
    beside it stays timed on falling data."""
    name = "alias_pin.sdc"
    root = _setup(tmp_path, fixtures_dir, {name: _fixture(fixtures_dir, name)})
    report = run_build(root)
    payload = _payload(root)
    assert _halves(report.warnings) == [_WARNING.format(file=name, n=1, lines="3")]
    readers = [
        [e["reader_id"].rsplit(":", 1)[-1] for e in payload[key]]
        for key in ("cdc_suspects", "cdc_suppressed")
    ]
    assert readers == [["top.always@11"], ["sub.always@4"]]


def test_split_warning_per_file(tmp_path: Path, fixtures_dir: Path) -> None:
    """Uncovered halves are said one line per SDC file, naming their lines;
    a half whose net another file completes is not."""
    root = _setup(
        tmp_path,
        fixtures_dir,
        {
            "rise.sdc": _fixture(fixtures_dir, "rise.sdc")
            + "set_false_path -hold -through [get_nets s1]\n",
            "fall.sdc": _fixture(fixtures_dir, "fall.sdc")
            + "set_false_path -setup -rise -from [get_clocks ca] -to [get_clocks cb]\n"
            + "set_false_path -fall_through [get_nets q2]\n",
        },
    )
    report = run_build(root)
    payload = _payload(root)
    assert _halves(report.warnings) == [
        _WARNING.format(file="fall.sdc", n=2, lines="2, 3"),
        _WARNING.format(file="rise.sdc", n=1, lines="4"),
    ]
    rows = [
        (u["name"], u["file"], u["line"])
        for u in payload["unmatched_names"]
        if u["source"] == "sdc_half_false_path"
    ]
    assert rows == [("ca cb", "fall.sdc", 2), ("q2", "fall.sdc", 3), ("s1", "rise.sdc", 4)]


def test_guarded_off_half_is_not_said(tmp_path: Path, fixtures_dir: Path) -> None:
    """A half under a guard that fails is not read (#283), so not said."""
    root = _setup(
        tmp_path,
        fixtures_dir,
        {
            "rise.sdc": _fixture(fixtures_dir, "rise.sdc").replace(
                "set_false_path -rise -through [get_nets a_q]\n",
                "if {[llength [get_ports -quiet nope]] > 0} {\n"
                "  set_false_path -rise -through [get_nets a_q]\n}\n",
            )
        },
    )
    report = run_build(root)
    _payload(root)
    assert _halves(report.warnings) == []
    assert any("get_ports -quiet 'nope'" in w for w in report.warnings)


@pytest.mark.parametrize("edit", ["remove-fall", "add-fall"])
def test_split_warning_update_matches_build(tmp_path: Path, fixtures_dir: Path, edit: str) -> None:
    """Editing another SDC file changes whether rise.sdc's half is said;
    ``update`` (which does not re-parse rise.sdc) says what ``build`` does."""
    files = {"rise.sdc": _fixture(fixtures_dir, "rise.sdc")}
    if edit == "remove-fall":
        files["fall.sdc"] = _fixture(fixtures_dir, "fall.sdc")
    root = _setup(tmp_path, fixtures_dir, files)
    run_build(root)
    if edit == "remove-fall":
        (root / "fall.sdc").write_text("# no false path\n")
    else:
        (root / "fall.sdc").write_text(_fixture(fixtures_dir, "fall.sdc"))
    updated = run_update(root)
    incremental = _payload(root)
    built = run_build(root)
    assert _payload(root) == incremental
    assert updated.build is not None
    assert _halves(updated.build.warnings) == _halves(built.warnings)
    said = [_WARNING.format(file="rise.sdc", n=1, lines="3")] if edit == "remove-fall" else []
    assert _halves(built.warnings) == said


def test_cli_note() -> None:
    from hdl_kgraph.cli.query import _cdc_unmatched_note

    payload = {
        "unmatched_name_count": 1,
        "unmatched_names": [
            {"source": "sdc_half_false_path", "name": "a_q", "file": "rise.sdc", "line": 3}
        ],
    }
    assert _cdc_unmatched_note(payload) == (
        "note: set_false_path with only one check, transition or edge, not completed by "
        "another, so it waives no crossing: a_q (rise.sdc:3)."
    )
