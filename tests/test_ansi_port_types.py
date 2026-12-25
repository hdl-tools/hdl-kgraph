"""An ANSI port that continues the one before it has its type (#482).

``output reg [7:0] y, q`` declares two 8-bit registers: a port with neither
direction nor type takes both from the previous one (LRM §23.2.2.3). Pass 1
kept the direction only, so ``q`` had no width and an 8-bit crossing through a
plain 2-flop passed as ``n_flop/2``.

The list with every type spelled out and the non-ANSI list are the controls.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import (
    PORT_DECLS_META,
    PORT_DECLS_READING,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "ansi_ports"


def _graph(root: Path) -> Any:
    """Build *root* and check both summary builders agree on it."""
    run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    with store._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)
    return graph


def _ports(text: str) -> dict[str, dict[str, tuple[object, ...]]]:
    """Per module: ``name -> (direction, type_text, unpacked_dims)``, in order."""
    ir = SystemVerilogParser().parse(Path("t.sv"), text)
    assert ir.parse_error_count == 0
    out: dict[str, dict[str, tuple[object, ...]]] = {}
    for node in ir.nodes:
        if node.kind is NodeKind.PORT:
            ports = out.setdefault(node.qualified_name.split(".")[0], {})
            assert node.attrs["index"] == len(ports)
            attrs = ("direction", "type_text", "unpacked_dims")
            ports[node.name] = tuple(node.attrs.get(a) for a in attrs)
    return out


# -- the parser ------------------------------------------------------------------

_PAIR = "output struct packed {logic x; logic y;}"

_FORMS: dict[str, dict[str, tuple[object, ...]]] = {
    "continued": {
        "clk": ("input", "input", None),
        "rst": ("input", "input", None),
        "a": ("input", "input [7:0]", None),
        "b": ("input", "input [7:0]", None),
        "c": ("input", "input signed [3:0]", None),
        "d": ("input", "input signed [3:0]", None),
        "e": ("input", "input wire [W-1:0]", None),
        "f": ("input", "input wire [W-1:0]", None),
        "g": ("input", "input var logic [1:0]", None),
        "h": ("input", "input var logic [1:0]", None),
        "i": ("output", "output reg signed [7:0]", None),
        "j": ("output", "output reg signed [7:0]", None),
        "k": ("output", "output reg signed [7:0]", None),
        "l": ("output", "output byte", None),
        "m": ("output", "output byte", None),
        "n": ("output", "output types::nibble_t", None),
        "o": ("output", "output types::nibble_t", None),
        "p": ("output", _PAIR, None),
        "q": ("output", _PAIR, None),
    },
    # A direction or a type of its own: nothing of the range before is kept.
    "afresh": {
        "a": ("input", "input [7:0]", None),
        "b": ("input", "input", None),
        "c": ("input", "input", None),
        "d": ("output", "output reg [7:0]", None),
        "e": ("output", "[3:0]", None),
        "f": ("output", "[3:0]", None),
        "g": ("input", "input logic [7:0]", None),
        "h": ("input", "logic", None),
        "i": ("input", "logic", None),
        "j": ("input", "input wire [7:0]", None),
        "k": ("input", "wire", None),
        "l": ("input", "wire", None),
        "m": ("output", "output logic [7:0]", None),
        "n": ("output", "output", None),
        "o": ("output", "output", None),
    },
    # Unpacked dimensions belong to the name.
    "unpacked": {
        "a": ("output", "output reg", "[7:0]"),
        "b": ("output", "output reg", None),
        "c": ("input", "input logic [3:0]", "[0:1]"),
        "d": ("input", "input logic [3:0]", None),
        "e": ("input", "input logic [3:0]", "[0:2]"),
    },
    "interfaces": {
        "a": ("input", "input logic [7:0]", None),
        # A port of an interface has no direction (#542). For ``f`` and ``g`` the link
        # decides, as ``bus_if`` may be a typedef.
        "b": (None, "bus_if.slave", None),
        "c": (None, "bus_if.slave", None),
        "d": ("input", "input", None),
        "e": ("input", "input", None),
        "f": ("input", "bus_if", None),
        "g": ("input", "bus_if", None),
    },
    # The type of `.b(x)` is that of its expression, not of the port before.
    "expressions": {
        "a": ("input", "input logic [7:0]", None),
        "b": ("input", None, None),
        "c": ("input", None, None),
        "d": ("output", None, None),
        "e": ("output", None, None),
    },
    "directions": {
        "a": ("input", "input logic [7:0]", None),
        "b": ("output", "output", None),
        "c": ("output", "output", None),
        "d": ("inout", "inout [1:0]", None),
        "e": ("inout", "inout [1:0]", None),
    },
}


@pytest.mark.parametrize("module", _FORMS)
def test_each_port_has_the_type_the_lrm_gives_it(fixtures_dir: Path, module: str) -> None:
    ports = _ports((fixtures_dir / _DIR / "forms.sv").read_text())
    assert ports.keys() == _FORMS.keys()
    assert ports[module] == _FORMS[module]


def test_each_module_starts_without_a_type() -> None:
    """The first port of a list continues nothing, least of all another unit."""
    text = "module a(output reg [7:0] y, q);\nendmodule\nmodule b(.p(x), q);\nendmodule\n"
    assert _ports(text)["b"] == {"p": (None, None, None), "q": (None, None, None)}


# -- crossings --------------------------------------------------------------------

_BARE = "output reg [7:0] y, q);"

_LISTS = {
    "continued": (_BARE, _BARE),
    "spelled-out": (_BARE, "output reg [7:0] y, output reg [7:0] q);"),
    "logic": (_BARE, "output logic [7:0] y, q);"),
    "integer": (_BARE, "output byte y, q);"),
    "named-type": (_BARE, "output byte_t y, q);"),
    "parameter": (_BARE, "output reg [W-1:0] y, q);"),
}


def _cdc(root: Path) -> tuple[list[tuple[str, str]], str]:
    payload = summary.clock_summary(_graph(root))
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(root))])
    assert result.exit_code == 0, result.output
    suspects = payload["cdc_suspects"]
    return [(e["signal_name"], e["synchronizer"]["kind"]) for e in suspects], result.output


def _multibit(tmp_path: Path, fixtures_dir: Path, old: str, new: str) -> Path:
    root = tmp_path / "src"
    shutil.copytree(fixtures_dir / _DIR / "multibit", root)
    text = (root / "m.sv").read_text()
    assert text.count(old) == 1
    (root / "m.sv").write_text(text.replace(old, new))
    return root


@pytest.mark.parametrize("form", _LISTS)
def test_a_multi_bit_crossing_through_a_2_flop_is_unsynchronized(
    tmp_path: Path, fixtures_dir: Path, form: str
) -> None:
    suspects, printed = _cdc(_multibit(tmp_path, fixtures_dir, *_LISTS[form]))
    assert suspects == [("q", "multi_bit_n_flop")]
    assert "UNSYNCHRONIZED (multi_bit_n_flop)" in printed


@pytest.mark.parametrize("ports", ["output reg y, q);", "output reg [7:0] y, output reg q);"])
def test_a_one_bit_crossing_through_a_2_flop_stays_synchronized(
    tmp_path: Path, fixtures_dir: Path, ports: str
) -> None:
    suspects, printed = _cdc(_multibit(tmp_path, fixtures_dir, _BARE, ports))
    assert suspects == [("q", "n_flop")]
    assert "sync=n_flop/2@1.0" in printed


def test_a_register_bit_name_waives_the_crossing(tmp_path: Path, fixtures_dir: Path) -> None:
    """``q_reg_3_`` names a bit of a vector register only (#328), so all eight are the
    register (#692)."""
    root = _multibit(tmp_path, fixtures_dir, _BARE, _BARE)
    with (root / "c.sdc").open("a") as sdc:
        bits = " ".join(f"q_reg_{bit}_" for bit in range(8))
        sdc.write(f"set_false_path -from [get_cells {{{bits}}}]\n")
    payload = summary.clock_summary(_graph(root))
    assert payload["cdc_suspects"] == []
    assert payload.get("unmatched_names", []) == []


def test_an_instance_array_slices_the_actual_of_a_continued_port(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """Without a width, ``b`` read as one bit and ``z`` as shared by both
    elements (#369)."""
    root = tmp_path / "src"
    shutil.copytree(fixtures_dir / _DIR / "array", root)
    selects = {
        d["attrs"]["via_port"]: d["attrs"].get("select")
        for _u, _v, d in _graph(root).edges(data=True)
        if d["kind"] in (EdgeKind.READS, EdgeKind.DRIVES) and "via_port" in d["attrs"]
    }
    assert selects == {"a": "static", "b": "static", "y": "static"}


def test_port_map_lists_the_type(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _multibit(tmp_path, fixtures_dir, _BARE, _BARE)
    _graph(root)
    result = CliRunner().invoke(
        main, ["tools", "port-map", "m", "--db", str(default_db_path(root))]
    )
    assert result.exit_code == 0, result.output
    assert result.output.count("output reg [7:0]") == 2


# -- update of a database built before ------------------------------------------------


def _mark(db: Path, value: str) -> None:
    SqliteStore(db).set_meta(PORT_DECLS_META, value)


def test_update_of_an_older_database_rebuilds_once(tmp_path: Path) -> None:
    """A database built since #450 has the marker, but not this one's value."""
    (tmp_path / "a.sv").write_text("module a (q);\n  output q;\nendmodule\n")
    db = run_build(tmp_path).db_path
    assert run_update(tmp_path).up_to_date
    _mark(db, "merged")
    report = run_update(tmp_path)
    assert report.full_rebuild_reason == "database predates typed continued ANSI ports"
    assert SqliteStore(db).load_meta()[PORT_DECLS_META] == PORT_DECLS_READING
    assert run_update(tmp_path).up_to_date


def test_update_of_an_older_database_with_typed_ports_stays_incremental(tmp_path: Path) -> None:
    text = "module a (input logic clk, output logic q);\n  logic s;\nendmodule\n"
    (tmp_path / "a.sv").write_text(text)
    db = run_build(tmp_path).db_path
    _mark(db, "merged")
    assert run_update(tmp_path).up_to_date
    (tmp_path / "a.sv").write_text(text.replace("s;", "s2;"))
    report = run_update(tmp_path)
    assert report.full_rebuild_reason is None
    assert report.reparsed == {"a.sv": "changed"}
    assert SqliteStore(db).load_meta()[PORT_DECLS_META] == PORT_DECLS_READING
