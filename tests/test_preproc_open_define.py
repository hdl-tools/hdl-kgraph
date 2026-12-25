"""#755: a macro that a source defines only without another one.

A compile without defines reads the `` `define `` of `` `ifndef X `` / `` `define Y `` /
`` `endif ``, but one with X does not. The build took Y as defined in every compile and
dropped the other branches of each `` `ifdef `` on it, without a warning.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.preprocessor import MacroTable, PreprocessedFile, Preprocessor
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage import ir_codec
from hdl_kgraph.storage.sqlite_store import SqliteStore

_OPEN = "`ifndef X\n`define Y\n`endif\n"
_TEST = "`ifdef Y\nyes\n`else\nno\n`endif\n"

#: What stands before a test of Y -> what is kept, the skipped side in brackets.
_BEFORE = {
    "open": (_OPEN, "yes [no]"),
    "always": ("`define Y\n", "yes"),
    "default": ("`ifndef Y\n`define Y\n`endif\n", "yes"),
    "nowhere": ("", "[yes] no"),
    "skipped": ("`ifdef X\n`define Y\n`endif\n", "[yes] no"),
    "else": ("`ifdef X\n`else\n`define Y\n`endif\n", "yes [no]"),
    # All branches define it, or not all.
    "all": ("`ifdef X\n`define Y 1\n`else\n`define Y 2\n`endif\n", "yes"),
    "all of three": (
        "`ifdef X\n`define Y 1\n`elsif Z\n`define Y 2\n`else\n`define Y 3\n`endif\n",
        "yes",
    ),
    "two of three": ("`ifdef X\n`define Y 1\n`elsif Z\n`else\n`define Y 3\n`endif\n", "yes [no]"),
    "all of nested ones": (
        "`ifndef X\n`ifdef Z\n`define Y 1\n`else\n`define Y 2\n`endif\n"
        "`else\n`define Y 3\n`endif\n",
        "yes",
    ),
    "a nested one not": (
        "`ifndef X\n`ifdef Z\n`define Y 1\n`endif\n`else\n`define Y 3\n`endif\n",
        "[yes] no",
    ),
    # The macros of a guarded header come with its guard.
    "guard": ("`ifndef H\n`define H\n`define Y\n`endif\n", "yes"),
    "guard last": ("`ifndef H\n`define Y\n`define H\n`endif\n", "yes"),
    "guard of two names": ("`ifndef (H || G)\n`define H\n`define Y\n`endif\n", "yes"),
    "guards in guards": (
        "`ifndef G\n`define G\n`ifndef H\n`define H\n`define Y\n`endif\n`endif\n",
        "yes",
    ),
    "a guard with another branch": (
        "`ifndef W\n`define W 8\n`define Y\n`else\n`define Z\n`endif\n",
        "yes [no]",
    ),
    "open in a guard": (f"`ifndef H\n`define H\n{_OPEN}`endif\n", "yes [no]"),
    # A default, also behind an open one.
    "default in else": ("`ifdef Y\n`else\n`define Y 8\n`endif\n", "yes"),
    "default behind open": (f"{_OPEN}`ifndef Y\n`define Y 8\n`endif\n", "yes"),
    "always behind open": (f"{_OPEN}`define Y 8\n", "yes"),
    # Defined before, and set again in a branch.
    "redefined": ("`define Y 1\n`ifndef X\n`define Y 2\n`endif\n", "yes"),
    "undefined and redefined": (
        "`define Y 1\n`ifndef X\n`undef Y\n`define Y 2\n`endif\n",
        "yes",
    ),
    "undefined": ("`define Y\n`ifndef X\n`undef Y\n`endif\n", "[yes] no"),
    "undefined, and defined in another branch": (
        "`define Y\n`ifndef X\n`undef Y\n`endif\n`ifndef Z\n`define Y\n`endif\n",
        "yes [no]",
    ),
    "undefined, and defined in another skipped branch": (
        "`define Y\n`ifdef X\n`undef Y\n`endif\n`ifdef Z\n`define Y\n`endif\n",
        "yes [no]",
    ),
    "undefineall": (
        "`define Y\n`ifndef X\n`undefineall\n`endif\n`ifndef Z\n`define Y\n`endif\n",
        "yes [no]",
    ),
    "skipped undefineall": (
        "`define Y\n`ifdef X\n`undefineall\n`elsif Z\n`define Y\n`endif\n",
        "yes [no]",
    ),
}

#: A test of Y inside of a conditional: the text before it, and what is kept.
_INSIDE = {
    "its branch": ("`ifndef X\n`define Y\n", "yes"),
    "the other branch": ("`ifndef X\n`define Y\n`else\n", "[yes] [no]"),
    "a skipped branch": ("`ifdef X\n`define Y\n", "[yes]"),
    "a skipped branch that may not": ("`ifdef X\n`ifndef Z\n`define Y\n`endif\n", "[yes] [no]"),
    # Under the condition that defines it, every compile has it.
    "the same condition": (f"{_OPEN}`ifndef X\n", "yes"),
    "another condition": (f"{_OPEN}`ifndef Z\n", "yes [no]"),
    "one of two conditions": (
        "`ifndef X\n`ifndef Z\n`define Y\n`endif\n`endif\n`ifndef X\n",
        "yes [no]",
    ),
    "either definition": (f"{_OPEN}`ifndef Z\n`define Y\n`endif\n`ifndef Z\n", "yes"),
    "a condition that changed": (f"{_OPEN}`undef X\n`ifndef X\n", "yes [no]"),
    "a definition where it is defined": (
        f"{_OPEN}`ifndef Y\n`else\n`define Y 3\n`endif\n`ifndef Z\n",
        "yes [no]",
    ),
}


def _words(pp: PreprocessedFile) -> str:
    return " ".join(
        f"[{word}]" if origin.ambiguous else word
        for line, origin in zip(pp.text.split("\n"), pp.line_map, strict=False)
        for word in line.split()
    )


def _state(table: MacroTable) -> tuple[Any, ...]:
    return table.plain, table.optional, table.undone, {n for n in "HXYZ" if table.defined(n)}


def _read(root: Path, table: MacroTable, text: str) -> str:
    """What a unit keeps. Its events, as stored, must change *table* as it did, and
    undoing them must give the table that it started from."""
    (root / "t.sv").write_text(text)
    first = table.copy()
    pp = Preprocessor(base=root, branch_mode="both", macros=table).preprocess(root / "t.sv")
    replayed = first.copy()
    stored = ir_codec.macro_events_to_json(pp.macro_events)
    for event in ir_codec.macro_events_from_json(stored):
        replayed.apply(event)
    assert _state(replayed) == _state(table)
    assert _state(table.before(pp)) == _state(first)
    assert first.stale_dependency(pp.macro_deps_json()) is None
    return _words(pp)


@pytest.mark.parametrize("case", _BEFORE)
@pytest.mark.parametrize("apart", [False, True], ids=["one-file", "earlier-file"])
def test_which_branches_of_a_test_are_kept(tmp_path: Path, case: str, apart: bool) -> None:
    before, kept = _BEFORE[case]
    table = MacroTable()
    if apart:
        _read(tmp_path, table, before)
        before = ""
    assert _read(tmp_path, table, before + _TEST) == kept


@pytest.mark.parametrize("case", _INSIDE)
def test_what_is_known_inside_of_a_branch(tmp_path: Path, case: str) -> None:
    before, kept = _INSIDE[case]
    ends = before.count("`if") - before.count("`endif")
    assert _read(tmp_path, MacroTable(), before + _TEST + ends * "`endif\n") == kept


def test_a_macro_state_is_compared_with_its_conditions(tmp_path: Path) -> None:
    """A unit that tests Y under `` `ifndef X `` reads otherwise if Y is defined under Z."""
    tables = []
    for condition in ("X", "Z"):
        tables.append(MacroTable())
        _read(tmp_path, tables[-1], _OPEN.replace("X", condition))
    (tmp_path / "t.sv").write_text(f"`ifndef X\n{_TEST}`endif\n")
    pp = Preprocessor(base=tmp_path, branch_mode="both", macros=tables[0].copy()).preprocess(
        tmp_path / "t.sv"
    )
    stored = pp.macro_deps_json()
    assert tables[0].stale_dependency(stored) is None
    assert tables[1].stale_dependency(stored) == "`Y changed"


_TOP = """module top(input logic ca, cb, d, output logic q);
  logic a;
  always_ff @(posedge ca) a <= d;
`ifdef Y
  always_ff @(posedge ca) q <= a;
`else
  always_ff @(posedge cb) q <= a;
`endif
endmodule
"""


def _build(root: Path, files: dict[str, str], **options: Any) -> list[tuple[str, str, str, float]]:
    """The crossings of a build, the same from both builders."""
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text)
    report = run_build(root, options=BuildOptions(**options))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    return _rows(root)


def _rows(root: Path) -> list[tuple[str, str, str, float]]:
    store = SqliteStore(default_db_path(root))
    found = json.loads(json.dumps(summary.clock_summary(store.load()[0])))
    assert found == json.loads(store.load_summary("clock_domains"))
    return sorted(
        (s["signal_name"], s["driver_domain"], s["reader_domain"], s["confidence"])
        for s in found["cdc_suspects"]
    )


@pytest.mark.parametrize("place", ["same file", "earlier file", "header", "header of both"])
@pytest.mark.parametrize(
    ("define", "confidence"),
    [
        ("open", 0.6),
        ("always", None),
        ("default", None),
        ("nowhere", 1.0),
        ("skipped", 1.0),
    ],
)
def test_the_crossing_of_the_other_compile_is_listed(
    tmp_path: Path, define: str, confidence: float | None, place: str
) -> None:
    text = _BEFORE[define][0]
    guarded = f"`ifndef CFG_SVH\n`define CFG_SVH\n{text}`endif\n"
    files = {
        "same file": {"top.sv": text + _TOP},
        "earlier file": {"a.sv": text, "top.sv": _TOP},
        "header": {"cfg.svh": guarded, "top.sv": '`include "cfg.svh"\n' + _TOP},
        "header of both": {
            "a.sv": '`include "cfg.svh"\nmodule a(input logic d);\nendmodule\n',
            "cfg.svh": guarded,
            "top.sv": '`include "cfg.svh"\n' + _TOP,
        },
    }[place]
    rows = [] if confidence is None else [("a", "ca", "cb", confidence)]
    assert _build(tmp_path / "all", files) == rows
    if define == "open":
        assert _build(tmp_path / "x", files, defines={"X": None}) == [("a", "ca", "cb", 1.0)]


def test_a_default_behind_it_is_another_text(tmp_path: Path) -> None:
    """The compile with X reads the default, so the select may take either bit (#664)."""
    top = (
        "module top(input logic ca, cb, a, b, output logic q);\n  logic [1:0] v;\n"
        "  always_ff @(posedge ca) v[0] <= a;\n  always_ff @(posedge cb) v[1] <= b;\n"
        "  always_ff @(posedge cb) q <= v[`IDX];\nendmodule\n"
    )
    default = "`ifndef IDX\n`define IDX 0\n`endif\n"
    files = {"a.sv": "`ifndef X\n`define IDX 1\n`endif\n", "b.sv": default, "top.sv": top}
    both, always = tmp_path / "both", tmp_path / "always"
    assert _build(both, files) == [("v", "ca", "cb", 1.0)]
    assert _build(tmp_path / "x", files, defines={"X": None}) == [("v", "ca", "cb", 1.0)]
    files["a.sv"] = "`define IDX 1\n"
    assert _build(always, files) == []
    (both / "a.sv").write_text(files["a.sv"])
    run_update(both)
    assert _rows(both) == []


_PAIR = """`ifdef Y
  always_ff @(posedge ca) a <= d;
`else
  always_ff @(posedge cb) a <= d;
`endif
"""
_BOTH = f"""module top(input logic ca, cb, d, output logic q);
  logic a;
{_PAIR}%s{_PAIR.replace("a <= d", "q <= a")}endmodule
"""


@pytest.mark.parametrize(
    ("between", "excluded"),
    [
        ("", True),
        ("`undef Z\n", True),
        ("`undef Y\n", False),
        ("`ifdef Z\n`define Y 3\n`endif\n", False),
        ("`undefineall\n", False),
        ('`include "y.svh"\n', False),
    ],
)
def test_the_branches_of_one_module_exclude_each_other(
    tmp_path: Path, between: str, excluded: bool
) -> None:
    """Y is the same at both tests, whatever an earlier file says, unless the file
    sets it in between."""
    files = {"a.sv": _OPEN, "top.sv": _BOTH % between, "y.svh": "`undef Y\n"}
    assert (_build(tmp_path, files) == []) == excluded


def test_the_branches_of_two_files_do_not(tmp_path: Path) -> None:
    """Y may be another in each file, as here."""
    one = "module one(input logic ca, cb, d, output logic a);\n" + _PAIR + "endmodule\n"
    top = (
        "module top(input logic ca, cb, d, output logic q);\n  logic a;\n"
        "  one u(.*);\n" + _PAIR.replace("a <= d", "q <= a") + "endmodule\n"
    )
    files = {"a.sv": _OPEN, "one.sv": one, "s.sv": "`undef Y\n", "top.sv": top}
    assert ("a", "ca", "cb", 1.0) in _build(tmp_path, files)


def _tables(root: Path) -> list[Any]:
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    nodes = sorted(
        (n, json.dumps(d, sort_keys=True, default=str)) for n, d in graph.nodes(data=True)
    )
    edges = sorted(
        (u, v, json.dumps(d, sort_keys=True, default=str)) for u, v, d in graph.edges(data=True)
    )
    return [nodes, edges, store.load_summary("clock_domains"), store.load_summary("reset_domains")]


_KINDS: dict[str, str | None] = {
    "open": _OPEN,
    "under Z": _OPEN.replace("X", "Z"),
    "always": "`define Y\n",
    "skipped": "`ifdef X\n`define Y\n`endif\n",
    "all": _BEFORE["all"][0],
    "undefined": "`define Y\n`ifndef X\n`undef Y\n`endif\n",
    "no file": None,
}


@pytest.mark.parametrize("bounded", [True, False])
@pytest.mark.parametrize("place", ["cfg.svh", "b_cfg.sv"])
def test_update_is_a_build_when_the_define_changes(
    tmp_path: Path, place: str, bounded: bool
) -> None:
    """In a header that two files include with different macros before it, or in an
    earlier file. The header, or the file, also goes and comes back."""
    root = tmp_path / "p"
    root.mkdir()
    include = '`include "cfg.svh"\n' if place == "cfg.svh" else ""
    inner = _TOP.replace("module top", "module inner")
    files = {
        "a.sv": include + inner,
        "c.sv": f"`define X\n{include}" + _TOP.replace("module top", "module other"),
        "d.sv": f"`undef X\n{include}`ifndef X\n" + _TOP + "`endif\n",
        "e.sv": _BOTH.replace("module top", "module pair") % "",
    }
    for name, text in files.items():
        (root / name).write_text(text)
    options = BuildOptions(bounded_link=bounded)
    run_build(root, options=options)
    for number, kind in enumerate([*_KINDS, *reversed(_KINDS), "open", "all", "open"]):
        text = _KINDS[kind]
        if text is None:
            (root / place).unlink(missing_ok=True)
        else:
            (root / place).write_text(text)
        run_update(root, options=options)
        fresh = tmp_path / f"fresh{number}"
        shutil.copytree(root, fresh, ignore=shutil.ignore_patterns(".hdl-kgraph"))
        run_build(fresh, options=options)
        assert _tables(root) == _tables(fresh), f"{number}: {kind}"


def test_update_replays_the_state_of_a_stored_file(tmp_path: Path) -> None:
    """The file with the `` `define `` is not read again, only its stored events."""
    _build(tmp_path, {"a.sv": _OPEN, "top.sv": _TOP})
    (tmp_path / "top.sv").write_text(_TOP.replace("a <= d", "a <= !d"))
    assert run_update(tmp_path).reparsed == {"top.sv": "changed"}
    assert _rows(tmp_path) == [("a", "ca", "cb", 0.6)]


def test_both_builders_read_the_fixture_alike(tmp_path: Path, fixtures_dir: Path) -> None:
    source = fixtures_dir / "preproc_open_define"
    files = {path.name: path.read_text() for path in source.iterdir()}
    assert _build(tmp_path, files) == [("a", "ca", "cb", 0.6)]
