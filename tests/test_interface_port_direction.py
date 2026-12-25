"""A port of an interface has no direction, also behind a port that has one (#542).

``bus_if.m b`` behind an ``output`` was stored as an output, so ``lint`` reported it as one
that nothing drives.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hdl_kgraph.graph.lint import undriven_signals
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore

_BUS = "interface bus_if; logic v; modport m(output v); endinterface\n"
_TYPE = "typedef logic [7:0] byte_t;\n"


def _ports(root: Path, files: dict[str, str]) -> tuple[dict[str, str | None], list[str]]:
    """The direction of each port of ``c``, and the ports that ``lint`` says nothing drives."""
    for name, text in files.items():
        (root / name).write_text(text)
    assert run_build(root).parse_error_count == 0
    graph, _files, _meta = SqliteStore(default_db_path(root)).load()
    ways = {
        data["name"]: data["attrs"].get("direction")
        for _id, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.PORT and data["qualified_name"].startswith("c.")
    }
    found = undriven_signals(graph)
    return ways, sorted(f.name for f in found if f.message.startswith("output port"))


def _unit(ports: str) -> str:
    return f"module c({ports});\n assign q = cb;\nendmodule\n"


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize(
    ("before", "way"), [("output logic q", "output"), ("output logic q, input logic i", "input")]
)
@pytest.mark.parametrize("bus", ["bus_if.m b", "bus_if b", "bus_if.m b, n", "bus_if b, n"])
def test_a_bus_behind_another_port(
    tmp_path: Path, before: str, way: str, bus: str, split: bool
) -> None:
    unit = _unit(f"input logic cb, {before}, {bus}")
    files = {"a.sv": unit, "z.sv": _BUS} if split else {"t.sv": _BUS + unit}
    ways, undriven = _ports(tmp_path, files)
    assert {name: held for name, held in ways.items() if name in "bn"} == dict.fromkeys(
        "bn" if ", n" in bus else "b"
    )
    assert ways["q"] == "output" and undriven == []


@pytest.mark.parametrize(
    "ports",
    [
        "input logic cb, output byte_t q, b",
        "input logic cb, output logic q, byte_t b",
        "input logic cb, output logic q, logic b",
        "input logic cb, output logic q, byte_t a, b",
    ],
)
def test_a_typedef_keeps_the_direction(tmp_path: Path, ports: str) -> None:
    ways, undriven = _ports(tmp_path, {"t.sv": _BUS + _TYPE + _unit(ports)})
    assert ways["b"] == "output" and "c.b" in undriven


def test_a_port_behind_a_bus_of_a_skipped_branch(tmp_path: Path) -> None:
    ports = "input logic cb, output logic q,\n`ifdef S\n bus_if.m b,\n`endif\n r"
    ways, undriven = _ports(tmp_path, {"t.sv": _BUS + _unit(ports)})
    assert ways == {"cb": "input", "q": "output", "b": None, "r": "output"}
    assert undriven == ["c.r"]


def test_a_type_that_is_not_in_the_build_keeps_the_direction(tmp_path: Path) -> None:
    ways, _undriven = _ports(tmp_path, {"t.sv": _unit("input logic cb, output logic q, x_t b")})
    assert ways["b"] == "output"
