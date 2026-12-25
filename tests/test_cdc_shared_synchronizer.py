"""One synchronizer cell used in several places (#656).

Each use is judged by what drives it and what follows it, as with a copy of the
module for each: a wrong one is not hidden by a right one.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_FIXTURE = "cdc_shared_synchronizer"
_U1 = "sync2 u1(.ck(cb), .d(a_q), .q(w1));"
_U2 = "sync2 u2(.ck(cb), .d(b_q & e), .q(w2));"
_BEFORE = "logic_before_sync"
_END = ("assign y2 = w2;", "always_ff @(posedge cb) y2 <= w2;")
_ATTR = ("  logic m;", '  (* ASYNC_REG = "TRUE" *) logic m;')


def _build(root: Path, text: str, sdc: str = "", name: str = "top.sv") -> dict[str, Any]:
    """The payload, on which both builders and the database agree."""
    root.mkdir(exist_ok=True)
    (root / name).write_text(text)
    if sdc:
        (root / "top.sdc").write_text(sdc)
    run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload: dict[str, Any] = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _verdict(entry: dict[str, Any]) -> str:
    return str(entry["why"] if "why" in entry else entry["synchronizer"]["kind"])


def _rows(payload: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """verdict and instances of each entry."""
    return sorted((_verdict(e), e["instances"]) for e in payload["cdc_suspects"])


def _text(fixtures_dir: Path, *edits: tuple[str, str], name: str = "top.sv") -> str:
    text = (fixtures_dir / _FIXTURE / name).read_text()
    for old, new in edits:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text


def _own_copy(text: str) -> str:
    """*text* with modules of its own for u2."""
    copies = re.findall(r"^module (?:sync\d|mid)\b.*?^endmodule\n", text, re.M | re.S)
    own = re.sub(r"\b(sync\d|mid)\b", r"\1_b", "".join(copies))
    return own + re.sub(r"\b(sync\d|mid)( u2\()", r"\1_b\2", text)


def _one_flop(first: str, second: str) -> list[tuple[str, str]]:
    """Two uses of the one-flop cell, and what reads their outputs."""
    return [
        (_U1, "sync1 u1(.ck(cb), .d(a_q), .q(w1));"),
        (_U2, "sync1 u2(.ck(cb), .d(b_q), .q(w2));"),
        ("  always_ff @(posedge cb) y1 <= w1;\n  assign y2 = w2;", f"  {first}\n  {second}"),
    ]


_STAGE = "always_ff @(posedge cb) y1 <= w1;"
#: edits of the fixture -> the verdict on u1 and on u2
_FORMS: dict[str, tuple[list[tuple[str, str]], str, str]] = {
    "as-filed": ([], "n_flop", _BEFORE),
    "logic-on-a-net": (
        [(_U2, "logic x; assign x = b_q & e; sync2 u2(.ck(cb), .d(x), .q(w2));")],
        "n_flop",
        _BEFORE,
    ),
    "two-registers": ([("b_q & e", "a_q & b_q")], "n_flop", _BEFORE),
    "always-comb": (
        [(_U2, "logic x; always_comb x = b_q | e; sync2 u2(.ck(cb), .d(x), .q(w2));")],
        "n_flop",
        _BEFORE,
    ),
    "one-level-down": (
        [(_U1, _U1.replace("sync2", "mid")), (_U2, _U2.replace("sync2", "mid"))],
        "n_flop",
        _BEFORE,
    ),
    "u2-one-level-down": ([(_U2, _U2.replace("sync2", "mid"))], "n_flop", _BEFORE),
    "attribute": ([_ATTR], "n_flop", _BEFORE),
    "no-second-flop": (_one_flop(_STAGE, "assign y2 = w2;"), "n_flop", "no_synchronizer"),
    "output-open": (
        [*_one_flop(_STAGE, "assign y2 = w2;"), (".d(b_q), .q(w2)", ".d(b_q), .q()")],
        "n_flop",
        "no_synchronizer",
    ),
    "logic-behind": (
        _one_flop(_STAGE, "always_ff @(posedge cb) y2 <= w2 & e;"),
        "n_flop",
        "logic_in_chain",
    ),
    "one-flop-logic-in-front": (
        [
            *_one_flop(_STAGE, "always_ff @(posedge cb) y2 <= w2;"),
            (".d(b_q), .q(w2)", ".d(b_q ^ e), .q(w2)"),
        ],
        "n_flop",
        _BEFORE,
    ),
}


@pytest.mark.parametrize("form", _FORMS)
def test_each_use_has_its_verdict(tmp_path: Path, fixtures_dir: Path, form: str) -> None:
    edits, first, second = _FORMS[form]
    text = _text(fixtures_dir, *edits)
    payload = _build(tmp_path / "shared", text)
    (one, two) = sorted(payload["cdc_suspects"], key=lambda e: _verdict(e) != first)
    assert (_verdict(one), _verdict(two)) == (first, second)
    assert "u1" in one["instances"][0] and "u1" not in two["instances"][0]
    assert payload["cdc_analysis"] == "complete"
    assert "sources" not in one and "sources" not in two
    own = _build(tmp_path / "own", _own_copy(text))
    assert sorted(map(_verdict, own["cdc_suspects"])) == sorted([first, second])


@pytest.mark.parametrize("cell", ["sync2", "mid"])
def test_in_vhdl(tmp_path: Path, fixtures_dir: Path, cell: str) -> None:
    """VHDL has no assignment facts: only the name makes u1 a synchronizer, and
    what is in front of u2 is not known."""
    text = _text(fixtures_dir, name="top.vhd").replace(
        "m <= d; q <= m;", "d_meta <= d; q <= d_meta;"
    )
    text = text.replace("signal m :", "signal d_meta :")
    text = re.sub(r"(u\d : entity work\.)sync2", rf"\g<1>{cell}", text)
    payload = _build(tmp_path, text, name="top.vhd")
    assert [v for v, _where in _rows(payload)] == ["n_flop", "unknown"]


# -- equal uses are one entry ----------------------------------------------------


def test_right_uses_are_one_entry(tmp_path: Path, fixtures_dir: Path) -> None:
    text = _text(fixtures_dir, (_U2, "sync2 u2(.ck(cb), .d(b_q), .q(w2));"), _END)
    payload = _build(tmp_path, text)
    (entry,) = payload["cdc_suspects"]
    assert _verdict(entry) == "n_flop"
    assert entry["instances"] == ["top.u1", "top.u2"]
    assert entry["sources"] == ["top.a_q", "top.b_q"]
    assert entry["occurrence_count"] == payload["cdc_suspect_count"] == 2
    assert payload["cdc_group_count"] == 1


def test_many_right_uses_and_two_wrong_ones(tmp_path: Path, fixtures_dir: Path) -> None:
    many = "\n  ".join(
        f"logic r{i}; always_ff @(posedge ca) r{i} <= d;"
        f" sync2 v{i}(.ck(cb), .d(r{i}{' & e' if i in (7, 9) else ''}), .q());"
        for i in range(30)
    )
    text = _text(fixtures_dir, (_U1, many), (_U2, "assign w2 = 0;"))
    payload = _build(tmp_path, text)
    wrong = [e for e in payload["cdc_suspects"] if _verdict(e) == _BEFORE]
    assert [e["instances"] for e in wrong] == [["top.v7"], ["top.v9"]]
    (right,) = [e for e in payload["cdc_suspects"] if e not in wrong]
    assert right["occurrence_count"] == 28
    assert len(right["sources"]) == summary.MAX_CELL_SOURCES and right["source_count"] == 28
    assert payload["cdc_suspects"][-1] == right


def test_bits_of_a_bus_name_the_bus(tmp_path: Path, fixtures_dir: Path) -> None:
    """The entry says that one register feeds both (#570 is about its verdict)."""
    text = _text(
        fixtures_dir,
        ("logic a_q,", "logic [1:0] v; always_ff @(posedge ca) v <= {d, e};\n  logic a_q,"),
        (".d(a_q)", ".d(v[0])"),
        (".d(b_q & e)", ".d(v[1])"),
        _END,
    )
    (entry,) = _build(tmp_path, text)["cdc_suspects"]
    assert entry["instances"] == ["top.u1", "top.u2"]
    assert entry["sources"] == ["top.v"]


def test_only_the_cells_a_verdict_rests_on_are_split(tmp_path: Path, fixtures_dir: Path) -> None:
    """The uses of `sync2` differ, but nothing crosses into them."""
    text = _text(
        fixtures_dir,
        ("(posedge ca) a_q", "(posedge cb) a_q"),
        ("(posedge ca) b_q", "(posedge cb) b_q"),
        (
            _END[0],
            "logic c_q; always_ff @(posedge ca) c_q <= d;\n  always_ff @(posedge cb) y2 <= c_q;",
        ),
    )
    payload = _build(tmp_path, text)
    assert _rows(payload) == [("no_synchronizer", [])]
    assert payload["instance_contexts"] == []


def test_uses_that_are_all_unsafe_are_one_entry(tmp_path: Path, fixtures_dir: Path) -> None:
    """No use has a second flop: nothing to tell apart."""
    text = _text(fixtures_dir, *_one_flop("assign y1 = w1;", "assign y2 = w2;"))
    payload = _build(tmp_path, text)
    assert payload["unsynchronized_count"] == payload["cdc_suspect_count"] == 1
    assert payload["instance_contexts"] == []


def test_a_first_flop_that_feeds_two_instances(tmp_path: Path, fixtures_dir: Path) -> None:
    """Two second flops can disagree, also when they are of one module."""
    stages = "sync1 u1(.ck(cb), .d(m), .q(w1));\n  sync1 u2(.ck(cb), .d(m), .q(w2));"
    text = _text(
        fixtures_dir,
        (f"{_U1}\n  {_U2}", f"logic m;\n  always_ff @(posedge cb) m <= a_q;\n  {stages}"),
    )
    assert _rows(_build(tmp_path / "two", text)) == [("logic_in_chain", [])]
    one = text.replace(".d(m), .q(w2)", ".d(e), .q(w2)")
    assert _rows(_build(tmp_path / "one", one)) == [("n_flop", [])]


@pytest.mark.parametrize("read", ["w1", "w1 & e"])
def test_a_buffer_on_two_clocks_makes_no_crossing(
    tmp_path: Path, fixtures_dir: Path, read: str
) -> None:
    """y1 takes cb's own data through u1; ca's goes through u2, to nothing."""
    text = _text(
        fixtures_dir,
        ("(posedge ca) a_q", "(posedge cb) a_q"),
        (_U1, "buff u1(.d(a_q), .q(w1));"),
        (_U2, "buff u2(.d(b_q), .q(w2));"),
        ("y1 <= w1", f"y1 <= {read}"),
    )
    buff = "module buff(input logic d, output logic q);\n  assign q = d;\nendmodule\n"
    assert _build(tmp_path, buff + text)["cdc_suspects"] == []


# -- instances that cannot be told apart ------------------------------------------


@pytest.mark.parametrize("form", _FORMS)
def test_past_the_limit_the_strictest_verdict_holds(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)
    payload = _build(tmp_path, _text(fixtures_dir, *_FORMS[form][0]))
    assert payload["unsynchronized_count"] == payload["cdc_suspect_count"] >= 1


_RIGHT = {
    "plain": [("b_q & e", "b_q")],
    "copied": [(_U2, "logic x; assign x = b_q; sync2 u2(.ck(cb), .d(x), .q(w2));")],
    "logic-of-the-capture-clock": [
        ("b_q & e", "c_q & e"),
        ("logic a_q,", "logic c_q; always_ff @(posedge cb) c_q <= d;\n  logic a_q,"),
    ],
    "attribute": [_ATTR, ("b_q & e", "b_q")],
}


@pytest.mark.parametrize("form", _RIGHT)
def test_past_the_limit_right_uses_are_right(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)
    payload = _build(tmp_path, _text(fixtures_dir, *_RIGHT[form]))
    assert [_verdict(e) for e in payload["cdc_suspects"]] == ["n_flop"]


@pytest.mark.parametrize("wide", ["logic [1:0] {}", "logic {}"])
def test_past_the_limit_a_bus_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wide: str
) -> None:
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)
    text = f"""module sy(input logic ck, input {wide.format("d")}, output {wide.format("q")});
  {wide.format("m")};
  always_ff @(posedge ck) begin m <= d; q <= m; end
endmodule
module top(input logic ca, cb, input logic [1:0] d);
  {wide.format("a_gray")}; {wide.format("b_q")};
  always_ff @(posedge ca) a_gray <= d;
  always_ff @(posedge ca) b_q <= d;
  sy u1(.ck(cb), .d(a_gray), .q());
  sy u2(.ck(cb), .d(b_q), .q());
endmodule
"""
    (entry,) = _build(tmp_path, text)["cdc_suspects"]
    assert _verdict(entry) == ("multi_bit_n_flop" if "[" in wide else "n_flop")


def test_two_ifdef_branches_of_one_port(tmp_path: Path, fixtures_dir: Path) -> None:
    """No expansion tells the branches of one instance apart."""
    text = _text(
        fixtures_dir,
        (_U1, ""),
        (_U2, "sync2 u2(.ck(cb),\n`ifdef F\n .d(b_q & e),\n`else\n .d(a_q),\n`endif\n .q(w2));"),
    )
    assert _BEFORE in {_verdict(e) for e in _build(tmp_path, text)["cdc_suspects"]}


# -- a verdict that qualifies another ----------------------------------------------

_DATA = """module cap(input logic ck, en, d, output logic q);
  always_ff @(posedge ck) if (en) q <= d;
endmodule
"""


@pytest.mark.parametrize("limited", [False, True])
def test_data_under_a_synchronized_enable(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, limited: bool
) -> None:
    """`w1` qualifies the data in c1; `e` in c2 is no such enable."""
    if limited:
        monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)
    caps = "cap c1(.ck(cb), .en(w1), .d(b_q), .q()); cap c2(.ck(cb), .en(e), .d(b_q), .q());"
    text = _DATA + _text(fixtures_dir, (_U2, caps))
    entries = [e for e in _build(tmp_path, text)["cdc_suspects"] if e["reader_id"].count("cap.")]
    verdicts = {_verdict(e): e["instances"] for e in entries}
    if limited:
        assert "handshake" not in verdicts
    else:
        assert verdicts == {"handshake": ["top.c1"], "no_synchronizer": ["top.c2"]}


# -- random designs, against a module copy for every instance ------------------

_CELLS = {
    "sy": ("input logic ck, d, output logic q", "logic m; always_ff @(posedge ck) @FF"),
    "ff": ("input logic ck, d, output logic q", "always_ff @(posedge ck) q <= d;"),
    "bf": ("input logic ck, d, output logic q", "assign q = d;"),
    "wr": (
        "input logic ck, d, output logic q",
        "logic x; @bf b(.ck(ck), .d(d), .q(x)); @ff f(.ck(ck), .d(x), .q(q));",
    ),
}


def _design(rng: random.Random, own: bool) -> str:
    """A design that uses a few cells often; with *own*, with a module each."""
    cells: dict[str, str] = {}

    def cell(name: str, path: str) -> str:
        unique = f"z{name}_{path}" if own else f"z{name}"
        if unique not in cells:
            ports, body = _CELLS[name]
            cells[unique] = ""
            body = body.replace("@FF", "begin m <= d; q <= m; end")
            body = re.sub(r"@(\w+) (\w+)", lambda m: f"{cell(m[1], path + m[2])} {m[2]}", body)
            cells[unique] = f"module {unique}({ports});\n  {body}\nendmodule\n"
        return unique

    nets, lines = ["r0", "r1", "r2"], []
    for i in range(3):
        lines.append(f"always_ff @(posedge {rng.choice(['ca', 'ca', 'cb'])}) r{i} <= d;")
    kinds = rng.sample(sorted(_CELLS), 2)
    for i in range(6):
        a, b = rng.choice(nets), rng.choice([*nets, "e"])
        actual = rng.choice([a, a, a, f"{a} & {b}", f"~{a}"])
        port = f".ck({rng.choice(['cb', 'cb', 'cb', 'ca'])}), .d({actual}), .q(w{i})"
        lines.append(f"{cell(rng.choice(kinds), f'u{i}')} u{i}({port});")
        use = rng.choice(["", f"w{i}", f"w{i} & e"])
        if use:
            lines.append(f"always_ff @(posedge cb) z{i} <= {use};")
        nets.append(f"w{i}")
    head = "module aaa(input logic ca, cb, d, e);\n  logic " + ", ".join(nets)
    head += ", " + ", ".join(f"z{i}" for i in range(6)) + ";\n  "
    return head + "\n  ".join(lines) + "\nendmodule\n" + "".join(cells.values())


def _places(root: Path, text: str) -> set[tuple[str, str, str, str]]:
    """cell, instance, launch clock and verdict of the crossings into the cells."""
    root.mkdir()
    (root / "top.sv").write_text(text)
    run_build(root)
    graph = SqliteStore(default_db_path(root)).load()[0]
    found = set()
    for s in clocks.cdc_report(graph)[0]:
        module = graph.nodes[s.reader_id]["qualified_name"].split(".")[0]
        if module == "aaa":
            continue
        cell, _, path = module.partition("_")
        path = path or "".join((s.reader_instance or "").split(".")[1:])
        why = s.unsynchronized.reason if s.unsynchronized else ""
        verdict = s.synchronizer.kind if s.synchronizer else why
        found.add((cell, path, s.driver_domain, verdict))
    return found


def test_random_designs(tmp_path: Path) -> None:
    compared = 0
    for seed in range(30):
        shared, own = (_design(random.Random(seed), one) for one in (False, True))
        rows = _places(tmp_path / f"{seed}s", shared)
        for cell, path, clock, verdict in _places(tmp_path / f"{seed}o", own):
            here = {
                v for c, p, k, v in rows if c == cell and k == clock and (path.endswith(p) or not p)
            }
            assert verdict in here, (seed, cell, path, clock, verdict, here, shared)
            compared += 1
    assert compared > 60


# -- with bits of vectors (#632, #661) and `ifdef branches (#640) ---------------- #

_SYNC = """
module sync(input logic ck, d, output logic q);
  logic m;
  always_ff @(posedge ck) begin m <= d; q <= m; end
endmodule
"""
_BITS = "always_ff @(posedge ca) v[0] <= d; always_ff @(posedge cb) v[1] <= d;"


def _crossing(tmp_path: Path, body: str, cells: str = _SYNC) -> list[tuple[str, list[str]]]:
    ports = "input logic ca, cb, d, e, input logic [2:0] ck, output logic y"
    text = f"module top({ports});\n  logic [1:0] v, w;\n  {body}\nendmodule{cells}"
    return _rows(_build(tmp_path, text))


@pytest.mark.parametrize("other", ["v[1]", "v[1] & e"])
def test_only_the_instance_whose_bit_crosses_is_listed(tmp_path: Path, other: str) -> None:
    """`v[1]` is written on the clock that reads it, in `u2`."""
    uses = f"sync u1(.ck(cb), .d(v[0]), .q(w[0])); sync u2(.ck(cb), .d({other}), .q(w[1]));"
    assert [instances for _v, instances in _crossing(tmp_path, f"{_BITS} {uses}")] == [["top.u1"]]


def test_a_shared_buffer_keeps_the_bits_apart(tmp_path: Path) -> None:
    uses = "buf1 u1(.d(v[0]), .q(w[0])); buf1 u2(.d(v[1]), .q(w[1]));"
    cell = "\nmodule buf1(input logic d, output logic q);\n  assign q = d;\nendmodule\n"
    read = "always_ff @(posedge {}) y <= w[1];"
    assert _crossing(tmp_path / "one", f"{_BITS} {uses} {read.format('cb')}", cell) == []
    assert len(_crossing(tmp_path / "two", f"{_BITS} {uses} {read.format('ca')}", cell)) == 1


@pytest.mark.parametrize(
    "right",
    [
        "sync u1[1:0](.ck(ck[1]), .d(v), .q(w));",
        "genvar i; for (i = 0; i < 2; i++) begin : g\n"
        "    sync u1(.ck(ck[1]), .d(v[i]), .q(w[i]));\n  end",
        "sync u1(.ck(ck[1]), .d(a), .q(w[0]));",
    ],
)
def test_on_a_bit_of_a_clock_vector(tmp_path: Path, right: str) -> None:
    """Both uses are on `ck[1]`: no other clock splits the cell."""
    data = "logic a; always_ff @(posedge ck[0]) begin v <= {d, e}; a <= d; end"
    wrong = "sync u2(.ck(ck[1]), .d(a & e), .q(y));"
    rows = _crossing(tmp_path, f"{data}\n  {right}\n  {wrong}")
    # `u1` takes one bit in the last case, both bits of `v` in the others (#570).
    kind = "n_flop" if ".d(a)" in right else "multi_bit_n_flop"
    assert [verdict for verdict, _i in rows] == [_BEFORE, kind]
    assert rows[0][1] == ["top.u2"]
    assert all("u1" in path for path in rows[1][1])


_BRANCHES = "sync u2(.ck(cb),\n`ifdef X\n .d({}),\n`else\n .d({}),\n`endif\n .q(y));"


def test_a_net_that_one_branch_has_in_logic(tmp_path: Path) -> None:
    """Both branches have `a`, so no compile tells them apart: the strictest
    verdict holds for the port, and none is stricter in front of it."""
    data = "logic a, b; always_ff @(posedge ca) a <= d;"
    one = f"{data} {_BRANCHES.format('a', 'a & e')}"
    assert _crossing(tmp_path / "one", one) == [(_BEFORE, ["top.u2"])]
    # `b` is behind the second flop, whatever follows it.
    for branches in (("b", "b & e"), ("b & e", "b")):
        two = f"{data} own u1(.ck(cb), .d(a), .q(b)); {_BRANCHES.format(*branches)}"
        cells = _SYNC.replace("module sync", "module own") + _SYNC
        assert _crossing(tmp_path / f"{len(branches[0])}", two, cells) == [("n_flop", [])]


# -- in generate blocks whose nets and instances have the same names (#476) ------- #


def test_like_named_uses_in_blocks(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(tmp_path, _text(fixtures_dir, name="blocks.sv"))
    rows = {(_verdict(e), e.get("only_with"), *e["instances"]) for e in payload["cdc_suspects"]}
    assert rows == {
        (_BEFORE, None, "blocks.hh.u"),
        ("n_flop", None, "blocks.gg.u", "blocks.lp[*].u", "blocks.mm.u"),
        # The net `a_q` that the branch declares hides the one outside.
        (_BEFORE, "X", "blocks.mm.u"),
    }
    (right,) = [e for e in payload["cdc_suspects"] if _verdict(e) == "n_flop"]
    # Three nets, each with its block.
    assert right["sources"] == ["blocks.a_q", "blocks.gg.a_q", "blocks.lp[*].a_q"]


@pytest.mark.parametrize("wrong", ["gg", "hh"])
def test_like_named_vectors_and_clocks_in_blocks(tmp_path: Path, wrong: str) -> None:
    """Bit 0 crosses in `gg`, bit 1 in `hh`; both on bit 1 of the block's own `k`."""
    body = ""
    for block, clocks_ in (("gg", ("ca", "cb")), ("hh", ("cb", "ca"))):
        logic = " & e" if block == wrong else ""
        writes = " ".join(
            f"always_ff @(posedge {ck}) v[{bit}] <= d;" for bit, ck in enumerate(clocks_)
        )
        uses = " ".join(
            f"sync u{bit}(.ck(k[1]), .d(v[{bit}]{logic}), .q(o[{bit}]));" for bit in (0, 1)
        )
        body += (
            f"for (genvar i = 0; i < 1; i++) begin : {block}\n"
            f"  logic [1:0] v, o, k; assign k = {{cb, ca}}; {writes} {uses}\nend\n"
        )
    rows = _crossing(tmp_path, body)
    assert {path for _v, paths in rows for path in paths} == {"top.gg[*].u0", "top.hh[*].u1"}
    assert (_BEFORE, [f"top.{wrong}[*].u{int(wrong == 'hh')}"]) in rows


def test_blocks_past_the_limit(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The uses are not told apart, so none reads as safe."""
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 2)
    payload = _build(tmp_path, _text(fixtures_dir, name="blocks.sv"))
    assert {_verdict(e) for e in payload["cdc_suspects"]} == {_BEFORE}
