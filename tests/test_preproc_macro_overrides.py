"""#771: a macro whose earlier text a branch overrides.

`` `define IDX 0 ``, then `` `define IDX 1 `` under `` `ifndef S ``: the build without defines
has 1, a compile with S has 0. The build took the macro as one with one text, so the crossing
of the bit that the other compile reads was missing without a warning.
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

#: Definitions of M: {one} is the text of the compile without defines, {other} the one of
#: a compile with S.
_TWO_TEXTS = {
    "override": "`define M {other}\n`ifndef S\n`define M {one}\n`endif\n",
    "undef and override": "`define M {other}\n`ifndef S\n`undef M\n`define M {one}\n`endif\n",
    "in the else": "`define M {other}\n`ifdef S\n`else\n`define M {one}\n`endif\n",
    "skipped branch": "`define M {one}\n`ifdef S\n`undef M\n`define M {other}\n`endif\n",
    "both branches": "`ifdef S\n`define M {other}\n`else\n`define M {one}\n`endif\n",
    "default behind": "`ifndef S\n`define M {one}\n`endif\n`ifndef M\n`define M {other}\n`endif\n",
    "changed if defined": (
        "`ifdef S\n`else\n`define M {one}\n`endif\n`ifndef M\n`define M {other}\n`endif\n"
        "`ifdef T\n`undef M\n`define M {one}\n`endif\n"
    ),
}
#: Every compile has {one}, though not all by the same directive.
_ONE_TEXT = {
    "redefined": "`define M {other}\n`undef M\n`define M {one}\n",
    "redefined behind it": _TWO_TEXTS["undef and override"] + "`undef M\n`define M {one}\n",
    "redefined behind a skipped one": "`ifdef S\n`define M {other}\n`endif\n`define M {one}\n",
    "all undefined behind it": _TWO_TEXTS["override"] + "`undefineall\n`define M {one}\n",
    "same text": "`define M {one}\n`ifndef S\n`undef M\n`define M {one}\n`endif\n",
    "both branches override it": (
        "`define M {other}\n`ifdef S\n`undef M\n`define M {one}\n`else\n`undef M\n"
        "`define M {one}\n`endif\n"
    ),
    "in an include guard": (
        "`define M {other}\n`ifndef CFG_SVH\n`define CFG_SVH\n`undef M\n`define M {one}\n`endif\n"
    ),
    "in a guard that defines its macro last": (
        "`define M {other}\n`ifndef CFG_SVH\n`undef M\n`define M {one}\n`define CFG_SVH\n`endif\n"
    ),
}
_HEAD = """module take #(parameter int I = 1) (input logic ck, input logic [1:0] v, output logic q);
  always_ff @(posedge ck) q <= v[I];
endmodule
module top(input logic ca, cb, a, b, output logic q, output logic [1:0] p);
  logic [1:0] v;
  logic x, y;
  always_ff @(posedge ca) {v[0], x} <= {a, a};
  always_ff @(posedge cb) {v[1], y} <= {b, b};
"""
#: Uses of M: its text in a compile with S and in one without, and the code.
_USES = {
    "index": ("0", "1", "always_ff @(posedge cb) q <= v[`M];"),
    "range": ("1:0", "1:1", "always_ff @(posedge cb) p <= v[`M];"),
    "width": ("2", "1", "always_ff @(posedge cb) p <= v[1 -: `M];"),
    "override": ("0", "1", "take #(.I(`M)) u (.ck(cb), .v(v), .q(q));"),
    "select": ("v[0]", "v[1]", "always_ff @(posedge cb) q <= `M;"),
}


def _build(root: Path, files: dict[str, str], **options: Any) -> list[tuple[str, str, float]]:
    """The crossings of a build, the same from both builders."""
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text)
    report = run_build(root, options=BuildOptions(**options))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    return _rows(root)


def _rows(root: Path) -> list[tuple[str, str, float]]:
    store = SqliteStore(default_db_path(root))
    found = json.loads(json.dumps(summary.clock_summary(store.load()[0])))
    assert found == json.loads(store.load_summary("clock_domains"))
    return sorted(
        (s["signal_name"], s["driver_domain"], s["confidence"]) for s in found["cdc_suspects"]
    )


@pytest.mark.parametrize("use", _USES)
@pytest.mark.parametrize("form", _TWO_TEXTS)
def test_the_crossing_of_the_other_text_is_listed(tmp_path: Path, form: str, use: str) -> None:
    other, one, code = _USES[use]
    text = _TWO_TEXTS[form].format(one=one, other=other) + f"{_HEAD}  {code}\nendmodule\n"
    row = [("v", "ca", 1.0)]
    assert _build(tmp_path / "all", {"top.sv": text}) == row
    assert _build(tmp_path / "s", {"top.sv": text}, defines={"S": None}) == row
    assert _build(tmp_path / "none", {"top.sv": text}, defines={"NONE": None}) == []


@pytest.mark.parametrize("use", _USES)
@pytest.mark.parametrize("form", _ONE_TEXT)
def test_a_text_that_every_compile_has_is_certain(tmp_path: Path, form: str, use: str) -> None:
    other, one, code = _USES[use]
    text = _ONE_TEXT[form].format(one=one, other=other) + f"{_HEAD}  {code}\nendmodule\n"
    assert _build(tmp_path / "all", {"top.sv": text}) == []


@pytest.mark.parametrize("form", _TWO_TEXTS)
def test_a_macro_that_names_a_whole_net_keeps_its_text(tmp_path: Path, form: str) -> None:
    """The decision of #511: a use has the text of a compile without defines."""
    text = _TWO_TEXTS[form].format(one="y", other="x") + _HEAD
    text += "  always_ff @(posedge cb) q <= `M;\nendmodule\n"
    assert _build(tmp_path / "all", {"top.sv": text}) == []


@pytest.mark.parametrize("place", ["earlier file", "header", "header of both"])
@pytest.mark.parametrize("form", ["override", "undef and override", "redefined behind it"])
def test_the_macro_is_set_in_another_file(tmp_path: Path, form: str, place: str) -> None:
    config = {**_TWO_TEXTS, **_ONE_TEXT}[form].format(one="1", other="0")
    guarded = f"`ifndef CFG_SVH\n`define CFG_SVH\n{config}`endif\n"
    top = f"{_HEAD}  always_ff @(posedge cb) q <= v[`M];\nendmodule\n"
    include = '`include "cfg.svh"\n'
    files = {
        "earlier file": {"a.sv": config, "top.sv": top},
        "header": {"cfg.svh": guarded, "top.sv": include + top},
        "header of both": {
            "a.sv": include + "module a(input logic d);\nendmodule\n",
            "cfg.svh": guarded,
            "top.sv": include + top,
        },
    }[place]
    expected = [("v", "ca", 1.0)] if form in _TWO_TEXTS else []
    assert _build(tmp_path, files) == expected


# -- at which uses there is another text ----------------------------------------------

_OPEN = "`define M 0\n`ifndef S\n`undef M\n`define M 1\n`endif\n"
#: Text -> each use of M in what is kept, with ? if another compile has another text there.
_PLACES = {
    "in the branch that sets it": (
        "`define M 0\n`ifndef S\n`define M 1\n`M\n`endif\n`M\n",
        "1 1?",
    ),
    "in a branch in that branch": (
        "`define M 0\n`ifndef S\n`define M 1\n`ifdef T\n`M\n`endif\n`endif\n",
        "1",
    ),
    "before it": ("`define M 0\n`M\n`ifndef S\n`define M 1\n`endif\n", "0"),
    "in a later branch of the condition": (f"{_OPEN}`ifndef S\n`M\n`endif\n", "1"),
    # The text is the one of the compile without defines, which does not read this.
    "in the other branch": (f"{_OPEN}`ifndef S\n`else\n`M\n`endif\n", "1?"),
    "in a branch of another condition": (f"{_OPEN}`ifdef T\n`M\n`endif\n", "1?"),
    "behind a change of the condition": (f"{_OPEN}`define S\n`ifdef S\n`M\n`endif\n", "1?"),
    "changed in an inner branch": (
        "`ifdef S\n`define M 0\n`ifdef T\n`define M 2\n`endif\n`M\n`endif\n",
        "0?",
    ),
    "certain in this branch only": (
        f"{_OPEN}`ifdef T\n`undef M\n`define M 1\n`M\n`endif\n`M\n",
        "1 1?",
    ),
    "changed where it is defined": (
        "`ifdef S\n`define M 0\n`endif\n`ifdef M\n`undef M\n`define M 1\n`endif\n"
        "`ifndef M\n`define M 1\n`endif\n`M\n",
        "1",
    ),
    "the default differs from that": (
        "`ifdef S\n`define M 0\n`endif\n`ifdef M\n`undef M\n`define M 2\n`endif\n"
        "`ifndef M\n`define M 1\n`endif\n`M\n",
        "1?",
    ),
    "undefined in a branch, then its default": (
        "`define M 0\n`ifndef S\n`undef M\n`endif\n`ifndef M\n`define M 1\n`endif\n`M\n",
        "1?",
    ),
    "all undefined in a branch": (
        "`define M 0\n`ifndef S\n`undefineall\n`define M 1\n`M\n`endif\n`M\n",
        "1 1?",
    ),
    "a guard with another branch": (
        "`define M 0\n`ifndef G\n`define G\n`undef M\n`define M 1\n`else\n`endif\n`M\n",
        "1?",
    ),
    "a guard in a guard": (
        "`define M 0\n`ifndef G\n`define G\n`ifndef H\n`define H\n`undef M\n`define M 1\n"
        "`endif\n`endif\n`M\n",
        "1",
    ),
    # The macro of the guard is one that some compile has from before.
    "no guard": (
        "`define M 0\n`ifdef S\n`define G\n`endif\n`ifndef G\n`define G\n`undef M\n"
        "`define M 1\n`endif\n`M\n",
        "1?",
    ),
    "an elsif": (
        "`define M 0\n`ifdef S\n`define M 1\n`elsif T\n`define M 1\n`else\n`define M 1\n"
        "`endif\n`M\n",
        "1",
    ),
    "an elsif without the last": (
        "`define M 0\n`ifdef S\n`define M 1\n`elsif T\n`define M 1\n`endif\n`M\n",
        "0?",
    ),
    "more texts than are told apart": (
        "`define M 0\n"
        + "".join(f"`ifdef S{n}\n`define M {n}\n`endif\n" for n in range(1, 12))
        + "`M\n`undef M\n`define M 1\n`M\n",
        "0? 1",
    ),
}


def _read(root: Path, table: MacroTable, text: str) -> PreprocessedFile:
    (root / "unit.sv").write_text(text)
    return Preprocessor(base=root, macros=table, branch_mode="both").preprocess(root / "unit.sv")


def _uses(pp: PreprocessedFile) -> str:
    lines = zip(pp.text.splitlines(), pp.line_map, strict=False)
    return " ".join(line + "?" * origin.varied for line, origin in lines if line.strip())


@pytest.mark.parametrize("apart", [False, True], ids=["one file", "two files"])
@pytest.mark.parametrize("case", _PLACES)
def test_where_a_compile_has_another_text(tmp_path: Path, case: str, apart: bool) -> None:
    """Also if the last use is in a file of its own, behind the stored events."""
    text, expected = _PLACES[case]
    table = MacroTable()
    if apart:
        text, found, last = text.rpartition("`M\n")
        if last:  # it is in a branch
            pytest.skip("the use is in a conditional of the first file")
        events = _read(tmp_path, MacroTable(), text).macro_events
        for event in ir_codec.macro_events_from_json(ir_codec.macro_events_to_json(events)):
            table.apply(event)
        text, expected = found, expected.split()[-1]
    assert _uses(_read(tmp_path, table, text)) == expected


def test_the_stored_state_holds_the_texts(tmp_path: Path) -> None:
    """A file is read again if the text that it does not have changes."""
    before = MacroTable()
    _read(tmp_path, before, _OPEN)
    deps = _read(tmp_path, before.copy(), "`M\n").macro_deps_json()
    assert before.stale_dependency(deps) is None
    for text in (_OPEN.replace("M 0", "M 2"), _OPEN.replace("S", "T"), "`define M 1\n"):
        after = MacroTable()
        _read(tmp_path, after, text)
        assert after.stale_dependency(deps) == "`M changed"


# -- update == build ------------------------------------------------------------------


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
    "another first text": _OPEN.replace("M 0", "M 1"),
    "another second text": _OPEN.replace("M 1", "M 0"),
    "no first text": _OPEN.partition("\n")[2],
    "no second text": "`define M 0\n",
    "under T": _OPEN.replace("S", "T"),
    "skipped": "`define M 1\n`ifdef S\n`undef M\n`define M 0\n`endif\n",
    "certain behind it": _OPEN + "`undef M\n`define M 1\n",
    "no file": None,
}


@pytest.mark.parametrize("bounded", [True, False])
@pytest.mark.parametrize("place", ["cfg.svh", "b_cfg.sv"])
def test_update_is_a_build_when_a_definition_changes(
    tmp_path: Path, place: str, bounded: bool
) -> None:
    """In a header that files include with different macros before it, or in an earlier
    file. The header, or the file, also goes and comes back."""
    root = tmp_path / "p"
    root.mkdir()
    include = '`include "cfg.svh"\n' if place == "cfg.svh" else ""
    default = "`ifndef M\n`define M 1\n`endif\n"
    use = "  always_ff @(posedge cb) q <= v[`M];\nendmodule\n"
    top = _HEAD.partition("endmodule\n")[2] + use
    files = {
        "a.sv": include + default + top.replace("module top", "module a"),
        "bb.sv": default + top.replace("module top", "module b"),
        "c.sv": f"`define M 0\n{include}" + top.replace("module top", "module c"),
        "d.sv": f"`define S\n{include}{default}" + top.replace("module top", "module d"),
        "e.sv": f"`undef S\n{default}`ifndef S\n"
        + top.replace("module top", "module e")
        + "`endif\n",
        "f.sv": default + top,
    }
    for name, text in files.items():
        (root / name).write_text(text)
    options = BuildOptions(bounded_link=bounded)
    run_build(root, options=options)
    listed = set()
    for number, kind in enumerate([*_KINDS, *reversed(_KINDS), "open", "no first text", "open"]):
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
        listed.add(len(_rows(root)))
    assert len(listed) > 1


def test_both_builders_read_the_fixture_alike(tmp_path: Path, fixtures_dir: Path) -> None:
    source = fixtures_dir / "preproc_macro_overrides"
    files = {path.name: path.read_text() for path in source.iterdir()}
    assert {row[0] for row in _build(tmp_path, files)} == {"v", "w", "n"}
