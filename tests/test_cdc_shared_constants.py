"""A bit of a register that a constant of a package or of `$unit` selects (#587).

`s <= q[K]` with an imported `K` used to read as a multiplexer, since `K` was taken for a
net that nothing declares, and `q[pk::K]` as a read of all of `q`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, reset_summary_sql

_ONE, _MANY, _LOGIC = "n_flop", "multi_bit_n_flop", "logic_in_chain"


def _graph(root: Path) -> Any:
    assert run_build(root).parse_error_count == 0
    return SqliteStore(default_db_path(root)).load()[0]


def _entries(root: Path) -> list[dict[str, Any]]:
    """The crossings of the design in *root*. Both builders agree with the stored
    summary."""
    graph = _graph(root)
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
        assert reset_summary_sql(conn) == summary.reset_summary(graph)
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    entries: list[dict[str, Any]] = payload["cdc_suspects"]
    return entries


def _kinds(entries: list[dict[str, Any]]) -> set[str]:
    return {(e["synchronizer"] or {"kind": e["why"]})["kind"] for e in entries}


def _package(items: str, name: str = "pk") -> str:
    return f"package {name}; {items} endpackage\n"


_K = _package("parameter int K = 2;")
_IMPORT = "import pk::*;"
_TWO = "s <= q[{}]; r <= s; end always_ff @(posedge cb) begin s2 <= q[{}]; r2 <= s2;"


def _top(
    index: str, imports: str = _IMPORT, body: str = "s <= q[{}]; r <= s;", rest: str = ""
) -> str:
    return (
        "module top (input logic ca, cb, input logic [7:0] d, input logic [2:0] i,"
        " output logic r, r2);\n"
        f"  {imports}\n  logic [7:0] q; logic s, s2;\n  always_ff @(posedge ca) q <= d;\n"
        f"  always_ff @(posedge cb) begin {body.format(*index.split('|'))} end\n"
        f"{rest}\nendmodule\n"
    )


@pytest.mark.parametrize(
    ("top", "kind"),
    [
        ("by_import", _ONE),
        ("by_scope", _ONE),
        ("by_unit", _ONE),
        ("by_export", _ONE),
        ("two_places", _ONE),
        ("by_net", _LOGIC),
    ],
)
def test_the_fixture(tmp_path: Path, fixtures_dir: Path, top: str, kind: str) -> None:
    for name in ("again.sv", "pk.sv", "top.sv"):
        text = (fixtures_dir / "cdc_shared_constants" / name).read_text()
        (tmp_path / name).write_text(text)
    entries = [e for e in _entries(tmp_path) if f".{top}." in f".{e['driver_id'].split(':')[-1]}"]
    assert _kinds(entries) == {kind}


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        # What the name may be.
        (_K + _top("K"), _ONE),
        (_package("localparam int K = 2;") + _top("K"), _ONE),
        (_package("typedef enum {A, K} e_t;") + _top("K"), _ONE),
        (_K + _top("K - 1"), _ONE),
        (_K + _top("K", "import pk::K;"), _ONE),
        (_K + _top("K", "").replace("module top", "module top import pk::*;"), _ONE),
        (_K + _IMPORT + "\n" + _top("K", ""), _ONE),
        ("localparam int K = 2;\n" + _top("K", ""), _ONE),
        ("typedef enum {A, K} e_t;\n" + _top("K", ""), _ONE),
        ("localparam int K = 2;\n" + _top("$unit::K", ""), _ONE),
        (_K + _top("pk::K", ""), _ONE),
        (_top("K", "typedef enum {A, K} e_t;"), _ONE),
        # A value that another package has.
        (_package("parameter int M = 2;", "pj") + _package("import pj::*; parameter int K = M;")
         + _top("K"), _ONE),
        (_K + _package("import pk::*; export pk::*; parameter int M = K;", "pj")
         + _top("K", "import pj::*;"), _ONE),
        (_K + _top("P", "import pk::*; localparam int P = K;"), _ONE),
        (_K + _top("P", "").replace("module top", "module top #(parameter int P = pk::K)"), _ONE),
        # No constant, or none that is known to be one.
        (_K + _top("i"), _LOGIC),
        (_package("parameter int i = 2;") + _top("i"), _LOGIC),
        (_K + _top("K", "import pk::*; logic [2:0] K; assign K = i;"), _LOGIC),
        (_package("int K;") + _top("K"), _LOGIC),
        (_K + _package("parameter int K = 3;", "pj") + _top("K", "import pk::*; import pj::*;"),
         _LOGIC),
        (_top("K"), _LOGIC),
        ("localparam int K = 2;\n" + _top("K", "import gone::*;"), _LOGIC),
        (_K + _top("K", ""), _LOGIC),
        # The operands of the sum may have two bits: it wraps.
        (_package("typedef enum logic [1:0] {A, B, C, D} e_t;") + _top("C + D"), _MANY),
    ],
    ids=["parameter", "localparam", "enum", "expression", "one_name", "header", "file_import",
         "unit", "unit_enum", "unit_scope", "scope", "own_enum",
         "of_other_package", "exported", "own_localparam", "own_parameter",
         "net", "net_like_named", "net_hides", "package_variable", "two_packages",
         "no_package", "no_package_unit", "not_imported", "wraps"],
)  # fmt: skip
def test_what_an_index_may_be(tmp_path: Path, text: str, kind: str) -> None:
    (tmp_path / "t.sv").write_text(text)
    assert _kinds(_entries(tmp_path)) == {kind}


@pytest.mark.parametrize(
    ("package", "indices", "kind"),
    [
        ("parameter int K = 2;", "0|K", _MANY),
        ("parameter int K = 0;", "0|K", _ONE),
        ("parameter int K = 2;", "K|pk::K", _ONE),
        ("typedef enum logic [2:0] {A, B = 3'd4, C} e_t;", "5|C", _ONE),
        ("typedef enum logic [2:0] {A, B = 3'd4, C} e_t;", "4|C", _MANY),
        ("typedef enum {A, B, C} e_t;", "2|C", _ONE),
        ("typedef enum {A[2], C} e_t;", "1|C", _MANY),
        ("\n`ifdef X\nparameter int K = 0;\n`else\nparameter int K = 1;\n`endif\n", "1|K", _MANY),
    ],
    ids=["two", "zero", "scoped", "enum_same", "enum_next", "enum_count", "enum_range", "ifdef"],
)
def test_the_same_bit_in_two_places(tmp_path: Path, package: str, indices: str, kind: str) -> None:
    (tmp_path / "t.sv").write_text(_package(package) + _top(indices, body=_TWO))
    assert _kinds(_entries(tmp_path)) == {kind}


_SYNC = (
    "module sync1 (input logic c, d, output logic o); logic s;"
    " always_ff @(posedge c) begin s <= d; o <= s; end endmodule\n"
)
#: Takes one bit of a port as wide as a package says.
_WIDE = (
    "module wide (input logic cb, input logic [pk::W-1:0] q, output logic r);"
    " logic s; always_ff @(posedge cb) begin s <= q[pk::K]; r <= s; end endmodule\n"
)
_PART = (
    "module part #(parameter int P = 1) (input logic cb, input logic [7:0] q, output logic r);"
    " logic s; always_ff @(posedge cb) begin s <= q[P]; r <= s; end endmodule\n"
)


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        ("sync1 u (cb, q[K], r2);", _ONE),
        ("sync1 u (cb, q[pk::K], r2);", _ONE),
        ("sync1 u (cb, q[K], r2); sync1 v (cb, q[3], r);", _MANY),
        ("sync1 u (cb, q[pk::K], r2); sync1 v (cb, q[2], r);", _ONE),
        ("sync1 u (cb, q[pk::K], r2); sync1 v (cb, q[3], r);", _MANY),
        ("wide u (cb, q, r2); wide v (cb, q, r);", _ONE),
        ("for (genvar g = 0; g < ONE; g++) begin : b sync1 u (cb, q[g], r2); end", _ONE),
        ("for (genvar g = 0; g < K; g++) begin : b sync1 u (cb, q[g], r2); end", _MANY),
        ("part #(.P(pk::K)) u (cb, q, r2);", _ONE),
        ("part #(.P(pk::K)) u (cb, q, r2); part #(.P(pk::ONE)) v (cb, q, r);", _MANY),
    ],
    ids=[
        "port",
        "port_scope",
        "port_two",
        "scope_same",
        "scope_two",
        "scope_width",
        "loop_one",
        "loop",
        "override",
        "override_two",
    ],
)
def test_through_an_instance(tmp_path: Path, body: str, kind: str) -> None:
    package = _package("parameter int K = 2; parameter int ONE = 1; parameter int W = 8;")
    text = _top("0", body="s2 <= 1'b0;", rest=body)
    (tmp_path / "t.sv").write_text(package + _SYNC + _WIDE + _PART + text)
    assert _kinds(_entries(tmp_path)) == {kind}


@pytest.mark.parametrize("value", ["pk::K", "$unit::B", "B + 0"])
def test_a_constant_of_the_file_with_the_value_of_another(tmp_path: Path, value: str) -> None:
    text = f"{_K}localparam int B = 2;\nlocalparam int U = {value};\n"
    (tmp_path / "t.sv").write_text(text + _top("2|U", "", body=_TWO))
    assert _kinds(_entries(tmp_path)) == {_ONE}
    (tmp_path / "t.sv").write_text(text + _top("1|U", "", body=_TWO))
    assert _kinds(_entries(tmp_path)) == {_MANY}


def test_a_constant_leaves_no_net(tmp_path: Path) -> None:
    (tmp_path / "t.sv").write_text(_K + _top("K"))
    graph = _graph(tmp_path)
    nets = [d["name"] for _n, d in graph.nodes(data=True) if d["kind"] is NodeKind.SIGNAL]
    assert sorted(nets) == ["q", "s", "s2"]


def test_a_header_at_file_scope(tmp_path: Path) -> None:
    """`$unit` holds what the headers of the file declare, but nothing of other files."""
    (tmp_path / "k.svh").write_text("localparam int K = 2;\n")
    (tmp_path / "t.sv").write_text('`include "k.svh"\n' + _top("K", ""))
    assert _kinds(_entries(tmp_path)) == {_ONE}
    (tmp_path / "k.sv").write_text((tmp_path / "k.svh").read_text())
    (tmp_path / "t.sv").write_text(_top("K", ""))
    assert _kinds(_entries(tmp_path)) == {_LOGIC}
