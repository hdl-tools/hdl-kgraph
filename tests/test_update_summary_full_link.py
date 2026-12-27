"""An edit that changes no row keeps the summaries where the whole design is
linked again, too (#817): with VHDL, a ``bind``, a configuration or ``--enrich``.

``test_update_summary_refresh.py`` has the same for the incremental link (#454).
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import networkx as nx
import pytest

import hdl_kgraph.pipeline as pipeline
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.pipeline import BuildReport, default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore

_VHDL = """entity ext is port (a : in bit; y : out bit); end entity;
architecture r of ext is begin y <= a; end architecture; -- the end
"""
_CONFIG = """entity cfg_top is end entity;
architecture r of cfg_top is
  component ext is port (a : in bit; y : out bit); end component;
  signal a, y : bit;
begin
  u : ext port map (a => a, y => y);
end architecture;
configuration cfg of cfg_top is
  for r for u : ext use entity work.ext(r); end for; end for;
end configuration;
"""
_BIND = """module chk (input logic c);
endmodule
bind cdc_dut chk u_chk (.c(clk_a));
"""
_KINDS: dict[str, dict[str, str]] = {
    "vhdl": {"ext.vhd": _VHDL},
    "bind": {"chk.sv": _BIND},
    "configuration": {"ext.vhd": _VHDL, "cfg.vhd": _CONFIG},
    "enrich": {},
}


@pytest.fixture(params=_KINDS)
def kind(request: pytest.FixtureRequest) -> str:
    if request.param == "enrich":
        pytest.importorskip("pyslang")
    return str(request.param)


@pytest.fixture
def project(tmp_path: Path, fixtures_dir: Path, kind: str) -> Path:
    for f in sorted((fixtures_dir / "update_refresh").iterdir()):
        (tmp_path / f.name).write_text(f.read_text())
    for name, text in _KINDS[kind].items():
        (tmp_path / name).write_text(text)
    run_build(tmp_path, options=BuildOptions(enrich=kind == "enrich"))
    return tmp_path


@pytest.fixture
def computed(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """One item per computation of the summaries."""
    calls: list[int] = []
    real = pipeline.build_summaries

    def spy(graph: nx.MultiDiGraph, *args: Any) -> Any:
        calls.append(1)
        return real(graph, *args)

    monkeypatch.setattr(pipeline, "build_summaries", spy)
    return calls


def _edit(root: Path, name: str, old: str, new: str) -> None:
    text = (root / name).read_text()
    assert old in text
    (root / name).write_text(text.replace(old, new, 1))


def _update(root: Path, kind: str, **options: Any) -> BuildReport:
    report = run_update(root, options=BuildOptions(enrich=kind == "enrich", **options))
    assert report.full_rebuild_reason is None
    assert report.build is not None
    assert not report.build.incremental_link and report.build.incremental_link_skipped
    return report.build


def _content(db: Path) -> list[list[tuple]]:
    with closing(sqlite3.connect(db)) as conn:
        return [
            sorted(conn.execute(f"SELECT * FROM {table}").fetchall())
            for table in ("nodes", "edges", "summaries")
        ]


def _as_built(root: Path, kind: str, **options: Any) -> bool:
    """Whether the database of *root* has the rows and the summaries of a full build."""
    fresh = root.parent / "fresh.db"
    run_build(root, fresh, BuildOptions(enrich=kind == "enrich", **options))
    return _content(default_db_path(root)) == _content(fresh)


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("top.sv", "// the capture side", "// the capturing side"),
        ("top.sv", "q <= launch_q;", "q  <=  launch_q;"),
        ("c.sdc", "# the launch clock", "# the clock that launches"),
    ],
    ids=["comment", "spaces", "sdc-comment"],
)
def test_an_edit_that_changes_no_row_keeps_the_summaries(
    project: Path, kind: str, computed: list[int], name: str, old: str, new: str
) -> None:
    before = _content(default_db_path(project))
    _edit(project, name, old, new)
    build = _update(project, kind)
    assert build.summaries_kept and not computed
    assert _content(default_db_path(project)) == before
    assert (build.node_count, build.edge_count) == (len(before[0]), len(before[1]))
    assert _as_built(project, kind)
    # The edit itself is recorded, and the database is not marked as unfinished.
    options = BuildOptions(enrich=kind == "enrich")
    assert run_update(project, options=options).up_to_date


def test_a_comment_in_the_vhdl_file(tmp_path: Path, computed: list[int]) -> None:
    (tmp_path / "ext.vhd").write_text(_VHDL)
    run_build(tmp_path)
    computed.clear()
    _edit(tmp_path, "ext.vhd", "-- the end", "-- the last line")
    assert _update(tmp_path, "vhdl").summaries_kept and not computed
    _edit(tmp_path, "ext.vhd", "y <= a", "y <= not a")
    assert not _update(tmp_path, "vhdl").summaries_kept and computed
    assert _as_built(tmp_path, "vhdl")


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("top.sv", "// the capture side", "// the capture side\n"),
        ("top.sv", "`CAP_CLK", "clk_a"),
        ("clk_def.svh", "clk_b", "clk_a"),
        ("c.sdc", "[get_ports clk_a]", "[get_ports clk_b]"),
        ("c.sdc", "-period 10", "-period 8"),
        ("tb.sv", "cdc_dut u_dut", "cdc_dut u_dut2"),
    ],
    ids=["moved-lines", "clock", "header", "sdc", "sdc-period", "instance"],
)
def test_an_edit_that_changes_a_row_computes_them(
    project: Path, kind: str, computed: list[int], name: str, old: str, new: str
) -> None:
    _edit(project, name, old, new)
    assert not _update(project, kind).summaries_kept and len(computed) == 1
    assert _as_built(project, kind)
    # And what it wrote is current.
    _edit(project, "top.sv", "// the capture side", "// c")
    computed.clear()
    assert _update(project, kind).summaries_kept and not computed


@pytest.mark.parametrize(
    "option",
    [
        {"static": ["clk_b"]},
        {"same_clock": [["clk_a", "clk_b"]]},
        {"async_groups": "all"},
        {"top": ["cdc_dut"]},
    ],
    ids=["static", "same_clock", "async_groups", "top"],
)
def test_a_setting_that_changed_with_a_comment_computes_them(
    project: Path, kind: str, computed: list[int], option: dict[str, Any]
) -> None:
    _edit(project, "top.sv", "// the capture side", "// c")
    report = run_update(project, options=BuildOptions(enrich=kind == "enrich", **option))
    assert report.build is not None and not report.build.summaries_kept
    assert computed or report.build.bounded_link
    assert _as_built(project, kind, **option)


def test_a_removed_file(project: Path, kind: str, computed: list[int]) -> None:
    (project / "tb.sv").unlink()
    assert not _update(project, kind).summaries_kept and computed
    assert _as_built(project, kind)


def test_a_database_that_changed_after_the_comparison(
    project: Path, kind: str, computed: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another ``update`` wrote between the comparison and the write: the write
    compares again, and the summaries are computed after it."""
    monkeypatch.setattr(SqliteStore, "holds", lambda *_args: True)
    _edit(project, "top.sv", "`CAP_CLK", "clk_a")
    assert not _update(project, kind).summaries_kept and len(computed) == 1
    monkeypatch.undo()
    assert _as_built(project, kind)
    assert run_update(project, options=BuildOptions(enrich=kind == "enrich")).up_to_date
