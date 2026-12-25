"""Register names folded into their instance's flattened name (#373, part 2).

``u_top_u_sync_q_reg`` and ``gen_blk_0__u_sync_q_reg`` resolve through the
register route (``REGISTER_QUERY``) just like ``u_top/u_sync/q_reg`` and
``gen_blk[0].u_sync/q_reg``, honoring element slicing (#369), undecided rules
(#349), vector bit forms (#328), and ambiguity hints (#372).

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
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_flattened_folded_reg"

# Crossings keyed by "<module>:<signal>" (plus "@<instance>" when split).
_TOP_Q = "msync:d"
_TOP_QV = "msync:dv"
_GEN = "gsync:d"
_ARR_Q = "sync:q"
_ARR_QS = "sync:qs"
_IF = "isync:d"
_H = "hsync:d"
_XA = "csync:d"
_XB = "dsync:d"
_REAL = "top:ar"


def _built(
    root: Path, fixtures_dir: Path, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "folded.sv", root / "folded.sv")
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    said = [w for w in report.warnings if "set_false_path" in w or "get_cells" in w]
    return payload, said


def _tag(entry: dict[str, Any]) -> str:
    proc = str(entry["reader_id"]).split("::process:")[1]
    mod = proc.split(".")[0]
    sig = str(entry["signal_name"])
    # Distinguish sync's two always_ff blocks (q at line 14 vs qs at line 15)
    if mod == "sync":
        line = proc.split("@")[1]
        base = _ARR_Q if line == "14" else _ARR_QS
    else:
        base = f"{mod}:{sig}"
    return "@".join([base, *entry.get("instances", ())])


def _waived(payload: dict[str, Any]) -> list[str]:
    return sorted(_tag(e) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(_tag(e) for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _no_net(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing"


def _ambiguous(name: str, paths: str, count: int = 2, line: int = 3) -> str:
    # The readings name the register, not an instance: "paths" (#392).
    return (
        f"SDC get_cells name {name!r} (c.sdc:{line}) reads as {count} flattened "
        f"paths ({paths}); it names none of them, so name one by its path"
    )


def _undecided(line: int = 3) -> str:
    return (
        f"c.sdc: 1 set_false_path command(s) the graph cannot match to a crossing "
        f"(line {line}): "
        "a -from or -to net is one of several nets its register process drives, a -through "
        "net or instance is on only some of the combinational paths into the crossing net, or "
        "an instance object stands for flops it cannot tell from those of other instances, so "
        "the crossings they may waive stay listed"
    )


_ALL = sorted([_TOP_Q, _TOP_QV, _GEN, _ARR_Q, _ARR_QS, _IF, _H, _XA, _XB, _REAL])
_GEN0, _GEN1 = f"{_GEN}@top.gen_blk[0].u_sync", f"{_GEN}@top.gen_blk[1].u_sync"
_ARR_Q0, _ARR_Q1 = f"{_ARR_Q}@top.u_arr[0]", f"{_ARR_Q}@top.u_arr[1]"
_ARR_Q01 = f"{_ARR_Q}@top.u_arr[0]@top.u_arr[1]"
_ARR_QS01 = f"{_ARR_QS}@top.u_arr[0]@top.u_arr[1]"

_SPLIT_LISTED = {
    "-to [get_cells gen_blk_0__u_sync_q_reg]": [_GEN1],
    "-to [get_pins gen_blk_1__u_sync_q_reg/D]": [_GEN0],
    "-to [get_cells u_arr_0__q_reg]": [_ARR_Q1, _ARR_QS01],
    "-to [get_cells u_arr_0__qs_reg]": [_ARR_Q01, _ARR_QS01],
}


@pytest.mark.parametrize(
    ("line", "waived", "said"),
    [
        # Issue #373.2 repro rows (fail before fix):
        ("-to [get_cells u_top_u_sync_q_reg]", [_TOP_Q], []),
        ("-to [get_cells gen_blk_0__u_sync_q_reg]", [_GEN0], []),
        # Pin forms:
        ("-to [get_pins u_top_u_sync_q_reg/D]", [_TOP_Q], []),
        ("-to [get_pins gen_blk_1__u_sync_q_reg/D]", [_GEN1], []),
        # Vivado and Design Compiler vector bit forms, both bits (#692):
        ("-to [get_cells {u_top_u_sync_qv_reg[0] u_top_u_sync_qv_reg[1]}]", [_TOP_QV], []),
        ("-to [get_cells {u_top_u_sync_qv_reg_0_ u_top_u_sync_qv_reg_1_}]", [_TOP_QV], []),
        # Flattened glob + folded register:
        ("-to [get_cells gen_blk_*__u_sync_q_reg]", [_GEN], []),
        # Array element folded register: sliced port decided (#369), shared port undecided:
        ("-to [get_cells u_arr_0__q_reg]", [_ARR_Q0], []),
        ("-to [get_cells u_arr_0__qs_reg]", [], [_undecided()]),
        # If-generate and mixed `/` + folded register:
        ("-to [get_cells gen_if_u_gi_q_reg]", [_IF], []),
        ("-to [get_cells u_g/g_on_u_h_q_reg]", [_H], []),
        # Ambiguous folded register (u_x/y_z/q_reg vs u_x_y/z/q_reg):
        (
            "-to [get_cells u_x_y_z_q_reg]",
            [],
            [
                _ambiguous("u_x_y_z_q_reg", "u_x/y_z/q_reg, u_x_y/z/q_reg"),
                _no_net("u_x_y_z_q_reg"),
            ],
        ),
        # Boundaries:
        # Unfolded #351 register form unchanged:
        ("-to [get_cells u_top_u_sync/q_reg]", [_TOP_Q], []),
        # Real top-level signal u_top_u_sync_r wins over any folded split:
        ("-to [get_cells u_top_u_sync_r_reg]", [_REAL], []),
        # DC bit on scalar flop matches no net (#328 rule):
        ("-to [get_cells u_top_u_sync_q_reg_0_]", [], [_no_net("u_top_u_sync_q_reg_0_")]),
        # Unknown register or out-of-range loop iteration matches no net:
        ("-to [get_cells u_top_u_sync_nope_reg]", [], [_no_net("u_top_u_sync_nope_reg")]),
        ("-to [get_cells gen_blk_2__u_sync_q_reg]", [], [_no_net("gen_blk_2__u_sync_q_reg")]),
        # Cell (not Q pin) in -through matches no net:
        ("-through [get_cells u_top_u_sync_q_reg]", [], [_no_net("u_top_u_sync_q_reg")]),
    ],
    ids=[
        "parent-child-folded-reg",
        "loop-iter-folded-reg",
        "parent-child-folded-pin",
        "loop-iter-folded-pin",
        "vector-vivado-bit",
        "vector-dc-bit",
        "glob-loop-folded-reg",
        "array-sliced-folded-reg",
        "array-shared-folded-reg-undecided",
        "if-gen-folded-reg",
        "mixed-path-folded-reg",
        "ambiguous-folded-reg",
        "boundary-unfolded-351",
        "boundary-real-signal-wins",
        "boundary-dc-bit-scalar",
        "boundary-unknown-reg",
        "boundary-out-of-range",
        "boundary-through-cell",
    ],
)
def test_folded_registers(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str], said: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, f"set_false_path {line}\n")
    assert _waived(payload) == waived
    split = _SPLIT_LISTED.get(line, [])
    whole = {e.split("@")[0] for e in [*waived, *split]}
    expected_listed = sorted([*(e for e in _ALL if e not in whole), *split])
    assert _listed(payload) == expected_listed
    assert warnings == said


def test_folded_fixture_and_unmatched(tmp_path: Path, fixtures_dir: Path) -> None:
    """Parity fixture folded.sdc waives u_top_u_sync_q_reg and iteration 0 of
    gen_blk_0__u_sync_q_reg, and records ``flattened`` on u_x_y_z_q_reg."""
    payload, warnings = _built(tmp_path, fixtures_dir, "", "folded.sdc")
    assert _waived(payload) == sorted([_TOP_Q, _GEN0])
    assert warnings == [
        _ambiguous("u_x_y_z_q_reg", "u_x/y_z/q_reg, u_x_y/z/q_reg", line=5),
        _no_net("u_x_y_z_q_reg", 5),
    ]
    assert payload["unmatched_names"] == [
        {
            "source": "set_false_path",
            "name": "u_x_y_z_q_reg",
            "file": "c.sdc",
            "line": 5,
            "flattened": ["u_x/y_z/q_reg", "u_x_y/z/q_reg"],
            "flattened_instance": False,  # a register's paths (#396)
        }
    ]
