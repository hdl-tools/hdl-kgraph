"""The ``create_clock`` CLOCKED_BY promotion (#223) of a clock object bound
through an instance chain (#402).

``dleaf.always -CLOCKED_BY-> dleaf.div`` is a two-edge heuristic (0.4,
``ambiguous_sensitivity``). A ``create_clock`` on ``div`` promotes it to the
SDC evidence (1.0, ``sdc_create_clock``) only when every copy of ``dleaf``
in the elaboration is constrained by it. The promotion read every clock
object by its names and dropped the chain pass 2 bound it through (its
``via``): ``{u[1]/div}`` and ``{u:1:div}`` on a two-element array, and
``g.u/div`` beside an array ``u`` or an instance ``v``, promoted the edge
with other copies unconstrained, and ``g.u/div`` plus ``v/div`` (every
copy) did not promote it. It now reads such an object by its chain, as the
clock view does (#387, #394).

The rows check the edge, the ``div`` domain's ``min_confidence`` and the
SDC-backed pairs of both builders; NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.clocks import graph_sdc_backed_clocks, graph_sdc_inactive, sdc_active
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, sdc_backed_clocks_sql

_DIR = "sdc_clock_promotion"

_HEURISTIC = (0.4, "ambiguous_sensitivity")
_SDC = (1.0, "sdc_create_clock")


def _clock(name: str, obj: str) -> str:
    return f"create_clock -name {name} -period 3 [get_nets {obj}]\n"


def _build(root: Path, design: Path, sdc: str) -> tuple[tuple[float, str], float, bool]:
    """The ``div`` CLOCKED_BY edge's ``(confidence, evidence)``, the ``div``
    domain's ``min_confidence``, and whether the SDC backs that edge, for
    *design* with ``clocks.sdc`` plus *sdc*; checked NetworkX == stored ==
    SQL, for the payload and for the SDC-backed pairs."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(design, root / design.name)
    (root / "c.sdc").write_text((design.parent / "clocks.sdc").read_text() + sdc)
    run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
        sql_backed = sdc_backed_clocks_sql(conn)
    graph_backed = graph_sdc_backed_clocks(sdc_active(graph, graph_sdc_inactive(graph)))
    assert graph_backed == sql_backed
    edges = [
        (src, dst, d)
        for src, dst, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CLOCKED_BY and dst.endswith(".div")
    ]
    assert len(edges) == 1
    src, dst, data = edges[0]
    edge = (float(data["confidence"]), str(data["attrs"].get("evidence")))
    domains = [d for d in payload["domains"] if d.get("qualified_name") == "dleaf.div"]
    assert len(domains) == 1
    return edge, float(domains[0]["min_confidence"]), (src, dst) in graph_backed


def _check(tmp_path: Path, fixtures_dir: Path, design: str, sdc: str, promoted: bool) -> None:
    edge, low, backed = _build(tmp_path, fixtures_dir / _DIR / design, sdc)
    assert edge == (_SDC if promoted else _HEURISTIC)
    assert low == (1.0 if promoted else 0.4)
    assert backed is promoted


# -- the issue's bold rows (and C's {u[*]/div}): one copy constrained, not promoted


@pytest.mark.parametrize(
    ("design", "sdc"),
    [
        ("array.sv", _clock("c", "{u[1]/div}")),
        ("array.sv", _clock("c", "{u:1:div}")),
        ("beside_array.sv", _clock("c", "g.u/div")),
        ("beside_array.sv", _clock("c", "{u[*]/div}")),
        ("beside_inst.sv", _clock("c", "g.u/div")),
    ],
    ids=[
        "element",
        "quartus-element",
        "scope-beside-array",
        "array-beside-scope",
        "scope-beside-v",
    ],
)
def test_bound_object_on_some_copies_is_not_promoted(
    tmp_path: Path, fixtures_dir: Path, design: str, sdc: str
) -> None:
    """A clock object bound through an instance chain that names some copies
    of ``dleaf`` (an element of ``u``, the generate copy ``g.u``, or the
    array beside ``g.u``) leaves the heuristic confidence. The two-element
    array has constant bounds, so its elements are split (#349): the
    module-level edge has a copy per element, and ``u[0]``'s is not
    constrained."""
    _check(tmp_path, fixtures_dir, design, sdc, promoted=False)


def test_bound_objects_on_every_copy_are_promoted(tmp_path: Path, fixtures_dir: Path) -> None:
    """``g.u/div`` and ``v/div`` constrain both copies: promoted (it was
    not, since ``g.u/div`` was read by its names and matched no copy)."""
    sdc = _clock("c", "g.u/div") + _clock("e", "v/div")
    _check(tmp_path, fixtures_dir, "beside_inst.sv", sdc, promoted=True)


# -- the "same (correct)" rows: unchanged ----------------------------------------


@pytest.mark.parametrize(
    ("design", "sdc", "promoted"),
    [
        ("pair.sv", _clock("c", "u0/div"), False),
        ("pair.sv", _clock("c", "u*/div"), True),
        ("pair.sv", _clock("c", "u0/div") + _clock("e", "u1/div"), True),
        ("array.sv", _clock("c", "{u[*]/div}"), True),
        ("array.sv", _clock("c", "{u:*:div}"), True),
        ("array.sv", _clock("c", "{u[0]/div}") + _clock("e", "{u[1]/div}"), True),
        ("beside_array.sv", _clock("c", "{u[*]/div}") + _clock("e", "g.u/div"), True),
        ("beside_inst.sv", _clock("c", "v/div"), False),
        ("scope.sv", _clock("c", "g.u/div"), True),
        ("scope.sv", _clock("c", "g/u/div"), True),
        # #401: a plain u/div names the array only, not g.u.
        ("beside_array.sv", _clock("c", "{u[*]/div}") + _clock("e", "u/div"), False),
    ],
    ids=[
        "u0",
        "u-glob",
        "u0-and-u1",
        "every-element",
        "quartus-every-element",
        "both-elements",
        "array-and-scope",
        "v-only",
        "scope-alone",
        "scope-alone-slash",
        "array-and-plain-u",
    ],
)
def test_other_rows_unchanged(
    tmp_path: Path, fixtures_dir: Path, design: str, sdc: str, promoted: bool
) -> None:
    _check(tmp_path, fixtures_dir, design, sdc, promoted)


# -- per-element copies (#349, #387) ---------------------------------------------


@pytest.mark.parametrize(
    ("sdc", "promoted"),
    [
        (_clock("c", "{u[1]/div}"), False),
        (_clock("c", "{u[0]/div}") + _clock("e", "{u[1]/div}"), False),
        (_clock("c", "{u[*]/div}"), True),
    ],
    ids=["one-element", "both-elements", "every-element"],
)
def test_unsplit_array_elements(
    tmp_path: Path, fixtures_dir: Path, sdc: str, promoted: bool
) -> None:
    """With the bounds of ``u`` unknown, its elements are not split: an
    object naming an element backs nothing (strict, as the clock view reads
    it, #387), so the edge is not promoted even when every element is named
    one by one, since the analysis cannot tell they are every element.
    ``{u[*]/div}`` names every element and promotes it."""
    _check(tmp_path, fixtures_dir, "unsized.sv", sdc, promoted)
