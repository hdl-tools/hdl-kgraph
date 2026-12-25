"""SDC names with a glob in the bits, or in or behind the ``_reg``, of a register (#705).

``get_cells ab_reg*``, ``v_reg[?]``, ``v_reg_*_`` and ``u/a*`` named no register. A pattern
now stands for the names of the flops that it fits. NetworkX == stored == SQL.
"""

from __future__ import annotations

import fnmatch
import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.name_globs import cell_glob, every_bit, every_dc_bit
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CLOCKS = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""
_OPTIONS = BuildOptions(top=["top"])
_NONE, _PARTIAL, _UNDECIDED = (
    "set_false_path",  # the object names no net
    "sdc_partial_false_path",
    "sdc_undecided_false_path",
)

#: The registers on `ca` of the module of `u`, with the indexes of their bits.
_REGISTERS: dict[str, list[tuple[int, ...]]] = {
    "ab": [()],
    "ab2": [()],
    "v": [(n,) for n in range(4)],
    "w": [(n,) for n in range(16)],
    "k": [(a, b) for a in range(3) for b in range(2)],
}
#: What Vivado and Design Compiler call their flops.
_FLOPS = {
    name + "_reg" + "".join(text.format(n) for n in bit): (name, bit)
    for name, bits in _REGISTERS.items()
    for bit in bits
    for text in ("[{}]", "_{}_")
}
_ALL = {name for name, _bit in _FLOPS.values()}


def _payload(root: Path) -> dict[str, Any]:
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0], ("top",))
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    with store._connect() as conn:
        assert clock_summary_sql(conn, ("top",)) == payload
    return payload


def _build(root: Path, text: str, *commands: str, name: str = "top.sv") -> dict[str, Any]:
    root.mkdir(exist_ok=True)
    (root / name).write_text(text)
    (root / "c.sdc").write_text(_CLOCKS + "".join(f"{c}\n" for c in commands))
    assert run_build(root, options=_OPTIONS).parse_error_count == 0
    return _payload(root)


def _listed(root: Path, payload: dict[str, Any], name: str = "top.sv") -> set[str]:
    """The registers that a listed crossing goes into, by name."""
    lines = (root / name).read_text().splitlines()
    out: set[str] = set()
    for row in payload["cdc_suspects"]:
        line = int(re.split(r"[@:]", row["reader_id"].split("process:")[-1])[1])
        out.update(re.findall(r"(\w+)(?:\[\w+\])* <=", lines[line - 1]))
    return out


def _notes(payload: dict[str, Any]) -> list[str]:
    return [row["source"] for row in payload.get("unmatched_names", [])]


def _text(fixtures_dir: Path) -> str:
    return (fixtures_dir / "sdc_name_globs" / "top.sv").read_text()


def _reader(register: str, bit: tuple[int, ...]) -> str:
    return "_".join([f"r{register}", *map(str, bit)])


_READERS = (
    {_reader(*flop) for flop in _FLOPS.values()} | {"q", "rt"} | {f"rg_{n}" for n in range(4)}
)


def _bits(name: str, *bits: int) -> set[str]:
    return {_reader(name, (bit,)) for bit in bits}


_W_10_TO_15 = _bits("w", *range(10, 16))
_W_1 = _bits("w", 1) | _W_10_TO_15
_K = {_reader("k", bit) for bit in _REGISTERS["k"]}
_V = _bits("v", 0, 1, 2, 3)

#: A register cell below `u`, and the readers of the registers that it names.
_CELLS = [
    # The issue's rows, and those that were right.
    ("ab_reg", {"rab"}),
    ("a*_reg", {"rab", "rab2"}),
    ("v_reg[*]", _V),
    ("ab_reg*", {"rab"}),
    ("v_reg*", _V),
    ("v_reg[?]", _V),
    ("v_reg_*_", _V),
    ("v_reg_?_", _V),
    ("v*", _V),
    # Some bits only.
    ("w_reg[1?]", _W_10_TO_15),
    ("w_reg[1*]", _W_1),
    ("w_reg_1?_", _W_10_TO_15),
    ("w_reg_1*", _W_1),
    ("w_reg_1[24]_", _bits("w", 12, 14)),
    ("w_reg*[3]", _bits("w", 3)),
    ("?_reg[3]", _bits("v", 3) | _bits("w", 3)),
    ("?_reg[1?]", _W_10_TO_15),
    ("[vw]_r*_2_", _bits("v", 2) | _bits("w", 2)),
    ("*3]", _bits("v", 3) | _bits("w", 3, 13)),
    # An array of vectors: the index of a word names the word.
    ("k_reg[1][?]", {"rk_1_0", "rk_1_1"}),
    ("k_reg[?][1]", {"rk_0_1", "rk_1_1", "rk_2_1"}),
    ("k_reg[?]", _K),
    ("k_reg_?__0_", {"rk_0_0", "rk_1_0", "rk_2_0"}),
    ("k_reg[2]*", {"rk_2_0", "rk_2_1"}),
    ("k*_1_", {"rk_0_1", "rk_1_1", "rk_2_1"}),
    # The names of more registers than one, and the start of `_reg`.
    ("ab*", {"rab", "rab2"}),
    ("ab?_re*", {"rab2"}),
    ("??_reg", {"rab"}),
    # Nothing: not the case, no such bit, not the whole name.
    ("V_reg*", set()),
    ("v_reg[1?]", set()),
    ("v_reg_[4-9]_", set()),
    ("ab_reg[?]", set()),
    ("ab_reg_?_", set()),
    ("v_re", set()),
    ("v_reg?", set()),
    ("*v", set()),
]


@pytest.mark.parametrize(("cell", "named"), _CELLS, ids=[cell for cell, _named in _CELLS])
@pytest.mark.parametrize("form", ["cell", "pin", "path", "flat"])
def test_a_false_path_from_the_register(
    cell: str, named: set[str], form: str, tmp_path: Path, fixtures_dir: Path
) -> None:
    text = {
        "cell": f"-from [get_cells {{u/{cell}}}]",
        "pin": f"-from [get_pins {{u/{cell}/C}}]",
        "path": f"-through [get_pins {{*/{cell}/Q}}] -to [get_clocks b]",
        "flat": f"-from [get_cells {{u_{cell}}}]",
    }[form]
    if form == "flat" and not re.fullmatch(r"[a-z]+2?_reg(\*|[\[_].*)", cell):
        pytest.skip("only a glob behind the _reg is looked for in a flattened name")
    if form == "flat" and re.search(r"\]\*|\*\[|_1\*|_1?\[", cell):
        pytest.skip("only one for all of the bits, or of digits and ?, is")
    payload = _build(tmp_path, _text(fixtures_dir), f"set_false_path {text}")
    listed = _READERS - named
    if form == "path" and cell in ("a*_reg", "ab_reg", "ab_reg*", "ab*", "??_reg"):
        listed -= {"rt"}  # that of `t`
    assert _listed(tmp_path, payload) == listed
    assert _notes(payload) == ([] if named else [_NONE])


@pytest.mark.parametrize(
    ("command", "named"),
    [
        # A glob names the instances that it fits, too: `a_i`, with its register.
        ("-from [get_cells {u/a*}]", {"rab", "rab2", "q"}),
        ("-from [get_cells {u/*}]", _READERS - {"rt", *(f"rg_{n}" for n in range(4))}),
        ("-from [get_cells {t/a*}]", {"rt"}),
        ("-from [get_cells {t/v_reg*}]", set()),
        ("-from [get_cells {u/ab_reg* t/ab_re*}]", {"rab", "rt"}),
        # Of the top level only, unless all levels are asked for.
        ("-from [get_cells {ab_reg*}]", set()),
        ("-from [get_cells -hierarchical {ab_reg*}]", {"rab", "rt"}),
        ("-from [get_cells -hierarchical {w_reg[1?]}]", _W_10_TO_15),
        # The capturing register, and its pins.
        ("-to [get_cells {u/rab*}]", {"rab", "rab2"}),
        ("-to [get_pins {u/rv_[12]_re*/D}]", _bits("v", 1, 2)),
        # A path passes a pin, not a cell; no pin is a glob for several.
        ("-through [get_cells {u/ab_reg*}]", set()),
        ("-from [get_pins {u/ab_reg*/*}]", set()),
        # In a generate block.
        ("-from [get_cells {u/gg.v_reg*}]", _bits("g", 0, 1, 2, 3)),
        ("-from [get_cells {u/gg.v_reg[?]}]", _bits("g", 0, 1, 2, 3)),
        ("-from [get_cells {u/gg/v_reg_[12]_}]", _bits("g", 1, 2)),
        ("-from [get_pins {u/gg.v*[3]/Q}]", _bits("g", 3)),
        # Bits of a net.
        ("-through [get_nets {u/v[?]}]", _V),
        ("-through [get_nets {u/w[1?]}]", _W_10_TO_15),
        ("-through [get_nets {u/w[*1]}]", _bits("w", 1, 11)),
        ("-through [get_nets {u/w_1?_}]", _W_10_TO_15),
        ("-through [get_nets {u/k[?][0]}]", {"rk_0_0", "rk_1_0", "rk_2_0"}),
        ("-through [get_nets {u/v[1?]}]", set()),
        ("-through [get_nets {u/ab[?]}]", set()),
        ("-through [get_nets {u_v[?]}]", _V),
    ],
)
def test_other_objects(command: str, named: set[str], tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(tmp_path, _text(fixtures_dir), f"set_false_path {command}")
    assert _listed(tmp_path, payload) == _READERS - named
    assert _notes(payload) == ([] if named else [_NONE])


def fitting(pattern: str) -> list[str]:
    """The names of the flops, and of the instance in `u`, that *pattern* fits."""
    index = r"(?<=_reg)((?:\[[\d*?]+\])+)"
    text = re.sub(index, lambda m: m[1].replace("[", "[[]"), pattern)
    return [name for name in [*_FLOPS, "a_i"] if fnmatch.fnmatchcase(name, text)]


@pytest.mark.parametrize(
    "pattern",
    ["*", "?*[13]_", "*_reg_*1*", "[!vw]*", "w_reg[?]", "w_reg_[!3]_", "*[ab]*", "*_1__1_", "k*1*"]
    + ["*_reg[*]", "[!k]*_reg[1]", "w_reg[**]", "[!k]*_reg_1_", "[av]*_reg[*]"],
)
def test_a_pattern_is_its_list(pattern: str, tmp_path: Path, fixtures_dir: Path) -> None:
    text = _text(fixtures_dir)
    names = " ".join(f"u/{name}" for name in fitting(pattern))
    listed = [
        _listed(tmp_path, _build(tmp_path, text, f"set_false_path -from [get_cells {{{objects}}}]"))
        for objects in (f"u/{pattern}", names)
    ]
    assert listed[0] == listed[1] != _READERS


_VECTOR = """module top(input logic ca, cb, input logic [3:0] i, output logic x);
  logic [3:0] w;
  always_ff @(posedge ca) w <= i;
  always_ff @(posedge cb) x <= w[1];
endmodule
"""


@pytest.mark.parametrize(
    ("command", "notes"),
    [
        ("-from [get_cells {w_reg[?]}]", None),
        ("-from [get_cells {w_reg_[12]_}]", None),
        ("-from [get_cells {w_reg_[23]_}]", [_PARTIAL]),
        ("-through [get_nets {w[?]}]", None),
        ("-from [get_ports {i[?]}]", []),
    ],
)
def test_the_note_of_other_bits(command: str, notes: list[str] | None, tmp_path: Path) -> None:
    """A register that reads all bits, and one that reads bit 1."""
    text = _VECTOR.replace("w[1];", "^w;") if notes == [_PARTIAL] else _VECTOR
    payload = _build(tmp_path, text, f"set_false_path {command}")
    assert _listed(tmp_path, payload) == (set() if notes is None else {"x"})
    assert _notes(payload) == (notes or [])


@pytest.mark.parametrize("names", ["*_reg[0]", "*_reg_0_", "*_reg[?]", "*_reg[*]", "x*_reg[0]"])
def test_an_index_behind_a_glob_names_no_one_bit_flop(names: str, tmp_path: Path) -> None:
    """`x0_reg` has no index, so `*_reg[0]` does not name it."""
    text = """module top(input logic ca, cb, input logic [1:0] i, output logic x0, x1);
  logic [1:0] w;
  always_ff @(posedge ca) w <= i;
  always_ff @(posedge cb) x0 <= w[0];
  always_ff @(posedge cb) x1 <= w[1];
endmodule
"""
    payload = _build(tmp_path, text, f"set_false_path -to [get_cells {{{names}}}]")
    assert _listed(tmp_path, payload) == {"x0", "x1"}
    payload = _build(tmp_path, text, "set_false_path -to [get_cells {x*_reg}]")
    assert _listed(tmp_path, payload) == set()


def test_some_bits_of_one_register_and_all_of_another(tmp_path: Path) -> None:
    """The flop of `w[0]` does not reach `x2`, which the same glob names as a whole."""
    text = """module top(input logic ca, cb, input logic [3:0] i, output logic x2);
  logic [3:0] w;
  always_ff @(posedge ca) w[0] <= i[0];
  always_ff @(posedge ca) w[2] <= i[2];
  always_ff @(posedge cb) x2 <= w[2];
endmodule
"""
    for number, names in enumerate(("*2*", "w_reg[2] x2_reg")):
        command = f"set_false_path -to [get_cells {{{names}}}]"
        payload = _build(tmp_path / str(number), text, command)
        assert (payload["cdc_suspects"], _notes(payload)) == ([], [])


@pytest.mark.parametrize(
    ("command", "listed", "notes"),
    [
        # The width is not known: a pattern for all of the register is certain, no other is.
        ("-from [get_cells {w_reg*}]", set(), []),
        ("-from [get_cells {w*}]", set(), []),
        ("-from [get_cells {w_reg[?]}]", {"x"}, [_UNDECIDED]),
        ("-from [get_cells {w_r*_1_}]", {"x"}, [_UNDECIDED]),
        ("-through [get_nets {w[?]}]", {"x"}, [_UNDECIDED]),
    ],
)
def test_a_width_that_is_not_known(
    command: str, listed: set[str], notes: list[str], tmp_path: Path
) -> None:
    text = _VECTOR.replace("logic [3:0] w", "word_t w")
    payload = _build(tmp_path, text, f"set_false_path {command}")
    assert (_listed(tmp_path, payload), _notes(payload)) == (listed, notes)


@pytest.mark.parametrize(
    ("value", "name", "like"),
    [
        (0, "get_pins {s_reg*/Q}", "get_pins s_reg/Q"),
        (0, "get_pins {s*/Q}", "get_pins s_reg/Q"),
        (0, "get_pins {s_reg[?]/Q}", "get_pins s_reg/Q"),
        (0, "get_pins {s_reg_?_/Q}", "get_pins s_reg/Q"),
        (0, "get_nets {s[?]}", "get_nets s"),
        (1, "get_pins {s_reg_[12]_/Q}", "get_pins {s_reg[1]/Q s_reg[2]/Q}"),
        (0, "get_pins {v_r*[0]/Q}", "get_pins {v_reg[0]/Q}"),
        (0, "get_pins {[sv]*_0_/Q}", "get_pins {s_reg[0]/Q v_reg[0]/Q}"),
    ],
)
def test_a_tie(value: int, name: str, like: str, tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / "tie_bits" / "top.sv").read_text()
    glob, listed, none = (
        _build(tmp_path / at, text, *commands)["cdc_suspects"]
        for at, commands in (
            ("a", [f"set_case_analysis {value} [{name}]"]),
            ("b", [f"set_case_analysis {value} [{like}]"]),
            ("c", []),
        )
    )
    assert glob == listed
    assert len(glob) < len(none)


def test_a_tie_that_fits_no_bit(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / "tie_bits" / "top.sv").read_text()
    payload = _build(tmp_path, text, "set_case_analysis 0 [get_pins {s_reg_[4-9]_/Q}]")
    assert "static_suppressed_count" not in payload
    assert _notes(payload) == ["set_case_analysis"]


_CLOCK = """module top(input logic ca, cb, d, output logic q);
  logic [1:0] div;
  logic a;
  always_ff @(posedge ca) div <= div + 1;
  always_ff @(posedge div[1]) a <= d;
  always_ff @(posedge cb) q <= a;
endmodule
"""


@pytest.mark.parametrize(
    ("pin", "notes"),
    [("div_reg*", []), ("d*", []), ("div_reg_[1]_", ["sdc_clock"])],
)
def test_a_clock_is_on_a_whole_register(pin: str, notes: list[str], tmp_path: Path) -> None:
    """One on some bits that a glob names is said to name no net, as before."""
    command = "create_generated_clock -name g -source [get_ports ca] -divide_by 4"
    payload = _build(tmp_path, _CLOCK, f"{command} [get_pins {{{pin}/Q}}]")
    assert _notes(payload) == notes


_VHDL = """library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb : in std_logic; i : in std_logic_vector(3 downto 0);
  x, y : out std_logic); end;
architecture rtl of top is
  signal V : std_logic_vector(3 downto 0);
  signal \\V\\ : std_logic;
begin
  process (ca) begin if rising_edge(ca) then V <= i; end if; end process;
  process (ca) begin if rising_edge(ca) then \\V\\ <= i(0); end if; end process;
  process (cb) begin if rising_edge(cb) then x <= V(2); end if; end process;
  process (cb) begin if rising_edge(cb) then y <= \\V\\; end if; end process;
end;
"""


@pytest.mark.parametrize(
    ("cell", "listed"),
    [
        ("v_reg*", {"y"}),
        ("V_REG*", {"y"}),
        ("v_REG[?]", {"y"}),
        ("V_r*_[0-3]_", {"y"}),
        ("V_r*_[13]_", {"x", "y"}),  # as `v_reg_2_`: which bit is read is not known here
        ("*_reg*", set()),
    ],
)
def test_vhdl_names_in_any_case(cell: str, listed: set[str], tmp_path: Path) -> None:
    command = f"set_false_path -from [get_cells {{{cell}}}]"
    payload = _build(tmp_path, _VHDL, command, name="top.vhd")
    lines = _VHDL.splitlines()
    found = {
        str(re.findall(r"(\w+) <=", lines[int(re.findall(r"@(\d+)", row["reader_id"])[-1]) - 1])[0])
        for row in payload["cdc_suspects"]
    }
    assert found == listed


def test_a_large_memory_is_not_read_bit_by_bit(tmp_path: Path) -> None:
    text = _VECTOR.replace("[3:0] w;", "[31:0] w [0:65535];").replace("w <= i", "w[i] <= 1")
    text = text.replace("w[1]", "w[1][1]")
    whole = _build(tmp_path, text, "set_false_path -from [get_cells {w_r*}]")
    some = _build(tmp_path, text, "set_false_path -from [get_cells {w_r*_1_}]")
    assert (_listed(tmp_path, whole), _notes(some)) == (set(), [_UNDECIDED])


def test_the_forms_of_a_name() -> None:
    assert every_bit("pins", "u/v_reg[1?]/Q", "from", "/") == "u/v_reg[*]/Q"
    assert every_bit("cells", "u/v_reg_1__?_", "from", "/") == "u/v_reg[*]"
    assert every_bit("nets", "u/v[?][3]", "through", "/") == "u/v[*]"
    for name in ("u/v_reg[*]", "u/v_reg[3]", "u/v_reg_3_", "u/v*", "u/v_[ab]"):
        assert every_bit("cells", name, "from", "/") is None
    assert every_dc_bit("u/v_?_") == "u/v[*]"
    assert every_dc_bit("u/v_3_") is None
    assert cell_glob("v_reg") is None
    assert cell_glob("a*_reg[3]") is None
    assert cell_glob("w_reg[13]") is None


def test_update_is_a_build(tmp_path: Path, fixtures_dir: Path) -> None:
    text = _text(fixtures_dir)
    old, new = tmp_path / "old", tmp_path / "new"
    command = "set_false_path -from [get_cells {u/ab_reg* u/w_reg[1?]}]"
    _build(old, text)
    (old / "c.sdc").write_text(f"{_CLOCKS}{command}\n")
    run_update(old, options=_OPTIONS)
    assert _payload(old) == _build(new, text, command)
    # A width, and then a name, changes; the SDC does not.
    for edit, listed in (
        (("logic [15:0] w;", "logic [12:0] w;"), None),
        (("ab2", "ab_reg2"), {"rab_reg2"}),
        (("ab", "xb"), {"rxb", "rxb_reg2"}),
    ):
        text = text.replace(*edit)
        for root in (old, new):
            (root / "top.sv").write_text(text)
        run_update(old, options=_OPTIONS)
        run_build(new, options=_OPTIONS)
        payload = _payload(old)
        assert payload == _payload(new)
        if listed == {"rab_reg2"}:
            assert not listed & _listed(old, payload)
        elif listed:
            assert listed <= _listed(old, payload)


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    root = tmp_path / "r"
    shutil.copytree(fixtures_dir / "sdc_name_globs", root)
    run_build(root, options=_OPTIONS)
    payload = _payload(root)
    waived = _W_10_TO_15 | {"rab", "rk_0_1", "rk_1_1", "rk_2_1", "rg_1", "rg_2"} | _V
    assert _listed(root, payload) == _READERS - waived
    assert _notes(payload) == [_NONE]
