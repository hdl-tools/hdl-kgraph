"""The order of a VHDL component's ports counts, not that of the entity (#696).

A component may list its ports in another order than the entity. An instance that
connects by position goes by the component, and the binding goes by name. Pass 2 used the
order of the entity: a clock ended at a data port, and the crossing was missing without a
word. Each design is compared with the one that connects by name.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_FIXTURE = Path(__file__).parent / "fixtures" / "vhdl_component_port_order"
_H = "library ieee; use ieee.std_logic_1164.all;\n"
_SDC = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""
_LEAF = (
    f"{_H}entity ea is port (ck, d : in std_logic; q : out std_logic); end;\n"
    "architecture rtl of ea is begin\n"
    "  process (ck) begin if rising_edge(ck) then q <= d; end if; end process;\nend;\n"
)
_SV = "module ea(input logic ck, d, output logic q); always_ff @(posedge ck) q <= d; endmodule\n"
_SWAPPED = "d, ck : in std_logic; q : out std_logic"


def _component(ports: str = _SWAPPED, name: str = "ea") -> str:
    return f"component {name} is port ({ports}); end component;"


def _package(name: str, *components: str) -> str:
    return f"{_H}package {name} is\n  {' '.join(components)}\nend;\n"


def _top(inst: str, decl: str = "", context: str = "", between: str = "") -> str:
    return (
        f"{_H}{context}entity top is port (ca, cb, d : in std_logic; q : out std_logic); end;\n"
        f"{between}architecture rtl of top is\n  signal a : std_logic;\n  {decl}\nbegin\n"
        "  process (ca) begin if rising_edge(ca) then a <= d; end if; end process;\n"
        f"  {inst}\nend;\n"
    )


def _build(tmp_path: Path, files: dict[str, str]) -> Any:
    root = tmp_path / str(len(list(tmp_path.iterdir())))
    root.mkdir()
    for name, text in {"c.sdc": _SDC, **files}.items():
        (root / name).write_text(text)
    report = run_build(root)
    assert report.warnings == [] and report.preproc_warnings == []
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


_BY_POSITION = "u : {} port map (a, cb, q);"
_BY_NAME = "u : entity work.ea port map (d => a, ck => cb, q => q);"
_BOUND = "for all : c use entity work.ea{};"
_BOUND_GE = "for all : ge use entity work.ea;"

#: Files next to the leaf, each with an instance whose component has another order.
_CASES = {
    "in the architecture": {"t.vhd": _top(_BY_POSITION.format("ea"), _component())},
    "the order of the entity": {
        "t.vhd": _top("u : ea port map (cb, a, q);", _component("ck, d : in bit; q : out bit"))
    },
    "a name that a library has, too": {
        "t.vhd": _top(_BY_POSITION.format("ge"), _component(name="ge") + _BOUND_GE),
    },
    "partly by name": {
        "t.vhd": _top("u : ea port map (a, q => q, ck => cb);", _component()),
    },
    "case": {"t.vhd": _top(_BY_POSITION.format("EA"), _component("D, Ck : in bit; Q : out bit"))},
    "specification": {
        "t.vhd": _top(_BY_POSITION.format("c"), _component(name="c") + _BOUND.format("")),
    },
    "specification with a port map": {
        "t.vhd": _top(
            _BY_POSITION.format("c"),
            _component("x, y : in std_logic; z : out std_logic", "c")
            + _BOUND.format(" port map (ck => y, d => x, q => z)"),
        ),
    },
    "port map by position": {
        "t.vhd": _top(
            _BY_POSITION.format("c"),
            _component("x, y : in std_logic; z : out std_logic", "c")
            + _BOUND.format(" port map (y, x, z)"),
        ),
    },
    "configuration": {
        "t.vhd": _top(_BY_POSITION.format("c"), _component(name="c")),
        "c.vhd": "configuration cf of top is for rtl for u : c use entity work.ea; end for;"
        " end for; end;\n",
    },
    "package, selected name": {
        "p.vhd": _package("pk", _component()),
        "t.vhd": _top(_BY_POSITION.format("work.pk.ea")),
    },
    "package, use of the architecture": {
        "p.vhd": _package("pk", _component()),
        "t.vhd": _top(_BY_POSITION.format("ea"), between="use work.pk.all;\n"),
    },
    "package, use of the entity": {
        "z.vhd": _package("pk", _component()),
        "t.vhd": _top(_BY_POSITION.format("component ea"), context="use work.pk.ea;\n"),
    },
    "package, use in the architecture": {
        "p.vhd": _package("pk", _component()),
        "t.vhd": _top(_BY_POSITION.format("ea"), "use work.pk.all;"),
    },
    "two packages": {
        "p.vhd": _package("p1", _component("ck, d : in bit; q : out bit"))
        + _package("p2", _component()),
        "t.vhd": _top(_BY_POSITION.format("work.p2.ea")),
    },
    "the architecture before the package": {
        "p.vhd": _package("pk", _component("ck, d : in bit; q : out bit")),
        "t.vhd": _top(_BY_POSITION.format("ea"), _component(), between="use work.pk.all;\n"),
    },
    "the block before the architecture": {
        "t.vhd": _top(
            f"b : block is {_component()} begin {_BY_POSITION.format('ea')} end block;",
            _component("ck, d : in bit; q : out bit"),
        ),
    },
    "another block": {
        "t.vhd": _top(
            f"b : block is {_component('ck, d : in bit; q : out bit')} begin end block; "
            + _BY_POSITION.format("ea"),
            _component(),
        ),
    },
}


@pytest.mark.parametrize("leaf", ["e.vhd", "e.sv"])
@pytest.mark.parametrize("case", _CASES)
def test_position_goes_by_the_component(tmp_path: Path, case: str, leaf: str) -> None:
    leaves = {leaf: _SV if leaf == "e.sv" else _LEAF}
    found = _build(tmp_path, {**leaves, **_CASES[case]})
    plain = _build(tmp_path, {**leaves, "t.vhd": _top(_BY_NAME)})

    def rows(payload: Any) -> list[tuple[str, ...]]:
        keys = ("signal_name", "driver_domain", "reader_domain")
        return [tuple(row[k] for k in keys) for row in payload["cdc_suspects"]]

    assert rows(found) == rows(plain)
    assert len(rows(found)) == 1


def _ports(root: Path) -> dict[str, str]:
    """Port -> what the instance ``u`` connects to it."""
    graph = SqliteStore(default_db_path(root)).load()[0]
    return {
        graph.nodes[port]["name"]: d["attrs"]["expr_text"]
        for inst, port, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONNECTS and graph.nodes[inst]["name"] == "u"
    }


def test_a_component_that_is_not_found_keeps_the_order_of_the_entity(tmp_path: Path) -> None:
    (tmp_path / "e.vhd").write_text(_LEAF)
    (tmp_path / "t.vhd").write_text(_top(_BY_POSITION.format("work.vendor.ea")))
    run_build(tmp_path)
    assert _ports(tmp_path) == {"ck": "a", "d": "cb", "q": "q"}


def test_a_port_that_the_entity_has_not_keeps_its_place(tmp_path: Path) -> None:
    (tmp_path / "e.vhd").write_text(_LEAF)
    text = _top("u : ea port map (cb, a, q);", _component("x, y : in bit; z : out bit"))
    (tmp_path / "t.vhd").write_text(text)
    run_build(tmp_path)
    assert _ports(tmp_path) == {"ck": "cb", "d": "a", "q": "q"}


def test_a_use_clause_inside_a_unit_is_not_for_the_next_one(tmp_path: Path) -> None:
    text = _top("", "use work.pk.all;") + _LEAF
    (tmp_path / "t.vhd").write_text(text)
    run_build(tmp_path)
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    users = [
        graph.nodes[unit]["qualified_name"]
        for unit, package, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.USES_PACKAGE and graph.nodes[package]["name"] == "pk"
    ]
    assert users == ["rtl"]


def test_fixture(tmp_path: Path) -> None:
    root = tmp_path / "design"
    shutil.copytree(_FIXTURE, root)
    payload = _build(tmp_path, {p.name: p.read_text() for p in _FIXTURE.iterdir()})
    found = [(row["driver_domain"], row["reader_domain"]) for row in payload["cdc_suspects"]]
    assert found and set(found) == {("ca", "ck")}
    run_build(root)
    graph = SqliteStore(default_db_path(root)).load()[0]
    clocks = {
        graph.nodes[inst]["name"]: d["attrs"]["expr_text"]
        for inst, port, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONNECTS and graph.nodes[port]["name"] == "ck"
    }
    assert clocks == dict.fromkeys("uvwxy", "cb")
