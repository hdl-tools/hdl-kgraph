"""A ``set_false_path`` on some bits of a vector (#692).

``-through [get_nets {w[0]}]`` waived the crossings of every bit of ``w``. A
crossing is now waived when every bit that crosses is. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CLOCKS = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""
_OPTIONS = BuildOptions(top=["top"])
_ALL = "g n q r x y z"
_PARTIAL, _UNDECIDED = "sdc_partial_false_path", "sdc_undecided_false_path"
_NONE = "set_false_path"  # the object names no net


def _payload(root: Path) -> dict[str, Any]:
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0], ("top",))
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    with store._connect() as conn:
        assert clock_summary_sql(conn, ("top",)) == payload
    return payload


def _build(root: Path, text: str, *paths: str) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(exist_ok=True)
    (root / "top.sv").write_text(text)
    (root / "c.sdc").write_text(_CLOCKS + "".join(f"set_false_path {p}\n" for p in paths))
    report = run_build(root, options=_OPTIONS)
    assert report.parse_error_count == 0
    return _payload(root), [w for w in report.warnings if "c.sdc" in w]


def _listed(root: Path, payload: dict[str, Any]) -> str:
    """The registers that a listed crossing goes into, by name."""
    lines = (root / "top.sv").read_text().splitlines()
    out = set()
    for row in payload["cdc_suspects"]:
        line = int(re.split(r"[@:]", row["reader_id"].split("process:")[-1])[1])
        out.update(re.findall(r"(\w+)(?:\[\w+\])* <=", lines[line - 1]))
    return " ".join(sorted(out))


def _notes(payload: dict[str, Any]) -> list[str]:
    return [row["source"] for row in payload.get("unmatched_names", [])]


def _text(fixtures_dir: Path) -> str:
    return (fixtures_dir / "false_path_bits" / "top.sv").read_text()


@pytest.mark.parametrize(
    ("paths", "listed", "notes"),
    [
        # One bit: what takes only that one is waived. `z` takes them all.
        (["-through [get_nets {w[0]}]"], "g n r y z", [_PARTIAL]),
        (["-from [get_nets {w[0]}]"], "g n r y z", [_PARTIAL]),
        (["-through [get_nets w_0_]"], "g n r y z", [_PARTIAL]),
        (["-from [get_cells {w_reg[0]}]"], "g n r y z", [_PARTIAL]),
        (["-from [get_cells w_reg_0_]"], "g n r y z", [_PARTIAL]),
        (["-from [get_pins {w_reg[0]/C}]"], "g n r y z", [_PARTIAL]),
        (["-from [get_pins w_reg_0_/C]"], "g n r y z", [_PARTIAL]),
        (["-through [get_pins {w_reg[0]/Q}]"], "g n r y z", [_PARTIAL]),
        (["-from [get_cells {w_reg[0]}] -to [get_clocks b]"], "g n r y z", [_PARTIAL]),
        (["-from [get_cells {w_reg[1]}] -to [get_cells y_reg]"], "g n q r x z", []),
        # Several bits: `r` takes 3 and 2, `q` takes 0 in the module of `u`.
        # `g` takes 2 and 3, one in each iteration of its generate loop (#664).
        (["-through [get_nets {w[3:2]}]"], "n q x y z", [_PARTIAL]),
        (["-through [get_nets {w[1:0]}]"], "g n r z", [_PARTIAL]),
        (["-through [get_nets {w[3]}]"], "g n q r x y z", [_PARTIAL]),
        (
            ["-through [get_nets {w[3]}]", "-from [get_cells w_reg_2_]"],
            "n q x y z",
            [_PARTIAL] * 2,
        ),
        (["-through [get_nets {w[2]}]"], "g n q r x y z", [_PARTIAL]),
        (["-through [get_nets {w[2:0]}]"], "g n r z", [_PARTIAL]),
        # Every bit is the whole net.
        (["-through [get_nets w]"], "n", []),
        (["-through [get_nets {w[*]}]"], "n", []),
        (["-through [get_nets {w[3:0]}]"], "n", []),
        (["-through [get_nets {w[0:3]}]"], "n", []),
        (["-through [get_nets {w[0] w[1] w[2] w[3]}]"], "n", []),
        (["-from [get_cells {w_reg[0] w_reg_1_ w_reg[2] w_reg_3_}]"], "n", []),
        ([f"-through [get_nets {{w[{n}]}}]" for n in range(4)], "n", []),
        ([f"-from [get_cells w_reg_{n}_]" for n in range(4)], "n", []),
        # An unpacked array.
        (["-from [get_cells {m_reg[1]}]"], "g q r x y z", []),
        (["-from [get_cells {m_reg[0]}]"], _ALL, []),
        # The capturing register. No bit of `x` is left; of `z`, three are.
        (["-to [get_cells {z_reg[0]}]"], _ALL, [_PARTIAL]),
        (["-to [get_pins {z_reg[0]/D}]"], _ALL, [_PARTIAL]),
        (["-to [get_cells {z_reg[*]}]"], "g n q r x y", []),
        ([f"-to [get_cells {{z_reg[{n}]}}]" for n in range(4)], "g n q r x y", []),
        # Two halves count for the bits that both name.
        (["-setup -through [get_nets {w[0]}]", "-hold -through [get_nets {w[1:0]}]"], None, None),
        # Out of the range: the part inside counts, or there is no net.
        (["-through [get_nets {w[7:3]}]", "-through [get_nets {w[2]}]"], "n q x y z", None),
        (["-through [get_nets {w[7]}]"], _ALL, [_NONE]),
        (["-from [get_cells w_reg_7_]"], _ALL, [_NONE]),
        # More indexes than dimensions: not known.
        (["-through [get_nets {w[0][0]}]"], _ALL, [_UNDECIDED]),
    ],
    ids=lambda v: "|".join(v) if isinstance(v, list) and v and v[0][0] == "-" else None,
)
def test_only_the_bits_named(
    paths: list[str],
    listed: str | None,
    notes: list[str] | None,
    tmp_path: Path,
    fixtures_dir: Path,
) -> None:
    payload, _warned = _build(tmp_path, _text(fixtures_dir), *paths)
    assert _listed(tmp_path, payload) == ("g n r y z" if listed is None else listed)
    if notes is not None:
        assert _notes(payload) == notes


def test_the_command_is_named(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warned = _build(tmp_path, _text(fixtures_dir), "-through [get_nets {w[0]}]")
    assert payload["unmatched_names"] == [
        {"source": _PARTIAL, "name": "w[0]", "file": "c.sdc", "line": 3}
    ]
    assert warned == [
        "c.sdc: 1 set_false_path command(s) that name only some of the bits a crossing may take "
        "(line 3), so it stays listed"
    ]


def test_a_loop_over_the_bits(tmp_path: Path, fixtures_dir: Path) -> None:
    _build(tmp_path, _text(fixtures_dir))
    loop = "foreach n {0 1 2 3} { set_false_path -through [get_nets w[$n]] }\n"
    (tmp_path / "c.sdc").write_text(_CLOCKS + loop)
    run_build(tmp_path, options=_OPTIONS)
    payload = _payload(tmp_path)
    assert (_listed(tmp_path, payload), _notes(payload)) == ("n", [])


def test_registers_of_their_own_for_each_bit(tmp_path: Path) -> None:
    """The flop of `w[0]` is waived for `z`, that of `w[1]` is not: one entry."""
    text = """module top(input logic ca, cb, input logic [1:0] i, output logic x,
           output logic [1:0] z);
  logic [1:0] w;
  always_ff @(posedge ca) w[0] <= i[0];
  always_ff @(posedge ca) w[1] <= i[1];
  always_ff @(posedge cb) x <= w[0];
  always_ff @(posedge cb) z <= w;
endmodule
"""
    payload, _warned = _build(tmp_path, text, "-from [get_cells {w_reg[0]}]")
    assert (_listed(tmp_path, payload), _notes(payload)) == ("z", [_PARTIAL])


_LOGIC = """module top(input logic ca, cb, input logic [1:0] i, output logic x, y, z);
  logic [1:0] w, m;
  always_ff @(posedge ca) w <= i;
  assign m[0] = w[0] ^ i[0];
  assign m[1] = w[1] & w[0];
  always_ff @(posedge cb) x <= m[0];
  always_ff @(posedge cb) y <= m[1];
  always_ff @(posedge cb) z <= ^m;
endmodule
"""


@pytest.mark.parametrize(
    ("paths", "listed"),
    [
        (["-from [get_cells {w_reg[0]}]"], "y z"),
        (["-from [get_cells {w_reg[1]}]"], "x y z"),
        (["-through [get_nets {m[0]}]"], "y z"),
        (["-through [get_nets {m[1]}]"], "x z"),
        (["-through [get_nets {w[1]}]", "-from [get_cells w_reg_0_]"], ""),
        (["-from [get_cells {w_reg[0]}] -through [get_nets {m[1]}]"], "x y z"),
        (["-from [get_cells {w_reg[1]}] -through [get_nets {m[0]}]"], "x y z"),
        (["-through [get_nets {m[0]}]", "-from [get_cells {w_reg[1]}]"], "y z"),
    ],
)
def test_bits_past_logic(paths: list[str], listed: str, tmp_path: Path) -> None:
    payload, _warned = _build(tmp_path, _LOGIC, *paths)
    assert _listed(tmp_path, payload) == listed


_STRUCT = """typedef struct packed { logic [1:0] a; logic b; } pair_t;
module top(input logic ca, cb, input logic [2:0] i, output logic x, y);
  pair_t s;
  always_ff @(posedge ca) s <= i;
  always_ff @(posedge cb) x <= s.a[0];
  always_ff @(posedge cb) y <= s.b;
endmodule
"""


@pytest.mark.parametrize(
    ("path", "listed", "notes"),
    [
        ("-through [get_nets s]", "", []),
        ("-through [get_nets {s[*]}]", "", []),
        # Which member bit 0 is, is not known.
        ("-through [get_nets {s[0]}]", "x y", [_UNDECIDED]),
        ("-from [get_cells s_reg_0_]", "x y", [_UNDECIDED]),
    ],
)
def test_bits_of_a_struct(path: str, listed: str, notes: list[str], tmp_path: Path) -> None:
    payload, _warned = _build(tmp_path, _STRUCT, path)
    assert (_listed(tmp_path, payload), _notes(payload)) == (listed, notes)


_BLOCK = """module top(input logic ca, cb, input logic [1:0] i, output logic x, y);
  if (1) begin : gg
    logic [1:0] w;
    always_ff @(posedge ca) w <= i;
    always_ff @(posedge cb) x <= w[0];
    always_ff @(posedge cb) y <= w[1];
  end
endmodule
"""


@pytest.mark.parametrize(
    "name",
    [
        "get_nets {gg.w[0]}",
        "get_nets {gg/w[0]}",
        "get_cells {gg.w_reg[0]}",
        "get_cells gg.w_reg_0_",
        "get_pins {gg.w_reg[0]/C}",
    ],
)
def test_bits_in_a_generate_block(name: str, tmp_path: Path) -> None:
    payload, _warned = _build(tmp_path, _BLOCK, f"-from [{name}]")
    assert _listed(tmp_path, payload) == "y"


def test_a_bit_of_a_black_box_pin(tmp_path: Path) -> None:
    text = """module top(input logic ca, cb, input logic [1:0] i, output logic x);
  logic [1:0] w;
  always_ff @(posedge ca) w <= i;
  box u (.a(w));
  always_ff @(posedge cb) x <= w[0];
endmodule
"""
    payload, _warned = _build(tmp_path, text, "-through [get_pins {u/a[0]}]")
    assert (_listed(tmp_path, payload), _notes(payload)) == ("x", [_UNDECIDED])


def test_a_reset_domain_crossing(tmp_path: Path) -> None:
    text = """module top(input logic ca, cb, input logic [1:0] i, output logic x, y);
  logic [1:0] r;
  always_ff @(posedge ca) r <= i;
  always_ff @(posedge cb or negedge r[0]) if (!r[0]) x <= 1'b0; else x <= i[0];
  always_ff @(posedge cb or negedge r[1]) if (!r[1]) y <= 1'b0; else y <= i[0];
endmodule
"""
    counts = []
    for name in ("r[0]", "r[1:0]", "r"):
        payload, _warned = _build(tmp_path, text, f"-from [get_nets {{{name}}}]")
        counts.append((payload.get("rdc_count", 0), _notes(payload)))
    assert counts[1:] == [(0, []), (0, [])]
    assert counts[0][0] > 0


def test_update_is_a_build(tmp_path: Path, fixtures_dir: Path) -> None:
    text = _text(fixtures_dir)
    old, new = tmp_path / "old", tmp_path / "new"
    paths = [f"-through [get_nets {{w[{n}]}}]" for n in range(4)]
    _build(old, text, paths[0])
    (old / "c.sdc").write_text(_CLOCKS + "".join(f"set_false_path {p}\n" for p in paths))
    run_update(old, options=_OPTIONS)
    assert _payload(old) == _build(new, text, *paths)[0]
    assert _listed(old, _payload(old)) == "n"
    for root in (old, new):  # the width of the net changes, the SDC does not
        (root / "top.sv").write_text(text.replace("logic [3:0] w;", "logic [4:0] w;"))
    run_update(old, options=_OPTIONS)
    run_build(new, options=_OPTIONS)
    assert _payload(old) == _payload(new)
    assert "z" in _listed(old, _payload(old))


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    root = tmp_path / "r"
    shutil.copytree(fixtures_dir / "false_path_bits", root)
    run_build(root, options=_OPTIONS)
    payload = _payload(root)
    assert _listed(root, payload) == "g r z"
    assert _notes(payload) == [_PARTIAL] * 2
