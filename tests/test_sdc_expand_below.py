"""The copies below an instance that is not analysed per instance path (#662).

A false path on ``p`` analyses `mid`, and the `wrap` and `leaf` in it, per instance
path. `wrap` is also ``top.u``, which no path names: its crossings are those of the
shared copy. That copy was kept for `wrap`, and not for the `leaf` in it, so the
crossing of ``top.u.w`` was neither listed nor waived.
NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CLOCKS = """create_clock -name A -period 5 [get_ports ca]
create_clock -name B -period 7 [get_ports cb]
"""
_CELLS = ("set_false_path -from [get_cells p]", "set_false_path -from [get_cells p2]")
_NETS = tuple(f"set_false_path -through [get_nets {p}/h/w/r]" for p in ("p", "p2"))
_TIE = "set_case_analysis 0 [get_nets p/h/w/r]"
_ON = "(.ca(ca), .cb(cb), .d(d));"

#: The row of the copies that are not analysed per instance path has no instance.
_SHARED = ("r", "")


@pytest.fixture(params=["top.sv", "top.vhd"])
def design(request: pytest.FixtureRequest, fixtures_dir: Path) -> tuple[str, str]:
    return request.param, (fixtures_dir / "expand_below" / request.param).read_text()


@pytest.fixture
def verilog(fixtures_dir: Path) -> str:
    return (fixtures_dir / "expand_below" / "top.sv").read_text()


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _built(root: Path, name: str, text: str, *lines: str) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)
    (root / "paths.sdc").write_text(_CLOCKS + "".join(f"{line}\n" for line in lines))
    assert run_build(root).parse_error_count == 0
    return _payload(root)


def _rows(payload: dict[str, Any], key: str) -> list[tuple[str, str]]:
    """``(signal, instance)``; a VHDL path starts with the architecture's name."""
    return sorted(
        (e["signal_name"], re.sub("^rtl", "top", label))
        for e in payload.get(key, [])
        for label in e["instances"] or [""]
    )


@pytest.mark.parametrize(
    ("lines", "listed", "waived"),
    [
        (_CELLS, [_SHARED], ["top.p.h.w", "top.p2.h.w"]),
        (_NETS, [_SHARED], ["top.p.h.w", "top.p2.h.w"]),
        (_NETS[:1], [_SHARED, ("r", "top.p2.h.w")], ["top.p.h.w"]),
        # A tie of one copy waives nothing.
        ((_TIE,), [_SHARED, ("r", "top.p.h.w"), ("r", "top.p2.h.w")], []),
    ],
    ids=["cells", "nets", "one net", "tie"],
)
def test_the_crossing_beside_the_named_ones_is_listed(
    tmp_path: Path,
    design: tuple[str, str],
    lines: tuple[str, ...],
    listed: list[tuple[str, str]],
    waived: list[str],
) -> None:
    payload = _built(tmp_path, *design, *lines)
    assert _rows(payload, "cdc_suspects") == listed
    assert _rows(payload, "cdc_suppressed") == [("r", where) for where in waived]


def test_a_path_to_every_instance_waives_all(tmp_path: Path, design: tuple[str, str]) -> None:
    payload = _built(tmp_path, *design, *_CELLS, "set_false_path -from [get_cells u/w]")
    assert payload["cdc_suspects"] == []
    waived = [("r", where) for where in ("top.p.h.w", "top.p2.h.w", "top.u.w")]
    assert _rows(payload, "cdc_suppressed") == waived


def test_three_levels_down(tmp_path: Path, verilog: str) -> None:
    ports = "(input logic ca, cb, d);"
    deep = verilog.replace("leaf w", "low1 a")
    for name, below in (("low1", "low2 b"), ("low2", "leaf w")):
        deep += f"module {name} {ports}\n  {below} {_ON}\nendmodule\n"
    payload = _built(tmp_path, "top.sv", deep, *_CELLS)
    assert _rows(payload, "cdc_suspects") == [_SHARED]
    waived = [("r", "top.p.h.a.b.w"), ("r", "top.p2.h.a.b.w")]
    assert _rows(payload, "cdc_suppressed") == waived


@pytest.mark.parametrize("lines", [_CELLS, _NETS], ids=["cells", "nets"])
def test_an_instance_under_another_top(tmp_path: Path, verilog: str, lines: tuple[str]) -> None:
    text = verilog.replace(f"  wrap u {_ON}\n", "")
    text += f"module other (input logic ca, cb, d);\n  wrap u {_ON}\nendmodule\n"
    payload = _built(tmp_path, "top.sv", text, *lines)
    assert _rows(payload, "cdc_suspects") == [_SHARED]
    assert _rows(payload, "cdc_suppressed") == [("r", "top.p.h.w"), ("r", "top.p2.h.w")]


def test_a_module_split_for_its_clocks(tmp_path: Path, verilog: str) -> None:
    """No SDC path: `mid` has another clock in each instance, on a port that `wrap`
    does not get."""
    text = verilog.replace("module mid (input logic ca,", "module mid (input logic cx, ca,")
    text = text.replace("  wrap h", "  logic x;\n  always_ff @(posedge cx) x <= d;\n  wrap h")
    for inst, clock in (("p", "ca"), ("p2", "cb")):
        text = text.replace(f"mid {inst} (", f"mid {inst} (.cx({clock}), ")
    payload = _built(tmp_path, "top.sv", text)
    listed = [_SHARED, ("r", "top.p.h.w"), ("r", "top.p2.h.w")]
    assert _rows(payload, "cdc_suspects") == listed


@pytest.mark.parametrize(
    ("line", "waived", "left"),
    [
        ("", [], 1),
        (_NETS[0].replace("h/w", "h/b"), ["top.p.h.b"], 2),
        (_CELLS[0], ["top.p.h.b"], 2),
        (_TIE.replace("h/w", "h/b"), [], 3),
        ("create_clock -name X -period 3 [get_nets p/h/b/r]", [], 3),
        ("set_false_path -from [get_cells u/b]", ["top.u.b"], 1),
    ],
    ids=["none", "net", "cell", "tie", "clock", "the other instance"],
)
def test_one_path_does_not_join_the_clocks_of_the_rest(
    tmp_path: Path, verilog: str, line: str, waived: list[str], left: int
) -> None:
    """`pair` ties the clocks of one `leaf` together, so `leaf` is analysed per
    instance. With a path into `p`, `pair` is as well: the two in ``top.u`` were one
    again, `ca` and `cb` one net, and no crossing of the design was listed."""
    text = verilog.replace(
        f"  leaf w {_ON}", f"  leaf a (.ca(cb), .cb(cb), .d(d));\n  leaf b {_ON}"
    ).replace("wrap", "pair")
    own = "  logic t, v;\n  always_ff @(posedge ca) t <= d;\n  always_ff @(posedge cb) v <= t;\n"
    text = text.replace(f"  pair u {_ON}\n", f"  pair u {_ON}\n{own}")
    payload = _built(tmp_path, "top.sv", text, line)
    assert _rows(payload, "cdc_suppressed") == [("r", where) for where in waived]
    listed = _rows(payload, "cdc_suspects")
    assert ("t", "") in listed
    copies = sum(e["occurrence_count"] for e in payload["cdc_suspects"] if e["signal_name"] == "r")
    assert copies == left  # one for all instances that no path tells apart
    assert not {("r", where) for where in waived} & set(listed)


def test_the_clocks_of_the_rest_in_vhdl(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / "expand_below" / "top.vhd").read_text()
    leaf = "  w : entity work.leaf port map (ca => ca, cb => cb, d => d);\n"
    text = text.replace(leaf, leaf.replace("ca => ca", "ca => cb").replace("w :", "a :") + leaf)
    payload = _built(tmp_path, "top.vhd", text, _NETS[0])
    assert _rows(payload, "cdc_suppressed") == [("r", "top.p.h.w")]
    # `top` stands for the architecture of `wrap` in the row of ``u``.
    assert _rows(payload, "cdc_suspects") == [("r", "top.p2.h.w"), ("r", "top.w")]


@pytest.mark.parametrize("other_top", [False, True])
def test_the_clocks_of_the_rest_further_down(tmp_path: Path, verilog: str, other_top: bool) -> None:
    """Two levels between `mid` and the `leaf` whose clocks are tied together."""
    text = verilog.replace(f"  leaf w {_ON}", f"  low x {_ON}")
    text += (
        "module low (input logic ca, cb, d);\n"
        f"  leaf a (.ca(cb), .cb(cb), .d(d));\n  leaf b {_ON}\nendmodule\n"
    )
    if other_top:
        text = text.replace(f"  wrap u {_ON}\n", "")
        text += f"module other (input logic ca, cb, d);\n  wrap u {_ON}\nendmodule\n"
    payload = _built(tmp_path, "top.sv", text, _NETS[0].replace("h/w", "h/x/b"))
    assert _rows(payload, "cdc_suppressed") == [("r", "top.p.h.x.b")]
    rest = "other.u.x.b" if other_top else "low.b"
    assert _rows(payload, "cdc_suspects") == [("r", rest), ("r", "top.p2.h.x.b")]


def test_update_equals_build(tmp_path: Path, verilog: str) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    assert _rows(_built(one, "top.sv", verilog), "cdc_suspects") == [_SHARED]
    _built(two, "top.sv", verilog, *_CELLS)
    (one / "paths.sdc").write_text((two / "paths.sdc").read_text())
    run_update(one)
    updated, built = _payload(one), _payload(two)
    assert updated == built
    assert _rows(updated, "cdc_suspects") == [_SHARED]
