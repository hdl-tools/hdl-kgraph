"""Globs inside flattened ``get_cells`` names (#373, part 1).

``gen_blk_*__u_sync`` and ``{gen_blk_[01]__u_sync}`` match flattened netlist
names with globs spanning ``_<n>_`` indices and ``_`` joins; a glob matching
several colliding readings (``u_x_?_z``, ``u_x_*_z``) names none of them and
emits the ambiguity warning and ``unmatched_names`` ``flattened`` hint.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import builder, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_flattened_globs"

_TOP = "msync"
_GEN = "gsync"
_TRI = "tsync"
_ARR = "sync"
_XA = "csync"
_XB = "dsync"
_UNK = "usync"
_ALL = sorted([_TOP, _GEN, _TRI, _ARR, _XA, _XB, _UNK])

_GEN0, _GEN1 = f"{_GEN}@top.gen_blk[0].u_sync", f"{_GEN}@top.gen_blk[1].u_sync"
_TRI01 = f"{_TRI}@top.gen_tri[0].u_sync@top.gen_tri[1].u_sync"
_TRI2 = f"{_TRI}@top.gen_tri[2].u_sync"


def _built(
    root: Path, fixtures_dir: Path, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "globs.sv", root / "globs.sv")
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    said = [w for w in report.warnings if "set_false_path" in w or "get_cells" in w]
    return payload, said


def _end(entry: dict[str, Any]) -> str:
    module = str(entry["reader_id"]).split("::process:")[1].split(".")[0]
    return "@".join([module, *entry.get("instances", ())])


def _waived(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _no_net(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing"


def _ambiguous(name: str, paths: str, count: int = 2, line: int = 3) -> str:
    return (
        f"SDC get_cells name {name!r} (c.sdc:{line}) reads as {count} flattened instance "
        f"paths ({paths}); it names none of them, so name one by its path"
    )


def _undecided(line: int = 3) -> str:
    return (
        f"c.sdc: 1 set_false_path command(s) the graph cannot match to a crossing "
        f"(line {line}): "
        "a -from or -to net is one of several nets its register process drives, a -through "
        "net or instance is on only some of the combinational paths into the crossing net, or "
        "an instance object stands for flops it cannot tell from those of other instances, so "
        "the crossings they may waive stay listed"
    )


_SPLIT_LISTED = {
    "-to [get_cells gen_blk_0__u_sync]": [_GEN1],
    "-to [get_cells {gen_tri_[01]__u_sync}]": [_TRI2],
}


@pytest.mark.parametrize(
    ("line", "waived", "said"),
    [
        # Issue #373.1 repro rows (fail before fix):
        ("-to [get_cells gen_blk_*__u_sync]", [_GEN], []),
        ("-to [get_cells {gen_blk_[01]__u_sync}]", [_GEN], []),
        # ? wildcard, spanning glob, and partial subset of a 3-iteration loop:
        ("-to [get_cells gen_blk_?__u_sync]", [_GEN], []),
        ("-to [get_cells gen_blk*u_sync]", [_GEN], []),
        ("-to [get_cells {gen_tri_[01]__u_sync}]", [_TRI01], []),
        # Register path whose instance part is a flattened glob:
        ("-to [get_cells gen_blk_*__u_sync/q_reg]", [_GEN], []),
        ("-to [get_cells {gen_blk_[01]__u_sync/q_reg}]", [_GEN], []),
        # Instance array flattened globs:
        ("-to [get_cells u_arr_*_]", [_ARR], []),
        ("-to [get_cells {u_arr_[01]_}]", [_ARR], []),
        # Step-name glob in flattened parent/child:
        ("-to [get_cells u_top_*sync]", [_TOP], []),
        # Unknown-bound loop: * waives all; partial subset stays undecided:
        ("-to [get_cells gen_unk_*__u_sync]", [_UNK], []),
        ("-to [get_cells {gen_unk_[01]__u_sync}]", [], [_undecided()]),
        # Ambiguous flattened globs (match both u_x/y_z and u_x_y/z):
        (
            "-to [get_cells u_x_?_z]",
            [],
            [_ambiguous("u_x_?_z", "u_x/y_z, u_x_y/z"), _no_net("u_x_?_z")],
        ),
        (
            "-to [get_cells u_x_*_z]",
            [],
            [_ambiguous("u_x_*_z", "u_x/y_z, u_x_y/z"), _no_net("u_x_*_z")],
        ),
        # Boundaries: existing #351 single iteration, out-of-range glob, unknown name:
        ("-to [get_cells gen_blk_0__u_sync]", [_GEN0], []),
        ("-to [get_cells {gen_blk_[23]__u_sync}]", [], [_no_net("gen_blk_[23]__u_sync")]),
        ("-to [get_cells gen_nope_*__u_sync]", [], [_no_net("gen_nope_*__u_sync")]),
    ],
    ids=[
        "loop-star",
        "loop-charclass-all",
        "loop-qmark",
        "loop-spanning-star",
        "loop-charclass-subset",
        "register-star",
        "register-charclass",
        "array-star",
        "array-charclass",
        "parent-child-glob",
        "unknown-loop-star",
        "unknown-loop-subset",
        "ambiguous-qmark",
        "ambiguous-star",
        "boundary-single-iter",
        "boundary-out-of-range",
        "boundary-no-match",
    ],
)
def test_flattened_globs(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str], said: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, f"set_false_path {line}\n")
    assert _waived(payload) == waived
    split = _SPLIT_LISTED.get(line, [])
    whole = {e.split("@")[0] for e in [*waived, *split]}
    assert _listed(payload) == sorted([*(e for e in _ALL if e not in whole), *split])
    assert warnings == said


def test_ambiguous_glob_unmatched_entry(tmp_path: Path, fixtures_dir: Path) -> None:
    """An ambiguous flattened glob carries its ``flattened`` readings into
    ``unmatched_names`` (#372 + #373.1)."""
    payload, warnings = _built(tmp_path, fixtures_dir, "", "globs.sdc")
    assert _waived(payload) == sorted([_GEN, _TRI01])
    assert _listed(payload) == sorted([_TOP, _ARR, _XA, _XB, _UNK, _TRI2])
    assert warnings == [
        _ambiguous("u_x_?_z", "u_x/y_z, u_x_y/z", line=5),
        _no_net("u_x_?_z", 5),
    ]
    assert payload["unmatched_names"] == [
        {
            "source": "set_false_path",
            "name": "u_x_?_z",
            "file": "c.sdc",
            "line": 5,
            "flattened": ["u_x/y_z", "u_x_y/z"],
        }
    ]


_MANY = """\
set_false_path -to [get_cells gen_blk_*__u_sync]
set_false_path -to [get_cells {gen_tri_[01]__u_sync}]
set_false_path -to [get_cells u_top_*sync]
set_false_path -to [get_cells gen_nope_*__u_sync]
set_false_path -from [get_cells gen_nope_*__u_sync]
"""


def _counted(monkeypatch: pytest.MonkeyPatch, name: str) -> list[tuple[Any, ...]]:
    """The calls of the linker's method *name*, each with its linker."""
    calls: list[tuple[Any, ...]] = []
    real = getattr(builder._Linker, name)

    def counting(self: Any, *args: Any) -> Any:
        calls.append((self, *args))
        return real(self, *args)

    monkeypatch.setattr(builder._Linker, name, counting)
    return calls


def _repeated(calls: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    keys = [(id(linker), *args) for linker, *args in calls]
    return sorted(key[1:] for key, n in Counter(keys).items() if n > 1)


def test_globs_share_the_flattened_names(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#600: every wildcard name built the flattened name of every instance
    chain again, which took most of an ``update`` of a real SoC."""
    segments = _counted(monkeypatch, "_inst_flat_segments")
    matches = _counted(monkeypatch, "_match_flat_glob")
    payload, _said = _built(tmp_path, fixtures_dir, _MANY)
    assert _waived(payload) == sorted([_GEN, _TRI01, _TOP])
    assert segments and _repeated(segments) == []
    # ``gen_nope_*__u_sync`` stands in two lines and is matched once.
    assert "gen_nope_*__u_sync" in {token for _linker, token, _binds in matches}
    assert _repeated([c for c in matches if c[2] is None]) == []


def test_the_bound_on_kept_names_changes_no_result(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With room for one chain only (#600) the names are built again, not lost."""
    kept = _built(tmp_path / "kept", fixtures_dir, _MANY)
    monkeypatch.setattr(builder, "MAX_FLAT_SEGMENTS", 1)
    segments = _counted(monkeypatch, "_inst_flat_segments")
    assert _built(tmp_path / "bound", fixtures_dir, _MANY) == kept
    assert _repeated(segments)
