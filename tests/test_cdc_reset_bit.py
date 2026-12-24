"""A bit of a register that resets flops of another clock crosses (#622).

`negedge r_q[0]` made the process look multi-clock, so it was skipped, and
`.rst_n(r_q[0])` was not linked to the port. The reference is always the one-bit
register `a_q` in the same place.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.base import net_term, reset_test_term
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LINE = (
    "  always_ff @(posedge cb or negedge r_q[0]) if (!r_q[0]) q <= 1'b0; else q <= d;\n"
    "  ff u_bus (.cb(cb), .rst_n(bus_q[1]), .d(d), .q(y));\n"
    "  ff_bus u_part (.cb(cb), .rst_n(bus_q), .d(d), .q(z));\n"
)
_NONE, _CHAIN, _BEFORE = "no_synchronizer", "logic_in_chain", "logic_before_sync"

#: `(reset, launch domains, capture domains, why)` of a reset crossing.
_RDC = [(("ca",), ("cb",), _NONE)]


def _payload(root: Path, bounded: bool = False) -> dict[str, Any]:
    """The clock summary, on which both builders and the database agree."""
    run_build(root, options=BuildOptions(bounded_link=bounded))
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _build(
    root: Path, fixtures_dir: Path, body: str | None, bounded: bool = False
) -> tuple[list[tuple[str, str, str, str]], list[tuple[Any, ...]], str]:
    """The crossings, the reset crossings, and how complete the analysis is."""
    root.mkdir(exist_ok=True)
    text = (fixtures_dir / "cdc_reset_bit" / "top.sv").read_text()
    assert text.count(_LINE) == 1
    (root / "top.sv").write_text(text if body is None else text.replace(_LINE, body + "\n"))
    payload = _payload(root, bounded)
    cdc = sorted(
        (
            e["signal_name"],
            e["driver_domain"],
            e["reader_domain"],
            e["synchronizer"]["kind"] if e["synchronizer"] else e["why"],
        )
        for e in payload["cdc_suspects"]
    )
    rdc = sorted(
        (tuple(e["launch_domains"]), tuple(e["reset_domains"]), e["why"])
        for e in payload.get("rdc_crossings", [])
    )
    return cdc, rdc, payload["cdc_analysis"]


@pytest.mark.parametrize("bounded", [False, True])
def test_the_fixture(tmp_path: Path, fixtures_dir: Path, bounded: bool) -> None:
    """In a process, on a port, and on a port whose bit is the reset."""
    cdc, rdc, analysis = _build(tmp_path, fixtures_dir, None, bounded)
    assert [row[0] for row in cdc] == ["r_q", "rst_n", "rst_n"]
    assert {row[1:] for row in cdc} == {("ca", "cb", _NONE)}
    assert (rdc, analysis) == (_RDC, "complete")
    assert _payload(tmp_path, bounded)["rdc_flop_count"] == 3


@pytest.mark.parametrize(
    ("term", "test"),
    [
        ("negedge r_q[0]", "!r_q[0]"),
        ("negedge r_q[0]", "~r_q[ 0 ]"),
        ("negedge r_q[0]", "(r_q[0] == 1'b0)"),
        ("negedge (r_q[0])", "!(r_q[0])"),
        ("negedge r_q[K]", "!r_q[K]"),
        ("negedge r_q[i]", "!r_q[i]"),
        ("negedge s.a", "!s.a"),
        ("negedge (s.a)", "!(s.a)"),
        ("posedge r_q[1]", "r_q[1]"),
        ("posedge r_q[1]", "r_q[1] == 1'b1"),
    ],
)
def test_a_part_of_a_net_resets_a_process(
    tmp_path: Path, fixtures_dir: Path, term: str, test: str
) -> None:
    body = f"always_ff @(posedge cb or {term}) if ({test}) q <= 1'b0; else q <= d;"
    net = "s" if "s." in term else "r_q"
    scalar = body.replace(term.split(maxsplit=1)[1], "a_q").replace(test, "!a_q")
    cdc, rdc, analysis = _build(tmp_path / "bit", fixtures_dir, body)
    assert (cdc, rdc, analysis) == ([(net, "ca", "cb", _NONE)], _RDC, "complete")
    reference = _build(tmp_path / "scalar", fixtures_dir, scalar)
    assert reference == ([("a_q", "ca", "cb", _NONE)], _RDC, "complete")


@pytest.mark.parametrize("bounded", [False, True])
@pytest.mark.parametrize("actual", ["r_q[0]", "r_q[K]", "r_q[i]", "{r_q[0]}", "s.a", "a_q"])
def test_a_part_of_a_net_on_a_reset_port(
    tmp_path: Path, fixtures_dir: Path, actual: str, bounded: bool
) -> None:
    body = f"ff u (.cb(cb), .rst_n({actual}), .d(d), .q(q));"
    cdc, rdc, _analysis = _build(tmp_path, fixtures_dir, body, bounded)
    assert [row[:3] for row in cdc] == [("rst_n", "ca", "cb")]
    assert rdc == _RDC


def test_each_bit_through_a_generate_loop(tmp_path: Path, fixtures_dir: Path) -> None:
    body = (
        "for (genvar g = 0; g < 2; g++) begin : gen\n"
        "    ff u (.cb(cb), .rst_n(r_q[g]), .d(d), .q(qv[g]));\n  end"
    )
    cdc, rdc, _analysis = _build(tmp_path, fixtures_dir, body)
    assert cdc == [("rst_n", "ca", "cb", _NONE)]
    assert rdc == _RDC


@pytest.mark.parametrize("reset", ["r_q[0]", "s.a", "a_q"])
@pytest.mark.parametrize(
    "body",
    [
        "always_ff @(posedge cb or negedge {r}) if (!{r}) w <= '0; else w <= {{w[0], 1'b1}};\n"
        "  always_ff @(posedge cb or negedge w[1]) if (!w[1]) q <= 1'b0; else q <= d;",
        "rst_sync u_s (.cb(cb), .arst_n({r}), .rst_no(n), .s());\n"
        "  ff u (.cb(cb), .rst_n(n), .d(d), .q(q));",
        "rst_sync u_s (.cb(cb), .arst_n({r}), .rst_no(), .s(w));\n"
        "  ff u (.cb(cb), .rst_n(w[1]), .d(d), .q(q));",
    ],
    ids=["process", "cell", "vector"],
)
def test_a_reset_synchronizer_built_as_a_vector(
    tmp_path: Path, fixtures_dir: Path, body: str, reset: str
) -> None:
    """The last bit of `s <= {s[0], 1'b1}` is a synchronized reset. The register
    that asserts it is a CDC suspect, as it is for a one-bit reset."""
    cdc, rdc, analysis = _build(tmp_path, fixtures_dir, body.format(r=reset))
    assert rdc == []
    assert [row[1:] for row in cdc] == [("ca", "cb", _NONE)]
    assert analysis == "complete"


def test_a_vector_synchronizer_of_another_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    body = (
        "always_ff @(posedge ca or negedge arst_n) if (!arst_n) w <= '0;"
        " else w <= {w[0], 1'b1};\n"
        "  always_ff @(posedge cb or negedge w[1]) if (!w[1]) q <= 1'b0; else q <= d;"
    )
    _cdc, rdc, _analysis = _build(tmp_path, fixtures_dir, body)
    assert rdc == [(("ca",), ("cb",), "sync_in_other_domain")]


@pytest.mark.parametrize("bit", ["w[0]", "n"])
def test_a_bit_from_a_port_to_a_reset_port(tmp_path: Path, fixtures_dir: Path, bit: str) -> None:
    """Neither connection is logic: a reset takes a domain through one process."""
    body = (
        f"rst_sync u_s (.cb(ca), .arst_n(arst_n), .rst_no({bit}), .s());\n"
        f"  ff_ca u (.ca(cb), .rst_n({bit}), .d(d), .q(q));\nendmodule\n"
        "module ff_ca (input logic ca, rst_n, d, output logic q);\n"
        "  always_ff @(posedge ca or negedge rst_n) if (!rst_n) q <= 1'b0; else q <= d;"
    )
    cdc, rdc, _analysis = _build(tmp_path, fixtures_dir, body)
    assert [row[3] for row in cdc] == [_NONE]
    assert [row[2] for row in rdc] == ["sync_in_other_domain"]


@pytest.mark.parametrize("where", ["else if (r_q[1]) q <= d;", "else q <= r_q[1] ? d : e;"])
def test_another_bit_of_the_reset_is_data(tmp_path: Path, fixtures_dir: Path, where: str) -> None:
    body = f"always_ff @(posedge cb or negedge r_q[0]) if (!r_q[0]) q <= 1'b0; {where}"
    cdc, rdc, _analysis = _build(tmp_path, fixtures_dir, body)
    assert (cdc, rdc) == ([("r_q", "ca", "cb", _CHAIN)], _RDC)


def test_logic_on_another_bit_of_the_reset(tmp_path: Path, fixtures_dir: Path) -> None:
    """A reset net hands no clock on through logic; another bit of its register does."""
    body = (
        "logic z1, z2;\n  assign n = r_q[1] & d;\n  assign m = n | e;\n"
        "  assign z1 = m ^ e;\n  always_ff @(posedge cb) p <= z1;\n"
        "  always_ff @(posedge ca or negedge r_q[0]) if (!r_q[0]) q <= 1'b0; else q <= d;"
    )
    cdc, rdc, _analysis = _build(tmp_path, fixtures_dir, body)
    assert (cdc, rdc) == ([("z1", "ca", "cb", _BEFORE)], [])


def test_the_other_flop_of_the_module_is_not_blamed(tmp_path: Path, fixtures_dir: Path) -> None:
    """`u_ok` is reset by a synchronized reset, `u_bad` by a bit of another clock."""
    body = (
        "rst_sync u_s (.cb(cb), .arst_n(arst_n), .rst_no(n), .s());\n"
        "  ff u_bad (.cb(cb), .rst_n(r_q[0]), .d(d), .q(q));\n"
        "  ff u_ok (.cb(cb), .rst_n(n), .d(d), .q(p));"
    )
    _cdc, rdc, _analysis = _build(tmp_path, fixtures_dir, body)
    assert rdc == _RDC


def _clocks_and_resets(event: str, statement: str) -> tuple[set[str], dict[str, bool]]:
    """The clocks, and per reset whether only a part of the net is one."""
    text = f"module m;\n  always @({event}) {statement}\nendmodule\n"
    ir = SystemVerilogParser().parse(Path("m.sv"), text)
    assert ir.parse_error_count == 0
    refs = [r for r in ir.unresolved_refs if r.attrs.get("evidence") != "name"]
    return (
        {r.target_name for r in refs if r.edge_kind is EdgeKind.CLOCKED_BY},
        {r.target_name: bool(r.attrs.get("part")) for r in refs if r.edge_kind is EdgeKind.RESETS},
    )


@pytest.mark.parametrize(
    ("event", "statement", "clocks", "resets"),
    [
        ("posedge c or negedge r", "if (!r) q <= 0; else q <= d;", {"c"}, {"r": False}),
        ("posedge c or negedge r[0]", "if (!r[0]) q <= 0; else q <= d;", {"c"}, {"r": True}),
        ("posedge c or negedge r[0]", "if (!r) q <= 0; else q <= d;", {"c"}, {"r": True}),
        # Another name for the bit, as far as the parser can tell.
        ("posedge c or negedge r[K]", "if (!r[0]) q <= 0; else q <= d;", {"c"}, {"r": True}),
        ("posedge c or negedge rst_n[0]", "if (!rst_n[0]) q <= 0;", {"c"}, {"rst_n": True}),
        # The clock is a bit of a net, another bit of which is an enable.
        (
            "posedge c[0] or negedge r",
            "if (!r) q <= 0; else if (c[1]) q <= d;",
            {"c"},
            {"r": False},
        ),
        # Clock and reset are bits of one net.
        ("posedge b[1] or posedge b[0]", "if (b[0]) q <= 0; else q <= d;", {"b"}, {"b": True}),
        # Nothing says which is the clock.
        ("posedge a[0] or posedge b[0]", "q <= d;", {"a", "b"}, {}),
        (
            "posedge a[0] or posedge b[0]",
            "if (a[0]) q <= 0; else if (b[0]) q <= 1;",
            {"a", "b"},
            {},
        ),
    ],
)
def test_the_reset_among_the_edges(
    event: str, statement: str, clocks: set[str], resets: dict[str, bool]
) -> None:
    assert _clocks_and_resets(event, statement) == (clocks, resets)


@pytest.mark.parametrize(
    ("text", "term"),
    [
        ("r[0]", "r[0]"),
        ("( r [ 0 ] )", "r[0]"),
        ("s.a", "s.a"),
        ("m[i][j[1]].b", "m[i][j[1]].b"),
        ("a & b", None),
        ("{r[0]}", None),
        ("a[0] & b[1]", None),
    ],
)
def test_the_part_of_a_net(text: str, term: str | None) -> None:
    assert net_term(text) == term
    assert reset_test_term(f"!({text})") == term
