"""#408: both-branches text that does not parse falls back to select mode.

With no defines, the preprocessor keeps every branch of an `` `ifdef `` on an
undefined name. When a branch a compile without defines skips opens or closes
a design unit (a stub branch's early ``endmodule``, a second module header,
port lists that end differently), the kept text is not valid SystemVerilog:
the build reported a parse error and lost what followed (``top`` ended at the
stub's ``endmodule`` and lost its instance). Now such a branch gets a
warning, and a unit whose both-branches text does not parse is parsed with
the branches select mode picks when that text parses. Both-branches mode also
no longer declares a port twice when both branches of a port list hold it.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.parser.preprocessor import (
    MacroDef,
    MacroTable,
    PreprocessedFile,
    Preprocessor,
)
from hdl_kgraph.pipeline import BuildReport, default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore

_DIR = "preproc_fallback"
_DEFINES = "pass the compile's defines (-D NAME or +define+NAME)"


def _closes(file: str, line: int, directive: str, branch: str = "") -> str:
    branch = branch or f"the `{directive.split()[0][1:]} branch"
    return (
        f"{file}:{line}: {directive}: both-branches mode keeps {branch}, which a compile "
        "without defines skips, and it closes a design unit it does not open (`endmodule` "
        f"without `module`); {_DEFINES} to pick one branch"
    )


def _opens(file: str, line: int, directive: str, branch: str = "") -> str:
    branch = branch or f"the `{directive.split()[0][1:]} branch"
    return (
        f"{file}:{line}: {directive}: both-branches mode keeps {branch}, which a compile "
        "without defines skips, and it opens a design unit it does not close (`module` "
        f"without `endmodule`); {_DEFINES} to pick one branch"
    )


def _fallback(file: str, error: str, conditionals: str) -> str:
    return (
        f"{file}: both-branches text does not parse (1 error(s): {error}); parsed the "
        f"branches a compile without defines selects instead ({conditionals}); "
        f"{_DEFINES} to choose the branches"
    )


_STUB = [
    _closes("stub.sv", 4, "`ifdef TB_STUB"),
    _fallback("stub.sv", "stub.sv:9: syntax error near `endmodule`", "`ifdef TB_STUB at stub.sv:4"),
]
_INLINE = [
    _closes("inline.sv", 3, "`ifdef TB_STUB"),
    _fallback(
        "inline.sv", "inline.sv:3: syntax error near `endmodule`", "`ifdef TB_STUB at inline.sv:3"
    ),
]
_HEADER = [
    _opens("header.sv", 2, "`ifdef NARROW"),
    _fallback("header.sv", "header.sv:10: missing `endmodule`", "`ifdef NARROW at header.sv:2"),
]
_PORTS = [
    _fallback(
        "ports.sv",
        "ports.sv:9: syntax error near `input logic d`",
        "`ifdef SYNTHESIS at ports.sv:5",
    )
]

# (design, defines, instances, warnings, parse errors)
_CASES = [
    # Before: no instance (top ended at the stub's endmodule), 1 parse error.
    ("stub.sv", [], ["top.u"], _STUB, 0),
    # Select mode keeps only the stub branch: no instance, as a compile does.
    ("stub.sv", ["TB_STUB"], [], [], 0),
    ("stub.sv", ["OTHER"], ["top.u"], [], 0),
    # The same with the whole conditional on one line (#422).
    ("inline.sv", [], ["top.u"], _INLINE, 0),
    ("inline.sv", ["TB_STUB"], [], [], 0),
    # Two module headers. Before: a `top.top` nested in a broken `top`.
    ("header.sv", [], ["top.u"], _HEADER, 0),
    ("header.sv", ["NARROW"], ["top.u"], [], 0),
    # Port lists that do not parse side by side: no structural keyword, so
    # only the fallback says so.
    ("ports.sv", [], ["top.u"], _PORTS, 0),
    # Whole-module alternatives parse: unchanged, no warning.
    ("balanced.sv", [], ["top.u"], [], 0),
    # A real syntax error too: select mode does not parse either, so the
    # both-branches result stays (with its errors); the warning says why.
    ("broken.sv", [], [], [_closes("broken.sv", 4, "`ifdef TB_STUB")], 2),
]


def _build(
    tmp_path: Path, fixtures_dir: Path, design: str, defines: list[str], **options: object
) -> BuildReport:
    shutil.copy(fixtures_dir / _DIR / "leaf.sv", tmp_path / "leaf.sv")
    shutil.copy(fixtures_dir / _DIR / design, tmp_path / design)
    return run_build(tmp_path, options=BuildOptions(defines=dict.fromkeys(defines, ""), **options))


def _nodes(root: Path, kind: NodeKind) -> list[tuple[str, dict]]:
    graph, _f, _m = SqliteStore(default_db_path(root)).load()
    return sorted(
        (
            (data["qualified_name"], data["attrs"])
            for _, data in graph.nodes(data=True)
            if data["kind"] is kind
        ),
        key=lambda row: (row[0], json.dumps(row[1], sort_keys=True)),
    )


@pytest.mark.parametrize(
    ("design", "defines", "instances", "warnings", "errors"),
    _CASES,
    ids=[f"{d.removesuffix('.sv')}-{'+'.join(ds) or 'none'}" for d, ds, *_ in _CASES],
)
def test_unit_falls_back_to_the_selected_branches(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    defines: list[str],
    instances: list[str],
    warnings: list[str],
    errors: int,
) -> None:
    report = _build(tmp_path, fixtures_dir, design, defines)
    assert [name for name, _ in _nodes(tmp_path, NodeKind.INSTANCE)] == instances
    assert report.preproc_warnings == warnings
    assert report.parse_error_count == errors
    # The warnings are stored with the file, as every preprocessor warning.
    _g, files, _m = SqliteStore(default_db_path(tmp_path)).load()
    assert next(f.warnings for f in files if f.path == design) == warnings


def test_fallback_keeps_spans_and_full_confidence(tmp_path: Path, fixtures_dir: Path) -> None:
    """The fallback text is the select-mode text: lines map to the source,
    and nothing in it is conditional."""
    _build(tmp_path, fixtures_dir, "stub.sv", [])
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    top = graph.nodes["stub.sv::module:top"]
    assert top["line_span"] == (3, 9)
    assert not any(
        data["attrs"].get("conditional")
        for _, data in graph.nodes(data=True)
        if data.get("file") == "stub.sv"
    )


def test_fallback_is_the_same_with_parse_workers(tmp_path: Path, fixtures_dir: Path) -> None:
    serial = tmp_path / "serial"
    parallel = tmp_path / "parallel"
    for root in (serial, parallel):
        root.mkdir()
        for name in ("leaf.sv", "stub.sv", "ports.sv", "dup_port.sv"):
            shutil.copy(fixtures_dir / _DIR / name, root / name)
    one = run_build(serial, options=BuildOptions(jobs=1))
    two = run_build(parallel, options=BuildOptions(jobs=2))
    assert one.preproc_warnings == two.preproc_warnings
    assert one.parse_error_count == two.parse_error_count == 0
    for kind in (NodeKind.INSTANCE, NodeKind.PORT, NodeKind.MODULE):
        assert _nodes(serial, kind) == _nodes(parallel, kind)


# -- the milder form: a port both branches declare ---------------------------------


def _ports(root: Path) -> list[tuple[str, int, bool]]:
    return [
        (name, attrs["index"], bool(attrs.get("conditional")))
        for name, attrs in _nodes(root, NodeKind.PORT)
        if not name.startswith("leaf.")
    ]


_TOP = [("top.ca", 0, False), ("top.cb", 1, False)]
_TOP2 = [("top2.ca", 0, False), ("top2.cb", 1, False)]


@pytest.mark.parametrize(
    ("defines", "ports"),
    [
        # Before: top.d twice (indices 2 and 3, the first conditional) and
        # the later ports one index off; top2.d twice too.
        (
            [],
            [
                *_TOP,
                ("top.d", 2, False),
                ("top.dbg", 3, False),
                ("top.q", 4, False),
                *_TOP2,
                ("top2.d", 2, False),
                ("top2.q", 4, False),
                ("top2.scan", 3, True),
            ],
        ),
        # Select mode: unchanged.
        (
            ["SYNTHESIS"],
            [
                *_TOP,
                ("top.d", 2, False),
                ("top.q", 3, False),
                *_TOP2,
                ("top2.d", 2, False),
                ("top2.q", 4, False),
                ("top2.scan", 3, False),
            ],
        ),
    ],
    ids=["none", "SYNTHESIS"],
)
def test_port_both_branches_declare_is_declared_once(
    tmp_path: Path, fixtures_dir: Path, defines: list[str], ports: list[tuple[str, int, bool]]
) -> None:
    report = _build(tmp_path, fixtures_dir, "dup_port.sv", defines)
    assert _ports(tmp_path) == ports
    assert report.preproc_warnings == []
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    declared = [dst for _src, dst, d in graph.edges(data=True) if d["kind"] is EdgeKind.DECLARES]
    assert len(declared) == len(set(declared))
    assert "dup_port.sv::port:top.d" in declared
    assert not [d for d in declared if d.startswith("dup_port.sv::port:top.d@")]


# -- the preprocessor --------------------------------------------------------------


def _preprocess(tmp_path: Path, text: str, name: str = "unit.sv") -> PreprocessedFile:
    path = tmp_path / name
    path.write_text(text)
    return Preprocessor(base=tmp_path, branch_mode="both").preprocess(path)


@pytest.mark.parametrize(
    "text",
    [
        # Whole units in a skipped branch.
        "`ifdef A\nmodule a; endmodule\nclass c; endclass\n`endif\n",
        # Keywords in comments and strings, single- and multi-line.
        '`ifdef A\n// endmodule\n/* module\n  endmodule */ x = "endmodule";\n`endif\n',
        # Keywords that open nothing.
        "`ifdef A\nvirtual interface bus vif;\ntypedef class c;\nextern module e;\n`endif\n",
        # An `interface class` is one unit, closed by endclass.
        "`ifdef A\ninterface class ic; endclass\n`endif\n",
        # A selected branch is never warned about: select mode keeps it too.
        "module m;\n`ifndef A\n  wire v;\nendmodule\n`else\n  wire w;\n`endif\n",
    ],
    ids=["whole-units", "comments-strings", "no-opener", "interface-class", "selected"],
)
def test_balanced_or_selected_branches_do_not_warn(tmp_path: Path, text: str) -> None:
    pp = _preprocess(tmp_path, text)
    assert pp.warnings == []
    assert pp.structural_conditionals == []


def test_select_mode_tracks_nothing(tmp_path: Path) -> None:
    path = tmp_path / "unit.sv"
    path.write_text("module m;\n`ifdef A\nendmodule\n`else\nendmodule\n`endif\n")
    pp = Preprocessor(base=tmp_path, macros=MacroTable({"B": None})).preprocess(path)
    assert pp.warnings == []
    assert pp.ambiguous_conditionals == []


def test_elsif_and_else_branches_are_named(tmp_path: Path) -> None:
    text = (
        "module m;\n"
        "`ifdef A\n"
        "  wire a;\n"
        "`elsif B\n"
        "endmodule\n"
        "`else\n"
        "  wire c;\n"
        "`endif\n"
        "`ifndef C\n"
        "  wire d;\n"
        "`else\n"
        "endmodule\n"
        "`endif\n"
        "endmodule\n"
    )
    pp = _preprocess(tmp_path, text)
    assert pp.warnings == [
        _closes("unit.sv", 2, "`ifdef A", "the `elsif B branch (line 4)"),
        _closes("unit.sv", 9, "`ifndef C", "the `else branch (line 11)"),
    ]
    # `ifdef A's own branch and its `elsif B both kept code a compile skips.
    assert pp.ambiguous_conditionals == [
        ("unit.sv", 2, "`ifdef A"),
        ("unit.sv", 9, "`ifndef C"),
    ]
    assert pp.structural_conditionals == [
        ("unit.sv", 2, "`ifdef A"),
        ("unit.sv", 9, "`ifndef C"),
    ]


def test_nested_conditionals_warn_where_the_unit_crosses(tmp_path: Path) -> None:
    """A line counts for the innermost skipped branch holding it: the outer
    skipped branch below holds a whole module once the inner conditional
    picks its branch, so only the inner one is warned about."""
    text = (
        "`ifdef OUTER\n"
        "module m;\n"
        "`ifdef INNER\n"
        "endmodule\n"
        "`else\n"
        "  wire w;\n"
        "endmodule\n"
        "`endif\n"
        "`endif\n"
    )
    pp = _preprocess(tmp_path, text)
    assert pp.warnings == [_closes("unit.sv", 3, "`ifdef INNER")]


def test_a_header_branch_is_named_by_the_header(tmp_path: Path) -> None:
    (tmp_path / "stub.svh").write_text("`ifdef TB_STUB\nendmodule\n`endif\n")
    pp = _preprocess(tmp_path, 'module m;\n`include "stub.svh"\n  wire w;\nendmodule\n')
    assert pp.warnings == [_closes("stub.svh", 1, "`ifdef TB_STUB")]


def test_macro_table_before_a_unit(tmp_path: Path) -> None:
    """``before`` undoes the unit's `` `define `` / `` `undef `` in reverse,
    restoring redefinitions and removals."""
    old = MacroDef(name="W", params=None, body="1", file="", line=0)
    table = MacroTable()
    table.define(old)
    table.define(MacroDef(name="GONE", params=None, body="", file="", line=0))
    path = tmp_path / "unit.sv"
    path.write_text("`define W 2\n`define W 3\n`define NEW\n`undef GONE\n")
    pp = Preprocessor(base=tmp_path, macros=table, branch_mode="both").preprocess(path)
    before = table.before(pp)
    assert before.get("W") is old
    assert before.defined("GONE")
    assert not before.defined("NEW")
    # The shared table itself is untouched.
    assert table.get("W") is not None and table.get("W").body == "3"
    assert table.defined("NEW") and not table.defined("GONE")


def test_fallback_keeps_the_units_macro_effects(tmp_path: Path) -> None:
    """The unit's preprocessor record stays the both-branches one: a
    `` `define `` in the stub branch still reaches a later file, as it does
    in a both-branches build that parses, and its INCLUDES edge stays."""
    (tmp_path / "stub.svh").write_text("`define STUB_W 3\n")
    (tmp_path / "a_top.sv").write_text(
        "module top(input logic a);\n"
        "`ifdef TB_STUB\n"
        '`include "stub.svh"\n'
        "endmodule\n"
        "`else\n"
        "  sub u (.a(a));\n"
        "endmodule\n"
        "`endif\n"
    )
    (tmp_path / "b_sub.sv").write_text("module sub(input logic [`STUB_W-1:0] a);\nendmodule\n")
    report = run_build(tmp_path)
    assert report.parse_error_count == 0
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    edges = {(u, v, d["kind"]) for u, v, d in graph.edges(data=True)}
    assert ("file:a_top.sv", "file:stub.svh", EdgeKind.INCLUDES) in edges
    assert ("file:b_sub.sv", "stub.svh::macro:STUB_W", EdgeKind.USES_MACRO) in edges
    assert [name for name, _ in _nodes(tmp_path, NodeKind.INSTANCE)] == ["top.u"]


def test_fallback_names_at_most_three_conditionals(tmp_path: Path) -> None:
    """With no structural branch, the warning names the conditionals that
    kept skipped code: the first three, then a count."""
    ports = "".join(
        f"`ifdef P{i}\n  input logic a{i},\n  output logic b{i}\n"
        f"`else\n  input logic a{i},\n`endif\n"
        for i in range(4)
    )
    (tmp_path / "top.sv").write_text(f"module top(\n{ports}  input logic z\n);\nendmodule\n")
    report = run_build(tmp_path)
    assert report.parse_error_count == 0
    assert report.preproc_warnings[-1].startswith("top.sv: both-branches text does not parse (")
    assert report.preproc_warnings[-1].endswith(
        "(`ifdef P0 at top.sv:2, `ifdef P1 at top.sv:8, `ifdef P2 at top.sv:14 and 1 more); "
        f"{_DEFINES} to choose the branches"
    )
    assert [name for name, _ in _nodes(tmp_path, NodeKind.PORT)] == [
        "top.a0",
        "top.a1",
        "top.a2",
        "top.a3",
        "top.z",
    ]
