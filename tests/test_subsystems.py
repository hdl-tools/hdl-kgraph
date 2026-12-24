"""Subsystems and their relations (#171): the "Organize/Abstract" layer.

Pins the contract on ``tests/fixtures/subsystems.sv`` — a ``soc_top`` with five
child subsystems: ``u_cpu``/``u_dma`` connected through the data net ``irq``
(``u_mon`` reads it through an implicit ``.*``), ``u_cpu``/``u_dma``/``u_mem``
on one clock and reset, ``u_dma``/``u_mem`` both speaking valid-ready, and an
isolated ``u_dbg``. Also pins: determinism, NetworkX == SQL parity (persisted
summary vs. out-of-core fallback, on many fixture sets), update == build on both
link paths, every read surface, and that no read calls ``SqliteStore.load``.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import subsystems
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage import sqlite_store as sqlite_store_module
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.subsystems_sql import subsystem_summary_sql


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory, fixtures_dir: Path) -> Path:
    root = tmp_path_factory.mktemp("subsystems_project")
    shutil.copy(fixtures_dir / "subsystems.sv", root / "subsystems.sv")
    run_build(root)
    return root


@pytest.fixture(scope="module")
def db(project: Path) -> Path:
    return default_db_path(project)


def _by_id(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["id"]: s for s in payload["subsystems"]}


def _rel(payload: dict[str, Any], a: str, b: str, kind: str) -> dict[str, Any] | None:
    for r in payload["relations"]:
        if (r["a"], r["b"], r["kind"]) == (f"soc_top/{a}", f"soc_top/{b}", kind):
            return r
    return None


# -- the derivation ------------------------------------------------------------------


def test_subsystem_list_and_subtree_counts(db: Path) -> None:
    payload = GraphQuery(db).subsystems()
    assert payload["method"] == "hierarchy"
    assert payload["top_count"] == 1
    assert payload["subsystem_count"] == 5
    assert payload["truncated"] is False
    subs = _by_id(payload)
    assert list(subs) == [
        "soc_top/u_cpu",
        "soc_top/u_dbg",
        "soc_top/u_dma",
        "soc_top/u_mem",
        "soc_top/u_mon",
    ]
    cpu = subs["soc_top/u_cpu"]
    assert (cpu["unit"], cpu["kind"], cpu["file"]) == ("cpu_sub", "module", "subsystems.sv")
    # cpu_sub instantiates alu_core twice: two distinct units, two instances.
    assert (cpu["unit_count"], cpu["instance_count"], cpu["depth"]) == (2, 2, 1)
    leaf = subs["soc_top/u_dbg"]
    assert (leaf["unit_count"], leaf["instance_count"], leaf["depth"]) == (1, 0, 0)
    assert leaf["relation_count"] == 0  # isolated
    assert all(s["confidence"] == 1.0 and not s["unresolved"] for s in subs.values())


def test_relations_and_confidences(db: Path) -> None:
    payload = GraphQuery(db).subsystems()
    # A named binding on both sides: 1.0; the shared net is the evidence.
    connected = _rel(payload, "u_cpu", "u_dma", "connected")
    assert connected is not None
    assert (connected["weight"], connected["confidence"], connected["via"]) == (1, 1.0, ["irq"])
    # The implicit `.*` side caps the evidence at 0.8 (min over the two bindings).
    wildcard = _rel(payload, "u_dma", "u_mon", "connected")
    assert wildcard is not None and wildcard["confidence"] == 0.8
    # Clock/reset nets are classified by alias root, not reported as `connected`.
    for a, b in (("u_cpu", "u_dma"), ("u_cpu", "u_mem"), ("u_dma", "u_mem")):
        clock = _rel(payload, a, b, "shared_clock")
        reset = _rel(payload, a, b, "shared_reset")
        assert clock is not None and clock["via"] == ["clk"]
        assert reset is not None and reset["via"] == ["rst_n"]
    assert not any(r["kind"] == "connected" and "clk" in r["via"] for r in payload["relations"])
    # Both stream ports are complete valid-ready groups (0.6 each, min 0.6).
    proto = _rel(payload, "u_dma", "u_mem", "shared_protocol")
    assert proto is not None
    assert (proto["confidence"], proto["via"]) == (0.6, ["valid-ready"])
    assert payload["by_kind"] == {
        "connected": 3,
        "shared_clock": 3,
        "shared_reset": 3,
        "shared_protocol": 1,
    }
    assert payload["relation_count"] == 10
    assert not any("u_dbg" in (r["a"] + r["b"]) for r in payload["relations"])
    # Pairs are canonical (a < b) and the list is strongest-first.
    assert all(r["a"] < r["b"] for r in payload["relations"])
    keys = [(-r["weight"], -r["confidence"]) for r in payload["relations"]]
    assert keys == sorted(keys)


def test_deterministic_across_builds(tmp_path: Path, fixtures_dir: Path) -> None:
    payloads = []
    for name in ("a", "b"):
        root = tmp_path / name
        root.mkdir()
        shutil.copy(fixtures_dir / "subsystems.sv", root / "subsystems.sv")
        run_build(root)
        payloads.append(SqliteStore(default_db_path(root)).load_summary("subsystems"))
    assert payloads[0] is not None and payloads[0] == payloads[1]


def test_vhdl_entity_architecture_children(tmp_path: Path, fixtures_dir: Path) -> None:
    """A VHDL top's instances live in its architecture; they are still its children."""
    shutil.copy(fixtures_dir / "vhdl_for_generate.vhd", tmp_path / "vhdl_for_generate.vhd")
    run_build(tmp_path)
    payload = GraphQuery(default_db_path(tmp_path)).subsystems()
    assert [(s["id"], s["unit"], s["kind"]) for s in payload["subsystems"]] == [
        ("gen_top/u_leaf", "leaf", "entity")
    ]


def test_unresolved_child_is_a_black_box(tmp_path: Path, fixtures_dir: Path) -> None:
    shutil.copy(fixtures_dir / "missing_child.sv", tmp_path / "missing_child.sv")
    run_build(tmp_path)
    payload = GraphQuery(default_db_path(tmp_path)).subsystems()
    stubs = [s for s in payload["subsystems"] if s["unresolved"]]
    assert stubs and all(s["unit_count"] == 0 for s in stubs)


def test_high_fanout_nets_are_not_expanded() -> None:
    n = subsystems.MAX_FANOUT + 1
    facts = subsystems.SubsystemFacts(
        tops=[("t", "top", "f.sv")],
        children=[("t", f"i{k}", f"u{k:03}", "leaf", 1.0) for k in range(n)],
        units={"leaf": ("leaf", "module", "f.sv", 1, False)},
        bindings=[(f"i{k}", "net", "bus", 1.0, False) for k in range(n)],
    )
    payload = subsystems.summarize(facts)
    assert payload["subsystem_count"] == n
    assert payload["relation_count"] == 0
    assert payload["high_fanout_skipped"] == 1


def test_instantiation_cycle_terminates() -> None:
    facts = subsystems.SubsystemFacts(
        tops=[("t", "top", "f.sv")],
        children=[("t", "i", "u_a", "a", 1.0)],
        units={"a": ("a", "module", "f.sv", 1, False)},
        dag={"t": {"a": 1}, "a": {"b": 1}, "b": {"a": 1}},
    )
    sub = subsystems.summarize(facts)["subsystems"][0]
    assert (sub["unit_count"], sub["instance_count"], sub["depth"]) == (2, 2, 2)


def test_instance_of_several_tops_has_a_subsystem_in_each() -> None:
    """#557: `w` is written in a header that three files include in a module
    `top`. The extractors list the tops in the order of a set."""
    children = [("ta", "v", "v", "s", 1.0), ("ta", "w", "w", "s", 1.0)]
    children += [("tb", "w", "w", "s", 1.0), ("tc", "w", "w", "s", 1.0)]
    seen = set()
    for order in itertools.permutations(children):
        facts = subsystems.SubsystemFacts(
            tops=[("ta", "top", "a.sv"), ("tb", "top", "b.sv"), ("tc", "top", "c.sv")],
            children=list(order),
            units={"s": ("sub", "module", "a.sv", 1, False)},
            bindings=[("v", "n", "a", 1.0, False), ("w", "n", "a", 1.0, False)],
        )
        payload = subsystems.summarize(facts)
        seen.add(json.dumps(payload))
        assert [s["id"] for s in payload["subsystems"]] == [
            "top@a.sv/v",
            "top@a.sv/w",
            "top@b.sv/w",
            "top@c.sv/w",
        ]
        assert [(r["a"], r["b"]) for r in payload["relations"]] == [("top@a.sv/v", "top@a.sv/w")]
    assert len(seen) == 1


def test_shared_header_instance_in_a_build(tmp_path: Path, fixtures_dir: Path) -> None:
    """#557, end to end: the header's `w` is a subsystem of each `top`, and is
    connected to the `v` of each that has one (#512)."""
    shutil.copytree(fixtures_dir / "subsystems_shared_header", tmp_path / "src")
    run_build(tmp_path / "src")
    payload = json.loads(
        SqliteStore(default_db_path(tmp_path / "src")).load_summary("subsystems") or "null"
    )
    assert sorted(_by_id(payload)) == [
        "top@like_a.sv/v",
        "top@like_a.sv/w",
        "top@like_b.sv/w",
        "top@like_c.sv/v",
        "top@like_c.sv/w",
    ]
    assert [(r["a"], r["b"], r["kind"]) for r in payload["relations"]] == [
        ("top@like_a.sv/v", "top@like_a.sv/w", "connected"),
        ("top@like_c.sv/v", "top@like_c.sv/w", "connected"),
    ]


def test_plain_id_does_not_depend_on_the_order_read() -> None:
    """#557: of same-named instances of one top, the first by id keeps the plain id."""
    children = [("t", "x1", "u", "s", 1.0), ("t", "x2", "u", "s", 1.0), ("t", "x3", "v", "s", 1.0)]
    for order in itertools.permutations(children):
        facts = subsystems.SubsystemFacts(
            tops=[("t", "top", "a.sv")],
            children=list(order),
            units={"s": ("sub", "module", "a.sv", 1, False)},
            bindings=[("x1", "n", "a", 1.0, False), ("x3", "n", "a", 1.0, False)],
        )
        payload = subsystems.summarize(facts)
        assert [s["id"] for s in payload["subsystems"]] == ["top/u", "top/u#x2", "top/v"]
        assert [(r["a"], r["b"]) for r in payload["relations"]] == [("top/u", "top/v")]


@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_same_named_instances_keep_their_ids_after_an_update(tmp_path: Path, bounded: bool) -> None:
    """#557: an edit adds a `u` beside the one in the header's `ifdef arm; the
    stored rows then come in another order than a build's."""
    top = 'module top (input logic a, b);\n`ifdef X\n{x}`else\n`include "arm.svh"\n`endif\n'
    top += "  sub v (.a(b));\nendmodule\n"
    (tmp_path / "sub.sv").write_text("module sub (input logic a);\nendmodule\n")
    (tmp_path / "arm.svh").write_text("sub u (.a(a));\n")
    (tmp_path / "top.sv").write_text(top.format(x=""))
    run_build(tmp_path)
    (tmp_path / "top.sv").write_text(top.format(x="  sub u (.a(b));\n"))
    run_update(tmp_path, options=BuildOptions(bounded_link=bounded))
    db = default_db_path(tmp_path)
    updated = json.loads(SqliteStore(db).load_summary("subsystems") or "null")
    run_build(tmp_path)
    built = json.loads(SqliteStore(db).load_summary("subsystems") or "null")
    assert updated == built
    assert sorted(_by_id(built)) == ["top/u", "top/u#top.sv::instance:top.u", "top/v"]


# -- #498: like-named tops that share a header with an instance -----------------------

_LIKE_TOPS = {
    "tops": 2,
    "subsystems": ["top@a.sv/w", "top@b.sv/v", "top@b.sv/w"],
    "relations": [["top@b.sv/v", "top@b.sv/w", "connected"]],
}

#: Builds the tree given, prints the SQL and the NetworkX summary, the stored one
#: and the NetworkX one with every list and mapping of its facts read shuffled.
_SUMMARIES = """
import json, random, sqlite3, sys
from pathlib import Path
from hdl_kgraph.graph import subsystems
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.subsystems_sql import subsystem_summary_sql
run_build(Path(sys.argv[1]))
db = default_db_path(Path(sys.argv[1]))
graph, _files, _meta = SqliteStore(db).load()
facts = subsystems.facts_from_graph(graph)
for name, value in vars(facts).items():
    if isinstance(value, list):
        random.shuffle(value)
    elif isinstance(value, dict):
        setattr(facts, name, dict(random.sample(list(value.items()), len(value))))
with sqlite3.connect(db) as conn:
    sql = subsystem_summary_sql(conn)
stored = json.loads(SqliteStore(db).load_summary("subsystems"))
print(json.dumps([stored, sql, subsystems.subsystem_summary(graph), subsystems.summarize(facts)]))
"""


def _condensed(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "tops": payload["top_count"],
        "subsystems": [s["id"] for s in payload["subsystems"]],
        "relations": [[r["a"], r["b"], r["kind"]] for r in payload["relations"]],
    }


@pytest.mark.parametrize("name", ["subsystems_like_tops", "preproc_midline"])
def test_like_named_tops_under_several_hash_seeds(
    tmp_path: Path, fixtures_dir: Path, name: str
) -> None:
    """#498: which of the tops had the header's instance was by the seed in a
    build, and one of them only in SQL."""
    seen = set()
    for seed in ("0", "1", "2", "3"):
        root = tmp_path / seed
        shutil.copytree(fixtures_dir / name, root)
        run = subprocess.run(
            [sys.executable, "-c", _SUMMARIES, str(root)],
            env=os.environ | {"PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        )
        payloads = json.loads(run.stdout)
        seen |= {json.dumps(payload) for payload in payloads}
        if name == "subsystems_like_tops":
            assert _condensed(payloads[0]) == _LIKE_TOPS
    assert len(seen) == 1


@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
@pytest.mark.parametrize(
    ("name", "edited", "text"),
    [
        ("subsystems_like_tops", "z.sv", "module z;\nendmodule\n// c\n"),
        ("subsystems_like_tops", "body.svh", "sub w (.a(a));\nsub x (.a(a));\n"),
        ("subsystems_like_tops", "body.svh", ""),
        ("preproc_midline", "cdc_body.svh", ""),
        ("preproc_midline", "def.sv", None),
    ],
    ids=["unrelated", "header-instance", "header-emptied", "midline-header", "midline-file"],
)
def test_like_named_tops_after_an_update(
    tmp_path: Path, fixtures_dir: Path, name: str, edited: str, text: str | None, bounded: bool
) -> None:
    """#498: the summaries, this one included, are those of a fresh build."""
    root, file = tmp_path / "p", tmp_path / "p" / edited
    shutil.copytree(fixtures_dir / name, root)
    run_build(root)
    file.write_text(file.read_text() + "// c\n" if text is None else text)
    assert run_update(root, options=BuildOptions(bounded_link=bounded)).full_rebuild_reason is None

    def summaries() -> list[tuple[str, str]]:
        with contextlib.closing(sqlite3.connect(default_db_path(root))) as conn:
            return conn.execute("SELECT name, payload FROM summaries ORDER BY name").fetchall()

    updated = summaries()
    run_build(root)
    assert updated == summaries()
    if edited == "z.sv":
        assert _condensed(json.loads(dict(updated)["subsystems"])) == _LIKE_TOPS


# -- parity: NetworkX (build) == SQL (fallback / bounded update) ---------------------

_FIXTURE_SETS = [
    ["subsystems.sv"],
    ["two_clock_cdc.sv", "dataflow.sv", "dataflow.vhd"],
    ["multi_instance_clock.sv", "shared_leaf_clock.sv"],
    ["uses_dup.sv", "dup_leaf_a.sv", "dup_leaf_b.sv"],
    ["vhdl_top.vhd", "alu.vhd", "util_pkg.vhd", "cfg_override.vhd"],
    ["wildcard_conn.sv", "param_generate.sv", "vhdl_for_generate.vhd", "missing_child.sv"],
    ["protocols/apb_bridge.sv", "protocols/axil_master.sv", "protocols/axil_slave.sv"],
    # #201: shared nets classified by the resolved clock / reset views.
    ["subsystems_pad_buffers.sv", "multi_top_tied_resets.sv", "reset_assign_cond.sv"],
    ["cdc_multi_top.sv", "multi_instance_reset.sv", "clock_assign_alias.sv"],
    # #557: an instance in a header that like-named tops share.
    [
        "subsystems_shared_header/like_a.sv",
        "subsystems_shared_header/like_b.sv",
        "subsystems_shared_header/like_c.sv",
        "subsystems_shared_header/shared_w.svh",
    ],
    # #498: whole directories, with several such headers.
    ["subsystems_like_tops"],
    ["preproc_midline"],
]


@pytest.mark.parametrize("names", _FIXTURE_SETS, ids=lambda n: "+".join(n))
def test_sql_matches_networkx(tmp_path: Path, fixtures_dir: Path, names: list[str]) -> None:
    for name in names:
        source = fixtures_dir / name
        for file in source.iterdir() if source.is_dir() else [source]:
            shutil.copy(file, tmp_path / file.name)
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    oracle = subsystems.subsystem_summary(graph)
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        sql = subsystem_summary_sql(conn)
    assert json.dumps(sql) == json.dumps(oracle)  # byte-identical, order included
    assert json.loads(SqliteStore(db).load_summary("subsystems") or "null") == oracle


def test_graphquery_falls_back_to_sql(tmp_path: Path, project: Path) -> None:
    root = tmp_path / "copy"
    shutil.copytree(project, root)
    db = default_db_path(root)
    persisted = GraphQuery(db).subsystems()
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("DELETE FROM summaries WHERE name = 'subsystems'")
    conn.close()
    assert SqliteStore(db).load_summary("subsystems") is None
    assert GraphQuery(db).subsystems() == persisted


@pytest.mark.parametrize("bounded", [False, True], ids=["inmem", "bounded"])
def test_update_matches_full_build(tmp_path: Path, fixtures_dir: Path, bounded: bool) -> None:
    shutil.copy(fixtures_dir / "subsystems.sv", tmp_path / "subsystems.sv")
    (tmp_path / "extra.sv").write_text("module extra(input logic clk);\nendmodule\n")
    run_build(tmp_path)
    # Hang a new subsystem off the top's clock, and give the debug unit a child.
    top = tmp_path / "subsystems.sv"
    top.write_text(
        top.read_text()
        .replace("  irq_mon u_mon (.*);", "  irq_mon u_mon (.*);\n  extra u_extra (.clk(clk));")
        .replace(
            "  always_ff @(posedge dbg_clk) dbg_o <= ~dbg_o;",
            "  always_ff @(posedge dbg_clk) dbg_o <= ~dbg_o;\n  extra u_x (.clk(dbg_clk));",
        )
    )
    run_update(tmp_path, options=BuildOptions(bounded_link=bounded))
    db = default_db_path(tmp_path)
    incremental = SqliteStore(db).load_summary("subsystems")
    run_build(tmp_path)
    full = SqliteStore(db).load_summary("subsystems")
    assert incremental is not None and incremental == full
    payload = json.loads(full)
    subs = _by_id(payload)
    assert "soc_top/u_extra" in subs
    assert subs["soc_top/u_dbg"]["instance_count"] == 1
    assert _rel(payload, "u_cpu", "u_extra", "shared_clock") is not None


# -- read surfaces -------------------------------------------------------------------


def test_reads_never_load_the_whole_graph(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(self: Any) -> Any:
        raise AssertionError("subsystem reads must not call SqliteStore.load()")

    root = tmp_path / "copy"
    shutil.copytree(project, root)
    db = default_db_path(root)
    monkeypatch.setattr(sqlite_store_module.SqliteStore, "load", boom)
    q = GraphQuery(db)
    q.subsystems()
    q.subsystems_page()
    q.mental_model()
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("DELETE FROM summaries WHERE name = 'subsystems'")
    conn.close()
    assert q.subsystems()["subsystem_count"] == 5  # the SQL fallback, still no load


def test_page_envelope(db: Path) -> None:
    page = GraphQuery(db).subsystems_page(limit=2, offset=0)
    assert (page["total"], page["offset"], page["count"], page["truncated"]) == (5, 0, 2, True)
    assert [s["id"] for s in page["items"]] == ["soc_top/u_cpu", "soc_top/u_dbg"]
    assert page["subsystem_count"] == 5 and page["relation_count"] == 10
    ids = {"soc_top/u_cpu", "soc_top/u_dbg"}
    assert page["relations"]["items"]
    assert all(r["a"] in ids or r["b"] in ids for r in page["relations"]["items"])
    last = GraphQuery(db).subsystems_page(limit=2, offset=4)
    assert [s["id"] for s in last["items"]] == ["soc_top/u_mon"]
    assert last["truncated"] is False


def test_mcp_tool(db: Path) -> None:
    from fastmcp import Client

    from hdl_kgraph.mcp.server import create_server

    async def go() -> Any:
        async with Client(create_server(db)) as client:
            return (await client.call_tool("subsystems", {"limit": 3, "offset": 1})).data

    assert asyncio.run(go()) == GraphQuery(db).subsystems_page(3, 1)


def test_tools_cli_mirrors_query(db: Path) -> None:
    result = CliRunner().invoke(
        main, ["tools", "subsystems", "--db", str(db), "--limit", "3", "--offset", "1"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == GraphQuery(db).subsystems_page(3, 1)


def test_query_cli_text_and_json(db: Path) -> None:
    text = CliRunner().invoke(main, ["query", "subsystems", "--db", str(db)])
    assert text.exit_code == 0, text.output
    assert "soc_top/u_cpu" in text.output
    assert "units=2 instances=2 depth=1" in text.output
    assert "soc_top/u_cpu -- soc_top/u_dma  connected x1 [1.0]  via irq" in text.output
    as_json = CliRunner().invoke(main, ["query", "subsystems", "--db", str(db), "--json"])
    assert as_json.exit_code == 0, as_json.output
    assert json.loads(as_json.output) == GraphQuery(db).subsystems()


def test_mental_model_section(db: Path) -> None:
    bundle = GraphQuery(db).mental_model(max_items=2)
    section = bundle["subsystems"]
    assert section["subsystem_count"] == 5
    assert section["relation_count"] == 10
    assert section["relations_by_kind"]["shared_protocol"] == 1
    items = section["subsystems"]["items"]
    assert section["subsystems"]["truncated"] is True and len(items) == 2
    assert items[0]["id"] == "soc_top/u_cpu"  # the largest sub-tree first
    assert section["top_relations"]["count"] == 2
    assert any("subsystems()" in step for step in bundle["next"])


def test_mental_model_text_line(db: Path) -> None:
    result = CliRunner().invoke(main, ["mental-model", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "subsystems: 5, 10 relation(s)" in result.output
