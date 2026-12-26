"""Synchronizers in VHDL processes (#796).

``a_q`` is written on ``ca``. The VHDL parser recorded nothing of what a process loads its
registers with, so that each crossing into one read ``unknown``, a good synchronizer too.
"""

from __future__ import annotations

import json
import re
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CONTEXT = "library ieee; use ieee.std_logic_1164.all; use ieee.numeric_std.all;\n"
_TOP = f"""{_CONTEXT}
entity top is
  port (ca, cb, rst_n, e, d : in std_logic; bus1 : in std_logic_vector(3 downto 0);
        z : out std_logic; zz : out std_logic_vector(3 downto 0));
end entity;
architecture rtl of top is
  signal a_q, s1, s2, s3 : std_logic;
  signal s : std_logic_vector(1 downto 0);
  signal aw, b_q, h1, h2 : std_logic_vector(3 downto 0);
  signal count, gc, g1, g2 : unsigned(3 downto 0);
begin
  process (ca) begin if rising_edge(ca) then a_q <= d; aw <= bus1; end if; end process;
  process (cb) begin if rising_edge(cb) then b_q <= bus1; end if; end process;
  @@
end architecture;
"""
_FLOPS = "s1 <= a_q; s2 <= s1;"


def _clocked(body: str, variables: str = "") -> str:
    return f"process (cb) {variables} begin if rising_edge(cb) then {body} end if; end process;\n"


def _rows(root: Path) -> list[dict[str, Any]]:
    """The crossings; both builders and the database agree on them."""
    store = SqliteStore(default_db_path(root))
    payload: dict[str, Any] = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    rows: list[dict[str, Any]] = payload["cdc_suspects"]
    return rows


def _verdict(row: dict[str, Any]) -> str:
    sync = row["synchronizer"]
    return f"{sync['kind']} {sync['stages'] or ''}".strip() if sync else str(row["why"])


def _verdicts(root: Path, body: str) -> dict[str, str]:
    (root / "top.vhd").write_text(_TOP.replace("@@", body))
    assert not run_build(root).parse_error_count
    return {row["signal_name"]: _verdict(row) for row in _rows(root)}


_V = "variable v : std_logic;"
_K = "variable k : integer range 0 to 3;"
_RESET = "s1 <= '0'; s2 <= '0';"
_REGISTERS = {
    # The templates of a clocked process.
    "rising_edge": (_clocked(_FLOPS), "n_flop 2"),
    "event": (
        f"process (cb) begin if cb'event and cb = '1' then {_FLOPS} end if; end process;",
        "n_flop 2",
    ),
    "wait": (f"process begin wait until rising_edge(cb); {_FLOPS} end process;", "n_flop 2"),
    "wait at the end": (f"process begin {_FLOPS} wait until cb = '1'; end process;", "n_flop 2"),
    "async reset": (
        f"process (cb, rst_n) begin if rst_n = '0' then {_RESET} elsif rising_edge(cb) then"
        f" {_FLOPS} end if; end process;",
        "n_flop 2",
    ),
    "async reset, nested": (
        f"process (cb, rst_n) begin if rst_n = '0' then {_RESET} else if rising_edge(cb) then"
        f" {_FLOPS} end if; end if; end process;",
        "n_flop 2",
    ),
    "sync reset": (
        _clocked(f"if rst_n = '0' then {_RESET} else {_FLOPS} end if;"),
        "n_flop 2",
    ),
    "enable": (_clocked(f"if e = '1' then {_FLOPS} end if;"), "n_flop 2"),
    "case": (
        _clocked("case e is when '1' => s1 <= a_q; when others => s1 <= '0'; end case; s2 <= s1;"),
        "n_flop 2",
    ),
    "two processes": (_clocked("s1 <= a_q;") + _clocked("s2 <= s1;"), "n_flop 2"),
    "delays": (_clocked("s1 <= a_q after 1 ns; s2 <= transport s1 after 1 ns;"), "n_flop 2"),
    "conversions": (_clocked("s1 <= to_x01(a_q); s2 <= std_logic'(s1);"), "n_flop 2"),
    "inverted": (_clocked("s1 <= not a_q; s2 <= s1;"), "n_flop 2"),
    # Shift registers.
    "shift up": (_clocked("s <= s(0) & a_q;"), "n_flop 2"),
    "shift down": (_clocked("s <= a_q & s(1);"), "n_flop 2"),
    "shift by bits": (_clocked("s(0) <= a_q; s(1) <= s(0);"), "n_flop 2"),
    "shift in a loop": (
        _clocked("h1(0) <= a_q; for i in 1 to 3 loop h1(i) <= h1(i - 1); end loop;"),
        "n_flop 2",
    ),
    "concurrent shift": ("s <= s(0) & a_q when rising_edge(cb);", "n_flop 2"),
    "concurrent shift, reset": (
        "s <= \"00\" when rst_n = '0' else s(0) & a_q when rising_edge(cb) and e = '1';",
        "n_flop 2",
    ),
    "concurrent, held": ("s <= s(1) & a_q when rising_edge(cb);", "no_synchronizer"),
    "concurrent shift, gated": ("s <= s(0) & (a_q and e) when rising_edge(cb);", "logic_in_chain"),
    # What is no second register.
    "one flop": (_clocked("s2 <= a_q;"), "no_synchronizer"),
    "held": (
        _clocked("if e = '1' then s2 <= a_q; else s2 <= s2; end if;"),
        "no_synchronizer",
    ),
    "held by bits": (
        _clocked("if e = '1' then s(0) <= a_q; else s <= s(1) & s(0); end if;"),
        "no_synchronizer",
    ),
    "held through a variable": (
        _clocked("s2 <= a_q; if e = '1' then v := s2; s2 <= v; end if;", _V),
        "no_synchronizer",
    ),
    "toggled": (_clocked("s2 <= a_q; if e = '1' then s2 <= not s2; end if;"), "logic_in_chain"),
    # Logic.
    "gate": (_clocked("s1 <= a_q and e; s2 <= s1;"), "logic_in_chain"),
    "condition": (_clocked("if a_q = '1' then s2 <= e; end if;"), "logic_in_chain"),
    "index": (
        _clocked("s1 <= b_q(to_integer(unsigned'(a_q & a_q))); s2 <= s1;"),
        "logic_in_chain",
    ),
    "async load": (
        "process (cb, rst_n) begin if rst_n = '0' then s2 <= a_q; elsif rising_edge(cb) then"
        " s2 <= e; end if; end process;",
        "logic_in_chain",
    ),
    "first stage used": (
        _clocked(_FLOPS + " s3 <= s1 and e;") + "zz(0) <= s3;",
        "logic_in_chain",
    ),
    # Variables.
    "variable": (_clocked("v := a_q; s1 <= v; s2 <= s1;", _V), "n_flop 2"),
    "variable, gated": (
        _clocked("v := a_q; if e = '1' then v := v and s3; end if; s1 <= v; s2 <= s1;", _V),
        "logic_in_chain",
    ),
    "variable in a condition": (
        _clocked("v := a_q; if v = '1' then s1 <= e; end if; s2 <= s1;", _V),
        "logic_in_chain",
    ),
    "counter": (
        _clocked(f"if k = 3 then {_FLOPS} k := 0; else k := k + 1; end if;", _K),
        "n_flop 2",
    ),
    "counter of the net": (
        _clocked("if k = 3 then s2 <= e; k := 0; elsif a_q = '1' then k := k + 1; end if;", _K),
        "logic_in_chain",
    ),
    # Not understood: a variable that is a register itself, a call, a gated clock edge.
    "variable that is a stage": (_clocked("s2 <= v; v := a_q;", _V), "unknown"),
    "procedure": (_clocked("load(s1, a_q); s2 <= a_q;"), "unknown"),
    "edge in a condition": (
        f"process (cb) begin if e = '1' then if rising_edge(cb) then {_FLOPS} end if; end if;"
        " end process;",
        "unknown",
    ),
    # Between the two flops, or in front of them.
    "copy between": (
        _clocked("s1 <= a_q;") + "s3 <= s1;\n" + _clocked("s2 <= s3;"),
        "n_flop 2",
    ),
    "gate between": (
        _clocked("s1 <= a_q;") + "s3 <= s1 and e;\n" + _clocked("s2 <= s3;"),
        "logic_in_chain",
    ),
    "process between": (
        _clocked("s1 <= a_q;")
        + "process (all) begin s3 <= not s1; end process;\n"
        + _clocked("s2 <= s3;"),
        "n_flop 2",
    ),
    "copy in front": ("s3 <= a_q;\n" + _clocked("s1 <= s3; s2 <= s1;"), "n_flop 2"),
    "gate in front": (
        "s3 <= a_q and e;\n" + _clocked("s1 <= s3; s2 <= s1;"),
        "logic_before_sync",
    ),
    "when in front": (
        "s3 <= a_q when e = '1' else '0';\n" + _clocked("s1 <= s3; s2 <= s1;"),
        "logic_before_sync",
    ),
    "select in front": (
        "with e select s3 <= a_q when '1', '0' when others;\n" + _clocked("s1 <= s3; s2 <= s1;"),
        "logic_before_sync",
    ),
    "if in front": (
        "process (all) begin s3 <= '0'; if e = '1' then s3 <= a_q; end if; end process;\n"
        + _clocked("s1 <= s3; s2 <= s1;"),
        "logic_before_sync",
    ),
}


@pytest.mark.parametrize("name", _REGISTERS)
def test_the_registers_of_a_process(tmp_path: Path, name: str) -> None:
    body, verdict = _REGISTERS[name]
    source = "s3" if name.endswith("in front") else "a_q"
    last = "s(1)" if "s <=" in body or "s(1)" in body else "h1(3)" if "h1" in body else "s2"
    assert _verdicts(tmp_path, f"{body}\n  z <= {last};") == {source: verdict}


@pytest.mark.parametrize(
    ("make", "verdict"),
    [
        ("count", "multi_bit_n_flop 2"),
        ("count xor shift_right(count, 1)", "gray 2"),
        ("(count srl 1) xor count", "gray 2"),
        ("count xor ('0' & count(3 downto 1))", "gray 2"),
        ("count xor shift_right(count, 2)", "multi_bit_n_flop 2"),
        ("count xor ('1' & count(3 downto 1))", "multi_bit_n_flop 2"),
    ],
)
def test_a_counter_that_crosses(tmp_path: Path, make: str, verdict: str) -> None:
    body = (
        f"process (ca) begin if rising_edge(ca) then count <= count + 1; gc <= {make}; end if;"
        " end process;\n" + _clocked("g1 <= gc; g2 <= g1;") + "zz <= std_logic_vector(g2);"
    )
    assert _verdicts(tmp_path, body) == {"gc": verdict}


def test_data_under_a_synchronized_enable(tmp_path: Path) -> None:
    body = _clocked(_FLOPS) + _clocked("if s2 = '1' then h1 <= aw; end if;") + "zz <= h1;"
    assert _verdicts(tmp_path, body) == {"a_q": "n_flop 2", "aw": "handshake"}
    assert _verdicts(tmp_path, body.replace("if s2", "if s1") + "z <= s2;") == {
        "a_q": "logic_in_chain",
        "aw": "no_synchronizer",
    }


_BITS = {
    "constant": ("h1 <= aw(2 downto 0) & '0';", "1110"),
    "constant bit": ("h1(3 downto 1) <= aw(2 downto 0); h1(0) <= '0';", "1110"),
    "in a process": ("process (aw) begin h1 <= aw(2 downto 0) & '0'; end process;", "1110"),
    "two parts": (
        "process (all) begin h1(1 downto 0) <= aw(1 downto 0); h1(3 downto 2) <= b_q(1 downto 0);"
        " end process;",
        "0011",
    ),
    "loop up": (
        "process (all) begin for i in 0 to 1 loop h1(i) <= aw(i); h1(i + 2) <= b_q(i); end loop;"
        " end process;",
        "0011",
    ),
    "loop down": (
        "process (all) begin for i in 1 downto 0 loop h1(i) <= b_q(i); h1(i + 2) <= aw(i);"
        " end loop; end process;",
        "1100",
    ),
    "loop over a range": (
        "process (all) begin for i in s'range loop h1(i) <= aw(i); h1(i + 2) <= b_q(i); end loop;"
        " end process;",
        "0011",
    ),
    "loop with a choice": (
        "process (all) begin for i in 0 to 1 loop if e = '1' then h1(i) <= aw(i); else"
        " h1(i) <= '0'; end if; h1(i + 2) <= b_q(i); end loop; end process;",
        "0011",
    ),
    "variable": (
        "process (all) variable v : std_logic; begin h1 <= b_q; v := aw(0); h1(2) <= v;"
        " end process;",
        "0100",
    ),
    "variable, by a step": (
        "process (all) variable u, v : std_logic; begin h1 <= b_q; v := aw(0); u := not v;"
        " h1(2) <= u; end process;",
        "0100",
    ),
    "variable index": (
        "process (all) variable k : integer; begin h1 <= b_q; k := 1; h1(k) <= aw(k + 1);"
        " end process;",
        "0010",
    ),
    "condition": (
        "process (all) begin h1 <= b_q; if aw(3) = '1' then h1(0) <= '0'; end if; end process;",
        "1111",  # a condition is one of all that the process does
    ),
}


@pytest.mark.parametrize("name", _BITS)
def test_the_bits_of_a_combinational_process(tmp_path: Path, name: str) -> None:
    body, bits = _BITS[name]
    found = [
        "h1" in _verdicts(tmp_path, f"{body}\n  {_clocked(f's1 <= h1({bit});')}  z <= s1;")
        for bit in range(3, -1, -1)
    ]
    assert "".join(str(int(crosses)) for crosses in found) == bits


def test_an_alias_of_another_file(tmp_path: Path) -> None:
    """``x`` is ``v(3 downto 2)``: what it is given is not lost."""
    (tmp_path / "a.vhd").write_text(
        f"{_CONTEXT}package p is signal v : std_logic_vector(3 downto 0);\n"
        "alias x : std_logic_vector(1 downto 0) is v(3 downto 2); end package;\n"
    )
    body = (
        "process (all) begin x <= aw(1 downto 0); v(1 downto 0) <= b_q(1 downto 0); end process;\n"
        + _clocked("s1 <= v(3);")
        + "z <= s1;"
    )
    (tmp_path / "top.vhd").write_text(
        _TOP.replace("entity top is", "use work.p.all;\nentity top is").replace("@@", body)
    )
    run_build(tmp_path)
    assert [row["driver_domain"] for row in _rows(tmp_path)] == ["ca"]


@pytest.mark.parametrize(
    ("use", "index", "verdict"),
    [
        ("work.p.all", "K", "n_flop 2"),
        ("work.p.k", "K + 1", "n_flop 2"),
        ("work.p", "p.K", "n_flop 2"),
        ("work.p.all", "to_integer(n)", "logic_in_chain"),
        ("work.p.all", "L", "logic_in_chain"),  # nothing declares it
    ],
)
def test_a_constant_of_a_package_is_no_multiplexer(
    tmp_path: Path, use: str, index: str, verdict: str
) -> None:
    (tmp_path / "a.vhd").write_text(
        f"{_CONTEXT}package p is constant K : integer := 1;\n"
        + ("signal n : unsigned(1 downto 0);\n" if use != "work.p" else "")
        + "end package;\n"
    )
    text = _TOP.replace("entity top is", f"use {use};\nentity top is")
    body = _clocked(f"s1 <= aw({index}); s2 <= s1;") + "z <= s2;"
    (tmp_path / "top.vhd").write_text(text.replace("@@", body))
    run_build(tmp_path)
    assert [_verdict(row) for row in _rows(tmp_path)] == [verdict]


@pytest.mark.parametrize("where", ["architecture rtl", "entity top", "process (cb) "])
def test_a_constant_of_the_unit_is_no_multiplexer(tmp_path: Path, where: str) -> None:
    text = _TOP.replace("@@", _clocked("s1 <= aw(K); s2 <= s1;") + "z <= s2;")
    head, rest = text[: text.rindex(where)], text[text.rindex(where) :]
    begin = "end" if where.startswith("entity") else "begin"
    rest = rest.replace(begin, f"constant K : integer := 1;\n{begin}", 1)
    (tmp_path / "top.vhd").write_text(head + rest)
    run_build(tmp_path)
    assert [_verdict(row) for row in _rows(tmp_path)] == ["n_flop 2"]


def test_through_entities(tmp_path: Path) -> None:
    cell = (
        f"{_CONTEXT}entity sync is port (ck, d : in std_logic; q : out std_logic); end entity;\n"
        "architecture rtl of sync is signal m : std_logic; begin\n"
        "process (ck) begin if rising_edge(ck) then m <= d; q <= m; end if; end process;\n"
        "end architecture;\n"
    )
    (tmp_path / "sync.vhd").write_text(cell)
    body = "u : entity work.sync port map (ck => cb, d => a_q, q => s2);\n  z <= s2;"
    assert list(_verdicts(tmp_path, body).values()) == ["n_flop 2"]
    (tmp_path / "sync.vhd").write_text(cell.replace("m <= d;", "m <= d and q;"))
    run_update(tmp_path)
    assert [_verdict(row) for row in _rows(tmp_path)] == ["logic_in_chain"]


@pytest.mark.parametrize(
    "body",
    [
        "s3 <= not a_q; process (cb, rst_n) variable v : std_logic; begin if rst_n = '0' then "
        "s1 <= '0'; s2 <= '0'; elsif rising_edge(cb) then v := s3; s1 <= v; s2 <= s1; end if; "
        "end process; z <= s2;",
        "s <= s(0) & a_q when rising_edge(cb); z <= s(1);",
    ],
    ids=["process", "concurrent"],
)
@pytest.mark.parametrize("comment", [" -- '1' \"\n", " /* a; */ "], ids=["line", "block"])
def test_a_comment_changes_no_verdict(tmp_path: Path, body: str, comment: str) -> None:
    """Behind each token in turn, and behind all of them. One before the `(` of `rising_edge`
    hid the crossing."""
    ends = [m.end() for m in re.finditer(r"'.'|<=|:=|\w+|[^\s\w]", body)]
    texts = [body[:end] + comment + body[end:] for end in ends]
    pieces = [body[a:b] for a, b in pairwise([0, *ends])]
    for text in (body, comment.join(pieces), *texts):
        assert set(_verdicts(tmp_path, text).values()) == {"n_flop 2"}, text


def test_what_looks_like_a_comment_is_kept(tmp_path: Path) -> None:
    """In a string, an extended identifier and behind a character literal of a quote."""
    body = (
        "\\s--3\\ <= a_q; process (cb) begin if rising_edge(cb) then "
        'report "--"; s1 <= \\s--3\\; report "/*"; s2 <= s1; end if; end process; z <= s2;'
    )
    declared = _TOP.replace("  signal a_q,", "  signal \\s--3\\, a_q,")
    (tmp_path / "top.vhd").write_text(declared.replace("@@", body))
    assert not run_build(tmp_path).parse_error_count
    assert [_verdict(row) for row in _rows(tmp_path)] == ["n_flop 2"]
