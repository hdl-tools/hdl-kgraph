"""A Vivado / SV-form ``get_nets`` / ``get_pins`` path through an
instance-array element or a generate scope (#388).

``{u[1]/a_q}``, ``{u[*]/a_q}``, ``g[2].on.u/a_q``, ``g[*].on.u/a_q`` and the
flattened ``g_2__on_u/a_q`` matched no net: pass 2 bound the leaf ``a_q`` by
name only, and the analysis read the path's names, where no instance is
called ``u[1]`` (a glob reading of ``u[1]`` even matched an instance ``u1``,
waiving it in place of the element). Now pass 2 reads the path with the
``get_cells`` step reader (#343, #351) and binds the leaf in the
instantiated module through the instance chain, as for the Quartus form
``{u:1:a_q}`` (#373, #387): the same CONSTRAINS edge (``via``, ``element``,
``selects``), so the same per-element split in the CDC and RDC views, case
analysis and clocks. A plain instance path (``u1/a_q``) is read by name as
before; an index out of range or an absent loop iteration names no net.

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
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_ELEMENTS = "sdc_net_elements"  # #387's designs
_DIR = "sdc_net_paths"

_LEAF = "leaf"
_U0, _U1, _U2 = (f"{_LEAF}@top.u[{i}]" for i in range(3))
_G0, _G2 = f"{_LEAF}@top.g[0].on.u", f"{_LEAF}@top.g[2].on.u"


def _build(
    root: Path, design: Path, sdc: str, base: str | None = None
) -> tuple[dict[str, Any], list[str], list[tuple[str, str, dict[str, Any], float]]]:
    """The clock payload, SDC warnings and CONSTRAINS edges (to nets and
    instances) of *design* with *base* (#387's ``clocks.sdc`` by default)
    plus *sdc*, checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(design, root / design.name)
    if base is None:
        base = (design.parent.parent / _ELEMENTS / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(base + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    edges = sorted(
        (
            src.split("::")[-1],
            dst.split("::")[-1],
            {k: v for k, v in d["attrs"].items() if k != "line_span"},
            float(d["confidence"]),
        )
        for src, dst, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONSTRAINS and d["attrs"].get("query") != "ports"
    )
    return payload, [w for w in report.warnings if "c.sdc" in w], edges


def _end(entry: dict[str, Any]) -> str:
    module = str(entry["reader_id"]).split("::process:")[1].split(".")[0]
    return "@".join([module, *entry.get("instances", ())])


def _waived(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _no_net(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing"


# -- the issue's rows ------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "line", "waived", "listed", "said"),
    [
        ("array.sv", "-through [get_nets {u[1]/a_q}]", [_U1], [f"{_U0}@top.u[2]"], []),
        ("array.sv", "-from [get_nets {u[1]/a_q}]", [_U1], [f"{_U0}@top.u[2]"], []),
        ("array.sv", "-through [get_nets {u[*]/a_q}]", [_LEAF], [], []),
        ("generate.sv", "-through [get_nets g[2].on.u/a_q]", [_G2], [_G0], []),
        ("generate.sv", "-through [get_nets g[*].on.u/a_q]", [_LEAF], [], []),
        ("generate.sv", "-through [get_nets g_2__on_u/a_q]", [_G2], [_G0], []),
        # Still no net: an index out of range, an absent loop iteration.
        ("array.sv", "-through [get_nets {u[7]/a_q}]", [], [_LEAF], [_no_net("u[7]/a_q")]),
        (
            "generate.sv",
            "-through [get_nets g[1].on.u/a_q]",
            [],
            [_LEAF],
            [_no_net("g[1].on.u/a_q")],
        ),
    ],
    ids=[
        "element",
        "element-from",
        "every-element",
        "loop-iteration",
        "every-iteration",
        "flattened",
        "out-of-range",
        "absent-iteration",
    ],
)
def test_net_path_false_path(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    line: str,
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _ELEMENTS / design, f"set_false_path {line}\n"
    )
    assert _waived(payload) == waived
    assert _listed(payload) == listed
    assert warnings == said


# -- the same as the Quartus form -------------------------------------------------


def _clock_pair(obj: str) -> str:
    return (
        f"create_clock -name z -period 3 [get_nets {obj}]\n"
        "set_false_path -from [get_clocks z] -to [get_clocks b]\n"
    )


@pytest.mark.parametrize(
    ("design", "vivado", "quartus", "names"),
    [
        ("array", "-through [get_nets {u[1]/a_q}]", "-through [get_nets {u:1:a_q}]", None),
        ("array", "-from [get_nets {u[1]/a_q}]", "-from [get_nets {u:1:a_q}]", None),
        ("array", "-through [get_nets {u[*]/a_q}]", "-through [get_nets {u:*:a_q}]", None),
        ("array", "-through [get_nets {u[7]/a_q}]", "-through [get_nets {u:7:a_q}]", None),
        ("array", "-to [get_pins {u[1]/q}]", "-to [get_pins {u:1:q}]", None),
        ("array", "-through [get_pins {u[1]/d}]", "-through [get_pins {u:1:d}]", None),
        (
            "array",
            "-from [get_clocks a] -through [get_nets {u[2]/a_q}]",
            "-from [get_clocks a] -through [get_nets {u:2:a_q}]",
            None,
        ),
        (
            "generate",
            "-through [get_nets g[2].on.u/a_q]",
            "-through [get_nets {g:2:on:u:a_q}]",
            None,
        ),
        (
            "generate",
            "-through [get_nets g[*].on.u/a_q]",
            "-through [get_nets {g:*:on:u:a_q}]",
            None,
        ),
        (
            "generate",
            "-through [get_nets g_2__on_u/a_q]",
            "-through [get_nets {g:2:on:u:a_q}]",
            ("g_2__on_u/a_q", "g:2:on:u:a_q"),
        ),
        (
            "generate",
            "-through [get_nets g[1].on.u/a_q]",
            "-through [get_nets {g:1:on:u:a_q}]",
            None,
        ),
        ("bounds", "-through [get_nets {u_big[3]/a_q}]", "-through [get_nets {u_big:3:a_q}]", None),
        ("bounds", "-to [get_nets {w_arr[1]/d}]", "-to [get_nets {w_arr:1:d}]", None),
        ("rdc", "-through [get_nets {u[1]/r_q}]", "-through [get_nets {u:1:r_q}]", None),
        ("rdc", "-from [get_nets {u[1]/r_q}]", "-from [get_nets {u:1:r_q}]", None),
        ("case", "0 [get_nets {u[1]/sel}]", "0 [get_nets {u:1:sel}]", None),
        ("case", "0 [get_nets {u[*]/sel}]", "0 [get_nets {u:*:sel}]", None),
        ("case", "0 [get_nets {u[7]/sel}]", "0 [get_nets {u:7:sel}]", None),
        ("case", "0 [get_nets {ub[3]/sel}]", "0 [get_nets {ub:3:sel}]", None),
        ("case", "0 [get_pins {u[1]/s}]", "0 [get_pins {u:1:s}]", None),
        ("clock", "{u[1]/div}", "{u:1:div}", None),
        ("clock", "{u[*]/div}", "{u:*:div}", None),
        ("clock", "{ub[3]/div}", "{ub:3:div}", None),
        ("clock", "{u[5]/div}", "{u:5:div}", None),
    ],
)
def test_same_as_quartus(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    vivado: str,
    quartus: str,
    names: tuple[str, str] | None,
) -> None:
    """The Vivado / SV form gives exactly what the Quartus form gives: the
    CONSTRAINS edges (all but their ``pattern``), the payload and the
    warnings, with the object's name swapped."""

    def sdc(line: str) -> str:
        if design == "case":
            return f"set_case_analysis {line}\n"
        if design == "clock":
            return _clock_pair(line)
        return f"set_false_path {line}\n"

    def name(line: str) -> str:
        if design == "clock":
            return line.strip("{}")
        return line.rsplit("[get_", 1)[-1].split(" ", 1)[1].rstrip("]").strip("{}")

    v_name, q_name = names or (name(vivado), name(quartus))
    path = fixtures_dir / _ELEMENTS / f"{design}.sv"
    v_payload, v_said, v_edges = _build(tmp_path / "v", path, sdc(vivado))
    q_payload, q_said, q_edges = _build(tmp_path / "q", path, sdc(quartus))

    def blind(edges: list[tuple[str, str, dict[str, Any], float]]) -> list[Any]:
        return [(s, d, {k: v for k, v in a.items() if k != "pattern"}, c) for s, d, a, c in edges]

    assert blind(v_edges) == blind(q_edges)
    assert json.dumps(v_payload, sort_keys=True).replace(v_name, "@") == json.dumps(
        q_payload, sort_keys=True
    ).replace(q_name, "@")
    assert [w.replace(v_name, "@") for w in v_said] == [w.replace(q_name, "@") for w in q_said]


def test_edges(tmp_path: Path, fixtures_dir: Path) -> None:
    """The CONSTRAINS edge of each form, as the Quartus form's (#387): an
    element keyed in ``selects``, a loop iteration with its valid indexes,
    ``[*]`` with no ``element``; a plain instance path unchanged (no
    ``via``)."""
    sdc = (
        "set_false_path -through [get_nets {u[1]/a_q}]\n"
        "set_false_path -through [get_nets {u[*]/a_q}]\n"
        "set_false_path -through [get_nets g[2].on.w/a_q]\n"
        "set_false_path -through [get_nets u1/a_q]\n"
    )
    _p, _w, edges = _build(tmp_path, fixtures_dir / _DIR / "named.sv", sdc)
    u, w = "instance:top.u", "instance:top.w"
    assert edges == [
        (
            "timing_constraint:false_path@2",
            "signal:leaf.a_q",
            {
                "pattern": "u[1]/a_q",
                "query": "nets",
                "role": "through",
                "via": [f"named.sv::{u}"],
                "element": True,
                "selects": [["[1]", "u[1]", [[0, 2]]]],
            },
            1.0,
        ),
        (
            "timing_constraint:false_path@3",
            "signal:leaf.a_q",
            {"pattern": "u[*]/a_q", "query": "nets", "role": "through", "via": [f"named.sv::{u}"]},
            0.8,
        ),
        (
            "timing_constraint:false_path@4",
            "signal:leaf.a_q",
            {
                "pattern": "g[2].on.w/a_q",
                "query": "nets",
                "role": "through",
                "via": [f"named.sv::{w}"],
                "element": True,
                "selects": [["[2]", "g[2].on.w", [[0, 2]], [[0], [2]]]],
            },
            1.0,
        ),
        (
            "timing_constraint:false_path@5",
            "signal:leaf.a_q",
            {"pattern": "u1/a_q", "query": "nets", "role": "through"},
            1.0,
        ),
    ]


# -- instances whose names a glob reading of the index matches ------------------


@pytest.mark.parametrize(
    ("line", "waived", "listed", "said"),
    [
        # u[1] is the element, not the instance u1 (before: u1 waived, u[1]
        # listed).
        (
            "-through [get_nets {u[1]/a_q}]",
            [_U1],
            # g's w reads g[*].on.w (#393; top.w before): the longer label
            # now takes the fourth listed slot from top.u[2].
            [f"{_LEAF}@top.g[*].on.w@top.u1@top.u7@top.u[0]"],
            [],
        ),
        # Out of range: no net, not the instance u7 (before: u7 waived).
        ("-through [get_nets {u[7]/a_q}]", [], [_LEAF], [_no_net("u[7]/a_q")]),
        # Unchanged: a plain instance path, read by name.
        (
            "-through [get_nets u1/a_q]",
            [f"{_LEAF}@top.u1"],
            [f"{_LEAF}@top.g[*].on.w@top.u@top.u7"],  # top.w before #393
            [],
        ),
        (
            "-through [get_nets g_2__on_w/a_q]",
            [f"{_LEAF}@top.g[2].on.w"],
            [f"{_LEAF}@top.g[0].on.w@top.u@top.u1@top.u7"],
            [],
        ),
    ],
    ids=["element", "out-of-range", "plain", "flattened"],
)
def test_named_instances(
    tmp_path: Path,
    fixtures_dir: Path,
    line: str,
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / "named.sv", f"set_false_path {line}\n"
    )
    assert _waived(payload) == waived
    assert _listed(payload) == listed
    assert warnings == said


def test_clock_element_no_warning(tmp_path: Path, fixtures_dir: Path) -> None:
    """A clock on one element's net names it (#387) and is not reported as
    matching no net, in either form; past the element cap it names no net
    and says so."""
    for i, obj in enumerate(("{u[1]/div}", "{u:1:div}")):
        _p, warnings, _e = _build(
            tmp_path / str(i), fixtures_dir / _ELEMENTS / "clock.sv", _clock_pair(obj)
        )
        assert warnings == []
    _p, warnings, _e = _build(
        tmp_path / "cap", fixtures_dir / _ELEMENTS / "clock.sv", _clock_pair("{ub[3]/div}")
    )
    assert warnings == ["SDC clock 'z' object 'ub[3]/div' (c.sdc:3) matches no net"]


# -- the parity fixtures -----------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "sdc", "waived", "listed", "said"),
    [
        (
            f"{_DIR}/named.sv",
            "named.sdc",
            [f"{_LEAF}@top.g[2].on.w@top.u[1]"],
            [f"{_LEAF}@top.g[0].on.w@top.u1@top.u7@top.u[0]"],
            [_no_net("u[7]/a_q", 5)],
        ),
        (
            f"{_ELEMENTS}/case.sv",
            "case.sdc",
            [],
            ["bleaf", "cleaf@top.u[0]@top.u[2]", "pleaf@top.p2"],
            ["SDC set_case_analysis target 'ub[3]/sel' (c.sdc:4) matches no net; it ties nothing"],
        ),
        (
            f"{_ELEMENTS}/clock.sv",
            "clock.sdc",
            ["dleaf@top.u[1]"],
            ["bdleaf", "dleaf@top.u[0]@top.u[2]"],
            ["SDC clock 'y' object 'ub[3]/div' (c.sdc:4) matches no net"],
        ),
        (
            f"{_ELEMENTS}/rdc.sv",
            "rdc.sdc",
            ["rleaf@top.u[1]"],
            ["rleaf@top.u[0]@top.u[2]"],
            [],
        ),
    ],
    ids=["named", "case", "clock", "rdc"],
)
def test_fixture_sdc(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    sdc: str,
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    """The ``sdc_net_paths/*.sdc`` parity fixtures (tests/test_summaries_sql.py)."""
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / design, "", (fixtures_dir / _DIR / sdc).read_text()
    )
    assert _waived(payload) == waived
    assert _listed(payload) == listed
    assert warnings == said
    if sdc == "rdc.sdc":
        (entry,) = payload["rdc_crossings"]
        assert entry.get("launcher_instances") == ["top.u[0]", "top.u[2]"]


# -- every element, with the elements split ----------------------------------------


@pytest.mark.parametrize(
    ("design", "split", "every", "waived"),
    [
        ("array.sv", "{u[1]/a_q}", "-through [get_nets {u[*]/a_q}]", [f"{_U0}@top.u[1]@top.u[2]"]),
        ("array.sv", "{u:1:a_q}", "-through [get_nets {u:*:a_q}]", [f"{_U0}@top.u[1]@top.u[2]"]),
        (
            "generate.sv",
            "g[2].on.u/a_q",
            "-through [get_nets g[*].on.u/a_q]",
            [f"{_G0}@top.g[2].on.u"],
        ),
        # The register form too (#350).
        (
            "array.sv",
            "{u[1]/a_q}",
            "-from [get_cells {u[*]/a_q_reg}]",
            [f"{_U0}@top.u[1]@top.u[2]"],
        ),
    ],
    ids=["array", "array-quartus", "loop", "register"],
)
def test_every_element_split(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    split: str,
    every: str,
    waived: list[str],
) -> None:
    """A ``[*]`` step names every element's copy when another object splits
    the array or loop (before: "matches no net", as two copies in one
    elaboration read as one object naming either)."""
    sdc = f"set_false_path -from [get_nets {split}] -to [get_clocks b]\nset_false_path {every}\n"
    payload, warnings, _e = _build(tmp_path, fixtures_dir / _ELEMENTS / design, sdc)
    assert _waived(payload) == waived
    assert _listed(payload) == []
    assert warnings == []
