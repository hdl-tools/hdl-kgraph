"""#826: ``tree`` keeps generate scopes, marks ``if``/``case`` generate branches,
and after ``--enrich`` lists the elaborated instances once each.

Before, ``tree top`` listed one ``m: mid`` with three ``u`` children (the
untaken ``A`` branch among them), and ``--enrich`` three ``m`` with five ``u``
each, with ``mid.u (target leaf_b) elaborates to 2 instances`` reported twice.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import analysis
from hdl_kgraph.graph.summary import jsonable
from hdl_kgraph.pipeline import default_db_path
from hdl_kgraph.storage.sqlite_store import SqliteStore


def _build(tmp_path: Path, fixtures_dir: Path, *extra: str) -> list[str]:
    src = fixtures_dir / "tree_generate_scopes" / "top.sv"
    (tmp_path / "top.sv").write_text(src.read_text())
    runner = CliRunner()
    assert runner.invoke(main, ["build", str(tmp_path), *extra]).exit_code == 0
    return ["--db", str(default_db_path(tmp_path))]


def _tree(db: list[str], *extra: str) -> str:
    result = CliRunner().invoke(main, ["tree", "top", *db, *extra])
    assert result.exit_code == 0, result.output
    return result.output


def test_tree_keeps_generate_scopes_and_marks_branches(tmp_path: Path, fixtures_dir: Path) -> None:
    db = _build(tmp_path, fixtures_dir)
    assert _tree(db) == (
        "top\n"
        "`-- g[*].m: mid\n"
        "    |-- A.u: leaf_a [conditional]\n"
        "    |-- B.u: leaf_b [conditional]\n"
        "    `-- u: leaf_b\n"
    )


def test_tree_json_adds_scope_keys_only_where_they_say_something(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    db = _build(tmp_path, fixtures_dir)
    (top,) = json.loads(_tree(db, "--json"))
    assert "scope" not in top and "conditional" not in top
    (m,) = top["children"]
    assert (m["instance_name"], m["scope"]) == ("m", "g[*]") and "conditional" not in m
    kids = {(c.get("scope"), c["instance_name"]): c for c in m["children"]}
    assert set(kids) == {("A", "u"), ("B", "u"), (None, "u")}
    assert kids["A", "u"]["conditional"] is True
    assert "conditional" not in kids[None, "u"]
    # The last keys of a node, after the ones it had before.
    assert list(kids["A", "u"])[-2:] == ["scope", "conditional"]


def test_a_tree_without_generate_blocks_is_unchanged() -> None:
    node = analysis.HierarchyNode(module_id="m", module_name="m", instance_name="u")
    assert list(jsonable(node)) == [
        "module_id",
        "module_name",
        "instance_name",
        "confidence",
        "unresolved",
        "architecture",
        "children",
        "truncated",
    ]
    assert node.scoped_name == "u"


@pytest.mark.parametrize(
    ("attrs", "loop", "scope"),
    [
        ({}, "[]", []),
        ({"generate": ["g[]", "B"]}, "[]", ["g[]", "B"]),
        ({"generate": ["g[]"]}, "[*]", ["g[*]"]),
        (
            {"generate": ["", "[]"], "implicit_blocks": ["genblk1", "genblk2"]},
            "[*]",
            ["genblk1", "genblk2[*]"],
        ),
    ],
)
def test_generate_scope(attrs: dict, loop: str, scope: list[str]) -> None:
    from hdl_kgraph.names import generate_scope

    assert generate_scope(attrs, loop) == scope


def test_enrich_lists_each_elaborated_instance_once(tmp_path: Path, fixtures_dir: Path) -> None:
    pytest.importorskip("pyslang", reason="pyslang (the `enrich` extra) is required")
    db = _build(tmp_path, fixtures_dir, "--enrich")
    assert _tree(db) == (
        "top\n"
        "|-- g[0].m: mid\n"
        "|   |-- B.u: leaf_b\n"
        "|   `-- u: leaf_b\n"
        "`-- g[1].m: mid\n"
        "    |-- B.u: leaf_b\n"
        "    `-- u: leaf_b\n"
    )
    found = CliRunner().invoke(main, ["discrepancies", *db])
    assert found.exit_code == 0
    assert "mid.u" not in found.output  # the two `u` are told apart, each one copy
    assert "[instance_count] top.g[*].m (target mid) elaborates to 2 instances" in found.output
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    counts = {
        tuple(d["attrs"].get("generate") or ()): d["attrs"].get("elaborated_count")
        for _n, d in graph.nodes(data=True)
        if d["qualified_name"] == "mid.u" and d["attrs"].get("source") != "elaborated"
    }
    assert counts == {("A",): 0, ("B",): None, (): None}  # A: the branch not taken


def test_the_hierarchy_tool_carries_the_scopes(tmp_path: Path, fixtures_dir: Path) -> None:
    """The MCP ``get_hierarchy`` payload, read out of core, says the same."""
    from hdl_kgraph.storage.query import GraphQuery

    _build(tmp_path, fixtures_dir)
    root = GraphQuery(default_db_path(tmp_path)).hierarchy("top", 3, 500)["root"]
    (m,) = root["children"]
    assert m["scope"] == "g[*]"
    assert sorted((c.get("scope", ""), c.get("conditional", False)) for c in m["children"]) == [
        ("", False),
        ("A", True),
        ("B", True),
    ]


def test_enrich_marks_untaken_only_what_elaboration_says(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    pytest.importorskip("pyslang", reason="pyslang (the `enrich` extra) is required")
    src = fixtures_dir / "tree_generate_scopes" / "prims.sv"
    (tmp_path / "prims.sv").write_text(src.read_text())
    assert CliRunner().invoke(main, ["build", str(tmp_path), "--enrich"]).exit_code == 0
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    counts = {
        (d["name"], d["attrs"].get("target")): d["attrs"].get("elaborated_count")
        for _n, d in graph.nodes(data=True)
        if d["kind"].value == "instance" and d["attrs"].get("source") != "elaborated"
    }
    # `off` is a named block slang did not instantiate; the two `p` share
    # genblk1 with a taken branch, so nothing says which one is gone.
    assert counts[("q", "ddr_leaf")] == 0
    assert counts[("p", "IDDR")] != 0 and counts[("p", "altddio_in")] != 0
