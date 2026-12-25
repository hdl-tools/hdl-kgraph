"""#763: `` `ifdef `` branches in front of the ports of an instance.

An instance whose module name (or parameters, name, range) stands in the branches, with
one port list behind them, does not parse with all branches in the text. The build without
defines read the selected module only, and the crossings of the others were missing. Now it
reads what it reads where each branch holds the whole instance.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import BuildReport, default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CELLS = """module one #(parameter W = 1)(input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule
module two #(parameter W = 1)(input logic c, d, output logic q);
  logic m;
  always_ff @(posedge c) begin m <= d; q <= m; end
endmodule
module near #(parameter W = 1)(input logic c, d, output logic q);
  always_ff @(posedge top.ca) q <= d;
endmodule
"""
_TOP = (
    _CELLS
    + """module top(input logic ca, cb, d, output logic q);
  logic a;
  always_ff @(posedge ca) a <= d;
%s
endmodule
"""
)
_PORTS = ".c(cb), .d(a), .q(q)"


def _branches(*held: tuple[str, str]) -> str:
    """Each macro (none: the ``else``) with what its branch holds."""
    words = ["`ifdef", *["`elsif"] * len(held)]
    lines = [
        f"{word} {macro}\n{text}" if macro else f"`else\n{text}"
        for word, (macro, text) in zip(words, held, strict=False)
    ]
    return "\n" + "\n".join([*lines, "`endif"]) + "\n"


def _either(with_x: str, without: str) -> str:
    return _branches(("X", with_x), ("", without))


#: The instance as it is written -> the same with the whole of it in each branch, and the
#: reading modules of the crossings from `ca` to `cb` with X and without a define.
_FORMS: dict[str, tuple[str, str, Sequence[str], Sequence[str]]] = {
    "name and bracket": (
        _either("one u (", "two u (") + _PORTS + ");",
        _either(f"one u ({_PORTS});", f"two u ({_PORTS});"),
        ["one"],
        ["two"],
    ),
    "name": (
        _either("one", "two") + f"u ({_PORTS});",
        _either(f"one u ({_PORTS});", f"two u ({_PORTS});"),
        ["one"],
        ["two"],
    ),
    "same clock without X": (
        _either("one", "near") + f"u ({_PORTS});",
        _either(f"one u ({_PORTS});", f"near u ({_PORTS});"),
        ["one"],
        [],
    ),
    "parameters": (
        _either("one #(.W(2))", "two #(3)") + f"u ({_PORTS});",
        _either(f"one #(.W(2)) u ({_PORTS});", f"two #(3) u ({_PORTS});"),
        ["one"],
        ["two"],
    ),
    "shared parameters": (
        _either("one", "two") + f"#(.W(2)) u ({_PORTS});",
        _either(f"one #(.W(2)) u ({_PORTS});", f"two #(.W(2)) u ({_PORTS});"),
        ["one"],
        ["two"],
    ),
    "parameters in one branch": (
        _either("one #(.W(2)) u (", "two u (") + _PORTS + ");",
        _either(f"one #(.W(2)) u ({_PORTS});", f"two u ({_PORTS});"),
        ["one"],
        ["two"],
    ),
    "instance name": (
        "one" + _either("u1", "u2") + f"({_PORTS});",
        _either(f"one u1 ({_PORTS});", f"one u2 ({_PORTS});"),
        ["one"],
        ["one"],
    ),
    "range": (
        _either("one u [0:0]", "two u") + f"({_PORTS});",
        _either(f"one u [0:0] ({_PORTS});", f"two u ({_PORTS});"),
        ["one"],
        ["two"],
    ),
    "first ports": (
        _either("one u (.c(cb),", "two u (.c(ca),") + ".d(a), .q(q));",
        _either(f"one u ({_PORTS});", "two u (.c(ca), .d(a), .q(q));"),
        ["one"],
        [],
    ),
    "ordered ports": (
        _either("one u (cb,", "near u (cb,") + "a, q);",
        _either("one u (cb, a, q);", "near u (cb, a, q);"),
        ["one"],
        [],
    ),
    "name and a port": (
        _either("one", "two") + "u (.c(cb), .q(q), .d(" + _either("a", "d") + "));",
        _either(f"one u ({_PORTS});", "two u (.c(cb), .d(d), .q(q));"),
        ["one"],
        [],
    ),
    "elsif": (
        _branches(("Y", "near u ("), ("X", "one u ("), ("", "two u (")) + _PORTS + ");",
        _branches(
            ("Y", f"near u ({_PORTS});"),
            ("X", f"one u ({_PORTS});"),
            ("", f"two u ({_PORTS});"),
        ),
        ["one"],
        ["two"],
    ),
    "generate block": (
        "  if (1) begin : g" + _either("one u (", "two u (") + _PORTS + ");\n  end",
        "  if (1) begin : g" + _either(f"one u ({_PORTS});", f"two u ({_PORTS});") + "  end",
        ["one"],
        ["two"],
    ),
}


def _build(root: Path, text: str, *defines: str) -> tuple[BuildReport, dict[str, Any]]:
    """The report and the ``clock_domains`` of a build, the same from both builders."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "t.sv").write_text(text)
    report = run_build(root, options=BuildOptions(defines=dict.fromkeys(defines)))
    assert report.parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    found: dict[str, Any] = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == found
    return report, found


def _rows(found: dict[str, Any]) -> list[tuple[str, str, str, str | None, float]]:
    """The reading module of each crossing, its clocks, the verdict and the confidence."""
    return sorted(
        (
            s["reader_id"].split("process:")[1].split(".")[0],
            s["driver_domain"],
            s["reader_domain"],
            (s["synchronizer"] or {}).get("kind"),
            s["confidence"],
        )
        for s in found["cdc_suspects"]
    )


def _fell_back(report: BuildReport) -> list[str]:
    return [w for w in report.preproc_warnings if "both-branches" in w]


@pytest.mark.parametrize("form", _FORMS)
def test_every_branch_is_read(tmp_path: Path, form: str) -> None:
    text, whole, with_x, without = _FORMS[form]
    report, found = _build(tmp_path / "all", _TOP % text)
    assert not _fell_back(report)
    rows = _rows(found)
    # What the instance in each branch gives, and every crossing of a compile.
    assert rows == _rows(_build(tmp_path / "whole", _TOP % whole)[1])
    assert {row[0] for row in rows} >= {*with_x, *without}
    for define, modules in (("X", with_x), ("N", without)):
        compiled = _rows(_build(tmp_path / define, _TOP % text, define)[1])
        assert [row[0] for row in compiled] == list(modules)
        assert {(row[0], row[3]) for row in compiled} <= {(row[0], row[3]) for row in rows}


def test_the_instances_have_their_own_lines(tmp_path: Path) -> None:
    text = _TOP % _FORMS["name and bracket"][0]
    _build(tmp_path, text)
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    found = {
        d["attrs"]["target"]: (d["line_span"][0], d["attrs"].get("conditional"))
        for _n, d in graph.nodes(data=True)
        if d["kind"] is NodeKind.INSTANCE
    }
    lines = text.split("\n")
    assert {target: lines[at - 1].split()[0] for target, (at, _c) in found.items()} == {
        "one": "one",
        "two": "two",
    }
    assert [bool(found[target][1]) for target in ("one", "two")] == [True, False]


_RESET = """module held(input logic c, rst_n, d, output logic q);
  always_ff @(posedge c or negedge rst_n) if (!rst_n) q <= 1'b0; else q <= d;
endmodule
module free(input logic c, rst_n, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule
module top(input logic ca, cb, d, output logic q);
  logic r;
  always_ff @(posedge ca) r <= d;
%s
endmodule
"""


def test_a_reset_crossing_of_the_skipped_module(tmp_path: Path) -> None:
    text = _RESET % (_either("held u (", "free u (") + ".c(cb), .rst_n(r), .d(d), .q(q));")
    for defines, count in ((), 1), (("X",), 1), (("N",), 0):
        _report, found = _build(tmp_path / "".join(["d", *defines]), text, *defines)
        assert found.get("rdc_count", 0) == count


#: Accepted by compilers, but not written once per branch.
_LIMITS = {
    "case generate": "  case (1)\n    1:" + _either("one", "two") + f"u ({_PORTS});\n  endcase",
    "loop without begin": "  for (genvar i = 0; i < 1; i++)"
    + _either("one", "two")
    + f"u ({_PORTS});",
    "gate": "  logic w;" + _either("and", "or") + "g (w, a, a);\n  one u (.c(cb), .d(w), .q(q));",
    "bind": f"  one u ({_PORTS});\n  bind one" + _either("two", "near") + "k (.c(c), .d(d), .q());",
    "nine choices": _branches(*((f"M{n}", f"one #({n})") for n in range(8)), ("", "two"))
    + f"u ({_PORTS});",
}


@pytest.mark.parametrize("form", _LIMITS)
def test_a_form_that_is_not_followed_is_said(tmp_path: Path, form: str) -> None:
    report, _found = _build(tmp_path, _TOP % _LIMITS[form])
    (warning,) = _fell_back(report)
    assert re.search(r"`ifdef \w+ at t\.sv:\d+", warning)


def test_a_declaration_with_a_type_per_branch_is_no_instance(tmp_path: Path) -> None:
    text = "  typedef logic t1;\n  typedef logic t2;" + _either("t1", "t2") + "v;"
    report, _found = _build(tmp_path, _TOP % f"{text}\n  one u ({_PORTS});")
    assert _fell_back(report)


def test_the_fixture_lists_the_crossings_of_every_compile(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    text = "".join(
        (fixtures_dir / "instance_branches" / name).read_text() for name in ("cells.sv", "top.sv")
    )
    report, found = _build(tmp_path / "all", text)
    assert not _fell_back(report)
    assert found["rdc_count"] == 1

    def ends(found: dict[str, Any]) -> set[tuple[str, str]]:
        return {
            (json.dumps(s["driver_domain"]), s["reader_id"].split("process:")[1])
            for s in found["cdc_suspects"]
        }

    for n, defines in enumerate((("N",), ("FAST",), ("WIDE",), ("FAST", "WIDE"))):
        assert ends(_build(tmp_path / str(n), text, *defines)[1]) <= ends(found)
