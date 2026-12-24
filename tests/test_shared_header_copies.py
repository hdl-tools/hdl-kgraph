"""#512: one header in like-named modules of several files.

The header's processes and instances were stored once, and their names resolved
in the last file's module: a crossing in another one was not listed. Now each
module has its own copy of them. The `update` cases are in
``test_incremental_equivalence.py``.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph.header_copies import split_header_copies
from hdl_kgraph.ids import header_copy_id, parse_node_id
from hdl_kgraph.merge import run_merge
from hdl_kgraph.parser.base import FileIR
from hdl_kgraph.parser.preprocessor import LineOrigin
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind

_WARNING = (
    "module 'top' is defined in {}, each with {} included in it: every one is analysed, though a "
    "compile takes only one; leave the others out of the build (`exclude`, or a filelist)"
)


def _write(root: Path, fixtures_dir: Path, files: dict[str, str]) -> Path:
    """*files*: name in the project -> fixture of one of the two folders."""
    root.mkdir(exist_ok=True)
    for name, fixture in files.items():
        folders = [fixtures_dir / d for d in ("shared_header_copies", "update_shared_header")]
        source = next(d / fixture for d in folders if (d / fixture).is_file())
        (root / name).write_text(source.read_text())
    return root


def _crossings(root: Path) -> list[tuple[str, str, str]]:
    """(net, launching process or instance, capturing process) of each crossing."""
    with contextlib.closing(sqlite3.connect(default_db_path(root))) as conn:
        sql = "SELECT payload FROM summaries WHERE name = 'clock_domains'"
        rows = json.loads(conn.execute(sql).fetchone()[0])["cdc_suspects"]
    return sorted((r["signal_id"], r["driver_id"], r["reader_id"]) for r in rows)


def _launchers(root: Path) -> list[str]:
    """The file of the module each crossing is launched in."""
    return [
        re.split("@in:|::", driver)[-1 if "@in:" in driver else 0]
        for _, driver, _ in _crossings(root)
    ]


def _node_ids(root: Path) -> set[str]:
    with contextlib.closing(sqlite3.connect(default_db_path(root))) as conn:
        return {row[0] for row in conn.execute("SELECT id FROM nodes")}


# `a.sv` and `b.sv` have no crossing, `c.sv` does. The names in the project decide
# the compile order.
_FIRST = {"m1.sv": "c.sv", "m2.sv": "a.sv"}
_LAST = {"m1.sv": "a.sv", "m2.sv": "c.sv"}
_THREE = {"m1.sv": "a.sv", "m2.sv": "c.sv", "m3.sv": "b.sv"}
_INST = {"cap.svh": "cap_inst.svh", "ff.sv": "ff.sv"}
_CAP = {"cap.svh": "cap.svh"}


@pytest.mark.parametrize("swapped", [False, True], ids=["by-name", "swapped"])
@pytest.mark.parametrize(
    ("files", "launched"),
    [
        (_FIRST | _CAP, "m1.sv"),
        (_LAST | _CAP, "m2.sv"),
        (_THREE | _CAP, "m2.sv"),
        (_FIRST | _INST, "m1.sv"),
        (_LAST | _INST, "m2.sv"),
        (_THREE | _INST, "m2.sv"),
        (
            {"m1.sv": "launch_cross.sv", "m2.sv": "launch_same.sv", "launch.svh": "launch.svh"},
            "m1.sv",
        ),
        (
            {"m1.sv": "launch_same.sv", "m2.sv": "launch_cross.sv", "launch.svh": "launch.svh"},
            "m2.sv",
        ),
    ],
    ids=[
        "first",
        "last",
        "middle",
        "first-instance",
        "last-instance",
        "middle-instance",
        "first-launch",
        "last-launch",
    ],
)
def test_the_crossing_is_listed_for_the_module_that_has_it(
    tmp_path: Path, fixtures_dir: Path, files: dict[str, str], launched: str, swapped: bool
) -> None:
    root = _write(tmp_path / "p", fixtures_dir, files)
    options = BuildOptions()
    if swapped:
        names = sorted((n for n in files if n.endswith(".sv")), reverse=True)
        (root / "files.f").write_text("\n".join(names) + "\n")
        options = BuildOptions(filelists=[root / "files.f"])
    run_build(root, options=options)
    assert _launchers(root) == [launched]


def test_the_crossing_is_listed_below_a_module_that_instantiates_the_name(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    root = _write(tmp_path / "p", fixtures_dir, _FIRST | _CAP | {"soc.sv": "soc.sv"})
    for name in _FIRST:
        path = root / name
        path.write_text(path.read_text().replace("module top", "module core"))
    run_build(root)
    assert _launchers(root) == ["m1.sv"]


def test_a_header_in_a_header_is_copied_too(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _write(tmp_path / "p", fixtures_dir, _FIRST | _CAP | {"outer.svh": "outer.svh"})
    for name in _FIRST:
        path = root / name
        path.write_text(path.read_text().replace("cap.svh", "outer.svh"))
    run_build(root)
    assert _crossings(root) == [
        (
            "m1.sv::signal:top.a_q",
            "m1.sv::process:top.always@4",
            "cap.svh::process:top.always@1@in:m1.sv",
        )
    ]


def test_like_named_modules_in_the_branches_of_one_file(tmp_path: Path, fixtures_dir: Path) -> None:
    """Both branches of `arms.sv` hold the header, and so does another file: four
    modules' worth of it, of which the selected branch has the crossing."""
    root = _write(tmp_path / "p", fixtures_dir, {"arms.sv": "arms.sv"} | _CAP)
    run_build(root)
    alone = _crossings(root)
    assert [driver for _, driver, _ in alone] == ["arms.sv::process:top.always@12"]
    assert not any("@in:" in node_id for node_id in _node_ids(root))
    _write(root, fixtures_dir, {"z.sv": "a.sv"})
    run_build(root)
    assert [driver for _, driver, _ in _crossings(root)] == ["arms.sv::process:top.always@12"]
    copies = {n for n in _node_ids(root) if n.startswith("cap.svh::process")}
    # The first branch's copy has the plain id, which `z.sv` has too; the second
    # one's differs already. Its module has an id of its own.
    assert copies == {
        "cap.svh::process:top.always@1@in:arms.sv",
        "cap.svh::process:top.always@1@1",
        "cap.svh::process:top.always@1@in:z.sv",
    }


_RICH = {
    "m1.sv": "rich_cross.sv",
    "m2.sv": "rich_same.sv",
    "rich.svh": "rich.svh",
    "ff.sv": "ff.sv",
}


def _view(root: Path) -> list[tuple[Any, ...]]:
    """The crossings, without what names the file and line of the header's text."""
    with contextlib.closing(sqlite3.connect(default_db_path(root))) as conn:
        sql = "SELECT payload FROM summaries WHERE name = 'clock_domains'"
        rows = json.loads(conn.execute(sql).fetchone()[0])["cdc_suspects"]
    return sorted(
        (
            r["signal_name"],
            r["driver_domain"],
            r["reader_domain"],
            r["confidence"],
            str(r["synchronizer"]),
            str(r.get("why")),
            r["occurrence_count"],
        )
        for r in rows
    )


@pytest.mark.parametrize(
    "files",
    [_FIRST | _CAP, _THREE | _INST, _RICH, _THREE | {"cap.svh": "cap_net.svh"}],
    ids=["process", "instance", "task-generate-array", "own-net"],
)
def test_a_header_gives_what_its_lines_in_the_files_give(
    tmp_path: Path, fixtures_dir: Path, files: dict[str, str]
) -> None:
    root = _write(tmp_path / "p", fixtures_dir, files)
    run_build(root)
    written = _write(tmp_path / "w", fixtures_dir, files)
    for header in written.glob("*.svh"):
        for path in written.glob("*.sv"):
            line = f'  `include "{header.name}"\n'
            path.write_text(path.read_text().replace(line, header.read_text()))
        header.unlink()
    run_build(written)
    assert _view(root) == _view(written) != []


def test_every_declaration_of_the_header_has_one_scope(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _write(tmp_path / "p", fixtures_dir, _RICH)
    run_build(root)
    with contextlib.closing(sqlite3.connect(default_db_path(root))) as conn:
        assert (
            conn.execute(
                "SELECT dst FROM edges WHERE kind = 'declares' GROUP BY dst "
                "HAVING COUNT(DISTINCT src) > 1"
            ).fetchall()
            == []
        )
    held = {n for n in _node_ids(root) if n.startswith("rich.svh::")}
    plain = {n.partition("@in:")[0] for n in held}
    kinds = {n.partition("::")[2].partition(":")[0] for n in plain}
    assert {"process", "instance", "task", "signal", "parameter"} <= kinds
    assert held == {f"{n}@in:{f}" for n in plain for f in ("m1.sv", "m2.sv")}


def test_a_false_path_through_a_black_box_of_the_header(tmp_path: Path, fixtures_dir: Path) -> None:
    """`u_bb/A` is on `a_q` in both modules. Only the first module's net was
    waived; `b_q` is on no pin and stays listed."""
    files = {"m1.sv": "bb_first.sv", "m2.sv": "bb_last.sv", "bb.svh": "bb.svh", "c.sdc": "bb.sdc"}
    root = _write(tmp_path / "p", fixtures_dir, files)
    run_build(root)
    assert [net for net, _, _ in _crossings(root)] == ["m1.sv::signal:top.b_q"]
    (root / "c.sdc").unlink()
    run_build(root)
    nets = ["m1.sv::signal:top.b_q", "m2.sv::signal:top.a_q"]
    assert [net for net, _, _ in _crossings(root)] == nets


def test_lint_reads_each_module_with_its_header(tmp_path: Path, fixtures_dir: Path) -> None:
    """It reported `q` as undriven and `a_q` as unread in the earlier module."""
    root = _write(tmp_path / "p", fixtures_dir, _FIRST | _CAP)
    run_build(root)
    db = str(default_db_path(root))
    result = CliRunner().invoke(main, ["lint", "--db", db, "--json"])
    findings = json.loads(result.stdout)["findings"]
    assert {f["check"] for f in findings} == {"dead-module"}


def test_ids_are_as_before_where_module_names_differ(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _write(tmp_path / "p", fixtures_dir, _FIRST | _CAP)
    path = root / "m2.sv"
    path.write_text(path.read_text().replace("module top", "module other"))
    report = run_build(root)
    processes = {n for n in _node_ids(root) if n.startswith("cap.svh::")}
    assert processes == {"cap.svh::process:top.always@1", "cap.svh::process:other.always@1"}
    assert report.warnings == []


def test_ids_are_as_before_for_a_module_that_stands_in_a_header(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """Two files include the file of one module: that is one module."""
    root = _write(tmp_path / "p", fixtures_dir, {"top.svh": "c.sv"} | _CAP)
    for name in ("m1.sv", "m2.sv"):
        (root / name).write_text('`include "top.svh"\n')
    report = run_build(root)
    assert {n for n in _node_ids(root) if n.startswith("cap.svh::")} == {
        "cap.svh::process:top.always@1"
    }
    assert _launchers(root) == ["top.svh"]
    assert report.warnings == []


def test_like_named_modules_without_a_shared_header_give_no_warning(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """A header that declares nothing in them is not shared in this sense."""
    root = _write(tmp_path / "p", fixtures_dir, _FIRST)
    (root / "cap.svh").write_text("`define WIDTH 4\n")
    assert run_build(root).warnings == []


@pytest.mark.parametrize(
    ("files", "modules"),
    [
        (_FIRST | _CAP, "m1.sv and m2.sv"),
        (_THREE | _CAP, "m1.sv, m2.sv and m3.sv"),
        ({f"m{n}.sv": "a.sv" for n in range(6)} | _CAP, "m0.sv, m1.sv, m2.sv, m3.sv and 2 more"),
    ],
    ids=["two", "three", "six"],
)
def test_the_build_says_that_the_modules_share_a_header(
    tmp_path: Path, fixtures_dir: Path, files: dict[str, str], modules: str
) -> None:
    root = _write(tmp_path / "p", fixtures_dir, files)
    assert run_build(root).warnings == [_WARNING.format(modules, "cap.svh")]


def test_merge_copies_the_header_as_a_build_does(tmp_path: Path, fixtures_dir: Path) -> None:
    """Each block's database has the plain ids: the other file is not in it."""
    root = _write(tmp_path / "p", fixtures_dir, _FIRST | _CAP)
    sources = []
    for name in _FIRST:
        filelist = root / f"{name}.f"
        filelist.write_text(f"{name}\n")
        sources.append(tmp_path / f"{name}.db")
        run_build(root, db_path=sources[-1], options=BuildOptions(filelists=[filelist]))
    report = run_merge(sources, default_db_path(root))
    assert _launchers(root) == ["m1.sv"]
    assert _WARNING.format("m1.sv and m2.sv", "cap.svh") in report.warnings


def test_the_id_of_a_copy() -> None:
    node = "h.svh::process:top.always@1"
    assert header_copy_id(node, "rtl/a.sv::module:top") == f"{node}@in:rtl/a.sv"
    # What the file does not tell apart keeps the whole id.
    for home in ("a.sv::module:top@9", "a.sv::interface:top"):
        assert header_copy_id(node, home) == f"{node}@in:{home}"
    for home in ("rtl/a.sv::module:top", "a.sv::interface:top"):
        copy = header_copy_id("h.svh::instance:top.g.u", home)
        assert parse_node_id(copy) == (NodeKind.INSTANCE, "u")


@pytest.mark.parametrize("kind", ["module", "interface"])
def test_nested_modules_and_interfaces_are_told_apart(kind: str) -> None:
    """The outermost module counts, of whatever kind, and nothing is changed in
    place: the stored parse results keep the plain ids."""

    def unit(path: str, kind: str, body: list[str]) -> FileIR:
        lines = [
            LineOrigin(file=path, line=1),
            *(LineOrigin(file="h.svh", line=n) for n, _ in enumerate(body, 1)),
            LineOrigin(file=path, line=2),
        ]
        text = "\n".join([f"{kind} top;", *body, f"end{kind}"]) + "\n"
        return SystemVerilogParser().parse(Path(path), text, line_map=lines)

    body = ["logic x;"] if kind == "interface" else ["module inner;", "logic x;", "endmodule"]
    irs = [unit("a.sv", "module", body), unit("b.sv", kind, body)]
    before = [[n.id for n in ir.nodes] for ir in irs]
    split = split_header_copies(irs)
    assert [[n.id for n in ir.nodes] for ir in irs] == before
    plain = (
        {"h.svh::signal:top.x"}
        if kind == "interface"
        else {"h.svh::module:top.inner", "h.svh::signal:top.inner.x"}
    )
    second = "b.sv" if kind == "module" else "b.sv::interface:top"
    assert {n.id for ir in split for n in ir.nodes if n.file == "h.svh"} == {
        f"{node_id}@in:{home}" for node_id in plain for home in ("a.sv", second)
    }
    assert split_header_copies(split) == split
