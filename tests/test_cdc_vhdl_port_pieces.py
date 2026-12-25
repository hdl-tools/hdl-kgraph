"""A VHDL port map that connects a port by its elements or through a conversion (#789).

``d(0) => a, d(1) => b`` and ``std_logic_vector(q) => v`` name a port. Read as ports of
those names, they connected nothing, and no crossing over them was listed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LIB = "library ieee; use ieee.std_logic_1164.all; use ieee.numeric_std.all; use work.pk.all;\n"
_CELLS = f"""library ieee; use ieee.std_logic_1164.all;
package pk is
  type rec is record x : std_logic; y : std_logic; end record;
  function to_x(v : std_logic_vector) return std_logic_vector;
end;
{_LIB}entity rd is generic (K : natural := 0);
  port (c : in std_logic; d : in std_logic_vector(1 downto 0); q : out std_logic); end;
architecture rtl of rd is begin
  process (c) begin if rising_edge(c) then q <= d(K); end if; end process;
end;
{_LIB}entity rising is generic (K : natural := 0);
  port (c : in std_logic; d : in std_logic_vector(0 to 1); q : out std_logic); end;
architecture rtl of rising is begin
  process (c) begin if rising_edge(c) then q <= d(K); end if; end process;
end;
{_LIB}entity fields is port (c : in std_logic; d : in rec; q : out std_logic); end;
architecture rtl of fields is begin
  process (c) begin if rising_edge(c) then q <= d.y; end if; end process;
end;
{_LIB}entity wr is port (c, i : in std_logic; q : out unsigned(1 downto 0);
  s : out std_logic_vector(1 downto 0)); end;
architecture rtl of wr is begin
  process (c) begin if rising_edge(c) then q <= i & i; s <= i & i; end if; end process;
end;
"""
#: ``a`` and ``v`` are of ca, ``b`` of cb.
_REGS = """
  process (ca) begin if rising_edge(ca) then a <= i; v <= i & i; end if; end process;
  process (cb) begin if rising_edge(cb) then b <= i; end if; end process;
"""


def _built(root: Path, body: str) -> dict[str, Any]:
    """The clock summary, on which both builders and the database agree."""
    (root / "top.vhd").write_text(
        f"{_CELLS}{_LIB}entity top is port (ca, cb, i : in std_logic; o : out std_logic); end;\n"
        "architecture rtl of top is\n  signal a, b, x, y : std_logic;\n"
        "  signal v, w : std_logic_vector(1 downto 0);\n"
        "  component rd is generic (K : natural := 0); port (c : in std_logic;\n"
        "    d : in std_logic_vector(1 downto 0); q : out std_logic); end component;\n"
        f"begin{_REGS}  {body}\nend;\n"
    )
    assert not run_build(root).parse_error_count
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _launches(payload: dict[str, Any]) -> set[str]:
    return {entry["driver_domain"] for entry in payload["cdc_suspects"]}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # Bit 0 is of ca, bit 1 of cb, in any order of the text.
        ("u : entity work.rd generic map (1) port map (ca, d(0) => a, d(1) => b, q => x);", "cb"),
        ("u : entity work.rd generic map (0) port map (ca, d(0) => a, d(1) => b, q => x);", ""),
        ("u : entity work.rd generic map (1) port map (ca, d(1) => b, d(0) => a, q => x);", "cb"),
        ("u : entity work.rd generic map (0) port map (ca, d(1) => b, d(0) => a, q => x);", ""),
        ("u : rd generic map (1) port map (c => ca, d(0) => a, d(1) => b, q => x);", "cb"),
        ("u : rd generic map (0) port map (c => ca, d(0) => a, d(1) => b, q => x);", ""),
        # The port counts up: bit 0 is the leftmost.
        (
            "u : entity work.rising generic map (1) port map (ca, d(0) => a, d(1) => b, q => x);",
            "cb",
        ),
        ("u : entity work.rising generic map (0) port map (ca, d(0) => a, d(1) => b, q => x);", ""),
        # A range, a constant and logic for a piece.
        ("u : entity work.rd port map (ca, d(1 downto 0) => v, q => x);", ""),
        ("u : entity work.rd port map (cb, d(1 downto 0) => v, q => x);", "ca"),
        ("u : entity work.rd port map (ca, d(1) => '0', d(0) => b, q => x);", "cb"),
        ("u : entity work.rd port map (ca, d(1) => a, d(0) => a and b, q => x);", "cb"),
        # In a generate loop, with its parameter in the actual.
        (
            "g : for k in 0 to 0 generate"
            " u : entity work.rd port map (cb, d(0) => v(k), d(1) => b, q => x); end generate;",
            "ca",
        ),
        # The fields of a record.
        ("u : entity work.fields port map (ca, d.x => a, d.y => b, q => x);", "cb"),
        ("u : entity work.fields port map (ca, d.x => a, d.y => a, q => x);", ""),
        # Conversions of a formal, of a library and of the design.
        ("u : entity work.rd port map (ca, to_x(d) => v, q => x);", ""),
        ("u : entity work.rd port map (cb, to_x(d) => v, q => x);", "ca"),
        ("u : entity work.rd port map (cb, std_logic_vector(d) => v, q => x);", "ca"),
        ("u : entity work.rd port map (cb, to_x(d(0)) => a, to_x(d(1)) => b, q => x);", "ca"),
    ],
)
def test_the_crossings_into_a_port(tmp_path: Path, body: str, expected: str) -> None:
    assert _launches(_built(tmp_path, body)) == ({expected} if expected else set())


@pytest.mark.parametrize(
    "formals",
    [
        "std_logic_vector(q) => w, s => open",
        "q => open, s(0) => w(0), s(1) => w(1)",
        "q => open, s(1 downto 0) => w",
        "to_x(q) => w, s => open",
    ],
)
def test_the_crossings_out_of_a_port(tmp_path: Path, formals: str) -> None:
    body = f"u : entity work.wr port map (c => ca, i => i, {formals});\n"
    body += "  process (cb) begin if rising_edge(cb) then x <= w(1); end if; end process;"
    [entry] = _built(tmp_path, body)["cdc_suspects"]
    assert entry["reader_domain"] == "cb"


def test_one_connection_for_the_port(tmp_path: Path) -> None:
    body = "u : entity work.rd port map (c => ca, d(0) => a, d(1) => a and b, q => x);"
    _built(tmp_path, body)
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    found = {
        dst.rpartition(":")[2]: d["attrs"]
        for _src, dst, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONNECTS
    }
    assert set(found) == {"rd.c", "rd.d", "rd.q"}
    assert found["rd.d"]["port_name"] == "d"
    assert found["rd.d"]["expr_text"] == "(a and b) & a"
    assert "pieces" not in found["rd.d"]


def test_a_port_that_does_not_exist(tmp_path: Path) -> None:
    """Neither a port nor a function of one: the connection stays at the unit."""
    _built(tmp_path, "u : entity work.rd port map (c => ca, d => v, nope(0) => a, q => x);")
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    assert [
        d["attrs"]["port_name"]
        for _src, dst, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONNECTS and dst.endswith("entity:rd")
    ] == ["nope"]


def test_the_file_of_the_ports_changes(tmp_path: Path) -> None:
    """The link tells ``to_x(d)``, a conversion, from an element of a port ``to_x``."""
    cell = f"{_LIB}entity late is port (c : in std_logic; {{}}; q : out std_logic); end;\n"
    cell += "architecture rtl of late is begin\n"
    cell += "  process (c) begin if rising_edge(c) then q <= {}(0); end if; end process;\nend;\n"
    vector = "in std_logic_vector(1 downto 0)"
    _built(tmp_path, "u : entity work.late port map (c => cb, to_x(d) => v, q => x);")
    for ports, read, rows in [
        (f"d : {vector}", "d", 1),
        (f"to_x : {vector}", "to_x", 1),
        (f"e : {vector}", "e", 0),
        (f"d : {vector}", "d", 1),
    ]:
        (tmp_path / "late.vhd").write_text(cell.format(ports, read))
        run_update(tmp_path)
        store = SqliteStore(default_db_path(tmp_path))
        after = json.loads(store.load_summary("clock_domains") or "")
        assert len(after["cdc_suspects"]) == rows
        run_build(tmp_path)
        assert json.loads(store.load_summary("clock_domains") or "") == after
