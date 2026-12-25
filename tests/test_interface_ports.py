"""A net of an interface that a unit names through a port, ``b.q`` (#572).

The port had no direction and ``q`` was dropped, so what crossed was not listed.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_IF = (
    "interface bif(input logic ck);\n  logic q, r; logic [3:0] w; parameter P = 1;\n"
    "  modport m(output q, w, input r, ck);\n"
    "  modport s(input q, w, ck, .x(q), .y(w[2]), .z({q, r}));\n"
    "  function logic f(); return 1; endfunction\nendinterface\n"
)
_SRC = (
    "module src(input logic c, d, {});\n"
    "  always_ff @(posedge c) begin b.q <= d; b.w <= {{4{{d}}}}; end\nendmodule\n"
)
_DST = (
    "module dst(input logic c, {}, output logic o); logic m, n;\n"
    "  {}always_ff @(posedge c) begin {} end\nendmodule\n"
)
_MID = "module mid(input logic c, {}, output logic o); dst z(.c, .b({}), .o); endmodule\n"
_BUS = "bif bus(.ck(ca)); src a(.c(ca), .d, .b(bus));\n"
_Z = "dst z(.c(cb), .b(bus), .o(s));\n"
_ONE, _TWO = "o <= {};", "m <= {}; o <= m;"
_BARE, _SYNC, _MANY = "no_synchronizer", "n_flop", "multi_bit_n_flop"


def _dst(port: str, body: str, before: str = "") -> str:
    return _DST.format(port, before, body)


def _top(body: str) -> str:
    return f"module top(input logic ca, cb, d, output logic s, t);\n{body}endmodule\n"


def _design(port: str, body: str, top: str = _BUS + _Z) -> str:
    return _IF + _SRC.format("bif b") + _dst(port, body) + _top(top)


def _payload(root: Path, text: str) -> tuple[Any, dict[str, Any], list[str]]:
    (root / "t.sv").write_text(text)
    report = run_build(root)
    assert report.parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return graph, payload, report.warnings


def _rows(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """``(net, verdict)`` per crossing."""
    return sorted(
        (e["signal_name"], e["synchronizer"]["kind"] if e["synchronizer"] else e["why"])
        for e in payload["cdc_suspects"]
    )


_CASES = {
    "port": (("q", _BARE), _design("bif b", _ONE.format("b.q"))),
    "modport_in_the_port": (("q", _BARE), _design("bif.s b", _ONE.format("b.q"))),
    "modport_in_the_connection": (
        ("q", _BARE),
        _design("bif b", _ONE.format("b.q"), (_BUS + _Z).replace("(bus)", "(bus.m)", 1)),
    ),
    "modport_in_both": (
        ("q", _BARE),
        _design("bif.s b", _ONE.format("b.x"), _BUS + _Z.replace("(bus)", "(bus.s)")),
    ),
    "generic": (("q", _BARE), _design("interface b", _ONE.format("b.q"))),
    "generic_modport": (("q", _BARE), _design("interface.s b", _ONE.format("b.x"))),
    "type_of_the_port_before": (
        ("q", _BARE),
        _design("bif.s a, b", _ONE.format("b.q"), _BUS + _Z.replace(".b(", ".a(bus), .b(")),
    ),
    "by_position": (
        ("q", _BARE),
        _design(
            "bif b", _ONE.format("b.q"), "bif bus(ca); src a(ca, d, bus); dst z(cb, bus, s);\n"
        ),
    ),
    "wildcard": (
        ("q", _BARE),
        _design(
            "bif b",
            _ONE.format("b.q"),
            "logic c, o; bif b(.ck(ca)); src a(.c(ca), .d, .b); assign c = cb; dst z(.*);\n",
        ),
    ),
    "non_ansi": (
        ("q", _BARE),
        _IF + _SRC.format("bif b") + "module dst(c, b, o); input c; bif b; output reg o;\n"
        "always @(posedge c) o <= b.q; endmodule\n" + _top(_BUS + _Z),
    ),
    "non_ansi_modport": (
        ("q", _BARE),
        _IF + _SRC.format("bif b") + "module dst(c, b, o); input c; bif.s b; output reg o;\n"
        "always @(posedge c) o <= b.x; endmodule\n" + _top(_BUS + _Z),
    ),
    "handed_on": (
        ("q", _BARE),
        _design("bif b", _ONE.format("b.q"), _BUS + "mid z(.c(cb), .bb(bus), .o(s));\n")
        + _MID.format("bif bb", "bb"),
    ),
    "handed_on_as_a_modport": (
        ("q", _BARE),
        _design("bif.s b", _ONE.format("b.x"), _BUS + "mid z(.c(cb), .bb(bus), .o(s));\n")
        + _MID.format("bif bb", "bb.s"),
    ),
    "handed_on_from_a_modport": (
        ("q", _BARE),
        _design("bif.s b", _ONE.format("b.x"), _BUS + "mid z(.c(cb), .bb(bus.s), .o(s));\n")
        + _MID.format("interface.s bb", "bb"),
    ),
    "array": (
        ("q", _BARE),
        _design(
            "bif b[2]",
            _ONE.format("b[1].q"),
            "bif bus[2](.ck(ca)); src a(.c(ca), .d, .b(bus[1]));\n" + _Z,
        ),
    ),
    "element_of_an_array": (
        ("q", _SYNC),
        _design(
            "bif.s b",
            _TWO.format("b.q"),
            "bif bus[2](.ck(ca)); src a(.c(ca), .d, .b(bus[1]));\n"
            + _Z.replace("(bus)", "(bus[1])"),
        ),
    ),
    "in_a_generate_block": (
        ("q", _BARE),
        _design(
            "bif b",
            _ONE.format("b.q"),
            "if (1) begin : g " + _BUS + "end\n" + _Z.replace("(bus)", "(g.bus)"),
        ),
    ),
    "synchronizer": (("q", _SYNC), _design("bif b", _TWO.format("b.q"))),
    "wide": (("w", _MANY), _design("bif b", _TWO.format("b.w"))),
    "modport_expression": (("q", _SYNC), _design("bif.s b", _TWO.format("b.x"))),
    "modport_expression_of_a_part": (("w", _MANY), _design("bif.s b", _TWO.format("b.y"))),
    "modport_expression_of_two": (("q", _BARE), _design("bif.s b", _ONE.format("b.z"))),
    "logic": (
        ("q", "logic_in_chain"),
        _design("bif b", _TWO.format("b.q & d_").replace("d_", "c")),
    ),
    "in_an_assign": (
        ("n", _SYNC),
        _IF
        + _SRC.format("bif b")
        + _dst("bif b", _TWO.format("n"), "assign n = b.q; ")
        + _top(_BUS + _Z),
    ),
    "on_a_port": (
        ("i", _BARE),
        _IF
        + _SRC.format("bif b")
        + "module leaf(input logic c, i, output logic o); always_ff @(posedge c) o <= i;\n"
        "endmodule\nmodule dst(input logic c, bif b, output logic o); leaf l(.c, .i(b.q), .o);\n"
        "endmodule\n" + _top(_BUS + _Z),
    ),
    "written_by_an_assign": (
        ("q", _SYNC),
        _IF + "module src(input logic c, d, bif.m b); logic h; always_ff @(posedge c) h <= d;\n"
        "assign b.q = h; endmodule\n" + _dst("bif b", _TWO.format("b.q")) + _top(_BUS + _Z),
    ),
    "clock": (
        ("i", _BARE),
        _IF
        + "module dst(bif b, input logic i, output logic o); always_ff @(posedge b.ck) o <= i;\n"
        "endmodule\n"
        + _top(
            "logic k; always_ff @(posedge cb) k <= d; bif bus(.ck(ca));\n"
            "dst z(.b(bus), .i(k), .o(s));\n"
        ),
    ),
    "reset": (
        ("q", _BARE),
        _IF + _SRC.format("bif b") + "module dst(input logic c, bif b, output logic o);\n"
        "always_ff @(posedge c or negedge b.q) if (!b.q) o <= 0; else o <= 1; endmodule\n"
        + _top(_BUS + _Z),
    ),
    "seen_from_outside": (
        ("q", _BARE),
        _IF + _SRC.format("bif b") + _top(_BUS + "always_ff @(posedge cb) s <= a.b.q;\n"),
    ),
    "interface_in_an_interface": (
        ("q", _BARE),
        _IF
        + _SRC.format("bif b")
        + "interface wrap(input logic ck); bif i(.ck(ck)); endinterface\n"
        + _dst("wrap b", _ONE.format("b.i.q"))
        + _top("wrap bus(.ck(ca)); src a(.c(ca), .d, .b(bus.i));\n" + _Z),
    ),
    "interface_with_an_interface_port": (
        ("q", _BARE),
        _IF
        + _SRC.format("bif b")
        + "interface wrap(bif i); endinterface\n"
        + _dst("wrap b", _ONE.format("b.i.q"))
        + _top(_BUS + "wrap w(.i(bus));\n" + _Z.replace("(bus)", "(w)")),
    ),
}


@pytest.mark.parametrize("name", _CASES)
def test_a_net_through_an_interface_port(tmp_path: Path, name: str) -> None:
    row, text = _CASES[name]
    _graph, payload, warnings = _payload(tmp_path, text)
    assert _rows(payload) == [row]
    assert not warnings


@pytest.mark.parametrize("name", [n for n in _CASES if n != "clock"])
def test_no_row_within_one_clock(tmp_path: Path, name: str) -> None:
    text = _CASES[name][1].replace("cb", "ca").replace("input logic ca, ca", "input logic ca")
    _graph, payload, warnings = _payload(tmp_path, text)
    assert not payload["cdc_suspects"] and not warnings


@pytest.mark.parametrize("handed_on", [False, True])
def test_each_instance_of_an_interface_is_its_own(tmp_path: Path, handed_on: bool) -> None:
    """Two buses of one interface: only what is on the first one crosses."""
    unit, port = ("mid", "bb") if handed_on else ("dst", "b")
    text = _design(
        "bif b",
        _ONE.format("b.q"),
        _BUS + "bif two(.ck(ca)); src e(.c(cb), .d, .b(two));\n"
        f"{unit} z(.c(cb), .{port}(bus), .o(s)); {unit} y(.c(cb), .{port}(two), .o(t));\n",
    ) + _MID.format("bif bb", "bb")
    _graph, payload, _warnings = _payload(tmp_path, text)
    (entry,) = payload["cdc_suspects"]
    assert _rows(payload) == [("q", _BARE)]
    # The unit with the register, or the one that writes it: as with plain ports.
    assert entry["instances"] == ["top.a" if handed_on else "top.z"]


def test_what_is_no_net_gives_no_warning(tmp_path: Path) -> None:
    text = _design("bif b", _ONE.format("b.P & b.f()"))
    _graph, payload, warnings = _payload(tmp_path, text)
    assert not payload["cdc_suspects"] and not warnings


def test_a_net_that_the_interface_lacks(tmp_path: Path) -> None:
    text = _design("bif b", _ONE.format("b.zz"))
    _graph, payload, warnings = _payload(tmp_path, text)
    assert not payload["cdc_suspects"]
    assert ["`b.zz` in `dst`: no such net" in w for w in warnings] == [True]


@pytest.mark.parametrize("port", ["bif b", "bif.s b", "interface b"])
def test_a_unit_that_nothing_instantiates(tmp_path: Path, port: str) -> None:
    text = _IF + _dst(port, _ONE.format("b.q"))
    _graph, payload, warnings = _payload(tmp_path, text)
    assert not payload["cdc_suspects"] and not warnings


@pytest.mark.parametrize(
    "header", ["req_t b, input logic c", "input req_t a, req_t b, input logic c"]
)
@pytest.mark.parametrize("known", [True, False])
def test_a_port_of_a_struct_is_none(tmp_path: Path, header: str, known: bool) -> None:
    """Its members are no nets of their own."""
    struct = "typedef struct packed {logic a; logic e;} req_t;\n" if known else ""
    rows = []
    for text in (
        header,
        header.replace("req_t b", "input req_t b").replace("t a, input", "t a, input"),
    ):
        _graph, payload, warnings = _payload(
            tmp_path,
            f"{struct}module dst({text}, output logic o); always_ff @(posedge c) o <= b.a;\n"
            "endmodule\nmodule top(input logic ca, cb, d, output logic s); logic [1:0] x;\n"
            "always_ff @(posedge ca) x <= {2{d}}; dst z(.c(cb), .b(x), .o(s)); endmodule\n",
        )
        assert not warnings
        rows.append(_rows(payload))
    # The first port of a list has no direction of its own to go by, as before.
    assert rows == ([[], rows[1]] if header.startswith("req_t") else [rows[1], rows[1]])
    assert rows[1] == [("b", _BARE)]


def test_an_instance_in_an_interface_is_in_the_graph(tmp_path: Path) -> None:
    text = _CASES["interface_in_an_interface"][1]
    graph, _payload_, _warnings = _payload(tmp_path, text)
    names = {d["name"] for _n, d in graph.nodes(data=True) if d["kind"] is NodeKind.INSTANCE}
    assert names == {"i", "bus", "a", "z"}


# -- random designs --------------------------------------------------------------------

_SIGNALS = ("q0", "q1", "q2")


def _random(rng: random.Random) -> tuple[str, list[str]]:
    """A tree of units that hand interfaces on, and the registers that a crossing ends
    at, by an elaboration of its own."""
    lines = [
        "interface bif(input logic ck); logic q0, q1, q2;",
        " modport m(inout q0, q1, q2, input ck);",
        " modport e(inout .x0(q0), .x1(q1), .x2(q2)); endinterface",
    ]
    types = ("bif", "bif.m", "bif.e", "interface", "interface.m", "interface.e")
    units: list[dict[str, Any]] = []
    count = rng.randint(2, 4)
    serial = 0
    for at in range(count):
        ports = {f"b{k}": rng.choice(types) for k in range(rng.randint(1, 2) if at else 0)}
        held = {f"l{k}": rng.randint(0, 1) for k in range(rng.randint(0, 1) if at else 2)}
        units.append({"ports": ports, "held": held, "uses": [], "insts": []})
    for at, unit in enumerate(units):
        views = {**{p: t.partition(".")[2] for p, t in unit["ports"].items()}}
        views.update(dict.fromkeys(unit["held"], ""))
        for _ in range(rng.randint(1, 3)):
            bus, writes = rng.choice(sorted(views)), rng.random() < 0.5
            unit["uses"].append((bus, rng.choice(_SIGNALS), rng.randint(0, 1), writes, serial))
            serial += 1
        for below in range(at + 1, count):
            for _ in range(rng.randint(0 if below > at + 1 else 1, 2)):
                given = {}
                for port, kind in units[below]["ports"].items():
                    view = kind.partition(".")[2]
                    fits = [b for b in sorted(views) if views[b] in ("", view)]
                    if fits:
                        bus = rng.choice(fits)
                        said = view if view and not views[bus] and rng.random() < 0.3 else ""
                        given[port] = (bus, said)
                if len(given) == len(units[below]["ports"]):
                    unit["insts"].append((below, given, rng.random() < 0.4))
        head = "".join(f", {t} {p}" for p, t in unit["ports"].items())
        lines.append(f"module m{at}(input logic c0, c1, d{head});")
        lines += [f" bif {bus}(.ck(c{ck}));" for bus, ck in unit["held"].items()]
        for bus, signal, ck, writes, label in unit["uses"]:
            name = f"{bus}.{'x' + signal[1] if views[bus] == 'e' else signal}"
            left, right = (name, "d") if writes else (f"r{label}", name)
            lines.append(f" {'' if writes else f'logic r{label}; '}always_ff @(posedge c{ck})")
            lines.append(f"  {left} <= {right};")
        for number, (below, given, turned) in enumerate(unit["insts"]):
            clocks = "c1, c0" if turned else "c0, c1"
            nets = "".join(f", {b}.{said}" if said else f", {b}" for b, said in given.values())
            lines.append(f" m{below} u{number}({clocks}, d{nets});")
        lines.append("endmodule")

    writers: dict[tuple[int, str], set[int]] = {}
    readers: list[tuple[int, str, int, str]] = []
    made = iter(range(10**6))

    def elaborate(at: int, clocks: tuple[int, int], buses: dict[str, int]) -> None:
        unit = units[at]
        buses = {**buses, **{bus: next(made) for bus in unit["held"]}}
        for bus, signal, ck, writes, label in unit["uses"]:
            if writes:
                writers.setdefault((buses[bus], signal), set()).add(clocks[ck])
            else:
                readers.append((buses[bus], signal, clocks[ck], f"r{label}"))
        for below, given, turned in unit["insts"]:
            handed = {port: buses[bus] for port, (bus, _said) in given.items()}
            elaborate(below, clocks[::-1] if turned else clocks, handed)

    elaborate(0, (0, 1), {})
    crossing = {
        reader for bus, signal, ck, reader in readers if writers.get((bus, signal), set()) - {ck}
    }
    return "\n".join(lines) + "\n", sorted(crossing)


@pytest.mark.parametrize("seed", range(16))
def test_random_interfaces(tmp_path: Path, seed: int) -> None:
    text, crossing = _random(random.Random(seed))
    _graph, payload, warnings = _payload(tmp_path, text)
    lines = text.split("\n")
    # The reader's line says `always_ff`, the next one what it loads.
    ends = {
        lines[int(e["reader_id"].rpartition("@")[2])].split()[0] for e in payload["cdc_suspects"]
    }
    assert sorted(ends) == crossing
    assert not warnings
