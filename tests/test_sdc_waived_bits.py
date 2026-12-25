"""A waived register is not replaced by one of another bit (#722).

The registers of one clock that drive the bits of one vector through an ``assign`` or
an output port reach one net. A crossing whose register a false path waives stays
listed under another one that is timed (#517), but only one of the bits that are read
can be that: the flop behind ``w[0]`` launches nothing into a reader of ``w[1]``.
NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_waived_bits"
_CLOCKS = (
    "create_clock -name A -period 5 [get_ports ca]\ncreate_clock -name B -period 7 [get_ports cb]\n"
)
_HEAD = "module top(input logic ca, cb, cc, d, e, output logic [7:0] z);\n"
_LEAF = (
    "module leaf(input logic k, d, output logic q);\n  logic a;\n"
    "  always_ff @(posedge k) a <= d;\n  assign q = a;\nendmodule\n"
)


def _payload(root: Path, text: str, *lines: str) -> dict[str, Any]:
    (root / "t.sv").write_text(text)
    (root / "c.sdc").write_text(_CLOCKS + "".join(f"{line}\n" for line in lines))
    run_build(root)
    db = default_db_path(root)
    graph, _files, _meta = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _rows(payload: dict[str, Any], text: str) -> list[tuple[str, str, int]]:
    """``(what the reader reads, driver, waived launchers)`` per crossing, the driver
    by its register or, in a `leaf`, by its instance."""
    lines = text.split("\n")
    out = []
    for e in payload["cdc_suspects"]:
        read = lines[int(e["reader_id"].rsplit("@", 1)[1]) - 1].split("<= ")[1].split(";")[0]
        unit, line = e["driver_id"].rsplit(":", 1)[-1].split(".always@")
        driver = lines[int(line) - 1].split(") ")[1].split(" ")[0]
        if unit == "leaf":
            driver = e["instances"][0].split(".")[-1] if e["instances"] else "leaf"
        out.append((read, driver, len(e.get("waived_launchers", []))))
    return sorted(out)


_FP = "set_false_path -from [get_cells {}]"


@pytest.mark.parametrize(
    ("lines", "rows"),
    [
        ([], [("^w", "a0", 0), ("w[1]", "a1", 0)]),
        ([_FP.format("a1_reg")], [("^w", "a0", 1)]),
        (["set_false_path -from [get_pins a1_reg/Q]"], [("^w", "a0", 1)]),
        (["set_false_path -through [get_nets a1]"], [("^w", "a0", 1)]),
        ([_FP.format("a1_reg") + " -to [get_cells z_reg]"], [("^w", "a0", 0)]),
        ([_FP.format("a0_reg")], [("^w", "a1", 1), ("w[1]", "a1", 0)]),
        ([_FP.format("a0_reg"), _FP.format("a1_reg")], []),
        (
            ["set_false_path -from [get_clocks B] -to [get_clocks A]"],
            [("^w", "a0", 0), ("w[1]", "a1", 0)],
        ),
        (
            ["set_false_path -from [get_clocks B] -to [get_clocks A]", _FP.format("a1_reg")],
            [("^w", "a0", 1)],
        ),
        (
            ["set_clock_groups -asynchronous -group B -group A"],  # unsynchronized: listed
            [("^w", "a0", 0), ("w[1]", "a1", 0)],
        ),
        (
            ["set_clock_groups -asynchronous -group B -group A", _FP.format("a1_reg")],
            [("^w", "a0", 1)],
        ),
    ],
)
def test_assigns(
    tmp_path: Path, fixtures_dir: Path, lines: list[str], rows: list[tuple[str, str, int]]
) -> None:
    text = (fixtures_dir / _DIR / "assigns.sv").read_text()
    assert _rows(_payload(tmp_path, text, *lines), text) == rows


@pytest.mark.parametrize(
    ("waived", "reads"),
    [("", ["^w", "w[1]"]), ("u1", ["^w"]), ("u0", ["^w", "w[1]"])],
)
def test_output_ports(tmp_path: Path, fixtures_dir: Path, waived: str, reads: list[str]) -> None:
    text = (fixtures_dir / _DIR / "ports.sv").read_text()
    lines = [_FP.format(f"{waived}/a_reg")] if waived else []
    payload = _payload(tmp_path, text, *lines)
    assert [read for read, _driver, _waived in _rows(payload, text)] == reads


@pytest.mark.parametrize(
    ("body", "waived"),
    [
        # Behind logic, through another vector, in slices.
        ("assign w[0] = ~a0; assign w[1] = a1 & e;", None),
        ("logic [1:0] v; assign v[1] = a0; assign v[0] = a1; assign w[0] = v[1]; "
         "assign w[1] = v[0];", None),
        ("logic [3:0] v; assign v[1:0] = {2{a0}}; assign v[3:2] = {2{a1}}; "
         "assign w[0] = v[1]; assign w[1] = v[2];", None),
        ("assign w = {a1, a0};", None),
        # The other flop does reach the bit, or the graph cannot tell.
        ("assign w[0] = a0; assign w[1] = a1 ^ a0;", 1),
        ("assign w = {a0, a1};", 0),
        ("assign w = {a1, a0} + 1;", 1),
        ("always_comb for (int i = 0; i < 2; i++) w[i] = i ? a1 : a0;", 1),
    ],
    ids=["logic", "vector", "slices", "whole", "both", "mirrored", "operator", "loop"],
)  # fmt: skip
def test_other_ways_to_the_bit(tmp_path: Path, body: str, waived: int | None) -> None:
    text = (
        f"{_HEAD}  logic a0, a1; logic [1:0] w;\n  always_ff @(posedge cb) a0 <= d;\n"
        f"  always_ff @(posedge cb) a1 <= e;\n  {body}\n  always_ff @(posedge ca) z[0] <= w[1];\n"
        "endmodule\n"
    )
    payload = _payload(tmp_path, text, _FP.format("a1_reg"))
    assert _rows(payload, text) == ([("w[1]", "a0", waived)] if waived is not None else [])


def test_a_sub_module_port_that_waives_the_rest(tmp_path: Path) -> None:
    """The note on ``get_ports x`` (#294, #585) asks for the registers of the bit only."""
    text = (
        "module dst(input logic ca, x, output logic q);\n  always_ff @(posedge ca) q <= x;\n"
        f"endmodule\n{_HEAD.replace(' d,', ' d, x,')}  logic a0, a1; logic [1:0] w;\n"
        "  always_ff @(posedge cb) a0 <= d;\n  always_ff @(posedge cb) a1 <= e;\n"
        "  assign w[0] = a0; assign w[1] = a1;\n  dst u(.ca(ca), .x(w[1]), .q(z[0]));\nendmodule\n"
    )
    for lines, noted in (([], True), (["a0_reg"], True), (["a1_reg"], False)):
        port = "set_false_path -to [get_ports x]"
        payload = _payload(tmp_path, text, port, *map(_FP.format, lines))
        assert payload["cdc_suspect_count"] == 0
        sources = [row["source"] for row in payload.get("unmatched_names", [])]
        assert ("sdc_port_waiver" in sources) == noted


@pytest.mark.parametrize("seed", range(25))
def test_random_designs(tmp_path: Path, seed: int) -> None:
    """A crossing per reader and clock of the flops behind the bits it reads that are
    not waived; what is on which bit is noted as the design is made."""
    rng = random.Random(seed)
    body, clock, bits = [], {}, []
    for at in range(6):
        reg, on = f"a{at}", rng.choice(["cb", "cb", "cb", "cc", "ca"])
        clock[reg] = on
        if rng.random() < 0.4:
            clock[reg := f"u{at}"] = clock.pop(f"a{at}")
            body.append(f"  leaf {reg}(.k({on}), .d(d), .q(w[{at}]));")
        else:
            body.append(f"  logic {reg}; always_ff @(posedge {on}) {reg} <= d;")
            body.append(f"  assign w[{at}] = {rng.choice(['', '~'])}{reg};")
        bits.append(reg)
    if rng.random() < 0.5:
        order = rng.sample(range(6), 6)
        body += ["  logic [5:0] v;", *(f"  assign v[{n}] = w[{m}];" for n, m in enumerate(order))]
        bits = [bits[m] for m in order]
    waived = {reg for reg in clock if rng.random() < 0.5}
    vector = "v" if body[-1].startswith("  assign v") else "w"
    expected = set()
    for at in range(3):
        low = rng.randrange(6)
        high = rng.choice([low, rng.randrange(low, 6)])
        body.append(f"  always_ff @(posedge ca) z[{at}] <= ^{vector}[{high}:{low}];")
        regs = set(bits[low : high + 1]) - waived
        expected |= {(at, clock[reg]) for reg in regs if clock[reg] != "ca"}
    text = f"{_LEAF}{_HEAD}  logic [5:0] w;\n" + "\n".join(body) + "\nendmodule\n"
    names = [f"{reg}/a_reg" if reg[0] == "u" else f"{reg}_reg" for reg in sorted(waived)]
    payload = _payload(tmp_path, text, *map(_FP.format, names))
    lines = text.split("\n")
    readers = [
        int(lines[int(e["reader_id"].rsplit("@", 1)[1]) - 1].split("z[")[1][0])
        for e in payload["cdc_suspects"]
    ]
    assert sorted(readers) == sorted(at for at, _clock in expected)


def test_fixtures(tmp_path: Path, fixtures_dir: Path) -> None:
    for name in ("assigns", "ports"):
        root = tmp_path / name
        root.mkdir()
        for suffix in ("sv", "sdc"):
            shutil.copy(fixtures_dir / _DIR / f"{name}.{suffix}", root)
        run_build(root)
        payload = json.loads(SqliteStore(default_db_path(root)).load_summary("clock_domains") or "")
        assert payload["cdc_suspect_count"] == 1


def test_flops_in_a_generate_loop(tmp_path: Path) -> None:
    """``v[1]`` is of the second iteration only (#664)."""
    for bit, rows in ((1, []), (0, [("v[0]", "v[g]", 0)])):
        text = (
            f"{_HEAD}  logic [1:0] v;\n  for (genvar g = 0; g < 2; g++) begin : l\n"
            "    always_ff @(posedge cb) v[g] <= d;\n  end\n"
            f"  always_ff @(posedge ca) z[0] <= v[{bit}];\nendmodule\n"
        )
        assert _rows(_payload(tmp_path, text, _FP.format("v_reg[1]")), text) == rows
