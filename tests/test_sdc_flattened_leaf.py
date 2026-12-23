"""#397: a ``get_nets`` / ``get_pins`` / register object under a flattened
instance prefix counts only the readings under which the object exists.

``u_x_y_z`` reads as ``u_x/y_z`` and ``u_x_y/z``, but only ``u_x/y_z``
(``leaf_a``) holds ``n``, its register and its port ``e``. An object naming
one of them names that one reading: it resolves with ``via``, waives (ties,
clocks) only ``leaf_a``'s object and warns nothing about flattening. One
that exists under no reading (``u_x_y_z/nosuch``) gets the plain "matches
no net". One under several readings stays ambiguous, listing only the
readings that hold it, and emits no CONSTRAINS edge by its leaf name. A
real instance of the prefix's name still wins (#351).

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import networkx as nx
import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_flattened_leaf"
_VIA = ["leaf.sv::instance:top.u_x", "leaf.sv::instance:mid_a.y_z"]


def _built(
    root: Path, fixtures_dir: Path, sdc: str, sv: str | None = None, design: str = "leaf.sv"
) -> tuple[dict[str, Any], list[str], nx.MultiDiGraph, Path]:
    root.mkdir(parents=True, exist_ok=True)
    if sv is None:
        shutil.copy(fixtures_dir / _DIR / design, root / design)
    else:
        (root / "leaf.sv").write_text(sv)
    (root / "c.sdc").write_text((fixtures_dir / _DIR / "clocks.sdc").read_text() + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "SDC" in w], graph, db


def _edges(graph: nx.MultiDiGraph) -> list[tuple[str, Any, float]]:
    """``(target, via, confidence)`` of the CONSTRAINS edges of line 3."""
    out = []
    for _u, v, d in graph.edges(data=True):
        attrs = d.get("attrs", {})
        if d["kind"] is EdgeKind.CONSTRAINS and attrs.get("line_span", [0])[0] == 3:
            out.append((v, attrs.get("via"), d["confidence"]))
    return sorted(out, key=repr)


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(s["signal_id"] for s in payload.get("cdc_suspects", []))


_N = "leaf.sv::signal:leaf_a.n"
_M = "leaf.sv::signal:leaf_b.m"


@pytest.mark.parametrize(
    ("line", "target", "confidence"),
    [
        ("set_false_path -through [get_nets u_x_y_z/n]", _N, 1.0),
        ("set_false_path -through [get_pins u_x_y_z/n_reg/Q]", _N, 1.0),
        ("set_false_path -from [get_cells u_x_y_z/n_reg]", _N, 1.0),
        ("set_false_path -through [get_pins u_x_y_z/e]", "leaf.sv::port:leaf_a.e", 1.0),
        # A glob inside the flattened prefix (#373).
        ("set_false_path -through [get_nets u_x_?_z/n]", _N, 0.8),
    ],
    ids=["nets", "register-pin", "register-cell", "port-pin", "glob"],
)
def test_single_reading_resolves(
    tmp_path: Path, fixtures_dir: Path, line: str, target: str, confidence: float
) -> None:
    """The one reading that holds the object resolves it with ``via``; no
    warning, no ``unmatched_names``; only ``n``'s crossing is waived."""
    payload, warnings, graph, _db = _built(tmp_path, fixtures_dir, line + "\n")
    assert warnings == []
    assert "unmatched_names" not in payload
    assert _edges(graph) == [(target, _VIA, confidence)]
    assert not any("flat_ambiguous" in d.get("attrs", {}) for _n, d in graph.nodes(data=True))
    if target == _N:
        assert _listed(payload) == [_M]
        assert [s["signal_id"] for s in payload["cdc_suppressed"]] == [_N]


def test_single_reading_case_analysis(tmp_path: Path, fixtures_dir: Path) -> None:
    """``set_case_analysis`` ties ``u_x/y_z/n`` (#397)."""
    payload, warnings, graph, _db = _built(
        tmp_path, fixtures_dir, "set_case_analysis 0 [get_nets u_x_y_z/n]\n"
    )
    assert warnings == []
    assert "unmatched_names" not in payload
    assert payload["static_nets"] == ["leaf_a.n"]
    assert _edges(graph) == [(_N, _VIA, 1.0)]


def test_single_reading_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    """``create_clock`` on ``u_x/y_z/n`` (#397): the clock's object binds it."""
    payload, warnings, graph, _db = _built(
        tmp_path, fixtures_dir, "create_clock -name z -period 3 [get_nets u_x_y_z/n]\n"
    )
    assert warnings == []
    assert "unmatched_names" not in payload
    assert _edges(graph) == [(_N, _VIA, 1.0)]


def test_no_reading_plain_miss(tmp_path: Path, fixtures_dir: Path) -> None:
    """An object under no reading gets the plain "matches no net", with no
    ``flattened`` hint and no CONSTRAINS edge (#397)."""
    payload, warnings, graph, db = _built(
        tmp_path, fixtures_dir, "set_false_path -through [get_nets u_x_y_z/nosuch]\n"
    )
    assert warnings == [
        "SDC set_false_path object 'u_x_y_z/nosuch' (c.sdc:3) matches no net; it waives nothing"
    ]
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": "u_x_y_z/nosuch", "file": "c.sdc", "line": 3}
    ]
    assert _edges(graph) == []
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert out.exit_code == 0, out.output
    assert "flattened" not in out.output


def test_no_reading_leaf_elsewhere_emits_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    """A leaf that exists only outside every reading (``q0``, a port of
    ``top``) is not bound by its bare name (#397)."""
    payload, warnings, graph, _db = _built(
        tmp_path, fixtures_dir, "set_false_path -through [get_nets u_x_y_z/q0]\n"
    )
    assert warnings == [
        "SDC set_false_path object 'u_x_y_z/q0' (c.sdc:3) matches no net; it waives nothing"
    ]
    assert [r["name"] for r in payload["unmatched_names"]] == ["u_x_y_z/q0"]
    assert "flattened" not in payload["unmatched_names"][0]
    assert _edges(graph) == []


@pytest.mark.parametrize(
    ("line", "query", "name", "tail"),
    [
        (
            "set_false_path -to [get_pins u_x_y_z/q_reg/D]",
            "get_pins",
            "u_x_y_z/q_reg/D",
            "/q_reg/D",
        ),
        ("set_false_path -through [get_pins u_x_y_z/d]", "get_pins", "u_x_y_z/d", "/d"),
    ],
    ids=["register-pin", "port-pin"],
)
def test_both_readings_ambiguous_without_edges(
    tmp_path: Path, fixtures_dir: Path, line: str, query: str, name: str, tail: str
) -> None:
    """An object under both readings stays ambiguous (#392), waives
    nothing and emits no CONSTRAINS edge by its leaf name (#397)."""
    payload, warnings, graph, _db = _built(tmp_path, fixtures_dir, line + "\n")
    readings = [f"u_x/y_z{tail}", f"u_x_y/z{tail}"]
    assert warnings == [
        f"SDC {query} name {name!r} (c.sdc:3) reads as 2 flattened paths "
        f"({', '.join(readings)}); it names none of them, so name one by its path",
        f"SDC set_false_path object {name!r} (c.sdc:3) matches no net; it waives nothing",
    ]
    assert payload["unmatched_names"] == [
        {
            "source": "set_false_path",
            "name": name,
            "file": "c.sdc",
            "line": 3,
            "flattened": readings,
            "flattened_instance": False,  # a pin's paths, not instances (#396)
        }
    ]
    assert _edges(graph) == []
    assert _listed(payload) == [_N, _M]


_THREE = (
    "module inner (input logic ca, cb, d, output logic q);\n"
    "  leaf_a z (.ca(ca), .cb(cb), .d(d), .e(d), .q(q));\n"
    "endmodule\n"
)


def test_ambiguous_lists_only_readings_that_hold(tmp_path: Path, fixtures_dir: Path) -> None:
    """With a third reading (``u_x/y/z``, also ``leaf_a``), ``u_x_y_z/n``
    is ambiguous between the two readings that hold ``n``; ``u_x_y/z``
    (no ``n``) is not listed (#397)."""
    sv = (fixtures_dir / _DIR / "leaf.sv").read_text()
    sv = sv.replace(
        "  leaf_a y_z (.ca(ca), .cb(cb), .d(d), .e(d), .q(q));\n",
        "  logic q2;\n"
        "  leaf_a y_z (.ca(ca), .cb(cb), .d(d), .e(d), .q(q));\n"
        "  inner y (.ca(ca), .cb(cb), .d(d), .q(q2));\n",
    )
    payload, warnings, graph, _db = _built(
        tmp_path, fixtures_dir, "set_false_path -through [get_nets u_x_y_z/n]\n", _THREE + sv
    )
    assert warnings[0] == (
        "SDC get_nets name 'u_x_y_z/n' (c.sdc:3) reads as 2 flattened paths "
        "(u_x/y/z/n, u_x/y_z/n); it names none of them, so name one by its path"
    )
    assert payload["unmatched_names"][0]["flattened"] == ["u_x/y/z/n", "u_x/y_z/n"]
    assert _edges(graph) == []


_REAL = "  mid_b u_x_y_z (.ca(ca), .cb(cb), .d(d1), .q());  // real name u_x_y_z\n"


@pytest.mark.parametrize(
    ("line", "edge"),
    [
        ("set_false_path -through [get_nets u_x_y_z/n]", (_N, None, 1.0)),
        ("set_false_path -from [get_cells u_x_y_z/n_reg]", (_N, None, 1.0)),
    ],
    ids=["nets", "register"],
)
def test_real_name_wins(
    tmp_path: Path, fixtures_dir: Path, line: str, edge: tuple[str, Any, float]
) -> None:
    """A real instance ``u_x_y_z`` decides (#351): it holds no ``n``, so the
    object matches no net, with no ``flattened`` hint, as before."""
    sv = (fixtures_dir / _DIR / "leaf.sv").read_text()
    sv = sv.replace("  mid_b u_x_y (", _REAL + "  mid_b u_x_y (")
    payload, warnings, graph, _db = _built(tmp_path, fixtures_dir, line + "\n", sv)
    name = line.split()[-1].rstrip("]")
    assert warnings == [
        f"SDC set_false_path object {name!r} (c.sdc:3) matches no net; it waives nothing"
    ]
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": name, "file": "c.sdc", "line": 3}
    ]
    assert _edges(graph) == [edge]


# -- the VHDL twin (#418) --------------------------------------------------------------

_VHDL_N = "leaf.vhd::signal:rtl.n"


@pytest.mark.parametrize(
    ("obj", "confidence"),
    [
        ("-through [get_nets u_x_y_z/n]", 1.0),
        ("-from [get_cells u_x_y_z/n_reg]", 1.0),
        ("-through [get_pins u_x_y_z/n_reg/Q]", 1.0),
        ("-from [get_cells u_x_y_z_n_reg]", 1.0),  # folded into the name (#373)
        ("-through [get_nets {u_x_?_z/n}]", 0.8),
    ],
)
def test_vhdl_single_reading(
    tmp_path: Path, fixtures_dir: Path, obj: str, confidence: float
) -> None:
    payload, warnings, graph, _db = _built(
        tmp_path, fixtures_dir, f"set_false_path {obj}\n", design="leaf.vhd"
    )
    assert warnings == []
    assert "unmatched_names" not in payload
    ((target, via, conf),) = _edges(graph)
    assert [graph.nodes[v]["name"] for v in via] == ["u_x", "y_z"]
    assert (target, conf) == (_VHDL_N, confidence)
    assert [s["signal_name"] for s in payload["cdc_suppressed"]] == ["n"]
    assert [s["signal_name"] for s in payload["cdc_suspects"]] == ["m"]


@pytest.mark.parametrize(
    ("query", "prefix", "tail"),
    [("get_pins", "u_x_y_z/q_reg/D", "/q_reg/D"), ("get_cells", "u_x_y_z_q_reg", "/q_reg")],
    ids=["pin", "folded"],
)
def test_vhdl_both_readings_ambiguous(
    tmp_path: Path, fixtures_dir: Path, query: str, prefix: str, tail: str
) -> None:
    payload, warnings, graph, _db = _built(
        tmp_path, fixtures_dir, f"set_false_path -to [{query} {prefix}]\n", design="leaf.vhd"
    )
    readings = [f"u_x/y_z{tail}", f"u_x_y/z{tail}"]
    assert warnings[0] == (
        f"SDC {query} name {prefix!r} (c.sdc:3) reads as 2 flattened paths "
        f"({', '.join(readings)}); it names none of them, so name one by its path"
    )
    assert payload["unmatched_names"][0]["flattened"] == readings
    assert _edges(graph) == []
    assert not payload.get("cdc_suppressed")


def test_vhdl_no_reading(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings, graph, _db = _built(
        tmp_path,
        fixtures_dir,
        "set_false_path -through [get_nets u_x_y_z/nosuch]\n",
        design="leaf.vhd",
    )
    assert warnings == [
        "SDC set_false_path object 'u_x_y_z/nosuch' (c.sdc:3) matches no net; it waives nothing"
    ]
    assert "flattened" not in payload["unmatched_names"][0]
    assert _edges(graph) == []
