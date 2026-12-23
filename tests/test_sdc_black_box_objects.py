"""SDC timing-exception objects on a black-box cell's pin (#282).

#271 resolves ``get_pins u_bb/Y`` on a cell the corpus does not parse to
the net the instance binds to that port, for clock objects. The same
resolution, with the same rules (a plain identifier actual only, in the
nearest scope enclosing the instance), applies to a ``set_case_analysis``
object and to a ``set_false_path`` ``-from`` / ``-to`` / ``-through``
object, in the CDC and RDC reports alike. An expression actual names no
whole net: the object still names nothing, and a ``set_case_analysis`` on
it is still warned about.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_black_box_objects"


def _build(root: Path, fixtures_dir: Path, sv: str, sdc: str) -> tuple[list[str], dict]:
    """Build *sv* with *sdc*; the warnings and the stored clock payload,
    checked against the NetworkX oracle and the SQL fallback."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / sv, root / "design.sv")
    shutil.copy(fixtures_dir / _DIR / sdc, root / "c.sdc")
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert payload == summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload  # NetworkX / SQL parity
    return [w for w in report.warnings if "SDC" in w], payload


def _suspects(payload: dict) -> list[tuple[str, str, str]]:
    return sorted(
        (s["signal_name"], s["driver_domain"], s["reader_domain"])
        for s in payload.get("cdc_suspects", [])
    )


def test_case_analysis_on_a_black_box_pin_ties_the_bound_net(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """The issue's example: ``get_pins u_bb/Y`` ties ``top.sel`` exactly as
    ``get_nets sel`` does, with no warning."""
    warnings, pin = _build(tmp_path / "pin", fixtures_dir, "mux.sv", "case_pin.sdc")
    assert warnings == []
    assert "unmatched_names" not in pin
    _w, net = _build(tmp_path / "net", fixtures_dir, "mux.sv", "case_net.sdc")
    assert pin == net
    _w, none = _build(tmp_path / "none", fixtures_dir, "mux.sv", "none.sdc")
    assert pin != none  # the tie shows in the payload


def test_case_analysis_on_an_expression_actual_still_warns(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``.Y(sel[0])`` names no whole net: the object ties nothing, said."""
    warnings, payload = _build(tmp_path, fixtures_dir, "expr.sv", "case_pin.sdc")
    assert warnings == [
        "SDC set_case_analysis target 'u_bb/Y' (c.sdc:3) matches no net; it ties nothing"
    ]
    assert payload["unmatched_names"] == [
        {"source": "set_case_analysis", "name": "u_bb/Y", "file": "c.sdc", "line": 3}
    ]


def test_false_path_through_a_black_box_pin_covers_the_crossing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``-through [get_pins u_bb/A]`` with ``.A(a_q)`` covers the crossing on
    ``a_q``; without the SDC it is listed."""
    _w, plain = _build(tmp_path / "plain", fixtures_dir, "through.sv", "none.sdc")
    assert _suspects(plain) == [("a_q", "clk_a", "clk_b")]
    warnings, payload = _build(tmp_path / "fp", fixtures_dir, "through.sv", "through.sdc")
    assert warnings == []
    assert _suspects(payload) == []
    assert [(s["signal_name"], s["declared_safe"]) for s in payload["cdc_suppressed"]] == [
        ("a_q", True)
    ]


def test_false_path_through_an_expression_actual_covers_nothing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``.A(~a_q)`` names no whole net, so the crossing stays listed."""
    _w, payload = _build(tmp_path, fixtures_dir, "through_expr.sv", "through.sdc")
    assert _suspects(payload) == [("a_q", "clk_a", "clk_b")]
    assert payload["cdc_suppressed"] == []


def test_false_path_to_a_black_box_pin_covers_the_reset_crossing(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """RDC reads the same false-path objects: ``-to [get_pins u_mon/RST]``
    on the reset net suppresses its reset-domain crossing."""
    _w, plain = _build(tmp_path / "plain", fixtures_dir, "rdc.sv", "none.sdc")
    assert plain["rdc_count"] == 1
    _w, payload = _build(tmp_path / "fp", fixtures_dir, "rdc.sv", "rdc.sdc")
    assert "rdc_count" not in payload
    assert payload["rdc_suppressed_count"] == 1


def test_black_box_constraint_objects_roles() -> None:
    """Only a net-tying ``set_case_analysis`` (``to``) and ``set_false_path``
    (every endpoint role) objects with an instance path are looked up."""
    n_o, n_i, n_t = map(clocks.BlackBoxNet, ("n_o", "n_i", "n_t"))
    nets = {"u_x/O": [n_o], "u_x/I": [n_i], "u_x/T": [n_t]}
    items = [
        ("fp", {"set_type": "false_path", "from": ["u_x/I"], "through": ["u_x/T"], "to": ["c"]}),
        ("ca", {"set_type": "case_analysis", "value": "1", "to": ["u_x/O"]}),
        ("rise", {"set_type": "case_analysis", "value": "rise", "to": ["u_x/O"]}),
        ("mc", {"set_type": "multicycle_path", "to": ["u_x/O"]}),
    ]
    objects = clocks.black_box_constraint_objects(items, lambda p: nets.get(p, []))
    assert objects == [("ca", "u_x/O", n_o), ("fp", "u_x/I", n_i), ("fp", "u_x/T", n_t)]
    attrs = dict(items)
    assert clocks.black_box_case_refs(objects, attrs.__getitem__) == [
        ("ca", clocks.BLACK_BOX_QUERY, "u_x/O", "n_o", "1", ())
    ]
