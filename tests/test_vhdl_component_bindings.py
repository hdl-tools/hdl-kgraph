"""What binds a VHDL component instance (#686).

Only a component configuration directly in the block of an architecture was read. A
configuration specification in the architecture, a block configuration inside
another and ``use configuration`` were not, so the instance had no entity and every
crossing in it was missing, without a word. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.analysis import hierarchy_tree
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_H = "library ieee; use ieee.std_logic_1164.all;\n"
_PORTS = "port (ca, cb, d : in std_logic; q : out std_logic)"
_SDC = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""


def _leaf(name: str, net: str) -> str:
    """An entity that takes ``d`` on ``cb``; its register *net* crosses there, too."""
    return (
        f"{_H}entity {name} is {_PORTS}; end;\n"
        f"architecture rtl of {name} is signal {net} : std_logic;\nbegin\n"
        f"  process (ca) begin if rising_edge(ca) then {net} <= d; end if; end process;\n"
        f"  process (cb) begin if rising_edge(cb) then q <= {net} xor d; end if; end process;\n"
        "end;\n"
    )


_LEAVES = {"e.vhd": _leaf("leaf_e", "e_l"), "f.vhd": _leaf("leaf_f", "f_l")}


def _inst(label: str, unit: str = "leaf_c") -> str:
    """An instance on the register ``a``, which the top level writes on ``ca``."""
    return f"{label} : {unit} port map (ca => ca, cb => cb, d => a, q => open);\n"


def _top(body: str, spec: str = "", component: str = "leaf_c", ports: str = _PORTS) -> str:
    return (
        f"{_H}entity top is {_PORTS}; end;\narchitecture str of top is\n"
        f"  signal a : std_logic; component {component} is {ports}; end component;\n"
        f"  {spec}\nbegin\n"
        "  process (ca) begin if rising_edge(ca) then a <= d; end if; end process;\n"
        f"{body}end;\n"
    )


def _cfg(body: str, name: str = "cfg") -> str:
    return f"configuration {name} of top is\n  for str\n    {body}\n  end for;\nend;\n"


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _put(root: Path, files: dict[str, str]) -> None:
    root.mkdir(exist_ok=True)
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)


def _crossings(root: Path, files: dict[str, str], **options: Any) -> list[str]:
    _put(root, {**_LEAVES, **files})
    run_build(root, options=BuildOptions(top=["top"], **options))
    return _found(root)


def _found(root: Path) -> list[str]:
    """The files of the entities that the register ``a`` crosses into."""
    rows = _payload(root)["cdc_suspects"]
    into = {(r["driver_id"].split("::")[0], r["reader_id"].split("::")[0]) for r in rows}
    return sorted(reader for driver, reader in into if driver == "t.vhd")


_LEAF_CFG = "configuration cl of leaf_e is for rtl end for; end;\n"
_ALL = "for all : leaf_c use entity work.leaf_e(rtl);"
_ALL_F = "for all : leaf_c use entity work.leaf_f(rtl);"
_IF_G = f"g : if true generate\n{_inst('u')}end generate;\n"
_ARMS = f"g : if x: d = '1' generate\n{_inst('u')}else y: generate\n{_inst('u')}end generate;\n"
_FOR_G = f"g : for i in 0 to 3 generate\n{_inst('u')}end generate;\n"


@pytest.mark.parametrize(
    ("body", "spec", "cfg", "found"),
    [
        # The rows of the issue; the first four are the controls.
        (_inst("u", "entity work.leaf_e"), "", "", ["e.vhd"]),
        (_inst("u"), "", _cfg(f"{_ALL} end for;"), ["e.vhd"]),
        (_inst("u"), "", "", []),
        (_inst("u", "entity work.nosuch"), "", "", []),
        (_inst("u"), _ALL, "", ["e.vhd"]),
        (_inst("u"), "for u : leaf_c use entity work.leaf_e;", "", ["e.vhd"]),
        (_IF_G, "", _cfg(f"for g {_ALL} end for; end for;"), ["e.vhd"]),
        (
            _inst("u"),
            "",
            _LEAF_CFG + _cfg("for all : leaf_c use configuration work.cl; end for;"),
            ["e.vhd"],
        ),
        (_inst("u"), "for all : leaf_c use configuration work.cl;", _LEAF_CFG, ["e.vhd"]),
        # Lists of labels, ``others``, and what neither names.
        (_inst("u") + _inst("v"), "for u, v : leaf_c use entity work.leaf_e;", "", ["e.vhd"]),
        (_inst("w"), "for u, v : leaf_c use entity work.leaf_e;", "", []),
        (
            _inst("u") + _inst("w"),
            "for u : leaf_c use entity work.leaf_e; for others : leaf_c use entity work.leaf_f;",
            "",
            ["e.vhd", "f.vhd"],
        ),
        (
            _inst("u"),
            "for u : leaf_c use entity work.leaf_e; for others : leaf_c use entity work.leaf_f;",
            "",
            ["e.vhd"],
        ),
        # A configuration declaration wins, for the instances that it binds.
        (_inst("u"), _ALL, _cfg("for u : leaf_c use entity work.leaf_f; end for;"), ["f.vhd"]),
        (
            _inst("u") + _inst("v"),
            _ALL,
            _cfg("for u : leaf_c use entity work.leaf_f; end for;"),
            ["e.vhd", "f.vhd"],
        ),
        # One without a binding indication leaves the specification.
        (_inst("u"), _ALL, _cfg("for u : leaf_c end for;"), ["e.vhd"]),
        (_inst("u"), _ALL, _cfg("for u : leaf_c use open; end for;"), []),
        # The other spellings of an instance, and of an entity.
        (_inst("u", "component leaf_c"), _ALL, "", ["e.vhd"]),
        (
            _inst("u", "work.pk.leaf_c"),
            "for all : work.pk.leaf_c use entity leaf_e;",
            "",
            ["e.vhd"],
        ),
        (_inst("U"), "FOR ALL : Leaf_C USE ENTITY WORK.Leaf_E(RTL); END FOR;", "", ["e.vhd"]),
        (_inst("u"), "", _cfg(f"{_ALL} end for;").replace("of top", "of work.top"), ["e.vhd"]),
    ],
)
def test_what_binds_an_instance(
    tmp_path: Path, body: str, spec: str, cfg: str, found: list[str]
) -> None:
    assert _crossings(tmp_path / "r", {"t.vhd": _top(body, spec), "c.vhd": cfg}) == found


def _block(name: str, spec: str, label: str) -> str:
    return f"{name} : block\n  {spec}\nbegin\n{_inst(label)}end block;\n"


@pytest.mark.parametrize(
    ("body", "spec", "cfg", "found"),
    [
        # A specification is for the block it is in, by the arm too.
        (_block("b", _ALL, "u"), "", "", ["e.vhd"]),
        (_block("b", _ALL, "u") + _block("c", _ALL_F, "u"), "", "", ["e.vhd", "f.vhd"]),
        (
            f"g : if d = '1' generate\n{_ALL}\nbegin\n{_inst('u')}"
            f"else generate\n{_ALL_F}\nbegin\nend generate;\n",
            "",
            "",
            ["e.vhd"],
        ),
        (_FOR_G.replace("generate\n", f"generate\n{_ALL}\nbegin\n", 1), _ALL_F, "", ["e.vhd"]),
        # So is a component configuration, at any depth.
        (_FOR_G, "", _cfg(f"{_ALL_F} end for; for g {_ALL} end for; end for;"), ["e.vhd"]),
        (
            f"g : for i in 0 to 3 generate\n{_block('b', '', 'u')}end generate;\n",
            "",
            _cfg(f"for g for b {_ALL} end for; end for; end for;"),
            ["e.vhd"],
        ),
        # Nothing else binds it: the nearest block around it does (LRM: unbound).
        (_FOR_G, _ALL, "", ["e.vhd"]),
        (_FOR_G, _ALL_F, _cfg(f"{_ALL} end for;"), ["e.vhd"]),
        # An index names some of the iterations.
        (_FOR_G, "", _cfg(f"for g(0) {_ALL} end for; end for;"), ["e.vhd"]),
        (
            _FOR_G,
            "",
            _cfg(f"for g(0) {_ALL} end for; end for; for g(3 downto 1) {_ALL_F} end for; end for;"),
            ["e.vhd", "f.vhd"],
        ),
        (_FOR_G, "", _cfg(f"for g(4) {_ALL} end for; end for;"), []),
        # ... and the others keep what binds them otherwise.
        (
            _FOR_G.replace("generate\n", f"generate\n{_ALL_F}\nbegin\n", 1),
            "",
            _cfg(f"for g(0 to 2) {_ALL} end for; end for;"),
            ["e.vhd", "f.vhd"],
        ),
        (
            _FOR_G.replace("generate\n", f"generate\n{_ALL_F}\nbegin\n", 1),
            "",
            _cfg(f"for g(0 to 3) {_ALL} end for; end for;"),
            ["e.vhd"],
        ),
        # An arm is named by its label.
        (
            _ARMS,
            "",
            _cfg(f"for g(x) {_ALL} end for; end for;"),
            ["e.vhd"],
        ),
        (
            _ARMS,
            "",
            _cfg(f"for g(x) {_ALL} end for; end for; for g(y) {_ALL_F} end for; end for;"),
            ["e.vhd", "f.vhd"],
        ),
        (
            f"g : case d generate\nwhen x: '1' => {_inst('u')}end generate;\n",
            "",
            _cfg(f"for g(z) {_ALL} end for; end for;"),
            [],
        ),
    ],
)
def test_the_block_that_a_binding_is_for(
    tmp_path: Path, body: str, spec: str, cfg: str, found: list[str]
) -> None:
    assert _crossings(tmp_path / "r", {"t.vhd": _top(body, spec), "c.vhd": cfg}) == found


@pytest.mark.parametrize(
    ("bounds", "index", "found"),
    [
        ("0 to n - 1", "0 to N-1", ["e.vhd"]),  # all of them, as it is written
        ("n - 1 downto 0", "0 to n - 1", ["e.vhd"]),
        ("0 to n - 1", "0 to 1", ["e.vhd", "f.vhd"]),  # may leave some out
        ("0 to 3", "k", ["e.vhd", "f.vhd"]),
        ("0 to 9999", "0", ["e.vhd", "f.vhd"]),
    ],
)
def test_iterations_that_are_not_known(
    tmp_path: Path, bounds: str, index: str, found: list[str]
) -> None:
    body = _FOR_G.replace("0 to 3", bounds).replace("generate\n", f"generate\n{_ALL_F}\nbegin\n", 1)
    cfg = _cfg(f"for g({index}) {_ALL} end for; end for;")
    assert _crossings(tmp_path / "r", {"t.vhd": _top(body), "c.vhd": cfg}) == found


def test_the_default_binding_and_what_replaces_it(tmp_path: Path) -> None:
    """A component with the name of an entity is bound to it, unless told otherwise in
    its own block: ``use open`` leaves it without one."""
    for at, (spec, body, found) in enumerate(
        [
            ("", _inst("u", "leaf_e"), ["e.vhd"]),
            ("", _inst("u", "work.pk.leaf_e"), ["e.vhd"]),
            ("for all : leaf_e use entity work.leaf_f;", _inst("u", "leaf_e"), ["f.vhd"]),
            ("for all : leaf_e use open;", _inst("u", "leaf_e"), []),
            (
                "for all : leaf_e use entity work.leaf_f;",
                _FOR_G.replace("leaf_c", "leaf_e"),
                ["e.vhd"],
            ),
        ]
    ):
        root = tmp_path / str(at)
        assert _crossings(root, {"t.vhd": _top(body, spec, "leaf_e")}) == found


def test_two_configurations_of_one_entity(tmp_path: Path) -> None:
    """Which one is elaborated is not known: the crossings of both are listed, not
    those of the file that comes first."""
    files = {
        "t.vhd": _top(_inst("u")),
        "c.vhd": _cfg(f"{_ALL} end for;"),
        "c2.vhd": _cfg(f"{_ALL_F} end for;", "cfg2"),
    }
    assert _crossings(tmp_path / "r", files) == ["e.vhd", "f.vhd"]


_MID = (
    f"{_H}entity mid is {_PORTS}; end;\narchitecture str of mid is\n"
    f"  component leaf_c is {_PORTS}; end component;\nbegin\n"
    f"{_inst('x').replace('=> a', '=> d')}end;\n"
)


@pytest.mark.parametrize(
    ("use", "spec", "more"),
    [
        ("use entity work.mid;", "", ""),
        ("", "for all : mid_c use entity work.mid;", ""),
        ("use configuration work.cm;", "", "configuration cm of mid is for str end for; end;\n"),
        ("", "", ""),  # bound by its name
    ],
)
def test_the_configuration_of_an_instance_configures_what_is_in_it(
    tmp_path: Path, use: str, spec: str, more: str
) -> None:
    component = "mid_c" if use or spec else "mid"
    inner = f"for str {_ALL} end for; end for;"
    files = {
        "m.vhd": _MID,
        "t.vhd": _top(_inst("u", component), spec, component),
        "c.vhd": more + _cfg(f"for u : {component} {use} {inner} end for;"),
    }
    assert _crossings(tmp_path / "r", files) == ["e.vhd"]


def test_an_entity_of_another_library(tmp_path: Path) -> None:
    """Both libraries have a ``leaf_e``: the binding names the one."""
    files = {"lib2/e.vhd": _leaf("leaf_e", "lib2_l")}
    for at, (library, found) in enumerate((("lib2", ["lib2/e.vhd"]), ("work", ["e.vhd"]))):
        root = tmp_path / str(at)
        spec = _ALL.replace("work.", f"{library}.")
        libraries = {"lib2": root / "lib2"}
        top = {**files, "t.vhd": _top(_inst("u"), spec)}
        assert _crossings(root, top, vhdl_libraries=libraries) == found


@pytest.mark.parametrize(
    "port_map",
    ["ca => c0, cb => c1, d => din, q => dout", "c0, c1, din, dout", "to_x01(ca) => c0, c1, din"],
)
def test_the_port_map_of_a_binding(tmp_path: Path, port_map: str) -> None:
    """The ports of the component may have other names than those of the entity."""
    ports = "port (c0, c1, din : in std_logic; dout : out std_logic)"
    spec = f"for all : leaf_c use entity work.leaf_e port map ({port_map});"
    body = "u : leaf_c port map (c0 => ca, c1 => cb, din => a, dout => q);\n"
    root = tmp_path / "r"
    assert _crossings(root, {"t.vhd": _top(body, spec, ports=ports)}) == ["e.vhd"]
    direct = "u : entity work.leaf_e port map (ca => ca, cb => cb, d => a, q => q);\n"
    _crossings(tmp_path / "d", {"t.vhd": _top(direct, "", ports=ports)})
    if "to_x01" not in port_map:  # that one leaves ``q`` open
        assert _payload(root) == _payload(tmp_path / "d")


def test_the_architecture_of_a_binding(tmp_path: Path) -> None:
    """The tree has the architecture that the binding names, as for a direct entity."""
    other = "architecture alt of leaf_e is begin q <= d; end;\n"
    for at, unit in enumerate(("entity work.leaf_e(alt)", "leaf_c", "leaf_c")):
        root = tmp_path / str(at)
        spec = ("", _ALL.replace("rtl", "alt"), "for all : leaf_c use configuration work.cl;")[at]
        files = {"a.vhd": other, "t.vhd": _top(_inst("u", unit), spec)}
        files["c.vhd"] = _LEAF_CFG.replace("rtl", "alt") if at == 2 else ""
        _crossings(root, files)
        graph = SqliteStore(default_db_path(root)).load()[0]
        (child,) = hierarchy_tree(graph, "t.vhd::entity:top").children
        assert (child.module_name, child.architecture) == ("leaf_e", "alt")


def test_an_unbound_instance_is_reported_as_an_unknown_module_is(tmp_path: Path) -> None:
    """The build counts it as unresolved and ``query unresolved`` lists it, with its
    ports, as for a SystemVerilog instance of a module without a source."""
    _put(tmp_path / "v", {"t.vhd": _top(_inst("u"))})
    module = "module top(input ca, cb, d, output q);\n  leaf_c u(.ca(ca), .cb(cb), .d(d), .q(q));\n"
    _put(tmp_path / "s", {"t.sv": f"{module}endmodule\n"})
    counts = []
    for root in (tmp_path / "v", tmp_path / "s"):
        report = run_build(root)
        graph = SqliteStore(default_db_path(root)).load()[0]
        stubs = {n for n, d in graph.nodes(data=True) if d["attrs"].get("unresolved")}
        stubs = {n for n in stubs if "ieee" not in n}
        assert {str(n).rsplit(":", 1)[1] for n in stubs} == {
            "leaf_c",
            *(f"leaf_c.{port}" for port in ("ca", "cb", "d", "q")),
        }
        counts.append(report.unresolved_count - (root.name == "v"))  # the ieee package
    assert counts == [5, 5]


# -- SDC names ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obj",
    [
        "[get_nets g(1)/u/e_l]",
        "[get_nets {g(1)/u:e_l}]",
        "[get_nets g_1_u_e_l]",
        "[get_cells {g[1].u/e_l_reg}]",
        "[get_nets {leaf_e:u/e_l}]",
        "[get_nets e_l]",
        "[get_nets {u/e_l}]",
        "[get_nets {g(1)/u/nosuch}]",
        "[get_nets {leaf_c:u/e_l}]",
    ],
)
def test_sdc_names_read_as_for_a_direct_entity(tmp_path: Path, obj: str) -> None:
    """The whole report is the same, with what it says of a name that is not there."""
    forms = {
        "direct": (_FOR_G.replace(": leaf_c", ": entity work.leaf_e"), ""),
        "spec": (_FOR_G.replace("generate\n", f"generate {_ALL} begin\n", 1), ""),
        "cfg": (_FOR_G, _cfg(f"for g {_ALL} end for; end for;")),
    }
    sdc = f"{_SDC}set_false_path -through {obj}\n"
    payloads = {}
    for name, (body, cfg) in forms.items():
        _crossings(tmp_path / name, {"t.vhd": _top(body), "c.vhd": cfg, "c.sdc": sdc})
        payloads[name] = _payload(tmp_path / name)
    assert payloads["spec"] == payloads["direct"] == payloads["cfg"]


def test_the_note_on_a_net_in_a_block_of_a_bound_entity(tmp_path: Path) -> None:
    """``u/n`` leaves out the block ``gb`` of the entity, as the note says."""
    leaf = (
        f"{_H}entity leaf_b is {_PORTS}; end;\narchitecture rtl of leaf_b is begin\n"
        "gb : if true generate signal n : std_logic; begin\n"
        "  process (ca) begin if rising_edge(ca) then n <= d; end if; end process;\n"
        "  process (cb) begin if rising_edge(cb) then q <= n; end if; end process;\n"
        "end generate;\nend;\n"
    )
    spec = "for all : leaf_c use entity work.leaf_b;"
    files = {"b.vhd": leaf, "c.sdc": f"{_SDC}set_false_path -through [get_nets u/n]\n"}
    _crossings(tmp_path / "r", {**files, "t.vhd": _top(_inst("u"), spec)})
    _crossings(tmp_path / "d", {**files, "t.vhd": _top(_inst("u", "entity work.leaf_b"))})
    (row,) = _payload(tmp_path / "r")["unmatched_names"]
    assert row["in_block_names"]
    assert _payload(tmp_path / "r") == _payload(tmp_path / "d")


# -- the fixture and updates ---------------------------------------------------------------


def _bound(root: Path) -> set[tuple[str, str, float]]:
    graph = SqliteStore(default_db_path(root)).load()[0]
    return {
        (graph.nodes[u]["qualified_name"], graph.nodes[v]["name"], data["confidence"])
        for u, v, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.INSTANTIATES
    }


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    root = tmp_path / "r"
    shutil.copytree(fixtures_dir / "vhdl_component_bindings", root)
    report = run_build(root, options=BuildOptions(top=["btop"]))
    assert not [w for w in report.warnings if ".sdc" in w]
    assert _bound(root) == {
        ("str.u", "leaf_e", 0.8),
        ("str.v", "leaf_e", 0.8),
        ("str.w", "leaf_e", 0.8),
        ("str.k", "leaf_f", 1.0),  # of mid_e, in one file with it
        ("str.x", "leaf_e", 0.8),
        ("str.y", "leaf_e", 0.8),
        ("str.z", "leaf_e", 0.6),
        ("str.z", "leaf_f", 0.6),
        ("str.m", "mid_e", 0.8),
    }
    payload = _payload(root)
    waived = {(r["signal_name"], i) for r in payload["cdc_suppressed"] for i in r["instances"]}
    assert waived == {("e_l", "str.u"), ("e_l", "str.b.y"), ("f_l", "str.k")}


_STATES = {
    "": {},
    "the specification": {"t.vhd": _top(_inst("u"), _ALL)},
    "another specification": {"t.vhd": _top(_inst("u"), _ALL_F)},
    "a configuration": {"c.vhd": _cfg(f"{_ALL} end for;")},
    "another configuration": {"c.vhd": _cfg(f"{_ALL_F} end for;")},
    "both": {"t.vhd": _top(_inst("u"), _ALL), "c.vhd": _cfg(f"{_ALL_F} end for;")},
    "a configuration of the entity": {
        "t.vhd": _top(_inst("u"), "for all : leaf_c use configuration work.cl;"),
        "c.vhd": _LEAF_CFG,
    },
    "no such configuration": {
        "t.vhd": _top(_inst("u"), "for all : leaf_c use configuration work.cl;")
    },
}
_FOUND = [[], ["e.vhd"], ["f.vhd"], ["e.vhd"], ["f.vhd"], ["f.vhd"], ["e.vhd"], []]


def test_update_equals_build_through_every_binding(tmp_path: Path) -> None:
    """Each of :data:`_STATES` after each other one. Only the file with the binding
    changes; the configuration's comes and goes."""
    root, fresh = tmp_path / "u", tmp_path / "b"
    options = BuildOptions(top=["top"])
    base = {**_LEAVES, "t.vhd": _top(_inst("u")), "c.sdc": _SDC}
    _put(root, base)
    run_build(root, options=options)
    order = [*range(len(_FOUND)), *reversed(range(len(_FOUND))), 3, 1, 4, 2, 6, 3, 7, 5, 0]
    for at in order:
        files = {**base, **list(_STATES.values())[at]}
        if "c.vhd" not in files:
            (root / "c.vhd").unlink(missing_ok=True)
            (fresh / "c.vhd").unlink(missing_ok=True)
        for where in (root, fresh):
            _put(where, files)
        run_update(root, options=options)
        run_build(fresh, options=options)
        assert _payload(root) == _payload(fresh)
        assert _found(root) == _FOUND[at]
        assert _bound(root) == _bound(fresh)


def test_the_file_of_the_entity_appears_later(tmp_path: Path) -> None:
    root = tmp_path / "r"
    options = BuildOptions(top=["top"])
    for spec, cfg in ((_ALL, ""), ("", _cfg(f"{_ALL} end for;"))):
        _put(root, {"t.vhd": _top(_inst("u"), spec), "c.vhd": cfg})
        run_build(root, options=options)
        assert _found(root) == []
        _put(root, _LEAVES)
        run_update(root, options=options)
        assert _found(root) == ["e.vhd"]
        for name in _LEAVES:
            (root / name).unlink()
        run_update(root, options=options)
        assert _found(root) == []


def test_every_binding_of_the_fixture_is_an_edge(tmp_path: Path, fixtures_dir: Path) -> None:
    """The BINDS edges say where a binding is written, and to what."""
    root = tmp_path / "r"
    shutil.copytree(fixtures_dir / "vhdl_component_bindings", root)
    run_build(root)
    graph = SqliteStore(default_db_path(root)).load()[0]
    found = {
        (graph.nodes[u]["name"], graph.nodes[v]["name"], str(d["attrs"].get("instances")))
        for u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.BINDS and d["attrs"].get("role") == "binding"
    }
    text = "".join((root / name).read_text() for name in ("top.vhd", "cfg.vhd"))
    assert len(found) == 9 == len(re.findall(r"\buse (?:entity|configuration)\b", text))
    assert ("str", "leaf_cfg", "all") in found
    assert ("top_cfg", "leaf_f", "['z']") in found
