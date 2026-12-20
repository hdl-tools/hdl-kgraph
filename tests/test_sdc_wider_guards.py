"""#295: the SDC existence guards #283 left unread.

#283 reads the commands under ``if {[llength [get_ports -quiet NAME]] > 0}``
and decides the guard at analysis time. This reads the other forms the same
way: an absence test (``== 0``, ``!``), the ``else`` branch of a guarded
``if`` (the guard's negation), ``get_nets`` / ``get_pins`` existence, ``||``
of existence tests and a ``[llength $list]`` comparison only the list's
guarded chunks decide. Each, with its guard true or false, gives the payload
of the equivalent unguarded SDC (or of none), plus a ``sdc_guard`` entry
when false. The CLOCKED_BY ``sdc_create_clock`` promotion decides the guards
with the configured tops too.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, sdc_backed_clocks_sql

_DIR = "sdc_wider_guards"

#: The payload keys a failed guard adds (its ``sdc_guard`` entry).
_UNMATCHED = ("unmatched_name_count", "unmatched_names")


def _fixture(fixtures_dir: Path, name: str) -> str:
    return (fixtures_dir / _DIR / name).read_text()


def _build(root: Path, sv: str, sdc: str, tops: list[str] | None = None) -> tuple[dict, set[str]]:
    """The clock payload (the SQL one checked against the NetworkX one) and
    the clock nets the SDC clocks back."""
    root.mkdir(exist_ok=True)
    (root / "wtop.sv").write_text(sv)
    (root / "c.sdc").write_text(sdc)
    run_build(root, options=BuildOptions(top=tops or []))
    db = default_db_path(root)
    g, _f, _m = SqliteStore(db).load()
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
        inactive = clocks.graph_sdc_inactive(g, tops or [])
        backed = clocks.graph_sdc_backed_clocks(clocks.sdc_active(g, inactive))
        assert sdc_backed_clocks_sql(conn, None, tops or []) == backed
    assert summary.clock_summary(g, tops or []) == payload
    return payload, {g.nodes[clock]["name"] for _src, clock in backed}


def _without_guard_entries(payload: dict) -> dict:
    return {k: v for k, v in payload.items() if k not in _UNMATCHED}


def _entry(query: str, name: str, line: int, negate: bool = False) -> dict[str, object]:
    row: dict[str, object] = {
        "source": "sdc_guard",
        "name": name,
        "query": query,
        "file": "c.sdc",
        "line": line,
    }
    if negate:
        row["negate"] = True
    return row


def _add_jtck(sv: str) -> str:
    return sv.replace("ca, cb, tck, d", "ca, cb, tck, jtck, d")


def _drop_tck(sv: str) -> str:
    return sv.replace("ca, cb, tck, d", "ca, cb, ztck, d").replace(".tck(tck)", ".tck(ztck)")


def _rename_u_j(sv: str) -> str:
    return sv.replace("u_j(", "u_k(")


@pytest.mark.parametrize(
    ("sdc", "true_entries", "false_edit", "false_entries"),
    [
        ("absent.sdc", [], _add_jtck, [_entry("ports", "jtck", 5, negate=True)]),
        (
            "else.sdc",
            [_entry("ports", "jtck", 5)],
            _add_jtck,
            [_entry("ports", "jtck", 5, negate=True)],
        ),
        ("nets.sdc", [], _rename_u_j, [_entry("nets", "u_j/s1", 4)]),
        ("pins.sdc", [], _rename_u_j, [_entry("pins", "u_j/tck", 4)]),
        ("or.sdc", [], _drop_tck, [_entry("ports", "jtck", 4), _entry("ports", "tck", 4)]),
        ("chunk.sdc", [], _drop_tck, [_entry("ports", "tck", 5)]),
    ],
    ids=["absence", "else", "nets", "pins", "or", "chunk"],
)
def test_each_form_reads_as_the_unguarded_sdc(
    fixtures_dir: Path,
    tmp_path: Path,
    sdc: str,
    true_entries: list[dict[str, object]],
    false_edit: object,
    false_entries: list[dict[str, object]],
) -> None:
    sv = _fixture(fixtures_dir, "wtop.sv")
    text = _fixture(fixtures_dir, sdc)
    assert SdcParser().parse(Path("c.sdc"), text).warnings == []

    # The guard holds: the unguarded SDC's payload, and its CLOCKED_BY evidence.
    want, want_backed = _build(tmp_path / "plain", sv, _fixture(fixtures_dir, "plain.sdc"))
    got, got_backed = _build(tmp_path / "true", sv, text)
    assert _without_guard_entries(got) == want
    assert got.get("unmatched_names", []) == true_entries
    assert got_backed == want_backed == {"ca", "cb", "tck"}
    assert any(e.get("declared_async") for e in got["cdc_suspects"])

    # The guard fails: nothing is read, and the entry says why.
    edited = false_edit(sv)  # type: ignore[operator]
    want, want_backed = _build(tmp_path / "base", edited, _fixture(fixtures_dir, "base.sdc"))
    got, got_backed = _build(tmp_path / "false", edited, text)
    assert _without_guard_entries(got) == _without_guard_entries(want)
    assert got["unmatched_names"] == false_entries
    assert got_backed == want_backed == {"ca", "cb"}


def test_the_warnings_name_what_a_failed_guard_needs(fixtures_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "w"
    root.mkdir()
    (root / "wtop.sv").write_text(_add_jtck(_fixture(fixtures_dir, "wtop.sv")))
    (root / "c.sdc").write_text(_fixture(fixtures_dir, "else.sdc"))
    report = run_build(root)
    assert (
        "SDC guard get_ports -quiet 'jtck' (c.sdc:5) matches a top-level port; "
        "the SDC commands that need it absent are not read"
    ) in report.warnings
    root = tmp_path / "n"
    root.mkdir()
    (root / "wtop.sv").write_text(_rename_u_j(_fixture(fixtures_dir, "wtop.sv")))
    (root / "c.sdc").write_text(_fixture(fixtures_dir, "nets.sdc"))
    report = run_build(root)
    assert (
        "SDC guard get_nets -quiet 'u_j/s1' (c.sdc:4) matches no net from a top-level unit; "
        "the SDC commands under it are not read"
    ) in report.warnings


def test_a_black_box_pin_exists(tmp_path: Path) -> None:
    """``get_pins u_pll/CLKOUT`` of a cell whose module is not parsed (#271)
    exists when the cell binds that port."""
    sv = (
        "module wtop(input logic ca, cb, ref_clk, d, output logic qb, qt);\n"
        "  logic dq, pll_clk;\n"
        "  vendor_pll u_pll(.CLKIN(ref_clk), .CLKOUT(pll_clk));\n"
        "  always_ff @(posedge ca) dq <= d;\n"
        "  always_ff @(posedge cb) qb <= dq;\n"
        "  always_ff @(posedge pll_clk) qt <= dq;\n"
        "endmodule\n"
    )
    sdc = (
        "create_clock -name a -period 10 [get_ports ca]\n"
        "create_clock -name b -period 10 [get_ports cb]\n"
        "if {[llength [get_pins -quiet u_pll/CLKOUT]] > 0} {\n"
        "  create_clock -name p -period 4 [get_pins u_pll/CLKOUT]\n"
        "}\n"
        "if {[llength [get_pins -quiet u_pll/LOCKED]] > 0} {\n"
        "  set_clock_groups -asynchronous -group a -group b\n"
        "}\n"
    )
    payload, backed = _build(tmp_path / "bb", sv, sdc)
    assert backed == {"ca", "cb", "pll_clk"}
    assert payload["unmatched_names"] == [_entry("pins", "u_pll/LOCKED", 6)]


def test_the_clock_evidence_reads_the_configured_tops(tmp_path: Path) -> None:
    """A testbench wraps the design: only the configured top makes ``tck``
    a top-level port, for the CLOCKED_BY promotion (#223) as for the
    payload. The flop's clock evidence is the 0.4 two-edge heuristic."""
    sv = (
        "module etop(input logic tck, pre, d, output logic q);\n"
        "  always @(posedge tck or posedge pre) q <= d;\n"
        "endmodule\n"
        "module tb;\n  logic tck, pre, d, q;\n  etop u_dut(.*);\nendmodule\n"
    )
    sdc = (
        "if {[llength [get_ports -quiet tck]] > 0} {\n"
        "  create_clock -name jtag -period 100 [get_ports tck]\n"
        "}\n"
    )

    def tck_confidence(root: Path) -> list[float]:
        g, _f, _m = SqliteStore(default_db_path(root)).load()
        return [
            d["confidence"]
            for _u, v, d in g.edges(data=True)
            if d["kind"] is EdgeKind.CLOCKED_BY and g.nodes[v]["name"] == "tck"
        ]

    _payload, backed = _build(tmp_path / "tb", sv, sdc)
    assert backed == set()
    assert tck_confidence(tmp_path / "tb") == [0.4]
    _payload, backed = _build(tmp_path / "top", sv, sdc, ["etop"])
    assert backed == {"tck"}
    assert tck_confidence(tmp_path / "top") == [1.0]


def _parse(sdc: str) -> tuple[list[tuple[int, str, object]], list[str]]:
    ir = SdcParser().parse(Path("c.sdc"), sdc)
    nodes = [(n.line_span[0], n.name, n.attrs.get("guard")) for n in ir.nodes[1:]]
    return nodes, ir.warnings


def _lit(query: str, name: str, line: int, negate: bool = False) -> dict[str, object]:
    out: dict[str, object] = {"query": query, "name": name, "line": line}
    if negate:
        out["negate"] = True
    return out


@pytest.mark.parametrize(
    "cond",
    [
        "[llength [get_ports -quiet tck]] == 0",
        "[llength [get_ports -quiet tck]] < 1",
        "[sizeof_collection [get_ports -quiet tck]] <= 0",
        "![llength [get_ports -quiet tck]]",
        "!([llength [get_ports -quiet tck]] > 0)",
    ],
)
def test_the_absence_forms(cond: str) -> None:
    nodes, warnings = _parse(f"if {{{cond}}} {{\n  set_false_path -to [get_ports x]\n}}\n")
    if cond.startswith("!("):
        # A parenthesised expression is not read: unknown, as before.
        assert nodes == [] and warnings
        return
    assert nodes == [(2, "false_path@1", [_lit("ports", "tck", 1, negate=True)])]
    assert warnings == []


def test_elseif_chains_read_each_branch_under_what_reaches_it() -> None:
    sdc = (
        "if {[llength [get_cells -quiet u0]] > 0} {\n"
        "  set_false_path -to [get_ports a]\n"
        "} elseif {[llength [get_nets -quiet u1/q]] > 0 &&\n"
        "          [llength [get_pins -quiet u2/d]] > 0} {\n"
        "  set_false_path -to [get_ports b]\n"
        "} elseif {0} {\n"
        "  set_false_path -to [get_ports c]\n"
        "} else {\n"
        "  set_false_path -to [get_ports d]\n"
        "}\n"
    )
    nodes, warnings = _parse(sdc)
    no_u0 = _lit("cells", "u0", 1, negate=True)
    assert nodes == [
        (2, "false_path@1", [_lit("cells", "u0", 1)]),
        (5, "false_path@2", [no_u0, _lit("nets", "u1/q", 3), _lit("pins", "u2/d", 3)]),
        (
            9,
            "false_path@3",
            [
                no_u0,
                {
                    "any": [
                        [_lit("nets", "u1/q", 3, negate=True)],
                        [_lit("pins", "u2/d", 3, negate=True)],
                    ]
                },
            ],
        ),
    ]
    assert warnings == []


def test_a_clock_created_in_both_branches_exists_when_either_holds() -> None:
    sdc = (
        "if {[llength [get_ports -quiet a]] > 0} {\n"
        "  create_clock -name x -period 5 [get_ports a]\n"
        "} else {\n"
        "  create_clock -name x -period 5 [get_ports b]\n"
        "}\n"
        "if {[llength [get_clocks -quiet x]] > 0} { set_false_path -to [get_clocks x] }\n"
    )
    nodes, warnings = _parse(sdc)
    either = {"any": [[_lit("ports", "a", 1)], [_lit("ports", "a", 1, negate=True)]]}
    assert nodes[-1][0] == 6 and nodes[-1][1].startswith("false_path@")
    assert nodes[-1][2] == [either]
    assert warnings == []


@pytest.mark.parametrize(
    "cond",
    [
        "[llength [get_nets -quiet -filter {name =~ *q} *]] > 0",  # a filter
        "[llength [get_pins -quiet u0/*]] > 0",  # a glob
        "[llength [get_ports -quiet tck]] > 0 || $x",  # one side unknown
        "[llength [get_ports -quiet tck]] > 1",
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


def test_a_chunk_comparison_with_too_many_guards_stays_unknown() -> None:
    lines = ["set g {}"]
    for i in range(5):
        lines.append(f"if {{[llength [get_ports -quiet p{i}]] > 0}} {{ lappend g c{i} }}")
    lines.append("if {[llength $g] > 2} { set_false_path -to [get_ports x] }")
    nodes, warnings = _parse("\n".join(lines) + "\n")
    assert nodes == []
    assert warnings and "(line 7)" in warnings[0]
    nodes, warnings = _parse("\n".join(lines[:5] + lines[6:]) + "\n")
    assert len(nodes) == 1 and nodes[0][2] is not None
    assert warnings == []
