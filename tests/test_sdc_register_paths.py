"""A ``set_false_path`` register name under an indexed or generate-scoped
instance path (#350).

#316 / #328 read a synthesized register name (``u_sync/q_reg``) as the net
``q`` and matched its instance path by instance names; #343 taught pass 2 to
read a ``get_cells`` path with array / loop indexes and generate scopes, for
instance objects only. The two did not combine: ``u_arr[1]/q_reg``,
``u_arr[*]/q_reg`` and ``gen_blk[0].u_sync/q_reg`` matched no net and waived
nothing. Now pass 2 resolves the instance part of a register name through
#343's reading, binds the register's net in the unit that instance
instantiates, and records the instance chain (``via``, down to that
instance) and a partial index (``element``) on the register edge, so the
analysis picks the copy the chain names:

* ``[*]``, no index, or a generate scope: every element's flop is waived;
* one element or iteration (``[1]``): since #349 the array or loop is
  analysed per element, so the element's flop is waived where its net is
  its own (``.q(qg[i])``); where every element's output is bound to one
  net (``.q(qa)``), the elements share it, the crossing stays listed and
  the command is undecided;
* a plain instance path (``u_top/u_sync/q_reg``) is read by name as before.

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
from hdl_kgraph.graph.clocks import REGISTER_QUERY, register_via_pattern
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_register_paths"

#: The crossings of paths.sv, by the capturing module (and instance path,
#: where the module is analysed per instance).
_ARR = "sync"  # aa into u_arr[*]
_GEN = "gsync"  # ag into gen_blk[*].u_sync
_IF = "isync"  # ai into gen_if.u_gi
_TOP = "msync@top.u_top.u_sync"  # a1 into u_top/u_sync
_M = "msync@top.u_m.u_sync"  # am into u_m[*]/u_sync
#: The same, with u_m analysed per element (#349: an object names u_m[1]).
_M_SPLIT = "msync@top.u_m[0].u_sync@top.u_m[1].u_sync"


def _built(
    root: Path, fixtures_dir: Path, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str], Any]:
    """The clock payload, SDC warnings and graph of paths.sv with
    ``clocks.sdc`` plus *sdc* (or the fixture *sdc_name* alone), checked
    NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "paths.sv", root / "paths.sv")
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "set_false_path" in w], graph


def _end(entry: dict[str, Any]) -> str:
    module = str(entry["reader_id"]).split("::process:")[1].split(".")[0]
    return "@".join([module, *entry.get("instances", ())])


def _waived(payload: dict[str, Any]) -> list[str]:
    """The capturing ends of the crossings the SDC waived."""
    return sorted(_end(e) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    """The capturing ends of the crossings still listed."""
    return sorted(_end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _no_net(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing"


def _no_index(text: str, form: str) -> str:
    """*text*, a warning about an object that names an instance array with
    no index, which names no element (#427), with its hint."""
    return text + (
        "; it names an instance array or generate loop without an index, which names no element: "
        f"write {{{form}}} for every element"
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


@pytest.mark.parametrize(
    ("line", "waived", "said"),
    [
        ("", [], []),
        # Every element of an array: waived. These rows fail before #350
        # ("matches no net").
        ("-to [get_cells {u_arr[*]/q_reg}]", [_ARR], []),
        ("-to [get_pins {u_arr[*]/q_reg/D}]", [_ARR], []),
        ("-to [get_cells {u_arr[*]/*_reg}]", [_ARR], []),
        ("-from [get_clocks ca] -to [get_cells {u_arr[*]/q_reg}]", [_ARR], []),
        ("-to [get_cells {u_m[*]/u_sync/q_reg}]", [_M], []),
        # Every iteration of a generate loop, or an if-generate block.
        ("-to [get_cells {gen_blk[*].u_sync/q_reg}]", [_GEN], []),
        # A loop step with no index names no iteration (#427; every
        # iteration before).
        (
            "-to [get_cells gen_blk.u_sync/q_reg]",
            [],
            [_no_index(_no_net("gen_blk.u_sync/q_reg"), "gen_blk[*].u_sync/q_reg")],
        ),
        ("-to [get_cells gen_if/u_gi/q_reg]", [_IF], []),
        ("-to [get_cells gen_if.u_gi/q_reg]", [_IF], []),
        # One element whose output slices per array element (.q(qa) / .q(qm)
        # on [1:0] arrays, #369): that element's flop is waived.
        ("-to [get_cells {u_arr[1]/q_reg}]", [f"{_ARR}@top.u_arr[1]"], []),
        ("-to [get_pins {u_arr[0]/q_reg/D}]", [f"{_ARR}@top.u_arr[0]"], []),
        ("-to [get_cells {u_m[1]/u_sync/q_reg}]", ["msync@top.u_m[1].u_sync"], []),
        # One iteration whose output is its own (.q(qg[i])): that
        # iteration's flop is waived (#349; undecided before).
        ("-to [get_cells {gen_blk[0].u_sync/q_reg}]", [f"{_GEN}@top.gen_blk[0].u_sync"], []),
        ("-to [get_cells {gen_blk[1].u_sync/q_reg}]", [f"{_GEN}@top.gen_blk[1].u_sync"], []),
        # Options that do not meet: silent.
        ("-from [get_clocks cb] -to [get_cells {u_arr[*]/q_reg}]", [], []),
        # Boundaries: a path or register that names nothing, as before.
        ("-to [get_cells {u_arr[*]/x_reg}]", [], [_no_net("u_arr[*]/x_reg")]),
        ("-to [get_cells {u_nope[*]/q_reg}]", [], [_no_net("u_nope[*]/q_reg")]),
        ("-to [get_cells {u_arr[2]/q_reg}]", [], [_no_net("u_arr[2]/q_reg")]),
        ("-to [get_cells {u_arr[*]/q_reg_0_}]", [], [_no_net("u_arr[*]/q_reg_0_")]),
        ("-to [get_cells {gen_nope[0].u_sync/q_reg}]", [], [_no_net("gen_nope[0].u_sync/q_reg")]),
        # Plain instance paths, read by name (#316), and instance objects
        # (#329, #343): unchanged.
        ("-to [get_cells u_top/u_sync/q_reg]", [_TOP], []),
        # An array step with no index names no element (#427; every
        # element before).
        (
            "-to [get_cells u_m/u_sync/q_reg]",
            [],
            [_no_index(_no_net("u_m/u_sync/q_reg"), "u_m[*]/u_sync/q_reg")],
        ),
        ("-to [get_cells u_top/u_sync]", [_TOP], []),
        # An element instance object: that element's flop (#349).
        ("-to [get_cells {u_arr[1]}]", [f"{_ARR}@top.u_arr[1]"], []),
    ],
    ids=[
        "none",
        "array-every-element",
        "array-every-element-pin",
        "array-every-element-glob-stem",
        "array-every-element-joint",
        "array-every-element-path",
        "loop-every-iteration",
        "loop-no-index",
        "if-block-slash",
        "if-block-dot",
        "array-element",
        "array-element-pin",
        "array-element-path",
        "loop-iteration",
        "loop-iteration-slash",
        "joint-wrong-clock",
        "no-such-register",
        "no-such-instance",
        "out-of-range",
        "dc-bit-of-a-scalar",
        "no-such-block",
        "plain-path",
        "plain-path-array",
        "instance-path",
        "instance-element",
    ],
)
def test_register_paths(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str], said: list[str]
) -> None:
    sdc = f"set_false_path {line}\n" if line else ""
    payload, warnings, _g = _built(tmp_path, fixtures_dir, sdc)
    assert _waived(payload) == waived
    assert not set(waived) & set(_listed(payload))
    assert warnings == said


def test_unmatched_entries(tmp_path: Path, fixtures_dir: Path) -> None:
    """An element register whose array port slices per element (#369) is
    matched (no unmatched entry); a path to no instance is a
    ``set_false_path`` entry as before."""
    sdc = (
        "set_false_path -to [get_cells {u_arr[1]/q_reg}]\n"
        "set_false_path -to [get_cells {u_x[*]/q_reg}]\n"
    )
    payload, _w, _g = _built(tmp_path, fixtures_dir, sdc)
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": "u_x[*]/q_reg", "file": "c.sdc", "line": 4},
    ]


def test_paths_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    """paths.sdc (a parity fixture)."""
    payload, warnings, _g = _built(tmp_path, fixtures_dir, "", "paths.sdc")
    assert _waived(payload) == [_GEN, _IF, "msync@top.u_m[1].u_sync", _ARR]
    assert _listed(payload) == ["msync@top.u_m[0].u_sync", _TOP]
    assert warnings == [_no_net("u_nope[*]/q_reg", 7)]


def _register_edges(graph: Any) -> dict[str, list[tuple[str, dict[str, Any], float]]]:
    out: dict[str, list[tuple[str, dict[str, Any], float]]] = {}
    for _src, dst, data in graph.edges(data=True):
        attrs = data["attrs"]
        if data["kind"] is EdgeKind.CONSTRAINS and attrs.get("query") == REGISTER_QUERY:
            extra = {k: attrs[k] for k in ("via", "element") if k in attrs}
            out.setdefault(str(attrs["pattern"]), []).append(
                (dst.split("::")[-1], extra, data["confidence"])
            )
    return {k: sorted(v, key=lambda e: (e[0], str(e[1]))) for k, v in out.items()}


def test_pass2_edges(tmp_path: Path, fixtures_dir: Path) -> None:
    """Pass 2 binds the register's net in the unit of the instance the path
    names, with the chain down to it (``via``) and a partial index
    (``element``); a plain path is bound by its leaf as before, with neither."""
    sdc = "".join(
        f"set_false_path -to [get_cells {{{p}}}]\n"
        for p in (
            "u_arr[1]/q_reg",
            "u_m[*]/u_sync/q_reg",
            "gen_blk[0].u_sync/q_reg",
            "u_*[*]/q_reg",
            "u_top/u_sync/q_reg",
        )
    )
    _p, _w, graph = _built(tmp_path, fixtures_dir, sdc)
    arr, m_ = "paths.sv::instance:top.u_arr", "paths.sv::instance:top.u_m"
    m_sync, g_sync = "paths.sv::instance:mid.u_sync", "paths.sv::instance:top.u_sync"
    edges = _register_edges(graph)
    assert edges["u_arr[1]/q_reg"] == [("port:sync.q", {"via": [arr], "element": True}, 0.8)]
    assert edges["u_m[*]/u_sync/q_reg"] == [("port:msync.q", {"via": [m_, m_sync]}, 1.0)]
    assert edges["gen_blk[0].u_sync/q_reg"] == [
        ("port:gsync.q", {"via": [g_sync], "element": True}, 0.8)
    ]
    # A glob step: one edge per instance chain and net, ambiguous (mid's
    # port q is no flop's: the analysis leaves it out).
    assert edges["u_*[*]/q_reg"] == [
        ("port:mid.q", {"via": [m_]}, 0.6),
        ("port:sync.q", {"via": [arr]}, 0.6),
    ]
    # A plain path: bound by its leaf (every ``q``), as #316 does.
    assert {dst for dst, extra, _c in edges["u_top/u_sync/q_reg"]} >= {
        "port:msync.q",
        "port:sync.q",
    }
    assert all(not extra for _d, extra, _c in edges["u_top/u_sync/q_reg"])


def test_register_via_pattern() -> None:
    """The name path the expansion (#279) reads for a register bound through
    an instance chain: the chain's names, then the cell (and pin)."""
    names = {"a": "u_top", "b": "u_arr"}.__getitem__
    assert register_via_pattern("u_top/u_arr[1]/q_reg", ("a", "b"), names) == "u_top/u_arr/q_reg"
    assert register_via_pattern("{u_arr[*]}/q_reg/D", ("b",), names) == "u_arr/q_reg/D"
    assert register_via_pattern("u_sync/q_reg", (), names) == "u_sync/q_reg"
