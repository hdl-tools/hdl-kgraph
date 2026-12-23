"""An SDC path names an unnamed generate block by its §27.6 name only (#419).

IEEE 1800 §27.6 names each unnamed generate block ``genblk<n>``, ``<n>``
the position of its generate construct in its scope (with leading zeros
while the scope declares that name); pass 1 records it as the INSTANCE
``implicit_blocks`` attr (#393). Before #419 the linker matched an unnamed
block with *any* ``genblk<n>`` step: with a loop ``genblk1`` and two ifs
``genblk2`` / ``genblk3``, ``set_false_path -to [get_pins
genblk2.u/q_reg/D]`` waived all four copies, ``genblk7.u/...`` (no such
block) waived them too, ``{genblk3[0].u/...}`` waived the loop's iteration
0, and ``set_case_analysis 0 [get_nets genblk2.u/sel]`` tied ``genblk3.u``'s
``sel``. Now a ``genblk<n>`` step matches the block of that name only, as
a label matches a named block (a glob too), in the plain, ``/`` and
flattened forms; a name no block has matches no net, with the usual
warning. An IR without the names (an older parse) matches no unnamed block
and says so. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.builder import link_graph
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_unnamed_blocks"


def _build(root: Path, design: Path, line: str) -> tuple[dict[str, Any], list[str], Any]:
    """The clock payload, the SDC warnings and the graph of *design* with
    ``clocks.sdc`` plus *line*, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(design, root / design.name)
    base = (design.parent / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(base + line + "\n")
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "c.sdc" in w], graph


def _end(entry: dict[str, Any]) -> str:
    module = str(entry["reader_id"]).split("::process:")[1].split(".")[0]
    return "@".join([module, *entry.get("instances", ())])


def _waived(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _listed_count(payload: dict[str, Any]) -> int:
    return sum(int(e["occurrence_count"]) for e in payload["cdc_suspects"])


def _no_net(name: str, what: str = "set_false_path object", verb: str = "waives") -> list[str]:
    return [f"SDC {what} {name!r} (c.sdc:3) matches no net; it {verb} nothing"]


_ALL = ["cleaf@top.genblk1[*].u@top.genblk2.u@top.genblk3.u"]
_G2 = ["cleaf@top.genblk2.u"]
_NOT_G2 = ["cleaf@top.genblk1[*].u@top.genblk3.u"]


@pytest.mark.parametrize(
    ("line", "waived", "listed", "warnings"),
    [
        # The block genblk2 only (before: every copy).
        ("set_false_path -to [get_pins genblk2.u/q_reg/D]", _G2, _NOT_G2, []),
        ("set_false_path -to [get_pins genblk2/u/q_reg/D]", _G2, _NOT_G2, []),
        ("set_false_path -to [get_pins genblk2_u/q_reg/D]", _G2, _NOT_G2, []),
        ("set_false_path -to [get_cells genblk2.u]", _G2, _NOT_G2, []),
        ("set_false_path -to [get_cells genblk2.u/q_reg]", _G2, _NOT_G2, []),
        ("set_false_path -to [get_cells genblk2_*]", _G2, _NOT_G2, []),
        ("set_false_path -through [get_nets genblk2.u/a_q]", _G2, _NOT_G2, []),
        ("set_false_path -from [get_pins genblk2.u/a_q_reg/Q]", _G2, _NOT_G2, []),
        (
            "set_false_path -through [get_nets genblk3_u/a_q]",
            ["cleaf@top.genblk3.u"],
            ["cleaf@top.genblk1[*].u@top.genblk2.u"],
            [],
        ),
        (
            "set_false_path -to [get_pins genblk3.u/q_reg/D]",
            ["cleaf@top.genblk3.u"],
            ["cleaf@top.genblk1[*].u@top.genblk2.u"],
            [],
        ),
        # No block of that name: nothing (before: every copy).
        (
            "set_false_path -to [get_pins genblk7.u/q_reg/D]",
            [],
            ["cleaf"],
            _no_net("genblk7.u/q_reg/D"),
        ),
        (
            "set_false_path -to [get_pins genblk7_u/q_reg/D]",
            [],
            ["cleaf"],
            _no_net("genblk7_u/q_reg/D"),
        ),
        # genblk3 is no loop (before: genblk1[0].u).
        (
            "set_false_path -to [get_pins {genblk3[0].u/q_reg/D}]",
            [],
            ["cleaf"],
            _no_net("genblk3[0].u/q_reg/D"),
        ),
        # Unchanged.
        (
            "set_false_path -to [get_pins {genblk1[0].u/q_reg/D}]",
            ["cleaf@top.genblk1[0].u"],
            ["cleaf@top.genblk1[1].u@top.genblk2.u@top.genblk3.u"],
            [],
        ),
        (
            "set_false_path -to [get_pins {genblk1[*].u/q_reg/D}]",
            ["cleaf@top.genblk1[*].u"],
            ["cleaf@top.genblk2.u@top.genblk3.u"],
            [],
        ),
        ("set_false_path -through [get_nets genblk2.u/sel]", [], _ALL, []),
        # A glob matches the §27.6 names as it does labels (before: nothing).
        ("set_false_path -to [get_cells {genblk*.u}]", _ALL, [], []),
    ],
)
def test_false_path(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    waived: list[str],
    listed: list[str],
    warnings: list[str],
) -> None:
    payload, said, _g = _build(tmp_path, fixtures_dir / _DIR / "three.sv", line)
    assert (_waived(payload), _listed(payload)) == (waived, listed)
    assert said == warnings


@pytest.mark.parametrize(
    ("design", "line", "listed", "static", "warnings"),
    [
        # genblk2.u's sel only (before: genblk3.u's).
        (
            "three.sv",
            "set_case_analysis 0 [get_nets genblk2.u/sel]",
            ["cleaf@top.genblk1[*].u@top.genblk3.u"],
            ["top.u.sel"],
            [],
        ),
        # No such block (before: genblk3.u's sel, silently).
        (
            "three.sv",
            "set_case_analysis 0 [get_nets genblk9.u/sel]",
            ["cleaf"],
            None,
            _no_net("genblk9.u/sel", "set_case_analysis target", "ties"),
        ),
        # Unchanged.
        (
            "three.sv",
            "set_case_analysis 0 [get_nets genblk3.u/sel]",
            ["cleaf@top.genblk1[*].u@top.genblk2.u"],
            ["top.u.sel"],
            [],
        ),
        (
            "three.sv",
            "set_case_analysis 0 [get_nets {genblk1[0].u/sel}]",
            ["cleaf@top.genblk1[1].u@top.genblk2.u@top.genblk3.u"],
            ["top.genblk1[0].u.sel"],
            [],
        ),
        (
            "named.sv",
            "set_case_analysis 0 [get_nets g2.u/sel]",
            ["cleaf@top.g1[*].u@top.g3.u"],
            ["top.u.sel"],
            [],
        ),
        (
            "named.sv",
            "set_case_analysis 0 [get_nets g3.u/sel]",
            ["cleaf@top.g1[*].u@top.g2.u"],
            ["top.u.sel"],
            [],
        ),
    ],
)
def test_case_analysis(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    line: str,
    listed: list[str],
    static: list[str] | None,
    warnings: list[str],
) -> None:
    payload, said, _g = _build(tmp_path, fixtures_dir / _DIR / design, line)
    assert _listed(payload) == listed
    assert payload.get("static_nets") == static
    assert said == warnings


def _clock_c(graph: Any) -> list[tuple[str, list[str], float]]:
    """``(port, via, confidence)`` of clock ``c``'s source edges."""
    out = []
    for src, dst, data in graph.edges(data=True):
        if data["kind"] is EdgeKind.CONSTRAINS and src.endswith("clock:c"):
            vias = [v.split("::")[-1] for v in data["attrs"].get("via", ())]
            out.append((dst.split("::")[-1], vias, data["confidence"]))
    return sorted(out)


def test_create_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    """A clock on ``genblk2.u/cb`` binds genblk2's copy only (before: every
    copy, at 0.6); ``genblk7.u/cb`` names no pin and reads as an unknown
    path does (``nosuch/cb``: by its leaf, at 0.6, with the warning)."""
    three = fixtures_dir / _DIR / "three.sv"
    _p, said, graph = _build(tmp_path, three, "create_clock -name c [get_pins genblk2.u/cb]")
    assert _clock_c(graph) == [("port:cleaf.cb", ["instance:top.u@14"], 1.0)]
    assert said == []
    unknown = [("port:cleaf.cb", [], 0.6), ("port:top.cb", [], 0.6)]
    for at, path in enumerate(("genblk7.u/cb", "nosuch/cb")):
        line = f"create_clock -name c [get_pins {path}]"
        _p, said, graph = _build(tmp_path / str(at), three, line)
        assert _clock_c(graph) == unknown
        assert said == [f"SDC clock 'c' object '{path}' (c.sdc:3) matches no net"]


_B = "cleaf@top."


@pytest.mark.parametrize(
    ("line", "waived", "warnings"),
    [
        # Leading zeros: genblk3 is top's parameter, so the block is genblk03.
        ("-to [get_pins genblk03.u/q_reg/D]", [_B + "genblk03.u"], []),
        ("-to [get_pins genblk3.u/q_reg/D]", [], _no_net("genblk3.u/q_reg/D")),
        ("-to [get_pins genblk02.u/q_reg/D]", [], _no_net("genblk02.u/q_reg/D")),
        # A nested unnamed block, in the plain and flattened forms.
        ("-to [get_pins {genblk4[0].genblk1.u/q_reg/D}]", [_B + "genblk4[0].genblk1.u"], []),
        ("-to [get_pins {genblk4_0__genblk1_u/q_reg/D}]", [_B + "genblk4[0].genblk1.u"], []),
        (
            "-to [get_pins {genblk4[0].genblk2.u/q_reg/D}]",
            [],
            _no_net("genblk4[0].genblk2.u/q_reg/D"),
        ),
        (
            "-to [get_pins {genblk1[0].genblk1.u/q_reg/D}]",
            [],
            _no_net("genblk1[0].genblk1.u/q_reg/D"),
        ),
        ("-to [get_pins {genblk2[0].u/q_reg/D}]", [], _no_net("genblk2[0].u/q_reg/D")),
        # An else-if chain is one construct, a case another.
        ("-to [get_pins genblk5.u/q_reg/D]", [_B + "genblk5.u"], []),
        ("-to [get_pins genblk6.u/q_reg/D]", [_B + "genblk6.u"], []),
        ("-to [get_pins genblk7.u/q_reg/D]", [], _no_net("genblk7.u/q_reg/D")),
    ],
)
def test_lrm_blocks(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str], warnings: list[str]
) -> None:
    """blocks.sv: six copies (the loop's counted once); what is waived is
    the copy the path names, the rest stay listed."""
    payload, said, _g = _build(
        tmp_path, fixtures_dir / _DIR / "blocks.sv", f"set_false_path {line}"
    )
    assert _waived(payload) == waived
    if waived:  # the other five copies, each its own occurrence
        assert _listed_count(payload) == 5
    else:
        assert _listed(payload) == ["cleaf"]
    assert said == warnings


def test_case_analysis_nested(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, said, _g = _build(
        tmp_path,
        fixtures_dir / _DIR / "blocks.sv",
        "set_case_analysis 0 [get_nets {genblk4[0].genblk1.u/sel}]",
    )
    assert _listed_count(payload) == 5
    assert payload.get("static_nets") == ["top.genblk4[0].genblk1.u.sel"]
    assert said == []


def test_ir_without_block_names(fixtures_dir: Path) -> None:
    """An IR from before #393 holds no ``implicit_blocks``: a ``genblk<n>``
    step matches no unnamed block (the crossings stay listed) and pass 2
    says why, once per file and step, besides the usual warning."""
    design = fixtures_dir / _DIR / "three.sv"
    sv = SystemVerilogParser().parse(Path("three.sv"), design.read_text())
    for node in sv.nodes:
        if node.kind is NodeKind.INSTANCE:
            assert node.attrs.pop("implicit_blocks", None) is not None
    base = (design.parent / "clocks.sdc").read_text()
    sdc = SdcParser().parse(
        Path("c.sdc"),
        base
        + "set_false_path -to [get_pins genblk2.u/q_reg/D]\n"
        + "set_false_path -to [get_cells genblk2.u]\n",
    )
    warnings: list[str] = []
    graph, _r = link_graph([sv, sdc], warnings)
    assert not [d for _s, d, data in graph.edges(data=True) if data["attrs"].get("via")]
    payload = summary.clock_summary(graph)
    assert (_waived(payload), _listed(payload)) == ([], ["cleaf"])
    assert [w for w in warnings if "§27.6" in w] == [
        "SDC path step 'genblk2' may name an unnamed generate block in three.sv, whose "
        "IEEE 1800 §27.6 name the graph does not record (an older hdl-kgraph parsed the "
        "file, or the block could not be numbered): it matches no block there; run "
        "`hdl-kgraph build` to re-parse the file"
    ]
