"""A plain SDC path step into an instance array names no element (#427).

Pass 2 binds a plain path (``u/a_q``, ``u/q_reg/D``) by its leaf name and
``[get_cells u]`` by the instance name, and the analyses read the path by
the names of each copy's instance chain. With ``leaf u [1:0] (...)`` the
array's one INSTANCE node is named ``u``, so the object reached every
element, silently. A timing tool names the elements ``u[0]``, ``u[1]``
(Vivado) or ``u:0``, ``u:1`` (Quartus), so the same constraint there
matches nothing and the crossing is still timed.

Now a plain step (no index, no glob) names no element of an instance array,
as a plain step names no instance of a generate scope (#401): the crossing
stays listed and the warning and the ``unmatched_names`` entry
(``indexed``) suggest the indexed form. ``{u[*]/a_q}``, ``{u[1]/a_q}``,
Quartus ``u:*:a_q``, globs (``u*``) and the flattened element (``u_1_``)
read as before.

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
from hdl_kgraph.graph.clocks import (
    IndexedNames,
    add_indexed_names,
    indexed_form,
    unindexed_array_step,
)
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_plain_instance_array"

#: Every element waived (the one row standing for all of them).
_ALL = (["leaf"], [])
#: Nothing waived: the one row standing for every element stays listed.
_NONE = ([], ["leaf"])


def _build(
    root: Path, design: Path, sdc: str
) -> tuple[dict[str, Any], list[str], list[tuple[str, str, dict[str, Any]]]]:
    """The clock payload, SDC warnings and CONSTRAINS edges to nets and
    instances of *design* with ``clocks.sdc`` plus *sdc*, checked NetworkX
    == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(design, root / design.name)
    base = (design.parent / "clocks.sdc").read_text()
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


def _hint(form: str) -> str:
    return (
        "; it names an instance array or generate loop without an index, which names no element: "
        f"write {{{form}}} for every element"
    )


def _fp_warning(pattern: str, form: str) -> str:
    return (
        f"SDC set_false_path object '{pattern}' (c.sdc:3) matches no net; it waives nothing"
        + _hint(form)
    )


# -- a plain step into the array: no element -----------------------------------------


@pytest.mark.parametrize(
    ("line", "pattern", "form"),
    [
        ("-through [get_nets u/a_q]", "u/a_q", "u[*]/a_q"),
        ("-through [get_pins u/a_q]", "u/a_q", "u[*]/a_q"),
        ("-to [get_cells u/q_reg]", "u/q_reg", "u[*]/q_reg"),
        ("-to [get_pins u/q_reg/D]", "u/q_reg/D", "u[*]/q_reg/D"),
        ("-from [get_cells u/a_q_reg]", "u/a_q_reg", "u[*]/a_q_reg"),
        ("-from [get_pins u/a_q_reg/Q]", "u/a_q_reg/Q", "u[*]/a_q_reg/Q"),
        ("-to [get_cells u]", "u", "u[*]"),
        ("-from [get_cells u]", "u", "u[*]"),
        # Quartus's form keeps its own separator.
        ("-through [get_nets {u:a_q}]", "u:a_q", "u:*:a_q"),
        ("-to [get_pins {u:q_reg:D}]", "u:q_reg:D", "u:*:q_reg:D"),
    ],
)
def test_plain_step_names_no_element(
    tmp_path: Path, fixtures_dir: Path, line: str, pattern: str, form: str
) -> None:
    payload, warnings, edges = _build(
        tmp_path, fixtures_dir / _DIR / "array.sv", f"set_false_path {line}\n"
    )
    assert (_waived(payload), _listed(payload)) == _NONE
    assert warnings == [_fp_warning(pattern, form)]
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": pattern, "file": "c.sdc", "line": 3, "indexed": form}
    ]
    if line.endswith("[get_cells u]"):
        assert edges == []  # pass 2 binds no array by its plain name


@pytest.mark.parametrize(
    ("line", "waived", "listed"),
    [
        # Unchanged: the indexed forms (#388), Quartus (#373), globs and the
        # flattened element (#351).
        ("-through [get_nets {u[*]/a_q}]", *_ALL),
        ("-through [get_nets {u:*:a_q}]", *_ALL),
        ("-through [get_nets u*/a_q]", *_ALL),
        ("-to [get_cells {u[*]/q_reg}]", *_ALL),
        ("-to [get_pins {u[*]/q_reg/D}]", *_ALL),
        ("-to [get_cells {u[*]}]", *_ALL),
        ("-to [get_cells u*]", *_ALL),
        ("-through [get_nets {u[1]/a_q}]", ["leaf@top.u[1]"], ["leaf@top.u[0]"]),
        ("-to [get_cells {u[1]}]", ["leaf@top.u[1]"], ["leaf@top.u[0]"]),
        ("-to [get_cells u_1_]", ["leaf@top.u[1]"], ["leaf@top.u[0]"]),
    ],
)
def test_indexed_and_glob_forms(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str], listed: list[str]
) -> None:
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / "array.sv", f"set_false_path {line}\n"
    )
    assert (_waived(payload), _listed(payload)) == (waived, listed)
    assert warnings == []
    assert "unmatched_names" not in payload


def test_flattened_plain_step(tmp_path: Path, fixtures_dir: Path) -> None:
    """A flattened name whose reading is the plain path (``u_q_reg`` ->
    ``u/q_reg``) names no element either; it is no step, so no hint."""
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / "array.sv", "set_false_path -to [get_cells u_q_reg]\n"
    )
    assert (_waived(payload), _listed(payload)) == _NONE
    assert warnings == [
        "SDC set_false_path object 'u_q_reg' (c.sdc:3) matches no net; it waives nothing"
    ]
    assert "indexed" not in payload["unmatched_names"][0]


# -- other designs -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "option", "query", "pattern", "form"),
    [
        ("array2d.sv", "through", "nets", "u/a_q", "u[*][*]/a_q"),
        ("array2d.sv", "to", "cells", "u", "u[*][*]"),
        ("loop.sv", "through", "nets", "g[*].u/a_q", "g[*].u[*]/a_q"),
        ("loop.sv", "to", "cells", "g[0].u", "g[0].u[*]"),
        ("loop.sv", "to", "pins", "g[*]/u/q_reg/D", "g[*]/u[*]/q_reg/D"),
        ("loop.sv", "through", "nets", "g.u/a_q", "g[*].u[*]/a_q"),
        ("nested.sv", "through", "nets", "m/v/a_q", "m[*]/v/a_q"),
        ("nested.sv", "to", "cells", "m/v", "m[*]/v"),
        ("nested.sv", "to", "pins", "m/v/q_reg/D", "m[*]/v/q_reg/D"),
    ],
)
def test_other_designs_plain(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    option: str,
    query: str,
    pattern: str,
    form: str,
) -> None:
    """A 2-D array (one ``[*]`` per dimension), an array in each iteration
    of a generate loop, and an array above a plain instance."""
    sdc = f"set_false_path -{option} [get_{query} {{{pattern}}}]\n"
    payload, warnings, _e = _build(tmp_path, fixtures_dir / _DIR / design, sdc)
    assert (_waived(payload), _listed(payload)) == _NONE
    assert warnings == [_fp_warning(pattern, form)]


@pytest.mark.parametrize(
    ("design", "line", "waived", "listed"),
    [
        ("array2d.sv", "-through [get_nets {u[*][*]/a_q}]", *_ALL),
        (
            "array2d.sv",
            "-through [get_nets {u[1][0]/a_q}]",
            ["leaf@top.u[1][0]"],
            ["leaf@top.u[0][0]@top.u[0][1]@top.u[1][1]"],
        ),
        ("loop.sv", "-through [get_nets {g[*].u[*]/a_q}]", *_ALL),
        ("loop.sv", "-to [get_pins {g[*]/u[*]/q_reg/D}]", *_ALL),
        (
            "loop.sv",
            "-to [get_cells {g[0].u[1]}]",
            ["leaf@top.g[0].u[1]"],
            ["leaf@top.g[0].u[0]@top.g[1].u[0]@top.g[1].u[1]"],
        ),
        ("nested.sv", "-through [get_nets {m[*]/v/a_q}]", *_ALL),
        ("nested.sv", "-through [get_nets m*/v/a_q]", *_ALL),
        ("nested.sv", "-to [get_cells {m[*]/v}]", *_ALL),
    ],
)
def test_other_designs_indexed(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    line: str,
    waived: list[str],
    listed: list[str],
) -> None:
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / design, f"set_false_path {line}\n"
    )
    assert (_waived(payload), _listed(payload)) == (waived, listed)
    assert warnings == []


# -- a plain step into a generate loop: no iteration (#427) ---------------------------


@pytest.mark.parametrize(
    ("line", "pattern", "form"),
    [
        ("-through [get_nets g/u/a_q]", "g/u/a_q", "g[*]/u/a_q"),
        ("-through [get_nets g.u/a_q]", "g.u/a_q", "g[*].u/a_q"),
        ("-through [get_pins g.u/a_q]", "g.u/a_q", "g[*].u/a_q"),
        ("-to [get_cells g.u/q_reg]", "g.u/q_reg", "g[*].u/q_reg"),
        ("-to [get_pins g/u/q_reg/D]", "g/u/q_reg/D", "g[*]/u/q_reg/D"),
        ("-to [get_cells g/u]", "g/u", "g[*]/u"),
        ("-to [get_cells g.u]", "g.u", "g[*].u"),
        ("-through [get_nets {g:u:a_q}]", "g:u:a_q", "g:*:u:a_q"),
    ],
)
def test_plain_loop_step_names_no_iteration(
    tmp_path: Path, fixtures_dir: Path, line: str, pattern: str, form: str
) -> None:
    """A loop step with no index names no iteration, as an array step names
    no element (every iteration before)."""
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / "gloop.sv", f"set_false_path {line}\n"
    )
    assert (_waived(payload), _listed(payload)) == _NONE
    assert warnings == [_fp_warning(pattern, form)]
    assert payload["unmatched_names"][0]["indexed"] == form


@pytest.mark.parametrize(
    ("line", "waived", "listed"),
    [
        # Unchanged: an index, every iteration's or one, globs, flattened.
        ("-through [get_nets {g[*].u/a_q}]", *_ALL),
        ("-through [get_nets {g[*]/u/a_q}]", *_ALL),
        ("-through [get_nets {g:*:u:a_q}]", *_ALL),
        ("-through [get_nets g*/u/a_q]", *_ALL),
        ("-to [get_cells {g[*].u}]", *_ALL),
        ("-through [get_nets {g[0].u/a_q}]", ["leaf@top.g[0].u"], ["leaf@top.g[1].u"]),
        ("-to [get_cells g_0__u]", ["leaf@top.g[0].u"], ["leaf@top.g[1].u"]),
    ],
)
def test_indexed_loop_forms(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str], listed: list[str]
) -> None:
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / "gloop.sv", f"set_false_path {line}\n"
    )
    assert (_waived(payload), _listed(payload)) == (waived, listed)
    assert warnings == []


def test_flattened_plain_loop(tmp_path: Path, fixtures_dir: Path) -> None:
    """A flattened name that reads as the plain loop path (``g_u`` ->
    ``g/u``) names no iteration either; it is no step, so no hint."""
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / "gloop.sv", "set_false_path -to [get_cells g_u]\n"
    )
    assert (_waived(payload), _listed(payload)) == _NONE
    assert warnings == [
        "SDC set_false_path object 'g_u' (c.sdc:3) matches no net; it waives nothing"
    ]


# -- case analysis, clocks and RDC ----------------------------------------------------------


def test_case_analysis(tmp_path: Path, fixtures_dir: Path) -> None:
    """``u/sel`` ties no element's sel (it tied both, hiding both
    crossings); ``{u[*]/sel}`` ties both."""
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / "case.sv", "set_case_analysis 0 [get_nets u/sel]\n"
    )
    assert _listed(payload) == ["cleaf"]
    assert warnings == [
        "SDC set_case_analysis target 'u/sel' (c.sdc:3) matches no net; it ties nothing"
        + _hint("u[*]/sel")
    ]
    assert payload["unmatched_names"][0]["indexed"] == "u[*]/sel"
    payload, warnings, _e = _build(
        tmp_path / "star",
        fixtures_dir / _DIR / "case.sv",
        "set_case_analysis 0 [get_nets {u[*]/sel}]\n",
    )
    assert _listed(payload) == []
    assert warnings == []


@pytest.mark.parametrize(("obj", "named"), [("u/div", False), ("{u[*]/div}", True)])
def test_clock(tmp_path: Path, fixtures_dir: Path, obj: str, named: bool) -> None:
    """A clock on ``u/div`` names no element's div, so the false path from
    it waives nothing; on ``{u[*]/div}`` it names both."""
    sdc = (
        f"create_clock -name z -period 3 [get_nets {obj}]\n"
        "set_false_path -from [get_clocks z] -to [get_clocks b]\n"
    )
    payload, warnings, _e = _build(tmp_path, fixtures_dir / _DIR / "clock.sv", sdc)
    if named:
        assert (_waived(payload), _listed(payload)) == (["dleaf"], [])
        assert warnings == []
    else:
        assert (_waived(payload), _listed(payload)) == ([], ["dleaf"])
        assert warnings == [
            "SDC clock 'z' object 'u/div' (c.sdc:3) matches no net" + _hint("u[*]/div")
        ]


@pytest.mark.parametrize(("obj", "listed"), [("u/r_q", 1), ("{u[*]/r_q}", 0)])
def test_rdc(tmp_path: Path, fixtures_dir: Path, obj: str, listed: int) -> None:
    """The RDC view reads the objects the same way."""
    payload, warnings, _e = _build(
        tmp_path, fixtures_dir / _DIR / "rdc.sv", f"set_false_path -through [get_nets {obj}]\n"
    )
    assert len(payload.get("rdc_crossings", [])) == listed
    assert warnings == ([_fp_warning("u/r_q", "u[*]/r_q")] if listed else [])


# -- the helpers ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("step", "arrayed", "out"),
    [
        ("u", True, True),
        ("u", False, False),
        ("u*", True, False),
        ("u_?", True, False),
        ("u[1]", True, False),
        ("u[*]", True, False),
        ("u(0)", True, False),
    ],
)
def test_unindexed_array_step(step: str, arrayed: bool, out: bool) -> None:
    assert unindexed_array_step(step, arrayed) is out


@pytest.mark.parametrize(
    ("pattern", "out"),
    [
        ("u/a_q", "u[*]/a_q"),
        ("u", "u[*]"),
        ("w/a_q", ""),
        ("u[1]/a_q", ""),
        ("u*/a_q", ""),
        ("u:a_q", "u:*:a_q"),
        ("u:1:a_q", ""),
        ("u:*:a_q", ""),
        ("x:u", "x:u:*"),
        ("g[0].u/a_q", "g[0].u[*]/a_q"),
        ("m/v/a_q", "m[*]/v/a_q"),
        ("t/q_reg/D", "t[*][*]/q_reg/D"),
        ("u|a_q", "u[*]|a_q"),
        ("g/u/a_q", "g[*]/u[*]/a_q"),
        ("g.u[1]/a_q", "g[*].u[1]/a_q"),
        ("g:u:a_q", "g:*:u:*:a_q"),
        ("g/x/a_q", ""),  # x does not follow the loop g
        ("g", ""),
        ("GEN.X/n", "GEN[*].X/n"),  # a VHDL loop label (lowercase), any case
        ("o/u_sn", ""),  # skips the inner loop i
        ("o/i/u_sn", "o[*]/i[*]/u_sn"),
        ("m/o/i/u_sn", "m[*]/o[*]/i[*]/u_sn"),  # under an instance m
        ("w/o/i/u_sn", ""),  # w names no instance
    ],
)
def test_indexed_form(pattern: str, out: str) -> None:
    names = IndexedNames(arrays={"u": 1, "m": 1, "t": 2})
    for inst, attrs, vhdl in [
        ("u", {"array": "[1:0]", "generate": ["g[]"]}, False),
        ("x", {"generate": ["gen[]"]}, True),
        ("u_sn", {"generate": ["o[]", "i[]"]}, False),
        ("m", {}, False),
    ]:
        add_indexed_names(names, inst, attrs, vhdl)
    assert indexed_form(pattern, names) == out


def test_add_indexed_names() -> None:
    """Instance arrays (dimensions), every instance's name, and the scope
    chain of an instance in a generate loop (an unnamed loop by its §27.6
    name, VHDL in lower case); an instance in no loop has none."""
    out = IndexedNames()
    add_indexed_names(out, "u", {"array": "[1:0][3:0]", "generate": ["g[]", "on"]})
    add_indexed_names(out, "v", {"generate": ["[]"], "implicit_blocks": ["genblk2"]})
    add_indexed_names(out, "W", {"generate": ["Gen_Blk[]", "b[]"]}, vhdl=True)
    add_indexed_names(out, "u", {"array": "[1:0]", "generate": ["on"]})
    add_indexed_names(out, "z", {"generate": ["[]"]})  # no §27.6 name recorded
    assert out.arrays == {"u": 1}
    assert out.instances == {"u", "v", "W", "z"}
    assert out.chains == {
        (("g", "on", "u"), (True, False, False), False),
        (("genblk2", "v"), (True, False), False),
        (("gen_blk", "b", "w"), (True, True, False), True),
    }
