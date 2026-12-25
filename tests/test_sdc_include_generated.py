"""#311: ``get_clocks -include_generated_clocks`` adds the generated clocks.

``set_clock_groups -asynchronous -group [get_clocks
-include_generated_clocks clk_a] -group [get_clocks clk_b]`` is the usual
Vivado XDC idiom: the group is ``clk_a`` and every clock generated from it,
directly or through a chain of ``create_generated_clock -source`` /
``-master_clock``. #309 read only the named clock. Pass 1 now records the
patterns that carry the flag (``include_generated_clocks``), and the
analysis (``clocks.GeneratedClocks``, shared by both builders) adds the
clocks whose generated-clock chain leads back to them: in a clock group, a
clock-to-clock ``set_false_path``, and the RDC view. A chain that is not
known (an unknown source or ``-master_clock``, a loop) adds nothing and is
an ``sdc_generated_clock`` entry of ``unmatched_names``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_include_generated"


def _nodes(text: str) -> tuple[dict[str, dict[str, Any]], list[str]]:
    ir = SdcParser().parse(Path("c.sdc"), text)
    return {n.name: n.attrs for n in ir.nodes if n.kind is not NodeKind.FILE}, ir.warnings


def test_pass_one_records_the_flagged_patterns() -> None:
    nodes, warnings = _nodes(
        "create_clock -name ca -period 10 [get_ports clk_a]\n"
        "create_generated_clock -name g -source [get_ports clk_a] -master_clock [get_clocks ca] "
        "-divide_by 2 [get_nets d]\n"
        "create_generated_clock -name h -source [get_ports clk_a] -divide_by 2 [get_nets e]\n"
        "set_clock_groups -asynchronous -group {[get_clocks -include_generated_clocks ca] x} "
        "-group [get_clocks cb] -group [get_clocks -quiet -include_generated_clocks {cc cd}]\n"
        "set_false_path -from [get_clocks -include_generated_clocks ca] "
        "-rise_to [get_clocks -include_generated_clocks cb] -fall_to [get_clocks cb]\n"
        "set_false_path -from [get_clocks ca] -to [get_clocks cb]\n"
    )
    assert warnings == []
    assert nodes["g"]["master_clock"] == "ca"
    assert "master_clock" not in nodes["h"]
    assert "master_clock" not in nodes["ca"]
    (groups,) = [a for n, a in nodes.items() if n.startswith("clock_groups@")]
    assert groups["groups"] == [["ca", "x"], ["cb"], ["cc", "cd"]]
    assert groups["include_generated_clocks"] == [["ca"], [], ["cc", "cd"]]
    flagged, plain = [a for n, a in nodes.items() if n.startswith("false_path@")]
    assert flagged["from"] == ["ca"]
    assert flagged["include_generated_clocks"] == [["from", "ca"], ["to", "cb"]]
    # Present only when some object carries the flag.
    assert "include_generated_clocks" not in plain


def test_generated_clocks_chain_is_cycle_safe() -> None:
    rows = [
        ("a", "ca", {}),
        ("g1", "g1", {"generated": True, "sources": ["x"]}),
        ("g2", "g2", {"generated": True, "sources": ["y"]}),
        ("l1", "l1", {"generated": True, "sources": ["z1"]}),
        ("l2", "l2", {"generated": True, "sources": ["z2"]}),
        ("m", "m", {"generated": True, "master_clock": "ca"}),
        ("u", "u", {"generated": True, "sources": ["nowhere"]}),
        ("v", "v", {"generated": True, "master_clock": "nosuch"}),
    ]
    own = {"a": {"ra"}, "g1": {"r1"}, "g2": {"r2"}, "l1": {"q1"}, "l2": {"q2"}, "m": {"rm"}}
    # g1 from a's net, g2 from g1's, l1 / l2 from each other.
    src = {"g1": {"ra"}, "g2": {"r1"}, "l1": {"q2"}, "l2": {"q1"}, "u": set()}
    gen = clocks.generated_clocks(rows, own, src)
    assert gen.generated_from(["a"]) == {"g1", "g2", "m"}
    assert gen.roots_named(["ca"]) == {"r1", "r2", "rm"}
    assert gen.generated_from(["g1"]) == {"g2"}
    assert gen.generated_from(["l1"]) == set()
    assert dict(gen.unresolved) == {
        "l1": "chain",
        "l2": "chain",
        "u": "source",
        "v": "master_clock",
    }


def _payload(root: Path, fixtures_dir: Path, *names: str) -> tuple[dict[str, Any], Any]:
    root.mkdir()
    for name in names:
        (root / Path(name).name).write_text((fixtures_dir / name).read_text())
    report = run_build(root)
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    g, _f, _m = SqliteStore(db).load()
    assert summary.clock_summary(g) == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, report


def _listed(payload: dict[str, Any]) -> dict[str, bool]:
    return {s["signal_name"]: bool(s.get("declared_async")) for s in payload["cdc_suspects"]}


def _suppressed(payload: dict[str, Any]) -> list[str]:
    return sorted(s["signal_name"] for s in payload["cdc_suppressed"])


def test_the_issue_repro(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, report = _payload(tmp_path / "r", fixtures_dir, f"{_DIR}/gtop.sv", f"{_DIR}/group.sdc")
    # cdiv (div_clk), generated from ca, joins ca's group.
    assert _listed(payload) == {"a_q": True, "g_q": True}
    assert "unmatched_names" not in payload
    assert report.warnings == []


def test_a_chain_across_files_joins_the_group(tmp_path: Path, fixtures_dir: Path) -> None:
    chain = [f"{_DIR}/chain.sv", f"{_DIR}/clocks.sdc"]
    named, _ = _payload(tmp_path / "n", fixtures_dir, *chain, f"{_DIR}/named.sdc")
    assert _listed(named) == {"g_q": False, "h_q": False}
    assert _suppressed(named) == []
    grouped, report = _payload(tmp_path / "g", fixtures_dir, *chain, f"{_DIR}/groups.sdc")
    # cdiv is generated from ca, cdiv4 from cdiv: the synchronized crossing
    # from cdiv4 is suppressed, the unsynchronized one from cdiv is listed
    # as declared_async.
    assert _listed(grouped) == {"g_q": True}
    assert _suppressed(grouped) == ["h_q"]
    assert report.warnings == []
    false_path, _ = _payload(tmp_path / "f", fixtures_dir, *chain, f"{_DIR}/fp.sdc")
    assert _listed(false_path) == _listed(grouped)
    assert _suppressed(false_path) == _suppressed(grouped)


def test_master_clock_and_an_unknown_chain(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, report = _payload(
        tmp_path / "m", fixtures_dir, f"{_DIR}/chain.sv", f"{_DIR}/master.sdc"
    )
    # cdiv's -source matches nothing, which is said (#533), but its
    # -master_clock names ca: added.
    # cdiv4's -master_clock names no clock: not added, and said.
    assert _listed(payload) == {"g_q": True, "h_q": False}
    assert payload["unmatched_names"] == [
        {
            "source": "sdc_clock_source",
            "name": "nosuch",
            "clock": "cdiv",
            "file": "master.sdc",
            "line": 4,
        },
        {
            "source": "sdc_generated_clock",
            "name": "cdiv4",
            "file": "master.sdc",
            "line": 5,
            "reason": "master_clock",
        },
    ]
    assert report.warnings == [
        "SDC generated clock 'cdiv' -source object 'nosuch' (master.sdc:4) matches no net",
        "SDC generated clock 'cdiv4' (master.sdc:5): its -master_clock names no clock; "
        "get_clocks -include_generated_clocks does not add it",
    ]


def test_a_loop_adds_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, report = _payload(tmp_path / "l", fixtures_dir, f"{_DIR}/chain.sv", f"{_DIR}/loop.sdc")
    # cdiv is named in the group itself; cdiv4, generated from it in a loop
    # that never reaches a create_clock, is not added.
    assert _listed(payload) == {"g_q": True, "h_q": False}
    assert [(r["name"], r["reason"]) for r in payload["unmatched_names"]] == [
        ("cdiv", "chain"),
        ("cdiv4", "chain"),
    ]
    assert len(report.warnings) == 2


def test_no_flag_no_generated_clock_warning(tmp_path: Path, fixtures_dir: Path) -> None:
    # An unknown chain is only said when some query asks for generated clocks; a
    # -source that names no net always is (#533).
    root = tmp_path / "q"
    root.mkdir()
    (root / "chain.sv").write_text((fixtures_dir / _DIR / "chain.sv").read_text())
    (root / "c.sdc").write_text(
        (fixtures_dir / _DIR / "master.sdc").read_text().replace("-include_generated_clocks ", "")
    )
    report = run_build(root)
    assert [w for w in report.warnings if "generated clock" in w] == [
        "SDC generated clock 'cdiv' -source object 'nosuch' (c.sdc:4) matches no net"
    ]


def test_the_rdc_view_reads_the_generated_clocks(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, _ = _payload(tmp_path / "rdc", fixtures_dir, "rdc_sync/sdc_top.sv", f"{_DIR}/rdc.sdc")
    declared = [r for r in payload["rdc_crossings"] if r.get("declared_async")]
    assert len(declared) == 1
    # u_grp's clk_a -> clk_b (gen_b, generated from clk_c) next to u_raw's
    # clk_a -> clk_c.
    assert declared[0]["launcher_instances"] == ["sd_top.u_grp", "sd_top.u_raw"]


def test_sources_default_to_no_configured_top(tmp_path: Path, fixtures_dir: Path) -> None:
    # A caller that passes no source nets reads them itself (no configured
    # top), in both builders, and gets what the clock payload used.
    from hdl_kgraph.graph.shapes import Shapes
    from hdl_kgraph.storage import summaries

    root = tmp_path / "d"
    _payload(root, fixtures_dir, f"{_DIR}/chain.sv", f"{_DIR}/clocks.sdc", f"{_DIR}/groups.sdc")
    db = default_db_path(root)
    g, _f, _m = SqliteStore(db).load()
    view = clocks.clock_view(g)
    sources = clocks.graph_generated_sources(g)
    assert sources
    held = clocks.GraphBitFacts(g)

    def shapes() -> Shapes:
        return Shapes(held.design, held.names)

    expected = clocks._declared_safe_crossings(g, view, sources=sources, shapes=shapes)[:3]
    assert clocks._declared_safe_crossings(g, view, shapes=shapes)[:3] == expected
    assert expected[0]
    with SqliteStore(db)._connect() as conn:
        assert summaries._sql_generated_sources(conn) == sources
        names = summaries._Names(conn)
        sql_view = summaries.clock_view_sql(conn)
        found = summaries._declared_safe_crossings(conn, sql_view, names, shapes=shapes)
        assert found[:3] == expected


def test_edges_of_the_pass_one_and_the_source_nets() -> None:
    # A -master_clock value that is no clock query names nothing.
    nodes, _w = _nodes(
        "create_generated_clock -name g -source [get_ports a] -master_clock [expr 1] "
        "-divide_by 2 [get_nets d]\n"
    )
    assert "master_clock" not in nodes["g"]
    # No generated clock with a source: nothing to resolve.
    assert (
        clocks.generated_source_nets(
            clocks.GeneratedObjects({"g": {"generated": True}}),
            lambda: (_ for _ in ()).throw(AssertionError("no hierarchy needed")),
            str,
        )
        == {}
    )


def test_a_joint_false_path_matches_the_generated_clocks(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    # #314's joint false path (-from clock -through net -to clock): a flagged
    # -from clock matches a crossing launched by a clock generated from it.
    chain = [f"{_DIR}/chain.sv", f"{_DIR}/clocks.sdc"]
    flagged, _ = _payload(tmp_path / "on", fixtures_dir, *chain, f"{_DIR}/joint.sdc")
    # g_q is launched by cdiv (div_clk), generated from ca: waived.
    assert _listed(flagged) == {"h_q": False}
    assert _suppressed(flagged) == ["g_q"]
    assert "unmatched_names" not in flagged
    root = tmp_path / "off"
    root.mkdir()
    for name in chain:
        (root / Path(name).name).write_text((fixtures_dir / name).read_text())
    (root / "joint.sdc").write_text(
        (fixtures_dir / _DIR / "joint.sdc").read_text().replace("-include_generated_clocks ", "")
    )
    run_build(root)
    plain = json.loads(SqliteStore(default_db_path(root)).load_summary("clock_domains") or "{}")
    # Without the flag the launch clock cdiv is not ca: nothing is waived.
    assert _listed(plain) == {"g_q": False, "h_q": False}
    assert _suppressed(plain) == []


def test_one_sided_clock_false_paths_read_the_generated_clocks(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    # #315: a clock false path naming one side only covers every clock on
    # the other. A flagged -from clock adds its generated clocks on the
    # named side; generated clocks are among "every clock" on the other.
    chain = [f"{_DIR}/chain.sv", f"{_DIR}/clocks.sdc"]
    flagged, _ = _payload(tmp_path / "from", fixtures_dir, *chain, f"{_DIR}/from_only.sdc")
    # g_q (cdiv) and h_q (cdiv4) are launched by clocks generated from ca.
    assert _listed(flagged) == {"g_q": True}
    assert _suppressed(flagged) == ["h_q"]
    to_only, _ = _payload(tmp_path / "to", fixtures_dir, *chain, f"{_DIR}/to_only.sdc")
    assert _listed(to_only) == {"g_q": True}
    assert _suppressed(to_only) == ["h_q"]
    root = tmp_path / "plain"
    root.mkdir()
    for name in chain:
        (root / Path(name).name).write_text((fixtures_dir / name).read_text())
    (root / "c.sdc").write_text(
        (fixtures_dir / _DIR / "from_only.sdc")
        .read_text()
        .replace("-include_generated_clocks ", "")
    )
    run_build(root)
    plain = json.loads(SqliteStore(default_db_path(root)).load_summary("clock_domains") or "{}")
    # Without the flag only ca launches: neither crossing is declared.
    assert _listed(plain) == {"g_q": False, "h_q": False}
