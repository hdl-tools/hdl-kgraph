"""#443: in discovery order, a header is parsed in its includer, not standalone.

With no filelist, the compile order is the sorted discovery order. A header
that sorted before its includer used to be preprocessed and parsed as a unit
of its own first. A guarded header then defined its guard in the shared macro
table, so its includer's `` `include `` came out empty and an instance
silently disappeared (``body.svh`` vs ``zbody.svh``); a fragment header (a
port list, a stub branch's ``endmodule``) reported a parse error of its own.
Now every file another discovered file includes is moved after the files
that do not, so it is spliced into its includer and skipped as ``included``.
A filelist's order is the compile's own and is kept.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.discovery import discover
from hdl_kgraph.parser.preprocessor import Preprocessor
from hdl_kgraph.pipeline import (
    INCLUDE_ORDER_META,
    BuildReport,
    _include_order,
    _Inputs,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore

_DIR = "include_order"

#: (includer, header) pairs: the header sorts before its includer, then the
#: same design with the header renamed to sort after it (the control).
_PAIRS = {
    "guarded": (("guarded.sv", "body.svh"), ("guarded_late.sv", "zbody.svh")),
    "ports": (("ports_top.sv", "ports.svh"), ("ports_top_late.sv", "zports.svh")),
    "stub": (("stub_top.sv", "stub.svh"), ("stub_top_late.sv", "zstub.svh")),
}


def _copy(tmp_path: Path, fixtures_dir: Path, names: list[str]) -> Path:
    for name in names:
        shutil.copy(fixtures_dir / _DIR / name, tmp_path / name)
    return tmp_path


def _design(root: Path) -> tuple[list, list]:
    """Design facts, independent of which file a node came from."""
    graph, _, _ = SqliteStore(default_db_path(root)).load()
    nodes = sorted(
        (data["kind"].value, data["qualified_name"])
        for _, data in graph.nodes(data=True)
        if data["kind"] in (NodeKind.MODULE, NodeKind.PORT, NodeKind.INSTANCE, NodeKind.SIGNAL)
    )
    edges = sorted(
        (graph.nodes[u]["qualified_name"], graph.nodes[v]["qualified_name"], d["kind"].value)
        for u, v, d in graph.edges(data=True)
        if d["kind"] in (EdgeKind.INSTANTIATES, EdgeKind.CONNECTS)
    )
    return nodes, edges


def _skipped(report: BuildReport, root: Path) -> dict[str, str | None]:
    files = SqliteStore(default_db_path(root)).load_file_metas()
    return {f.path: f.skipped_reason for f in files}


def _build(tmp_path: Path, fixtures_dir: Path, includer: str, header: str) -> BuildReport:
    root = tmp_path / includer
    root.mkdir()
    _copy(root, fixtures_dir, ["leaf.sv", includer, header])
    return run_build(root)


@pytest.mark.parametrize("case", sorted(_PAIRS))
def test_header_sorting_before_its_includer_is_spliced_like_its_late_twin(
    tmp_path: Path, fixtures_dir: Path, case: str
) -> None:
    (early_top, early_header), (late_top, late_header) = _PAIRS[case]
    early = _build(tmp_path, fixtures_dir, early_top, early_header)
    late = _build(tmp_path, fixtures_dir, late_top, late_header)

    # The header is spliced into its includer and skipped, not parsed alone.
    assert _skipped(early, tmp_path / early_top)[early_header] == "included"
    assert _skipped(late, tmp_path / late_top)[late_header] == "included"
    assert early.skipped == late.skipped == {"included": 1}
    assert early.parsed_files == late.parsed_files == 2
    # No parse error of the header's own (before: ports.svh:2 missing `;`,
    # stub.svh:2 syntax error near endmodule).
    assert early.file_errors == late.file_errors == {}
    # The same design as the twin: top.u -> leaf is there (before: guarded
    # lost it with no error or warning, the guard already being defined).
    assert _design(tmp_path / early_top) == _design(tmp_path / late_top)
    nodes, edges = _design(tmp_path / early_top)
    assert ("instance", "top.u") in nodes
    assert ("top.u", "leaf", "instantiates") in edges
    # Warnings only from the includer (the stub's #408 both-branches ones).
    assert [w.replace(late_top, early_top) for w in late.preproc_warnings] == (
        early.preproc_warnings
    )
    if case != "stub":
        assert early.preproc_warnings == []


def test_guarded_header_keeps_its_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    report = _build(tmp_path, fixtures_dir, "guarded.sv", "body.svh")
    graph, _, meta = SqliteStore(report.db_path).load()
    instance = graph.nodes["body.svh::instance:top.u"]
    assert (instance["file"], instance["line_span"][0]) == ("body.svh", 4)
    assert json.loads(meta[INCLUDE_ORDER_META]) == ["body.svh"]
    assert report.warnings == []


def test_header_no_file_includes_still_parses_standalone(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    _copy(tmp_path, fixtures_dir, ["leaf.sv", "guarded.sv", "body.svh", "orphan.svh"])
    report = run_build(tmp_path)
    assert _skipped(report, tmp_path)["orphan.svh"] is None
    graph, _, meta = SqliteStore(report.db_path).load()
    assert "orphan.svh::module:orphan" in graph
    assert json.loads(meta[INCLUDE_ORDER_META]) == ["body.svh"]


def test_header_included_only_from_a_skipped_branch_parses_standalone_at_the_end(
    tmp_path: Path,
) -> None:
    """With defines the compile picks one branch; a header only the other
    branch includes is not spliced, so it parses standalone, after the rest."""
    (tmp_path / "a_defs.svh").write_text("`define A_W 2\n")
    (tmp_path / "top.sv").write_text(
        '`ifdef USE_A\n`include "a_defs.svh"\n`endif\nmodule top;\nendmodule\n'
    )
    report = run_build(tmp_path, options=BuildOptions(defines={"OTHER": None}))
    assert report.skipped == {}
    assert report.parsed_files == 2
    graph, files, meta = SqliteStore(report.db_path).load()
    assert json.loads(meta[INCLUDE_ORDER_META]) == ["a_defs.svh"]
    assert [f.path for f in files if f.skipped_reason is None][-1] == "a_defs.svh"
    assert any(
        d["kind"] is EdgeKind.DEFINES_MACRO and u == "file:a_defs.svh"
        for u, _, d in graph.edges(data=True)
    )


def test_filelist_order_is_kept_with_the_header_listed_first(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """A filelist is the compile's order: a header listed before its includer
    is compiled as its own unit there, exactly like a simulator does, so its
    guard is set and the includer's `include is empty (unchanged by #443)."""
    _copy(tmp_path, fixtures_dir, ["leaf.sv", "guarded.sv", "body.svh"])
    (tmp_path / "files.f").write_text("body.svh\nguarded.sv\nleaf.sv\n")
    report = run_build(tmp_path, options=BuildOptions(filelists=[tmp_path / "files.f"]))
    assert report.skipped == {}
    assert report.parsed_files == 3
    nodes, _ = _design(tmp_path)
    assert ("instance", "top.u") not in nodes
    _, _, meta = SqliteStore(report.db_path).load()
    assert json.loads(meta[INCLUDE_ORDER_META]) == []


def test_header_included_from_several_files_moves_once(tmp_path: Path) -> None:
    (tmp_path / "common.svh").write_text("`ifndef COMMON\n`define COMMON\n`define W 4\n`endif\n")
    for name in ("u1", "u2"):
        (tmp_path / f"{name}.sv").write_text(
            f'`include "common.svh"\nmodule {name}(input logic [`W-1:0] a);\nendmodule\n'
        )
    report = run_build(tmp_path)
    assert report.skipped == {"included": 1}
    assert report.file_errors == {}
    assert report.preproc_warnings == []
    _, files, meta = SqliteStore(report.db_path).load()
    assert json.loads(meta[INCLUDE_ORDER_META]) == ["common.svh"]
    assert [f.path for f in files] == ["u1.sv", "u2.sv", "common.svh"]


def _order(root: Path, options: BuildOptions | None = None) -> tuple[list[str], list[str]]:
    options = options or BuildOptions()
    ordered, moved = _include_order(discover(root), root.resolve(), options, _Inputs())
    return [f.relpath for f in ordered], moved


def test_include_order_moves_nested_headers_and_keeps_their_relative_order(
    tmp_path: Path,
) -> None:
    (tmp_path / "inc").mkdir()
    (tmp_path / "inc" / "a_inner.vh").write_text("`define INNER 1\n")
    (tmp_path / "b_outer.svh").write_text('`include "a_inner.vh"\n')
    (tmp_path / "c_top.v").write_text('`include "b_outer.svh"\nmodule c_top;\nendmodule\n')
    (tmp_path / "d_self.sv").write_text('`include "d_self.sv"\nmodule d_self;\nendmodule\n')
    (tmp_path / "e_dpi.h").write_text("int f(void);\n")
    (tmp_path / "f_user.sv").write_text('`include "e_dpi.h"\nmodule f_user;\nendmodule\n')
    ordered, moved = _order(tmp_path)
    # a_inner.vh resolves through the auto incdirs; a self-include is not an
    # includer of itself; a C header is not moved (it does not share the SV
    # macro table and is parsed as C).
    assert moved == ["b_outer.svh", "inc/a_inner.vh"]
    assert ordered == ["c_top.v", "d_self.sv", "e_dpi.h", "f_user.sv", *moved]
    # Without auto incdirs, a_inner.vh does not resolve from b_outer.svh.
    assert _order(tmp_path, BuildOptions(auto_incdirs=False))[1] == ["b_outer.svh"]


def test_include_order_of_an_include_cycle_keeps_sorted_order(tmp_path: Path) -> None:
    (tmp_path / "a.svh").write_text('`include "b.svh"\n')
    (tmp_path / "b.svh").write_text('`include "a.svh"\n')
    (tmp_path / "top.sv").write_text("module top;\nendmodule\n")
    assert _order(tmp_path) == (["top.sv", "a.svh", "b.svh"], ["a.svh", "b.svh"])


def test_include_order_without_includes_is_discovery_order(tmp_path: Path) -> None:
    (tmp_path / "a.svh").write_text("`define A 1\n")
    (tmp_path / "b.sv").write_text("module b;\nendmodule\n")
    assert _order(tmp_path) == (["a.svh", "b.sv"], [])


def test_include_order_skips_a_file_it_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file gone between discovery and the scan is not scanned; pass 0
    reports it as before."""
    (tmp_path / "a.svh").write_text("`define A 1\n")
    (tmp_path / "b.sv").write_text('`include "a.svh"\nmodule b;\nendmodule\n')

    def unreadable(self: Preprocessor, path: Path, text: str | None = None) -> list[str]:
        raise OSError("gone")

    monkeypatch.setattr(Preprocessor, "include_targets", unreadable)
    assert _order(tmp_path) == (["a.svh", "b.sv"], [])


def test_include_targets_scan(tmp_path: Path) -> None:
    for name in ("h1.svh", "h2.svh", "h3.svh", "h4.svh", "h5.svh"):
        (tmp_path / name).write_text("\n")
    text = (
        '// `include "h5.svh"\n'
        "/* a block comment\n"
        '   `include "h5.svh" */\n'
        '`include "h1.svh"\n'
        "`ifdef NEVER `include <h2.svh> `endif\n"
        "`include `HDR\n"
        '`include "missing.svh"\n'
        'initial $display("`include \\"h5.svh\\"");\n'
        '  `include "h1.svh" // twice\n'
        '/* c */ `include "h3.svh" /* `include "h5.svh" */ `include "h4.svh"\n'
    )
    (tmp_path / "top.sv").write_text(text)
    scanner = Preprocessor(base=tmp_path)
    assert scanner.include_targets(tmp_path / "top.sv") == [
        "h1.svh",
        "h2.svh",
        "h3.svh",
        "h4.svh",
    ]


def test_include_targets_leave_out_paths_outside_the_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "outside.svh").write_text("\n")
    (root / "top.sv").write_text('`include "../outside.svh"\n')
    assert Preprocessor(base=root).include_targets(root / "top.sv") == []


# -- update ---------------------------------------------------------------------


def test_update_of_a_database_built_before_443_rebuilds(tmp_path: Path, fixtures_dir: Path) -> None:
    _copy(tmp_path, fixtures_dir, ["leaf.sv", "guarded.sv", "body.svh"])
    report = run_build(tmp_path)
    conn = sqlite3.connect(report.db_path)
    with conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (INCLUDE_ORDER_META,))
    conn.close()
    assert run_update(tmp_path).up_to_date  # nothing changed: nothing to redo
    (tmp_path / "leaf.sv").write_text((tmp_path / "leaf.sv").read_text() + "// touched\n")
    update = run_update(tmp_path)
    assert update.full_rebuild_reason == "database predates the include-aware discovery order"
    _, _, meta = SqliteStore(report.db_path).load()
    assert json.loads(meta[INCLUDE_ORDER_META]) == ["body.svh"]


def test_update_of_a_database_built_before_443_without_includes_is_incremental(
    tmp_path: Path,
) -> None:
    """Nothing is moved, so the old sorted order is the order: no rebuild."""
    (tmp_path / "a.sv").write_text("module a;\nendmodule\n")
    (tmp_path / "b.sv").write_text("module b;\nendmodule\n")
    report = run_build(tmp_path)
    conn = sqlite3.connect(report.db_path)
    with conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (INCLUDE_ORDER_META,))
    conn.close()
    (tmp_path / "a.sv").write_text("module a;\n  logic x;\nendmodule\n")
    update = run_update(tmp_path)
    assert update.full_rebuild_reason is None
    assert update.reparsed == {"a.sv": "changed"}


def test_update_reparses_a_header_whose_includer_drops_it(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    _copy(tmp_path, fixtures_dir, ["leaf.sv", "guarded.sv", "body.svh"])
    run_build(tmp_path)
    (tmp_path / "guarded.sv").write_text(
        "module top(input logic ca, cb, d, output logic q);\nendmodule\n"
    )
    update = run_update(tmp_path)
    assert update.full_rebuild_reason is None
    assert update.reparsed == {"guarded.sv": "changed", "body.svh": "include order changed"}
    assert update.build is not None and update.build.skipped == {}
