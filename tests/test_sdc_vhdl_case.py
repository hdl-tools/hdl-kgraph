"""SDC objects naming VHDL instances, nets, ports and registers in any case
(#423).

VHDL identifiers are case-insensitive (IEEE 1076 §15.4) and pass 1
lowercases them, but an SDC object path was matched case-sensitively, so
``[get_nets U_X/Y_Z/N]``, spelled as in the VHDL source, matched no net and
waived nothing; only ``u_x/y_z/n`` worked. #352 already matched a generate
label in any case; now every step of a path that is looked up in a VHDL unit
does (the instance steps, the leaf net or port, a register cell's ``_REG``),
in pass 2 and in the analyses, for ``get_nets`` / ``get_pins`` /
``get_cells`` / ``get_ports``, globs, ``set_false_path``,
``set_case_analysis``, ``create_clock`` and ``create_generated_clock``. An
SV step stays case-sensitive, also in a path that crosses languages.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.clocks import register_any_case, register_cell, sdc_step_matches
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_vhdl_case"


def _built(
    root: Path, fixtures_dir: Path, designs: list[str], sdc: str
) -> tuple[dict[str, Any], list[str], Any]:
    """The clock payload, ``c.sdc`` warnings and graph of the fixture
    *designs* with ``clocks.sdc`` plus the line(s) *sdc*, checked NetworkX ==
    stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    for name in designs:
        shutil.copy(fixtures_dir / _DIR / name, root / name)
    text = (fixtures_dir / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(text + sdc + "\n")
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "c.sdc" in w], graph


def _copies(entries: Any) -> list[str]:
    return sorted(i for e in entries for i in e.get("instances", ()))


def _waived(payload: dict[str, Any]) -> list[str]:
    """The instance copies of the crossings the SDC waived."""
    return _copies(payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    """The instance copies of the crossings still listed."""
    return _copies(e for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _sdc_edges(graph: Any) -> list[tuple[str, str, float, dict[str, Any]]]:
    """The CONSTRAINS edges of ``c.sdc`` past the two clocks (every one but
    the ``ca`` / ``cb`` ``create_clock`` ones), their ``pattern`` dropped."""
    out = []
    for src, dst, data in graph.edges(data=True):
        if data["kind"] is not EdgeKind.CONSTRAINS or "c.sdc" not in src:
            continue
        attrs = {k: v for k, v in data["attrs"].items() if k not in ("pattern", "line_span")}
        if src.endswith(("clock:a", "clock:b")):
            continue
        out.append((src, dst, data["confidence"], attrs))
    return sorted(out, key=repr)


def _no_net(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing"


def _fold(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True).lower()


# --------------------------------------------------------------------------- #
# up.vhd: leaf's N under U_X.Y_Z and U_W.Y_Z, labels in upper case
# --------------------------------------------------------------------------- #

#: Each object in another case, with the lower-case spelling that already
#: worked (the "same (correct)" rows of the issue): both waive u_x.y_z alone.
_UPPER_ROWS = [
    ("-through [get_nets U_X/Y_Z/N]", "-through [get_nets u_x/y_z/n]"),
    ("-through [get_nets U_X/y_z/n]", "-through [get_nets u_x/y_z/n]"),
    ("-through [get_nets u_x/y_z/N]", "-through [get_nets u_x/y_z/n]"),
    ("-through [get_nets {U_X/*/N}]", "-through [get_nets {u_x/*/n}]"),
    ("-through [get_nets {U_X/Y_Z/N*}]", "-through [get_nets {u_x/y_z/n*}]"),
    ("-from [get_cells U_X/Y_Z/N_REG]", "-from [get_cells u_x/y_z/n_reg]"),
    ("-from [get_cells U_X/Y_Z/N_reg]", "-from [get_cells u_x/y_z/n_reg]"),
    ("-to [get_pins U_X/Y_Z/Q_REG/D]", "-to [get_pins u_x/y_z/q_reg/D]"),
    ("-to [get_cells U_X]", "-to [get_cells u_x]"),
    ("-to [get_cells U_X/Y_Z]", "-to [get_cells u_x/y_z]"),
]


@pytest.mark.parametrize(("upper", "lower"), _UPPER_ROWS, ids=[u for u, _l in _UPPER_ROWS])
def test_vhdl_object_in_any_case_waives_the_named_copy(
    tmp_path: Path, fixtures_dir: Path, upper: str, lower: str
) -> None:
    """The bold and "no net" rows of #423: waived as the lower-case
    spelling, with the same edges (no leaf-only edge left behind)."""
    payload, warnings, graph = _built(
        tmp_path / "u", fixtures_dir, ["up.vhd"], f"set_false_path {upper}"
    )
    assert warnings == []
    assert "unmatched_names" not in payload
    assert _waived(payload) == ["rtl.u_x.y_z"]
    assert _listed(payload) == ["rtl.u_w.y_z"]
    low_payload, low_warnings, low_graph = _built(
        tmp_path / "l", fixtures_dir, ["up.vhd"], f"set_false_path {lower}"
    )
    assert low_warnings == []
    assert _fold(payload) == _fold(low_payload)
    assert _sdc_edges(graph) == _sdc_edges(low_graph)


def test_bare_vhdl_net_in_any_case_waives_every_copy(tmp_path: Path, fixtures_dir: Path) -> None:
    """``[get_nets -hierarchical N]`` names ``n`` in every copy, as ``n`` does."""
    payload, warnings, _g = _built(
        tmp_path, fixtures_dir, ["up.vhd"], "set_false_path -through [get_nets -hierarchical N]"
    )
    assert warnings == []
    assert _listed(payload) == []
    assert payload["cdc_suppressed_count"] == 1


def test_vhdl_port_in_any_case(tmp_path: Path, fixtures_dir: Path) -> None:
    """``[get_ports D0]`` resolves to the port ``d0`` (and is no miss)."""
    payload, warnings, graph = _built(
        tmp_path, fixtures_dir, ["up.vhd"], "set_false_path -from [get_ports D0]"
    )
    assert warnings == []
    assert "unmatched_names" not in payload
    assert [(dst, conf) for _s, dst, conf, _a in _sdc_edges(graph)] == [
        ("up.vhd::port:top.d0", 1.0)
    ]


def test_case_analysis_in_any_case_ties_the_named_copy(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings, _g = _built(
        tmp_path, fixtures_dir, ["up.vhd"], "set_case_analysis 0 [get_nets U_X/Y_Z/N]"
    )
    assert warnings == []
    assert "unmatched_names" not in payload
    assert payload["static_nets"] == ["rtl.u_x.y_z.n"]


@pytest.mark.parametrize(
    "line",
    [
        "create_clock -name z -period 3 [get_nets U_X/Y_Z/N]",
        "create_clock -name z -period 3 [get_ports CA]",
        "create_generated_clock -name g -source [get_ports CA] -divide_by 2"
        " [get_nets U_X/Y_Z/N]\nset_clock_groups -asynchronous"
        " -group [get_clocks -include_generated_clocks a] -group b",
        "create_generated_clock -name g -source [get_pins U_X/Y_Z/N_REG/Q] -divide_by 2"
        " [get_ports CB]",
    ],
)
def test_clock_object_in_any_case(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    """A clock's (or a generated clock's) object or ``-source`` in another
    case is no miss, and reads as its lower-case spelling."""
    payload, warnings, _g = _built(tmp_path / "u", fixtures_dir, ["up.vhd"], line)
    assert warnings == []
    assert "unmatched_names" not in payload
    low = line.replace("U_X/Y_Z/N_REG", "u_x/y_z/n_reg").replace("U_X/Y_Z/N", "u_x/y_z/n")
    low = low.replace("CA", "ca").replace("CB", "cb")
    low_payload, low_warnings, _lg = _built(tmp_path / "l", fixtures_dir, ["up.vhd"], low)
    assert low_warnings == []
    assert _fold(payload) == _fold(low_payload)


@pytest.mark.parametrize(
    ("guard", "said"),
    [
        ("get_ports -quiet CA", []),
        ("get_cells -quiet U_X/Y_Z", []),
        ("get_nets -quiet U_X/Y_Z/N", []),
        ("get_ports -quiet NOPE", ["NOPE"]),
    ],
)
def test_guard_object_in_any_case(
    tmp_path: Path, fixtures_dir: Path, guard: str, said: list[str]
) -> None:
    """An SDC guard (#283) on a VHDL port, instance or net written in
    another case holds, so the commands under it are read."""
    sdc = f"if {{[llength [{guard}]] > 0}} {{\n  set_false_path -through [get_nets U_X/Y_Z/N]\n}}"
    payload, _w, _g = _built(tmp_path, fixtures_dir, ["up.vhd"], sdc)
    assert [r["name"] for r in payload.get("unmatched_names", ())] == said
    assert _waived(payload) == ([] if said else ["rtl.u_x.y_z"])


def test_vhdl_name_still_missing_is_warned(tmp_path: Path, fixtures_dir: Path) -> None:
    """A name no VHDL net has in any case still matches no net."""
    payload, warnings, _g = _built(
        tmp_path, fixtures_dir, ["up.vhd"], "set_false_path -through [get_nets U_X/Y_Z/NOPE]"
    )
    assert warnings == [_no_net("U_X/Y_Z/NOPE")]
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": "U_X/Y_Z/NOPE", "file": "c.sdc", "line": 3}
    ]


# --------------------------------------------------------------------------- #
# gen.vhd: leaf under gen_blk(i)/u_s (#352)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "path", ["gen_blk(0)/u_s/n", "GEN_BLK(0)/u_s/n", "GEN_BLK(0)/U_S/n", "GEN_BLK(0)/u_s/N"]
)
def test_generate_path_in_any_case(tmp_path: Path, fixtures_dir: Path, path: str) -> None:
    """The instance step and the leaf below a generate label match in any
    case, as the label already did (#352): one iteration waived alone."""
    payload, warnings, graph = _built(
        tmp_path, fixtures_dir, ["gen.vhd"], f"set_false_path -through [get_nets {path}]"
    )
    assert warnings == []
    assert _waived(payload) == ["rtl.gen_blk[0].u_s"]
    assert _listed(payload) == ["rtl.gen_blk[1].u_s"]
    (edge,) = _sdc_edges(graph)
    assert edge[3]["via"] == ["gen.vhd::instance:rtl.u_s"]


# --------------------------------------------------------------------------- #
# Mixed languages and SV: only the VHDL steps match in any case
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("obj", "waived"),
    [
        ("U_X/Nq", ["rtl.u_x"]),  # VHDL step in any case, SV leaf as written
        ("u_x/Nq", ["rtl.u_x"]),
        ("U_X/nq", []),  # the SV leaf is case-sensitive
    ],
)
def test_vhdl_top_over_sv_leaf(
    tmp_path: Path, fixtures_dir: Path, obj: str, waived: list[str]
) -> None:
    payload, warnings, _g = _built(
        tmp_path, fixtures_dir, ["vt.vhd", "sleaf.sv"], f"set_false_path -through [get_nets {obj}]"
    )
    assert _waived(payload) == waived
    assert warnings == ([] if waived else [_no_net(obj)])


@pytest.mark.parametrize(
    ("obj", "waived"),
    [
        ("-through [get_nets u_x/N]", ["stop.u_x"]),  # SV step as written, VHDL leaf any case
        ("-from [get_cells u_x/N_REG]", ["stop.u_x"]),
        ("-through [get_nets U_X/n]", []),  # the SV step is case-sensitive
        ("-to [get_cells U_X]", []),
    ],
)
def test_sv_top_over_vhdl_leaf(
    tmp_path: Path, fixtures_dir: Path, obj: str, waived: list[str]
) -> None:
    payload, warnings, _g = _built(
        tmp_path, fixtures_dir, ["st.sv", "vleaf.vhd"], f"set_false_path {obj}"
    )
    assert _waived(payload) == waived
    name = obj.split("[get_", 1)[1].split(" ", 1)[1].rstrip("]")
    assert warnings == ([] if waived else [_no_net(name)])


@pytest.mark.parametrize(
    ("obj", "waived"),
    [
        ("-through [get_nets u_x/Nq]", ["svtop.u_x"]),
        ("-from [get_cells u_x/Nq_reg]", ["svtop.u_x"]),
        ("-through [get_nets U_X/Nq]", []),
        ("-through [get_nets u_x/NQ]", []),
        ("-from [get_cells u_x/Nq_REG]", []),  # ``_REG`` reads a VHDL register only
        ("-to [get_cells U_X]", []),
    ],
)
def test_sv_names_stay_case_sensitive(
    tmp_path: Path, fixtures_dir: Path, obj: str, waived: list[str]
) -> None:
    payload, warnings, _g = _built(
        tmp_path, fixtures_dir, ["sv.sv", "sleaf.sv"], f"set_false_path {obj}"
    )
    assert _waived(payload) == waived
    name = obj.split("[get_", 1)[1].split(" ", 1)[1].rstrip("]")
    assert warnings == ([] if waived else [_no_net(name)])


# --------------------------------------------------------------------------- #
# The shared helpers
# --------------------------------------------------------------------------- #


def test_sdc_step_matches() -> None:
    assert sdc_step_matches("u_x", "U_X", True)
    assert sdc_step_matches("u_x", "U_*", True)
    assert not sdc_step_matches("u_x", "U_X", False)
    assert not sdc_step_matches("u_x", "U_*", False)
    assert sdc_step_matches("Nq", "Nq", False)
    assert not sdc_step_matches("Nq", "nq", False)


def test_register_any_case() -> None:
    for cell, any_case in [("n_reg", False), ("N_REG", True), ("n_Reg", True), ("q_reg_3_", False)]:
        match = register_cell(cell)
        assert match is not None
        assert register_any_case(match) is any_case
    assert register_cell("n_rg") is None
