"""The ``mental-model`` bundle (#168/#169).

The bundle is assembled from bounded readers, so the contract pinned here is:
it never loads the whole graph, it is deterministic, every list honours its cap,
the trust header reports what the graph could not prove, and the three surfaces
(``GraphQuery``, ``tools mental-model`` and ``mental-model --json``) agree.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.cli.render import json_default
from hdl_kgraph.storage import sqlite_store as sqlite_store_module
from hdl_kgraph.storage.mental_model import MAX_ITEMS, MENTAL_MODEL_FORMAT
from hdl_kgraph.storage.query import GraphQuery


@pytest.fixture(scope="module")
def db_path(tmp_path_factory: pytest.TempPathFactory, fixtures_dir: Path) -> Path:
    root = tmp_path_factory.mktemp("mental_model_project")
    for path in fixtures_dir.iterdir():
        if path.is_file():
            shutil.copy(path, root / path.name)
    result = CliRunner().invoke(main, ["build", str(root)])
    assert result.exit_code == 0, result.output
    return root / ".hdl-kgraph" / "graph.db"


def _roundtrip(value: Any) -> Any:
    return json.loads(json.dumps(value, default=json_default))


def test_never_loads_the_whole_graph(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: Any) -> Any:
        raise AssertionError("mental_model must not call SqliteStore.load()")

    monkeypatch.setattr(sqlite_store_module.SqliteStore, "load", boom)
    bundle = GraphQuery(db_path).mental_model()
    assert bundle["format"] == MENTAL_MODEL_FORMAT


def test_deterministic(db_path: Path) -> None:
    q = GraphQuery(db_path)
    first = json.dumps(q.mental_model(), default=json_default)
    second = json.dumps(q.mental_model(), default=json_default)
    assert first == second


def test_shape_and_counts_match_the_database(db_path: Path) -> None:
    import sqlite3

    bundle = GraphQuery(db_path).mental_model()
    conn = sqlite3.connect(db_path)
    try:
        nodes = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        edges = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        stubs = conn.execute(
            "SELECT COUNT(*) FROM nodes WHERE json_extract(attrs, '$.unresolved') = 1"
        ).fetchone()[0]
    finally:
        conn.close()
    assert bundle["graph"]["nodes"] == nodes
    assert bundle["graph"]["edges"] == edges
    assert sum(bundle["graph"]["node_kinds"].values()) == nodes
    conf = bundle["trust"]["edge_confidence"]
    assert conf["total_edges"] == edges
    assert sum(t["edges"] for t in conf["tiers"]) == edges
    assert bundle["trust"]["unresolved_stubs"] == stubs


def test_trust_warnings_surface_known_gaps(db_path: Path) -> None:
    """The fixture corpus has a multi-instance clock, parse errors and stubs —
    each must be called out so an agent does not take the rest at face value."""
    bundle = GraphQuery(db_path).mental_model()
    warnings = " ".join(bundle["trust"]["warnings"])
    assert bundle["clocks"]["cdc_analysis"] == "degraded"
    assert "LOWER BOUND" in warnings
    assert "parse error" in warnings
    assert "unresolved" in warnings
    assert "without --enrich" in warnings


def test_caps_are_honoured(db_path: Path) -> None:
    bundle = GraphQuery(db_path).mental_model(max_items=2, max_nodes=1)
    for section in (bundle["tops"], bundle["clocks"]["domains"], bundle["resets"]["resets"]):
        assert section["count"] <= 2
        assert section["truncated"] == (section["total"] > 2)
    assert bundle["tops"]["total"] > 2  # the cap actually bit
    # A huge request is clamped rather than turning the summary into a dump.
    big = GraphQuery(db_path).mental_model(max_items=10**9)
    assert big["tops"]["count"] <= MAX_ITEMS


def test_tops_ranked_and_hierarchy_defaults_to_the_first(db_path: Path) -> None:
    bundle = GraphQuery(db_path).mental_model(max_items=100)
    tops = bundle["tops"]["items"]
    keys = [(-t["instances"], t["name"], t["file"]) for t in tops]
    assert keys == sorted(keys)
    assert bundle["hierarchy"]["top"] == tops[0]["name"]


def test_explicit_top_and_unknown_top(db_path: Path) -> None:
    q = GraphQuery(db_path)
    assert q.mental_model(top="top")["hierarchy"]["root"]["module"] == "top"
    with pytest.raises(ValueError):
        q.mental_model(top="no_such_module")


def test_cli_surfaces_agree(db_path: Path) -> None:
    direct = _roundtrip(GraphQuery(db_path).mental_model(max_items=7))
    runner = CliRunner()
    tools = runner.invoke(main, ["tools", "mental-model", "--max-items", "7", "--db", str(db_path)])
    assert tools.exit_code == 0, tools.output
    top_level = runner.invoke(
        main, ["mental-model", "--json", "--max-items", "7", "--db", str(db_path)]
    )
    assert top_level.exit_code == 0, top_level.output
    assert json.loads(tools.output) == direct
    assert json.loads(top_level.output) == direct


def test_cli_text_and_output_file(db_path: Path, tmp_path: Path) -> None:
    runner = CliRunner()
    text = runner.invoke(main, ["mental-model", "--db", str(db_path)])
    assert text.exit_code == 0, text.output
    assert "trust:" in text.output and "hierarchy under" in text.output
    out = tmp_path / "mm.json"
    wrote = runner.invoke(main, ["mental-model", "-o", str(out), "--db", str(db_path)])
    assert wrote.exit_code == 0, wrote.output
    assert json.loads(out.read_text())["format"] == MENTAL_MODEL_FORMAT


def test_cli_unknown_top_exits_two(db_path: Path) -> None:
    result = CliRunner().invoke(main, ["mental-model", "--top", "nope", "--db", str(db_path)])
    assert result.exit_code == 2
