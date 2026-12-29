"""Byte-identity gate for database merge (#131).

``merge(build(P0), build(P1), …)`` over partitions of a tree built with the
same ``--root`` must produce a graph whose signature equals a monolithic
``build`` of the whole tree. Mirrors ``test_incremental_equivalence.py``: the
``_signature`` helper is the ordered (nodes, edges) tuple used for byte-identity.

Plus the surrounding contract: cross-partition resolution at the right
confidence, overlap dedup + conflict policy, stub convergence, order
independence, the merged-DB update refusal, enriched/schema/codec gating, and
the VHDL library/filelist boundary (the corner that fails first if FILELIST /
``library`` adapter IRs are not reconstructed).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import networkx as nx
import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.merge import (
    MERGED_SENTINEL_PREFIX,
    MergeError,
    OnConflict,
    _AdapterUnion,
    run_merge,
)
from hdl_kgraph.pipeline import run_build, run_update
from hdl_kgraph.schema import Language, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore


def _signature(graph) -> tuple[list, list]:
    """A fully-ordered (nodes, edges) signature for byte-identity comparison."""
    nodes = sorted(
        (
            node_id,
            data["kind"].value,
            data["name"],
            data.get("qualified_name", ""),
            data.get("file", ""),
            tuple(data.get("line_span", (0, 0))),
            data["language"].value,
            json.dumps(data["attrs"], sort_keys=True),
        )
        for node_id, data in graph.nodes(data=True)
    )
    edges = sorted(
        (u, v, d["kind"].value, d["confidence"], json.dumps(d["attrs"], sort_keys=True))
        for u, v, d in graph.edges(data=True)
    )
    return nodes, edges


def _graph(db: Path):
    graph, _, _ = SqliteStore(db).load()
    return graph


def _write_design(root: Path) -> None:
    """a; b instantiates a; c instantiates a and b (cross-references)."""
    (root / "a.sv").write_text("module a(input logic x);\nendmodule\n")
    (root / "b.sv").write_text("module b(input logic x);\n  a u_a(.x(x));\nendmodule\n")
    (root / "c.sv").write_text(
        "module c(input logic x);\n  a u_a(.x(x));\n  b u_b(.x(x));\nendmodule\n"
    )


def _build_partitions(root: Path) -> tuple[Path, Path, Path]:
    """Build P0={a,c}, P1={b} and a monolithic DB, all under the same root."""
    db0, db1, mono = root / "p0.db", root / "p1.db", root / "mono.db"
    run_build(root, db_path=db0, options=BuildOptions(sources=["a.sv", "c.sv"]))
    run_build(root, db_path=db1, options=BuildOptions(sources=["b.sv"]))
    run_build(root, db_path=mono)
    return db0, db1, mono


# -- headline equivalence -----------------------------------------------------


def test_headline_equivalence(tmp_path: Path) -> None:
    _write_design(tmp_path)
    db0, db1, mono = _build_partitions(tmp_path)
    out = tmp_path / "out.db"
    run_merge([db0, db1], out)

    merged_nodes, merged_edges = _signature(_graph(out))
    full_nodes, full_edges = _signature(_graph(mono))
    assert merged_nodes == full_nodes
    assert merged_edges == full_edges


def test_merged_options_hash_is_sentinel(tmp_path: Path) -> None:
    _write_design(tmp_path)
    db0, db1, _ = _build_partitions(tmp_path)
    out = tmp_path / "out.db"
    run_merge([db0, db1], out)
    _, _, meta = SqliteStore(out).load()
    assert meta["options_hash"].startswith(MERGED_SENTINEL_PREFIX)


# -- cross-partition resolution + confidence ----------------------------------


def test_cross_partition_resolution_confidence(tmp_path: Path) -> None:
    _write_design(tmp_path)
    db0, db1, mono = _build_partitions(tmp_path)
    out = tmp_path / "out.db"
    run_merge([db0, db1], out)
    merged = _graph(out)

    module_a = "a.sv::module:a"
    assert module_a in merged.nodes
    assert not merged.nodes[module_a]["attrs"].get("unresolved")
    # b (P1) instantiates a (P0): a resolved cross-partition unique match (0.8).
    inst_edges = [
        d
        for _, dst, d in merged.edges(data=True)
        if dst == module_a and d["kind"].value == "instantiates"
    ]
    assert inst_edges, "expected INSTANTIATES edges into module a"
    assert all(d["confidence"] == 0.8 for d in inst_edges)
    # Same edges, same confidence as the monolithic build.
    full = _graph(mono)
    full_inst = sorted(
        (u, v, d["confidence"])
        for u, v, d in full.edges(data=True)
        if v == module_a and d["kind"].value == "instantiates"
    )
    merged_inst = sorted(
        (u, v, d["confidence"])
        for u, v, d in merged.edges(data=True)
        if v == module_a and d["kind"].value == "instantiates"
    )
    assert merged_inst == full_inst


# -- overlap dedup + conflict policy ------------------------------------------


def test_a_primitive_of_another_partition(tmp_path: Path, fixtures_dir: Path) -> None:
    """#629: the library in one block, its instances in the other."""
    for path in (fixtures_dir / "primitives").iterdir():
        (tmp_path / path.name).write_text(path.read_text())
    db0, db1, mono = (tmp_path / name for name in ("p0.db", "p1.db", "mono.db"))
    run_build(tmp_path, db_path=db0, options=BuildOptions(sources=["cells.v"]))
    run_build(tmp_path, db_path=db1, options=BuildOptions(sources=["top.v"]))
    run_build(tmp_path, db_path=mono)
    for sources in ([db0, db1], [db1, db0]):
        out = tmp_path / "out.db"
        run_merge(sources, out)
        assert _signature(_graph(out)) == _signature(_graph(mono))
        assert SqliteStore(out).load_summary("clock_domains") == SqliteStore(mono).load_summary(
            "clock_domains"
        )


def test_overlap_dedup_same_hash(tmp_path: Path) -> None:
    """A file present in both partitions with identical content dedups cleanly."""
    _write_design(tmp_path)
    db0, db1, mono = _build_partitions(tmp_path)
    # Rebuild db1 to also include a.sv (identical content to db0's a.sv).
    run_build(tmp_path, db_path=db1, options=BuildOptions(sources=["a.sv", "b.sv"]))
    out = tmp_path / "out.db"
    report = run_merge([db0, db1], out)
    assert report.conflicts_resolved == []
    assert _signature(_graph(out)) == _signature(_graph(mono))


def _build_two_versions(root: Path) -> tuple[Path, Path]:
    """Two DBs under the same root holding different content for a.sv."""
    db_first, db_second = root / "first.db", root / "second.db"
    (root / "a.sv").write_text("module a(input logic x);\nendmodule\n")
    run_build(root, db_path=db_first, options=BuildOptions(sources=["a.sv"]))
    (root / "a.sv").write_text("module a(input logic x);\n  wire extra;\nendmodule\n")
    run_build(root, db_path=db_second, options=BuildOptions(sources=["a.sv"]))
    return db_first, db_second


def test_conflict_error(tmp_path: Path) -> None:
    db_first, db_second = _build_two_versions(tmp_path)
    out = tmp_path / "out.db"
    with pytest.raises(MergeError, match="a.sv"):
        run_merge([db_first, db_second], out, OnConflict.ERROR)


def test_conflict_first_keeps_earlier(tmp_path: Path) -> None:
    db_first, db_second = _build_two_versions(tmp_path)
    # A reference monolithic build of the *first* version.
    (tmp_path / "a.sv").write_text("module a(input logic x);\nendmodule\n")
    ref = tmp_path / "ref_first.db"
    run_build(tmp_path, db_path=ref, options=BuildOptions(sources=["a.sv"]))

    out = tmp_path / "out.db"
    report = run_merge([db_first, db_second], out, OnConflict.FIRST)
    assert any("a.sv" in note for note in report.conflicts_resolved)
    assert _signature(_graph(out)) == _signature(_graph(ref))


def test_conflict_last_keeps_later(tmp_path: Path) -> None:
    db_first, db_second = _build_two_versions(tmp_path)
    # The current a.sv on disk is already the *second* version.
    ref = tmp_path / "ref_last.db"
    run_build(tmp_path, db_path=ref, options=BuildOptions(sources=["a.sv"]))

    out = tmp_path / "out.db"
    report = run_merge([db_first, db_second], out, OnConflict.LAST)
    assert any("a.sv" in note for note in report.conflicts_resolved)
    assert _signature(_graph(out)) == _signature(_graph(ref))


# -- stub convergence ---------------------------------------------------------


def test_stub_convergence_across_partitions(tmp_path: Path) -> None:
    """An undefined module referenced from both partitions shares one stub."""
    (tmp_path / "a.sv").write_text("module a(input logic x);\n  ghost u_g();\nendmodule\n")
    (tmp_path / "b.sv").write_text("module b(input logic x);\n  ghost u_g();\nendmodule\n")
    db0, db1 = tmp_path / "p0.db", tmp_path / "p1.db"
    run_build(tmp_path, db_path=db0, options=BuildOptions(sources=["a.sv"]))
    run_build(tmp_path, db_path=db1, options=BuildOptions(sources=["b.sv"]))
    out = tmp_path / "out.db"
    run_merge([db0, db1], out)
    merged = _graph(out)

    stub = "unresolved:module:ghost"
    assert stub in merged.nodes
    assert sum(1 for n in merged.nodes if n == stub) == 1
    referrers = {u for u, v, d in merged.edges(data=True) if v == stub}
    assert len(referrers) == 2  # both a's and b's instance reach the one stub


# -- order independence -------------------------------------------------------


def test_order_independence(tmp_path: Path) -> None:
    _write_design(tmp_path)
    db0, db1, _ = _build_partitions(tmp_path)
    out_ab, out_ba = tmp_path / "ab.db", tmp_path / "ba.db"
    run_merge([db0, db1], out_ab)
    run_merge([db1, db0], out_ba)
    assert _signature(_graph(out_ab)) == _signature(_graph(out_ba))


# -- merged DB refuses update -------------------------------------------------


def test_merged_db_refuses_update(tmp_path: Path) -> None:
    _write_design(tmp_path)
    db0, db1, _ = _build_partitions(tmp_path)
    out = tmp_path / "out.db"
    run_merge([db0, db1], out)
    report = run_update(tmp_path, db_path=out)
    assert report.full_rebuild_reason is not None
    assert "merge" in report.full_rebuild_reason


# -- gating: enriched / schema / codec ----------------------------------------


def _exec(db: Path, sql: str, params: tuple = ()) -> None:
    conn = sqlite3.connect(db)
    try:
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def test_enriched_source_refused(tmp_path: Path) -> None:
    _write_design(tmp_path)
    db0, db1, _ = _build_partitions(tmp_path)
    # Simulate an enriched build: a recorded discrepancy.
    _exec(
        db0,
        "INSERT INTO discrepancies (kind, backend, detail) VALUES (?, ?, ?)",
        ("instance_count", "slang", "elaboration disagreed"),
    )
    out = tmp_path / "out.db"
    with pytest.raises(MergeError, match="enriched"):
        run_merge([db0, db1], out)


def test_codec_version_gate(tmp_path: Path) -> None:
    _write_design(tmp_path)
    db0, db1, _ = _build_partitions(tmp_path)
    _exec(db0, "UPDATE meta SET value = '999' WHERE key = 'ir_codec_version'")
    out = tmp_path / "out.db"
    with pytest.raises(MergeError, match="IR codec version"):
        run_merge([db0, db1], out)


def test_schema_version_gate(tmp_path: Path) -> None:
    _write_design(tmp_path)
    db0, db1, _ = _build_partitions(tmp_path)
    _exec(db0, "UPDATE meta SET value = '999' WHERE key = 'schema_version'")
    out = tmp_path / "out.db"
    with pytest.raises(MergeError, match="schema version"):
        run_merge([db0, db1], out)


def test_root_mismatch_refused(tmp_path: Path) -> None:
    a = tmp_path / "blockA"
    b = tmp_path / "blockB"
    a.mkdir()
    b.mkdir()
    (a / "a.sv").write_text("module a; endmodule\n")
    (b / "b.sv").write_text("module b; endmodule\n")
    db0, db1 = tmp_path / "p0.db", tmp_path / "p1.db"
    run_build(a, db_path=db0)
    run_build(b, db_path=db1)
    with pytest.raises(MergeError, match="root mismatch"):
        run_merge([db0, db1], tmp_path / "out.db")


# -- VHDL library / filelist boundary -----------------------------------------


def _write_vhdl(root: Path) -> None:
    (root / "pkg.vhd").write_text(
        "library ieee;\npackage mypkg is\n  constant K : integer := 4;\nend package;\n"
    )
    (root / "ent.vhd").write_text(
        "library work;\nuse work.mypkg.all;\n"
        "entity ent is end entity;\n"
        "architecture rtl of ent is begin end architecture;\n"
    )


def test_vhdl_filelist_boundary_equivalence(tmp_path: Path) -> None:
    """FILELIST and VHDL LIBRARY adapter nodes survive a merge byte-identically."""
    _write_vhdl(tmp_path)
    (tmp_path / "f0.f").write_text("pkg.vhd\n")
    (tmp_path / "f1.f").write_text("ent.vhd\n")
    db0, db1, mono = tmp_path / "p0.db", tmp_path / "p1.db", tmp_path / "mono.db"
    run_build(tmp_path, db_path=db0, options=BuildOptions(filelists=[tmp_path / "f0.f"]))
    run_build(tmp_path, db_path=db1, options=BuildOptions(filelists=[tmp_path / "f1.f"]))
    # The monolithic comparison build uses the *same* two filelists, so both
    # sides carry the same pair of FILELIST nodes.
    run_build(
        tmp_path,
        db_path=mono,
        options=BuildOptions(filelists=[tmp_path / "f0.f", tmp_path / "f1.f"]),
    )
    out = tmp_path / "out.db"
    run_merge([db0, db1], out)

    merged = _graph(out)
    # The adapter nodes are present (the trap-2 corner).
    assert any(d["kind"].value == "filelist" for _, d in merged.nodes(data=True))
    assert any(d["kind"].value == "library" for _, d in merged.nodes(data=True))
    assert _signature(merged) == _signature(_graph(mono))


def test_vhdl_filelist_divergent_inputs_refused(tmp_path: Path) -> None:
    """Two sources sharing a filelist relpath but with divergent content (here a
    differing ``+define``, which also changes the FILELIST node's attrs) are an
    inconsistent-inputs conflict and are refused under the same root."""
    _write_vhdl(tmp_path)
    db0, db1 = tmp_path / "p0.db", tmp_path / "p1.db"
    fl = tmp_path / "f.f"
    fl.write_text("+define+FOO=1\npkg.vhd\n")
    run_build(tmp_path, db_path=db0, options=BuildOptions(filelists=[fl]))
    fl.write_text("+define+FOO=2\npkg.vhd\n")
    run_build(tmp_path, db_path=db1, options=BuildOptions(filelists=[fl]))
    with pytest.raises(MergeError, match="f.f"):
        run_merge([db0, db1], tmp_path / "out.db")


def _adapter_filelist_graph(defines: dict[str, str]) -> nx.MultiDiGraph:
    graph = nx.MultiDiGraph()
    graph.add_node(
        "filelist:f.f",
        kind=NodeKind.FILELIST,
        name="f.f",
        qualified_name="f.f",
        file="f.f",
        line_span=(0, 0),
        language=Language.UNKNOWN,
        attrs={"defines": defines},
    )
    return graph


def test_adapter_union_rejects_divergent_node_attrs() -> None:
    """The adapter guard: one FILELIST id with different attrs across sources."""
    union = _AdapterUnion()
    union.absorb(_adapter_filelist_graph({"FOO": "1"}), Path("a.db"))
    with pytest.raises(MergeError, match="conflicting filelist"):
        union.absorb(_adapter_filelist_graph({"FOO": "2"}), Path("b.db"))


# -- #263: the [build] top / [cdc] static / same_clock settings ---------------

_PLL_SV = "same_clock_pll/pll_stub_soc.sv"
_PLL_GROUP = ["clk_i", "u_pll_sub/ref_clk_o", "u_pll_sub/core_clk"]
_CDC_META = ("top", "cdc_static", "cdc_same_clock", "cdc_async_groups", "cdc_reset_reads")


def _pll_root(tmp_path: Path, fixtures_dir: Path) -> Path:
    root = tmp_path / "pll"
    root.mkdir()
    (root / "pll_stub_soc.sv").write_text((fixtures_dir / _PLL_SV).read_text())
    return root


def _clock_payload(db: Path) -> dict:
    payload = SqliteStore(db).load_summary("clock_domains")
    assert payload is not None
    return json.loads(payload)


def _cdc_meta(db: Path) -> dict[str, str | None]:
    meta = SqliteStore(db).load_meta()
    return {key: meta.get(key) for key in _CDC_META}


def _sql_clock_payload(db: Path) -> dict:
    """The SQL fallback's clock summary, from the database's meta alone."""
    from hdl_kgraph.storage.summaries import clock_summary_sql

    with sqlite3.connect(db) as conn:
        return clock_summary_sql(conn)


def test_merge_keeps_the_sources_cdc_settings(tmp_path: Path, fixtures_dir: Path) -> None:
    """The issue's repro: a merge of one database built with a `same_clock`
    group reports what the build did (1 suspect, 5 suppressed), not the 6
    suspects of a summary computed without it, and its meta lets the SQL
    fallback recompute the same payload."""
    root = _pll_root(tmp_path, fixtures_dir)
    src, out = tmp_path / "a.db", tmp_path / "out.db"
    run_build(root, db_path=src, options=BuildOptions(same_clock=[_PLL_GROUP]))
    report = run_merge([src], out)

    assert not report.warnings
    built = _clock_payload(src)
    assert (built["cdc_suspect_count"], built["same_clock_suppressed_count"]) == (1, 5)
    assert _clock_payload(out) == built
    for name in ("power_domains", "protocols", "subsystems", "uvm_topology"):
        assert SqliteStore(out).load_summary(name) == SqliteStore(src).load_summary(name)
    assert _cdc_meta(out) == _cdc_meta(src)
    assert _sql_clock_payload(out) == built


def test_merge_unions_differing_cdc_settings(tmp_path: Path, fixtures_dir: Path) -> None:
    """Sources built with different `[cdc]` settings: the merged database
    uses the union of the `static` patterns and of the `same_clock` groups
    (groups sharing `clk_i` are one domain), the payload a monolithic build
    with the combined config reports, with no warning."""
    root = _pll_root(tmp_path, fixtures_dir)
    db0, db1, mono, out = (tmp_path / n for n in ("p0.db", "p1.db", "mono.db", "out.db"))
    run_build(
        root, db_path=db0, options=BuildOptions(same_clock=[["clk_i", "u_pll_sub/ref_clk_o"]])
    )
    run_build(
        root,
        db_path=db1,
        options=BuildOptions(same_clock=[["u_pll_sub/core_clk", "clk_i"]], static=["scan_mode_i"]),
    )
    run_build(
        root,
        db_path=mono,
        options=BuildOptions(
            same_clock=[["clk_i", "u_pll_sub/core_clk"], ["clk_i", "u_pll_sub/ref_clk_o"]],
            static=["scan_mode_i"],
        ),
    )
    report = run_merge([db0, db1], out)

    assert not report.warnings
    assert _cdc_meta(out) == _cdc_meta(mono)
    assert _clock_payload(out) == _clock_payload(mono)
    assert _clock_payload(out)["cdc_suspect_count"] == 1
    assert _sql_clock_payload(out) == _clock_payload(mono)


def test_merge_warns_when_the_sources_tops_differ(tmp_path: Path, fixtures_dir: Path) -> None:
    """A top is a whole-design choice: differing tops are unioned, with a
    warning naming each source's tops."""
    root = _pll_root(tmp_path, fixtures_dir)
    db0, db1, out = tmp_path / "p0.db", tmp_path / "p1.db", tmp_path / "out.db"
    run_build(root, db_path=db0, options=BuildOptions(top=["sp_soc"]))
    run_build(root, db_path=db1, options=BuildOptions(top=["sp_pll_subsystem"]))
    report = run_merge([db0, db1], out)

    assert len(report.warnings) == 1
    assert "different [build] top" in report.warnings[0]
    assert "['sp_pll_subsystem', 'sp_soc']" in report.warnings[0]
    assert json.loads(SqliteStore(out).load_meta()["top"]) == ["sp_pll_subsystem", "sp_soc"]


def test_merge_reports_unmatched_cdc_names(tmp_path: Path, fixtures_dir: Path) -> None:
    """The #254 warnings: a combined name that matches no net is reported by
    merge as by build."""
    root = _pll_root(tmp_path, fixtures_dir)
    src, out = tmp_path / "a.db", tmp_path / "out.db"
    built = run_build(root, db_path=src, options=BuildOptions(static=["scan_mod_i"]))
    report = run_merge([src], out)

    assert any("scan_mod_i" in w for w in built.warnings)
    assert [w for w in report.warnings if "scan_mod_i" in w] == [
        w for w in built.warnings if "scan_mod_i" in w
    ]


def test_merge_ignores_unreadable_cdc_meta(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _pll_root(tmp_path, fixtures_dir)
    src, out = tmp_path / "a.db", tmp_path / "out.db"
    run_build(root, db_path=src)
    _exec(src, "UPDATE meta SET value = ? WHERE key = 'cdc_static'", ("not json",))
    report = run_merge([src], out)

    assert report.warnings == [f"{src}: unreadable 'cdc_static' meta 'not json'; ignored"]
    assert SqliteStore(out).load_meta()["cdc_static"] == "[]"


def test_merge_config_overrides_the_sources(tmp_path: Path, fixtures_dir: Path) -> None:
    """`merge --config` takes top / static / same_clock from the file instead
    of the sources: here a plain build merged with the PLL group matches the
    build that had it."""
    from click.testing import CliRunner

    from hdl_kgraph.cli.main import main

    root = _pll_root(tmp_path, fixtures_dir)
    plain, grouped, out = tmp_path / "plain.db", tmp_path / "grouped.db", tmp_path / "out.db"
    run_build(root, db_path=plain, options=BuildOptions(static=["scan_mode_i"]))
    run_build(root, db_path=grouped, options=BuildOptions(same_clock=[_PLL_GROUP]))
    config = tmp_path / "merge.toml"
    config.write_text(
        '[cdc]\nsame_clock = [["clk_i", "u_pll_sub/ref_clk_o", "u_pll_sub/core_clk"]]\n'
    )

    result = CliRunner().invoke(
        main, ["merge", str(plain), "--db", str(out), "--config", str(config)]
    )

    assert result.exit_code == 0, result.output
    assert _cdc_meta(out) == _cdc_meta(grouped)
    assert _clock_payload(out) == _clock_payload(grouped)


# -- #331: the link step gets the configured tops ------------------------------

_TOPS_DIR = "merge_tops"
_TCK_EDGE = ("t.sv::process:top.always@4", "t.sv::port:top.tck")


def _tops_root(tmp_path: Path, fixtures_dir: Path, *, other: bool = False) -> Path:
    """The #331 repro: `top`'s `tck` is clocked by a `create_clock` under a
    `get_ports -quiet tck` guard, which holds only when `top` is a configured
    top (the hierarchy root is `tb`, which has no ports). With *other*, an
    unrelated `other` module adds a second hierarchy root."""
    root = tmp_path / "tops"
    root.mkdir()
    for name in ("t.sv", "c.sdc"):
        (root / name).write_text((fixtures_dir / _TOPS_DIR / name).read_text())
    if other:
        (root / "o.sv").write_text("module other(input logic x);\nendmodule\n")
    return root


def _tck_evidence(db: Path) -> tuple[float, str]:
    graph = _graph(db)
    (data,) = [
        d
        for u, v, d in graph.edges(data=True)
        if (u, v) == _TCK_EDGE and d["kind"].value == "clocked_by"
    ]
    return data["confidence"], data["attrs"]["evidence"]


def _tck_min_confidence(db: Path) -> float:
    (domain,) = [d for d in _clock_payload(db)["domains"] if d["clock"] == "tck"]
    return domain["min_confidence"]


def _assert_same_db(merged: Path, built: Path) -> None:
    """The merged database is the build: graph, every summary, the CDC meta
    and the SQL fallback's clock payload."""
    assert _signature(_graph(merged)) == _signature(_graph(built))
    for name in ("clock_domains", "power_domains", "protocols", "subsystems", "uvm_topology"):
        assert SqliteStore(merged).load_summary(name) == SqliteStore(built).load_summary(name)
    assert _cdc_meta(merged) == _cdc_meta(built)
    assert _sql_clock_payload(merged) == _clock_payload(built)


#: The build warning for the fixture's two-edge process (#631).
_UNCLEAR = (
    "1 process(es) have no clear clock: t.sv:4 (tck or trst). Crossings into or out of them "
    "can be missing; in SystemVerilog the clock is the one edge the body does not read, in "
    "VHDL the one rising_edge, or 'event with a level, tests"
)


def test_merge_links_with_the_configured_tops(tmp_path: Path, fixtures_dir: Path) -> None:
    """The issue's repro: a merge of a database built with `[build] top`
    upgrades the guarded `create_clock`'s CLOCKED_BY edge as the build did,
    so the stored `clock_domains` payload matches too."""
    root = _tops_root(tmp_path, fixtures_dir)
    src, out = tmp_path / "single.db", tmp_path / "merged.db"
    built = run_build(root, db_path=src, options=BuildOptions(top=["top"]))
    report = run_merge([src], out)

    assert report.warnings == built.warnings == [_UNCLEAR]
    assert _tck_evidence(src) == (1.0, "sdc_create_clock")
    assert _tck_min_confidence(src) == 1.0
    assert _tck_evidence(out) == (1.0, "sdc_create_clock")
    assert _tck_min_confidence(out) == 1.0
    _assert_same_db(out, src)


def test_merge_without_tops_is_unchanged(tmp_path: Path, fixtures_dir: Path) -> None:
    """Boundary: with no configured tops the guard fails on the hierarchy
    root `tb`, in the build and in its merge alike, with the same linker
    warnings."""
    root = _tops_root(tmp_path, fixtures_dir)
    src, out = tmp_path / "single.db", tmp_path / "merged.db"
    built = run_build(root, db_path=src)
    report = run_merge([src], out)

    assert (
        report.warnings
        == built.warnings
        == [
            "SDC clock 'ca' object 'clk_a' (c.sdc:1): get_ports matches no top-level port, "
            "only a port of top; the clock is applied to it",
            "SDC guard get_ports -quiet 'tck' (c.sdc:2) matches no top-level port; the SDC "
            "commands under it are not read",
            _UNCLEAR,
        ]
    )
    assert _tck_evidence(out) == (0.4, "ambiguous_sensitivity")
    assert _tck_min_confidence(out) == 0.4
    _assert_same_db(out, src)


def test_merge_of_partitions_links_with_the_configured_tops(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """The merge == build equivalence with a guarded `create_clock`: the
    design and its SDC built as two partitions with `[build] top` merge into
    the monolithic build."""
    root = _tops_root(tmp_path, fixtures_dir)
    db0, db1, mono, out = (tmp_path / n for n in ("p0.db", "p1.db", "mono.db", "out.db"))
    top = BuildOptions(top=["top"]).top
    run_build(root, db_path=db0, options=BuildOptions(sources=["t.sv"], top=top))
    run_build(root, db_path=db1, options=BuildOptions(sources=["c.sdc"], top=top))
    run_build(root, db_path=mono, options=BuildOptions(top=top))
    report = run_merge([db0, db1], out)

    assert report.warnings == [_UNCLEAR]
    assert _tck_evidence(out) == (1.0, "sdc_create_clock")
    _assert_same_db(out, mono)


def test_merge_links_with_the_union_of_differing_tops(tmp_path: Path, fixtures_dir: Path) -> None:
    """Two blocks with different tops: the merged tops (`other`, `top`) are
    not the hierarchy roots (`other`, `tb`), and the link uses the tops, as a
    monolithic build with both tops does. The differing-tops warning comes
    after the linker's warnings, as before."""
    root = _tops_root(tmp_path, fixtures_dir, other=True)
    db0, db1, mono, out = (tmp_path / n for n in ("p0.db", "p1.db", "mono.db", "out.db"))
    run_build(root, db_path=db0, options=BuildOptions(sources=["t.sv", "c.sdc"], top=["top"]))
    run_build(root, db_path=db1, options=BuildOptions(sources=["o.sv"], top=["other"]))
    run_build(root, db_path=mono, options=BuildOptions(top=["top", "other"]))
    report = run_merge([db0, db1], out)

    assert report.warnings == [
        f"sources were built with different [build] top ({db0}: ['top']; {db1}: ['other']); "
        "the merged summaries use their union ['other', 'top']. Pass `merge --config` to set it.",
        _UNCLEAR,
    ]
    assert _tck_evidence(out) == (1.0, "sdc_create_clock")
    _assert_same_db(out, mono)


def test_merge_config_tops_reach_the_link(tmp_path: Path, fixtures_dir: Path) -> None:
    """`merge --config` overriding the tops: a database built without tops,
    merged with `top = ["top"]`, equals the build with it (and `run_merge`'s
    *cdc* override does the same)."""
    from click.testing import CliRunner

    from hdl_kgraph.cli.main import main
    from hdl_kgraph.merge import CdcSettings

    root = _tops_root(tmp_path, fixtures_dir)
    plain, topped = tmp_path / "plain.db", tmp_path / "topped.db"
    run_build(root, db_path=plain)
    run_build(root, db_path=topped, options=BuildOptions(top=["top"]))
    config = tmp_path / "merge.toml"
    config.write_text('[build]\ntop = ["top"]\n')

    out = tmp_path / "out.db"
    result = CliRunner().invoke(
        main, ["merge", str(plain), "--db", str(out), "--config", str(config)]
    )
    assert result.exit_code == 0, result.output
    assert _tck_evidence(out) == (1.0, "sdc_create_clock")
    _assert_same_db(out, topped)

    api = tmp_path / "api.db"
    run_merge([plain], api, cdc=CdcSettings(top=["top"]))
    _assert_same_db(api, topped)


def test_merge_settings_warnings_follow_the_link_warnings(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The settings are combined before the link now, but the report keeps
    their order: the linker's warnings, then the differing-tops warning, then
    the SDC lines read from the stored summary (here: the guard holds for no
    port of the merged top `other`, as in a build with that top)."""
    import hdl_kgraph.merge as merge_mod

    link_graph = merge_mod.link_graph

    def noisy_link(irs, warnings=None, root=None, tops=()):  # type: ignore[no-untyped-def]
        assert list(tops) == ["other"]
        assert warnings is not None
        warnings.append("link warning")
        return link_graph(irs, warnings=warnings, root=root, tops=tops)

    root = _tops_root(tmp_path, fixtures_dir, other=True)
    db0, db1, mono, out = (tmp_path / n for n in ("p0.db", "p1.db", "mono.db", "out.db"))
    run_build(root, db_path=db0, options=BuildOptions(sources=["t.sv", "c.sdc"]))
    run_build(root, db_path=db1, options=BuildOptions(sources=["o.sv"], top=["other"]))
    built = run_build(root, db_path=mono, options=BuildOptions(top=["other"]))
    monkeypatch.setattr(merge_mod, "link_graph", noisy_link)
    report = run_merge([db0, db1], out)

    assert built.warnings
    assert report.warnings == [
        "link warning",
        f"sources were built with different [build] top ({db0}: []; {db1}: ['other']); "
        "the merged summaries use their union ['other']. Pass `merge --config` to set it.",
        *built.warnings,
    ]
    assert _tck_evidence(out) == (0.4, "ambiguous_sensitivity")
    _assert_same_db(out, mono)


# -- #341: a cocotb testbench's DUT follows the merged tops --------------------

_COCOTB_DIR = "merge_cocotb"
_COCOTB_TB = "test_dut.py"


def _cocotb_root(tmp_path: Path, fixtures_dir: Path) -> Path:
    """`test_dut.py` drives `en` and reads `clk` and `q` of its DUT; `dut`
    has all three, `other` only `clk`."""
    root = tmp_path / "cocotb"
    root.mkdir()
    for name in ("dut.sv", "other.sv", _COCOTB_TB):
        (root / name).write_text((fixtures_dir / _COCOTB_DIR / name).read_text())
    return root


def _cocotb_edges(db: Path) -> list[tuple[str, str]]:
    """The edges out of the cocotb test, as (kind, target qualified name)."""
    graph = _graph(db)
    return sorted(
        (d["kind"].value, graph.nodes[v]["qualified_name"])
        for u, v, d in graph.edges(data=True)
        if graph.nodes[u]["attrs"].get("is_cocotb_test")
    )


def _stored_ir(db: Path, path: str) -> str:
    return SqliteStore(db).load_units()[path].ir


def _assert_cocotb_build(merged: Path, built: Path) -> None:
    """The merged database is the build, the testbench's stored IR included."""
    _assert_same_db(merged, built)
    assert _stored_ir(merged, _COCOTB_TB) == _stored_ir(built, _COCOTB_TB)


def test_merge_retargets_cocotb_to_the_union_of_differing_tops(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """The issue's repro: the testbench's block was built with top `dut`,
    the other block with `other`; the merge links the test against both
    merged tops, as the build with both does (main kept `dut` only and lost
    the TEST_COVERS and READS edges to `other`)."""
    root = _cocotb_root(tmp_path, fixtures_dir)
    db0, db1, mono, out = (tmp_path / n for n in ("p0.db", "p1.db", "mono.db", "out.db"))
    run_build(root, db_path=db0, options=BuildOptions(sources=["dut.sv", _COCOTB_TB], top=["dut"]))
    run_build(root, db_path=db1, options=BuildOptions(sources=["other.sv"], top=["other"]))
    run_build(root, db_path=mono, options=BuildOptions(top=["dut", "other"]))
    report = run_merge([db0, db1], out)

    assert report.warnings == [
        f"sources were built with different [build] top ({db0}: ['dut']; {db1}: ['other']); "
        "the merged summaries use their union ['dut', 'other']. Pass `merge --config` to set it."
    ]
    assert _cocotb_edges(out) == [
        ("drives", "dut.en"),
        ("reads", "dut.clk"),
        ("reads", "dut.q"),
        ("reads", "other.clk"),
        ("test_covers", "dut"),
        ("test_covers", "other"),
    ]
    _assert_cocotb_build(out, mono)


def test_merge_config_tops_retarget_a_filename_dut(tmp_path: Path, fixtures_dir: Path) -> None:
    """A testbench built without tops (DUT `dut` from its filename), merged
    with `merge --config` `top = ["other"]` or the *cdc* override, covers
    `other` only, as the build with that top does."""
    from click.testing import CliRunner

    from hdl_kgraph.cli.main import main
    from hdl_kgraph.merge import CdcSettings

    root = _cocotb_root(tmp_path, fixtures_dir)
    plain, topped = tmp_path / "plain.db", tmp_path / "topped.db"
    run_build(root, db_path=plain)
    run_build(root, db_path=topped, options=BuildOptions(top=["other"]))
    assert ("test_covers", "dut") in _cocotb_edges(plain)
    config = tmp_path / "merge.toml"
    config.write_text('[build]\ntop = ["other"]\n')

    out = tmp_path / "out.db"
    result = CliRunner().invoke(
        main, ["merge", str(plain), "--db", str(out), "--config", str(config)]
    )
    assert result.exit_code == 0, result.output
    assert _cocotb_edges(out) == [("reads", "other.clk"), ("test_covers", "other")]
    _assert_cocotb_build(out, topped)

    api = tmp_path / "api.db"
    run_merge([plain], api, cdc=CdcSettings(top=["other"]))
    _assert_cocotb_build(api, topped)


def test_merge_without_tops_keeps_the_filename_dut(tmp_path: Path, fixtures_dir: Path) -> None:
    """Boundary: with no tops anywhere the DUT stays the filename's `dut`,
    and the testbench's stored IR is kept byte for byte."""
    root = _cocotb_root(tmp_path, fixtures_dir)
    db0, db1, mono, out = (tmp_path / n for n in ("p0.db", "p1.db", "mono.db", "out.db"))
    run_build(root, db_path=db0, options=BuildOptions(sources=["dut.sv", _COCOTB_TB]))
    run_build(root, db_path=db1, options=BuildOptions(sources=["other.sv"]))
    run_build(root, db_path=mono)
    report = run_merge([db0, db1], out)

    assert report.warnings == []
    assert _cocotb_edges(out) == [
        ("drives", "dut.en"),
        ("reads", "dut.clk"),
        ("reads", "dut.q"),
        ("test_covers", "dut"),
    ]
    assert _stored_ir(out, _COCOTB_TB) == _stored_ir(db0, _COCOTB_TB)
    _assert_cocotb_build(out, mono)


def test_merge_with_the_source_tops_keeps_the_stored_ir(tmp_path: Path, fixtures_dir: Path) -> None:
    """Boundary: merged tops equal to the testbench's own leave its stored
    IR untouched."""
    root = _cocotb_root(tmp_path, fixtures_dir)
    src, out = tmp_path / "src.db", tmp_path / "out.db"
    run_build(root, db_path=src, options=BuildOptions(top=["dut", "other"]))
    run_merge([src], out)

    assert _stored_ir(out, _COCOTB_TB) == _stored_ir(src, _COCOTB_TB)
    _assert_cocotb_build(out, src)


# -- #353: with no merged tops, a testbench takes its filename DUT ------------


def _topped_and_plain(root: Path, tmp_path: Path, tops: list[str]) -> tuple[Path, Path, Path]:
    """The issue's sources: `p0` holds the testbench and both modules, built
    with *tops*; `p1` holds `dut.sv`, built without tops. `mono` is the
    build of all three with no tops."""
    p0, p1, mono = (tmp_path / n for n in ("p0.db", "p1.db", "mono.db"))
    run_build(
        root, db_path=p0, options=BuildOptions(sources=["dut.sv", "other.sv", _COCOTB_TB], top=tops)
    )
    run_build(root, db_path=p1, options=BuildOptions(sources=["dut.sv"]))
    run_build(root, db_path=mono, options=BuildOptions(sources=["dut.sv", "other.sv", _COCOTB_TB]))
    return p0, p1, mono


def test_merge_without_tops_retargets_a_topped_testbench(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """The issue's repro: the testbench's source was built with top `other`,
    and the merge sets no tops (`cdc` override with `top = []`). The test
    covers its filename DUT `dut`, as the build with no tops does (main kept
    `test_en -> other`)."""
    from hdl_kgraph.merge import CdcSettings

    root = _cocotb_root(tmp_path, fixtures_dir)
    p0, p1, mono = _topped_and_plain(root, tmp_path, ["other"])
    assert _cocotb_edges(p0) == [("reads", "other.clk"), ("test_covers", "other")]
    out = tmp_path / "m.db"
    report = run_merge([p0, p1], out, OnConflict.FIRST, cdc=CdcSettings(top=[]))

    assert report.warnings == []
    assert _cocotb_edges(out) == [
        ("drives", "dut.en"),
        ("reads", "dut.clk"),
        ("reads", "dut.q"),
        ("test_covers", "dut"),
    ]
    _assert_cocotb_build(out, mono)


def test_merge_config_without_tops_retargets_a_topped_testbench(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """`merge --config` with a config that sets no `top`, over a testbench
    built with two tops: the two per-DUT copies of each ref collapse to the
    one filename DUT, and the merge equals the build with no tops."""
    from click.testing import CliRunner

    from hdl_kgraph.cli.main import main

    root = _cocotb_root(tmp_path, fixtures_dir)
    p0, p1, mono = _topped_and_plain(root, tmp_path, ["dut", "other"])
    assert ("test_covers", "other") in _cocotb_edges(p0)
    config = tmp_path / "merge.toml"
    config.write_text("[cdc]\nstatic = []\n")

    out = tmp_path / "m.db"
    result = CliRunner().invoke(
        main, ["merge", str(p0), str(p1), "--db", str(out), "--config", str(config)]
    )
    assert result.exit_code == 0, result.output
    assert _cocotb_edges(out) == [
        ("drives", "dut.en"),
        ("reads", "dut.clk"),
        ("reads", "dut.q"),
        ("test_covers", "dut"),
    ]
    _assert_cocotb_build(out, mono)


def test_merge_without_tops_keeps_an_untopped_testbench_ir(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """Boundary: with no merged tops, a testbench whose source was built
    without tops keeps its stored IR byte for byte, even when another
    source was built with tops."""
    from hdl_kgraph.merge import CdcSettings

    root = _cocotb_root(tmp_path, fixtures_dir)
    p0, p1, mono = (tmp_path / n for n in ("p0.db", "p1.db", "mono.db"))
    run_build(root, db_path=p0, options=BuildOptions(sources=["dut.sv", _COCOTB_TB]))
    run_build(root, db_path=p1, options=BuildOptions(sources=["other.sv"], top=["other"]))
    run_build(root, db_path=mono)
    out = tmp_path / "m.db"
    run_merge([p0, p1], out, cdc=CdcSettings(top=[]))

    assert _stored_ir(out, _COCOTB_TB) == _stored_ir(p0, _COCOTB_TB)
    assert ("test_covers", "dut") in _cocotb_edges(out)
    _assert_cocotb_build(out, mono)


def test_merge_with_tops_still_follows_them_over_a_topped_testbench(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """Boundary (#341 unchanged): with merged tops, a topped testbench is
    re-targeted to them, not to its filename DUT."""
    from hdl_kgraph.merge import CdcSettings

    root = _cocotb_root(tmp_path, fixtures_dir)
    p0, p1, _ = _topped_and_plain(root, tmp_path, ["other"])
    topped = tmp_path / "topped.db"
    run_build(
        root,
        db_path=topped,
        options=BuildOptions(sources=["dut.sv", "other.sv", _COCOTB_TB], top=["dut"]),
    )
    out = tmp_path / "m.db"
    run_merge([p0, p1], out, OnConflict.FIRST, cdc=CdcSettings(top=["dut"]))

    assert ("test_covers", "other") not in _cocotb_edges(out)
    _assert_cocotb_build(out, topped)
