"""Quartus's ``entity:instance`` name at any depth (#478).

``leaf:s_reg`` is the register ``s`` of an instance ``leaf``, or Quartus's
name of an instance ``s_reg`` of the unit ``leaf``. With both in the design
#412 lets it name neither register nor net, but asked only for a path of plain
steps: ``{m:leaf:s_reg}`` waived the flop ``s`` of ``m/leaf``, silently, and so
did a flattened, indexed or generate-scope path, a folded register and a
flattened name of one step.

Now each of them matches no net when the path above ``leaf:s_reg`` may name
the scope such an instance is declared in. One declared elsewhere blocks
nothing.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import builder, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_quartus_entity"
_CLOCKS = (
    "create_clock -name a -period 5 [get_ports ca]\ncreate_clock -name b -period 7 [get_ports cb]\n"
)

#: ``(net or instance, via)`` of a CONSTRAINS edge.
_Edge = tuple[str, str]


def _built(
    root: Path, design: Path, line: str, *edits: tuple[str, str], tops: tuple[str, ...] = ()
) -> tuple[int, list[_Edge], list[str]]:
    """The number of crossings the constraint *line* waives in *design* with
    *edits*, its edges and the SDC warnings."""
    text = design.read_text()
    for old, new in edits:
        assert old in text
        text = text.replace(old, new)
    root.mkdir(parents=True, exist_ok=True)
    (root / design.name).write_text(text)
    (root / "c.sdc").write_text(f"{_CLOCKS}{line}\n")
    at = 3 + line.count("\n")
    report = run_build(root, options=BuildOptions(top=list(tops)))
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph, tops)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn, tops) == payload
    edges = sorted(
        (
            str(graph.nodes[dst]["name"]),
            "/".join(graph.nodes[v]["name"] for v in data["attrs"].get("via") or ()),
        )
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CONSTRAINS and data["attrs"]["line_span"][0] == at
    )
    waived = int(payload.get("cdc_suppressed_count", 0))
    return waived, edges, [w for w in report.warnings if "SDC " in w]


#: The unit of deep.sv that holds ``m`` and ``n``: a path starts at the top (#647).
_WRAP = ("wrap",)


def _false_path(obj: str) -> str:
    """``cells|{m:leaf:s_reg}`` as a ``set_false_path`` object: its query,
    ``-to`` unless one is written (``-from cells|...``)."""
    option, _space, rest = obj.rpartition(" ")
    query, _bar, name = rest.partition("|")
    return f"set_false_path {option or '-to'} [get_{query} {{{name}}}]"


def _no_match(obj: str, line: int = 3) -> list[str]:
    name = obj.partition("|")[2]
    return [
        f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing",
    ]


# -- it names an instance: no register, no net ---------------------------------------------


@pytest.mark.parametrize(
    "obj",
    [
        # The issue's rows, and a path of three steps.
        "cells|m:leaf:s_reg",
        "pins|m:leaf:s_reg:D",
        "pins|m:leaf:s_reg/D",
        "pins|m:leaf:s_reg:d",
        "-from cells|m:leaf:a_reg",
        "-from pins|m:leaf:a_reg:Q",
        "cells|w:m:leaf:s_reg",
        "pins|w:m:leaf:s_reg:D",
        "-from cells|w:m:leaf:a_reg",
        # Other separators above it.
        "cells|m/leaf:s_reg",
        "cells|w/m:leaf:s_reg",
        "cells|w/m/leaf:s_reg",
        "cells|m.leaf:s_reg",
        # Globs: one that may name such an instance names none.
        "cells|m:le*:s_reg",
        "cells|m:leaf:s*_reg",
        "cells|?:leaf:s_reg",
        # A flattened path above it.
        "cells|w_m/leaf:s_reg",
        "pins|w_m/leaf:s_reg:D",
        "cells|w_*/leaf:s_reg",
        # One step, as since #412.
        "cells|leaf:s_reg",
        "pins|leaf:s_reg:D",
    ],
)
def test_below_a_path(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    result = _built(tmp_path, fixtures_dir / _DIR / "deep.sv", _false_path(obj))
    assert result == (0, [], _no_match(obj))


@pytest.mark.parametrize(
    "obj",
    [
        "cells|bk:g:leaf:s_reg",  # both in the block g
        "cells|bk/g/leaf:s_reg",
        "cells|bk_g/leaf:s_reg",
        "cells|g.leaf:s_reg",
        "cells|in:leaf:s_reg",  # s_reg in a block of the unit
        "cells|c_leaf:s_reg",  # c_leaf is a unit, and c/leaf flattened
        "pins|c_leaf:s_reg:D",
        "cells|c_*:s_reg",
        # inner:in is entity:instance too: top's in of the unit inner, which
        # holds one, as well as inner/in, which does not.
        "cells|inner:in:leaf:s_reg",
    ],
)
def test_in_scopes_and_flattened(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    result = _built(tmp_path, fixtures_dir / _DIR / "scopes.sv", _false_path(obj))
    assert result == (0, [], _no_match(obj))


@pytest.mark.parametrize(
    "obj",
    [
        "cells|lp:g:0:leaf:s_reg",
        "cells|lp/g[1].leaf:s_reg",
        "cells|g[*]/leaf:s_reg",
        "cells|ar:leaf:s_reg",  # an instance array, and its elements
        "cells|ar:leaf:s_reg:*",
        "cells|ar:leaf:s_reg[0]",
        "pins|ar:leaf:s_reg[1]:D",
        "cells|ar:leaf:s*_reg[0]",
        "cells|leaf:s_reg[0]",
    ],
)
def test_in_loops_and_arrays(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    waived, edges, warnings = _built(tmp_path, fixtures_dir / _DIR / "arrays.sv", _false_path(obj))
    assert (waived, edges) == (0, [])
    (warning,) = warnings  # with the hint for a step that has no index (#427)
    assert warning.startswith(_no_match(obj)[0])


@pytest.mark.parametrize(
    "obj",
    [
        "cells|leaf:u_s_reg",
        "cells|m:leaf:u_s_reg",
        "pins|m:leaf:u_s_reg:D",
        "cells|m:leaf:u_*_reg",
        "-through nets|leaf:u_n",
        "-through nets|m:leaf:u_n",
        "-through pins|m:leaf:u_n",
        "-through nets|c_leaf:n",  # a flattened path of a net
        "-through pins|c_leaf:n",
    ],
)
def test_folded_names(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    result = _built(tmp_path, fixtures_dir / _DIR / "folded.sv", _false_path(obj))
    assert result == (0, [], _no_match(obj))


@pytest.mark.parametrize(
    "obj",
    [
        "cells|m:leaf:s_reg",
        "cells|M:LEAF:S_REG",
        "pins|m:Leaf:s_reg:D",
        "cells|m:g:leaf:s_reg",
        "cells|M:G:Leaf:S_Reg",
    ],
)
def test_vhdl(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    result = _built(tmp_path, fixtures_dir / _DIR / "deep.vhd", _false_path(obj))
    assert result == (0, [], _no_match(obj))


def test_declared_separator(tmp_path: Path, fixtures_dir: Path) -> None:
    """Quartus's own ``|``: ``m|leaf:s_reg`` is the instance, ``m|leaf|s_reg``
    the register, as ``m/leaf/s_reg``."""
    design = fixtures_dir / _DIR / "deep.sv"
    sep = "set_hierarchy_separator |\n"
    for n, name in enumerate(("m|leaf:s_reg", "mid:m|leaf:s_reg")):
        line = f"{sep}set_false_path -to [get_cells {{{name}}}]"
        assert _built(tmp_path / str(n), design, line) == (0, [], _no_match(f"|{name}", 4))
    line = f"{sep}set_false_path -to [get_cells {{m|leaf|s_reg}}]"
    result = _built(tmp_path / "bar", design, line, tops=_WRAP)
    assert result == (1, [("s", "m/leaf")], [])


@pytest.mark.parametrize(
    "line",
    [
        "set_case_analysis 0 [get_pins {m:leaf:s_reg:Q}]",
        "create_clock -name z -period 3 [get_pins {m:leaf:s_reg:Q}]",
    ],
)
def test_other_commands(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    """A tie or a clock on such a name binds no net either; its ``n`` twin,
    where leaf is no entity of an s_reg, binds."""
    design = fixtures_dir / _DIR / "deep.sv"
    assert _built(tmp_path / "m", design, line)[1] == []
    assert _built(tmp_path / "n", design, line.replace("m:", "n:"))[1] == [("s", "n/leaf")]


# -- it names the register ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "obj", "edges"),
    [
        # mid's s_reg is not under n.
        ("deep.sv", "cells|n:leaf:s_reg", [("s", "n/leaf")]),
        ("deep.sv", "cells|n/leaf:s_reg", [("s", "n/leaf")]),
        ("deep.sv", "cells|w:n:leaf:s_reg", [("s", "w/n/leaf")]),
        ("deep.sv", "cells|w_n/leaf:s_reg", [("s", "w/n/leaf")]),
        ("deep.sv", "cells|n:le*:s_reg", [("s", "n/leaf")]),
        ("deep.sv", "pins|n:leaf:s_reg:D", [("s", "n/leaf")]),
        ("deep.sv", "-from cells|n:leaf:a_reg", [("a", "n/leaf")]),
        # A `/` before the cell has no entity:instance reading (#415).
        ("deep.sv", "cells|m:leaf/s_reg", [("s", "m/leaf")]),
        ("deep.sv", "cells|w/m/leaf/s_reg", [("s", "")]),
        # A flattening tool joins instance names: no entity in w_m_leaf.
        ("deep.sv", "cells|w_m_leaf:s_reg", [("s", "w/m/leaf")]),
        # The instance itself, by its path.
        ("deep.sv", "cells|m:s_reg", [("s_reg", "m")]),
        # s_reg outside the block.
        ("scopes.sv", "cells|ap:g:leaf:s_reg", [("s", "ap/leaf")]),
        ("scopes.sv", "cells|inner/in:leaf:s_reg", [("s", "inner/in/leaf")]),
        ("scopes.sv", "cells|c:leaf:s_reg", [("s", "c/leaf")]),
        ("folded.sv", "cells|k:leaf:u_s_reg", [("s", "k/leaf/u")]),
        ("folded.sv", "-through nets|k:leaf:u_n", [("n", "k/leaf/u")]),
        # A net the path names as written stays: get_nets names no instance.
        ("folded.sv", "-through nets|c:leaf:n", [("n", "c/leaf")]),
        ("deep.vhd", "cells|N:Leaf:S_Reg", [("s", "n/leaf")]),
    ],
)
def test_names_the_register(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, edges: list[_Edge]
) -> None:
    tops = _WRAP if design == "deep.sv" and "|w" not in obj else ()
    result = _built(tmp_path, fixtures_dir / _DIR / design, _false_path(obj), tops=tops)
    assert result == (1, edges, [])


def test_an_index_past_the_array(tmp_path: Path, fixtures_dir: Path) -> None:
    """It names the register, which has no such bit either (#692)."""
    obj = "cells|ar:leaf:s_reg[7]"
    result = _built(tmp_path, fixtures_dir / _DIR / "arrays.sv", _false_path(obj))
    assert result == (0, [("s", "ar/leaf")], _no_match(obj))


@pytest.mark.parametrize("obj", ["cells|m:leaf:s_reg", "pins|m:leaf:s_reg:D"])
def test_without_either(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    """The register where mid has no instance s_reg of leaf (another name, or
    another unit), nothing where it has no instance leaf."""
    design = fixtures_dir / _DIR / "deep.sv"
    line = _false_path(obj)
    for n, name in enumerate(("leaf t_reg (", "clean s_reg (")):
        edit = ("leaf s_reg (", name)
        result = _built(tmp_path / str(n), design, line, edit, tops=_WRAP)
        assert result == (1, [("s", "m/leaf")], [])
    result = _built(tmp_path / "x", design, line, ("other leaf (", "other x ("))
    assert result == (0, [], _no_match(obj))


def test_the_same_path_under_two_units(tmp_path: Path, fixtures_dir: Path) -> None:
    """``m`` is a clean in one unit and a mid in another: ``m:leaf:s_reg``
    fits both, ``w:m:leaf:s_reg`` one."""
    design = fixtures_dir / _DIR / "deep.sv"
    edits = (("clean n (", "hold n ("), ("module wrap(", _HOLD + "module wrap("))
    for name, edges in (
        ("m:leaf:s_reg", []),
        ("n:m:leaf:s_reg", [("s", "n/m/leaf")]),
        ("w:m:leaf:s_reg", []),
    ):
        line = _false_path(f"cells|{name}")
        assert _built(tmp_path / name[0], design, line, *edits)[1] == edges


_HOLD = """module hold(input logic ca, cb, d, output logic q);
  clean m (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
"""


def test_too_many_readings(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path with more readings than are tried names no register, though
    those tried reach no such instance."""
    monkeypatch.setattr(builder, "MAX_CELL_PATHS", 2)
    obj = "cells|w_n/leaf:s_reg"
    result = _built(tmp_path, fixtures_dir / _DIR / "deep.sv", _false_path(obj))
    assert result == (0, [], _no_match(obj))
