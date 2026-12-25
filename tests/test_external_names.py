"""External names of VHDL, ``<<signal .tb.u.q : std_logic>>`` (#571)."""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.names import external_name, external_path, read_external_names
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_H = "library ieee; use ieee.std_logic_1164.all;\n"
_PR = (
    _H + "entity pr is port (c, d : in std_logic; o : out std_logic); end;\n"
    "architecture rtl of pr is\n  signal q : std_logic; signal w : std_logic_vector(3 downto 0);\n"
    "  constant K : std_logic := '1';\nbegin\n"
    "  process (c) begin if rising_edge(c) then q <= d; w <= (others => d); end if; end process;\n"
    "  o <= q;\nend;\n"
)
_CH = (
    _H + "entity ch is port (c, i : in std_logic; r : out std_logic); end;\n"
    "architecture rtl of ch is begin\n"
    "  process (c) begin if rising_edge(c) then r <= %s; end if; end process;\nend;\n"
)
_FF = "process (cb) begin if rising_edge(cb) then %s end if; end process;\n"
_U_C = "u_c : entity work.ch port map (c => cb, i => d, r => r);\n"
#: A register `gq` on `ca`, for the declarative part of a generate or block.
_GQ = (
    "signal gq : std_logic; begin\n"
    "process (ca) begin if rising_edge(ca) then gq <= d; end if; end process;\n"
)


def _ext(path: str) -> str:
    return f"<<signal {path} : std_logic>>"


def _top(body: str, decl: str = "") -> str:
    return (
        _H + "entity top is port (ca, cb, d : in std_logic; q, r : out std_logic); end;\n"
        f"architecture rtl of top is\n  signal a_q, m, z : std_logic;\n{decl}\nbegin\n"
        "u_p : entity work.pr port map (c => ca, d => d, o => open);\n"
        "process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;\n"
        f"{body}end;\n"
    )


def _build(
    root: Path, files: dict[str, str] | str, tops: tuple[str, ...] = ()
) -> tuple[Any, dict[str, Any], list[str]]:
    """The graph, the clock summary, on which both builders agree, and the warnings."""
    for name, text in ({"t.vhd": files} if isinstance(files, str) else files).items():
        (root / name).write_text(text)
    report = run_build(root, options=BuildOptions())
    assert report.parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph, tops=tops)
    with store._connect() as conn:
        assert clock_summary_sql(conn, tops=tops) == payload
    if not tops:
        assert json.loads(store.load_summary("clock_domains") or "") == payload
    return graph, payload, report.warnings


def _nets(payload: dict[str, Any]) -> list[str]:
    return sorted(e["signal_name"] for e in payload["cdc_suspects"])


_CASES = {
    "down": (["q"], _top(_FF % f"q <= {_ext('u_p.q')};")),
    "from_the_top": (["q"], _top(_FF % f"q <= {_ext('.top.u_p.q')};")),
    "any_case": (["q"], _top(_FF % "q <= << SIGNAL .TOP.U_P.Q : std_logic >>;")),
    "over_lines": (["q"], _top(_FF % "q <= <<signal -- a : b\n u_p.\n q\n : std_logic\n>>;")),
    "logic": (["q"], _top(_FF % f"q <= d and {_ext('u_p.q')};")),
    "condition": (["q"], _top(_FF % f"if {_ext('u_p.q')} = '1' then q <= d; end if;")),
    "concurrent": (["m"], _top(f"m <= {_ext('u_p.q')} and d;\n" + _FF % "q <= m;")),
    "element": (
        ["w"],
        _top(_FF % "q <= <<signal u_p.w : std_logic_vector(3 downto 0)>>(2);"),
    ),
    "output": (["o"], _top(_FF % f"q <= {_ext('u_p.o')};")),
    "alias": (["q"], _top(_FF % "q <= x;", f"alias x is {_ext('u_p.q')};")),
    "alias_element": (
        ["w"],
        _top(_FF % "q <= x(1);", "alias x is <<signal u_p.w : std_logic_vector(3 downto 0)>>;"),
    ),
    # The path of an alias starts where that is declared.
    "alias_used_in_a_block": (
        ["q"],
        _top(
            "b : block begin " + _FF % "q <= x;" + "end block;\n",
            f"alias x is {_ext('u_p.q')};",
        ),
    ),
    "alias_in_a_generate": (
        ["gq"],
        _top(
            f"g : if true generate signal gq : std_logic; alias x is {_ext('gq')}; begin\n"
            "process (ca) begin if rising_edge(ca) then gq <= d; end if; end process;\n"
            "b : block begin " + _FF % "q <= x;" + "end block; end generate;\n"
        ),
    ),
    "alias_out_of_a_generate": (
        ["q"],
        _top(
            f"g : if true generate alias x is {_ext('^.u_p.q')}; begin\n"
            "b : block begin " + _FF % "q <= x;" + "end block; end generate;\n"
        ),
    ),
    "alias_out_of_the_unit": (
        ["a_q"],
        _top(_U_C)
        + (_CH % "x")
        .replace(
            "is begin",
            f"is begin\nb : block alias x is {_ext('^.^.a_q')}; begin c : block begin",
        )
        .replace("end process;", "end process; end block; end block;"),
    ),
    "alias_of_alias": (
        ["q"],
        _top(_FF % "q <= y;", f"alias x is {_ext('u_p.q')}; alias y is x;"),
    ),
    "up": (["a_q"], _top(_U_C) + _CH % _ext("^.a_q")),
    "up_and_down": (["q"], _top(_U_C) + _CH % _ext("^.u_p.q")),
    "up_from_the_top": (["a_q"], _top(_U_C) + _CH % _ext(".top.a_q")),
    "up_out_of_a_generate": (
        ["a_q"],
        _top(f"g : if true generate {_U_C} end generate;\n") + _CH % _ext("^.^.a_q"),
    ),
    "up_to_the_generate": (
        ["gq"],
        _top(f"g : if true generate {_GQ}{_U_C} end generate;\n") + _CH % _ext("^.gq"),
    ),
    "out_of_a_generate": (
        ["a_q"],
        _top("g : if true generate " + _FF % f"q <= {_ext('^.a_q')};" + "end generate;\n"),
    ),
    "into_a_generate": (
        ["gq"],
        _top(f"g : if true generate {_GQ} end generate;\n" + _FF % f"q <= {_ext('g.gq')};"),
    ),
    "into_a_loop": (
        ["gq"],
        _top(
            f"g : for i in 0 to 1 generate {_GQ} end generate;\n" + _FF % f"q <= {_ext('g(0).gq')};"
        ),
    ),
    "into_a_block": (
        ["gq"],
        _top(f"b : block {_GQ} end block;\n" + _FF % f"q <= {_ext('b.gq')};"),
    ),
    "actual": (
        ["i"],
        _top(f"u_c : entity work.ch port map (c => cb, i => {_ext('u_p.q')}, r => r);\n")
        + _CH % "i",
    ),
    "another_top": (
        ["x"],
        _top(_FF % f"q <= {_ext('.other.x')};")
        + _H
        + "entity other is port (k, d : in std_logic); end;\narchitecture a of other is "
        "signal x : std_logic; begin process (k) begin if rising_edge(k) then x <= d; end if; "
        "end process; end;\n",
    ),
    # `gq` of the block is nearer, but `^.` leaves it.
    "the_region_that_is_named": (
        [],
        _top(
            f"b : block {_GQ}"
            + _FF % f"q <= {_ext('^.gq')};"
            + "end block;\nc : block signal z : std_logic; begin end block;\n",
            "signal gq : std_logic;",
        ),
    ),
    "same_clock": (
        [],
        _top(
            f"process (ca) begin if rising_edge(ca) then q <= {_ext('u_p.q')}; end if; "
            "end process;\n"
        ),
    ),
    "constant": ([], _top(_FF % "q <= <<constant u_p.K : std_logic>>;")),
    "in_a_comment": ([], _top(f"-- q <= {_ext('u_p.q')};\n" + _FF % "q <= d;")),
}


@pytest.mark.parametrize("case", list(_CASES))
def test_a_name(tmp_path: Path, case: str) -> None:
    want, text = _CASES[case]
    _graph, payload, warnings = _build(tmp_path, text + _PR)
    assert _nets(payload) == want
    assert not warnings


def test_a_signal_of_a_package(tmp_path: Path) -> None:
    text = (
        _H
        + "package pk is signal v : std_logic; end;\n"
        + _top(
            "process (ca) begin if rising_edge(ca) then work.pk.v <= d; end if; end process;\n"
            + _FF % f"q <= {_ext('@work.pk.v')};"
        )
    )
    assert _nets(_build(tmp_path, text + _PR)[1]) == ["v"]


def test_a_write_and_a_clock(tmp_path: Path) -> None:
    """A target of another unit, and a clock pin found by name: reading it in
    ``rising_edge`` is no crossing."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    sink = (
        _H
        + "entity sk is port (c : in std_logic; r : out std_logic); end;\narchitecture a of sk is"
        " signal x : std_logic; begin\nprocess (c) begin if rising_edge(c) then r <= x; end if; "
        "end process; end;\n"
    )
    text = _top(
        f"process (ca) begin if rising_edge(ca) then {_ext('u_s.x')} <= d; end if; end process;\n"
        "u_s : entity work.sk port map (c => cb, r => r);\n"
    )
    assert _nets(_build(tmp_path / "a", text + _PR + sink)[1]) == ["x"]
    name = _ext("u_p.q")
    text = _top(
        f"process ({name}) begin if rising_edge({name}) then z <= d; end if; end process;\n"
        + _FF % "q <= z;"
    )
    (row,) = _build(tmp_path / "b", text + _PR)[1]["cdc_suspects"]
    assert (row["signal_name"], row["driver_domain"], row["reader_domain"]) == ("z", "q", "cb")


@pytest.mark.parametrize("where", ["package", "entity"])
def test_an_alias_in_another_file(tmp_path: Path, where: str) -> None:
    alias = f"alias x : std_logic is {_ext('.top.u_p.q')};"
    text = _top(_FF % "q <= x;")
    ports = "entity top is port (ca, cb, d : in std_logic; q, r : out std_logic); end;\n"
    if where == "package":
        first = _H + f"package pk is {alias} end;\n"
        text = text.replace("_1164.all;", "_1164.all; use work.pk.all;", 1)
    else:
        first = _H + ports.replace("end;", f"{alias} end;")
        text = text.replace(ports, "")
    _graph, payload, warnings = _build(tmp_path, {"a.vhd": first, "t.vhd": text, "z.vhd": _PR})
    assert _nets(payload) == ["q"]
    assert not warnings


@pytest.mark.parametrize("kind", ["signal", "variable"])
def test_a_name_that_leads_nowhere(tmp_path: Path, kind: str) -> None:
    text = _top(_FF % f"q <= <<{kind} u_p.Gone : std_logic>>;")
    _graph, payload, warnings = _build(tmp_path, text + _PR)
    assert _nets(payload) == []
    (warning,) = warnings
    assert "`<<u_p.gone>>` in `rtl`: no such net in the design" in warning


def test_no_search_as_in_systemverilog(tmp_path: Path) -> None:
    """``a_q`` is in the architecture around the instance, but the name says no ``^.``."""
    _graph, payload, warnings = _build(tmp_path, _top(_U_C) + _CH % _ext("u_p.q") + _PR)
    assert _nets(payload) == []
    assert len(warnings) == 1


_SYNC = (
    "module dut(input logic ca, cb, d, output logic o);\n  logic q, s0;\n"
    "  always_ff @(posedge ca) q <= d;\n"
    "  always_ff @(posedge cb) begin s0 <= q; o <= s0; end\nendmodule\n"
)
_TB = (
    _H + "entity tb is end;\narchitecture t of tb is signal ca, cb, d, o, x : std_logic; begin\n"
    "u_d : entity work.dut port map (ca => ca, cb => cb, d => d, o => o);\n"
    + _FF % f"x <= {_ext('.tb.u_d.s0')};"
    + "end;\n"
)


@pytest.mark.parametrize("tops", [(), ("tb",)])
def test_a_vhdl_testbench_on_a_systemverilog_design(tmp_path: Path, tops: tuple[str, ...]) -> None:
    """It looks at the first stage of a synchronizer, which breaks it only in a unit of
    ``[build] top``."""
    _graph, payload, warnings = _build(tmp_path, {"dut.sv": _SYNC, "tb.vhd": _TB}, tops)
    (row,) = payload["cdc_suspects"]
    assert not warnings
    if tops:
        assert row["synchronizer"] is None
    else:
        assert row["synchronizer"]["kind"] == "n_flop"
        assert row["read_by_name"] == ["tb"]


@pytest.mark.parametrize(
    ("text", "stored"),
    [
        ("<<signal .tb.U.q : std_logic>>", r"\<<.tb.u.q>>\ "),
        ("<<signal ^ . ^ . u . q : t>>", r"\<<^.^.u.q>>\ "),
        ("<<signal g( I ).q : t>>", r"\<<g[I].q>>\ "),
        ("<<variable u.v : t>>", r"\<<u.v>>\ "),
        (r"<<signal u.\A.b:\ : t>>", r"\<<u.\\A.b:\\>>\ "),
        ("<<signal @Work.pk.V : t>>", "work.pk.v "),
        ("<<constant u.k : t>>", "<<constant u.k : t>> "),
        ('x <= "<<signal u.q : t>>";', 'x <= "<<signal u.q : t>>"; '),
        ("<<signal u.q\n : t\n>>", "\\<<u.q>>\\\n\n "),
    ],
)
def test_the_stored_form(text: str, stored: str) -> None:
    found = read_external_names(text + " ")
    assert found == stored
    if found.startswith("\\"):
        path = external_path(found.split("\n")[0].strip())
        assert path is not None
        assert external_name(path) == found.split("\n")[0].strip()


def test_other_extended_identifiers_are_no_paths() -> None:
    for name in ("\\a.b\\", "\\<<\\", "\\<<>>\\", "\\<<1>>\\", "u.q"):
        assert external_path(name) is None


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / "external_names" / "design.vhd").read_text()
    _graph, payload, warnings = _build(tmp_path, text)
    assert _nets(payload) == ["a_q", "a_q", "bus4", "g_q", "i", "q", "taken"]
    assert not warnings


def _design(rng: random.Random) -> tuple[str, list[str]]:
    """A chain of entities, each with a register, which others read by name, and the
    readers on the other clock."""
    count = rng.randint(2, 4)
    swap = [rng.random() < 0.5 for _ in range(count)]
    clock = [rng.randrange(2) for _ in range(count)]
    reads = [(rng.randrange(count), rng.randrange(count), rng.randrange(2)) for _ in range(5)]
    # Whether `c0` of an entity is the second clock of `e0`.
    turned = [sum(swap[:at]) % 2 for at in range(count)]
    out, crossing = [], []
    for at in range(count):
        c = clock[at]
        lines = [
            _H + f"entity e{at} is port (c0, c1, d : in std_logic); end;",
            f"architecture rtl of e{at} is signal r, {', '.join(f'x{n}' for n in range(5))} : "
            "std_logic; begin",
            f"process (c{c}) begin if rising_edge(c{c}) then r <= d; end if; end process;",
        ]
        for n, (reader, target, ck) in enumerate(reads):
            if reader != at:
                continue
            first = at if rng.random() < 0.7 or target < at else None
            if target < at:  # out of the block and the unit, each time
                path = "^.^." * (at - target) + "r"
            else:
                steps = range((first or 0) + 1, target + 1)
                path = ("" if first is not None else ".e0.") + "".join(f"g.u{i}." for i in steps)
                path += "r"
            lines.append(
                f"process (c{ck}) begin if rising_edge(c{ck}) then x{n} <= {_ext(path)}; "
                "end if; end process;"
            )
            if ck ^ turned[at] != clock[target] ^ turned[target]:
                crossing.append(f"x{n}")
        if at + 1 < count:
            a, b = ("c1", "c0") if swap[at] else ("c0", "c1")
            lines.append(
                f"g : block begin u{at + 1} : entity work.e{at + 1} "
                f"port map (c0 => {a}, c1 => {b}, d => d); end block;"
            )
        out.append("\n".join([*lines, "end;"]))
    return "\n".join(out) + "\n", sorted(crossing)


@pytest.mark.parametrize("seed", range(12))
def test_random_paths(tmp_path: Path, seed: int) -> None:
    text, crossing = _design(random.Random(seed))
    _graph, payload, warnings = _build(tmp_path, text)
    lines = text.split("\n")
    readers = [
        lines[int(e["reader_id"].rpartition("@")[2]) - 1].split(" then ")[1].split(" ")[0]
        for e in payload["cdc_suspects"]
    ]
    assert sorted(readers) == crossing
    assert not warnings
