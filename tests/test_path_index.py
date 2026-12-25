"""An index of a hierarchical name says which element is meant (#727).

``i[1].d`` and ``g[1].r`` were read as every element, so a driver of element 0 on another
clock was listed as a crossing into a reader of element 1.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.names import any_element
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LEAF = "module leaf(input c, d); logic r; always_ff @(posedge c) r <= d; endmodule\n"
_BIF = "interface bif(); logic d; modport m(input d); endinterface\n"
_RX = "module rx(bif b, input c); logic o; always_ff @(posedge c) o <= b.d; endmodule\n"
_TX = "module tx(bif b, input c, x); always_ff @(posedge c) b.d <= x; endmodule\n"
_PORTS = "(input logic ca, cb, x, output logic q, output logic [3:0] v)"
#: Element 0 is on ``ca`` and element 1 on ``cb``: of an array of interfaces, of a net in a
#: loop, of an instance in a loop. The nets are ``_NET.format(index)``.
_ARRAY = "bif i[2](); always_ff @(posedge ca) i[0].d <= x; always_ff @(posedge cb) i[1].d <= x;"
_LOOP = (
    "for (genvar j = 0; j < 2; j++) begin : g logic r; end"
    " always_ff @(posedge ca) g[0].r <= x; always_ff @(posedge cb) g[1].r <= x;"
)
_LEAFS = "for (genvar j = 0; j < 2; j++) begin : g leaf u(.c(k[j]), .d(x)); end"
_KINDS = {
    "interfaces": (_ARRAY, "i[{}].d"),
    "net": (_LOOP, "g[{}].r"),
    "instance": (_LEAFS, "g[{}].u.r"),
    "instances": ("leaf u[1:0](.c(k), .d(x));", "u[{}].r"),
    "interfaces in a loop": (
        "for (genvar j = 0; j < 2; j++) begin : g bif b(); end"
        " always_ff @(posedge ca) g[0].b.d <= x; always_ff @(posedge cb) g[1].b.d <= x;",
        "g[{}].b.d",
    ),
    "member": (
        "typedef struct packed {logic a, b;} s_t; for (genvar j = 0; j < 2; j++) begin : g s_t r;"
        " end always_ff @(posedge ca) g[0].r.a <= x; always_ff @(posedge cb) g[1].r.a <= x;",
        "g[{}].r.a",
    ),
    "nested": (
        "for (genvar m = 0; m < 2; m++) begin : g for (genvar j = 0; j < 2; j++) begin : h"
        " leaf u(.c(k[j]), .d(x)); end end",
        "g[1].h[{}].u.r",
    ),
}


def _top(body: str, params: str = "", name: str = "top") -> str:
    return (
        f"module {name}{params}{_PORTS}; logic [1:0] k; assign k = {{cb, ca}};\n{body}\nendmodule\n"
    )


def _cb(net: str) -> str:
    return f"always_ff @(posedge cb) q <= {net};"


def _build(root: Path, files: dict[str, str] | str) -> tuple[list[dict[str, Any]], list[str]]:
    """The crossings, on which both builders and the database agree, and the warnings."""
    root.mkdir(exist_ok=True)
    if isinstance(files, str):
        files = {"t.sv": _LEAF + _BIF + _RX + _TX + files}
    for name, text in files.items():
        (root / name).write_text(text)
    report = run_build(root)
    assert report.parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == json.loads(json.dumps(payload))
    return payload["cdc_suspects"], [w for w in report.warnings if "no such net" in w]


def _pairs(root: Path, files: dict[str, str] | str) -> list[tuple[str, str]]:
    rows, warnings = _build(root, files)
    assert not warnings
    return sorted((row["driver_domain"], row["reader_domain"]) for row in rows)


_CA_CB = [("ca", "cb")]


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize(
    ("index", "element"),
    [("0", 0), ("1", 1), ("K", 1), ("K - 1", 0), ("P", 1), ("1 - P", 0), ("$bits(x)", None)],
)
def test_a_constant_index(tmp_path: Path, kind: str, index: str, element: int | None) -> None:
    design, net = _KINDS[kind]
    body = f"localparam K = 1; {design} {_cb(net.format(index))}"
    rows = _pairs(tmp_path, _top(body, " #(parameter P = 1) "))
    # An index that is not known means every element.
    assert rows == ([] if element == 1 else _CA_CB)


@pytest.mark.parametrize("kind", ["interfaces", "net", "interfaces in a loop"])
@pytest.mark.parametrize(("index", "rows"), [("0", _CA_CB), ("1", []), ("K", []), ("s", _CA_CB)])
def test_a_written_index(tmp_path: Path, kind: str, index: str, rows: list[Any]) -> None:
    design, net = _KINDS[kind]
    design = design.partition(" always_ff")[0]
    write = f"always_ff @(posedge ca) {net.format(index)} <= x;"
    body = f"localparam K = 1; int s; {design} {write} {_cb(net.format(0))}"
    assert _pairs(tmp_path, _top(body)) == rows


@pytest.mark.parametrize("kind", _KINDS)
def test_the_genvar_of_the_reader(tmp_path: Path, kind: str) -> None:
    """It is any element: the crossing from element 0 may not get lost."""
    design, net = _KINDS[kind]
    read = f"always_ff @(posedge cb) v[n] <= {net.format('n')};"
    body = f"localparam n = 1; {design} for (genvar n = 0; n < 2; n++) begin : r {read} end"
    assert _pairs(tmp_path, _top(body)) == _CA_CB


@pytest.mark.parametrize("kind", [kind for kind in _KINDS if kind not in ("net", "member")])
def test_an_index_out_of_range(tmp_path: Path, kind: str) -> None:
    design, net = _KINDS[kind]
    rows, warnings = _build(tmp_path, _top(f"{design} {_cb(net.format(2))}"))
    assert rows == [] and len(warnings) == 1


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize(("element", "rows"), [(0, _CA_CB), (1, [])])
@pytest.mark.parametrize("where", ["below", "root", "above", "wire"])
def test_from_another_place(
    tmp_path: Path, kind: str, element: int, rows: list[Any], where: str
) -> None:
    design, net = _KINDS[kind]
    net = net.format(element)
    if where == "below":  # a unit above names it
        text = _top(design, name="mid") + _top(f"mid y(.ca, .cb, .x); {_cb('y.' + net)}")
    elif where == "root":
        text = _top(f"{design} {_cb('$root.top.' + net)}")
    elif where == "above":  # a unit below does; its own K is meant
        up = _top(f"localparam K = {element}; {_cb('top.' + net.replace(str(element), 'K', 1))}")
        if kind == "nested":
            up = _top(_cb("top." + net))
        text = up.replace("module top", "module kid") + _top(
            f"localparam K = {1 - element}; {design} kid y(.ca, .cb, .x);"
        )
    else:
        text = _top(f"{design} wire w; assign w = {net}; {_cb('w')}")
    assert _pairs(tmp_path, text) == rows


@pytest.mark.parametrize("index", ["j", "1 - j", "0", "1"])
@pytest.mark.parametrize("clock", ["j", "1 - j", "1"])
def test_a_connection_in_a_loop(tmp_path: Path, index: str, clock: str) -> None:
    """``.b(i[j])`` is another interface in each iteration."""
    loop = "for (genvar j = 0; j < 2; j++) begin : h"
    pairs = {(eval(index, {"j": j}), eval(clock, {"j": j})) for j in range(2)}
    crossed = sum(element != on for element, on in pairs)
    # Both elements of an instance on one clock are one row.
    reads = f"{_ARRAY} {loop} rx y(.b(i[{index}]), .c(k[{clock}])); end"
    assert len(_pairs(tmp_path / "r", _top(reads))) == crossed
    writes = (
        f"bif i[2](); {loop} tx y(.b(i[{index}]), .c(k[{clock}]), .x); end"
        " always_ff @(posedge ca) q <= i[0].d; always_ff @(posedge cb) v[0] <= i[1].d;"
    )
    assert len(_pairs(tmp_path / "w", _top(writes))) == crossed


@pytest.mark.parametrize("bounds", ["[0:1]", "[1:0]", "[2]", "[3:2]"])
@pytest.mark.parametrize(("clocks", "count"), [("{ca, cb}", 0), ("{cb, ca}", 2)])
def test_an_array_on_an_array(tmp_path: Path, bounds: str, clocks: str, count: int) -> None:
    """The elements go together from the left, as the bits of the clock do."""
    body = f"{_ARRAY} rx y{bounds}(.b(i), .c({clocks}));"
    assert len(_pairs(tmp_path, _top(body))) == count


@pytest.mark.parametrize(
    "hidden",
    [
        "always_ff @(posedge cb) for (int K = 0; K < 1; K++) q <= {};",
        "always_ff @(posedge cb) begin automatic int K = 0; q <= {}; end",
        "function logic f(input int K); return {}; endfunction always_ff @(posedge cb) q <= f(0);",
        "for (genvar K = 0; K < 1; K++) begin : s always_ff @(posedge cb) q <= {}; end",
        "if (1) begin : s localparam K = 0; always_ff @(posedge cb) q <= {}; end",
        "for (genvar K = 0; K < 1; K++) begin : s assign v[K] = {}; end"
        " always_ff @(posedge cb) q <= v[0];",
    ],
    ids=["loop", "local", "argument", "genvar", "block", "assign"],
)
def test_another_thing_of_that_name(tmp_path: Path, hidden: str) -> None:
    """``K`` is 0 there, not the parameter."""
    body = f"localparam K = 1; {_ARRAY} {hidden.format('i[K].d')}"
    assert _pairs(tmp_path, _top(body)) == _CA_CB


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("call", ["q <= o.get();", "o.take(q);"])
def test_an_index_in_a_called_subroutine(tmp_path: Path, split: bool, call: str) -> None:
    """``K`` is that of the interface, 0, not the 1 of the caller."""
    bus = (
        "interface obus(input ca, cb, x); localparam K = 0;"
        f" {_ARRAY} function logic get(); return i[K].d; endfunction"
        " task take(output logic r); r = i[K].d; endtask endinterface\n"
    )
    top = _top(f"localparam K = 1; obus o(.ca, .cb, .x); always_ff @(posedge cb) {call}")
    files = {"a.sv": top, "z.sv": _BIF + bus} if split else {"t.sv": _BIF + bus + top}
    assert _pairs(tmp_path, files) == _CA_CB


def test_a_value_per_instance(tmp_path: Path) -> None:
    """Nothing is known of an index that differs between the instances."""
    mid = _top(f"{_ARRAY} {_cb('i[P].d')}", " #(parameter P = 1) ", "mid")
    one, both = "mid #(1) a(.ca, .cb, .x);", "mid #(0) b(.ca, .cb, .x);"
    assert _pairs(tmp_path / "a", mid + _top(one)) == []
    assert _pairs(tmp_path / "b", mid + _top(one + both)) == _CA_CB


@pytest.mark.parametrize(("size", "rows"), [(4, []), (80, _CA_CB)])
def test_too_many_elements(tmp_path: Path, size: int, rows: list[Any]) -> None:
    body = f"bif i[{size}](); always_ff @(posedge ca) i[0].d <= x; {_cb('i[1].d')}"
    assert _pairs(tmp_path, _top(body)) == rows


def test_a_net_that_its_loop_uses_is_one_net(tmp_path: Path) -> None:
    loop = "for (genvar j = 0; j < 2; j++) begin : g logic r; always_ff @(posedge ca) r <= x; end"
    assert _pairs(tmp_path, _top(f"{loop} {_cb('g[1].r')}")) == _CA_CB


def test_the_clock_of_an_element(tmp_path: Path) -> None:
    text = "interface cif(input ck); logic d; endinterface\n" + _top(
        "cif i[1:0](.ck(k)); always_ff @(posedge i[0].ck) q <= x;"
        " always_ff @(posedge i[1].ck) v[0] <= q; always_ff @(posedge i[0].ck) v[1] <= q;"
    )
    assert len(_pairs(tmp_path, text)) == 1


@pytest.mark.parametrize(
    ("index", "count"), [("0", 1), ("1", 0), ("Z", 0), ("1 - Z", 1), ("2 - Z - Z", 1)]
)
@pytest.mark.parametrize("hidden", [False, True])
@pytest.mark.parametrize("path", ["<<signal .top.g({}).u.r : bit>>", "<<signal g({}).u.r : bit>>"])
def test_an_external_name(tmp_path: Path, index: str, count: int, hidden: bool, path: str) -> None:
    read = f"q <= {path.format(index)};"
    if hidden:
        read = f"for Z in 0 to 1 loop {read} end loop;"
    text = (
        "entity leaf is port(c, d: in bit); end;\narchitecture a of leaf is signal r: bit;\n"
        "begin process(c) begin if rising_edge(c) then r <= d; end if; end process; end;\n"
        "entity top is generic (Z: integer := 1); port(ca, cb, x: in bit; q: out bit); end;\n"
        "architecture a of top is signal k: bit_vector(1 downto 0);\n"
        "begin k(0) <= ca; k(1) <= cb;\n"
        "g: for j in 0 to 1 generate\n"
        "u: entity work.leaf port map(c => k(j), d => x); end generate;\n"
        f"process(cb) begin if rising_edge(cb) then {read} end if; end process; end;\n"
    )
    rows, warnings = _build(tmp_path, {"t.vhd": text})
    assert not warnings
    assert len(rows) == (1 if hidden and "Z" in index else count)


@pytest.mark.parametrize(
    ("name", "other"),
    [
        ("d", "d"),
        ("i[0].d", "i[0].d"),
        ("i[K].d", "i[*].d"),
        (".g[1][K].u.d", ".g[1][*].u.d"),
        ("g[a[0]][2].d", "g[*][2].d"),
        ("p.d", "p.d"),
    ],
)
def test_the_name_for_another_unit(name: str, other: str) -> None:
    assert any_element(name) == other


def _random(rng: random.Random) -> tuple[str, set[tuple[int, int]]]:
    """A design whose elements are named one by one, and its crossings: the reader's
    number, and the clock that the net it reads is driven on."""
    lines, driven = ["localparam K = 1;"], {}
    kinds = [rng.choice(["i", "g", "u", "a", "b"]) for _ in range(rng.randint(1, 3))]
    for at, kind in enumerate(kinds):
        size = rng.randint(2, 3) if kind in "ig" else 2
        if kind in "ab":  # the instances have the clocks
            turned = kind == "b"
            clock = "1 - j" if turned else "j"
            loop = f"for (genvar j = 0; j < 2; j++) begin : n{at}"
            lines.append(f"{loop} leaf u(.c(k[{clock}]), .d(x)); end")
            driven.update({(at, e): (1 - e if turned else e) for e in range(2)})
        elif kind == "u":
            lines.append(f"leaf n{at}[1:0](.c(k), .d(x));")
            driven.update({(at, e): e for e in range(2)})
        else:
            lines.append(
                f"bif n{at}[{size}]();"
                if kind == "i"
                else f"for (genvar j = 0; j < {size}; j++) begin : n{at} logic d; end"
            )
            for element in range(size):
                on = driven[at, element] = rng.randint(0, 1)
                index = rng.choice([str(element), f"K + {element - 1}" if element else "K - 1"])
                lines.append(f"always_ff @(posedge k[{on}]) n{at}[{index}].d <= x;")
    crossed = set()
    ends = {"i": ".d", "g": ".d", "u": ".r", "a": ".u.r", "b": ".u.r"}
    for reader in range(rng.randint(2, 5)):
        at, element = rng.choice(sorted(driven))
        on = rng.randint(0, 1)
        index = rng.choice([str(element), f"K + {element} - 1"])
        net = f"n{at}[{index}]{ends[kinds[at]]}"
        lines.append(f"logic o{reader}; always_ff @(posedge k[{on}]) o{reader} <= {net};")
        if driven[at, element] != on:
            crossed.add((len(lines) + 5, driven[at, element]))
    return _top("\n".join(lines)), crossed


def test_random_designs(tmp_path: Path) -> None:
    for seed in range(25):
        text, crossed = _random(random.Random(seed))
        rows, warnings = _build(tmp_path, text)
        assert not warnings
        found = {
            (int(row["reader_id"].rpartition("@")[2]), ("ca", "cb").index(row["driver_domain"]))
            for row in rows
        }
        assert found == crossed, seed


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    folder = fixtures_dir / "path_index"
    files = {path.name: path.read_text() for path in sorted(folder.iterdir())}
    assert _pairs(tmp_path, files) == [("ca", "cb")] * 3 + [("cb", "ca")]
