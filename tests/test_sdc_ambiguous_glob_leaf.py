"""An ambiguous SDC path names nothing, whatever its leaf is (#477).

With an instance ``u`` under both ``x`` and ``y``, ``u/a_q`` and ``u/a_*`` do
not say which ``u`` is meant, so they match no net. An object pass 2 bound
through an instance chain (Quartus ``:``, a flattened name) named both copies
in two cases, with no warning: a glob in the net, register or pin counted as
one in the path (``{u:a_*}``, ``{x:u:*_reg}``, ``{u_a_*_reg}``), and with
``u`` in two modules (``m1``, ``m2``) each of the object's edges was read
alone, so even ``{u:a_q}`` waived both.

Pass 2, which knows where the path ends, now marks such a glob on the edge
(``leaf_glob``), and the analyses compare all the chains of an object. A glob
or ``[*]`` step (``{*:u:a_q}``) still names every copy.

``u`` is not at the top level, so ``u/a_q`` names nothing for that reason, too, and
the warning says so (#647). The flattened ``{u_a_*}``, whose only step is a glob, is
looked up at every level.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_ambiguous_glob_leaf"
_X, _Y = "x", "y"


def _built(
    root: Path, fixtures_dir: Path, design: str, line: str, tops: tuple[str, ...] = ()
) -> tuple[dict[str, Any], list[str], Any]:
    """The clock payload, SDC warnings and graph of *design* with the clocks
    ``a`` / ``b`` / ``c`` / ``e`` and *line* as line 5 of ``c.sdc``."""
    (root / design).write_text((fixtures_dir / _DIR / design).read_text())
    (root / "c.sdc").write_text((fixtures_dir / _DIR / "clocks.sdc").read_text() + line + "\n")
    report = run_build(root, options=BuildOptions(top=list(tops)))
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    assert summary.clock_summary(graph, tops) == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn, tops) == payload
    return payload, [w for w in report.warnings if "SDC " in w], graph


def _copies(entries: list[dict[str, Any]]) -> set[str]:
    """Which copy of the crossing *entries* hold: ``x``'s (``h1``'s) or
    ``y``'s (``h2``'s). An entry of two modules' copies has no instance label
    of its own, but a clock pair per module."""
    labels = [
        label
        for entry in entries
        for label in (
            [i for i in entry["instances"] if i.startswith("top.")] or entry["clock_pairs"]
        )
    ]
    return {_X if label.startswith(("top.x.", "top.h1.", "m1.")) else _Y for label in labels}


def _marks(graph: Any) -> set[object]:
    """The ``leaf_glob`` of each edge of line 5."""
    return {
        data["attrs"].get("leaf_glob")
        for _src, _dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CONSTRAINS and data["attrs"]["line_span"][0] == 5
    }


def _name(line: str) -> str:
    return line.split("[get_")[1].split(" ", 1)[1].removesuffix("]").strip("{}")


def _too_low(paths: str) -> str:
    """What a warning says of a path that starts below the top level (#647)."""
    return (
        "; a path starts at the top level, and this one fits only further down: write the full "
        f"path ({paths}), or set [build].top to the unit the file is for"
    )


# -- an ambiguous path names nothing -------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "obj"),
    [
        # A glob leaf: nets, pins, folded names, registers.
        ("base.sv", "-through [get_nets {u:a_*}]"),
        ("base.sv", "-through [get_pins {u:a_*}]"),
        ("base.sv", "-through [get_nets {u:a_?}]"),
        ("base.sv", "-through [get_nets {u:a_[qr]}]"),
        ("base.sv", "-from [get_cells {u_a_*_reg}]"),
        ("base.sv", "-to [get_cells {u_*_reg}]"),
        ("base.sv", "-from [get_pins {u_a_*_reg/Q}]"),
        ("base.sv", "-through [get_nets {u_a_*}]"),
        ("hub.sv", "-from [get_cells {x:u:*_reg}]"),
        ("hub.sv", "-to [get_cells {x:u:*_reg}]"),
        ("hub.sv", "-from [get_cells {x:u:a_*_reg}]"),
        ("hub.sv", "-from [get_cells {x:u/*_reg}]"),
        ("hub.sv", "-from [get_pins {x:u:*_reg:Q}]"),
        ("hub.sv", "-through [get_nets {x:u:a_*}]"),
        ("hub.sv", "-through [get_nets {x_u/a_*}]"),
        ("hub.sv", "-from [get_cells {x_u_a_*_reg}]"),
        # Two modules, each with a u: an exact leaf too.
        ("parents.sv", "-through [get_nets {u:a_q}]"),
        ("parents.sv", "-through [get_nets {u:a_*}]"),
        ("parents.sv", "-from [get_cells u_a_q_reg]"),
        ("parents.sv", "-from [get_cells {u:a_q_reg}]"),
        ("parents.sv", "-from [get_cells {u:*_reg}]"),
        ("parents.sv", "-to [get_pins {u:*_reg:D}]"),
        ("parents.sv", "-through [get_nets u_a_q]"),
        ("parents.sv", "-through [get_nets {u_a_*}]"),
        ("parents.vhd", "-through [get_nets {U:A_*}]"),
        ("parents.vhd", "-from [get_cells U_A_Q_REG]"),
        # An element of an array under each of them.
        ("arrays.sv", "-through [get_nets {u[0]/a_q}]"),
        ("arrays.sv", "-through [get_nets {u[0]/a_*}]"),
        ("arrays.sv", "-through [get_nets {u:0:a_*}]"),
        ("arrays.sv", "-from [get_cells {u[0]/*_reg}]"),
        ("arrays.sv", "-from [get_cells {u_0__a_*_reg}]"),
        # The pin of a black-box cell.
        ("cells.sv", "-from [get_pins {u:u_bb:*}]"),
        ("cells.sv", "-from [get_pins {u:u_b*:A}]"),
        ("cells.sv", "-from [get_pins {u_u_bb/*}]"),
        ("cells.sv", "-from [get_pins {u_u_b*/A}]"),
        ("parents_cells.sv", "-from [get_pins {u:u_bb:A}]"),
        ("parents_cells.sv", "-from [get_pins {u:u_b*:A}]"),
        ("parents_cells.sv", "-from [get_pins u_u_bb/A]"),
        # Same (correct) before #477.
        ("base.sv", "-through [get_nets u/a_q]"),
        ("base.sv", "-through [get_nets {u/a_*}]"),
        ("base.sv", "-through [get_nets {u:a_q}]"),
        ("base.sv", "-through [get_nets u_a_q]"),
        ("base.sv", "-from [get_cells {u/*_reg}]"),
        ("base.sv", "-from [get_cells {u:a_q_reg}]"),
        ("base.sv", "-from [get_cells {u:*_reg}]"),
        ("base.sv", "-from [get_cells {u:a_*_reg}]"),
        ("hub.sv", "-from [get_cells {x:u:a_q_reg}]"),
        ("hub.sv", "-from [get_cells {x/u/*_reg}]"),
        ("parents.sv", "-through [get_nets u/a_q]"),
        ("cells.sv", "-from [get_pins {u/u_b*/*}]"),
    ],
)
def test_ambiguous_path_names_nothing(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str
) -> None:
    payload, warnings, _graph = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    name = _name(obj)
    assert payload.get("cdc_suppressed", []) == []
    assert _copies(payload["cdc_suspects"]) == {_X, _Y}
    (warning,) = warnings
    text = f"SDC set_false_path object {name!r} (c.sdc:5) matches no net; it waives nothing"
    glob = "*" in re.split("[/:]", name)[0]
    low = ", ".join(f"{{{p}}}" for p in payload["unmatched_names"][0].get("below", ()))
    assert warning.replace("{", "").replace("}", "") == (
        text + ("" if glob else _too_low(low))
    ).replace("{", "").replace("}", "")
    assert bool(low) is not glob
    assert [row["name"] for row in payload["unmatched_names"]] == [name]


@pytest.mark.parametrize(
    ("design", "obj", "copies"),
    [
        ("base.sv", "[get_nets {u:a_*}]", "{x:u:a_*}, {y:u:a_*}"),
        ("base.sv", "[get_nets {u_a_*}]", "x/u/a_q, y/u/a_q"),
        ("base.sv", "[get_pins {u_a_*_reg/Q}]", "x/u/a_q_reg/Q, y/u/a_q_reg/Q"),
        ("hub.sv", "[get_pins {x:u:a_*_reg:Q}]", "{h1:x:u:a_*_reg:Q}, {h2:x:u:a_*_reg:Q}"),
        ("parents.sv", "[get_nets {u:a_q}]", "{x:u:a_q}, {y:u:a_q}"),
        ("parents.sv", "[get_pins u_a_q_reg/Q]", "x/u_a_q_reg/Q, y/u_a_q_reg/Q"),
        ("parents_cells.sv", "[get_pins {u:u_bb:A}]", "{x:u:u_bb:A}, {y:u:u_bb:A}"),
    ],
)
@pytest.mark.parametrize(
    "command",
    ["create_clock -name z -period 3", "create_generated_clock -name z -source [get_ports ca]"],
)
def test_clock_on_an_ambiguous_path(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, copies: str, command: str
) -> None:
    payload, warnings, _graph = _built(tmp_path, fixtures_dir, design, f"{command} {obj}")
    why = _too_low(copies)
    if "u_a_*" in obj:  # #532
        why = f"; it fits 2 copies ({copies}) and names none of them: a longer path names one, "
        why += "a glob in the path all of them"
    assert warnings == [f"SDC clock 'z' object {_name(obj)!r} (c.sdc:5) matches no net{why}"]
    assert [row["name"] for row in payload["unmatched_names"]] == [_name(obj)]


# -- a path that says which one, or every one ----------------------------------------------


@pytest.mark.parametrize(
    ("design", "obj", "waived"),
    [
        ("base.sv", "-through [get_nets {x:u:a_*}]", {_X}),
        ("base.sv", "-from [get_cells {x:u:*_reg}]", {_X}),
        ("base.sv", "-from [get_cells {y_u_a_*_reg}]", {_Y}),
        ("parents.sv", "-through [get_nets {x:u:a_*}]", {_X}),
        ("parents.sv", "-from [get_cells {x:u:*_reg}]", {_X}),
        ("parents.sv", "-through [get_nets {y_u_a_*}]", {_Y}),
        ("parents.vhd", "-through [get_nets {X:U:A_*}]", {_X}),
        ("hub.sv", "-from [get_cells {h1:x:u:*_reg}]", {_X}),
        ("hub.sv", "-from [get_cells {h2_x_u_a_*_reg}]", {_Y}),
        ("cells.sv", "-from [get_pins {x:u:u_b*:*}]", {_X}),
        ("cells.sv", "-from [get_pins {y_u_u_b*/A}]", {_Y}),
        # A glob step names every copy.
        ("base.sv", "-through [get_nets {*:u:a_q}]", {_X, _Y}),
        ("base.sv", "-through [get_nets {*:u:a_*}]", {_X, _Y}),
        ("base.sv", "-through [get_nets {*/u/a_q}]", {_X, _Y}),
        ("base.sv", "-through [get_nets {u*:a_q}]", {_X, _Y}),
        ("base.sv", "-through [get_nets {[uv]:a_q}]", {_X, _Y}),
        ("base.sv", "-from [get_cells {*_u_a_q_reg}]", {_X, _Y}),
        ("base.sv", "-from [get_cells {[xy]_u_a_*_reg}]", {_X, _Y}),
        ("base.sv", "-through [get_nets {*_u_a_*}]", {_X, _Y}),
        ("hub.sv", "-from [get_cells {*:x:u:*_reg}]", {_X, _Y}),
        ("parents.sv", "-through [get_nets {*:u:a_q}]", {_X, _Y}),
        ("parents.sv", "-through [get_nets {*/u/a_q}]", {_X, _Y}),
        ("parents.sv", "-through [get_nets {u*:a_q}]", {_X, _Y}),
        ("parents.sv", "-through [get_nets {[uv]:a_*}]", {_X, _Y}),
        ("parents.sv", "-from [get_cells {[xy]_u_a_*_reg}]", {_X, _Y}),
        ("cells.sv", "-from [get_pins {*:u:u_bb:A}]", {_X, _Y}),
        ("cells.sv", "-from [get_pins {*/u/u_b*/*}]", {_X, _Y}),
        ("parents_cells.sv", "-from [get_pins {*:u:u_b*:A}]", {_X, _Y}),
    ],
)
def test_path_that_names_copies(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, waived: set[str]
) -> None:
    payload, warnings, _graph = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    assert _copies(payload["cdc_suppressed"]) == waived
    assert _copies(payload["cdc_suspects"]) == {_X, _Y} - waived
    assert warnings == []


@pytest.mark.parametrize(
    ("obj", "waived", "listed"),
    [
        ("{*/u[*]/a_q}", ["leaf"], []),
        ("{*/u[*]/a_*}", ["leaf"], []),
        ("{*:u:*:a_q}", ["leaf"], []),
        ("{*:u:*:a_*}", ["leaf"], []),
        ("{x:u:*:a_*}", ["m1.u"], ["m2.u"]),
        ("{x/u[0]/a_*}", ["m1.u[0]"], ["m1.u[1]", "m2.u"]),
    ],
)
def test_array_elements(
    tmp_path: Path, fixtures_dir: Path, obj: str, waived: list[str], listed: list[str]
) -> None:
    """``[*]`` / ``:*`` names every element, here under every parent (#387, #388);
    one element under one parent is one copy."""
    line = f"set_false_path -through [get_nets {obj}]"
    payload, warnings, _graph = _built(tmp_path, fixtures_dir, "arrays.sv", line)
    assert [i for e in payload["cdc_suppressed"] for i in e["instances"]] == waived
    assert sorted({i for e in payload["cdc_suspects"] for i in e["instances"]}) == listed
    assert warnings == []


@pytest.mark.parametrize("obj", ["{u:a_q}", "{u:a_*}", "u/a_q", "{u_a_*}"])
def test_one_copy_per_top_is_not_ambiguous(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    """Two top-level modules, each with one ``u``: no design holds both."""
    line = f"set_false_path -through [get_nets {obj}]"
    payload, warnings, _graph = _built(tmp_path, fixtures_dir, "tops.sv", line, ("m1", "m2"))
    assert payload["cdc_suspects"] == [] and payload["cdc_suppressed"]
    assert warnings == []


@pytest.mark.parametrize(
    ("obj", "named"),
    [
        ("-through [get_nets {g:u:a_q}]", "top.g.u"),
        ("-through [get_nets {g.u/a_*}]", "top.g.u"),
        ("-from [get_cells {g_u_a_*_reg}]", "top.g.u"),
        ("-through [get_nets {w:a_q}]", "top.w"),
        ("-through [get_nets {w:a_*}]", "top.w"),
        ("-through [get_nets w_a_q]", "top.w"),
    ],
)
def test_alternatives_are_one_instance(
    tmp_path: Path, fixtures_dir: Path, obj: str, named: str
) -> None:
    """The arms of an ``if``-generate or an `` `ifdef `` hold one instance
    path in two versions, and no design holds both."""
    payload, warnings, _graph = _built(
        tmp_path, fixtures_dir, "alternatives.sv", f"set_false_path {obj}"
    )
    copies = [i.split("@")[0] for e in payload["cdc_suppressed"] for i in e["instances"]]
    assert copies == [named, named]
    assert payload["cdc_suspects"]  # the other instance's
    assert warnings == []


@pytest.mark.parametrize("obj", ["u/a_q", "{u/a_*}", "{u:a_q}", "{u:a_*}"])
@pytest.mark.parametrize("design", ["base.sv", "parents.sv"])
def test_case_analysis_ties_no_lower_copy(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str
) -> None:
    """A tie on a path that starts further down ties nothing, in each form (#647),
    and one that a glob starts every copy (#296)."""
    line = f"set_case_analysis 0 [get_nets {obj}]"
    payload, warnings, _graph = _built(tmp_path, fixtures_dir, design, line)
    assert "static_nets" not in payload and _copies(payload["cdc_suspects"]) == {_X, _Y}
    ((row,), (warning,)) = payload["unmatched_names"], warnings
    assert warning.endswith(
        "it ties nothing"
        + _too_low(", ".join(p if "/u/a_q" in p else f"{{{p}}}" for p in row["below"]))
    )
    sep = ":" if ":" in obj else "/"
    (tmp_path / "every").mkdir()
    line = f"set_case_analysis 0 [get_nets {{*{sep}{obj.strip('{}')}}}]"
    payload, warnings, _graph = _built(tmp_path / "every", fixtures_dir, design, line)
    assert len(payload["static_nets"]) == 2
    assert warnings == []


# -- the edge ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("obj", "mark"),
    [
        ("nets {u:a_*}", {True}),
        ("nets {x_u/a_*}", {True}),
        ("nets {u_a_*}", {True}),
        ("cells {u_a_*_reg}", {True}),
        ("cells {x:u:*_reg}", {True}),
        ("pins {x:u:*_reg:Q}", {True}),
        # No glob, or one in the path: nothing to mark.
        ("nets {u:a_q}", {None}),
        ("nets {*:u:a_*}", {None}),
        ("nets {*_u_a_*}", {None}),
        ("nets {u/a_*}", {None}),  # read by name
        ("cells {*:u:*_reg}", {None}),
        ("cells {[xy]_u_a_*_reg}", {None}),
    ],
)
def test_edge_marks_a_glob_leaf(
    tmp_path: Path, fixtures_dir: Path, obj: str, mark: set[object]
) -> None:
    option = "-through" if obj.startswith("nets") else "-from"
    line = f"set_false_path {option} [get_{obj}]"
    _payload, _warnings, graph = _built(tmp_path, fixtures_dir, "base.sv", line)
    assert _marks(graph) == mark


@pytest.mark.parametrize(
    ("obj", "waives"),
    [("{u:a_q}", False), ("{u:a_*}", False), ("u/a_q", False), ("{*/u/a_q}", True)],
)
def test_two_modules_on_the_same_clocks(
    tmp_path: Path, fixtures_dir: Path, obj: str, waives: bool
) -> None:
    """The two ``u`` share one crossing, which only a path that names both waives:
    not ``u/a_q``, which starts below the top level (#647)."""
    design = (fixtures_dir / _DIR / "parents.sv").read_text()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / _DIR).mkdir()
    for name, text in (
        ("same.sv", design.replace(".ca(cc), .cb(cd)", ".ca(ca), .cb(cb)")),
        ("clocks.sdc", (fixtures_dir / _DIR / "clocks.sdc").read_text()),
    ):
        (tmp_path / "src" / _DIR / name).write_text(text)
    (tmp_path / "build").mkdir()
    line = f"set_false_path -through [get_nets {obj}]"
    payload, warnings, _graph = _built(tmp_path / "build", tmp_path / "src", "same.sv", line)
    assert bool(payload.get("cdc_suppressed")) is waives
    assert bool(payload["cdc_suspects"]) is not waives
    assert bool(warnings) is not waives
