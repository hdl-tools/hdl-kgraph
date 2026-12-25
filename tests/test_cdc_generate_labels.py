"""Instance path labels name each copy's generate scope (#393).

An instance inside an ``if`` / ``case`` generate block, or inside an
unnamed generate loop, was labelled in the ``clock_domains`` payload by its
qualified name alone: ``g1.u`` and ``g2.u`` both read ``top.u``, an unnamed
loop's ``genblk1[i].u`` read ``top.u``, and where every listed copy read
alike the entry fell back to the module (``instances: ["leaf"]``). The
analysis kept the copies apart; the report could not be read that way.

Now each whole-instance step reads with its generate blocks (``top.g1.u``,
``top.g.u``, ``top.g[*].u`` for every iteration of a loop's copy), an
unnamed block by its IEEE 1800 §27.6 name (``genblk<n>``, recorded by
pass 1 as the INSTANCE ``implicit_blocks`` attr), and two instances one
unit declares that would still read alike (`` `ifdef `` alternatives) by
source line, as their node ids are. This holds in ``instances``,
``instance_contexts``, ``launcher_instances`` and the ``query cdc`` text.
Named-loop element labels (``top.g[0].u``) and array element labels
(``top.u[1]``) are unchanged; what is waived is unchanged.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, reset_summary_sql

_DIR = "cdc_generate_labels"


def _build(root: Path, design: Path, sdc: str | None = None) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and SDC warnings of *design* with *sdc* (its own
    ``.sdc`` by default, else ``clocks.sdc`` plus *sdc*), checked NetworkX ==
    stored == SQL, and the reset tree NetworkX == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(design, root / design.name)
    base = (design.parent / "clocks.sdc").read_text()
    own = design.with_suffix(".sdc")
    if design.suffix == ".vhd":
        own = design.parent / "vhd.sdc"
    text = own.read_text() if sdc is None else base + sdc
    (root / "c.sdc").write_text(text)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
        assert reset_summary_sql(conn) == summary.reset_summary(graph)
    _assert_distinct(payload)
    return payload, [w for w in report.warnings if "c.sdc" in w]


def _end(entry: dict[str, Any]) -> str:
    module = str(entry["reader_id"]).split("::process:")[1].split(".")[0]
    return "@".join([module, *entry.get("instances", ())])


def _waived(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _assert_distinct(payload: dict[str, Any]) -> None:
    """No two distinct copies share a label (#393): within an entry the
    labels are distinct, a copy is never both waived and listed for one
    reader, and each instance context lists distinct paths."""
    seen: dict[tuple[str, str], str] = {}
    for key in ("cdc_suppressed", "cdc_suspects"):
        for entry in payload.get(key, ()):
            labels = list(entry.get("instances", ()))
            assert len(labels) == len(set(labels)), entry
            for label in labels:
                held = seen.setdefault((entry["reader_id"], label), key)
                assert held == key, (label, entry)
    for ctx in payload.get("instance_contexts", ()):
        assert len(ctx["instances"]) == len(set(ctx["instances"])), ctx
    # Nor do two tied nets or two domains of one clock (#420): both are counted by net.
    tied = payload.get("static_nets", [])
    assert len(tied) == min(payload.get("static_net_count", 0), clocks.MAX_STATIC_NAMES)
    for row in payload.get("same_clock", ()):
        found = min(row["domain_count"], clocks.MAX_SAME_CLOCK_DOMAINS)
        assert len(row.get("domains", ())) == found, row
    for entry in payload.get("rdc_crossings", ()):
        labels = entry.get("launcher_instances", [])
        assert len(labels) == len(set(labels)), entry


# -- the issue's rows ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "waived", "listed"),
    [
        # Before: suppressed [top.u]; suspect [top.u, top.v] (that top.u was g2.u).
        ("-to [get_pins g1.u/q_reg/D]", ["leaf@top.g1.u"], ["leaf@top.g2.u@top.v"]),
        ("-to [get_pins g2.u/q_reg/D]", ["leaf@top.g2.u"], ["leaf@top.g1.u@top.v"]),
        # Before: suspect instances ["leaf"] (both copies read top.u).
        ("-to [get_pins v/q_reg/D]", ["leaf@top.v"], ["leaf@top.g1.u@top.g2.u"]),
    ],
)
def test_if_blocks(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str], listed: list[str]
) -> None:
    payload, warnings = _build(
        tmp_path, fixtures_dir / _DIR / "blocks.sv", f"set_false_path {line}\n"
    )
    assert (_waived(payload), _listed(payload)) == (waived, listed)
    assert warnings == []


@pytest.mark.parametrize("design", ["beside.sv", "after.sv"])
def test_block_beside_array(tmp_path: Path, fixtures_dir: Path, design: str) -> None:
    """g.u read top.u, as the whole array would; the array's elements are
    unchanged (``top.u[1]``)."""
    payload, warnings = _build(
        tmp_path, fixtures_dir / _DIR / design, "set_false_path -to [get_pins {u[1]/q_reg/D}]\n"
    )
    assert _waived(payload) == ["leaf@top.u[1]"]
    assert _listed(payload) == ["leaf@top.g.u@top.u[0]@top.u[2]"]
    assert warnings == []


def test_named_loop_unchanged(tmp_path: Path, fixtures_dir: Path) -> None:
    """A named loop's iterations an SDC object names keep their element
    labels (#349, #388); the copy standing for every other iteration is
    not split here."""
    src = fixtures_dir / "sdc_plain_generate_scope" / "loop.sv"
    payload, warnings = _build(tmp_path, src, "set_false_path -to [get_pins {g[0].u/q_reg/D}]\n")
    assert (_waived(payload), _listed(payload)) == (["leaf@top.g[0].u"], ["leaf@top.g[1].u"])
    assert warnings == []


@pytest.mark.parametrize(
    ("line", "waived", "listed"),
    [
        # Before: suppressed [top.u]; suspects [top.u] for all three others.
        (
            "-to [get_pins c1.u/q_reg/D]",
            ["leaf@top.c1.u"],
            ["leaf@top.genblk1[*].u@top.genblk2.u@top.genblk3.u"],
        ),
        # An element of the unnamed loop: genblk1[0] (before: top.u).
        (
            "-to [get_pins {genblk1[0].u/q_reg/D}]",
            ["leaf@top.genblk1[0].u"],
            ["leaf@top.c1.u@top.genblk1[1].u@top.genblk2.u@top.genblk3.u"],
        ),
    ],
)
def test_unnamed_blocks(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str], listed: list[str]
) -> None:
    payload, warnings = _build(
        tmp_path, fixtures_dir / _DIR / "unnamed.sv", f"set_false_path {line}\n"
    )
    assert (_waived(payload), _listed(payload)) == (waived, listed)
    assert warnings == []


def test_element_reads_its_block_name(tmp_path: Path, fixtures_dir: Path) -> None:
    """An element an object names through an unnamed block reads the block's
    own name, whatever the object's step spells (a glob here). Before #419
    any ``genblk<n>`` matched the block, so ``genblk7[0]`` waived
    ``genblk1[0].u``; now a block is matched by its §27.6 name only, and
    ``genblk7`` names nothing."""
    payload, warnings = _build(
        tmp_path,
        fixtures_dir / _DIR / "unnamed.sv",
        "set_false_path -to [get_pins {genblk*[0].u/q_reg/D}]\n",
    )
    assert _waived(payload) == ["leaf@top.genblk1[0].u"]
    assert warnings == []
    payload, warnings = _build(
        tmp_path / "n",
        fixtures_dir / _DIR / "unnamed.sv",
        "set_false_path -to [get_pins {genblk7[0].u/q_reg/D}]\n",
    )
    assert _waived(payload) == []
    assert warnings == [
        "SDC set_false_path object 'genblk7[0].u/q_reg/D' (c.sdc:3) matches no net; "
        "it waives nothing"
    ]


def test_nested_unnamed(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / "nested.sv")
    assert _waived(payload) == ["leaf@top.o.genblk1[1].genblk1.u"]
    assert _listed(payload) == ["leaf@top.o.genblk1[0].genblk1.u@top.v"]
    assert warnings == []
    payload, warnings = _build(
        tmp_path / "v",
        fixtures_dir / _DIR / "nested.sv",
        "set_false_path -to [get_pins v/q_reg/D]\n",
    )
    assert _listed(payload) == ["leaf@top.o.genblk1[*].genblk1.u"]


def test_ifdef_alternatives(tmp_path: Path, fixtures_dir: Path) -> None:
    """Two instances of one name in one unit and no generate scope (an
    `` `ifdef `` pair, both parsed): told apart by source line (before:
    ``instances: ["leaf"]``)."""
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / "ifdef.sv")
    assert _waived(payload) == ["leaf@top.v"]
    assert _listed(payload) == ["leaf@top.u@top.u@12"]
    assert warnings == []


def test_vhdl(tmp_path: Path, fixtures_dir: Path) -> None:
    """VHDL generate labels (#352): before, both copies read rtl.u."""
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / "blocks.vhd")
    assert _waived(payload) == ["rtl@rtl.g1.u"]
    assert _listed(payload) == ["rtl@rtl.g2.u@rtl.v"]
    assert warnings == []


# -- the other places a path is labelled ------------------------------------------


def test_instance_contexts(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, _w = _build(tmp_path, fixtures_dir / _DIR / "blocks.sv")
    (ctx,) = payload["instance_contexts"]
    assert ctx["instance_count"] == 3
    assert ctx["instances"] == ["top.g1.u", "top.g2.u", "top.v"]


def test_rdc_launcher_instances(tmp_path: Path, fixtures_dir: Path) -> None:
    """g2.u's reset crossing is waived; g1.u's is listed as top.g1.u
    (before: top.u)."""
    payload, warnings = _build(tmp_path, fixtures_dir / _DIR / "rdc.sv")
    (entry,) = payload["rdc_crossings"]
    assert entry["launcher_instances"] == ["top.g1.u"]
    assert entry["launcher_instance_count"] == 1
    assert warnings == []


def test_query_text(tmp_path: Path, fixtures_dir: Path) -> None:
    _build(tmp_path, fixtures_dir / _DIR / "blocks.sv")
    db = str(default_db_path(tmp_path))
    result = CliRunner().invoke(main, ["query", "cdc", "--db", db])
    assert result.exit_code == 0, result.output
    assert "top.g2.u, top.v" in result.output
    assert "top.u," not in result.output and "top.u\n" not in result.output
    result = CliRunner().invoke(main, ["query", "rdc", "--db", db])
    assert result.exit_code == 0, result.output


# -- pass 1: the §27.6 names -------------------------------------------------------


def test_implicit_block_names(tmp_path: Path, fixtures_dir: Path) -> None:
    """The ``implicit_blocks`` attr follows IEEE 1800-2017 §27.6's example:
    each generate construct of a scope is numbered (named or not), an else-if
    chain or a case keeps its construct's number, and genblk2, declared as a
    parameter, becomes genblk02."""
    shutil.copy(fixtures_dir / _DIR / "lrm.sv", tmp_path / "lrm.sv")
    run_build(tmp_path, options=BuildOptions())
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    names = {
        data["name"]: (data["attrs"].get("generate"), data["attrs"].get("implicit_blocks"))
        for _n, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.INSTANCE
    }
    assert names == {
        "a1": ([""], ["genblk1"]),
        "b1": ([""], ["genblk1"]),
        "a2": ([""], ["genblk02"]),
        "b2": ([""], ["genblk02"]),
        "a3": (["g1[]", ""], ["", "genblk1"]),
        "a4": (["[]", ""], ["genblk4", "genblk1"]),
        "a5": ([""], ["genblk5"]),
        "a6": ([""], ["genblk6"]),
        "b6": ([""], ["genblk6"]),
        "c6": ([""], ["genblk6"]),
        "a7": ([""], ["genblk7"]),
        "b7": (["named"], None),
    }


# -- the shared helpers ------------------------------------------------------------


def test_scope_names() -> None:
    assert clocks.generate_scope_names(["g1"]) == ["g1"]
    assert clocks.generate_scope_names(["g[]", ""], ["", "genblk1"]) == ["g[*]", "genblk1"]
    # An IR from before #393 has no implicit_blocks: plain genblk.
    assert clocks.generate_scope_names(["[]", ""]) == ["genblk[*]", "genblk"]
    assert clocks.generate_scope_names(None) == []


def test_step_labels_guard() -> None:
    """Steps two distinct paths first differ at, reading alike, are told
    apart: by line in one file, by file and line across files (two
    definitions of one module); steps no two paths confuse keep their label."""
    infos = {
        "f.sv::instance:top.u": ("u", "top.u", "f.sv", 3, ("genblk",)),
        "f.sv::instance:top.u@5": ("u", "top.u", "f.sv", 5, ("genblk",)),
        "f.sv::instance:top.v": ("v", "top.v", "f.sv", 7, ()),
        "f.sv::instance:mid.u": ("u", "mid.u", "f.sv", 9, ("genblk",)),
        "a/x.sv::instance:m.c": ("c", "m.c", "a/x.sv", 4, ()),
        "b/y.sv::instance:m.c": ("c", "m.c", "b/y.sv", 4, ()),
    }
    paths = [
        ("f.sv::instance:top.u",),
        ("f.sv::instance:top.u@5",),
        ("f.sv::instance:top.v",),
        ("f.sv::instance:mid.u",),
        ("f.sv::instance:top.v", "a/x.sv::instance:m.c"),
        ("f.sv::instance:top.v", "b/y.sv::instance:m.c"),
    ]
    labels = clocks.step_labels(paths, infos)
    assert labels == {
        "f.sv::instance:top.u": "genblk.u",
        "f.sv::instance:top.u@5": "genblk.u@5",
        "f.sv::instance:mid.u": "genblk.u",
        "b/y.sv::instance:m.c": "c@y.sv:4",
    }
    assert clocks.step_labels(paths, {}) == {}
    # A step several clashing paths pass (u@5 and below it) is told apart once.
    deeper = [*paths, ("f.sv::instance:top.u", "a/x.sv::instance:m.c")]
    deeper.append(("f.sv::instance:top.u@5", "a/x.sv::instance:m.c"))
    assert clocks.step_labels(deeper, infos)["f.sv::instance:top.u@5"] == "genblk.u@5"

    def qual(n: str) -> str:
        return infos[n][1]

    def name(n: str) -> str:
        return infos[n][0]

    read = [clocks.context_label(p, qual, name, labels) for p in paths]
    assert read == [
        "top.genblk.u",
        "top.genblk.u@5",
        "top.v",
        "mid.genblk.u",
        "top.v.c",
        "top.v.c@y.sv:4",
    ]
    assert clocks.context_label(paths[1], qual, name) == "top.u"
