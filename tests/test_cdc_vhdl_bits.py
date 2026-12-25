"""The bits and fields of a VHDL net are told apart (#664).

The bits of ``v`` are written on ``ca`` and ``cb``. A row says that a process reads a
bit of the other clock; without the parts that a VHDL process names, each reader of
any bit had one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LIB = "library ieee; use ieee.std_logic_1164.all;\n"
_CELLS = f"""{_LIB}entity cap is port (c, d : in std_logic; q : out std_logic); end;
architecture r of cap is begin
  p: process (c) begin if rising_edge(c) then q <= d; end if; end process;
end;
{_LIB}entity pick is generic (K : natural := 0);
  port (c : in std_logic; d : in std_logic_vector(1 downto 0); q : out std_logic); end;
architecture r of pick is begin
  p: process (c) begin if rising_edge(c) then q <= d(K); end if; end process;
end;
{_LIB}entity open_range is
  port (c : in std_logic; d : in std_logic_vector; q : out std_logic); end;
architecture r of open_range is begin
  p: process (c) begin if rising_edge(c) then q <= d(3); end if; end process;
end;
{_LIB}entity sync is port (c, d : in std_logic; q : out std_logic); end;
architecture r of sync is signal m : std_logic; begin
  m <= d when rising_edge(c);
  q <= m when rising_edge(c);
end;
"""
_DECLS = """
  type rec is record a : std_logic; b : std_logic; w : std_logic_vector(1 downto 0); end record;
  type grid is array (0 to 1, 0 to 1) of std_logic;
  signal r : rec; signal m : grid; signal v, w : std_logic_vector(1 downto 0);
  signal h : std_logic_vector(3 downto 2); signal u : std_logic_vector(0 to 1);
  signal x, y, a, b : std_logic; signal n : integer range 0 to 1;
"""


def _reg(clock: str, body: str, label: str = "") -> str:
    head = f"{label}: " if label else ""
    return (
        f"  {head}process ({clock}) begin if rising_edge({clock}) then {body} end if; end process;"
    )


#: ``v(0)`` of ``ca``, ``v(1)`` of ``cb``.
_V = "\n".join([_reg("ca", "v(0) <= i0;"), _reg("cb", "v(1) <= i0;")])


def _payload(root: Path) -> dict[str, Any]:
    """The clock summary, on which both builders and the database agree."""
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _built(root: Path, body: str) -> dict[str, Any]:
    (root / "top.vhd").write_text(
        f"{_CELLS}{_LIB}entity top is port (ca, cb, i0 : in std_logic; o : out std_logic); end;\n"
        f"architecture r of top is{_DECLS}begin\n{body}\nend;\n"
    )
    report = run_build(root)
    assert not report.parse_error_count
    return _payload(root)


def _launches(payload: dict[str, Any]) -> set[str]:
    return {entry["driver_domain"] for entry in payload["cdc_suspects"]}


@pytest.mark.parametrize(
    "body",
    [
        # {0} is the bit of ca, {1} that of cb.
        _V + _reg("ca", "x <= v({});"),
        _V + _reg("ca", "x <= v( -- bit (0)\n {});"),
        _V + "x <= v({}) when rising_edge(ca);",
        _V + "u1 : entity work.cap port map (c => ca, d => v({}), q => x);",
        _V + "u1 : entity work.pick generic map (K => {}) port map (ca, v, x);",
        _V + "g : for i in {0} to {0} generate u1 : entity work.cap port map (ca, v(i), x);"
        " end generate;",
        _V + "g : for i in {0} to {0} generate" + _reg("ca", "x <= v(i);") + " end generate;",
        _V + "u1 : entity work.pick generic map ({}) port map (ca, v, x);",
        _V + "u1 : entity work.pick generic map ({}) port map (ca, v(1) & v(0), x);",
        _V + "u1 : entity work.pick generic map (1 - {}) port map (ca, (v(0), v(1)), x);",
        # Copies, bit by bit.
        _V + "w <= v;" + _reg("ca", "x <= w({});"),
        _V + "w <= v after 1 ns;" + _reg("ca", "x <= w({});"),
        _V + "w <= (v(1), v(0));" + _reg("ca", "x <= w({});"),
        _V + "w <= not (v(1) & v(0));" + _reg("ca", "x <= w({});"),
        _V + "h <= v;" + _reg("ca", "x <= h(2 + {});"),
        _V + "u(1) <= v(0); u(0) <= v(1);" + _reg("ca", "x <= u(1 - {});"),
        # The leftmost bits of both sides belong together.
        _V + "u <= v;" + _reg("ca", "x <= u(1 - {});"),
        _V + "w <= u; u <= v;" + _reg("ca", "x <= w({});"),
        # Logic, and a process without a clock: of what it reads.
        _V + "a <= v({}) and i0;" + _reg("ca", "x <= a;"),
        _V + "process (all) begin a <= v({}); end process;" + _reg("ca", "x <= a;"),
        _V
        + "process (all) variable t : std_logic; begin t := v({}); a <= t; end process;"
        + _reg("ca", "x <= a;"),
    ],
)
def test_only_the_bit_that_is_read_crosses(tmp_path: Path, body: str) -> None:
    for bit, expected in (("0", set[str]()), ("1", {"cb"})):
        root = tmp_path / bit
        root.mkdir()
        # Of positional fields, each stands for the one bit.
        text = body.replace("{0}", bit).replace("{}", bit)
        assert _launches(_built(root, text)) == expected, bit


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("r.a", "r.b"),
        ("r.w(0)", "r.w(1)"),
        ("r.a", "r.w(0)"),
        ("m(0, 1)", "m(1, 0)"),
        ("m(0, 0)", "m(0, 1)"),
    ],
)
def test_fields_and_elements_are_told_apart(tmp_path: Path, one: str, other: str) -> None:
    writes = _reg("ca", f"{one} <= i0;") + _reg("cb", f"{other} <= i0;")
    for name, reader in (
        ("process", _reg("ca", "x <= {};")),
        ("port", "u1 : entity work.cap port map (c => ca, d => {}, q => x);"),
    ):
        for n, (read, expected) in enumerate(((one, set()), (other, {"cb"}))):
            if name == "port" and "," in read:
                continue
            root = tmp_path / f"{name}{n}"
            root.mkdir()
            assert _launches(_built(root, writes + reader.format(read))) == expected, read


@pytest.mark.parametrize(
    "body",
    [
        _reg("ca", "x <= v(n);"),  # a run-time index
        _reg("ca", "x <= v(v'low);"),
        _reg("ca", "w <= v;"),
        _reg("ca", "for i in 0 to 0 loop w(i) <= v(i); end loop;"),
        "process (ca) variable t : std_logic_vector(1 downto 0); begin"
        " if rising_edge(ca) then t := v; x <= t(0); end if; end process;",
        "process (ca) variable k : natural := 0; begin"
        " if rising_edge(ca) then x <= v(k); end if; end process;",
        # The constant hides a net, port or generic of the name, so its value is not known.
        "bl : block constant k : natural := 1; begin" + _reg("ca", "x <= v(k);") + " end block;",
        "w <= (1 => v(1), 0 => v(0));" + _reg("ca", "x <= w(0);"),
        "a <= v(0) when v(1) = '1' else i0;" + _reg("ca", "x <= a;"),
        "with v(1) select a <= v(0) when '1', i0 when others;" + _reg("ca", "x <= a;"),
    ],
)
def test_what_is_not_known_stays_listed(tmp_path: Path, body: str) -> None:
    assert _launches(_built(tmp_path, _V + body)) == {"cb"}


def test_a_port_without_a_range_has_that_of_the_net(tmp_path: Path) -> None:
    writes = _reg("ca", "h(2) <= i0;") + _reg("cb", "h(3) <= i0;")
    body = writes + "u1 : entity work.open_range port map (ca, h, x);"
    assert _launches(_built(tmp_path, body)) == {"cb"}


def test_architectures_of_one_name(tmp_path: Path) -> None:
    """Each ``rtl`` has a ``v`` of its own, in one file and in two."""
    (tmp_path / "other.vhd").write_text(
        f"{_LIB}entity other is port (c : in std_logic); end;\n"
        "architecture r of other is signal v, x : std_logic_vector(7 downto 0); begin\n"
        "  p: process (c) begin if rising_edge(c) then x <= v; end if; end process;\nend;\n"
    )
    (tmp_path / "again").mkdir()
    text = (tmp_path / "other.vhd").read_text().replace("other", "again")
    (tmp_path / "again" / "one.vhd").write_text(text + text.replace("again", "third"))
    assert _launches(_built(tmp_path, _V + _reg("ca", "x <= v(0);"))) == set()


def test_a_top_input_decides(tmp_path: Path) -> None:
    """``v(0)`` is made of an input: no register of another clock is behind it."""
    body = "v(0) <= i0;" + _reg("cb", "v(1) <= i0;") + _reg("ca", "x <= v(0);")
    assert _launches(_built(tmp_path, body)) == set()


def test_a_variable_is_no_net(tmp_path: Path) -> None:
    """No READS edge to a net ``t`` that no unit declares; one that has the name of a net
    may be that net, behind an alias, and stays."""
    body = (
        "process (all) variable t, a : std_logic; begin t := v(0); a := t;"
        " for i in 0 to 1 loop w(i) <= t and a; end loop; end process;"
    )
    _built(tmp_path, _V + body)
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    [proc] = [
        n
        for n, d in graph.nodes(data=True)
        if d["kind"] is NodeKind.PROCESS and ":r.process@" in n
        if not any(e["kind"] is EdgeKind.CLOCKED_BY for _u, _v, e in graph.out_edges(n, data=True))
    ]
    reads = {
        dst.rpartition(".")[2]
        for _src, dst, d in graph.out_edges(proc, data=True)
        if d["kind"] is EdgeKind.READS
    }
    assert reads == {"v", "a"}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("x <= v(0) when rising_edge(cb); y <= x when rising_edge(cb);", ["n_flop"]),
        # The second flop is of another bit.
        (
            "w(0) <= v(0) when rising_edge(cb); w(1) <= i0 when rising_edge(cb);"
            " y <= w(1) when rising_edge(cb);",
            ["no_synchronizer"],
        ),
        # How many bits a field has is not known.
        ("u1 : entity work.sync port map (cb, r.a, x);", ["unknown"]),
        ("u1 : entity work.sync port map (cb, v(0), x);", ["n_flop"]),
    ],
)
def test_verdicts(tmp_path: Path, body: str, expected: list[str]) -> None:
    writes = _reg("ca", "v(0) <= i0; r.a <= i0;")
    payload = _built(tmp_path, writes + body)
    assert [
        entry["synchronizer"]["kind"] if entry["synchronizer"] else entry["why"]
        for entry in payload["cdc_suspects"]
    ] == expected
