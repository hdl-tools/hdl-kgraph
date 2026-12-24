"""An SDC path starts at the top level (#647) in each `ifdef choice of a clock
(#639) or a signal (#640), and in a module that is analysed per instance as it is
on a reset and on data (#651).

Each test of `swap.sv` needs three of them: the crossings that only the compile
with X has, the one that the reset would hide, and the ``p`` that the path names.
NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.branch_compiles import MAX_COMPILES
from hdl_kgraph.graph.clocks import CdcIndex, join_compiles
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_path_from_top"
_PORTS = "(input logic ca, cb, d);"
_BIND = "(.ca(ca), .cb(cb), .d(d));"
_SWAP = "`ifdef X\n .ca(ca),\n`else\n .ca(cb),\n`endif\n"

#: Two testbenches around `swap.sv`: one has a `p` and a `u1` of its own.
_BENCHES = f"""
module chip_tb {_PORTS}
  chip u {_BIND}
endmodule
module unit_tb {_PORTS}
  logic q;
  leaf p ({_SWAP} .cb(cb), .d(d));
  bf u1 (.ca(ca), .cb(cb), .d(d), .i(d), .o(q));
endmodule
"""

#: One crossing: its signal, the instance and the choice that alone has it.
Row = tuple[str, str, str]

#: Those of `swap.sv` without its SDC.
_P, _Y = ("r", "chip.p", "X"), ("r", "blk.p", "")
_U1, _U2, _LOW = ("r", "chip.u1.v", ""), ("r", "chip.u2.v", ""), ("r", "blk.u1.v", "")
_W = ("w", "", "")


def _built(
    root: Path, fixtures: Path, *lines: str, extra: str = "", tops: tuple[str, ...] = ()
) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "swap.sv").write_text((fixtures / _DIR / "swap.sv").read_text() + extra)
    clock_lines = (fixtures / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(clock_lines + "".join(f"{line}\n" for line in lines))
    report = run_build(root, options=BuildOptions(top=list(tops)))
    db = default_db_path(root)
    graph, _files, _meta = SqliteStore(db).load()
    payload = summary.clock_summary(graph, tops)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn, tops) == payload
    return payload, [w for w in report.warnings if "SDC" in w]


def _rows(payload: dict[str, Any], key: str) -> set[Row]:
    return {
        (e["signal_name"], label, e.get("only_with", ""))
        for e in payload.get(key, [])
        for label in e.get("instances") or [""]
    }


@pytest.mark.parametrize(
    ("obj", "waived"),
    [
        # The `p` at the top level: its crossing is one of the compile with X.
        ("-through [get_nets p/r]", _P),
        ("-from [get_cells p_r_reg]", _P),
        ("-from [get_cells y/p]", _Y),
        # Below a module that is split for its reset, at both levels.
        ("-through [get_nets u1/v/r]", _U1),
        ("-from [get_pins u1/v/r_reg/Q]", _U1),
        ("-from [get_cells u1_v_r_reg]", _U1),
        ("-through [get_nets u2/v/r]", _U2),
        ("-through [get_nets y/u1/v/r]", _LOW),
        # The port that is data in `u2` and a reset in `u1`.
        ("-through [get_nets u2/i]", _W),
    ],
)
def test_the_path_names_one_crossing(
    tmp_path: Path, fixtures_dir: Path, obj: str, waived: Row
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, f"set_false_path {obj}")
    listed = _rows(payload, "cdc_suspects")
    assert (_rows(payload, "cdc_suppressed"), warnings) == ({waived}, [])
    assert waived not in listed
    # All others are listed, under a wider label where nothing tells them apart.
    assert _W in listed or waived == _W
    assert sum(e["occurrence_count"] for e in payload["cdc_suspects"]) == 5
    if waived != _P:
        assert ("r", "chip.p", "X") in listed or any(only == "X" for _s, _i, only in listed)


@pytest.mark.parametrize("path", ["v/r", "bf/v/r"])
def test_a_path_from_a_split_module_names_nothing(
    tmp_path: Path, fixtures_dir: Path, path: str
) -> None:
    """The copies of `bf` are no top level."""
    payload, warnings = _built(tmp_path, fixtures_dir, f"set_false_path -through [get_nets {path}]")
    assert (len(warnings), payload.get("cdc_suppressed", [])) == (1, [])
    assert sum(e["occurrence_count"] for e in payload["cdc_suspects"]) == 6


def test_a_tie_in_each_choice(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(
        tmp_path,
        fixtures_dir,
        "set_case_analysis 0 [get_nets p/r]",
        "set_case_analysis 0 [get_nets u1/v/r]",
    )
    assert (payload["static_nets"], warnings) == (["chip.p.r", "chip.u1.v.r"], [])
    listed = _rows(payload, "cdc_suspects")
    assert _W in listed
    assert "X" in {only for _s, _i, only in listed}


@pytest.mark.parametrize(
    ("line", "paths"),
    [
        ("set_false_path -through [get_nets p/r]", "u/p/r, u/y/p/r"),
        ("set_false_path -from [get_cells u1/v/r_reg]", "u/u1/v/r_reg, u/y/u1/v/r_reg"),
        ("set_case_analysis 0 [get_nets p/r]", "u/p/r, u/y/p/r"),
        ("set_case_analysis 0 [get_nets u1/v/r]", "u/u1/v/r, u/y/u1/v/r"),
    ],
)
def test_the_testbench_warning_comes_once(
    tmp_path: Path, fixtures_dir: Path, line: str, paths: str
) -> None:
    """Not once per choice, and the crossings are of the unit it says."""
    payload, warnings = _built(tmp_path, fixtures_dir, line, extra=_BENCHES)
    assert payload["ifdef_compiles"] == ["X"]
    assert [e["source"] for e in payload["unmatched_names"]] == ["sdc_other_top"]
    (warning,) = warnings
    assert "names only what the top level of unit_tb has" in warning
    assert f"write the full path ({paths})" in warning
    shown = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert shown.output.count("names only what the top level of unit_tb has") == 1
    waived = _rows(payload, "cdc_suppressed")
    if "false" in line:
        want = {("r", "unit_tb.p", "X")} if "p/r" in line else {("r", "unit_tb.u1.v", "")}
        assert waived == want
    listed = _rows(payload, "cdc_suspects")
    assert _W in listed
    assert not any(instance.startswith("unit_tb.p") for _s, instance, _x in listed & waived)
    # With the unit the file is for: that one's, too, and nothing is said.
    chip, none = _built(tmp_path / "top", fixtures_dir, line, extra=_BENCHES, tops=("chip",))
    assert none == []
    if "false" in line:
        assert sum(e["occurrence_count"] for e in chip["cdc_suppressed"]) == 2


def test_the_warning_of_another_choice() -> None:
    """An object that matches no net without defines and does in another choice has the
    warning of that one, and no entry has both."""

    def index(*rows: tuple[str, str]) -> CdcIndex:
        found = CdcIndex({}, {}, {}, {}, {})
        found.unmatched = [{"source": s, "name": n, "file": "c.sdc", "line": 3} for s, n in rows]
        return found

    default = index(("set_false_path", "p/r"), ("set_false_path", "q/r"), ("sdc_clock", "k/c"))
    other = [("sdc_other_top", "p/r"), ("set_false_path", "q/r"), ("sdc_other_top", "k/c")]
    join_compiles(default, [index(*other), index(*other)])
    assert [(row["source"], row["name"]) for row in default.unmatched] == [
        ("sdc_clock", "k/c"),
        ("set_false_path", "q/r"),
        ("sdc_other_top", "p/r"),
    ]


_SRC = """module src(input logic ca, d, output logic o);
  logic r;
  always_ff @(posedge ca) r <= d;
  assign o = r;
endmodule
module mid(input logic ca, d, output logic o);
  src p (.ca(ca), .d(d), .o(o));
endmodule
module buffer(input logic i, output logic o);
  assign o = i;
endmodule
module cap(input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule
"""
_BENCH = f"""module chip_tb {_PORTS}
  chip u {_BIND}
endmodule
module unit_tb {_PORTS}
  logic a, q;
  src p (.ca(ca), .d(d), .o(a));
  cap c (.c(cb), .d(a), .q(q));
endmodule
"""


def _signals(count: int, series: bool = False) -> str:
    """*count* readers of `p` with their define and of `y/p` without; if *series*, of
    what a buffer has of the two, with a define for each."""

    def pick(port: str, define: str, one: str, other: str) -> str:
        return f"\n`ifdef {define}\n .{port}({one}),\n`else\n .{port}({other}),\n`endif\n"

    body = "  logic po, yo, no, e; logic [15:0] q;\n  always_ff @(posedge cb) e <= d;\n"
    body += "  src p (.ca(ca), .d(d), .o(po));\n  mid y (.ca(ca), .d(d), .o(yo));\n"
    body += "".join(
        f"  cap c{n} (.c(cb),{pick('d', f'M{n}', 'po', 'yo')} .q(q[{n}]));\n" for n in range(count)
    )
    if series:
        body += f"  buffer b ({pick('i', 'S', 'po', 'yo')} .o(no));\n"
        body += f"  cap last (.c(cb),{pick('d', 'T', 'no', 'e')} .q(q[15]));\n"
    return f"{_SRC}module chip {_PORTS}\n{body}endmodule\n"


@pytest.fixture(params=[(1, False), (1, True), (MAX_COMPILES + 1, False), (MAX_COMPILES + 1, True)])
def signals(request: pytest.FixtureRequest) -> tuple[int, str]:
    """The readers of `p` or `y/p`, and the design; past the limit the last ones
    are analysed together."""
    count, series = request.param
    return count, _signals(count, series)


def _signals_built(root: Path, text: str, *lines: str) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "clocks.sdc").write_text(
        "create_clock -name ca -period 10 [get_ports ca]\n"
        "create_clock -name cb -period 7 [get_ports cb]\n"
    )
    (root / "paths.sdc").write_text("".join(f"{line}\n" for line in lines))
    (root / "chip.sv").write_text(text)
    report = run_build(root)
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "SDC" in w]


_TOP_P, _LOW_P = "set_false_path -through [get_nets p/r]", "set_false_path -from [get_cells y/p]"


def _from_top_p(where: str, only: str) -> bool:
    """Whether the crossing is launched by `chip.p`: *where* is that copy, or the
    reader where its module is analysed per instance (#656), which then has `po`
    by the defines of *only*."""
    defines = set(only.removeprefix("a choice of ").split(", "))
    if where == "chip.last":
        return {"S", "T"} <= defines
    return where == "chip.p" or f"M{where.removeprefix('chip.c')}" in defines


def test_a_path_to_one_signal_of_a_port_keeps_the_other(
    tmp_path: Path, signals: tuple[int, str]
) -> None:
    """`p/r` is not the `r` of `y/p`, which the port has without the define."""
    count, text = signals
    payload, warnings = _signals_built(tmp_path / "top", text, _TOP_P)
    assert warnings == []
    waived = _rows(payload, "cdc_suppressed")
    assert all(_from_top_p(where, only) for _s, where, only in waived)
    assert "mid.p" in {where for _s, where, only in _rows(payload, "cdc_suspects") if not only}

    payload, warnings = _signals_built(tmp_path / "low", text, _LOW_P)
    assert warnings == []
    listed = {where: only for _s, where, only in _rows(payload, "cdc_suspects")}
    if count == 1 and "last" not in text:
        assert listed == {"chip.p": "M0"}
    else:
        assert {f"chip.c{n}" for n in range(count)} <= set(listed)
        assert all(listed[f"chip.c{n}"] for n in range(count))  # each with its define only
    if "last" in text:
        assert listed["chip.last"]  # through both ports, with S and T


def test_the_paths_of_both_signals_waive_all(tmp_path: Path) -> None:
    for count in (1, MAX_COMPILES + 1):
        text = _signals(count)
        payload, warnings = _signals_built(tmp_path / str(count), text, _TOP_P, _LOW_P)
        assert (payload["cdc_suspects"], warnings) == ([], [])


def test_another_testbench_and_the_signals_of_a_port(
    tmp_path: Path, signals: tuple[int, str]
) -> None:
    """The path is one of `unit_tb`: one warning, and nothing of `chip` is waived."""
    payload, warnings = _signals_built(tmp_path, signals[1] + _BENCH, _TOP_P)
    assert [e["source"] for e in payload["unmatched_names"]] == ["sdc_other_top"]
    assert ["names only what the top level of unit_tb has" in w for w in warnings] == [True]
    waived = {where for _s, where, _x in _rows(payload, "cdc_suppressed")}
    assert "unit_tb.p" in waived
    assert waived <= {"unit_tb.p", "unit_tb.c"}  # `c`, its one reader, if apart (#656)
    listed = _rows(payload, "cdc_suspects")
    assert "mid.p" in {where for _s, where, only in listed if not only}
    assert any(where == "chip.p" and only for _s, where, only in listed)
