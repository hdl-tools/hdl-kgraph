"""#640: `` `ifdef `` branches that connect another signal to a port of an instance.

The two signals were one net: a flop that reads one was listed with the clock of the
other, and a row could name the register of the skipped branch at 1.0.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.branch_compiles import MAX_COMPILES, branch_compiles
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_HEAD = "  always_ff @(posedge cb) b2_q <= d;\n"
Row = tuple[str, str, float, "str | None"]


@pytest.fixture
def text(fixtures_dir: Path) -> str:
    return (fixtures_dir / "branch_signals" / "top.sv").read_text()


def _with(text: str, body: str) -> str:
    """The fixture with *body* in place of the instances of ``top``."""
    return text[: text.index(_HEAD) + len(_HEAD)] + body + "\nendmodule\n"


def _payload(root: Path, text: str, *defines: str, sdc: str = "") -> dict[str, Any]:
    """The clock summary of *text*; both builders agree on it."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "top.sv").write_text(text)
    if sdc:
        (root / "top.sdc").write_text(sdc)
    report = run_build(root, options=BuildOptions(defines=dict.fromkeys(defines)))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return json.loads(json.dumps(payload))


def _rows(payload: dict[str, Any], text: str) -> set[Row]:
    """``(launching register, line of the reader, confidence, only_with)``."""
    lines = text.split("\n")

    def line(process: str) -> str:
        return lines[int(process.split("@")[1]) - 1].strip()

    return {
        (
            line(s["driver_id"]).split(") ")[-1].split(" <=")[0],
            line(s["reader_id"]).split(") ")[-1].split(" <=")[0],
            s["confidence"],
            s.get("only_with"),
        )
        for s in payload["cdc_suspects"]
    }


def _cap(port: tuple[str, str], named: bool, inst: str = "u", define: str = "X") -> str:
    """An instance of ``cap`` on ``cb`` that reads one signal per branch."""
    one, other = (f".d({net})" if named else net for net in port)
    clock, out = (".c(cb)", ".q(q[0])") if named else ("cb", "q[0]")
    return f"cap {inst} ({clock},\n`ifdef {define}\n {one},\n`else\n {other},\n`endif\n {out});"


@pytest.mark.parametrize("named", [True, False], ids=["name", "position"])
@pytest.mark.parametrize(
    ("port", "rows"),
    [
        (("a1_q", "a2_q"), {("a2_q", "q", 1.0, None), ("a1_q", "q", 0.6, "X")}),
        (("a2_q", "a1_q"), {("a1_q", "q", 1.0, None), ("a2_q", "q", 0.6, "X")}),
        (("a1_q", "b1_q"), {("a1_q", "q", 0.6, "X")}),
        (("b1_q", "a1_q"), {("a1_q", "q", 1.0, None)}),
        (("b1_q", "b2_q"), set()),
    ],
    ids=["same-clock", "same-clock-back", "skipped-crosses", "compiled-crosses", "none"],
)
def test_a_row_names_the_register_of_its_compile(
    tmp_path: Path, text: str, port: tuple[str, str], rows: set[Row], named: bool
) -> None:
    source = _with(text, _cap(port, named))
    assert _rows(_payload(tmp_path / "none", source), source) == rows
    with_x = {(reg, reader) for reg, reader, *_ in rows if reg == port[0]}
    real = _rows(_payload(tmp_path / "x", source, "X"), source)
    assert {row[:2] for row in real} == with_x


@pytest.mark.parametrize("named", [True, False], ids=["name", "position"])
def test_another_reader_of_the_signal_is_on_its_own_clock(
    tmp_path: Path, text: str, named: bool
) -> None:
    body = _cap(("b1_q", "a1_q"), named) + "\nalways_ff @(posedge ca) z <= a1_q;"
    source = _with(text, body)
    payload = _payload(tmp_path, source)
    assert _rows(payload, source) == {("a1_q", "q", 1.0, None)}


@pytest.mark.parametrize("named", [True, False], ids=["name", "position"])
def test_an_output_that_drives_another_net_per_branch(
    tmp_path: Path, text: str, named: bool
) -> None:
    one, other = (".q(n1)", ".q(n2)") if named else ("n1", "n2")
    head = ".c(ca), .d(d)" if named else "ca, d"
    body = (
        f"cap u ({head},\n`ifdef X\n {one}\n`else\n {other}\n`endif\n);\n"
        "always_ff @(posedge cb) y <= n1;\nalways_ff @(posedge cb) z <= n2;"
    )
    source = _with(text, body)
    rows = _rows(_payload(tmp_path, source), source)
    assert rows == {("q", "z", 1.0, None), ("q", "y", 0.6, "X")}


def test_two_assigns_need_no_other_compile(tmp_path: Path, text: str) -> None:
    body = (
        "logic n;\n`ifdef X\nassign n = a1_q;\n`else\nassign n = b1_q;\n`endif\n"
        "always_ff @(posedge cb) z <= n;"
    )
    source = _with(text, body)
    payload = _payload(tmp_path, source)
    assert "ifdef_compiles" not in payload
    assert _rows(payload, source) == {("a1_q", "z", 0.6, None)}


def test_a_false_path_waives_the_crossing_of_its_signal_only(tmp_path: Path, text: str) -> None:
    source = _with(text, _cap(("a1_q", "a2_q"), True))
    sdc = "set_false_path -from [get_cells a1_q_reg]\n"
    payload = _payload(tmp_path, source, sdc=sdc)
    assert _rows(payload, source) == {("a2_q", "q", 1.0, None)}
    assert _rows({"cdc_suspects": payload["cdc_suppressed"]}, source) == {("a1_q", "q", 0.6, "X")}
    assert "unmatched_names" not in payload


def test_a_false_path_through_a_cell_that_only_the_other_branch_passes(
    tmp_path: Path, text: str
) -> None:
    """It waives something, so there is no note that it does not."""
    buffer = "module buffer (input logic i, output logic o);\n  assign o = i;\nendmodule\n"
    port = _cap(("a1_q", "b1_q"), True).replace("cap u (.c(cb),", "buffer u (")
    body = port.replace(".d(", ".i(").replace(".q(q[0])", ".o(n1)")
    source = buffer + _with(text, body + "\nalways_ff @(posedge cb) y <= n1;")
    payload = _payload(tmp_path, source, sdc="set_false_path -through [get_cells u]\n")
    assert payload["cdc_suspects"] == []
    assert _rows({"cdc_suspects": payload["cdc_suppressed"]}, source) == {("a1_q", "y", 0.6, "X")}
    assert "unmatched_names" not in payload


@pytest.mark.parametrize("named", [True, False], ids=["name", "position"])
@pytest.mark.parametrize("count", [1, MAX_COMPILES + 1], ids=["one", "past-the-limit"])
@pytest.mark.parametrize("path", ["-from [get_cells b_o_reg]", "-to [get_ports b_o]"])
def test_a_false_path_on_one_signal_keeps_the_crossing_of_the_other(
    tmp_path: Path, path: str, count: int, named: bool
) -> None:
    """Without X the port reads ``b_o``, with X ``a_q``; only ``b_o`` is safe."""
    text = (
        "module cap (input logic c, d, output logic q);\n  always_ff @(posedge c) q <= d;\n"
        "endmodule\nmodule top (input logic ca, cb, d, output logic b_o, a_q, output logic "
        f"[{count}:0] q);\n  always_ff @(posedge ca) b_o <= d;\n"
        "  always_ff @(posedge ca) a_q <= d;\n"
    )
    for n in range(count):
        text += _cap(("a_q", "b_o"), named, f"u{n}", f"M{n}").replace("q[0]", f"q[{n}]") + "\n"
    payload = _payload(tmp_path, text + "endmodule\n", sdc=f"set_false_path {path}\n")
    listed = _rows(payload, text)
    assert {row[0] for row in listed} == {"a_q"}
    (only_with,) = {row[3] for row in listed}
    assert only_with is not None
    assert only_with.startswith("M0" if count == 1 else "a choice of ")


def _many(count: int) -> str:
    """*count* instances, each with a define of its own, and a reader of ``a1_q``."""
    ports = [("b1_q", "a1_q"), ("a2_q", "b2_q")]
    caps = [
        _cap(ports[n % 2], True, f"u{n}", f"M{n}").replace("cap", f"cap{n}") for n in range(count)
    ]
    return "\n".join([*caps, "always_ff @(posedge ca) z <= a1_q;"])


def test_past_the_limit_no_crossing_is_lost(tmp_path: Path, text: str) -> None:
    """The analysis without defines is exact, and one more has all the branches."""
    count = MAX_COMPILES + 1
    cap = text[text.index("module cap") : text.index("endmodule") + len("endmodule\n")]
    caps = "".join(cap.replace("module cap", f"module cap{n}") for n in range(count))
    source = caps + _with(text, _many(count))
    payload = _payload(tmp_path / "none", source)
    assert "ifdef_compiles_left_out" not in payload
    assert any("a choice of" in label for label in payload["ifdef_compiles"])

    def pairs(payload: dict[str, Any], plain: bool = False) -> set[tuple[str, str]]:
        """The launch clock's register letter and the reader."""
        return {
            (s["driver_id"], s["reader_id"])
            for s in payload["cdc_suspects"]
            if not (plain and s.get("only_with"))
        }

    listed = pairs(payload)
    assert pairs(payload, plain=True) == pairs(_payload(tmp_path / "other", source, "OTHER"))
    for n in range(count):
        assert pairs(_payload(tmp_path / f"m{n}", source, f"M{n}")) <= listed


def test_signals_give_way_to_clocks() -> None:
    """Six conditions of a clock leave no compile for a signal of another one; the
    signal of the same condition needs none of its own."""

    def port(inst: str, formal: str, name: str) -> list[tuple[str, str, str, Any]]:
        return [(inst, formal, net, [[[name, net == "a", False]]]) for net in ("a", "b")]

    rows = [r for n in range(MAX_COMPILES + 1) for r in port(f"u{n}", "c", "ABC"[n % 3])]
    rows += [*port("u0", "d", "A"), *port("u1", "d", "Z")]
    found = branch_compiles(rows, lambda _formals: {"c"})
    assert ("u0", "d", "a") in found.choices
    assert found.loose == {("u1", "d", "a"), ("u1", "d", "b")}
    assert ("u1", "d", "a") in found.default.without
    # The other branch of that port alone, then both of them.
    assert [c.label for c in found.others[:2]] == ["a choice of Z"] * 2
    parts = [{net for net in "ab" if ("u1", "d", net) in c.without} for c in found.others]
    assert parts == [{"b"}, set(), *[set()] * (len(parts) - 2)]
    assert found.left_out == ()
