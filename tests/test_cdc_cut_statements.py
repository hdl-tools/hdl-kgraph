"""Statements of which a compile reads another part than the graph holds (#664).

A copy of a vector is followed bit by bit, but only where the text says which bits. Behind an
`` `ifdef `` inside an expression it says that of one compile: ``x[`ifdef X g `else 1-g
`endif]``. No row that some compile has may be missing then.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_UNITS = """module low (input logic c, input logic [1:0] v, output logic q);
  always_ff @(posedge c) q <= v[0];
endmodule
module high (input logic c, input logic [1:0] v, output logic q);
  always_ff @(posedge c) q <= v[1];
endmodule
module pick #(parameter I = 1) (input logic c, input logic [1:0] v, output logic q);
  always_ff @(posedge c) q <= v[I];
endmodule
module copy #(parameter W = 2) (input logic [W-1:0] d, output logic [W-1:0] q);
  assign q = d;
endmodule
module top (input logic ca, cb, cc, d, output logic q, r);
  logic a, b;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cc) b <= d;
"""
_VECTORS = "logic [1:0] w, x; assign x = {a, b};\n"
_READS = "\nalways_ff @(posedge cb) q <= w[0]; //q\nalways_ff @(posedge cb) r <= w[1]; //r\n"


def _if(one: str, other: str = "", name: str = "X") -> str:
    return f"\n`ifdef {name}\n{one}\n`else\n{other}\n`endif\n"


_NINE = ",".join(f"y[{_if(str(n), str(n + 1), f'X{n}')}]" for n in range(9))
#: Code of ``top``; `` `ifdef `` inside a statement, which reads ``a`` and ``b`` for ``q``
#: in one compile or another, and for ``r``.
_FORMS = {
    # Not split into one statement per branch: the text of one branch is left.
    "index in a loop": _VECTORS
    + f"for (genvar g = 0; g < 2; g++) assign w[g] = x[{_if('g', '1-g')}];"
    + _READS,
    "source in a loop": _VECTORS
    + f"for (genvar g = 0; g < 2; g++) assign w[g] = {_if('x[g]', 'x[1-g]')};"
    + _READS,
    "target in a loop": _VECTORS
    + f"for (genvar g = 0; g < 2; g++) assign w[{_if('g', '1-g')}] = x[g];"
    + _READS,
    "bound of a loop": "logic [3:0] y; logic [1:0] w; assign y = {b, b, a, a};\n"
    + f"for (genvar g = 0; g < {_if('4', '2')}; g++) assign w[g % 2] = y[g];"
    + _READS,
    "range": f"logic [{_if('0:1', '1:0')}] w, x; assign x = {{a, b}};\n"
    + "assign w[1:0] = {x[1], x[0]};"
    + _READS,
    "parameter": f"localparam K = {_if('0', '1')};\n{_VECTORS}assign w = {{x[K], x[1-K]}};{_READS}",
    "more than eight choices": "logic [9:0] y; assign y = {a, b, a, b, a, b, a, b, a, b};\n"
    + f"logic [8:0] w; assign w = {{{_NINE}}};{_READS}",
    # The text of all branches parses, and gives each bit a place that it has in one compile.
    "element that is optional": f"logic e; always_ff @(posedge cb) e <= d;\n"
    f"logic [2:0] w; assign w = {{{_if('a,')}{_if('b,', name='Y')}e}};"
    + _READS.replace("w[1]", "w[2]").replace("w[0]", "w[1]"),
    "two ranges": f"logic {_if('[0:1]', '[1:0]')} w; logic [1:0] x; assign x = {{a, b}};\n"
    + f"assign w = x;{_READS}",
    "optional part of a parameter": f"localparam K = 0 {_if('+ 1')};\n"
    f"{_VECTORS}assign w = {{x[K], x[1-K]}};{_READS}",
    "optional part of an index": f"{_VECTORS}assign w = {{x[0 {_if('+ 1')}], x[1 {_if('- 1')}]}};"
    + _READS,
}
#: The same with one reader of ``x``, in an instance.
_INSTANCES = {
    "unit": f"{_if('low', 'high')} u (.c(cb), .v(w), .q(q));",
    "start": f"{_if('low u (.c(cb),', 'high u (.c(cb),')} .v(w), .q(q));",
    "overrides": f"pick {_if('#(.I(0))', '#(.I(1))')} u (.c(cb), .v(w), .q(q));",
    "optional part of an override": f"pick #(.I(0 {_if('+ 1')})) u (.c(cb), .v(w), .q(q));",
}


def _payload(root: Path) -> dict[str, Any]:
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert json.dumps(clock_summary_sql(conn)) == json.dumps(payload)
    return payload


def _rows(root: Path, text: str) -> set[tuple[str, str]]:
    """``(launching clock, line of the reader)`` of each crossing."""
    lines = text.split("\n")
    return {
        (row["driver_domain"].rpartition(".")[2], lines[int(row["reader_id"].split("@")[1]) - 1])
        for row in _payload(root)["cdc_suspects"]
    }


def _build(root: Path, text: str) -> set[tuple[str, str]]:
    root.mkdir(exist_ok=True)
    (root / "top.sv").write_text(text)
    run_build(root)
    return _rows(root, text)


def _compile(text: str, names: set[str]) -> str:
    """*text* as a compile with *names* defined reads it, line by line."""
    out, taken = [], [True]
    for line in text.split("\n"):
        word, _, name = line.partition(" ")
        if word == "`ifdef":
            taken.append(name in names)
        elif word == "`else":
            taken[-1] = not taken[-1]
        elif word == "`endif":
            taken.pop()
        out.append(line if all(taken) and line[:1] != "`" else "")
    return "\n".join(out)


@pytest.mark.parametrize("form", _FORMS)
def test_no_bit_of_another_compile_is_missing(tmp_path: Path, form: str) -> None:
    text = f"{_UNITS}{_FORMS[form]}endmodule\n"
    found = _build(tmp_path / "all", text)
    names = sorted(set(re.findall(r"`ifdef (\w+)", text)))
    sets: list[set[str]] = [set(), set(names)]
    if len(names) == 2:
        sets += [{name} for name in names]
    compiled = [_build(tmp_path / str(n), _compile(text, held)) for n, held in enumerate(sets)]
    assert set().union(*compiled) <= found
    assert len(found) > min(map(len, compiled))
    run_update(tmp_path / "all")
    assert _rows(tmp_path / "all", text) == found


@pytest.mark.parametrize("form", _INSTANCES)
def test_an_instance_may_read_another_bit(tmp_path: Path, form: str) -> None:
    """A copy hands its bits on one by one; which of them the port takes is not certain."""
    text = f"{_UNITS}{_VECTORS}assign w = x;\n{_INSTANCES[form]}assign r = 0;\nendmodule\n"
    assert {clock for clock, _line in _build(tmp_path, text)} == {"ca", "cc"}


def test_a_statement_per_branch_is_followed(tmp_path: Path) -> None:
    """The branches of these are written apart (#737), so nothing is uncertain."""
    text = f"{_UNITS}{_VECTORS}assign w = {_if('{x[1], x[0]}', 'x')};{_READS}endmodule\n"
    found = {(clock, line[-1]) for clock, line in _build(tmp_path, text)}
    assert found == {("cc", "q"), ("ca", "r")}


@pytest.mark.parametrize(
    ("unit", "kind"), [("low", "n_flop"), (_if("high", "low"), "multi_bit_n_flop")]
)
def test_one_bit_beside_an_uncertain_port(tmp_path: Path, unit: str, kind: str) -> None:
    """Two flops of ``v[0]`` are a synchronizer of one bit when all else that reads ``v``
    takes the same bit, in every compile."""
    text = f"""{_UNITS}logic [1:0] v; logic s;
always_ff @(posedge ca) v <= {{d, a}};
always_ff @(posedge cb) begin s <= v[0]; r <= s; end
{unit} u (.c(cb), .v(v), .q(q));
endmodule
"""
    _build(tmp_path, text)
    rows = _payload(tmp_path)["cdc_suspects"]
    assert [r["synchronizer"]["kind"] for r in rows if ":top." in r["reader_id"]] == [kind]


def test_a_whole_statement_in_a_branch_is_certain(tmp_path: Path) -> None:
    """Only the statements that a branch cuts are uncertain, not those beside it, nor the
    declarations of a header with an optional port."""
    text = """module top (input logic ca, cb,
`ifdef X
  input logic extra,
`endif
  input logic [1:0] d, output logic q);
  logic [1:0] v, w;
  always_ff @(posedge ca) v[0] <= d[0];
`ifdef X
  always_ff @(posedge cb) v[1] <= extra;
`else
  always_ff @(posedge cb) v[1] <= d[1];
`endif
  assign w = {v[0], v[1]};
  always_ff @(posedge cb) q <= w[0];
endmodule
"""
    assert _build(tmp_path, text) == set()
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    assert not [n for n, data in graph.nodes(data=True) if data["attrs"].get("cut")]
