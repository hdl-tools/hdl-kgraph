"""#283: SDC commands under an object-existence guard are read.

``if {[llength [get_ports -quiet NAME]] > 0} { ... }`` (or ``get_cells``,
``sizeof_collection``, ``!= 0``, ``>= 1``) cannot be decided in the SDC pass
1, which does not know the design's ports. The condition is kept symbolic:
the commands under it are read with a ``guard`` attr, and the analysis
decides it once the top-level ports are known. When it fails, nothing under
it is read, and an ``unmatched_names`` entry says so.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, sdc_backed_clocks_sql

_DIR = "sdc_port_guards"

#: The design with the JTAG clock on a sub-module's ``tck`` port only: the
#: top-level port is ``jtck``.
_SUB_ONLY = """
module jsub(input logic tck, d, output logic qt, st);
  logic s1;
  always_ff @(posedge tck) qt <= d;
  always_ff @(posedge tck) begin s1 <= d; st <= s1; end
endmodule
module gtop(input logic ca, cb, jtck, d, output logic qb, qt, st);
  logic dq;
  always_ff @(posedge ca) dq <= d;
  always_ff @(posedge cb) qb <= dq;
  jsub u_j(.tck(jtck), .d(dq), .qt(qt), .st(st));
endmodule
"""


def _build(
    tmp_path: Path, sv: str, sdc: str, tops: list[str] | None = None
) -> tuple[list[str], list[str], dict]:
    """Each crossing as ``driver -> reader [flags]``, the build warnings and
    the clock payload, after checking the SQL clock summary matches the
    NetworkX one."""
    (tmp_path / "gtop.sv").write_text(sv)
    (tmp_path / "c.sdc").write_text(sdc)
    report = run_build(tmp_path, options=BuildOptions(top=tops or []))
    db = default_db_path(tmp_path)
    g, _f, _m = SqliteStore(db).load()
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert summary.clock_summary(g, tops or []) == payload
    out = []
    for s in clocks.cdc_suspects(g, tops=tops or []):
        flags = [
            name
            for name, on in (
                ("synchronized", bool(s.synchronizer)),
                ("declared_async", s.declared_async),
                ("suppressed", s.declared_safe),
            )
            if on
        ]
        out.append(f"{s.driver_domain} -> {s.reader_domain} {flags}")
    return sorted(out), report.preproc_warnings + report.warnings, payload


def _backed(tmp_path: Path) -> set[str]:
    """The clock nets the SDC clocks back (the CLOCKED_BY upgrade's
    evidence), the SQL twin checked against the NetworkX one."""
    db = default_db_path(tmp_path)
    g, _f, _m = SqliteStore(db).load()
    backed = clocks.graph_sdc_backed_clocks(clocks.sdc_active(g, clocks.graph_sdc_inactive(g)))
    with SqliteStore(db)._connect() as conn:
        assert sdc_backed_clocks_sql(conn) == backed
    return {g.nodes[clock]["name"] for _src, clock in backed}


def _fixture(fixtures_dir: Path, name: str) -> str:
    return (fixtures_dir / _DIR / name).read_text()


def _sdc_warnings(warnings: list[str]) -> list[str]:
    return [w for w in warnings if "SDC" in w]


def test_the_guarded_clock_is_created(fixtures_dir: Path, tmp_path: Path) -> None:
    crossings, warnings, payload = _build(
        tmp_path, _fixture(fixtures_dir, "gtop.sv"), _fixture(fixtures_dir, "guard.sdc")
    )
    assert _sdc_warnings(warnings) == []
    assert "unmatched_names" not in payload
    domains = {d["clock"] for d in payload["domains"]}
    assert {"ca", "cb", "tck"} <= domains
    g, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    jtag = [
        d for _n, d in g.nodes(data=True) if d["kind"] is NodeKind.CLOCK and d["name"] == "jtag"
    ]
    assert [d["attrs"]["guard"] for d in jtag] == [[{"query": "ports", "name": "tck", "line": 4}]]
    # The clock backs the CLOCKED_BY edges of its port, as an unguarded one.
    assert _backed(tmp_path) == {"ca", "cb", "tck"}
    assert crossings == [
        "ca -> cb []",
        "ca -> tck ['synchronized']",
        "ca -> tck []",
    ]


def test_the_soc_group_is_read_once_the_guard_holds(fixtures_dir: Path, tmp_path: Path) -> None:
    crossings, warnings, payload = _build(
        tmp_path, _fixture(fixtures_dir, "gtop.sv"), _fixture(fixtures_dir, "groups.sdc")
    )
    # No "inside Tcl control flow" and no "leaves out 1 group(s)" warning.
    assert _sdc_warnings(warnings) == []
    assert "unmatched_names" not in payload
    assert crossings == [
        "ca -> cb ['declared_async']",
        "ca -> tck ['declared_async']",
        "ca -> tck ['synchronized', 'suppressed']",
    ]


@pytest.mark.parametrize("sdc", ["guard.sdc", "groups.sdc"])
def test_without_the_port_nothing_is_created_and_it_is_said(
    fixtures_dir: Path, tmp_path: Path, sdc: str
) -> None:
    """The guard names a port only a sub-module has (#271's top-level rule):
    the clock, and its group, are not read; an ``sdc_guard`` entry says so."""
    text = _fixture(fixtures_dir, sdc)
    crossings, warnings, payload = _build(tmp_path, _SUB_ONLY, text)
    line = text.splitlines().index("if {[llength [get_ports -quiet tck]] > 0} {") + 1
    assert payload["unmatched_names"] == [
        {"source": "sdc_guard", "name": "tck", "query": "ports", "file": "c.sdc", "line": line}
    ]
    assert (
        f"SDC guard get_ports -quiet 'tck' (c.sdc:{line}) matches no top-level port; "
        "the SDC commands under it are not read"
    ) in warnings
    async_b = "['declared_async']" if sdc == "groups.sdc" else "[]"
    # The JTAG domain is the top-level net u_j's port binds; no clock names it.
    assert crossings == [
        f"ca -> cb {async_b}",
        "ca -> jtck ['synchronized']",
        "ca -> jtck []",
    ]
    assert _backed(tmp_path) == {"ca", "cb"}


def test_a_configured_top_is_top_level(fixtures_dir: Path, tmp_path: Path) -> None:
    """A testbench without ports wraps the design: only a configured top
    (#271's top-level rule) makes the design's ``tck`` the top-level port."""
    sv = _fixture(fixtures_dir, "gtop.sv") + (
        "module tb;\n  logic ca, cb, tck, d, qb, qt, st;\n  gtop u_dut(.*);\nendmodule\n"
    )
    sdc = _fixture(fixtures_dir, "guard.sdc")
    _crossings, _warnings, payload = _build(tmp_path, sv, sdc)
    # ca and cb are said too (#271: ports of gtop only, not top-level).
    assert [row["source"] for row in payload["unmatched_names"]] == [
        "sdc_port",
        "sdc_port",
        "sdc_guard",
    ]
    _crossings, _warnings, payload = _build(tmp_path, sv, sdc, ["gtop"])
    assert "unmatched_names" not in payload


def test_a_group_whose_guard_fails_is_never_the_bare_form(tmp_path: Path) -> None:
    """Every group guarded off: the command declares nothing."""
    sdc = (
        "create_clock -name a -period 5 [get_ports ca]\n"
        "create_clock -name b -period 5 [get_ports cb]\n"
        "set g {}\n"
        "if {[llength [get_ports -quiet nope]] > 0} { lappend g -group a -group b }\n"
        "if {[llength [get_ports -quiet ca]] > 0} { set x 1 }\n"
        "set_clock_groups -asynchronous -group a {*}$g\n"
    )
    ir = SdcParser().parse(Path("c.sdc"), sdc)
    groups = [n for n in ir.nodes if n.attrs.get("set_type") == "clock_groups"]
    assert [n.attrs["groups"] for n in groups] == [[["a"], ["a"], ["b"]]]
    guard = [{"query": "ports", "name": "nope", "line": 4}]
    assert [n.attrs["group_guards"] for n in groups] == [[None, guard, guard]]
    inactive = clocks.sdc_inactive(
        [(groups[0].id, groups[0].attrs, "c.sdc")],
        lambda _q, _n: [],
        lambda: pytest.fail("no hierarchy needed"),  # type: ignore[arg-type,return-value]
        str,
    )
    assert inactive.groups == {groups[0].id: frozenset({1, 2})}
    assert clocks.active_groups(groups[0].id, groups[0].attrs, inactive) == [["a"]]
    alone = {**groups[0].attrs, "groups": [["a"], ["b"]], "group_guards": [guard, guard]}
    inactive = clocks.sdc_inactive(
        [("x", alone, "c.sdc")],
        lambda _q, _n: [],
        lambda: pytest.fail("unused"),
        str,  # type: ignore[arg-type,return-value]
    )
    assert clocks.active_groups("x", alone, inactive) is None


def _parse(sdc: str) -> tuple[list[tuple[int, str, object]], list[str]]:
    ir = SdcParser().parse(Path("c.sdc"), sdc)
    nodes = [(n.line_span[0], n.name, n.attrs.get("guard")) for n in ir.nodes[1:]]
    return nodes, ir.warnings


def _guard(query: str, name: str, line: int) -> list[dict[str, object]]:
    return [{"query": query, "name": name, "line": line}]


@pytest.mark.parametrize(
    "cond",
    [
        "[llength [get_ports -quiet tck]] > 0",
        "[llength [get_ports -quiet tck]] != 0",
        "[llength [get_ports -quiet tck]] >= 1",
        "[llength [get_ports -quiet tck]]",
        "[sizeof_collection [get_ports -quiet tck]] > 0",
        "[llength [get_ports {tck}]] > 0",
        "[llength [get_ports -quiet $p]] > 0",
    ],
)
def test_the_existence_forms(cond: str) -> None:
    nodes, warnings = _parse(
        f"set p tck\nif {{{cond}}} {{\n  create_clock -name j -period 5 [get_ports tck]\n}}\n"
    )
    assert nodes == [(3, "j", _guard("ports", "tck", 2))]
    assert warnings == []


@pytest.mark.parametrize(
    "cond",
    [
        "[llength [get_ports -quiet tck*]] > 0",  # a glob
        "[llength [get_ports -quiet $unknown]] > 0",  # not known
        "[llength [get_ports -quiet {a b}]] > 0",  # two names
        "[llength [get_ports -quiet tck]] > 1",
        "[llength [get_ports -quiet tck]] > 0 || $x",
        # Absence, get_nets and || are read since #295 (test_sdc_wider_guards).
    ],
)
def test_other_conditions_stay_unknown(cond: str) -> None:
    nodes, warnings = _parse(
        f"if {{{cond}}} {{\n  create_clock -name j -period 5 [get_ports tck]\n}}\n"
    )
    assert nodes == []
    assert warnings == [
        "c.sdc: 1 SDC constraint command(s) inside Tcl control flow not evaluated (line 2); "
        "they constrain nothing"
    ]


def test_guards_combine_and_nest() -> None:
    sdc = (
        "if {[llength [get_ports -quiet a]] > 0 && [llength [get_cells -quiet u/v]] > 0} {\n"
        "  create_clock -name x -period 5 [get_ports a]\n"
        "  if {[llength [get_ports -quiet b]]} {\n"
        "    set_false_path -from [get_ports b]\n"
        "  }\n"
        "} else {\n"
        "  create_clock -name y -period 5 [get_ports c]\n"
        "}\n"
    )
    nodes, warnings = _parse(sdc)
    both = _guard("cells", "u/v", 1) + _guard("ports", "a", 1)
    # The ``else`` runs only when the guard fails: under its negation (#295).
    either = [
        [{**_guard("cells", "u/v", 1)[0], "negate": True}],
        [{**_guard("ports", "a", 1)[0], "negate": True}],
    ]
    assert nodes == [
        (2, "x", both),
        (4, "false_path@3", both + _guard("ports", "b", 3)),
        (7, "y", [{"any": either}]),
    ]
    assert warnings == []


def test_a_variable_the_body_sets_is_forgotten_after_it() -> None:
    sdc = (
        "set p 5\n"
        "if {[llength [get_ports -quiet a]] > 0} {\n"
        "  set p 7\n"
        "  set q 1\n"
        "  create_clock -name x -period $p [get_ports a]\n"
        "}\n"
        "if {$p == 5} { create_clock -name y -period 5 [get_ports y] }\n"
        "if {$q == 1} { create_clock -name z -period 5 [get_ports z] }\n"
        "if {[llength [get_clocks -quiet x]] > 0} { set_false_path -to [get_clocks x] }\n"
    )
    ir = SdcParser().parse(Path("c.sdc"), sdc)
    nodes = {n.name: n.attrs for n in ir.nodes[1:]}
    assert nodes["x"]["period"] == "7"
    # ``$p`` and ``$q`` are not known after the guarded body.
    assert "y" not in nodes and "z" not in nodes
    # A clock created under a guard exists under the same guard.
    paths = [attrs for name, attrs in nodes.items() if name.startswith("false_path@")]
    assert [attrs["guard"] for attrs in paths] == [_guard("ports", "a", 2)]


def test_an_unguarded_clock_of_the_same_name_exists() -> None:
    sdc = (
        "if {[llength [get_ports -quiet a]] > 0} { create_clock -name x -period 5 [get_ports a] }\n"
        "create_clock -name x -period 5 [get_ports b]\n"
        "if {[llength [get_clocks -quiet x]] > 0} { set_false_path -to [get_clocks x] }\n"
    )
    nodes, warnings = _parse(sdc)
    assert nodes[-1][0] == 3 and nodes[-1][1].startswith("false_path@")
    assert nodes[-1][2] is None
    assert warnings == []


def test_a_false_path_whose_guard_fails_is_not_checked(fixtures_dir: Path, tmp_path: Path) -> None:
    """A guarded command that is not read is said once, by its guard: the
    #281 "waives nothing" check does not see it."""
    sdc = _fixture(fixtures_dir, "guard.sdc") + (
        "if {[llength [get_ports -quiet scan_out]] > 0} {\n"
        "  set_false_path -to [get_ports scan_out]\n"
        "  set_case_analysis 0 [get_ports scan_out]\n"
        "}\n"
    )
    _crossings, warnings, payload = _build(tmp_path, _fixture(fixtures_dir, "gtop.sv"), sdc)
    assert payload["unmatched_names"] == [
        {"source": "sdc_guard", "name": "scan_out", "query": "ports", "file": "c.sdc", "line": 7}
    ]
    assert not [w for w in warnings if "waives nothing" in w or "ties nothing" in w]


@pytest.mark.parametrize("check", ["", "-hold ", "-setup "])
def test_a_guarded_half_false_path_waives_nothing(
    check: str, fixtures_dir: Path, tmp_path: Path
) -> None:
    """A guarded ``set_false_path`` whose guard holds is read as an
    unguarded one: in full it declares the crossings (the unsynchronized
    one stays listed, ``declared_async``), with only ``-hold`` / ``-setup``
    it waives nothing (#280)."""
    sdc = _fixture(fixtures_dir, "guard.sdc") + (
        "if {[llength [get_ports -quiet tck]] > 0} {\n"
        f"  set_false_path {check}-from [get_clocks a] -to [get_clocks jtag]\n"
        "}\n"
    )
    crossings, _warnings, payload = _build(tmp_path, _fixture(fixtures_dir, "gtop.sv"), sdc)
    # The half is said after linking (#307), at its own line.
    half = {"source": "sdc_half_false_path", "name": "a jtag", "file": "c.sdc", "line": 8}
    assert payload.get("unmatched_names") == ([half] if check else None)
    if check:
        assert crossings == ["ca -> cb []", "ca -> tck ['synchronized']", "ca -> tck []"]
    else:
        assert crossings == [
            "ca -> cb []",
            "ca -> tck ['declared_async']",
            "ca -> tck ['synchronized', 'suppressed']",
        ]
