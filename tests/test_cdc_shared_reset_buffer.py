"""One module with an instance on a reset and another on data (#651).

A net that is a reset in one instance of a module and data in another is told
apart per instance, so the limit on what a reset net takes in (#213) does not
hide a crossing of the data.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, rdc, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_FIXTURE = "cdc_shared_reset_buffer"
_LOGIC = "assign x = a_q & e;"
_RESET = "bf u1(.i(r_q), .o(rb));"
_DATA = "bf u2(.i(x), .o(w));"
_READ = "q <= w;"
_FLOP = "or negedge rb) if (!rb) z <= 0; else z <= e;"
_BUFFER = "module bf(input logic i, output logic o);\n  assign o = i;\nendmodule\n"
_SDC = (
    "create_clock -name A -period 5 [get_ports ca]\ncreate_clock -name B -period 7 [get_ports cb]\n"
)
#: launching register, capturing register, verdict
_Row = tuple[str, str, str]


def _build(
    root: Path, text: str, sdc: str = "", name: str = "top.sv"
) -> tuple[list[_Row], dict[str, Any], Any]:
    """The crossings from ca to cb, the payload, on which both builders and the
    database agree, and the graph."""
    root.mkdir(exist_ok=True)
    (root / name).write_text(text)
    (root / "top.sdc").write_text(_SDC + sdc)
    run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload: dict[str, Any] = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    drives = {
        u: sorted(
            graph.nodes[n]["name"] for _u, n, d in graph.out_edges(u, data=True) if _drives(d)
        )
        for u, node in graph.nodes(data=True)
        if node["kind"].value == "process"
    }

    def register(node: str) -> str:
        return ",".join(drives[clocks.base_id(node)])

    rows = []
    for s in clocks.cdc_report(graph)[0]:
        assert s.driver_domain != s.reader_domain
        verdict = s.synchronizer.kind if s.synchronizer else ""
        if s.unsynchronized:
            verdict = s.unsynchronized.reason
        if not s.declared_safe:
            rows.append((register(s.driver_id), register(s.reader_id), verdict))
    return sorted(rows), payload, graph


def _drives(data: dict[str, Any]) -> bool:
    return bool(data["kind"].value == "drives")


def _text(fixtures_dir: Path, *edits: tuple[str, str], name: str = "top.sv") -> str:
    text = (fixtures_dir / _FIXTURE / name).read_text()
    for old, new in edits:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text


def _own_module(text: str) -> str:
    """*text* with a module of its own for the instance on the reset."""
    return _BUFFER.replace("bf(", "bf2(") + text.replace("bf u1", "bf2 u1")


_BEFORE = "logic_before_sync"
_FORMS: dict[str, tuple[list[tuple[str, str]], str]] = {
    "as-filed": ([], _BEFORE),
    "two-levels": ([(_LOGIC, "logic y; assign y = a_q & e; assign x = y & f;")], _BEFORE),
    "always-comb": ([(_LOGIC, "always_comb x = a_q & e;")], _BEFORE),
    "one-level-down": ([(_DATA, "mid u2(.i(x), .o(w));")], _BEFORE),
    "reset-one-level-down": ([(_RESET, "mid u1(.i(r_q), .o(rb));")], _BEFORE),
    "reset-from-a-port": ([(_RESET, "bf u1(.i(f), .o(rb));")], _BEFORE),
    "logic-behind": ([(_READ, "q <= w & f;")], "logic_in_chain"),
    "register-itself": ([(_DATA, "bf u2(.i(a_q), .o(w));")], "no_synchronizer"),
    "expression": ([(_DATA, "bf u2(.i(a_q & ~e), .o(w));")], _BEFORE),
    "from-a-bit": (
        [(_DATA, "logic [1:0] v; assign v[0] = x; bf u2(.i(v[0]), .o(w));")],
        _BEFORE,
    ),
    "to-a-bit": ([(_DATA, "logic [1:0] v; bf u2(.i(x), .o(v[1])); assign w = v[1];")], _BEFORE),
}


@pytest.mark.parametrize("form", _FORMS)
def test_data_through_the_module_of_a_reset(tmp_path: Path, fixtures_dir: Path, form: str) -> None:
    edits, verdict = _FORMS[form]
    text = _text(fixtures_dir, *edits)
    rows, payload, _graph = _build(tmp_path / "shared", text)
    assert rows == [("a_q", "q", verdict)]  # and none into the flop on the reset
    assert payload["cdc_analysis"] == "complete"
    assert rows == _build(tmp_path / "own", _own_module(text))[0]


@pytest.mark.parametrize(
    "edits",
    [
        [(_RESET, "assign rb = r_q;")],
        [(_FLOP, ") z <= e;")],
        [("logic a_q", "logic ck, a_q"), (_RESET, "bf u1(.i(cb), .o(ck)); assign rb = r_q;")],
    ],
    ids=["no-buffer-on-the-reset", "no-reset", "a-clock"],
)
def test_as_before(tmp_path: Path, fixtures_dir: Path, edits: list[tuple[str, str]]) -> None:
    rows, _payload, _graph = _build(tmp_path, _text(fixtures_dir, *edits))
    assert rows == [("a_q", "q", _BEFORE)]


_VHDL = {
    "as-filed": [],
    "two-levels": [
        ("  x <= a_q and e;", "  y <= a_q and e;\n  x <= y and f;"),
        ("rst_b, x", "rst_b, y, x"),
    ],
    "one-level-down": [("u2 : entity work.bf", "u2 : entity work.mid")],
    "reset-from-a-port": [("i => r_q", "i => f")],
    "logic-behind": [("q <= w;", "q <= w and f;")],
    "register-itself": [("i => x", "i => a_q")],
}


@pytest.mark.parametrize("form", _VHDL)
def test_in_vhdl(tmp_path: Path, fixtures_dir: Path, form: str) -> None:
    text = _text(fixtures_dir, *_VHDL[form], name="top.vhd")
    rows, _payload, _graph = _build(tmp_path, text, name="top.vhd")
    assert [row[:2] for row in rows] == [("a_q", "q")]


_OB = """module ob(input logic ck, i, output logic o, r);
  assign o = i;
  always_ff @(posedge ck) r <= o;
endmodule
"""


def test_an_output_left_open(tmp_path: Path, fixtures_dir: Path) -> None:
    """`o` is a reset in u1; in u2 only `ob` itself reads it."""
    text = _OB + _text(
        fixtures_dir,
        (_RESET, "ob u1(.ck(cb), .i(r_q), .o(rb), .r());"),
        (_DATA, "ob u2(.ck(cb), .i(x), .o(), .r(w));"),
    )
    assert ("a_q", "r", _BEFORE) in _build(tmp_path, text)[0]


def test_data_under_another_top(tmp_path: Path, fixtures_dir: Path) -> None:
    text = _text(fixtures_dir, (_DATA, "assign w = e;"))
    other = """module other(input logic ca, cb, d, e, output logic p);
  logic b_q, x, w;
  always_ff @(posedge ca) b_q <= d;
  assign x = b_q & e;
  bf u(.i(x), .o(w));
  always_ff @(posedge cb) p <= w;
endmodule
"""
    assert _build(tmp_path, text + other)[0] == [("b_q", "p", _BEFORE)]


def test_two_ifdef_branches_of_one_port(tmp_path: Path, fixtures_dir: Path) -> None:
    """No expansion tells `rb` from `w` here, but each choice is analysed by itself
    (#639): in none of them are the two one net, and the crossing is listed."""
    text = _text(
        fixtures_dir,
        (_RESET, ""),
        (_DATA, "bf u2(.i(x),\n`ifdef F\n .o(rb)\n`else\n .o(w)\n`endif\n);"),
    )
    rows, payload, graph = _build(tmp_path, text)
    assert ("a_q", "q", _BEFORE) in rows
    assert payload["ifdef_compiles"] == ["F"]
    compiles = clocks.graph_compiles(graph)
    for taken in (compiles.default, *compiles.others):
        assert not clocks.clock_view(graph, taken=taken).reset_data


def _limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)


@pytest.mark.parametrize("form", _FORMS)
def test_past_the_limit_the_crossing_is_listed(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    _limit(monkeypatch)
    rows, _payload, graph = _build(tmp_path, _text(fixtures_dir, *_FORMS[form][0]))
    assert ("a_q", "q") in [row[:2] for row in rows]
    assert clocks.clock_view(graph).reset_data


def test_past_the_limit_beside_an_expanded_module(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`bf` has too many instances, `ck2` with its two clocks has not."""
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 2)
    text = _text(
        fixtures_dir,
        (_RESET, _RESET + " bf u3(.i(d), .o()); ck2 u4(.c(ca), .p(e)); ck2 u5(.c(cb), .p(f));"),
    )
    text += (
        "module ck2(input logic c, p);\n  logic s;\n  always_ff @(posedge c) s <= p;\nendmodule\n"
    )
    rows, _payload, graph = _build(tmp_path, text)
    view = clocks.clock_view(graph)
    assert view.contexts is not None and view.reset_data
    assert ("a_q", "q", _BEFORE) in rows


# -- the reset tree stays out --------------------------------------------------


@pytest.mark.parametrize("limited", [False, True])
def test_two_resets_through_one_module(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, limited: bool
) -> None:
    """Both instances are on a reset: a register that gets there through two
    processes is no data crossing, and the module is not split."""
    if limited:
        _limit(monkeypatch)
    text = _text(
        fixtures_dir,
        (_RESET, "bf u1(.i(x), .o(rb));"),
        (_DATA, "bf u2(.i(r_q), .o(w));"),
        ("(posedge cb) q <= w;", "(posedge cb or negedge w) if (!w) q <= 0; else q <= e;"),
        ("  bf b(.i(i), .o(o));\n", ""),  # `mid`, a top of its own, has no reset there
    )
    rows, payload, graph = _build(tmp_path, text)
    assert rows == []
    assert payload["rdc_count"] == 1  # the reset-domain view has it
    view = clocks.clock_view(graph)
    assert view.contexts is None and not view.reset_data


def test_the_reset_instance_keeps_the_limit(tmp_path: Path, fixtures_dir: Path) -> None:
    text = _text(fixtures_dir, (_RESET, "bf u1(.i(x), .o(rb));"), (_DATA, "bf u2(.i(e), .o(w));"))
    rows, payload, _graph = _build(tmp_path, text)
    assert rows == []
    assert payload["rdc_count"] == 1


def test_a_reset_nothing_launches_is_not_split(tmp_path: Path, fixtures_dir: Path) -> None:
    """A second testbench takes the reset input for no reset: no crossing can
    be hidden there, and the design is not analysed once more for it."""
    text = _text(
        fixtures_dir,
        ("output logic q, z);", "rn, output logic q, z);"),
        (_RESET, "assign rb = rn & f;"),
    )
    ports = ".ca(ca), .cb(cb), .d(d), .e(e), .f(f)"
    flop = "logic s; always_ff @(posedge ca or negedge n0) if (!n0) s <= 0; else s <= d;"
    tbs = "".join(
        f"module tb{i}(input logic ca, cb, d, e, f, n{i});\n"
        f"  top dut({ports}, .rn(n{i}), .q(), .z());\n  {more}\nendmodule\n"
        for i, more in enumerate((flop, ""))
    )
    rows, _payload, graph = _build(tmp_path, text + tbs)
    assert rows == [("a_q", "q", _BEFORE)]
    assert clocks.clock_view(graph).contexts is None


# -- what else reads the reset nets --------------------------------------------


def test_a_false_path_from_another_register(tmp_path: Path, fixtures_dir: Path) -> None:
    """`r_q`, on the reset, and `b_q` say nothing of `a_q` in `w`."""
    text = _text(
        fixtures_dir,
        ("logic a_q", "logic b_q; always_ff @(posedge ca) b_q <= f;\n  logic a_q"),
        (_LOGIC, "assign x = a_q ^ b_q;"),
    )
    sdc = "set_false_path -from [get_cells b_q_reg]\n"
    rows, payload, _graph = _build(tmp_path / "one", text, sdc)
    assert rows == [("a_q", "q", _BEFORE)]
    (entry,) = payload["cdc_suspects"]
    assert len(entry["waived_launchers"]) == 1
    sdc += "set_false_path -from [get_cells a_q_reg]\n"
    rows, payload, _graph = _build(tmp_path / "both", text, sdc)
    assert rows == []
    assert payload["cdc_suppressed_count"] == 1


def test_the_reset_domain_view_tells_them_apart(tmp_path: Path, fixtures_dir: Path) -> None:
    """`a_q` does not launch `rb`, though both come out of an inverting `bf`."""
    text = _text(
        fixtures_dir,
        ("  assign o = i;", "  assign o = ~i;"),
        (_DATA, "logic [1:0] v; bf u2(.i(x), .o(v[1])); assign w = v[1];"),
    )
    rows, payload, _graph = _build(tmp_path, text)
    assert rows == [("a_q", "q", _BEFORE)]
    assert not payload.get("rdc_count")


def test_formals_joined_by_a_copy() -> None:
    """`assign o = p;` in `m`: u1 binds `o` to the reset `r`, so `p` and `s` are
    that reset, too; in u2 `o` and `p` are data."""
    bindings = [
        ("u1", "m.o", "r", 1.0),
        ("u1", "m.p", "s", 1.0),
        ("u2", "m.o", "w", 1.0),
        ("u2", "m.p", "v", 1.0),
        ("k1", "n.i", "s", 1.0),
        ("k2", "n.i", "v", 1.0),
    ]
    found, opened = clocks.reset_data_formals(bindings, [("m.o", "m.p")], ["r"])
    assert found == ["m.o", "m.p", "n.i"]
    assert opened == []
    assert clocks.reset_data_formals(bindings, [], ["m.o"])[0] == []


# -- random designs, against a module copy for every instance ------------------

_CELLS = {
    "bf": ("input logic i, output logic o", "assign o = i;"),
    "iv": ("input logic i, output logic o", "always_comb o = ~i;"),
    "md": ("input logic i, output logic o", "logic m; @bf b(.i(i), .o(m)); @bf c(.i(m), .o(o));"),
}


def _design(rng: random.Random, own: bool) -> tuple[str, str]:
    """A design with resets and data through the same few cells; with *own*,
    the same one with a module per instance."""
    cells: dict[str, str] = {}

    def cell(name: str, path: str) -> str:
        unique = f"{name}_{path}" if own else name
        if unique not in cells:
            ports, body = _CELLS[name]
            cells[unique] = ""
            body = re.sub(r"@(\w+) (\w+)", lambda m: f"{cell(m[1], path + m[2])} {m[2]}", body)
            cells[unique] = f"module {unique}({ports});\n  {body}\nendmodule\n"
        return unique

    regs = [f"r{i}" for i in range(4)]
    nets, lines = list(regs), []
    kinds = rng.sample(sorted(_CELLS), 2)
    for i in range(6):
        a, b = rng.choice(nets), rng.choice([*nets, "e"])
        if rng.random() < 0.4:
            lines.append(f"assign w{i} = {a} & {b};")
        else:
            actual = rng.choice([a, a, f"{a} ^ {b}"])
            lines.append(f"{cell(rng.choice(kinds), f'u{i}')} u{i}(.i({actual}), .o(w{i}));")
        nets.append(f"w{i}")
    for i, reg in enumerate(regs):
        lines.append(f"always_ff @(posedge {'ca' if i % 2 else 'cb'}) {reg} <= {rng.choice(nets)};")
    for i, net in enumerate(rng.sample(nets[4:], 2)):
        lines.append(
            f"always_ff @(posedge {rng.choice(['ca', 'cb'])} or negedge {net})"
            f" if (!{net}) z{i} <= 0; else z{i} <= {rng.choice(nets)};"
        )
    sdc = rng.choice(
        [
            "",
            f"set_false_path -from [get_cells {rng.choice(regs)}_reg]\n",
            f"set_false_path -through [get_nets {rng.choice(nets)}]\n",
            "set_clock_groups -asynchronous -group A -group B\n",
        ]
    )
    text = "module top(input logic ca, cb, e, output logic z0, z1);\n  logic " + ", ".join(nets)
    return "".join(cells.values()) + text + ";\n  " + "\n  ".join(lines) + "\nendmodule\n", sdc


def test_random_designs(tmp_path: Path) -> None:
    hidden_before = 0
    for seed in range(40):
        (shared, sdc), (own, _sdc) = (_design(random.Random(seed), own) for own in (False, True))
        rows, _payload, graph = _build(tmp_path / f"{seed}s", shared, sdc)
        want = _build(tmp_path / f"{seed}o", own, sdc)[0]
        assert {row[1] for row in want} <= {row[1] for row in rows}, shared + sdc
        view = clocks.clock_view(graph)
        assert not view.reset_data
        hidden_before += view.contexts is not None
    assert hidden_before >= 15


def test_the_rdc_view_is_split_alike(tmp_path: Path, fixtures_dir: Path) -> None:
    """No crossing is left to a report that does not have it."""
    graph = _build(tmp_path, _text(fixtures_dir))[2]
    contexts = clocks.clock_view(graph).contexts
    assert contexts is not None
    edges = [
        [(u, v) for u, v, d in graph.edges(data=True) if d["kind"].value == kind]
        for kind in ("clocked_by", "resets")
    ]
    view = rdc.rdc_view(
        clocks.alias_bindings(graph), edges[0], edges[1], lambda: clocks.GraphHierarchy(graph)
    )
    assert view.contexts is not None and view.contexts.paths == contexts.paths
