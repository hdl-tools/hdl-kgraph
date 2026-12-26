"""`pk.s` behind `use work.pk;` is the signal `s` of the package `pk` (#804). It was read as a
field of a net `pk` that nothing declares, and each crossing from it was missing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CONTEXT = "library ieee; use ieee.std_logic_1164.all;\n"
_PACKAGE = f"""{_CONTEXT}package pk is
  signal s, ck : std_logic; signal v : std_logic_vector(3 downto 0);
  constant K : integer := 2;
  subtype bit_t is std_logic;
  component sync is port (cb, d : in std_logic; q : out std_logic); end component;
  function f(a : std_logic) return std_logic;
end package;
"""
_SYNC = f"""{_CONTEXT}entity sync is
  port (cb, d : in std_logic; q : out std_logic);
end entity;
architecture rtl of sync is
  signal m : std_logic;
begin
  m <= d when rising_edge(cb);
  q <= m when rising_edge(cb);
end architecture;
"""
_TOP = f"""{_CONTEXT}use work.pk;
entity top is
  port (ca, cb, d, en : in std_logic; o : out std_logic);
end entity;
architecture rtl of top is
  signal t : pk.bit_t;
  signal w : std_logic_vector(3 downto 0);
begin
  process (ca) begin
    if rising_edge(ca) then
      pk.s <= d; pk.v <= pk.v(2 downto 0) & d; w <= w(2 downto 0) & d;
    end if;
  end process;
  @@
end architecture;
"""


def _rows(root: Path) -> list[tuple[str, str]]:
    """Each crossing and its verdict; both builders and the database agree on them."""
    store = SqliteStore(default_db_path(root))
    graph = store.load()[0]
    payload: dict[str, Any] = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return [
        (row["signal_name"], row["synchronizer"]["kind"] if row["synchronizer"] else row["why"])
        for row in payload["cdc_suspects"]
    ]


def _write(root: Path, body: str, top: str = _TOP, split: bool = True) -> None:
    files = {"pk": _PACKAGE, "sync": _SYNC, "top": top.replace("@@", body)}
    files = files if split else {"all": "".join(files.values())}
    for name, text in files.items():
        (root / f"{name}.vhd").write_text(text)


def _flops(value: str) -> str:
    return f"process (cb) begin if rising_edge(cb) then t <= {value}; o <= t; end if; end process;"


@pytest.mark.parametrize("split", [True, False], ids=["files", "one_file"])
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (_flops("pk.s"), [("s", "n_flop")]),
        (_flops("PK . S"), [("s", "n_flop")]),
        (_flops("pk.v(1)"), [("v", "n_flop")]),
        (_flops("pk.v(pk.K)"), [("v", "n_flop")]),
        (_flops("w(pk.K)"), [("w", "n_flop")]),
        (_flops("pk.f(pk.s)"), [("s", "logic_in_chain")]),
        (_flops("pk.s and en"), [("s", "logic_in_chain")]),
        ("t <= pk.s;\n  u : entity work.sync port map (cb, t, o);", [("d", "n_flop")]),
        ("u : entity work.sync port map (cb => cb, d => not pk.s, q => o);", [("d", "n_flop")]),
        ("u : pk.sync port map (cb => cb, d => pk.v(1), q => o);", [("d", "n_flop")]),
        # Nothing crosses.
        ("process (ca) begin if rising_edge(ca) then o <= pk.s; end if; end process;", []),
    ],
)
def test_a_name_with_its_package(
    tmp_path: Path, body: str, expected: list[tuple[str, str]], split: bool
) -> None:
    _write(tmp_path, body, split=split)
    assert not run_build(tmp_path).parse_error_count
    assert _rows(tmp_path) == expected
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    assert not [node for node in graph if node.startswith("unresolved:signal")]


def test_the_actual_of_a_port(tmp_path: Path) -> None:
    _write(tmp_path, "u : entity work.sync port map (cb => cb, d => pk.s, q => o);")
    run_build(tmp_path)
    assert [verdict for _name, verdict in _rows(tmp_path)] == ["n_flop"]


@pytest.mark.parametrize("clock", ["pk.ck", "work.pk.ck"])
@pytest.mark.parametrize(
    "body",
    [
        "process (@) begin if rising_edge(@) then o <= w(0); end if; end process;",
        "process (@) begin if @'event and @ = '1' then o <= w(0); end if; end process;",
        "process begin wait until @ = '1'; o <= w(0); end process;",
        "o <= w(0) when rising_edge(@);",
        "o <= w(0) when @'event and @ = '1';",
    ],
)
def test_a_clock_of_a_package(tmp_path: Path, body: str, clock: str) -> None:
    """`work.pk.ck` was read as two clocks, `work` and `work.pk.ck`."""
    _write(tmp_path, body.replace("@", clock))
    run_build(tmp_path)
    assert _rows(tmp_path) == [("w", "no_synchronizer")]


def test_the_types_stay_as_written(tmp_path: Path) -> None:
    _write(tmp_path, _flops("pk.s"))
    run_build(tmp_path)
    graph = SqliteStore(default_db_path(tmp_path)).load()[0]
    [found] = [a for _n, a in graph.nodes(data=True) if a["name"] == "t"]
    assert found["attrs"]["type_text"] == "pk.bit_t"


def test_a_record_with_the_name_of_a_package(tmp_path: Path) -> None:
    top = _TOP.replace(
        "  signal t :",
        "  type rec is record s : std_logic; end record;\n  signal pk : rec;\n  signal t :",
    ).replace("pk.v <= pk.v(2 downto 0) & d;", "")
    _write(tmp_path, _flops("pk.s"), top.replace("pk.bit_t", "std_logic"))
    run_build(tmp_path)
    assert [name for name, _verdict in _rows(tmp_path)] == ["pk"]


def test_a_comment_and_a_string_name_no_package(tmp_path: Path) -> None:
    text = _flops("w(0)").replace("t <=", 'report "pk.s"; -- pk.s\n    t <=')
    _write(tmp_path, text)
    run_build(tmp_path)
    assert _rows(tmp_path) == [("w", "n_flop")]


def test_update_equals_build(tmp_path: Path) -> None:
    _write(tmp_path, _flops("w(0)"))
    run_build(tmp_path)
    _write(tmp_path, _flops("pk.s"))
    run_update(tmp_path)
    assert _rows(tmp_path) == [("s", "n_flop")]
    run_build(tmp_path)
    assert _rows(tmp_path) == [("s", "n_flop")]
