"""A ``set_false_path`` ``get_cells`` path through a VHDL generate statement
or block (#352).

#343 read SV generate blocks into a ``get_cells`` path (the INSTANCE
``generate`` attr), but the VHDL parser recorded none, so
``gen_blk[*]/u_sync`` on a VHDL design matched no net and waived nothing.
Now the VHDL parser records the labels of the ``for`` / ``if`` / ``case ...
generate`` statements and blocks around an instance, in the SV shape, and
pass 2 matches them in any case; a loop index may also be written in the
VHDL path-name form ``gen_blk(0)``. One iteration (``gen_blk(0)``) is
waived alone since #349, which analyses the loop per iteration named.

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
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "vhdl_generate_cells"

#: The crossings of gen.vhd, by the line of the reader process.
_F = "process@4"  # sync_f: u_mid/gen_blk(i)/u_sync (for generate)
_I = "process@10"  # sync_i: g_if/u_si (if generate)
_C = "process@16"  # sync_c: g_case/u_sc (case generate)
_N = "process@22"  # sync_n: outer(j)/inner/u_sn (nested)
_B = "process@28"  # sync_b: blk/u_sb (block)
_ALL = [_F, _I, _C, _N, _B]


def _built(
    root: Path, fixtures_dir: Path, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str], Any]:
    """The clock payload, SDC warnings and graph of gen.vhd with
    ``clocks.sdc`` plus *sdc* (or the fixture *sdc_name* alone), checked
    NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "gen.vhd", root / "gen.vhd")
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "set_false_path" in w], graph


def _readers(entries: Any) -> list[str]:
    return sorted(str(e["reader_id"]).rsplit(".", 1)[-1] for e in entries)


def _waived(payload: dict[str, Any]) -> list[str]:
    """The reader processes of the crossings the SDC waived."""
    return _readers(payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    """The reader processes of the crossings still listed."""
    return _readers(e for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _no_net(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing"


def _no_index(text: str, form: str) -> str:
    """*text* with the hint of an object naming a generate loop with no
    index, which names no iteration (#427)."""
    return text + (
        "; it names an instance array or generate loop without an index, which names "
        f"no element: write {{{form}}} for every element"
    )


@pytest.mark.parametrize(
    ("line", "waived", "said"),
    [
        ("", [], []),
        # Through a VHDL generate statement or block: these rows fail before.
        # gen_blk is in u_mid, not at the top level (#521).
        ("-to [get_cells -hierarchical {gen_blk[*]/u_sync}]", [_F], []),
        ("-to [get_cells {u_mid/gen_blk[*]/u_sync}]", [_F], []),
        ("-to [get_cells {u_mid/gen_blk[*].u_sync}]", [_F], []),
        # A loop step with no index names no iteration (#427; every
        # iteration before).
        (
            "-to [get_cells u_mid/gen_blk/u_sync]",
            [],
            [_no_index(_no_net("u_mid/gen_blk/u_sync"), "u_mid/gen_blk[*]/u_sync")],
        ),
        (
            "-to [get_cells {U_MID/GEN_BLK/U_SYNC}]",
            [],
            [_no_index(_no_net("U_MID/GEN_BLK/U_SYNC"), "U_MID/GEN_BLK[*]/U_SYNC")],
        ),
        ("-to [get_cells {u_mid/GEN_BLK[*]/u_sync}]", [_F], []),
        ("-to [get_cells {u_mid/gen_blk(*)/u_sync}]", [_F], []),
        ("-to [get_cells g_if/u_si]", [_I], []),
        ("-to [get_cells g_case/u_sc]", [_C], []),
        ("-to [get_cells {outer[*]/inner/u_sn}]", [_N], []),
        ("-to [get_cells blk/u_sb]", [_B], []),
        ("-to [get_cells -hierarchical */u_s*]", [_F, _I, _C, _B], []),
        # Boundaries: a path that matches nothing still matches no net.
        ("-to [get_cells {nope_blk[0]/u_sync}]", [], [_no_net("nope_blk[0]/u_sync")]),
        ("-to [get_cells {g_if[0]/u_si}]", [], [_no_net("g_if[0]/u_si")]),
        ("-to [get_cells {g_if(0)/u_si}]", [], [_no_net("g_if(0)/u_si")]),
        ("-to [get_cells g_case/alt/u_sc]", [], [_no_net("g_case/alt/u_sc")]),
        ("-to [get_cells outer/u_sn]", [], [_no_net("outer/u_sn")]),
        ("-to [get_cells inner/u_sn]", [], [_no_net("inner/u_sn")]),
        ("-to [get_cells {gen_blk[0:1]/u_sync}]", [], [_no_net("gen_blk[0:1]/u_sync")]),
        ("-to [get_cells {u_x/gen_blk[*]/u_sync}]", [], [_no_net("u_x/gen_blk[*]/u_sync")]),
        # A path that skips a generate label: before #352 VHDL recorded none,
        # so this matched; now it matches no net, as in SV (a changed row).
        ("-to [get_cells u_mid/u_sync]", [], [_no_net("u_mid/u_sync")]),
        # Leaf names (#329). An instance in a generate statement or block is
        # named with its labels, not by its name alone (#401): u_sync and
        # u_sn match no net (changed rows); u_mid is unchanged.
        ("-to [get_cells u_sync]", [], [_no_net("u_sync")]),
        ("-to [get_cells u_mid]", [_F], []),
        ("-to [get_cells u_sn]", [], [_no_net("u_sn")]),
    ],
    ids=[
        "none",
        "loop-every-iteration",
        "loop-path",
        "loop-path-dot",
        "loop-no-index",
        "loop-no-index-any-case",
        "loop-any-case",
        "loop-vhdl-index",
        "if-generate",
        "case-generate",
        "nested",
        "block",
        "glob-step",
        "no-such-block",
        "not-a-loop",
        "not-a-loop-vhdl-index",
        "alternative-label",
        "skipped-level",
        "starts-inside",
        "loop-range",
        "no-such-parent",
        "skipped-label",
        "leaf",
        "leaf-parent",
        "leaf-nested",
    ],
)
def test_vhdl_cell_paths(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str], said: list[str]
) -> None:
    sdc = f"set_false_path {line}\n" if line else ""
    payload, warnings, _g = _built(tmp_path, fixtures_dir, sdc)
    assert _waived(payload) == sorted(waived)
    assert _listed(payload) == sorted(set(_ALL) - set(waived))
    assert warnings == said


def _ends(entries: Any) -> list[str]:
    """The reader processes of *entries*, each with its instance paths."""
    return sorted(
        "@".join([str(e["reader_id"]).rsplit(".", 1)[-1], *e.get("instances", ())]) for e in entries
    )


@pytest.mark.parametrize(
    ("line", "waived", "listed"),
    [
        # One iteration (VHDL or SV index form) of a loop with literal
        # bounds: that iteration's copy is waived, the other stays listed
        # (#349; undecided before). These rows fail before.
        (
            "-to [get_cells -hierarchical {gen_blk[0]/u_sync}]",
            [f"{_F}@rtl.gen_blk[0].u_sync"],
            [f"{_F}@rtl.gen_blk[1].u_sync"],
        ),
        (
            "-to [get_cells {u_mid/gen_blk(1).u_sync}]",
            [f"{_F}@rtl.gen_blk[1].u_sync"],
            [f"{_F}@rtl.gen_blk[0].u_sync"],
        ),
        # inner : if j = 0 generate exists for j = 0 only (#371): no phantom
        # outer[1].inner.u_sn copy is created.
        (
            "-to [get_cells {outer(0)/inner/u_sn}]",
            [f"{_N}@rtl.outer[0].inner.u_sn"],
            [],
        ),
    ],
    ids=["loop-iteration", "loop-iteration-vhdl-index", "nested-iteration"],
)
def test_vhdl_iterations(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str], listed: list[str]
) -> None:
    payload, warnings, _g = _built(tmp_path, fixtures_dir, f"set_false_path {line}\n")
    assert _ends(payload.get("cdc_suppressed", ())) == waived
    split = [e for e in payload["cdc_suspects"] if e.get("instances")]
    assert _ends(split) == listed
    assert warnings == []


def test_gen_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    """gen.sdc (a parity fixture): two paths and one iteration waive (the
    iteration alone since #349, with no phantom outer[1] copy since #371),
    a block that is not there matches no net."""
    payload, warnings, _g = _built(tmp_path, fixtures_dir, "", "gen.sdc")
    assert _waived(payload) == [_I, _N, _F]
    assert _ends(e for e in payload["cdc_suspects"] if e.get("instances")) == []
    assert warnings == [_no_net("nope_blk[0]/u_sync", 6)]
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": "nope_blk[0]/u_sync", "file": "c.sdc", "line": 6},
    ]


def test_pass2_edges(tmp_path: Path, fixtures_dir: Path) -> None:
    """Pass 2 binds a VHDL path to the instance with its parents (``via``,
    through the architecture's entity) and a partial index (``element``)."""
    sdc = "".join(
        f"set_false_path -to [get_cells {{{p}}}]\n"
        for p in ("u_mid/gen_blk[*]/u_sync", "u_mid/gen_blk(0)/u_sync", "g_case/u_sc")
    )
    _p, _w, graph = _built(tmp_path, fixtures_dir, sdc)
    out: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for _src, dst, data in graph.edges(data=True):
        if data["kind"] is EdgeKind.CONSTRAINS and graph.nodes[dst]["kind"] is NodeKind.INSTANCE:
            attrs = data["attrs"]
            extra = {k: attrs[k] for k in ("via", "element") if k in attrs}
            out.setdefault(str(attrs["pattern"]), []).append((dst, extra))
    sync, u_mid = "gen.vhd::instance:rtl.u_sync", "gen.vhd::instance:rtl.u_mid"
    assert out == {
        "u_mid/gen_blk[*]/u_sync": [(sync, {"via": [u_mid]})],
        "u_mid/gen_blk(0)/u_sync": [(sync, {"via": [u_mid], "element": True})],
        "g_case/u_sc": [("gen.vhd::instance:rtl.u_sc", {})],
    }


def test_generate_attr(tmp_path: Path, fixtures_dir: Path) -> None:
    """Pass 1 records the labelled statements around a VHDL instance,
    outermost first and lowercased, ``[]`` on a ``for ... generate``; the
    alternative labels of an if / case generate are not steps; none outside."""
    _p, _w, graph = _built(tmp_path, fixtures_dir, "")
    scopes = {
        data["name"]: data["attrs"].get("generate")
        for _n, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.INSTANCE
    }
    assert scopes == {
        "u_sync": ["gen_blk[]"],
        "u_mid": None,
        "u_si": ["g_if"],
        "u_sc": ["g_case"],
        "u_sn": ["outer[]", "inner"],
        "u_sb": ["blk"],
    }


def test_if_generate_branches(tmp_path: Path) -> None:
    """Every branch of an if / case generate (elsif, else, others) is named
    by the statement label."""
    (tmp_path / "g.vhd").write_text(
        "entity s is port (c : in bit); end entity;\n"
        "architecture rtl of s is begin end architecture;\n"
        "entity g is generic (w : integer := 1); port (c : in bit); end entity;\n"
        "architecture rtl of g is begin\n"
        "  g_if : if a: w > 1 generate u_a : entity work.s port map (c => c);\n"
        "  elsif b: w > 0 generate u_b : entity work.s port map (c => c);\n"
        "  else z: generate u_c : entity work.s port map (c => c);\n"
        "  end generate;\n"
        "  g_case : case w generate\n"
        "    when others => u_d : entity work.s port map (c => c);\n"
        "  end generate;\n"
        "end architecture;\n"
    )
    run_build(tmp_path, options=BuildOptions())
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    scopes = {
        data["name"]: data["attrs"].get("generate")
        for _n, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.INSTANCE
    }
    assert scopes == {"u_a": ["g_if"], "u_b": ["g_if"], "u_c": ["g_if"], "u_d": ["g_case"]}


@pytest.mark.parametrize(
    ("pattern", "bound"),
    [
        ("{gen_blk[*].u_sync}", True),
        ("{gen_blk(*).u_sync}", False),  # the VHDL index form is VHDL only
        ("{GEN_BLK[*].u_sync}", False),  # SV names are case-sensitive
    ],
)
def test_sv_forms_unchanged(tmp_path: Path, fixtures_dir: Path, pattern: str, bound: bool) -> None:
    """On an SV design (sdc_cell_paths, #343) the VHDL forms match nothing."""
    shutil.copy(fixtures_dir / "sdc_cell_paths" / "paths.sv", tmp_path / "paths.sv")
    (tmp_path / "c.sdc").write_text(f"set_false_path -to [get_cells {pattern}]\n")
    run_build(tmp_path, options=BuildOptions())
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    edges = [
        dst
        for _s, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CONSTRAINS and graph.nodes[dst]["kind"] is NodeKind.INSTANCE
    ]
    assert edges == (["paths.sv::instance:top.u_sync"] if bound else [])
