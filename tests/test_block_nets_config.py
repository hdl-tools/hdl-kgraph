"""``[cdc] static`` and ``same_clock`` names and the guards of SDC commands name a
net in a generate block by its block alone, as SDC objects do (#476).

``static = ["a_q"]`` ended the crossings of ``gg.a_q`` too, and ``if {[llength
[get_nets -quiet a_q]]}`` held for it. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_SV = """module leaf(input logic ca, cb, d);
  logic o_q, o_en, s0;
  always_ff @(posedge ca) o_q <= d;
  assign o_en = d;
  always_ff @(posedge cb) s0 <= o_q & o_en;
  if (1) begin : gg
    logic a_q, a_en, s1;
    always_ff @(posedge ca) a_q <= d;
    assign a_en = d;
    always_ff @(posedge cb) s1 <= a_q & a_en;
  end
endmodule
module mid(input logic ca, cb, d);
  leaf v(.*);
endmodule
module top(input logic ca, cb, d);
  if (1) begin : gt
    logic t_q, t_en, s2;
    always_ff @(posedge ca) t_q <= d;
    assign t_en = d;
    always_ff @(posedge cb) s2 <= t_q & t_en;
  end
  for (genvar i = 0; i < 2; i++) begin : lp
    logic l_q, l_en, s3;
    always_ff @(posedge ca) l_q <= d;
    assign l_en = d;
    always_ff @(posedge cb) s3 <= l_q & l_en;
    leaf w(.*);
  end
  leaf u(.ca(cb), .cb(ca), .d);
  mid m(.*);
endmodule
"""


def _payload(root: Path, options: BuildOptions) -> dict[str, Any]:
    db = default_db_path(root)
    graph = SqliteStore(db).load()[0]
    payload = summary.clock_summary(graph, (), options.static, options.same_clock)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _build(
    root: Path, sdc: str = "", text: str = _SV, name: str = "top.sv", **options: Any
) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)
    if sdc:
        (root / "c.sdc").write_text(sdc)
    chosen = BuildOptions(**options)
    report = run_build(root, options=chosen)
    assert report.parse_error_count == 0
    return _payload(root, chosen), report.warnings


def _listed(payload: dict[str, Any]) -> set[str]:
    return {row["signal_name"] for row in payload["cdc_suspects"]}


def _copies(payload: dict[str, Any], net: str) -> set[str]:
    """The instances with a crossing on *net*."""
    return {
        copy
        for row in payload["cdc_suspects"]
        if row["signal_name"] == net
        for copy in row["instances"]
    }


_ALL = {"a_q", "l_q", "o_q", "t_q"}
_COPIES = {"mid.v", "top.lp[*].w", "top.u"}


@pytest.mark.parametrize(
    ("name", "gone"),
    [
        ("gt.t_en", {"t_q"}),
        ("gt/t_en", {"t_q"}),
        ("lp[*].l_en", {"l_q"}),
        ("gt.*", {"t_q"}),
        # A path is read from the net up, as before.
        ("gg.a_en", {"a_q"}),
    ],
)
def test_static_names_the_net_with_its_block(tmp_path: Path, name: str, gone: set[str]) -> None:
    payload, warnings = _build(tmp_path, static=[name])
    assert _listed(payload) == _ALL - gone
    assert "unmatched_names" not in payload
    assert not warnings


@pytest.mark.parametrize(
    ("name", "gone"),
    [
        ("u/gg.a_en", {"top.u"}),
        ("v/gg/a_en", {"mid.v"}),
        ("m/v/gg.a_en", {"mid.v"}),
        ("lp[*].w/gg.a_en", {"top.lp[*].w"}),
    ],
)
def test_static_below_an_instance(tmp_path: Path, name: str, gone: set[str]) -> None:
    payload, _w = _build(tmp_path, static=[name])
    assert _copies(payload, "a_q") == _COPIES - gone
    assert _copies(payload, "o_q") == _COPIES
    assert "unmatched_names" not in payload


@pytest.mark.parametrize(
    ("name", "where", "write"),
    [
        ("t_en", "top.gt.t_en", ["gt.t_en"]),
        ("a_en", "leaf.gg.a_en", ["lp[*].w/gg.a_en", "m/v/gg.a_en", "u/gg.a_en"]),
        ("u/a_en", "leaf.gg.a_en", ["u/gg.a_en"]),
        ("l_en", "top.lp[*].l_en", ["lp[*].l_en"]),
        ("lp.l_en", "top.lp[*].l_en", ["lp[*].l_en"]),
        ("lp[0].l_en", "top.lp[*].l_en", ["lp[*].l_en"]),
    ],
)
def test_static_without_the_block_ties_nothing(
    tmp_path: Path, name: str, where: str, write: list[str]
) -> None:
    payload, warnings = _build(tmp_path / "a", static=[name])
    assert _listed(payload) == _ALL
    (row,) = payload["unmatched_names"]
    assert (row["source"], row["name"], row["in_block"]) == ("static", name, [where])
    (warning,) = warnings
    assert "matches no net; it ties nothing" in warning
    assert where in warning
    assert row["in_block_names"] == write
    payload, _w = _build(tmp_path / "b", static=write)
    assert payload["static_net_count"] == len(write)
    assert "unmatched_names" not in payload


def test_static_names_the_units_own_net_alone(tmp_path: Path) -> None:
    text = _SV.replace("o_en", "a_en")
    for i, (name, left) in enumerate((("a_en", "a_q"), ("gg.a_en", "o_q"), ("a_*", "a_q"))):
        payload, _w = _build(tmp_path / str(i), text=text, static=[name])
        assert _listed(payload) & {"a_q", "o_q"} == {left}


def test_a_register_name_is_no_net(tmp_path: Path) -> None:
    payload, _w = _build(tmp_path, static=["t_q_reg"])
    (row,) = payload["unmatched_names"]
    assert "in_block" not in row


# -- same_clock --------------------------------------------------------------

_CLOCKS = """module top(input logic ca, cb, d);
  logic a_q;
  if (1) begin : g1
    logic ck;
    assign ck = ~ca;
    always_ff @(posedge ck) a_q <= d;
  end
  if (1) begin : g2
    logic ck, q;
    assign ck = ~cb;
    always_ff @(posedge ck) q <= a_q;
  end
endmodule
"""


def _groups(*groups: list[str]) -> Any:
    return clocks.same_clock_groups([list(g) for g in groups])


def test_same_clock(tmp_path: Path) -> None:
    payload, _w = _build(tmp_path / "a", text=_CLOCKS)
    assert _listed(payload) == {"a_q"}
    for i, group in enumerate((["g1.ck", "g2.ck"], ["g1/ck", "g2/ck"])):
        payload, warnings = _build(tmp_path / f"b{i}", text=_CLOCKS, same_clock=_groups(group))
        assert not _listed(payload)
        assert not warnings
    payload, warnings = _build(tmp_path / "c", text=_CLOCKS, same_clock=_groups(["g1.ck", "ck"]))
    assert _listed(payload) == {"a_q"}
    (row,) = payload["unmatched_names"]
    assert (row["source"], row["name"]) == ("same_clock", "ck")
    assert row["in_block_names"] == ["g1.ck", "g2.ck"]
    assert any("write g1.ck, g2.ck" in w for w in warnings)


# -- guards ------------------------------------------------------------------

_SDC = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
if {{[llength [get_{query} -quiet {{{name}}}]] {test}}} {{
  set_false_path -through [get_nets u/o_q]
}}
"""


def _guarded(query: str, name: str, test: str = "> 0") -> str:
    return _SDC.format(query=query, name=name, test=test)


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("nets", "gt.t_q"),
        ("nets", "gt/t_q"),
        ("nets", "u/gg.a_q"),
        ("nets", "m/v/gg/a_q"),
        ("pins", "u/gg/a_q"),
    ],
)
def test_a_guard_on_a_net_in_a_block(tmp_path: Path, query: str, name: str) -> None:
    payload, warnings = _build(tmp_path / "a", _guarded(query, name))
    assert payload["cdc_suppressed_count"] == 1
    assert "unmatched_names" not in payload
    assert not warnings
    payload, _w = _build(tmp_path / "b", _guarded(query, name, "== 0"))
    assert payload["cdc_suppressed_count"] == 0
    assert payload["unmatched_names"][0]["negate"] is True
    assert "in_block" not in payload["unmatched_names"][0]


@pytest.mark.parametrize(
    ("name", "write"),
    [
        ("t_q", ["gt.t_q"]),
        ("u/a_q", ["u/gg.a_q"]),
        # From the top level, unlike the names of [cdc].
        ("gg.a_q", ["m/v/gg.a_q", "u/gg.a_q"]),
        ("v/gg.a_q", ["m/v/gg.a_q", "u/gg.a_q"]),
    ],
)
def test_a_guard_without_the_block_fails(tmp_path: Path, name: str, write: list[str]) -> None:
    payload, warnings = _build(tmp_path / "a", _guarded("nets", name))
    assert payload["cdc_suppressed_count"] == 0
    (row,) = payload["unmatched_names"]
    assert (row["source"], row["in_block_names"]) == ("sdc_guard", write)
    assert any("commands under it are not read; " in w and "write " in w for w in warnings)
    payload, _w = _build(tmp_path / "b", _guarded("nets", write[0]))
    assert payload["cdc_suppressed_count"] == 1


def test_a_guard_names_no_loop(tmp_path: Path) -> None:
    """A condition on a glob, so on ``[*]``, is not read: the hint offers none."""
    payload, (warning,) = _build(tmp_path, _guarded("nets", "l_q"))
    (row,) = payload["unmatched_names"]
    assert row["in_block"] == ["top.lp[*].l_q"]
    assert "in_block_names" not in row
    assert "write" not in warning


@pytest.mark.parametrize("name", ["lp.l_q", "lp_0__l_q"])
def test_a_guard_on_a_loop_without_an_index_says_what_works(tmp_path: Path, name: str) -> None:
    _payload_, (warning,) = _build(tmp_path, _guarded("nets", name))
    assert "top.lp[*].l_q is declared in a generate loop" in warning
    assert "a condition cannot name all of them: write the command outside it" in warning


@pytest.mark.parametrize("name", ["lp[0].l_q", "lp[*].l_q", "lp[0].w/o_q"])
@pytest.mark.parametrize("test", ["> 0", "== 0"])
def test_a_guard_on_one_iteration_is_named_in_the_warning(
    tmp_path: Path, name: str, test: str
) -> None:
    """It is not read, whatever it says: the file's warning names the reason."""
    (tmp_path / "top.sv").write_text(_SV)
    (tmp_path / "c.sdc").write_text(_guarded("nets", name, test))
    report = run_build(tmp_path)
    assert _payload(tmp_path, BuildOptions()).get("cdc_suppressed_count", 0) == 0
    (warning,) = report.preproc_warnings
    assert f"a condition on a name with an index ('{name}' in line " in warning
    assert warning.endswith("loop iterations apart there: write the command outside it")


# -- VHDL and update ---------------------------------------------------------


def test_vhdl_in_any_case(tmp_path: Path) -> None:
    text = """library ieee;
use ieee.std_logic_1164.all;
entity top is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of top is
begin
  gg : block
    signal a_q, a_en : std_logic;
  begin
    a_en <= d;
    process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
    process (cb) begin if rising_edge(cb) then q <= a_q and a_en; end if; end process;
  end block;
end architecture;
"""
    for i, (name, tied) in enumerate((("GG.A_En", True), ("gg/a_en", True), ("A_EN", False))):
        payload, _w = _build(tmp_path / str(i), text=text, name="top.vhd", static=[name])
        assert payload.get("static_nets", []) == (["rtl.a_en"] if tied else [])
        assert ("in_block" in str(payload.get("unmatched_names"))) is not tied


@pytest.mark.parametrize("name", ["gt.t_q", "t_q", "u/gg.a_q"])
def test_update_equals_build(tmp_path: Path, name: str) -> None:
    """The block goes and comes back."""
    options = BuildOptions(static=[name])
    plain = _SV.replace("begin : gt", "begin : gx").replace("begin : gg", "begin : gy")
    root = tmp_path / "u"
    sdc = _guarded("nets", name)
    for i, text in enumerate((_SV, plain, _SV)):
        if i == 0:
            updated, _w = _build(root, sdc, text, static=[name])
        else:
            (root / "top.sv").write_text(text)
            run_update(root, options=options)
            updated = _payload(root, options)
        built, _w = _build(tmp_path / str(i), sdc, text, static=[name])
        assert updated == built


def test_one_of_two_like_copies(tmp_path: Path) -> None:
    """A tie that names ``m/v`` ends its crossing alone, not that of ``m2/v``,
    which has the same clocks (#657), or of ``u``, on the others."""
    text = _SV.replace("  mid m(.*);", "  mid m(.*);\n  mid m2(.*);")
    payload, _w = _build(tmp_path, text=text, static=["m/v/gg.a_en"])
    assert _copies(payload, "a_q") == _COPIES - {"mid.v"} | {"top.m2.v"}


def test_a_path_below_two_modules(tmp_path: Path) -> None:
    """``v/gg.a_en`` fits below ``mid`` and ``oth``, in a design that only the
    tie makes the analysis split: ``w`` in the loop is not named (#657)."""
    text = _SV.replace("leaf u(.ca(cb), .cb(ca), .d);", "oth u(.*);") + (
        "module oth(input logic ca, cb, d);\n  leaf v(.*);\nendmodule\n"
    )
    payload, warnings = _build(tmp_path, text=text, static=["v/gg.a_en"])
    assert _listed(payload) == _ALL
    assert _copies(payload, "a_q") == {"top.lp[*].w"}
    assert not warnings
