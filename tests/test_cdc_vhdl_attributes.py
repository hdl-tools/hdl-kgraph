"""``attribute ASYNC_REG of s1 : signal is "TRUE";`` is a hint for a synchronizer (#802).

``s1`` feeds two flops, so that its structure does not say that it is a first stage.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.vhdl import VhdlParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_TOP = """library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb, d, e : in std_logic; y, z : out std_logic); end entity;
architecture rtl of top is
  signal a_q, s1, s2, s3 : std_logic;
  attribute ASYNC_REG : string;
  @@
begin
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then s1 <= a_q; end if; end process;
  process (cb) begin if rising_edge(cb) then s2 <= s1; end if; end process;
  process (cb) begin if rising_edge(cb) then s3 <= s1; end if; end process;
  y <= s2; z <= s3;
end architecture;
"""


def _verdict(root: Path, text: str) -> tuple[str, str]:
    (root / "top.vhd").write_text(text)
    assert not run_build(root).parse_error_count
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    (row,) = payload["cdc_suspects"]
    sync = row["synchronizer"]
    return (sync["kind"], sync["evidence"]) if sync else (row["why"], "")


@pytest.mark.parametrize(
    "line",
    [
        'attribute ASYNC_REG of s1 : signal is "TRUE";',
        'attribute async_reg of S1, s2:signal is "true";',
        'attribute ASYNC_REG of all : signal is "TRUE";',
        'attribute ASYNC_REG of others : signal is "TRUE";',
        'attribute ASYNC_REG of s2 : signal is "FALSE"; attribute ASYNC_REG of others : signal is'
        ' "TRUE";',
    ],
)
def test_the_attribute_is_a_hint(tmp_path: Path, line: str) -> None:
    assert _verdict(tmp_path, _TOP.replace("@@", line)) == ("n_flop", "attribute")


@pytest.mark.parametrize(
    "line",
    [
        "",
        'attribute ASYNC_REG of s2 : signal is "TRUE";',
        'attribute ASYNC_REG of s1 : signal is "FALSE";',
        'attribute ASYNC_REG of s1 : label is "TRUE";',
        'attribute ASYNC_REG of s1 : signal is "FALSE"; attribute ASYNC_REG of others : signal is'
        ' "TRUE";',
        'attribute keep of s1 : signal is "TRUE";',
    ],
)
def test_no_hint(tmp_path: Path, line: str) -> None:
    assert _verdict(tmp_path, _TOP.replace("@@", line)) == ("logic_in_chain", "")


def test_the_attribute_does_not_excuse_logic(tmp_path: Path) -> None:
    text = _TOP.replace("@@", 'attribute ASYNC_REG of s1 : signal is "TRUE";')
    assert _verdict(tmp_path, text.replace("s3 <= s1;", "s3 <= s1 and e;"))[0] == "logic_in_chain"


def test_the_signals_of_a_declarative_part() -> None:
    text = """entity e is port (p : in bit); attribute k of p : signal is "1"; end;
architecture r of e is
  signal s, t : bit;
  attribute k of s : signal is "2";
begin
  b : block is
    signal s : bit;
    attribute k of s : signal is "3";
    attribute j of all : signal is "4";
  begin
  end block;
end;
"""
    ir = VhdlParser().parse(Path("e.vhd"), text)
    held = [
        (n.name, n.line_span[0], n.attrs["attributes"]) for n in ir.nodes if "attributes" in n.attrs
    ]
    assert held == [("p", 1, {"k": "1"}), ("s", 3, {"k": "2"}), ("s", 7, {"j": "4", "k": "3"})]
