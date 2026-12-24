"""Nets of one name in several generate blocks (#476), together with the bits of
clocks (#661) and of data (#632), the declarations of each `` `ifdef `` branch
(#575) and the tasks of a package in another file (#576).

Each test needs both: the block a net is in, and one of the others. NetworkX ==
stored == SQL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LEAF = """module leaf(input logic c, x, output logic y);
  always_ff @(posedge c) y <= x;
endmodule
"""
_HEAD = "module top(input logic ca, cb, d);\n"


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _build(
    root: Path, text: str, sdc: str = "", defines: dict[str, str | None] | None = None, **more: str
) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(parents=True, exist_ok=True)
    for name, held in {"top": text, **more}.items():
        (root / f"{name}.sv").write_text(held)
    if sdc:
        (root / "c.sdc").write_text(sdc)
    report = run_build(root, options=BuildOptions(defines=defines or {}))
    assert report.parse_error_count == 0
    return _payload(root), report.warnings


def _rows(root: Path, payload: dict[str, Any], key: str = "cdc_suspects") -> set[tuple[int, int]]:
    """``(line of the launching flop, line of the reading one)``."""
    nodes = SqliteStore(default_db_path(root)).load()[0].nodes
    return {
        (nodes[row["driver_id"]]["line_span"][0], nodes[row["reader_id"]]["line_span"][0])
        for row in payload.get(key, ())
    }


def _line(text: str, part: str) -> int:
    found = [n for n, line in enumerate(text.splitlines(), 1) if part in line]
    assert len(found) == 1, part
    return found[0]


# -- the bits of vectors of one name ----------------------------------------- #

_VECTORS = (
    _HEAD
    + """  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d; // outer 0
  always_ff @(posedge cb) v[1] <= d; // outer 1
  logic r0; always_ff @(posedge cb) r0 <= v[1]; // read outer 1
  if (1) begin : g1
    logic [1:0] v;
    always_ff @(posedge cb) v[0] <= d; // g1 0
    always_ff @(posedge ca) v[1] <= d; // g1 1
    logic r1; always_ff @(posedge cb) r1 <= v[0]; // read g1 0
    logic r2; always_ff @(posedge cb) r2 <= v[1]; // read g1 1
  end
  if (1) begin : g2
    logic [1:0] v;
    always_ff @(posedge ca) v[0] <= d; // g2 0
    always_ff @(posedge ca) v[1] <= d; // g2 1
    logic r3; always_ff @(posedge cb) r3 <= v[0]; // read g2 0
  end
endmodule
"""
)


def test_the_bits_of_each_block_s_vector_are_its_own(tmp_path: Path) -> None:
    payload, _w = _build(tmp_path, _VECTORS)
    parts = ("g1 1", "g2 0", "read g1 1", "read g2 0")
    at = {part: _line(_VECTORS, f"// {part}") for part in parts}
    assert _rows(tmp_path, payload) == {
        (at["g1 1"], at["read g1 1"]),
        (at["g2 0"], at["read g2 0"]),
    }


def test_a_process_that_reads_two_vectors_of_one_name_reads_the_parts_of_both(
    tmp_path: Path,
) -> None:
    """The function reads the outer ``v[0]``, the flop the inner ``v[1]``: neither
    part may stand for the other net alone."""
    text = (
        _HEAD
        + """  logic [1:0] v;
  always_ff @(posedge ca) v[0] <= d; // outer 0
  always_ff @(posedge cb) v[1] <= d;
  function automatic logic f(input logic x); return x ^ v[0]; endfunction
  if (1) begin : gg
    logic [1:0] v;
    always_ff @(posedge cb) v[0] <= d;
    always_ff @(posedge ca) v[1] <= d; // inner 1
    logic s; always_ff @(posedge cb) s <= f(1'b0) ^ v[1]; // read
  end
endmodule
"""
    )
    payload, _w = _build(tmp_path, text)
    read = _line(text, "// read")
    assert _rows(tmp_path, payload) == {
        (_line(text, "// outer 0"), read),
        (_line(text, "// inner 1"), read),
    }


# -- the bits of a clock vector in a block ------------------------------------ #

_CLOCK_BITS = (
    _HEAD
    + """  wire [1:0] ck; assign ck = {ca, ca};
  logic o_q, o_s;
  always_ff @(posedge ck[0]) o_q <= d;
  always_ff @(posedge ck[1]) o_s <= o_q; // one clock
  if (1) begin : gg
    wire [1:0] ck; assign ck = {cb, ca};
    logic a_q, s;
    always_ff @(posedge ck[0]) a_q <= d; // launch
    always_ff @(posedge ck[1]) s <= a_q; // read
  end
endmodule
"""
)


def test_the_bits_of_each_block_s_clock_vector_are_its_own(tmp_path: Path) -> None:
    payload, _w = _build(tmp_path, _CLOCK_BITS)
    assert _rows(tmp_path, payload) == {
        (_line(_CLOCK_BITS, "// launch"), _line(_CLOCK_BITS, "// read"))
    }


def test_an_sdc_clock_names_a_bit_with_its_block(tmp_path: Path) -> None:
    clocks = (
        "create_clock -name x0 -period 5 [get_nets {%sck[0]}]\n"
        "create_clock -name x1 -period 7 [get_nets {%sck[1]}]\n"
        "set_false_path -from [get_clocks x0] -to [get_clocks x1]\n"
    )
    payload, warnings = _build(tmp_path / "in", _CLOCK_BITS, clocks % ("gg.", "gg."))
    assert [row.get("declared_async") for row in payload["cdc_suspects"]] == [True]
    assert not [w for w in warnings if "matches no" in w]
    # The net outside is another one: nothing is said of the block's.
    payload, _w = _build(tmp_path / "out", _CLOCK_BITS, clocks % ("", ""))
    assert [row.get("declared_async") for row in payload["cdc_suspects"]] == [None]


def test_a_bare_bit_of_a_block_s_clock_names_nothing_and_says_so(tmp_path: Path) -> None:
    text = _CLOCK_BITS.replace("  wire [1:0] ck; assign ck = {ca, ca};\n", "", 1)
    text = text.replace("ck[0]) o_q", "ca) o_q").replace("ck[1]) o_s", "ca) o_s")
    sdc = "create_clock -name x0 -period 5 [get_nets {ck[0]}]\n"
    _payload_, warnings = _build(tmp_path, text, sdc)
    assert [w for w in warnings if "'ck[0]'" in w and "write {gg.ck[0]}" in w]


# -- functions and tasks -------------------------------------------------------- #


@pytest.mark.parametrize("arm", ["ifdef", "ifndef"])
def test_a_function_of_either_branch_reads_the_nets_of_its_own_block(
    tmp_path: Path, arm: str
) -> None:
    """Only one declaration reads ``a_q``, and it means that of ``gg``, not that of
    the block that calls it."""
    text = (
        _HEAD
        + f"""  if (1) begin : gg
    logic a_q; always_ff @(posedge ca) a_q <= d; // launch
`{arm} FAST
    function automatic logic f(input logic x); return x ^ a_q; endfunction
`else
    function automatic logic f(input logic x); return x; endfunction
`endif
    if (1) begin : in
      logic a_q; always_ff @(posedge cb) a_q <= d;
      logic s; always_ff @(posedge cb) s <= f(1'b0) ^ a_q; // read
    end
  end
endmodule
"""
    )
    crossing = {(_line(text, "// launch"), _line(text, "// read"))}
    payload, _w = _build(tmp_path / "none", text)
    assert _rows(tmp_path / "none", payload) == crossing
    for name, defines in (("fast", {"FAST": None}), ("other", {"OTHER": None})):
        payload, _w = _build(tmp_path / name, text, defines=defines)
        has = (name == "fast") == (arm == "ifdef")
        assert _rows(tmp_path / name, payload) == (crossing if has else set())


def test_a_package_task_writes_the_net_of_the_block_that_calls_it(tmp_path: Path) -> None:
    text = """module top(input logic ca, cb, d);
  import p::*;
  logic a_q; always_ff @(posedge cb) a_q <= d;
  logic o; always_ff @(posedge cb) o <= a_q;
  if (1) begin : gg
    logic a_q; always_ff @(posedge ca) put(d, a_q); // launch
    logic s; always_ff @(posedge cb) s <= a_q; // read
  end
endmodule
"""
    package = """package p;
  task automatic put(input logic x, output logic y); y = x; endtask
endpackage
"""
    payload, _w = _build(tmp_path, text, pkg=package)
    assert _rows(tmp_path, payload) == {(_line(text, "// launch"), _line(text, "// read"))}


# -- a declaration of an `ifdef branch ------------------------------------------- #


def _branch(user: str, inner: str = "wire ck; assign ck = cb;", more: str = "") -> str:
    return (
        _LEAF
        + _HEAD
        + f"""  wire ck; assign ck = ca;
  logic a_q, s; always_ff @(posedge ck) a_q <= d; // launch
  if (1) begin : gg
`ifdef M
    {inner}
    {user}
{more}`endif
  end
endmodule
"""
    )


_INST = "leaf u(.c(ck), .x(a_q), .y(s));"


@pytest.mark.parametrize(
    "text",
    [
        _branch(_INST),
        _branch(f"\n`ifdef K\n{_INST}\n`endif\n"),
        _branch(_INST, more="`else\nwire ck; assign ck = ca;\n"),
        _branch("", "wire ck; assign ck = ca;", f"`else\nwire ck; assign ck = cb;\n{_INST}\n"),
    ],
    ids=["same", "nested", "other_arm", "else"],
)
def test_a_clock_of_the_same_branch_as_its_instance_is_the_one_meant(
    tmp_path: Path, text: str
) -> None:
    """No compile has the instance without the declaration. With the net outside as
    well the port joined both clocks, and the crossing was not listed."""
    payload, _w = _build(tmp_path, text)
    leaf = _line(text, "always_ff @(posedge c) y")
    assert _rows(tmp_path, payload) == {(_line(text, "// launch"), leaf)}


def test_a_flop_of_the_same_branch_as_its_clock_is_not_ambiguous(tmp_path: Path) -> None:
    text = _branch("always_ff @(posedge ck) s <= a_q; // read")
    payload, _w = _build(tmp_path, text)
    assert "ambiguous_processes" not in payload
    assert _rows(tmp_path, payload) == {(_line(text, "// launch"), _line(text, "// read"))}


def test_a_declaration_of_the_other_branch_is_not_meant(tmp_path: Path) -> None:
    text = _branch("", more=f"`else\n{_INST}\n")
    payload, _w = _build(tmp_path, text)
    assert payload["cdc_analysis"] == "complete"
    assert payload.get("cdc_suspect_count", 0) == 0
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    inst = next(n for n, a in graph.nodes(data=True) if a["name"] == "u")
    nets = [dst for _s, dst in graph.out_edges(inst) if graph.nodes[dst]["name"] == "ck"]
    assert [graph.nodes[n]["line_span"][0] for n in nets] == [_line(text, "assign ck = ca")]


def test_a_flop_outside_the_branch_may_mean_either(tmp_path: Path) -> None:
    text = _branch("", more="").replace(
        "  end\nendmodule", "    always_ff @(posedge ck) s <= a_q; // read\n  end\nendmodule"
    )
    payload, _w = _build(tmp_path, text)
    assert payload["cdc_analysis"] == "partial"
    assert payload["ambiguous_process_count"] == 1


def _outside(user: str, inner: str) -> str:
    """*user* stands in the block, outside the branch that declares *inner*."""
    return _branch("", inner).replace("`endif\n  end\n", f"`endif\n    {user}\n  end\n")


def _marks(payload: dict[str, Any]) -> set[tuple[str | None, float]]:
    return {(row.get("only_with"), row["confidence"]) for row in payload.get("cdc_suspects", ())}


@pytest.mark.parametrize(
    ("inner", "marks"),
    [
        ("wire ck; assign ck = cb;", {("M", 0.6)}),
        ("`ifdef K\nwire ck; assign ck = cb;\n`endif\n", {("K, M", 0.6)}),
        ("`else\nwire ck; assign ck = cb;\n", {(None, 1.0)}),
    ],
    ids=["with", "nested", "without"],
)
def test_an_instance_outside_the_branch_has_the_clock_of_each_compile(
    tmp_path: Path, inner: str, marks: set[tuple[str | None, float]]
) -> None:
    """Its ``ck`` is the inner net in some compiles, the outer one in the others.
    With both on the port the clocks were one, and the crossing was not listed."""
    text = _outside(_INST, inner)
    payload, _w = _build(tmp_path, text)
    leaf = _line(text, "always_ff @(posedge c) y")
    assert _rows(tmp_path, payload) == {(_line(text, "// launch"), leaf)}
    assert _marks(payload) == marks
    assert payload["cdc_analysis"] == "complete"


@pytest.mark.parametrize("actual", ["a_q", "^a_q", "a_q & d"])
def test_a_signal_outside_the_branch_is_the_net_of_each_compile(
    tmp_path: Path, actual: str
) -> None:
    """Also in an expression: it does not go because one meaning of a name does."""
    text = _outside(
        f"leaf u(.c(cb), .x({actual}), .y(s));",
        "logic a_q; always_ff @(posedge ca) a_q <= d; // inner",
    )
    payload, _w = _build(tmp_path, text)
    leaf = _line(text, "always_ff @(posedge c) y")
    assert _rows(tmp_path, payload) == {
        (_line(text, "// launch"), leaf),
        (_line(text, "// inner"), leaf),
    }
    assert ("M", 0.6) in _marks(payload)


# -- all of it, and `update` ------------------------------------------------------ #


def _fixture(fixtures_dir: Path, root: Path) -> str:
    root.mkdir()
    for held in sorted((fixtures_dir / "generate_blocks_joined").iterdir()):
        (root / held.name).write_text(held.read_text())
    return (root / "top.sv").read_text()


def test_the_fixture(fixtures_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "r"
    text = _fixture(fixtures_dir, root)
    run_build(root)
    payload = _payload(root)
    launch = _line(text, "put(d, a_q)")
    assert _rows(root, payload) == {
        (launch, _line(text, "a_q <= f(1'b0)")),
        (_line(text, "posedge ck[0]) a_q <= d"), _line(text, "always_ff @(posedge c) y")),
    }
    assert _rows(root, payload, "cdc_suppressed") == {
        (_line(text, "posedge ck[0]) v[1] <= d"), _line(text, "o2 <= v[1]"))
    }


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("ck[0]) put(d, a_q);", "ck[1]) put(d, a_q);"),
        ("`ifdef SLOW\n", "`ifdef SLOW\n`endif\n`ifdef FAST\n"),
        ("return x ^ a_q;", "return x ^ b_q;"),
        ("logic [1:0] v;\n    wire", "logic [1:0] vv;\n    wire"),
        ("y = x;", "y = 1'b0;"),
    ],
    ids=["clock_bits", "branch", "function", "vector", "package"],
)
def test_update_equals_build(fixtures_dir: Path, tmp_path: Path, old: str, new: str) -> None:
    root, fresh = tmp_path / "r", tmp_path / "f"
    _fixture(fixtures_dir, root)
    _fixture(fixtures_dir, fresh)
    run_build(root)
    before = _payload(root)
    for at in (root, fresh):
        changed = 0
        for name in ("top.sv", "pkg.sv"):
            text = (at / name).read_text()
            changed += text.count(old)
            (at / name).write_text(text.replace(old, new))
        assert changed == 1
    run_update(root)
    run_build(fresh)
    after = _payload(root)
    assert after == _payload(fresh)
    assert (after == before) == (old == "y = x;")
