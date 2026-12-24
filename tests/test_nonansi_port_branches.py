"""Non-ANSI ports that several `` `ifdef `` branches declare (#444).

With no defines every branch is parsed. The header kept the first copy of a
repeated port name, so a port every compile has was `conditional` (DECLARES
0.6) when the skipped branch came first, and the last body declaration gave the
direction, whichever branch it was in. Both now follow the branch a compile
without defines selects, as an ANSI list does (#408).
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "nonansi_branches"
#: An unrelated define: only the selected branches are parsed (select mode).
_SELECT = {"UNRELATED": ""}

_Row = tuple[str, int, float, dict[str, object]]


def _build(tmp_path: Path, src: Path, defines: dict[str, str] | None = None) -> Any:
    """Build a copy of *src* and check both summary builders agree on it."""
    root = tmp_path / ("select" if defines else "both")
    if src.is_dir():
        shutil.copytree(src, root)
    else:
        root.mkdir()
        shutil.copy(src, root / src.name)
    report = run_build(root, options=BuildOptions(defines=defines or {}))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])  # no fallback
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    with store._connect() as conn:
        assert clock_summary_sql(conn) == summary.clock_summary(graph)
    return graph


def _nets(graph: Any, module: str) -> list[_Row]:
    """``(name, line, DECLARES confidence, attrs)`` of each PORT of *module*
    by index, then of each SIGNAL."""
    declares = {
        dst: data["confidence"]
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.DECLARES
    }
    nodes = [
        (n, d)
        for n, d in graph.nodes(data=True)
        if d["kind"] in (NodeKind.PORT, NodeKind.SIGNAL)
        and d["qualified_name"] == f"{module}.{d['name']}"
    ]
    nodes.sort(key=lambda item: item[1]["attrs"].get("index", len(nodes)))
    return [(d["name"], d["line_span"][0], declares[n], dict(d["attrs"])) for n, d in nodes]


def _port(name: str, line: int, index: int, direction: str, **attrs: object) -> _Row:
    """A port of every compile."""
    return name, line, 1.0, {"index": index, "direction": direction, **attrs}


def _alt(name: str, line: int, index: int, direction: str, **attrs: object) -> _Row:
    """A port of a skipped branch only."""
    _name, _line, _confidence, rest = _port(name, line, index, direction, **attrs)
    return name, line, 0.6, {**rest, "conditional": True}


_LOGIC = {"type_text": "logic"}
#: A skipped branch declares the port with another type (#548).
_OTHER: dict[str, object] = {"other_type": True}

_HEADER = {
    "skipped_first": [
        _port("ca", 10, 0, "input", **_LOGIC),
        _port("cb", 10, 1, "input", **_LOGIC),
        _port("d", 14, 2, "input", **_LOGIC),
        _port("dbg", 14, 3, "input", **_LOGIC),
        _port("q", 16, 4, "output"),
    ],
    # The nearest case that was right, unchanged.
    "selected_first": [
        _port("ca", 26, 0, "input", **_LOGIC),
        _port("cb", 26, 1, "input", **_LOGIC),
        _port("d", 28, 2, "input", **_LOGIC),
        _alt("scan", 30, 3, "input", **_LOGIC),
        _port("q", 32, 4, "output"),
    ],
    "reordered": [
        _port("c", 46, 0, "input"),
        _port("b", 46, 1, "input"),
        _port("a", 46, 2, "input"),
        _port("q", 48, 3, "output"),
    ],
    "chain": [
        _port("ca", 54, 0, "input"),
        _alt("fpga", 56, 1, "input"),
        _alt("asic", 58, 2, "input"),
        _port("d", 60, 3, "input", type_text="[7:0]", **_OTHER),
        _port("dbg", 60, 4, "input"),
        _port("q", 62, 5, "output"),
    ],
    "midline": [
        _port("ca", 78, 0, "input"),
        _port("q", 78, 1, "output"),
        _port("d", 78, 2, "input"),
        _port("en", 78, 3, "input"),
    ],
    # One PORT: the plain `reg q;` used to be a SIGNAL beside the skipped copy.
    "redeclared": [
        _port("ca", 84, 0, "input"),
        _port("q", 88, 1, "output", type_text="reg [7:0]", is_net=False),
        _port("dbg", 88, 2, "input"),
        _port("d", 90, 3, "input"),
    ],
    # Skipped copies only, and a real duplicate: unchanged.
    "unselected": [_alt("d", 102, 0, "inout"), _port("q", 106, 1, "output")],
    "duplicate": [_port("d", 116, 0, "inout"), _port("q", 116, 1, "output")],
}

_BODY = {
    "direction_first": [
        _port("ca", 3, 0, "input"),
        _port("d", 3, 1, "input", **_LOGIC),
        _port("q", 3, 2, "output"),
    ],
    "direction_last": [
        _port("ca", 13, 0, "input"),
        _port("d", 13, 1, "input", **_LOGIC),
        _port("q", 13, 2, "output"),
    ],
    "direction_chain": [
        _port("d", 23, 0, "input", type_text="[7:0]", **_OTHER),
        _port("q", 23, 1, "output"),
    ],
    "typed": [
        _port("a", 41, 0, "output", type_text="reg signed [7:0]", **_OTHER),
        _port(
            "b",
            41,
            1,
            "output",
            type_text="reg [1:0]",
            is_net=False,
            attributes={"ASYNC_REG": "TRUE"},
            **_OTHER,
        ),
        _port("c", 41, 2, "output", net_type="wire", is_net=True, **_OTHER),
        _port("d", 41, 3, "output", type_text="logic", unpacked_dims="[1:0]", **_OTHER),
    ],
    "split": [
        _port("q", 68, 0, "output", type_text="reg"),
        _port("r", 68, 1, "output", type_text="reg", is_net=False, **_OTHER),
        _port("s", 68, 2, "output", type_text="reg", is_net=False, **_OTHER),
        _port("t", 68, 3, "output", type_text="reg", **_OTHER),
    ],
    "in_list": [
        _port("a", 92, 0, "input"),
        _port("b", 92, 1, "input"),
        _port("d", 92, 2, "inout", type_text="[1:0]"),
    ],
    "unlisted": [_port("q", 104, 0, "output"), _port("e", 108, 1, "input", **_OTHER)],
    # Skipped declarations only: the last direction, unchanged.
    "undeclared": [_port("d", 114, 0, "inout"), _port("q", 114, 1, "output")],
}

_ANSI = {
    "ansi_chain": [
        _alt("fpga", 5, 0, "input", type_text="input"),
        _alt("asic", 7, 1, "input", type_text="input"),
        _port("d", 9, 2, "input", type_text="input", **_OTHER),
        _port("dbg", 9, 3, "input", type_text="input"),
        _port("q", 11, 4, "output", type_text="output"),
    ],
    # No copy is selected: both stay, unchanged.
    "ansi_unselected": [
        _alt("d", 18, 0, "input", type_text="input"),
        _alt("d", 20, 1, "inout", type_text="inout"),
        _port("q", 22, 2, "output", type_text="output"),
    ],
}

_CASES = [
    pytest.param(name, module, ports, id=module)
    for name, modules in (("header.sv", _HEADER), ("body.sv", _BODY), ("ansi.sv", _ANSI))
    for module, ports in modules.items()
]


@pytest.mark.parametrize(("name", "module", "ports"), _CASES)
def test_ports_follow_the_selected_branch(
    tmp_path: Path, fixtures_dir: Path, name: str, module: str, ports: list[_Row]
) -> None:
    """Direction, type, line, index and DECLARES confidence of every port."""
    graph = _build(tmp_path, fixtures_dir / _DIR / name)
    assert _nets(graph, module) == ports


@pytest.mark.parametrize(
    ("name", "module"),
    # `undeclared` has no direction at all when nothing skipped is read.
    [pytest.param(*case.values[:2], id=case.id) for case in _CASES if case.id != "undeclared"],
)
def test_plain_ports_are_those_of_a_selected_branch_build(
    tmp_path: Path, fixtures_dir: Path, name: str, module: str
) -> None:
    """The unconditional ports, in order, are what a build that reads only the
    selected branches declares; a skipped branch's own port only adds itself, and
    another type there a mark (#548)."""
    both, select = (
        [
            (
                port,
                line,
                confidence,
                {k: v for k, v in attrs.items() if k not in ("index", *_OTHER)},
            )
            for port, line, confidence, attrs in _nets(graph, module)
            if "conditional" not in attrs
        ]
        for graph in (
            _build(tmp_path, fixtures_dir / _DIR / name),
            _build(tmp_path, fixtures_dir / _DIR / name, _SELECT),
        )
    )
    assert both == select


@pytest.mark.parametrize("defines", [None, _SELECT], ids=["no-defines", "select"])
def test_reordered_ports_connect_by_position(
    tmp_path: Path, fixtures_dir: Path, defines: dict[str, str] | None
) -> None:
    """A positional instance binds the selected order, so x is driven and its
    clk_b -> clk_c crossing is listed; it used to bind the skipped one."""
    graph = _build(tmp_path, fixtures_dir / _DIR / "order", defines)
    bound = {
        data["attrs"]["expr_text"]: graph.nodes[dst]["name"]
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CONNECTS
    }
    assert bound == {"clk_a": "clk_a", "clk_b": "clk_b", "d": "d", "x": "q", "1'b1": "en"}
    suspects = summary.clock_summary(graph)["cdc_suspects"]
    assert [(s["signal_name"], s["driver_domain"], s["reader_domain"]) for s in suspects] == [
        ("a_q", "clk_a", "clk_b"),
        ("q", "clk_b", "clk_c"),
    ]
