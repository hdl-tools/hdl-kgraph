"""The generics of the unit behind a VHDL component (#697).

A generic gets its value from the `generic map` of the binding, the instance, the default of
the component and that of the entity, in this order. Pass 2 read only that of the instance and
the default of the entity: a generate loop then had the wrong length, and a waiver of one
iteration waived the others without a word. Each design is compared with the one that
instantiates the entity with the same value.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.graph.vhdl_generics import component_generics, generic_values
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_FIXTURE = Path(__file__).parent / "fixtures" / "vhdl_component_generics"
_LEAF = (_FIXTURE / "leaf.vhd").read_text()
_SV = "module ge #(parameter N = 1) (input logic ck, d, output logic [3:0] q);\n" + "\n".join(
    (_FIXTURE / "leaf.sv").read_text().splitlines()[1:]
)
_H = "library ieee; use ieee.std_logic_1164.all;\n"
_SDC = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""
_WAIVED = "set_false_path -to [get_cells {{{}/g[0].f/qr_reg}}]\n"
_PORTS = "port (ck, d : in std_logic; q : out std_logic_vector(3 downto 0));"
_MAP = "port map (ck => cb, d => a, q => m)"


def _component(generics: str, name: str = "ge") -> str:
    held = f"generic ({generics}); " if generics else ""
    return f"component {name} is {held}{_PORTS} end component;"


def _top(inst: str, decl: str = "", generic: str = "") -> str:
    return (
        f"{_H}entity top is {generic} port (ca, cb, d : in std_logic;\n"
        "  m, m2 : out std_logic_vector(3 downto 0)); end;\n"
        f"architecture rtl of top is\n  signal a : std_logic;\n  {decl}\nbegin\n"
        "  process (ca) begin if rising_edge(ca) then a <= d; end if; end process;\n"
        f"  {inst}\nend;\n"
    )


def _build(tmp_path: Path, files: dict[str, str]) -> Any:
    root = tmp_path / str(len(list(tmp_path.iterdir())))
    root.mkdir()
    for name, text in {"c.sdc": _SDC + _WAIVED.format("u"), **files}.items():
        (root / name).write_text(text)
    run_build(root)
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _rows(payload: Any) -> list[tuple[Any, ...]]:
    keys = ("signal_name", "driver_domain", "reader_domain", "occurrence_count", "instances")
    return [tuple(row.get(key) for key in keys) for row in payload["cdc_suspects"]]


def _listed(payload: Any) -> set[str]:
    """The iterations that some row lists."""
    return {
        path.rpartition(".g")[2].partition(".")[0]
        for row in payload["cdc_suspects"]
        for path in row.get("instances") or ()
    }


def _bound(generic_map: str, generics: str = "w : integer := 1", rest: str = "") -> str:
    decl = _component(generics, "gc")
    return f"{decl}\n  for all : gc use entity work.ge {generic_map}; {rest}"


#: Designs in which ``n`` of the entity is 4.
_FOUR = {
    "default of the component": _top(f"u : ge {_MAP};", _component("n : integer := 4")),
    "the instance": _top(f"u : ge generic map (n => 4) {_MAP};", _component("n : integer := 2")),
    "by position in the order of the component": _top(
        f"u : ge generic map (0, 4) {_MAP};", _component("z : integer := 0; n : integer := 1")
    ),
    "open by position": _top(
        f"u : ge generic map (open, 4) {_MAP};", _component("z : integer := 0; n : integer := 1")
    ),
    "open leaves the default": _top(
        f"u : ge generic map (n => open) {_MAP};", _component("n : integer := 4")
    ),
    "no generic map in the binding": _top(
        f"u : gc generic map (n => 4) {_MAP};", _bound("", "n : integer := 1")
    ),
    "binding, the instance": _top(
        f"u : gc generic map (w => 4) {_MAP};", _bound("generic map (n => w)")
    ),
    "binding, the default of the component": _top(
        f"u : gc {_MAP};", _bound("generic map (n => W)", "W : integer := 4")
    ),
    "binding, a literal": _top(f"u : gc {_MAP};", _bound("generic map (4)", "")),
    "binding, an expression": _top(
        f"u : gc generic map (w => 1 + 1) {_MAP};", _bound("generic map (n => w * 2)")
    ),
    "a generic of the top": _top(
        f"u : gc generic map (w => k) {_MAP};",
        _bound("generic map (n => w + 1)"),
        "generic (k : integer := 3);",
    ),
    "a component in a block": _top(
        f"b : block is {_component('n : integer := 4')} begin u : ge {_MAP}; end block;",
        _component("n : integer := 2"),
    ),
}


@pytest.mark.parametrize("leaf", ["vhdl", "sv"])
@pytest.mark.parametrize("case", _FOUR)
def test_the_value_of_a_generic(tmp_path: Path, case: str, leaf: str) -> None:
    files = {"e.vhd": _LEAF}
    if leaf == "sv":
        files = {"e.vhd": _LEAF.partition("\n\n")[0], "e.sv": _SV}
    path = "b/u" if "block" in case else "u"
    found = _build(tmp_path, {**files, "t.vhd": _FOUR[case], "c.sdc": _SDC + _WAIVED.format(path)})
    direct = _top(f"u : entity work.ge generic map (n => 4) {_MAP};")
    if path != "u":
        direct = _top(f"b : block begin u : entity work.ge generic map (n => 4) {_MAP}; end block;")
    plain = _build(tmp_path, {**files, "t.vhd": direct, "c.sdc": _SDC + _WAIVED.format(path)})
    assert _rows(found) == _rows(plain)
    assert _listed(found) == {"[1]", "[2]", "[3]"}


_CFG = "configuration cf of top is for rtl\n  for u : gc {} end for;\nend for; end;\n"


@pytest.mark.parametrize(
    ("decl", "bound"),
    [
        (_component("w : integer := 4", "gc"), "use entity work.ge generic map (n => w);"),
        (_bound("generic map (n => 2)"), "generic map (n => 4);"),
        (_bound("", "n : integer := 2"), "generic map (n => 4);"),
    ],
)
def test_a_configuration_gives_the_value(tmp_path: Path, decl: str, bound: str) -> None:
    files = {"e.vhd": _LEAF, "t.vhd": _top(f"u : gc {_MAP};", decl), "f.vhd": _CFG.format(bound)}
    assert _listed(_build(tmp_path, files)) == {"[1]", "[2]", "[3]"}


def test_a_configuration_adds_the_port_map(tmp_path: Path) -> None:
    ports = "port (y, x : in std_logic; q : out std_logic_vector(3 downto 0));"
    decl = f"component gc is generic (n : integer := 4); {ports} end component;"
    decl += " for u : gc use entity work.ge;"
    files = {
        "e.vhd": _LEAF,
        "t.vhd": _top("u : gc port map (a, cb, m);", decl),
        "f.vhd": _CFG.format("port map (ck => x, d => y, q => q);"),
    }
    assert _listed(_build(tmp_path, files)) == {"[1]", "[2]", "[3]"}


def test_two_instances_with_other_values(tmp_path: Path) -> None:
    text = _top(
        f"u : gc generic map (w => 2) {_MAP}; v : gc {_MAP.replace('m)', 'm2)')};",
        _bound("generic map (n => w + 1)", "w : integer := 1"),
    )
    sdc = _SDC + _WAIVED.format("u") + _WAIVED.format("v")
    found = _build(tmp_path, {"e.vhd": _LEAF, "t.vhd": text, "c.sdc": sdc})
    ge = "entity work.ge generic map (n => {})"
    direct = f"u : {ge.format(3)} {_MAP}; v : {ge.format(2)} {_MAP.replace('m)', 'm2)')};"
    plain = _build(tmp_path, {"e.vhd": _LEAF, "t.vhd": _top(direct), "c.sdc": sdc})
    assert _rows(found) == _rows(plain) != []


#: Designs in which the value of ``n`` is not known.
_UNKNOWN = {
    "no declaration of the component": {"t.vhd": _top(f"u : work.vendor.ge {_MAP};")},
    "a constant of a package": {
        "p.vhd": f"{_H}package pk is constant k : integer := 4;\n"
        f"  {_component('n : integer := k')} end;\n",
        # The other `k` is not that of the package.
        "t.vhd": _top(f"u : work.pk.ge {_MAP};", generic="generic (k : integer := 1);"),
    },
    "no default": {"t.vhd": _top(f"u : ge {_MAP};", _component("n : integer"))},
    "a function": {"t.vhd": _top(f"u : gc {_MAP};", _bound("generic map (n => f(w))"))},
    "two configurations": {
        "t.vhd": _top(f"u : gc {_MAP};", _component("w : integer := 1", "gc")),
        "f.vhd": _CFG.format("use entity work.ge generic map (n => 1);")
        + _CFG.format("use entity work.ge generic map (n => 4);").replace("cf", "cg"),
    },
}


@pytest.mark.parametrize("case", _UNKNOWN)
def test_a_value_that_is_not_known_waives_no_other_iteration(tmp_path: Path, case: str) -> None:
    found = _build(tmp_path, {"e.vhd": _LEAF, **_UNKNOWN[case]})
    assert [row[:3] for row in _rows(found)] == [("d", "ca", "ck")]


def _edges(root: Path) -> dict[tuple[str, str], str]:
    graph = SqliteStore(default_db_path(root)).load()[0]
    return {
        (graph.nodes[inst]["name"], graph.nodes[generic]["name"]): d["attrs"]["value_text"]
        for inst, generic, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.PARAMETERIZES
    }


def test_fixture(tmp_path: Path) -> None:
    found = _build(tmp_path, {p.name: p.read_text() for p in _FIXTURE.iterdir()})
    root = tmp_path / "0"
    graph = SqliteStore(default_db_path(root)).load()[0]
    given = {
        d["name"]: d["attrs"].get("param_overrides")
        for _id, d in graph.nodes(data=True)
        if d["kind"] is NodeKind.INSTANCE and d["name"].startswith("u")
    }
    assert given == {
        "u0": [["n", "4"]],
        "u1": [["n", "2 + 1"]],
        "u2": [["N", "2"]],
        "u3": [["n", "pk.four"]],
    }
    assert _edges(root) == {("u1", "n"): "2 + 1", ("u1", "ge"): "0", ("u2", "N"): "2"}
    # Instances of one entity with different loops: each iteration counts.
    assert [row[4] for row in _rows(found)] == [
        ["rtl.u0.g[*].f", "rtl.u1.g[*].f", "rtl.u3.g[*].f", "sge.g[1].f"]
    ]


@pytest.mark.parametrize(
    ("given", "generic_map", "rebound", "expected"),
    [
        ([], None, [], {"n": "4", "k": "n0 + 1"}),
        ([["n", "7"]], None, [], {"n": "7", "k": "n0 + 1"}),
        ([[None, "7"], [None, "open"]], None, [], {"n": "7", "k": "n0 + 1"}),
        ([], [], [], {}),
        ([], [["k", "n * n"]], [], {"k": "4 * 4"}),
        ([["n", "a + b"]], [["k", "2 * n"]], [], {"k": "2 * (a + b)"}),
        ([], [["k", "x.n + n'length"]], [], {"k": "x.n + 4'length"}),
        ([], [["k", '"n" & n']], [], {"k": '"n" & 4'}),
        ([], [["k(0)", "1"]], [], {"k": "c.k"}),
        ([], [["n", "1"]], [["k", "n"]], {"n": "1", "k": "4"}),
        ([], None, [["k", None]], {"n": "4", "k": "c.k"}),
    ],
)
def test_generic_values(
    given: Any, generic_map: Any, rebound: Any, expected: dict[str, str]
) -> None:
    defaults = component_generics([["n", "4"], ["k", "n0 + 1"]], None)
    assert generic_values("c", defaults, given, generic_map, rebound, ["n", "k"]) == expected


def test_a_component_that_is_not_known() -> None:
    assert generic_values("c", None, [["n", "3"]], None, (), ["n", "k"]) == {"n": "3", "k": "c.k"}
    # By position: the order may be another than that of the entity.
    assert generic_values("c", None, [[None, "3"]], None, (), ["n", "k"])["n"] == "c.n"
    assert generic_values("c", None, [[None, "3"]], None, (), ["n"]) == {"n": "3"}
    assert generic_values("c", None, [], [["n", "w + 1"]], (), ["n", "k"]) == {"n": "c.w + 1"}
    declared = [["n", "width / 2"], ["k", "n"]]
    assert component_generics(declared, "pk") == {"n": "pk.width / 2", "k": "n"}
