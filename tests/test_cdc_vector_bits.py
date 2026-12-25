"""A row of a vector counts the bits that its reader takes (#632).

The graph has one node per net: with ``v[0]`` written on ``ca`` and ``v[1]`` on
``cb``, a reader of either got a row from the other clock. A row goes only when no
register of its launching clock writes a bit that is read; where that is not certain,
it stays.
"""

from __future__ import annotations

import json
import random
import re
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import bits, clocks, summary
from hdl_kgraph.graph.const_expr import eval_const_int, may_wrap
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "vector_bits"


def _payload(root: Path) -> dict[str, Any]:
    """The clock summary, the same from both builders and without internal ids."""
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert json.dumps(clock_summary_sql(conn)) == json.dumps(payload)
    text = json.dumps(payload, ensure_ascii=False)
    assert bits.BIT_MARK not in text and clocks.CTX_MARK not in text and "\\u001b" not in text
    return payload


def _pairs(payload: dict[str, Any]) -> set[tuple[str, str]]:
    return {(e["driver_domain"], e["reader_domain"]) for e in payload["cdc_suspects"]}


def _is_listed(payload: dict[str, Any]) -> bool:
    """Whether the crossing from ``ca`` to ``cb`` is (``ck`` in a module of the library)."""
    return bool(_pairs(payload) & {("ca", "cb"), ("ca", "ck")})


def _modules(name: str) -> dict[str, str]:
    """The modules of a fixture with the ports of a test design -> their text, with all
    others (the library) in front."""
    text = (Path(__file__).parent / "fixtures" / _DIR / name).read_text()
    found = re.findall(r"^(?:module|package) (\w+)(.*?)^end(?:module|package)\n", text, re.M | re.S)
    tops = {n for n, body in found if "input logic ca, cb, d, e, input logic [1:0] i" in body}
    return {
        top: "".join(
            m[0]
            for m in re.finditer(
                r"^(?:module|package|primitive) (\w+).*?^end\w+\n", text, re.M | re.S
            )
            if m[1] == top or m[1] not in tops
        )
        for top in sorted(tops)
    }


def _build(tmp_path: Path, text: str) -> dict[str, Any]:
    (tmp_path / "top.sv").write_text(text)
    run_build(tmp_path)
    return _payload(tmp_path)


@pytest.mark.parametrize("module", _modules("apart.sv"))
def test_each_bit_on_its_own_clock_lists_nothing(tmp_path: Path, module: str) -> None:
    payload = _build(tmp_path, _modules("apart.sv")[module])
    assert (_pairs(payload), payload.get("rdc_crossings", [])) == (set(), [])


@pytest.mark.parametrize("module", _modules("whole.sv"))
def test_a_bit_that_is_not_certain_keeps_the_row(tmp_path: Path, module: str) -> None:
    assert _is_listed(_build(tmp_path, _modules("whole.sv")[module]))


@pytest.mark.parametrize("module", _modules("unrecorded.sv"))
def test_a_bit_without_a_recorded_writer_keeps_the_row(tmp_path: Path, module: str) -> None:
    assert _is_listed(_build(tmp_path, _modules("unrecorded.sv")[module]))


@pytest.mark.parametrize(
    ("body", "listed"),
    [
        ("always_ff @(posedge cb) p <= v[0];", {("ca", "cb")}),
        ("always_ff @(posedge ca) q <= v[1];", {("cb", "ca")}),
        ("always_ff @(posedge cb) p <= v[1]; always_ff @(posedge ca) q <= ^v;", {("cb", "ca")}),
    ],
)
def test_one_direction_only(tmp_path: Path, body: str, listed: set[tuple[str, str]]) -> None:
    text = _modules("apart.sv")["b_bits"]
    start = text.index("  always_ff @(posedge ca) q <= v[0];")
    payload = _build(tmp_path, f"{text[:start]}  {body}\nendmodule\n")
    assert _pairs(payload) == listed


def test_the_row_names_the_register_of_the_bit(tmp_path: Path) -> None:
    """``v[0]`` and ``v[1]`` are both launched by ``ca``; the row names the one read."""
    text = _modules("whole.sv")["w_plain"].replace(
        "  always_ff @(posedge cb) v[0] <= e;\n",
        "  always_ff @(posedge ca) v[0] <= e;\n",
    )
    lines = text.splitlines()
    for bit in (0, 1):
        shown = text.replace("p <= v[1];", f"p <= v[{bit}];")
        (row,) = _build(tmp_path, shown)["cdc_suspects"]
        line = int(re.search(r"@(\d+)", row["driver_id"])[1])  # type: ignore[index]
        assert f"v[{bit}] <=" in lines[line - 1]


#: ``v[1]`` and ``v[2]`` on ``ca``, ``v[0]`` and ``v[3]`` on ``cb``.
_FOUR = """module top(input ca, cb, cc, i, output [1:0] o);
  logic [3:0] v;
  always_ff @(posedge ca) v[2:1] <= {i, i};
  always_ff @(posedge cb) begin v[0] <= i; v[3] <= i; end
"""


@pytest.mark.parametrize(
    ("ports", "body", "expected"),
    [
        # (1) of the port is the lowest bit of the part, (W) of ``[1:W]``.
        ("#(parameter W = 4) (input ck, input [W:1] d,", "rd #(2) u(ca, v[2:1], o[0]);", set()),
        ("#(parameter W = 4) (input ck, input [W:1] d,", "rd #(2) u(ca, v[1:0], o[0]);", {"cb"}),
        ("#(parameter W = 4) (input ck, input [W:1] d,", "rd u(ca, v, o[0]);", {"cb"}),
        ("#(parameter W = 4) (input ck, input [W:1] d,", "rd u(cb, v, o[0]);", set()),
        ("#(parameter W = 4) (input ck, input [1:W] d,", "rd #(2) u(ca, v[2:1], o[0]);", set()),
        ("#(parameter W = 4) (input ck, input [1:W] d,", "rd #(2) u(ca, v[3:2], o[0]);", {"cb"}),
        ("#(parameter L = 0) (input ck, input [L+1:L] d,", "rd #(1) u(ca, v[2:1], o[0]);", set()),
        ("#(parameter L = 0) (input ck, input [L+1:L] d,", "rd #(0) u(ca, v[1:0], o[0]);", set()),
        # Two widths: which bit is the first is not known.
        (
            "#(parameter W = 4) (input ck, input [1:W] d,",
            "rd #(2) u(ca, v[2:1], o[0]); rd #(3) u2(ca, v[2:0], o[1]);",
            {"cb"},
        ),
    ],
)
def test_a_parameter_at_the_right_of_a_port_range(
    tmp_path: Path, ports: str, body: str, expected: set[str]
) -> None:
    cell = f"module rd {ports} output logic q); always_ff @(posedge ck) q <= d[1]; endmodule\n"
    payload = _build(tmp_path, cell + _FOUR + body + "\nendmodule\n")
    assert {entry["driver_domain"] for entry in payload["cdc_suspects"]} == expected


def test_a_clock_vector_with_a_parameter_at_the_right_of_its_range(tmp_path: Path) -> None:
    cell = "module rd #(parameter W = 4) (input [W:1] ck, input d, output logic q);\n"
    cell += "  always_ff @(posedge ck[1]) q <= d;\nendmodule\n"
    top = "module top(input ca, cb, cc, i, output [1:0] o);\n  logic s;\n"
    top += "  always_ff @(posedge ca) s <= i;\n"
    top += "  rd #(2) u(.ck({cc, cb}), .d(s), .q(o[0]));\n"
    top += "  rd #(2) u2(.ck({cb, ca}), .d(s), .q(o[1]));\nendmodule\n"
    assert _pairs(_build(tmp_path, cell + top)) == {("ca", "cb")}


@pytest.mark.parametrize("element", range(4))
def test_an_array_of_vectors_on_a_port(tmp_path: Path, element: int) -> None:
    """``a[0]`` is ``v[3]``: the unpacked dimension is the first one of a select."""
    writes = "\n".join(
        f"  always_ff @(posedge {'ca' if n == element else 'cb'}) a[{n}] <= i;" for n in range(4)
    )
    text = f"""module sub(input logic cb, input logic [3:0] v [3:0], output logic x);
  always_ff @(posedge cb) x <= v[2][2];
endmodule
module top(input logic ca, cb, input logic [3:0] i, output logic x);
  logic [3:0] a [0:3];
{writes}
  sub u(.cb, .v(a), .x);
endmodule
"""
    assert _is_listed(_build(tmp_path, text)) == (element == 1)


def test_a_reset_vector(tmp_path: Path) -> None:
    """One reset synchronizer per bit: only the bit of the other clock is listed."""
    text = _modules("apart.sv")["b_resets"]
    payload = _build(tmp_path, text.replace(".rst_n(v[1])", ".rst_n(v[0])"))
    assert _pairs(payload) == {("ca", "cb")}
    (row,) = payload["rdc_crossings"]
    assert (row["launch_domains"], row["reset_domains"]) == (["ca"], ["cb"])


def test_the_bits_through_a_module_on_a_reset_and_on_data(tmp_path: Path) -> None:
    """`bf` is analysed per instance (#651), and each bit is followed through its own."""
    text = """
module bf (input logic i, output logic o);
  assign o = i;
endmodule
module top (input logic ca, cb, d, e, output logic x, y, z);
  logic [2:0] v;
  logic rst_n, w0, w1;
  always_ff @(posedge ca) v[0] <= d;
  always_ff @(posedge cb) v[1] <= d;
  always_ff @(posedge cb) v[2] <= e;
  bf u0 (.i(v[2]), .o(rst_n));
  bf u1 (.i(v[0] & e), .o(w0));
  bf u2 (.i(v[1] & e), .o(w1));
  always_ff @(posedge cb or negedge rst_n) if (!rst_n) x <= 1'b0; else x <= d;
  always_ff @(posedge cb) y <= w0;
  always_ff @(posedge cb) z <= w1;
endmodule
"""
    payload = _build(tmp_path, text)
    (row,) = payload["cdc_suspects"]
    line = {i: int(row[i].rpartition("@")[2]) for i in ("driver_id", "reader_id")}
    assert line == {"driver_id": 8, "reader_id": 15}
    assert payload.get("rdc_crossings", []) == []


def test_a_false_path_still_waives_its_row(tmp_path: Path) -> None:
    (tmp_path / "t.sdc").write_text(
        "create_clock -name ca -period 10 [get_ports ca]\n"
        "create_clock -name cb -period 7 [get_ports cb]\n"
        "set_false_path -from [get_cells {v_reg[1]}] -to [get_cells p_reg]\n"
    )
    payload = _build(tmp_path, _modules("whole.sv")["w_plain"])
    assert (_pairs(payload), payload["cdc_suppressed_count"]) == (set(), 1)


# --------------------------------------------------------------------------- #
# random designs, against the crossings they have
# --------------------------------------------------------------------------- #
def _design(seed: int) -> tuple[str, set[tuple[str, int]], set[tuple[str, int]]]:
    """A random design, the crossings ``(launching clock, line of the reader)`` it has,
    and those it has when each net is one bit."""
    rand = random.Random(seed)
    body: list[str] = []
    read: list[tuple[str, int, list[tuple[str, int]]]] = []  # clock, line, bits
    nets: dict[str, tuple[int, int]] = {}
    made: dict[tuple[str, int], tuple[str | None, list[tuple[str, int]]]] = {}

    def text(net: str, low: int, high: int) -> str:
        left, right = nets[net]
        index = [right + p if left >= right else right - p for p in (high, low)]
        if low == high:
            return f"{net}[{rand.choice([str(index[0]), f'K + {index[0] - 1}'])}]"
        return f"{net}[{index[0]}:{index[1]}]"

    for n in range(3):
        net, size = f"v{n}", rand.choice([2, 3, 4])
        nets[net] = rand.choice([(size - 1, 0), (0, size - 1), (size + 1, 2)])
        left, right = nets[net]
        body.append(f"logic [{left}:{right}] {net};")
        low = 0
        while low < size:
            high = min(size - 1, low + rand.choice([0, 0, 1]))
            width = high - low + 1
            source: list[tuple[str, int]] = []
            rhs = "{" + ", ".join(["d"] * width) + "}"
            if n and rand.random() < 0.6:
                other = f"v{rand.randrange(n)}"
                room = abs(nets[other][0] - nets[other][1]) + 1 - width
                if room >= 0:
                    at = rand.randint(0, room)
                    rhs = text(other, at, at + width - 1)
                    source = [(other, at + k) for k in range(width)]
            clock = rand.choice(["ca", "cb", None] if source else ["ca", "cb"])
            target = text(net, low, high)
            if clock is None:
                body.extend(
                    f"assign {text(net, low + k, low + k)} = ~{text(*bit, bit[1])};"
                    for k, bit in enumerate(source)
                )
            elif rand.random() < 0.5:
                body.append(f"always_ff @(posedge {clock}) {target} <= {rhs};")
                read.append((clock, len(body) + 7, source))
            else:
                name = "z_ff" if width == 1 else "z_ff2"
                body.append(f"{name} u{len(body)} (.ck({clock}), .d({rhs}), .q({target}));")
            for k in range(width):
                made[net, low + k] = (clock, source[k : k + 1])
            low = high + 1

    def launch(todo: list[tuple[str, int]]) -> set[str]:
        out: set[str] = set()
        while todo:
            clock, source = made[todo.pop()]
            if clock:
                out.add(clock)
            else:
                todo.extend(source)
        return out

    by_net = defaultdict(list)
    for net, at in made:
        by_net[net].append((net, at))
    for n in range(4):
        net = f"v{rand.randrange(3)}"
        at = rand.randrange(abs(nets[net][0] - nets[net][1]) + 1)
        clock = rand.choice(["ca", "cb"])
        body.append(f"always_ff @(posedge {clock}) w[{n}] <= {text(net, at, at)};")
        read.append((clock, len(body) + 7, [(net, at)]))
    real = {(c, line) for clock, line, held in read for c in launch(list(held)) if c != clock}
    whole = {
        (c, line)
        for clock, line, held in read
        for net, _at in held
        for c in launch(list(by_net[net]))
        if c != clock
    }
    head = (
        "module z_ff (input logic ck, d, output logic q);\n"
        "  always_ff @(posedge ck) q <= d;\nendmodule\n"
        "module z_ff2 (input logic ck, input logic [1:0] d, output logic [1:0] q);\n"
        "  always_ff @(posedge ck) q <= d;\nendmodule\n"
        "module top #(localparam K = 1) (input logic ca, cb, d, output logic [3:0] w);\n"
    )
    return head + "\n".join(body) + "\nendmodule\n", real, whole


def test_random_designs_list_their_crossings(tmp_path: Path) -> None:
    """No crossing of a bit is lost, and none is listed that no bit has."""
    false = 0
    for seed in range(25):
        text, real, by_net = _design(seed)
        root = tmp_path / str(seed)
        root.mkdir()
        listed = {
            (row["driver_domain"], int(row["reader_id"].rpartition("@")[2]))
            for row in _build(root, text)["cdc_suspects"]
        }
        assert {row for row in listed if row[1] > 7} == real, text  # not of the library
        false += len(by_net - real)
        shutil.rmtree(root)
    assert false > 10  # rows that the net as a whole would give


# --------------------------------------------------------------------------- #
# random copies (#664), against the crossings of their bits
# --------------------------------------------------------------------------- #
def _copies(seed: int) -> tuple[str, set[tuple[str, int]]]:
    """A random design of registers and copies of them, whole, in parts, inverted, in a
    loop and as nested concatenations on both sides, and the crossings that it has."""
    rand = random.Random(seed)
    body: list[str] = []
    nets: dict[str, tuple[int, int]] = {}
    clock: dict[tuple[str, int], str | None] = {}  # of each bit; None: a constant

    def new(net: str, size: int) -> None:
        nets[net] = rand.choice([(size - 1, 0), (0, size - 1), (size + 3, 4), (2, size + 1)])
        body.append(f"logic [{nets[net][0]}:{nets[net][1]}] {net};")

    def index(net: str, at: int) -> int:
        left, right = nets[net]
        return right + at if left >= right else right - at

    def text(net: str, low: int, high: int) -> str:
        if (low, high) == (0, abs(nets[net][0] - nets[net][1])) and rand.random() < 0.7:
            return net
        ends = f"{index(net, high)}:" if high > low else ""
        return f"{net}[{ends}{index(net, low)}]"

    def cat(parts: list[str]) -> str:
        while len(parts) > 2 and rand.random() < 0.5:
            at = rand.randrange(len(parts) - 1)
            parts[at : at + 2] = [f"{{{parts[at]}, {parts[at + 1]}}}"]
        return parts[0] if len(parts) == 1 else f"{{{', '.join(parts)}}}"

    for n in range(2):
        size = rand.choice([2, 3, 4])
        new(f"v{n}", size)
        for at in range(size):
            clock[f"v{n}", at] = rand.choice(["ca", "cb"])
            bit = index(f"v{n}", at)
            body.append(f"always_ff @(posedge {clock[f'v{n}', at]}) v{n}[{bit}] <= d;")
    for n in range(2, 6):
        size, held = rand.choice([2, 3, 4]), sorted(nets)
        new(f"v{n}", size)
        targets = [(f"v{n}", size)]
        if rand.random() < 0.4:
            new(f"x{n}", 2)
            targets.append((f"x{n}", 2))
        same = [net for net in held if abs(nets[net][0] - nets[net][1]) + 1 == size]
        if same and rand.random() < 0.3 and len(targets) == 1:
            net = rand.choice(same)
            ends = [(index(name, 0), index(name, 1) - index(name, 0)) for name in (f"v{n}", net)]
            to, of = (f"{low}{'+' if step > 0 else '-'}g" for low, step in ends)
            body.append(
                f"for (genvar g = 0; g < {size}; g++) begin : l{n} "
                f"assign v{n}[{to}] = {net}[{of}]; end"
            )
            clock.update({(f"v{n}", at): clock[net, at] for at in range(size)})
            continue
        left = sum(width for _net, width in targets)
        bits: list[str | None] = []
        parts: list[str] = []
        while left:
            net = rand.choice(held)
            low = rand.randrange(abs(nets[net][0] - nets[net][1]) + 1)
            high = min(low + rand.randrange(left), abs(nets[net][0] - nets[net][1]))
            if parts and rand.random() < 0.1:
                parts.append("1'b0")
                bits.append(None)
                left -= 1
                continue
            parts.append(rand.choice(["", "", "~"]) + text(net, low, high))
            bits += [clock[net, at] for at in range(high, low - 1, -1)]
            left -= high - low + 1
        places = [(net, at) for net, width in targets for at in range(width - 1, -1, -1)]
        clock.update(zip(places, bits, strict=True))
        body.append(f"assign {cat([net for net, _width in targets])} = {cat(parts)};")
    real: set[tuple[str, int]] = set()
    for n in range(6):
        net = f"v{rand.randrange(2, 6)}"
        low = rand.randrange(abs(nets[net][0] - nets[net][1]) + 1)
        high = min(low + rand.choice([0, 0, 1]), abs(nets[net][0] - nets[net][1]))
        reader = rand.choice(["ca", "cb"])
        body.append(f"always_ff @(posedge {reader}) w[{n}] <= ^{text(net, low, high)};")
        launch = {clock[net, at] for at in range(low, high + 1)} - {None, reader}
        real |= {(str(name), len(body) + 1) for name in launch}
    head = "module top (input logic ca, cb, d, output logic [5:0] w);\n"
    return head + "\n".join(body) + "\nendmodule\n", real


def test_random_copies_list_their_crossings(tmp_path: Path) -> None:
    """No crossing of a bit is lost. One too many is listed only for a reader of a
    constant: what a register reads that has no writer is not decided."""
    for seed in range(40):
        text, real = _copies(seed)
        root = tmp_path / str(seed)
        root.mkdir()
        listed = {
            (row["driver_domain"], int(row["reader_id"].rpartition("@")[2]))
            for row in _build(root, text)["cdc_suspects"]
        }
        lines = text.splitlines()
        assert listed >= real, text
        assert not {lines[line - 1] for _clock, line in listed - real} or "1'b0" in text, text
        shutil.rmtree(root)


# --------------------------------------------------------------------------- #
# the value of an index
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "sized", "wraps"),
    [
        ("3", False, False),
        ("2'd3", False, False),
        ("2'd5", False, True),  # 1
        ("'h5", False, False),
        ("1'b1 + 1'b1", False, True),
        ("1'b1 + 1", False, False),
        ("(2'd3 + 1) == 0", False, True),
        ("A + 1", True, False),
        ("A + A", False, False),
        ("A + A", True, True),
        ("A", True, False),
        ("~1'b0", False, True),
    ],
)
def test_a_value_that_may_wrap(text: str, sized: bool, wraps: bool) -> None:
    assert may_wrap(text, sized) is wraps


def test_the_sign_of_a_remainder() -> None:
    """With the sign of the first operand, but for ``mod`` of VHDL."""
    assert (eval_const_int("-3 % 2"), eval_const_int("3 % -2")) == (-1, 1)
    assert eval_const_int("(-3) mod 2", ci=True) == 1
