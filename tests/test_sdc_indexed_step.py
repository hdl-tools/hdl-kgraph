"""An index in an SDC path step is no glob class (#474).

``{u1[0]}`` names element 0 of the instance array ``u1``. Read as a glob it
also matches the text ``u10``, so a false path or tie for an array that is not
in this build, or past its end, silently waived (or tied) the unrelated
instance ``u10``; for the bare instance object the class even won over the
real array. Now ``[N]``, ``[*]`` and ``[N:M]`` after a name are an index in
every step, as #298 made them in a leaf: such a step names an element, or an
escaped name that holds the brackets, or nothing, with the usual warning. Any
other bracket (``u[ab]``, ``u[1-3]``), and a number of several digits in the
middle of a name (``u[12]*``), is a class as before.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.clocks import sdc_step_matches, without_indexes
from hdl_kgraph.graph.power import _element_resolved
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_indexed_step"

#: The instances of ``leaf`` in each design, as the crossings list them.
_COPIES = {
    "base.sv": {"top.u10", "top.u2"},
    "base.vhd": {"rtl.u10", "rtl.u2", "rtl.\\w[0]\\"},
    "escaped.sv": {"top.u10", "top.\\u1[0]", "top.\\g[0].u"},
}


def _built(
    root: Path, fixtures_dir: Path, design: str, line: str, *edits: tuple[str, str], **options: Any
) -> tuple[dict[str, Any], list[str], Any]:
    """The clock payload, SDC warnings and graph of *design* with *edits*, the
    clocks ``a`` / ``b`` and *line* as line 3 of ``c.sdc``."""
    text = (fixtures_dir / _DIR / design).read_text()
    for old, new in edits:
        assert old in text
        text = text.replace(old, new)
    root.mkdir(exist_ok=True)
    (root / design).write_text(text)
    (root / "c.sdc").write_text((fixtures_dir / _DIR / "clocks.sdc").read_text() + line + "\n")
    report = run_build(root, options=BuildOptions(**options))
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    if not options:
        assert summary.clock_summary(graph) == payload
        with SqliteStore(db)._connect() as conn:
            assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "SDC " in w], graph


def _copies(entries: list[dict[str, Any]]) -> set[str]:
    return {inst for entry in entries for inst in entry.get("instances", [""])}


def _waived(payload: dict[str, Any]) -> set[str]:
    return _copies(payload.get("cdc_suppressed", []))


def _bound(graph: Any) -> list[tuple[str, str]]:
    """The ``(net or instance, via)`` of the edges of line 3."""
    return sorted(
        (
            dst.split(":")[-1],
            "/".join(graph.nodes[v]["name"] for v in data["attrs"].get("via") or ()),
        )
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CONSTRAINS and data["attrs"]["line_span"][0] == 3
    )


def _no_net(name: str) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:3) matches no net; it waives nothing"


_ARRAY = ("  leaf u10 ", "  leaf u1 (.ca(ca), .cb(cb), .d(d), .s(s), .q());\n  leaf u10 ")
_BOTH = pytest.mark.parametrize("design", ["base.sv", "base.vhd"])


# -- no such element: names nothing ---------------------------------------------------


@_BOTH
@pytest.mark.parametrize(
    "line",
    [
        "-to [get_cells {u1[0]}]",
        "-from [get_cells {u1[0]}]",
        "-to [get_cells {u1[0]/q_reg}]",
        "-from [get_cells {u1[0]/a_q_reg}]",
        "-to [get_pins {u1[0]/q_reg/D}]",
        "-through [get_nets {u1[0]/a_q}]",
        "-through [get_pins {u1[0]/a_q}]",
        "-to [get_cells {u1[5:0]}]",
        "-to [get_cells {u1[5:0]/q_reg}]",
        "-to [get_cells {u1[*]}]",
        # A glob elsewhere in the step does not turn its index into a class.
        "-to [get_cells {u*[0]}]",
        "-to [get_cells {u?[0]/q_reg}]",
        "-to [get_cells {u1[0]*}]",
        "-through [get_nets {u1[0]*/a_q}]",
    ],
)
def test_an_index_of_no_array_names_nothing(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str
) -> None:
    payload, warnings, graph = _built(tmp_path, fixtures_dir, design, f"set_false_path {line}")
    name = line.split("{")[1].split("}")[0]
    assert payload.get("cdc_suppressed", []) == []
    assert warnings == [_no_net(name)]
    assert [row["name"] for row in payload["unmatched_names"]] == [name]
    assert _bound(graph) == []


@pytest.mark.parametrize("obj", ["u1[0]", "u1[0]/q_reg", "u1[0]/a_q"])
def test_an_index_of_a_scalar_names_nothing(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    query = "-through [get_nets" if obj.endswith("/a_q") else "-to [get_cells"
    payload, warnings, graph = _built(
        tmp_path, fixtures_dir, "base.sv", f"set_false_path {query} {{{obj}}}]", _ARRAY
    )
    assert (_waived(payload), warnings, _bound(graph)) == (set(), [_no_net(obj)], [])


@_BOTH
@pytest.mark.parametrize("obj", ["[get_pins {u1[0]/sel_reg/Q}]", "[get_nets {u1[0]/sel}]"])
def test_a_tie_on_no_element_ties_nothing(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str
) -> None:
    payload, warnings, graph = _built(tmp_path, fixtures_dir, design, f"set_case_analysis 0 {obj}")
    name = obj.split("{")[1].split("}")[0]
    assert "static_nets" not in payload
    assert payload["cdc_suspect_count"] == 1
    assert warnings == [
        f"SDC set_case_analysis target {name!r} (c.sdc:3) matches no net; it ties nothing"
    ]
    assert _bound(graph) == []


def test_a_config_tie_on_no_element_ties_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    """``[cdc] static`` reads its path the same way."""
    payload, _w, _g = _built(tmp_path, fixtures_dir, "base.sv", "", static=["u1[0]/sel"])
    assert "static_nets" not in payload
    payload, _w, _g = _built(tmp_path, fixtures_dir, "base.sv", "", static=["u10/sel"])
    assert payload["static_nets"] == ["top.u10.sel"]


@_BOTH
@pytest.mark.parametrize(
    "command",
    [
        "create_clock -name z -period 3",
        "create_generated_clock -name z -divide_by 2 -source [get_ports ca]",
    ],
)
def test_a_clock_on_no_element_clocks_nothing(
    tmp_path: Path, fixtures_dir: Path, design: str, command: str
) -> None:
    line = f"{command} [get_pins {{u1[0]/a_q_reg/Q}}]"
    _payload, warnings, graph = _built(tmp_path, fixtures_dir, design, line)
    assert "SDC clock 'z' object 'u1[0]/a_q_reg/Q' (c.sdc:3) matches no net" in warnings
    assert not [net for net, _via in _bound(graph) if net.endswith(".a_q")]


def test_a_generated_source_on_no_element_names_no_net(tmp_path: Path, fixtures_dir: Path) -> None:
    line = (
        "create_generated_clock -name z -divide_by 2 -source [get_pins {u1[0]/a_q_reg/Q}] "
        "[get_pins u2/sel_reg/Q]"
    )
    _payload, _warnings, graph = _built(tmp_path, fixtures_dir, "base.sv", line)
    assert _bound(graph) == [("leaf.sel", "")]


# -- the array ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "waived"),
    [
        ("-to [get_cells {u1[0]}]", {"top.u1[0]"}),
        ("-from [get_cells {u1[1]}]", {"top.u1[1]"}),
        ("-to [get_cells {u1[0]/q_reg}]", {"top.u1[0]"}),
        ("-through [get_nets {u1[0]/a_q}]", {"top.u1[0]"}),
        ("-to [get_cells {u1[*]}]", {"top.u1"}),
        ("-to [get_cells {u*[*]}]", {"top.u1"}),
        ("-to [get_cells u10]", {"top.u10"}),
        ("-to [get_cells u10/q_reg]", {"top.u10"}),
        # Past the end.
        ("-to [get_cells {u1[5]}]", set()),
        ("-to [get_cells {u1[5]/q_reg}]", set()),
        ("-to [get_pins {u1[5]/q_reg/D}]", set()),
        ("-through [get_nets {u1[5]/a_q}]", set()),
        ("-to [get_cells {u1[1:0]}]", set()),
    ],
)
def test_the_array_element_is_named(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: set[str]
) -> None:
    payload, warnings, _g = _built(tmp_path, fixtures_dir, "array.sv", f"set_false_path {line}")
    assert _waived(payload) == waived
    name = line.split("{")[-1].split("}")[0]
    assert warnings == ([] if waived else [_no_net(name)])


def test_an_element_is_tied_alone(tmp_path: Path, fixtures_dir: Path) -> None:
    line = "set_case_analysis 0 [get_pins {u1[0]/sel_reg/Q}]"
    payload, warnings, _g = _built(tmp_path, fixtures_dir, "array.sv", line)
    assert (payload["static_nets"], warnings) == (["top.u1[0].sel"], [])


@pytest.mark.parametrize(
    ("obj", "named"),
    [
        ("m/u1[0]", True),
        ("m/u1[0]/q_reg", True),
        ("m:u1[0]:q_reg", True),
        ("m:u1:0:q_reg", True),
        ("m*/u1[0]", True),
        ("m_u1_0_/q_reg", True),
        # A flattened name with the index in brackets (#530): these are no u10.
        ("m_u1[0]", True),
        ("m_u1[0]/q_reg", True),
        ("m_u1[0]_q_reg", True),
        ("m_u*[0]/q_reg", True),
        ("m_u1[5]", False),
        ("m_u1[5]/q_reg", False),
        ("m_u1[5]_q_reg", False),
        ("m_u*[5]/q_reg", False),
        ("m/u1[5]/q_reg", False),
        ("m:u1[5]", False),
    ],
)
def test_below_a_path(tmp_path: Path, fixtures_dir: Path, obj: str, named: bool) -> None:
    line = f"set_false_path -to [get_cells {{{obj}}}]"
    payload, warnings, _g = _built(tmp_path, fixtures_dir, "mid.sv", line)
    assert _waived(payload) == ({"mid.u1[0]"} if named else set())
    assert warnings == ([] if named else [_no_net(obj)])


@pytest.mark.parametrize("obj", ["m_u1[5]/a_q", "m/u1[5]/a_q", "m:u1[5]:a_q"])
def test_a_net_below_a_path(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    line = f"set_false_path -through [get_nets {{{obj}}}]"
    payload, warnings, graph = _built(tmp_path, fixtures_dir, "mid.sv", line)
    assert (_waived(payload), warnings, _bound(graph)) == (set(), [_no_net(obj)], [])


@pytest.mark.parametrize(("design", "unit"), [("loop.sv", "top"), ("loop.vhd", "rtl")])
@pytest.mark.parametrize(
    ("line", "scope"),
    [
        ("-to [get_cells {g[0]/u}]", "g[0]"),
        ("-to [get_cells {g[0].u/q_reg}]", "g[0]"),
        ("-through [get_nets {g[0]/u/a_q}]", "g[0]"),
        ("-to [get_cells g0/u]", "g0"),
        # A flattened name with the index in brackets (#530).
        ("-to [get_cells {g[0]_u}]", "g[0]"),
        ("-to [get_cells {g[0]_u/q_reg}]", "g[0]"),
        ("-to [get_cells {g[0]_u_q_reg}]", "g[0]"),
        ("-through [get_nets {g[0]_u/a_q}]", "g[0]"),
        # The block g0 is no iteration of g, flattened or past the loop.
        ("-to [get_cells {g[7]_u}]", ""),
        ("-through [get_nets {g[7]_u/a_q}]", ""),
        ("-to [get_cells {g[7]/u}]", ""),
    ],
)
def test_a_loop_index(
    tmp_path: Path, fixtures_dir: Path, design: str, unit: str, line: str, scope: str
) -> None:
    payload, warnings, _g = _built(tmp_path, fixtures_dir, design, f"set_false_path {line}")
    assert _waived(payload) == ({f"{unit}.{scope}.u"} if scope else set())
    assert len(warnings) == (0 if scope else 1)


# -- names that hold the brackets --------------------------------------------------------


@pytest.mark.parametrize(
    ("obj", "copy"),
    [
        ("u1[0]", "top.\\u1[0]"),
        ("\\u1[0]", "top.\\u1[0]"),
        ("*1[0]", "top.\\u1[0]"),
        ("g[0].u", "top.\\g[0].u"),
        ("u10", "top.u10"),
    ],
)
@pytest.mark.parametrize("tail", ["", "/q_reg", "/q_reg/D", "/a_q"])
def test_an_escaped_name(
    tmp_path: Path, fixtures_dir: Path, obj: str, copy: str, tail: str
) -> None:
    """The backslash of ``\\u1[0]`` is no part of the name (IEEE 1800 §5.6.1)."""
    query = {"/q_reg/D": "-to [get_pins", "/a_q": "-through [get_nets"}.get(tail, "-to [get_cells")
    line = f"set_false_path {query} {{{obj}{tail}}}]"
    payload, warnings, _g = _built(tmp_path, fixtures_dir, "escaped.sv", line)
    assert (_waived(payload), warnings) == ({copy}, [])
    assert _copies(payload["cdc_suspects"]) == _COPIES["escaped.sv"] - {copy}


def test_an_extended_name(tmp_path: Path, fixtures_dir: Path) -> None:
    """The brackets of a VHDL extended identifier are its own (#436); its
    backslashes are part of it, so ``w[0]`` is another name."""
    line = "set_false_path -to [get_cells {{{}}}]"
    payload, warnings, _g = _built(
        tmp_path / "a", fixtures_dir, "base.vhd", line.format("\\w[0]\\")
    )
    assert (_waived(payload), warnings) == ({"rtl.\\w[0]\\"}, [])
    payload, warnings, _g = _built(tmp_path / "b", fixtures_dir, "base.vhd", line.format("w[0]"))
    assert (_waived(payload), warnings) == (set(), [_no_net("w[0]")])


@pytest.mark.parametrize(("obj", "net"), [("u_bb1[0]/A", "b_q"), ("u_bb10/A", "a_q")])
def test_a_black_box_cell(tmp_path: Path, fixtures_dir: Path, obj: str, net: str) -> None:
    line = f"set_false_path -through [get_pins {{{obj}}}]"
    payload, warnings, _g = _built(tmp_path, fixtures_dir, "cells.sv", line)
    assert ([e["signal_name"] for e in payload["cdc_suppressed"]], warnings) == ([net], [])


@pytest.mark.parametrize(
    ("line", "bound"),
    [
        # A register's bits, not the instance s_reg0.
        ("-to [get_cells {s_reg[0] s_reg[1]}]", ["top.s", "top.s"]),
        ("-to [get_pins {s_reg[0]/D s_reg[1]/D}]", ["top.s", "top.s"]),
        ("-to [get_cells {s*_reg[0] s*_reg[1]}]", ["top.s", "top.s"]),
        ("-to [get_cells s_reg0]", ["top.s_reg0"]),
    ],
)
def test_a_register_bit(tmp_path: Path, fixtures_dir: Path, line: str, bound: list[str]) -> None:
    payload, warnings, graph = _built(
        tmp_path, fixtures_dir, "registers.sv", f"set_false_path {line}"
    )
    assert ([net for net, _via in _bound(graph)], warnings) == (bound, [])
    waived = [e["signal_name"] for e in payload["cdc_suppressed"]]
    assert waived == (["a"] if "top.s" in bound else ["x"])


# -- real classes ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("obj", "waived"),
    [
        ("u[ab]", {"top.ua", "top.ub"}),
        ("u[ab]/q_reg", {"top.ua", "top.ub"}),
        ("u[1-3]", {"top.u1", "top.u2"}),
        ("u[1-3]/q_reg", {"top.u1", "top.u2"}),
        ("u[!12]", {"top.ua", "top.ub"}),
        ("u[12]*", {"top.u1", "top.u2"}),
        # An index where it ends the step, whether or not there is an array u.
        ("u[12]", set()),
        ("u[12]/q_reg", set()),
    ],
)
def test_a_glob_class(tmp_path: Path, fixtures_dir: Path, obj: str, waived: set[str]) -> None:
    line = f"set_false_path -to [get_cells {{{obj}}}]"
    payload, warnings, _g = _built(tmp_path, fixtures_dir, "classes.sv", line)
    assert _waived(payload) == waived
    assert warnings == ([] if waived else [_no_net(obj)])


@pytest.mark.parametrize(
    ("name", "pattern", "vhdl", "matches"),
    [
        ("u10", "u1[0]", False, False),
        ("u10", "u1[0]", True, False),
        ("u10", "u1[ 0 ]", False, False),
        ("u15", "u1[5:0]", False, False),
        ("u10", "u1[0]*", False, False),
        ("u12", "u[1][2]", False, False),
        ("u1.x", "u[12].x", False, False),
        ("u1x", "u[12]x", False, True),
        ("u1", "u[12]", False, False),
        ("u_0__q", "u_[0]__q", False, True),  # a flattened name's element
        ("u_0", "u_[0]", False, False),
        ("u1", "u[1-2]", False, True),
        ("12", "[12][12]", False, False),
        ("1", "[12]", False, True),  # no name before it
        ("u[0]", "u[[]0]", False, True),
        ("\\u1[0]", "u1[0]", False, True),
        ("\\u1[0]", "\\u1[0]", False, True),
        ("\\u10", "u1[0]", False, False),
        ("\\u1[0]", "u10", False, False),
        ("\\u1[0]\\", "\\u1[0]\\", True, True),
        ("\\u1[0]\\", "u1[0]", True, False),
    ],
)
def test_step_matches(name: str, pattern: str, vhdl: bool, matches: bool) -> None:
    assert sdc_step_matches(name, pattern, vhdl) is matches


def test_without_indexes() -> None:
    assert without_indexes("g[0].u[3][*]") == "g.u"
    assert without_indexes("u[ab]") == "u[ab]"
    assert without_indexes("u[7:0]*") == "u*"
    assert without_indexes("\\g[0]\\") == "\\g[0]\\"


def test_a_upf_element_index_is_no_class() -> None:
    assert not _element_resolved("u1[0]", ["top.u10"])
    assert _element_resolved("u[ab]", ["top.ua"])
