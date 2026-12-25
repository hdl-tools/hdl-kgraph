"""Statements of which a compile reads another part than the graph holds (#664).

A copy of a vector is followed bit by bit, but only where the text says which bits. Behind an
`` `ifdef `` inside an expression it says that of one compile: ``x[`ifdef X g `else 1-g
`endif]``. No row that some compile has may be missing then.
"""

from __future__ import annotations

import itertools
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
    "always_comb": f"logic e; always_ff @(posedge cb) e <= d;\n"
    f"logic [2:0] w; always_comb w = {{{_if('a,')}{_if('b,', name='Y')}e}};"
    + _READS.replace("w[1]", "w[2]").replace("w[0]", "w[1]"),
    "optional part of a port": "logic [2:0] w; logic e; always_ff @(posedge cb) e <= d;\n"
    f"copy #(.W(3)) u (.d({{{_if('a,')}{_if('b,', name='Y')}e}}), .q(w));"
    + _READS.replace("w[1]", "w[2]").replace("w[0]", "w[1]"),
    "optional part of a parameter": f"localparam K = 0 {_if('+ 1')};\n"
    f"{_VECTORS}assign w = {{x[K], x[1-K]}};{_READS}",
    "input of a buf": f"{_VECTORS}buf u (w[0], {_if('x[0]', 'x[1]')}); assign w[1] = a;{_READS}",
    "input of a not": f"{_VECTORS}not u (w[0], w[1], x[{_if('0', '1')}]);{_READS}",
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
    """*text* as a compile with *names* defined reads it, line by line; the macros stay."""
    out, taken = [], [True]
    for line in text.split("\n"):
        word, _, name = line.partition(" ")
        if word == "`ifdef":
            taken.append(name in names)
        elif word == "`else":
            taken[-1] = not taken[-1]
        elif word == "`endif":
            taken.pop()
        elif all(taken):
            out.append(line)
            continue
        out.append("")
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


_IDX = _if("`define IDX 0", "`define IDX 1") + "\n"
#: Definitions with another text per branch, and code of ``top`` that uses them.
_MACROS = {
    "index of a copy": (_IDX, _VECTORS + "assign w = {x[`IDX], x[1-`IDX]};" + _READS),
    "index of a parameter": (
        _IDX,
        f"localparam K = `IDX;\n{_VECTORS}assign w = {{x[K], x[1-K]}};{_READS}",
    ),
    "loop": (
        _if("`define N 0", "`define N 1") + "\n",
        _VECTORS
        + "for (genvar g = `N; g < `N+1; g++) assign w[g-`N] = x[g];\nassign w[1] = b;"
        + _READS,
    ),
    "text of a macro in a macro": (
        _IDX + "`define J (`IDX)\n",
        _VECTORS + "assign w = {x[`J], x[1-`J]};" + _READS,
    ),
    "copy as a whole": (
        _if("`define SWAP(v) {v[0], v[1]}", "`define SWAP(v) v") + "\n",
        _VECTORS + "assign w = `SWAP(x);" + _READS,
    ),
    "another text in a branch only": (
        "`define IDX 1\n`ifdef X\n`undef IDX\n`define IDX 0\n`else\n`endif\n",
        _VECTORS + "assign w = {x[`IDX], x[1-`IDX]};" + _READS,
    ),
    "port": (_IDX, _VECTORS + "copy u (.d({x[`IDX], x[1]}), .q(w));" + _READS),
    "positional port": (_IDX, _VECTORS + "copy u ({x[`IDX], x[1]}, w);" + _READS),
    "operator on a port": (_IDX, _VECTORS + "copy u (.d(~{x[`IDX], x[1]}), .q(w));" + _READS),
    "port in a loop": (
        _IDX,
        _VECTORS
        + "for (genvar g = 0; g < 1; g++) begin : gl copy u (.d({x[`IDX], x[1]}), .q(w)); end"
        + _READS,
    ),
    "port of a bound instance": (
        _IDX,
        _VECTORS + "bind top low u (.c(cb), .v({x[1], x[`IDX]}), .q());\nassign w = 0;" + _READS,
    ),
    "terminal of a primitive": (
        _IDX + "primitive one (output o, input i); table 0 : 0; 1 : 1; endtable endprimitive\n",
        _VECTORS + "one u (w[0], x[`IDX]); assign w[1] = a;" + _READS,
    ),
}


@pytest.mark.parametrize("form", _MACROS)
def test_a_macro_with_another_text_per_branch(tmp_path: Path, form: str) -> None:
    macros, code = _MACROS[form]
    text = f"{macros}{_UNITS}{code}endmodule\n"
    found = _build(tmp_path / "all", text)
    compiled = [
        _build(tmp_path / str(n), _compile(text, set(held))) for n, held in enumerate(["", "X"])
    ]
    assert set().union(*compiled) <= found
    assert len(found) > min(map(len, compiled))


def test_a_macro_with_one_text_is_certain(tmp_path: Path) -> None:
    text = _if("`define IDX 1", "`define IDX 1") + "\n" + _UNITS + _VECTORS
    text += "assign w = {x[`IDX], x[1-`IDX]};" + _READS + "endmodule\n"
    assert {(clock, line[-1]) for clock, line in _build(tmp_path, text)} == {
        ("ca", "r"),
        ("cc", "q"),
    }


@pytest.mark.parametrize("index", ["`IDX", "K"])
def test_the_kind_goes_by_the_compile_without_defines(tmp_path: Path, index: str) -> None:
    """Whichever bit the synchronizer takes, it takes one."""
    text = f"""{_IDX}`ifdef X
`define W 4
`else
`define W 2
`endif
module top (input logic ca, cb, d, output logic q);
  localparam K = `IDX;
  logic [`W-1:0] v; logic s;
  always_ff @(posedge ca) v <= {{d, d}};
  always_ff @(posedge cb) begin s <= v[{index}]; q <= s; end
endmodule
"""
    _build(tmp_path, text)
    assert [r["synchronizer"]["kind"] for r in _payload(tmp_path)["cdc_suspects"]] == ["n_flop"]


def test_update_sees_another_text_in_an_earlier_file(tmp_path: Path) -> None:
    """The file that uses the macro is the same, and so is the text that it reads."""
    plain = "`define IDX 1\n"
    other = plain + _if("`undef IDX\n`define IDX 0")
    text = f"{_UNITS}{_VECTORS}assign w = {{x[`IDX], x[1-`IDX]}};{_READS}endmodule\n"
    (tmp_path / "defs.sv").write_text(plain)
    one = _build(tmp_path, text)
    counts = [len(one)]
    for before in (other, plain, other):
        (tmp_path / "defs.sv").write_text(before)
        run_update(tmp_path)
        rows = _rows(tmp_path, text)
        run_build(tmp_path)
        assert _rows(tmp_path, text) == rows
        counts.append(len(rows))
    assert counts == [2, 4, 2, 4]


@pytest.mark.parametrize(
    "own_text",
    [
        "`undef IDX\n`define IDX 0\n",
        "`undef IDX\n" + _if("`define IDX 0", name="Y"),
        "`undefineall\n" + _if("`define IDX 0", name="Y"),
    ],
)
def test_a_macro_that_the_file_sets_itself_is_certain(tmp_path: Path, own_text: str) -> None:
    """Whatever an earlier file says, ``own.sv`` reads the ``IDX`` that it sets, and is not
    parsed again. ``top.sv``, behind it, sets none."""
    earlier = ["", "`define IDX 0\n", _if("`define IDX 1", "`define IDX 0"), _if("`define IDX 1")]
    text = f"{_UNITS}{_VECTORS}assign w = {{x[`IDX], x[1-`IDX]}};{_READS}endmodule\n"
    own = re.sub(r"\b(low|high|pick|copy|top)\b", r"own_\1", text)
    (tmp_path / "b_own.sv").write_text(f"{own_text}{own}")

    (tmp_path / "top.sv").write_text(text)

    def state() -> tuple[list[tuple[str, str]], list[str]]:
        graph, _, _ = SqliteStore(default_db_path(tmp_path)).load()
        cut = sorted(name for name, node in graph.nodes(data=True) if node["attrs"].get("cut"))
        rows = [(r["driver_id"], r["reader_id"]) for r in _payload(tmp_path)["cdc_suspects"]]
        return sorted(rows), cut

    for before, after in itertools.permutations(earlier, 2):
        (tmp_path / "a_defs.sv").write_text(before)
        run_build(tmp_path)
        (tmp_path / "a_defs.sv").write_text(after)
        assert "b_own.sv" not in run_update(tmp_path).reparsed
        updated = state()
        run_build(tmp_path)
        assert updated == state()
        assert not any("own_" in name for name in updated[1])


def test_updates_behind_undefineall_match_a_build(tmp_path: Path) -> None:
    """One `update` after the other, each compared to a build elsewhere: another macro in
    the earlier file, in the file itself, and with and without the `undefineall."""
    use = f"{_UNITS}{_VECTORS}assign w = {{x[`IDX], x[1-`IDX]}};{_READS}endmodule\n"
    one, zero = "`ifndef IDX\n`define IDX 1\n`endif\n", "`ifndef IDX\n`define IDX 0\n`endif\n"
    two = _if("`define IDX 0", "`define IDX 1")
    texts = {"a_defs.sv": "", "top.sv": f"`undefineall\n{one}{use}"}
    edits = [
        ("a_defs.sv", two),
        ("a_defs.sv", "`define IDX 0\n"),
        ("top.sv", f"`undefineall\n{zero}{use}"),
        ("a_defs.sv", two),
        ("top.sv", f"{zero}{use}"),
        ("a_defs.sv", "`define IDX 1\n"),
        ("a_defs.sv", two),
        ("top.sv", f"`undefineall\n{one}{use}"),
        ("a_defs.sv", ""),
        ("top.sv", f"{one}{use}"),
        ("a_defs.sv", two),
    ]

    def state(root: Path) -> tuple[Any, ...]:
        graph, _, _ = SqliteStore(default_db_path(root)).load()
        edges = [(a, b, repr(sorted(d.items()))) for a, b, d in graph.edges(data=True)]
        nodes = [(name, repr(sorted(node.items()))) for name, node in graph.nodes(data=True)]
        return sorted(nodes), sorted(edges), _payload(root)

    for step, (name, text) in enumerate([("a_defs.sv", ""), *edits]):
        texts[name] = text
        for root in (tmp_path / "updated", tmp_path / f"built{step}"):
            root.mkdir(exist_ok=True)
            for file, content in texts.items():
                (root / file).write_text(content)
        (run_update if step else run_build)(tmp_path / "updated")
        run_build(tmp_path / f"built{step}")
        assert state(tmp_path / "updated") == state(tmp_path / f"built{step}"), step


@pytest.mark.parametrize("typed", [False, True])
def test_a_macro_gives_the_range_of_a_vector_on_a_port(tmp_path: Path, typed: bool) -> None:
    """``y[1]`` is the right one of two bits or the middle one of three, so another bit of
    the port."""
    texts = _if("`define N 2", "`define N 1")
    decl = "typedef logic [0:`N] t;\n  t y;" if typed else "logic [0:`N] y;"
    text = (
        f"{texts}module two(input logic cb, input logic [1:0] w, output logic q, r);{_READS}"
        "endmodule\nmodule top(input logic ca, cb, cc, d, output logic q, r);\n"
        f"  {decl}\n  always_ff @(posedge ca) y[0] <= d;\n"
        "  always_ff @(posedge cc) y[1] <= d;\n  two u(.cb(cb), .w(y), .q(q), .r(r));\nendmodule\n"
    )
    found = {(clock, line[-1]) for clock, line in _build(tmp_path, text)}
    assert found >= {("cc", "q"), ("ca", "r"), ("cc", "r")}


def test_a_port_behind_a_parameter_with_two_values_is_certain(tmp_path: Path) -> None:
    """Only the parameter has another value per branch, not the port on the line of its ``)``."""
    text = (
        f"module mid #({_if('parameter K = 1', 'parameter K = 0')})(input logic a, b, cb,\n"
        f"  output logic q, r);\n  logic [1:0] w;\n  assign w = {{a, b}};{_READS}endmodule\n"
        "module top(input logic ca, cb, cc, d, output logic q, r);\n  logic a, b;\n"
        "  always_ff @(posedge ca) a <= d;\n  always_ff @(posedge cc) b <= d;\n"
        "  mid u (.a(a), .b(b), .cb(cb), .q(q), .r(r));\nendmodule\n"
    )
    assert {(clock, line[-1]) for clock, line in _build(tmp_path, text)} == {
        ("cc", "q"),
        ("ca", "r"),
    }


def test_a_macro_of_a_dropped_branch(tmp_path: Path) -> None:
    """Two headers of one module do not parse together, so one branch is left (#440), without
    the ``IDX`` of the other."""
    units, _, body = _UNITS.partition("module top (")
    ports, _, body = body.partition(");\n")
    header = f"module top ({ports}"
    both = _if(f"`define IDX 0\n{header}, input logic e);", f"`define IDX 1\n{header});")
    text = f"{units}{both}\n{body}{_VECTORS}assign w = {{x[`IDX], x[1-`IDX]}};{_READS}endmodule\n"
    found = {(clock, line[-1]) for clock, line in _build(tmp_path, text)}
    assert found == {(clock, reader) for clock in ("ca", "cc") for reader in "qr"}


@pytest.mark.parametrize(
    "connections",
    [
        f".d({{x[{_if('0', '1')}], x[1]}}), .q(w)",
        f".d({{x{_if('[0:0]', '[1:1]')}, x[1]}}), .q(w)",
        f".d(x), .q({{w[{_if('1', '0')}], w[{_if('0', '1')}]}})",
    ],
)
def test_a_concatenation_on_a_port_in_a_dropped_branch(tmp_path: Path, connections: str) -> None:
    """Two starts of one instance in a loop without ``begin`` do not parse together, so the
    other conditionals lose a branch, too (#440). The nets that are left count with all bits,
    on a port as in an ``assign``."""
    start = _if("low k (.c(cb),", "high k (.c(cb),")
    other = f"logic e; assign e = 0; for (genvar i = 0; i < 1; i++) {start} .v({{e, e}}), .q());"
    text = f"{_UNITS}{_VECTORS}copy u ({connections});{_READS}{other}\nendmodule\n"
    found = {(clock, line[-1]) for clock, line in _build(tmp_path, text)}
    assert found == {(clock, reader) for clock in ("ca", "cc") for reader in "qr"}
    run_update(tmp_path)
    assert {(clock, line[-1]) for clock, line in _rows(tmp_path, text)} == found


@pytest.mark.parametrize(
    ("connections", "q", "r"),
    [
        (f".d({{x[{_if('0', '1')}], x[1]}}), .q(w)", {1}, {0, 1}),
        (f".d({{x{_if('[0:0]', '[1:1]')}, x[1]}}), .q(w)", {1}, {0, 1}),
        (f".d({{x[1], x[{_if('0', '1')}]}}), .q(w)", {0, 1}, {1}),
    ],
)
def test_a_concatenation_on_a_port_with_both_branches(
    tmp_path: Path, connections: str, q: set[int], r: set[int]
) -> None:
    """The instance ``k`` is written once per branch (#763), so no branch is dropped, and
    each bit of the port has the bits of ``x`` that some compile connects."""
    start = _if("low k (.c(cb),", "high k (.c(cb),")
    other = f"logic e; assign e = 0; {start} .v({{e, e}}), .q());"
    text = f"{_UNITS}{_VECTORS}copy u ({connections});{_READS}{other}\nendmodule\n"
    found = {(driver, line[-1]) for driver, line in _build(tmp_path, text)}
    clock = {0: "cc", 1: "ca"}  # of the flop behind each bit of ``x``
    assert found == {(clock[bit], name) for name, bits in (("q", q), ("r", r)) for bit in bits}
