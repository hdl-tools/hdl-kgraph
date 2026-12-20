"""CDC/RDC: blocking assignments in a clocked process are not stages (#261).

``m1 = a; m2 <= m1;`` is one flop: ``m2`` samples ``a`` directly. The parser
resolves the reads of an edge-sensitive process in statement order, so the
transfer facts say ``m2 copy [a]``; the register ``m1``, which nothing reads
any more, is no branch of the chain. A read before the blocking assignment
(``m2 = m1; m1 = a;``) still sees the register, and an order that is not
certain (an assignment in only some branches, a loop) does not count the
stage. The fixtures live in ``fixtures/blocking_sync/`` so the shared fixture
corpus keeps its CDC list.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.builder import build_graph
from hdl_kgraph.graph.synchronizers import Synchronizer
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "blocking_sync"


def _by_name(fixtures_dir: Path, *names: str) -> dict[str, clocks.CdcSuspect]:
    """Suspects by ``module.signal`` (one crossing each in these fixtures)."""
    irs = [
        SystemVerilogParser().parse(Path(name), (fixtures_dir / _DIR / name).read_text())
        for name in names
    ]
    out: dict[str, clocks.CdcSuspect] = {}
    for s in clocks.cdc_suspects(build_graph(irs)):
        key = s.signal_id.rsplit(":", 1)[-1]
        assert key not in out, f"one crossing per signal expected: {key}"
        out[key] = s
    return out


def _verdict(s: clocks.CdcSuspect) -> tuple[str, int | None]:
    if s.synchronizer is not None:
        return s.synchronizer.kind, s.synchronizer.stages
    assert s.unsynchronized is not None
    return "UNSYNCHRONIZED", None


def _payload(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    """The clock payload of *files*, checked NetworkX == SQL."""
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


# -- the issue's two examples --------------------------------------------------

_DATA = """\
module t(input logic clk_a, clk_b, d, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin m1 = a; m2 <= m1; end
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule
"""

_RESET = """\
module t(input logic clk_a, clk_b, req, d, output logic q);
  logic r, s1, s2;
  always_ff @(posedge clk_a) r <= req;
  always @(posedge clk_b or negedge r)
    if (!r) begin s1 = 0; s2 = 0; end
    else    begin s1 = 1; s2 = s1; end
  always_ff @(posedge clk_b or negedge s2) if (!s2) q <= 0; else q <= d;
endmodule
"""


def test_issue_data_example_is_unsynchronized(tmp_path: Path) -> None:
    payload = _payload(tmp_path, {"t.sv": _DATA})
    (entry,) = payload["cdc_suspects"]
    assert entry["signal_name"] == "a"
    assert entry["synchronizer"] is None
    assert entry["why"] == "logic_in_chain"
    assert payload["unsynchronized_count"] == 1


def test_issue_reset_example_is_reported(tmp_path: Path) -> None:
    payload = _payload(tmp_path, {"t.sv": _RESET})
    (entry,) = payload["rdc_crossings"]
    assert entry["resets"] == ["t.r"]
    assert (entry["launch_domains"], entry["reset_domains"]) == (["clk_a"], ["clk_b"])
    assert payload["rdc_count"] == 1


# -- the table: data ------------------------------------------------------------


@pytest.mark.parametrize(
    ("row", "logic", "nxt"),
    [
        # The issue's table: (verdict with logic on m2, verdict with m2 -> q).
        ("nb", ("n_flop", 2), ("n_flop", 3)),  # m1 <= a; m2 <= m1;
        ("rev", ("n_flop", 2), ("n_flop", 3)),  # m2 = m1; m1 = a;
        ("bb", ("UNSYNCHRONIZED", None), ("n_flop", 2)),  # m1 = a; m2 = m1;
        ("bn", ("UNSYNCHRONIZED", None), ("n_flop", 2)),  # m1 = a; m2 <= m1;
        # An order that is not certain does not count the stage.
        ("br", ("UNSYNCHRONIZED", None), ("n_flop", 2)),  # if (en) m1 = a;
        ("bc", ("UNSYNCHRONIZED", None), ("n_flop", 2)),  # a case, no default
        ("bl", ("UNSYNCHRONIZED", None), ("n_flop", 2)),  # a loop
        # Every branch assigns m1: certain.
        ("be", ("UNSYNCHRONIZED", None), ("n_flop", 2)),
    ],
)
def test_table_rows(
    fixtures_dir: Path,
    row: str,
    logic: tuple[str, int | None],
    nxt: tuple[str, int | None],
) -> None:
    got = _by_name(fixtures_dir, "blocking_data.sv")
    assert _verdict(got[f"bd_{row}_logic.a"]) == logic
    assert _verdict(got[f"bd_{row}_next.a"]) == nxt


def test_unsynchronized_rows_say_why(fixtures_dir: Path) -> None:
    got = _by_name(fixtures_dir, "blocking_data.sv")
    for row in ("bb", "bn", "br", "bc", "bl", "be"):
        assert got[f"bd_{row}_logic.a"].unsynchronized is not None
        assert got[f"bd_{row}_logic.a"].unsynchronized.reason == "logic_in_chain"


def test_a_temporary_on_a_port_stays_a_branch(fixtures_dir: Path) -> None:
    """``m1`` unread inside the design but an output: its one flop counts."""
    got = _by_name(fixtures_dir, "blocking_data.sv")
    s = got["bd_bb_port.a"]
    assert s.synchronizer is None
    assert s.unsynchronized is not None
    assert s.unsynchronized.reason == "no_synchronizer"


# -- the table: resets ----------------------------------------------------------


def test_reset_rows(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / _DIR / "blocking_reset.sv").read_text()
    payload = _payload(tmp_path, {"blocking_reset.sv": text})
    reported = {e["resets"][0].split(".")[0] for e in payload.get("rdc_crossings", [])}
    # Two stages from the constant (nonblocking, or the reverse blocking
    # order) are a reset synchronizer; one stage is not.
    assert reported == {"rs_bb", "rs_bn"}


# -- handshake ----------------------------------------------------------------


def test_blocking_request_does_not_qualify_a_handshake(fixtures_dir: Path) -> None:
    got = _by_name(fixtures_dir, "blocking_handshake.sv")
    assert got["hs_nb.req_q"].synchronizer == Synchronizer("n_flop", 2, 1.0, "structure")
    assert got["hs_nb.dat_q"].synchronizer == Synchronizer(
        "handshake", None, 1.0, "structure", "hs_nb.always@8"
    )
    assert _verdict(got["hs_bn.req_q"]) == ("UNSYNCHRONIZED", None)
    assert _verdict(got["hs_bn.dat_q"]) == ("UNSYNCHRONIZED", None)
    assert got["hs_bn.dat_q"].unsynchronized is not None
    assert got["hs_bn.dat_q"].unsynchronized.reason == "no_synchronizer"


# -- the parser's facts -------------------------------------------------------


def _proc_attrs(text: str) -> dict[str, dict[str, Any]]:
    ir = SystemVerilogParser().parse(Path("t.sv"), text)
    return {n.name: n.attrs for n in ir.nodes if n.kind is NodeKind.PROCESS}


def _one(body: str, sens: str = "@(posedge clk)") -> dict[str, Any]:
    text = (
        "module t(input logic clk, en, a, b, input logic [1:0] s, output logic q);\n"
        "  logic m1, m2, g; logic [3:0] v, w;\n"
        f"  always {sens} begin {body} end\n"
        "endmodule\n"
    )
    (attrs,) = _proc_attrs(text).values()
    return attrs


@pytest.mark.parametrize(
    ("body", "assigns", "blocking"),
    [
        ("m1 <= a; m2 <= m1;", [["m1", "copy", ["a"], []], ["m2", "copy", ["m1"], []]], None),
        (
            "m2 = m1; m1 = a;",
            [["m1", "copy", ["a"], []], ["m2", "copy", ["m1"], []]],
            ["m1", "m2"],
        ),
        ("m1 = a; m2 = m1;", [["m1", "copy", ["a"], []], ["m2", "copy", ["a"], []]], ["m1", "m2"]),
        ("m1 = a; m2 <= m1;", [["m1", "copy", ["a"], []], ["m2", "copy", ["a"], []]], ["m1"]),
        # Only some branches: both the new value and the register.
        (
            "if (en) m1 = a; m2 <= m1;",
            [["m1", "copy", ["a"], []], ["m2", "copy", ["a", "m1"], []]],
            ["m1"],
        ),
        (
            "if (en) m1 = a; else m1 = b; m2 <= m1;",
            [["m1", "copy", ["a"], []], ["m1", "copy", ["b"], []], ["m2", "copy", ["a", "b"], []]],
            ["m1"],
        ),
        (
            "case (s) 2'd0: m1 = a; default: m1 = b; endcase m2 <= m1;",
            [["m1", "copy", ["a"], []], ["m1", "copy", ["b"], []], ["m2", "copy", ["a", "b"], []]],
            ["m1"],
        ),
        # A part select keeps the rest of the register.
        (
            "v[0] = a; w <= v;",
            [["v", "copy", ["a"], []], ["w", "copy", ["a", "v"], []]],
            ["v"],
        ),
        # Logic and gray carry through the substitution.
        (
            "m1 = a & b; m2 <= m1;",
            [["m1", "logic", ["a", "b"], []], ["m2", "logic", ["a", "b"], []]],
            ["m1"],
        ),
        (
            "v = w ^ (w >> 1); q <= v;",
            [["q", "gray", ["w"], []], ["v", "gray", ["w"], []]],
            ["v"],
        ),
        # A read in a select is an index.
        (
            "m1 = a; m2 <= v[m1];",
            [["m1", "copy", ["a"], []], ["m2", "copy", ["v"], ["a"]]],
            ["m1"],
        ),
    ],
)
def test_clocked_process_facts(
    body: str, assigns: list[list[Any]], blocking: list[str] | None
) -> None:
    attrs = _one(body)
    assert attrs["assigns"] == assigns
    assert attrs.get("blocking") == blocking


def test_combinational_process_is_unchanged() -> None:
    """Order only matters at a clock edge: a combinational process keeps the
    per-assignment facts and records no ``blocking`` names."""
    attrs = _one("m1 = a; m2 = m1;", sens="@(*)")
    assert attrs["assigns"] == [["m1", "copy", ["a"], []], ["m2", "copy", ["m1"], []]]
    assert "blocking" not in attrs


@pytest.mark.parametrize(
    "names",
    [
        ["blocking_data.sv"],
        ["blocking_reset.sv"],
        ["blocking_handshake.sv"],
        ["blocking_data.sv", "blocking_reset.sv", "blocking_handshake.sv"],
    ],
    ids=lambda n: "+".join(n),
)
def test_sql_parity(tmp_path: Path, fixtures_dir: Path, names: list[str]) -> None:
    files = {n: (fixtures_dir / _DIR / n).read_text() for n in names}
    _payload(tmp_path, files)
