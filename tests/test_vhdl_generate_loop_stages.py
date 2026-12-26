"""Flops and copies in a VHDL generate loop (#813).

The parameter of the loop is one constant per iteration, so ``m(i) <= aw(i); z(i) <= m(i);``
are two stages, as in SystemVerilog (#749, #773). It was recorded as a run-time index.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_VHDL = """library ieee; use ieee.std_logic_1164.all;
entity top is
  generic (N : integer := 4);
  port (ca, cb : in std_logic; sel : in integer; b : in std_logic_vector(3 downto 0);
        z : out std_logic_vector(3 downto 0));
end entity;
architecture r of top is
  signal aw, w, m : std_logic_vector(3 downto 0);
begin
  process (ca) begin if rising_edge(ca) then aw <= b; end if; end process;
  g : for i in 0 to @N generate
    signal p, q : std_logic;
  begin
    @B
  end generate;
  @A
end architecture;
"""
_SV = """module top #(parameter N = 4) (input logic ca, cb, input int sel, input logic [3:0] b,
  output logic [3:0] z);
  logic [3:0] aw, w, m;
  always_ff @(posedge ca) aw <= b;
  for (genvar i = 0; i <= @N; i++) begin : g
    logic p, q;
    @B
  end
  @A
endmodule
"""


def _ff(body: str) -> str:
    return f"always_ff @(posedge cb) begin {body} end"


def _process(body: str) -> str:
    return f"process (cb) begin if rising_edge(cb) then {body} end if; end process;"


def _check(root: Path) -> set[str]:
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return {
        (row["synchronizer"] or {}).get("kind") or row["why"] for row in payload["cdc_suspects"]
    }


def _verdicts(root: Path, name: str, text: str) -> set[str]:
    root.mkdir(exist_ok=True)
    (root / name).write_text(text)
    assert not run_build(root).parse_error_count
    return _check(root)


#: ``(clocked, concurrent, behind the loop, verdict)``, as SystemVerilog without ``assign``.
_FORMS = {
    "vectors": ("m[i] <= aw[i]; z[i] <= m[i];", "", "", "multi_bit_n_flop"),
    "locals": ("p <= aw[i]; q <= p;", "z[i] = q;", "", "multi_bit_n_flop"),
    "reversed": ("m[i] <= aw[3-i]; z[i] <= m[i];", "", "", "multi_bit_n_flop"),
    "both_reversed": ("m[3-i] <= aw[i]; z[i] <= m[3-i];", "", "", "multi_bit_n_flop"),
    "generic": ("m[N-1-i] <= aw[i]; z[i] <= m[N-1-i];", "", "", "multi_bit_n_flop"),
    "inverter_between": ("p <= aw[i]; z[i] <= ~p;", "", "", "multi_bit_n_flop"),
    # What an iteration reads of another one is no stage of its own.
    "crossed": ("m[i] <= aw[i]; z[i] <= m[3-i];", "", "", "logic_in_chain"),
    "one_for_all": ("m[i] <= aw[i]; z[i] <= m[0];", "", "", "logic_in_chain"),
    "run_time": ("m[i] <= aw[i]; z[i] <= m[sel];", "", "", "logic_in_chain"),
    "copy": ("", "w[i] = aw[i];", "m <= w; z <= m;", "multi_bit_n_flop"),
    "copy_reversed": ("", "w[3-i] = aw[i];", "m <= w; z <= m;", "multi_bit_n_flop"),
    "copy_one_bit": ("", "w[i] = aw[i];", "m[1] <= w[1]; z[1] <= m[1];", "n_flop"),
}


def _vhdl_of(form: tuple[str, str, str, str]) -> tuple[str, str]:
    clocked, copies, after, _kind = (
        part.replace("[", "(").replace("]", ")").replace("~", "not ") for part in form
    )
    inside = (_process(clocked) if clocked else "") + copies.replace(" = ", " <= ")
    return inside, _process(after) if after else ""


@pytest.mark.parametrize("bound", ["3", "N-1"])
@pytest.mark.parametrize("name", _FORMS)
def test_as_in_systemverilog(tmp_path: Path, name: str, bound: str) -> None:
    clocked, copies, after, kind = form = _FORMS[name]
    inside, behind = _vhdl_of(form)
    vhdl = _VHDL.replace("@N", bound).replace("@B", inside).replace("@A", behind)
    assert _verdicts(tmp_path / "vhdl", "top.vhd", vhdl) == {kind}
    inside = (_ff(clocked) if clocked else "") + (f" assign {copies}" if copies else "")
    text = _SV.replace("@N", bound).replace("@B", inside)
    text = text.replace("@A", _ff(after) if after else "")
    assert _verdicts(tmp_path / "sv", "top.sv", text) == {kind}


@pytest.mark.parametrize(
    ("bound", "body", "kind"),
    [
        # A constant of a package that the build lacks: only the plain index is known to
        # be one part per iteration.
        ("limit", "m(i) <= aw(i); z(i) <= m(i);", "multi_bit_n_flop"),
        ("limit", "m(i) <= aw(3-i); z(i) <= m(i);", "logic_in_chain"),
        ("3", "for k in 0 to 0 loop m(i) <= aw(i); z(i) <= m(i); end loop;", "multi_bit_n_flop"),
        # The parameter of the inner loop hides that of the generate loop.
        ("3", "for i in 0 to 3 loop p <= aw(i); q <= p; end loop;", "multi_bit_n_flop"),
    ],
    ids=["unknown_range", "unknown_range_reversed", "inner_loop", "hidden"],
)
def test_vhdl_only(tmp_path: Path, bound: str, body: str, kind: str) -> None:
    text = _VHDL.replace("@N", bound).replace("@B", _process(body)).replace("@A", "")
    assert _verdicts(tmp_path, "top.vhd", text) == {kind}


def test_nested_loops(tmp_path: Path) -> None:
    """A net of the outer loop is one for all iterations of the inner one."""
    text = _VHDL.replace("@N", "1").replace("@A", "")
    for body, kind in (
        ("m(2*i+j) <= aw(2*i+j); z(2*i+j) <= m(2*i+j);", "multi_bit_n_flop"),
        ("m(2*i+j) <= aw(2*i+j); z(2*i+j) <= m(2*i);", "logic_in_chain"),
    ):
        inner = f"h : for j in 0 to 1 generate {_process(body)} end generate;"
        assert _verdicts(tmp_path, "top.vhd", text.replace("@B", inner)) == {kind}


def test_a_signal_with_the_name_of_the_parameter(tmp_path: Path) -> None:
    """In another entity of the file, or in this one: the parameter hides it."""
    text = _VHDL.replace("@N", "3").replace("@A", "")
    text = text.replace("@B", _process("m(i) <= aw(i); z(i) <= m(i);"))
    other = """library ieee; use ieee.std_logic_1164.all;
entity other is port (a : in std_logic; y : out std_logic); end entity;
architecture r of other is signal i : std_logic; begin i <= a; y <= i; end architecture;
"""
    assert _verdicts(tmp_path, "top.vhd", other + text) == {"multi_bit_n_flop"}
    text = text.replace("signal aw,", "signal i : std_logic; signal aw,", 1)
    assert _verdicts(tmp_path, "top.vhd", text) == {"multi_bit_n_flop"}


def test_update_after_an_edit(tmp_path: Path) -> None:
    text = _VHDL.replace("@N", "3").replace("@A", "")
    good, bad = "m(i) <= aw(3-i); z(i) <= m(i);", "m(i) <= aw(i); z(i) <= m(3-i);"
    assert _verdicts(tmp_path, "top.vhd", text.replace("@B", _process(good))) == {
        "multi_bit_n_flop"
    }
    for body, kind in ((bad, "logic_in_chain"), (good, "multi_bit_n_flop")):
        (tmp_path / "top.vhd").write_text(text.replace("@B", _process(body)))
        run_update(tmp_path)
        assert _check(tmp_path) == {kind}
