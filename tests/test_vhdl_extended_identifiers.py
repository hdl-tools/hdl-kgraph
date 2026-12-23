r"""VHDL extended identifiers are case-sensitive (#436).

``\N\`` and ``\n\`` are two names (IEEE 1076 §15.4.3), and neither is the
basic ``n``. Pass 1 lowercased them like basic identifiers, so two signals
became one name, every reference bound both, and an SDC object naming one
waived the other's crossing; an SDC path matched them in any case. Pass 1 now
keeps an extended identifier as written, and the one matcher of SDC steps
(``clocks.sdc_step_matches``) compares it exactly, a basic step beside it in
any case, in pass 2 and in the analyses.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import analysis, summary
from hdl_kgraph.graph.clocks import sdc_step_matches
from hdl_kgraph.names import is_extended, vhdl_identifiers, vhdl_name, vhdl_name_matches
from hdl_kgraph.pipeline import VHDL_NAMES_META, default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_vhdl_extended"


def _built(
    root: Path, fixtures_dir: Path, design: str, sdc: str, options: BuildOptions | None = None
) -> tuple[dict[str, Any], list[str], Any]:
    """The clock payload, unmatched object names and graph of *design* with
    ``clocks.sdc`` plus *sdc*, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    clocks = (fixtures_dir / _DIR / "clocks.sdc").read_text() if design != "ports.vhd" else ""
    (root / "c.sdc").write_text(clocks + sdc + "\n")
    run_build(root, options=options or BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload: dict[str, Any] = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    if options is None:
        assert summary.clock_summary(graph) == payload
        with SqliteStore(db)._connect() as conn:
            assert clock_summary_sql(conn) == payload
    return payload, [str(u["name"]) for u in payload.get("unmatched_names", ())], graph


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(e["signal_name"] for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _waived(payload: dict[str, Any]) -> list[str]:
    return sorted(e["signal_name"] for e in payload.get("cdc_suppressed", ()))


def _targets(graph: Any, src: str, kind: EdgeKind) -> list[str]:
    """The names of the nodes *src* (its qualified name) has *kind* edges to."""
    return sorted(
        graph.nodes[v]["name"]
        for u, v, d in graph.edges(data=True)
        if d["kind"] is kind and graph.nodes[u]["qualified_name"] == src
    )


# -- names ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "stored"),
    [
        ("Data_Q", "data_q"),
        ("\\N_Ext\\", "\\N_Ext\\"),
        (r"Rec.\F\(I)", r"rec.\F\(i)"),
        (r"\a\\B\ & X", r"\a\\B\ & x"),  # a doubled backslash is part of the name
        (r"A\B", r"a\b"),  # no extended identifier
    ],
)
def test_vhdl_name(text: str, stored: str) -> None:
    assert vhdl_name(text) == stored


@pytest.mark.parametrize(
    ("name", "pattern", "matches"),
    [
        ("n", "N", True),
        ("n", "[N-P]", True),
        ("\\N\\", "\\N\\", True),
        ("\\N\\", "\\n\\", False),
        ("\\n\\", "n", False),
        ("n", "\\n\\", False),
        ("\\a\\\\b\\", "\\a\\\\b\\", True),
        ("\\a\\\\b\\", "\\a\\b\\", False),
        # Globs: exact inside the extended name.
        ("\\N_Ext\\", "*", True),
        ("\\N_Ext\\", "\\N*", True),
        ("\\N_Ext\\", "\\n*", False),
        ("\\N_Ext\\", "*_Ext\\", True),
        ("\\N_Ext\\", "*_ext\\", False),
        ("\\N1\\", "\\[A-Z]*", True),
        ("\\n1\\", "\\[A-Z]*", False),
        # The brackets of a whole extended identifier are its own.
        ("\\bus[3]\\", "\\bus[3]\\", True),
        ("\\bus3\\", "\\bus[3]\\", False),
        # A flattened name: the basic steps in any case, the extended exactly.
        ("u_x_\\N\\", "U_X_*", True),
        ("u_x_\\N\\", "U_X_\\N\\", True),
        ("u_x_\\N\\", "U_X_\\n\\", False),
    ],
)
def test_vhdl_name_matches(name: str, pattern: str, matches: bool) -> None:
    assert vhdl_name_matches(name, pattern) is matches
    assert sdc_step_matches(name, pattern, True) is matches


def test_an_sv_step_is_matched_as_before() -> None:
    assert sdc_step_matches("\\bus3\\", "\\bus[3]\\", False)
    assert not sdc_step_matches("N", "n", False)


def test_vhdl_identifiers() -> None:
    text = '\\N/a\\ and x"AB" & \'\\\' & Foo(I) & "\\q\\" or \\Z\\'
    assert vhdl_identifiers(text) == ["\\N/a\\", "and", "Foo", "I", "or", "\\Z\\"]
    assert is_extended("\\N/a\\")


# -- pass 1 and pass 2 ----------------------------------------------------------------


def test_two_signals_are_two_nodes(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, unmatched, graph = _built(tmp_path, fixtures_dir, "two.vhd", "")
    signals = sorted(
        (n, d["qualified_name"])
        for n, d in graph.nodes(data=True)
        if d["kind"] is NodeKind.SIGNAL and "N\\" in n.upper()
    )
    assert signals == [
        ("two.vhd::signal:rtl.\\N\\", "rtl.\\N\\"),
        ("two.vhd::signal:rtl.\\n\\", "rtl.\\n\\"),
    ]
    drivers = {
        name: [u for u, _v, d in graph.in_edges(name, data=True) if d["kind"] is EdgeKind.DRIVES]
        for name, _q in signals
    }
    assert [len(d) for d in drivers.values()] == [1, 1]
    assert _listed(payload) == ["\\N\\"]
    assert unmatched == []


def test_every_kind_of_name(tmp_path: Path, fixtures_dir: Path) -> None:
    """Entities, architectures, packages, labels, ports, generics, records
    and generate loops told apart by case only."""
    _p, _u, graph = _built(tmp_path, fixtures_dir, "names.vhd", "")
    names = sorted(
        d["name"]
        for _n, d in graph.nodes(data=True)
        if d["kind"] in (NodeKind.ENTITY, NodeKind.VHDL_PACKAGE, NodeKind.PARAMETER)
        and not d["attrs"].get("unresolved")
    )
    assert names == ["\\Leaf\\", "\\Pkg\\", "\\W\\", "\\leaf\\", "\\pkg\\", "\\w\\", "top"]
    assert _targets(graph, "\\Rtl\\", EdgeKind.IMPLEMENTS) == ["\\Leaf\\"]
    assert "\\Pkg\\" in _targets(graph, "\\Leaf\\", EdgeKind.USES_PACKAGE)
    assert "\\pkg\\" not in _targets(graph, "\\Leaf\\", EdgeKind.USES_PACKAGE)
    assert _targets(graph, "rtl.\\U_A\\", EdgeKind.INSTANTIATES) == ["\\Leaf\\"]
    assert _targets(graph, "rtl.\\u_a\\", EdgeKind.INSTANTIATES) == ["\\leaf\\"]
    assert _targets(graph, "\\Rtl\\.\\P\\", EdgeKind.READS) == ["\\D\\", "ca"]
    assert _targets(graph, "\\Rtl\\.\\p\\", EdgeKind.READS) == ["\\N/a\\", "\\d\\", "cb"]
    # The maps, formal by formal, and the dataflow through them.
    maps = sorted(
        (graph.nodes[v]["name"], d["attrs"].get("expr_text"))
        for u, v, d in graph.edges(data=True)
        if u.endswith("rtl.\\U_A\\") and d["kind"] is EdgeKind.CONNECTS
    )
    assert ("\\D\\", "\\X\\") in maps
    assert ("\\d\\", "\\x\\") in maps
    assert _targets(graph, "rtl.\\U_A\\", EdgeKind.PARAMETERIZES) == ["\\W\\", "\\w\\"]
    assert _targets(graph, "rtl.\\U_A\\", EdgeKind.READS) == ["\\X\\", "\\x\\", "ca", "cb"]
    loops = sorted(
        (d["attrs"]["generate"], d["attrs"]["loop_ranges"], d["attrs"]["target"])
        for _n, d in graph.nodes(data=True)
        if d["kind"] is NodeKind.INSTANCE and d["attrs"].get("generate")
    )
    assert loops == [(["\\G\\[]"], [[0, 1]], "\\Leaf\\"), (["\\g\\[]"], [[0, 1]], "\\leaf\\")]


def test_a_dot_in_an_entity_name_is_no_library(tmp_path: Path) -> None:
    (tmp_path / "t.vhd").write_text(
        "entity \\E.x\\ is end entity;\nentity t is end entity;\n"
        "architecture a of t is begin\n  u : entity work.\\E.x\\;\nend architecture;\n"
    )
    graph, _f, _m = SqliteStore(run_build(tmp_path).db_path).load()
    assert _targets(graph, "a.u", EdgeKind.INSTANTIATES) == ["\\E.x\\"]
    assert not [n for n in graph if n.startswith("unresolved:")]


def test_configuration_binds_an_extended_component(tmp_path: Path) -> None:
    port = "port (p : in bit);"
    (tmp_path / "t.vhd").write_text(
        f"entity \\Big\\ is {port} end entity;\nentity \\big\\ is {port} end entity;\n"
        f"entity top is {port} end entity;\n"
        "architecture \\R\\ of top is\n"
        f"  component \\C\\ is {port} end component;\n"
        f"  component \\c\\ is {port} end component;\n"
        "begin\n  \\U\\ : \\C\\ port map (p => p);\n  \\u\\ : \\c\\ port map (p => p);\n"
        "end architecture;\nconfiguration cfg of top is\n  for \\R\\\n"
        "    for \\U\\ : \\C\\ use entity work.\\Big\\; end for;\n"
        "    for all : \\c\\ use entity work.\\big\\; end for;\n"
        "  end for;\nend configuration;\n"
    )
    graph, _f, _m = SqliteStore(run_build(tmp_path).db_path).load()
    assert _targets(graph, "\\R\\.\\U\\", EdgeKind.INSTANTIATES) == ["\\Big\\"]
    assert _targets(graph, "\\R\\.\\u\\", EdgeKind.INSTANTIATES) == ["\\big\\"]


def test_mixed_language_binding(tmp_path: Path, fixtures_dir: Path) -> None:
    """A basic name binds across languages in any case; an extended one to a
    module or entity of the very same (escaped) name only, and never to its
    text without the backslashes."""
    for name in ("mixed.vhd", "mixed.sv"):
        shutil.copy(fixtures_dir / _DIR / name, tmp_path / name)
    graph, _f, _m = SqliteStore(run_build(tmp_path).db_path).load()

    def target(inst: str) -> tuple[str, bool]:
        (node,) = (
            v
            for u, v, d in graph.edges(data=True)
            if d["kind"] is EdgeKind.INSTANTIATES and graph.nodes[u]["qualified_name"] == inst
        )
        return graph.nodes[node]["name"], not node.startswith("unresolved:")

    assert target("rtl.basic") == ("SvMod", True)
    assert target("rtl.same") == ("\\Ext\\", True)
    assert target("rtl.other") == ("\\EXT\\", False)
    assert target("rtl.unescaped") == ("\\SvMod\\", False)
    assert target("stop.basic") == ("vent", True)
    assert target("stop.same") == ("\\Vext\\", True)
    assert target("stop.other") == ("\\VEXT\\", False)
    assert _targets(graph, "rtl.basic", EdgeKind.CONNECTS) == ["D", "ca"]
    assert _targets(graph, "rtl.same", EdgeKind.CONNECTS) == ["\\P\\", "ca"]
    assert _targets(graph, "stop.same", EdgeKind.CONNECTS) == ["\\Pp\\"]
    # ``\D\`` is no port of SvMod: the connection points at the module.
    assert _targets(graph, "rtl.formal", EdgeKind.CONNECTS) == ["SvMod"]


# -- SDC objects ----------------------------------------------------------------------

_NETS = "set_false_path -through [get_nets {%s}]"
_PINS = "set_false_path -through [get_pins {%s}]"
_CELLS = "set_false_path -from [get_cells {%s}]"
_EVERYTHING = {
    "two.vhd": ["\\N\\"],
    "ext.vhd": ["\\N_Ext\\", "plain"],
    "box.vhd": ["\\N\\"],
    "loop.vhd": ["\\S\\", "\\s\\"],
}


@pytest.mark.parametrize(
    ("design", "command", "name", "waived", "matched"),
    [
        # The rows of the issue.
        ("two.vhd", _NETS, "u_x/\\n\\", [], True),
        ("two.vhd", _NETS, "u_x/\\N\\", ["\\N\\"], True),
        ("two.vhd", _NETS, "u_x/n", [], False),
        ("ext.vhd", _NETS, "u_x/\\n_ext\\", [], False),
        ("ext.vhd", _NETS, "U_X/\\N_Ext\\", ["\\N_Ext\\"], True),
        ("ext.vhd", _NETS, "U_X/\\N_EXT\\", [], False),
        ("ext.vhd", _NETS, "U_X/Plain", ["plain"], True),
        # Globs.
        ("ext.vhd", _NETS, "U_X/\\N*", ["\\N_Ext\\"], True),
        ("ext.vhd", _NETS, "U_X/\\n*", [], False),
        ("ext.vhd", _NETS, "U_X/N*", [], False),
        ("ext.vhd", _NETS, "U_X/*", ["\\N_Ext\\", "plain"], True),
        ("ext.vhd", _CELLS, "U_X/*_reg", ["\\N_Ext\\", "plain"], True),
        # Black-box pins (#416).
        ("box.vhd", _PINS, "U_X/U_BB/\\A\\", ["\\N\\"], True),
        ("box.vhd", _PINS, "U_X/U_BB/\\a\\", [], True),
        ("box.vhd", _PINS, "u_x/u_bb/\\A*", ["\\N\\"], True),
        ("box.vhd", _PINS, "U_X/U_BB/A", [], False),
        # An extended loop label, bound (\W\ is 2, \w\ is 4) and local signal.
        ("loop.vhd", _PINS, "\\G\\[0].\\U_BB\\/\\A\\", ["\\s\\"], True),
        ("loop.vhd", _PINS, "\\G\\[2].\\U_BB\\/\\A\\", [], False),
        ("loop.vhd", _PINS, "\\G\\[0].\\U_BB\\/\\B\\", [], False),
        ("loop.vhd", _PINS, "\\G\\[*].\\U_BB\\/\\B\\", ["\\S\\"], True),
        ("loop.vhd", _PINS, "\\g\\[*].\\U_BB\\/\\B\\", [], False),
        # Flattened globs.
        ("loop.vhd", _PINS, "\\G\\_*_\\U_BB\\/\\B\\", ["\\S\\"], True),
        ("loop.vhd", _PINS, "\\g\\_*_\\U_BB\\/\\B\\", [], False),
    ],
)
def test_false_path_objects(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    command: str,
    name: str,
    waived: list[str],
    matched: bool,
) -> None:
    payload, unmatched, _g = _built(tmp_path, fixtures_dir, design, command % name)
    assert _waived(payload) == waived
    assert _listed(payload) == [n for n in _EVERYTHING[design] if n not in waived]
    assert unmatched == ([] if matched else [name])


@pytest.mark.parametrize("word", ["U_X/\\N_Ext\\", "{U_X/\\N_Ext\\ }"], ids=["bare", "space"])
def test_other_tcl_spellings(tmp_path: Path, fixtures_dir: Path, word: str) -> None:
    sdc = f"set_false_path -through [get_nets {word}]"
    payload, unmatched, _g = _built(tmp_path, fixtures_dir, "ext.vhd", sdc)
    assert (_waived(payload), unmatched) == (["\\N_Ext\\"], [])


@pytest.mark.parametrize(
    ("cells", "waived", "hints"),
    [
        ("\\U_A\\", ["rtl.\\U_A\\"], []),
        ("\\u_A\\", [], [None]),
        ("\\G\\(0).\\U\\", ["rtl.\\G\\[0].\\U\\"], []),
        ("\\G\\[*].\\U\\", ["rtl.\\G\\[*].\\U\\"], []),
        ("\\G\\_1__\\U\\", ["rtl.\\G\\[1].\\U\\"], []),
        ("\\G\\.\\U\\", [], ["\\G\\[*].\\U\\"]),
        # The other loop's instances, which have no crossing.
        ("\\g\\[*].\\U\\", [], []),
    ],
)
def test_instance_and_loop_labels(
    tmp_path: Path, fixtures_dir: Path, cells: str, waived: list[str], hints: list[str | None]
) -> None:
    payload, _u, _g = _built(tmp_path, fixtures_dir, "names.vhd", _CELLS % cells)
    assert [i for e in payload.get("cdc_suppressed", ()) for i in e["instances"]] == waived
    assert [u.get("indexed") for u in payload.get("unmatched_names", ())] == hints


def test_a_separator_inside_an_extended_name_waives_nothing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    r"""The SDC path readers still split ``\N/a\`` at its ``/`` (a documented
    limit): the object names no net, with a warning, and hides nothing."""
    name = "\\U_A\\/\\N/a\\"
    payload, unmatched, _g = _built(tmp_path, fixtures_dir, "names.vhd", _NETS % name)
    assert _waived(payload) == []
    assert _listed(payload) == ["\\N/a\\"]
    assert unmatched == [name]


_GENERATED = "create_generated_clock -name g -divide_by 1 -source %s [get_nets {U_X/%s}]"


@pytest.mark.parametrize(
    ("source", "own", "listed", "unmatched"),
    [
        ("[get_ports cb]", "\\Div\\", [], []),
        ("[get_ports ca]", "\\Div\\", ["r"], []),
        ("[get_ports cb]", "\\DIV\\", ["r"], ["U_X/\\DIV\\"]),
        # A -source object (#413).
        ("[get_nets {U_X/\\div\\}]", "\\Div\\", ["r"], []),
        ("[get_nets {U_X/\\DIV\\}]", "\\Div\\", ["r"], ["U_X/\\DIV\\"]),
    ],
)
def test_generated_clock(
    tmp_path: Path,
    fixtures_dir: Path,
    source: str,
    own: str,
    listed: list[str],
    unmatched: list[str],
) -> None:
    sdc = _GENERATED % (source, own)
    payload, missed, _g = _built(tmp_path, fixtures_dir, "div.vhd", sdc)
    assert _listed(payload) == listed
    assert missed == unmatched


@pytest.mark.parametrize(
    ("query", "name", "other"),
    [
        ("get_ports", "\\CA\\", "\\Ca\\"),
        ("get_cells", "\\U_X\\", "\\u_x\\"),
        ("get_nets", "\\U_X\\/\\N\\", "\\U_X\\/\\n\\"),
        ("get_nets", "\\U_X\\/\\N\\", "\\u_x\\/\\N\\"),
    ],
)
def test_guards(tmp_path: Path, fixtures_dir: Path, query: str, name: str, other: str) -> None:
    def guarded(tested: str) -> str:
        # The space before the brace: a backslash would escape it.
        body = _NETS % "\\U_X\\/\\N\\ "
        return f"if {{[llength [{query} -quiet {tested}]] > 0}} {{ {body} }}"

    held, unmatched, _g = _built(tmp_path / "a", fixtures_dir, "ports.vhd", guarded(name))
    assert (_waived(held), unmatched) == (["\\N\\"], [])
    failed, unmatched, _g = _built(tmp_path / "b", fixtures_dir, "ports.vhd", guarded(other))
    assert (_waived(failed), unmatched) == ([], [other])


def test_ports_and_case_analysis(tmp_path: Path, fixtures_dir: Path) -> None:
    r"""The clock ports ``\CA\`` and ``\ca\`` reach ``\Clk\`` and ``\clk\``."""
    sdc = (
        "create_clock -name a -period 5 [get_ports {\\CA\\}]\n"
        "create_clock -name b -period 7 [get_ports {\\ca\\}]\n"
        "create_clock -name z -period 9 [get_ports {\\Ca\\}]\n"
        "set_case_analysis 0 [get_ports {\\Sel\\}]\n"
        "set_case_analysis 0 [get_ports {\\sel\\}]"
    )
    payload, unmatched, _g = _built(tmp_path, fixtures_dir, "ports.vhd", sdc)
    assert _listed(payload) == ["\\N\\"]
    (crossing,) = payload["cdc_suspects"]
    assert (crossing["driver_domain"], crossing["reader_domain"]) == ("\\Clk\\", "\\clk\\")
    assert sorted(unmatched) == ["\\Ca\\", "\\sel\\"]


# -- queries --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "found"),
    [
        ("\\Leaf\\", ["\\Leaf\\"]),
        ("\\leaf\\", ["\\leaf\\"]),
        ("\\LEAF\\", []),
        ("leaf", []),
        ("\\L*", ["\\Leaf\\"]),
        ("\\[Ll]*", ["\\Leaf\\", "\\leaf\\"]),
        ("TOP", ["top"]),
    ],
)
def test_search_by_name(tmp_path: Path, fixtures_dir: Path, name: str, found: list[str]) -> None:
    """The tools find an extended name as written; graph and SQL agree."""
    _p, _u, graph = _built(tmp_path, fixtures_dir, "names.vhd", "")
    kinds = [NodeKind.ENTITY]
    query = GraphQuery(default_db_path(tmp_path))
    assert sorted(r["name"] for r in analysis.search_nodes(graph, name, kinds)) == found
    rows = query.search_nodes(name, kinds, None, 50, 0)["items"]
    assert sorted(r["name"] for r in rows) == found


def test_lookups_by_name(tmp_path: Path, fixtures_dir: Path) -> None:
    _p, _u, graph = _built(tmp_path, fixtures_dir, "names.vhd", "")
    query = GraphQuery(default_db_path(tmp_path))
    for signal, module, count in (
        ("\\N/a\\", "\\Leaf\\", 1),
        ("\\n/a\\", None, 0),
        ("\\N/a\\", "\\leaf\\", 0),
    ):
        drivers = analysis.signal_drivers(graph, signal, module=module)
        assert len(drivers) == count
        assert query.signal_drivers(signal, module, False) == drivers
    for unit, count in (("\\Leaf\\", 2), ("\\leaf\\", 2), ("\\LEAF\\", 0)):
        sites = analysis.instances_of(graph, unit)
        assert len(sites) == count
        assert query.instances_of(unit) == sites


# -- update of a database built before -------------------------------------------------


def _forget_marker(db: Path) -> None:
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (VHDL_NAMES_META,))


_ARCH = (
    "entity e is port (p : in bit); end entity;\narchitecture a of t is\n{}\nend architecture;\n"
)


@pytest.mark.parametrize(
    "text",
    [
        _ARCH.format("  signal \\N\\ : bit;\nbegin"),
        # In attrs only: a generate label.
        _ARCH.format("begin\n  \\G\\ : if true generate u : entity work.e; end generate;"),
        # In an edge only: an actual the file does not declare.
        _ARCH.format("begin\n  u : entity work.e port map (p => \\S\\);"),
        # A black box's port.
        _ARCH.format("begin\n  u : bbox port map (\\P\\ => '0');"),
    ],
    ids=["signal", "label", "actual", "black-box-port"],
)
def test_update_of_an_older_database_rebuilds_once(tmp_path: Path, text: str) -> None:
    (tmp_path / "a.vhd").write_text(text)
    db = run_build(tmp_path).db_path
    assert run_update(tmp_path).up_to_date
    _forget_marker(db)
    assert run_update(tmp_path).full_rebuild_reason == (
        "database predates case-sensitive VHDL extended identifiers"
    )
    assert run_update(tmp_path).up_to_date


def test_update_of_an_older_basic_database_stays_incremental(tmp_path: Path) -> None:
    text = _ARCH.format('  signal N : bit_vector(1 downto 0) := "00";\nbegin')
    (tmp_path / "a.vhd").write_text(text)
    (tmp_path / "b.vhd").write_text("entity f is end entity;\n")
    db = run_build(tmp_path).db_path
    _forget_marker(db)
    assert run_update(tmp_path).up_to_date
    (tmp_path / "b.vhd").write_text("entity g is end entity;\n")
    update = run_update(tmp_path)
    assert update.full_rebuild_reason is None
    assert update.reparsed == {"b.vhd": "changed"}
    assert VHDL_NAMES_META in SqliteStore(db).load_meta()


def test_update_of_an_older_sv_database_stays_incremental(tmp_path: Path) -> None:
    """An SV escaped name is no VHDL extended identifier."""
    (tmp_path / "a.sv").write_text("module \\M\\ (input \\a[0] ); endmodule\n")
    _forget_marker(run_build(tmp_path).db_path)
    assert run_update(tmp_path).up_to_date
