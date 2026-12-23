"""Both-branches mode drops an alternative branch with unbalanced design units (#408).

With no defines, both sides of an `` `ifdef `` on an undefined name are
emitted. A stub branch that closes the module on its own (`` `ifdef TB_STUB
endmodule `else ... endmodule `endif ``) then closed it twice, and the unit
failed to parse even though every simulator compile sees one side only.
"""

import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.parser.preprocessor import MacroTable, PreprocessedFile, Preprocessor
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore

STUB = "module m;\n`ifdef TB_STUB\nendmodule\n`else\nwire w;\nendmodule\n`endif\n"


def preprocess(tmp_path: Path, text: str, *, select: bool = False) -> PreprocessedFile:
    path = tmp_path / "unit.sv"
    path.write_text(text)
    pre = Preprocessor(
        base=tmp_path,
        macros=MacroTable({"OTHER": None} if select else None),
        branch_mode="select" if select else "both",
    )
    return pre.preprocess(path)


def test_unbalanced_alternative_branch_not_emitted(tmp_path: Path) -> None:
    pp = preprocess(tmp_path, STUB)
    assert pp.text.splitlines() == ["module m;", "", "", "", "wire w;", "endmodule", ""]
    assert len(pp.line_map) == 7  # blanked line for line: spans stay put
    assert pp.warnings == [
        "unit.sv:2: `ifdef TB_STUB branch not emitted in both-branches mode: its "
        "`endmodule` has no match inside the branch; pass the compile's defines (-D) "
        "to choose a branch"
    ]


def test_select_mode_unchanged(tmp_path: Path) -> None:
    pp = preprocess(tmp_path, STUB, select=True)
    assert pp.text.splitlines() == ["module m;", "", "", "", "wire w;", "endmodule", ""]
    assert pp.warnings == []


def test_selected_branch_is_never_dropped(tmp_path: Path) -> None:
    # The else side is the one normal evaluation picks; only alternatives go.
    pp = preprocess(
        tmp_path, "module m;\n`ifdef FULL\nwire w;\nendmodule\n`else\nendmodule\n`endif\n"
    )
    assert pp.text.splitlines() == ["module m;", "", "", "", "", "endmodule", ""]
    assert "`ifdef FULL branch not emitted" in pp.warnings[0]


@pytest.mark.parametrize(
    "branch",
    [
        "inout wire vdd,",  # port-list alternative: no unit keyword at all
        "module stub;\nendmodule",  # a whole alternative module
        "virtual interface bus_if vif;",  # a handle type, not a unit
        "interface class ic;\nendclass",
        "extern module ext(input a);",
        "// endmodule in a comment\n/* module */",
        'string s = "endmodule";',
    ],
)
def test_balanced_alternative_still_emitted(tmp_path: Path, branch: str) -> None:
    pp = preprocess(tmp_path, f"`ifdef ALT\n{branch}\n`endif\n")
    assert pp.text.splitlines()[1 : 1 + branch.count("\n") + 1] == branch.split("\n")
    assert pp.warnings == []


@pytest.mark.parametrize(
    ("branch", "keyword"),
    [
        ("module m2 (input a);", "module"),  # second header for the same body
        ("macromodule m2;", "macromodule"),
        ("endinterface", "endinterface"),
        ("package p;", "package"),
    ],
)
def test_unbalanced_keyword_named(tmp_path: Path, branch: str, keyword: str) -> None:
    pp = preprocess(tmp_path, f"`ifdef ALT\n{branch}\n`endif\n")
    assert pp.text.splitlines()[1] == ""
    assert f"its `{keyword}` has no match" in pp.warnings[0]


def test_elsif_and_else_alternatives_labelled(tmp_path: Path) -> None:
    pp = preprocess(
        tmp_path,
        "module m;\n`ifdef A\nendmodule\n`elsif B\nendmodule\n`else\nwire w;\nendmodule\n`endif\n",
    )
    labels = [w.split(" branch")[0] for w in pp.warnings]
    assert labels == ["unit.sv:2: `ifdef A", "unit.sv:4: `elsif B"]
    assert pp.text.count("endmodule") == 1


def test_nested_alternative_judged_by_its_own_text(tmp_path: Path) -> None:
    # The inner stub is dropped; the outer alternative then balances and stays.
    pp = preprocess(
        tmp_path,
        "`ifdef OUTER\nmodule a;\n`ifdef STUB\nendmodule\n`endif\nendmodule\n`endif\n",
    )
    assert pp.text.splitlines() == ["", "module a;", "", "", "", "endmodule", ""]
    assert len(pp.warnings) == 1 and "`ifdef STUB" in pp.warnings[0]


def test_dropped_branch_keeps_its_define_and_include(tmp_path: Path) -> None:
    (tmp_path / "stub.svh").write_text("endmodule\n")
    pp = preprocess(
        tmp_path,
        'module m;\n`ifdef STUB\n`define IN_STUB\n`include "stub.svh"\n`else\nendmodule\n`endif\n',
    )
    assert "endmodule" not in pp.text.splitlines()[:5]
    assert [m.name for m in pp.macro_defs] == ["IN_STUB"]
    assert pp.includes[0].resolved == "stub.svh"


def test_build_parses_and_links_the_real_body(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "proj"
    shutil.copytree(fixtures_dir / "both_branches_units", root)
    monkeypatch.chdir(root)
    result = CliRunner().invoke(main, ["build", str(root), "-f", "rtl.f", "--no-config", "-v"])
    assert result.exit_code == 0, result.output
    assert "parse errors" not in result.output
    assert "top.v:11: `ifdef TB_STUB branch not emitted in both-branches mode" in result.output

    g, _, _ = SqliteStore(root / ".hdl-kgraph" / "graph.db").load()
    inst = next(
        n for n, d in g.nodes(data=True) if d["kind"] is NodeKind.INSTANCE and d["name"] == "u_sub"
    )
    assert any(d["kind"] is EdgeKind.INSTANTIATES for _, _, d in g.out_edges(inst, data=True))
    # The balanced `ifdef SYNTHESIS port alternative is still read (unchanged).
    ports = [d["name"] for _, d in g.nodes(data=True) if d["kind"] is NodeKind.PORT]
    assert ports.count("vdd") >= 1
