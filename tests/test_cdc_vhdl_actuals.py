"""What an expression on a VHDL port map does (#803): the verdict is that of an assignment in
front of the instance."""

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
  signal ps : std_logic; signal pv : std_logic_vector(3 downto 0);
  constant K : integer := 2; constant L : integer := K - 1;
  alias x : std_logic is ps;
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
_TOP = f"""{_CONTEXT}use work.pk.all;
entity top is
  port (ca, cb, d, en : in std_logic; o : out std_logic);
end entity;
architecture rtl of top is
  signal s, t : std_logic;
  signal v : std_logic_vector(3 downto 0);
  signal i : integer;
  constant C : integer := 1;
  alias ax : std_logic is s;
begin
  process (ca) begin
    if rising_edge(ca) then
      s <= d; v <= v(2 downto 0) & d; ps <= d; pv <= pv(2 downto 0) & d;
    end if;
  end process;
  @@
end architecture;
"""
_INSTANCE = "u : entity work.sync port map (cb => cb, d => {}, q => o);"


def _write(root: Path, body: str) -> None:
    for name, text in (("pk", _PACKAGE), ("sync", _SYNC), ("top", _TOP.replace("@@", body))):
        (root / f"{name}.vhd").write_text(text)


def _rows(root: Path) -> list[dict[str, Any]]:
    """The crossings; both builders and the database agree on them."""
    store = SqliteStore(default_db_path(root))
    payload: dict[str, Any] = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    rows: list[dict[str, Any]] = payload["cdc_suspects"]
    return rows


def _verdicts(root: Path, body: str) -> list[str]:
    root.mkdir()
    _write(root, body)
    assert not run_build(root).parse_error_count
    return [_verdict(row) for row in _rows(root)]


def _verdict(row: dict[str, Any]) -> str:
    sync = row["synchronizer"]
    return f"{sync['kind']} {sync['stages'] or ''}".strip() if sync else str(row["why"])


@pytest.mark.parametrize(
    ("actual", "verdict"),
    [
        # Nothing but the net, a bit of it or its inverse.
        ("not s", "n_flop 2"),
        ("(s)", "n_flop 2"),
        ("to_x01(s)", "n_flop 2"),
        ("not ax", "n_flop 2"),
        ("not v(2)", "n_flop 2"),
        # The index is a constant: of the architecture, of a package, calculated.
        ("v(C)", "n_flop 2"),
        ("v(K)", "n_flop 2"),
        ("v(K - 1)", "n_flop 2"),
        ("v(L)", "n_flop 2"),
        ("v(work.pk.K)", "n_flop 2"),
        ("v(v'left)", "n_flop 2"),
        ("v(v'low + 1)", "n_flop 2"),
        # A net of a package.
        ("not ps", "n_flop 2"),
        ("not x", "n_flop 2"),
        ("pv(1)", "n_flop 2"),
        ("not work.pk.ps", "n_flop 2"),  # the crossing was missing
        # Logic.
        ("s and en", "logic_before_sync"),
        ("s and '1'", "logic_before_sync"),
        ("v(C) or en", "logic_before_sync"),
        ("v(i)", "logic_before_sync"),
        ("f(s)", "logic_before_sync"),
        ("f(v(1))", "logic_before_sync"),
        ("s when en = '1' else '0'", "logic_before_sync"),
    ],
)
def test_an_expression_is_judged_like_an_assignment(
    tmp_path: Path, actual: str, verdict: str
) -> None:
    assert _verdicts(tmp_path / "port", _INSTANCE.format(actual)) == [verdict]
    assigned = f"t <= {actual};\n  " + _INSTANCE.format("t")
    assert _verdicts(tmp_path / "assigned", assigned) == [verdict]


def test_a_bit_of_a_net_with_its_library(tmp_path: Path) -> None:
    """The crossing was missing."""
    assert _verdicts(tmp_path / "p", _INSTANCE.format("work.pk.pv(1)")) == ["n_flop 2"]


@pytest.mark.parametrize("actual", ["v(nowhere)", "not_there(s)"])
def test_what_nothing_declares_is_no_synchronizer(tmp_path: Path, actual: str) -> None:
    [verdict] = _verdicts(tmp_path / "p", _INSTANCE.format(actual))
    assert not verdict.startswith("n_flop")


def test_a_constant_of_a_block_hides_that_of_the_unit(tmp_path: Path) -> None:
    """`C` is 1 in the architecture and no known number in the block."""
    body = "b : block is constant C : integer := f2(3); begin " + _INSTANCE.format("v(C)")
    [verdict] = _verdicts(tmp_path / "p", body + " end block;")
    assert not verdict.startswith("n_flop")


def test_constants_that_name_each_other(tmp_path: Path) -> None:
    text = _TOP.replace("constant C : integer := 1;", "constant C : integer := C2;")
    text = text.replace("  alias ax", "  constant C2 : integer := C;\n  alias ax")
    _write(tmp_path, "")
    (tmp_path / "top.vhd").write_text(text.replace("@@", _INSTANCE.format("v(C)")))
    run_build(tmp_path)
    [row] = _rows(tmp_path)
    assert _verdict(row) == "multi_bit_n_flop 2"


def test_two_nets_of_one_name(tmp_path: Path) -> None:
    """`ps` of the block and of the package: the facts would not say which."""
    body = (
        "b : block is signal ps : std_logic; begin\n"
        "  process (cb) begin if rising_edge(cb) then\n"
        "    ps <= work.pk.ps; o <= ps; end if; end process;\n  end block;"
    )
    assert _verdicts(tmp_path / "p", body) == ["unknown"]


def test_an_output_through_a_conversion(tmp_path: Path) -> None:
    body = (
        "u : entity work.sync port map (cb => ca, d => d, q => to_x01(t));\n"
        "  process (cb) begin if rising_edge(cb) then o <= t; end if; end process;"
    )
    assert _verdicts(tmp_path / "p", body) == ["no_synchronizer"]


def test_an_update_reads_the_constant_of_a_changed_package(tmp_path: Path) -> None:
    body = _INSTANCE.format("v(K)") + "\n  process (cb) begin if rising_edge(cb) then "
    _write(tmp_path, body + "t <= v(1); end if; end process;")
    run_build(tmp_path)
    assert sorted(map(_verdict, _rows(tmp_path))) == ["multi_bit_n_flop 2", "no_synchronizer"]
    (tmp_path / "pk.vhd").write_text(_PACKAGE.replace("K : integer := 2", "K : integer := 1"))
    run_update(tmp_path)
    found = _rows(tmp_path)
    run_build(tmp_path)
    assert _rows(tmp_path) == found
