"""Warnings that never reached the user (#264).

* ``watch`` printed no build warning; it now prints those ``update`` prints,
  each once while it stays the same.
* An SDC clock whose own object matches no net was named only for the #250
  same-clock generated clocks; every ``create_clock`` /
  ``create_generated_clock`` object is now checked (``sdc_clock`` entries of
  ``unmatched_names``).
* SDC commands inside Tcl control flow were skipped silently (or read with
  their loop variable unset). Simple ``foreach`` / ``if`` are evaluated now;
  the rest is warned about, once per file.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.build import WatchWarnings
from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import summary
from hdl_kgraph.parser.tcl import MAX_SDC_EVAL_COMMANDS, SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "warning_gaps"


def _payload(root: Path) -> dict:
    """The stored clock payload, checked against the NetworkX oracle and the
    SQL fallback."""
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    graph, _f, _m = SqliteStore(db).load()
    assert payload == summary.clock_summary(graph, ())
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload  # NetworkX / SQL parity
    return payload


# -- 2. every SDC clock's objects are checked ---------------------------------


def _clock_tree(root: Path, fixtures_dir: Path, sdc: str = "clock_typo.sdc") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / "sdc_same_clock" / "sdc_same_clock.sv", root / "design.sv")
    shutil.copy(fixtures_dir / _DIR / sdc, root / "clocks.sdc")
    return root


def test_a_dividing_generated_clock_on_no_net_is_named(tmp_path: Path, fixtures_dir: Path) -> None:
    report = run_build(_clock_tree(tmp_path, fixtures_dir))
    assert report.warnings == [
        "SDC clock 'scan_clk' object 'scan_clk_typo' (clocks.sdc:4) matches no net",
        "SDC clock 'div_clk' object 'u_nodiv/clk_o' (clocks.sdc:7) matches no net",
        "SDC clock 'mux_clk' object 'u_nomux/clk_o' (clocks.sdc:9) matches no net",
    ]
    payload = _payload(tmp_path)
    assert list(payload)[-2:] == ["unmatched_name_count", "unmatched_names"]
    assert payload["unmatched_name_count"] == 3
    assert payload["unmatched_names"] == [
        {
            "source": "sdc_clock",
            "name": "scan_clk_typo",
            "clock": "scan_clk",
            "file": "clocks.sdc",
            "line": 4,
        },
        {
            "source": "sdc_clock",
            "name": "u_nodiv/clk_o",
            "clock": "div_clk",
            "file": "clocks.sdc",
            "line": 7,
        },
        {
            "source": "sdc_clock",
            "name": "u_nomux/clk_o",
            "clock": "mux_clk",
            "file": "clocks.sdc",
            "line": 9,
        },
    ]


def test_clocks_that_match_add_nothing(tmp_path: Path, fixtures_dir: Path) -> None:
    """The #250 fixture: every clock object matches, so no key and no warning."""
    root = tmp_path / "t"
    root.mkdir()
    fixture = fixtures_dir / "sdc_same_clock"
    shutil.copy(fixture / "sdc_same_clock.sv", root / "design.sv")
    shutil.copy(fixture / "sdc_same_clock.sdc", root / "clocks.sdc")
    report = run_build(root)
    assert not any("matches no net" in w for w in report.warnings)
    assert "unmatched_names" not in _payload(root)


def test_query_cdc_names_the_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _clock_tree(tmp_path, fixtures_dir)
    run_build(root)
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(root))])
    assert result.exit_code == 0, result.output
    assert "scan_clk_typo (SDC clock scan_clk, clocks.sdc:4)" in result.output
    assert "u_nodiv/clk_o (SDC clock div_clk, clocks.sdc:7)" in result.output


def test_update_names_a_clock_typo_like_build(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _clock_tree(tmp_path, fixtures_dir, "clock_typo.sdc")
    sdc = root / "clocks.sdc"
    good = (
        sdc.read_text()
        .replace("scan_clk_typo", "scan_clk_i")
        .replace("u_nodiv", "u_div")
        .replace("u_nomux", "u_mux")
    )
    sdc.write_text(good)
    run_build(root)
    assert "unmatched_names" not in _payload(root)
    sdc.write_text(good.replace("u_div/clk_o", "u_nodiv/clk_o", 1))  # line 7 again
    report = run_update(root)
    assert report.build is not None
    assert "SDC clock 'div_clk' object 'u_nodiv/clk_o' (clocks.sdc:7) matches no net" in (
        report.build.warnings
    )
    incremental = _payload(root)
    run_build(root)
    assert incremental == _payload(root)  # update == build


# -- 3. SDC inside Tcl control flow --------------------------------------------


def _case_tree(root: Path, fixtures_dir: Path, sdc: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / "case_analysis" / "case_scan.sv", root / "design.sv")
    shutil.copy(fixtures_dir / _DIR / sdc, root / "c.sdc")
    return root


def test_the_issue_foreach_ties_the_net(tmp_path: Path, fixtures_dir: Path) -> None:
    """``foreach x $pins { set_case_analysis 0 [get_pins $x] }`` reads like
    the plain ``set_case_analysis`` of case_scan.sdc."""
    report = run_build(_case_tree(tmp_path / "loop", fixtures_dir, "case_loop.sdc"))
    assert report.preproc_warnings == []
    looped = _payload(tmp_path / "loop")
    plain = tmp_path / "plain"
    plain.mkdir()
    shutil.copy(fixtures_dir / "case_analysis" / "case_scan.sv", plain / "design.sv")
    shutil.copy(fixtures_dir / "case_analysis" / "case_scan.sdc", plain / "c.sdc")
    run_build(plain)
    assert looped == _payload(plain)
    assert looped["static_nets"] == ["ca_dft.scan_mode_o"]
    assert looped["cdc_suspect_count"] == 2


def test_a_condition_on_an_object_query_is_warned_about(tmp_path: Path, fixtures_dir: Path) -> None:
    root = _case_tree(tmp_path, fixtures_dir, "case_query.sdc")
    report = run_build(root)
    expected = (
        "c.sdc: 1 SDC constraint command(s) inside Tcl control flow not evaluated "
        "(line 8); they constrain nothing"
    )
    assert report.preproc_warnings == [expected]
    payload = _payload(root)
    assert "static_nets" not in payload  # not guessed
    assert payload["cdc_suspect_count"] == 3
    # Stored with the file: `status --errors` lists it, and `update` keeps it
    # for the unchanged file.
    (root / "design.sv").write_text((root / "design.sv").read_text() + "\n// edit\n")
    update = run_update(root)
    assert update.build is not None
    assert update.build.preproc_warnings == [expected]
    result = CliRunner().invoke(main, ["status", "--errors", "--db", str(default_db_path(root))])
    assert result.exit_code == 0, result.output
    assert expected in result.output


def _sdc(text: str) -> tuple[list[tuple[str, dict[str, Any]]], list[str]]:
    ir = SdcParser().parse(Path("c.sdc"), text)
    nodes = [(n.name, n.attrs) for n in ir.nodes if n.kind is not NodeKind.FILE]
    return nodes, ir.warnings


def test_foreach_over_literals_pairs_and_lists() -> None:
    nodes, warnings = _sdc(
        "foreach p {a b} { set_false_path -to [get_pins u_$p/d] }\n"
        "foreach {f t} {x1 y1 x2 y2} {\n"
        "    set_false_path -from [get_pins $f/q] -to [get_pins $t/d]\n"
        "}\n"
        "set l {}\n"
        "lappend l c\n"
        "foreach p [list $l {d e}] { set_case_analysis 1 [get_pins $p] }\n"
    )
    assert warnings == []
    assert [(attrs.get("from"), attrs.get("to")) for _n, attrs in nodes] == [
        (None, ["u_a/d"]),
        (None, ["u_b/d"]),
        (["x1/q"], ["y1/d"]),
        (["x2/q"], ["y2/d"]),
        (None, ["c"]),
        (None, ["d", "e"]),
    ]
    # One node per run of a command, each with its own id.
    ir = SdcParser().parse(Path("c.sdc"), "foreach p {a b} { create_clock -name k [get_ports $p] }")
    assert len({n.id for n in ir.nodes}) == len(ir.nodes) == 3


@pytest.mark.parametrize(
    ("cond", "taken"),
    [
        ("1", "then"),
        ("0", "else"),
        ('{$mode eq "func"}', "then"),
        ('{$mode ne "func"}', "else"),
        ("{[llength $pins] > 1}", "then"),
        ("{[llength $pins] == 0 || $n >= 3}", "then"),
        ("{!($n)}", None),
        ("{[llength $pins] > 1 && [llength $cells] > 0}", None),
        ("{[llength $pins] > 5 && [llength $cells] > 0}", "else"),
        ("{[info exists n]}", None),
    ],
)
def test_if_conditions(cond: str, taken: str | None) -> None:
    nodes, warnings = _sdc(
        "set mode func\n"
        "set n 3\n"
        "set pins [list a b]\n"
        "set cells [get_cells -quiet *]\n"
        f"if {cond} {{\n"
        "    set_false_path -to [get_pins then/d]\n"
        "} else {\n"
        "    set_false_path -to [get_pins else/d]\n"
        "}\n"
    )
    if taken is None:
        assert nodes == []
        assert warnings == [
            "c.sdc: 2 SDC constraint command(s) inside Tcl control flow not evaluated "
            "(line 6, 8); they constrain nothing"
        ]
    else:
        assert [attrs["to"] for _n, attrs in nodes] == [[f"{taken}/d"]]
        assert warnings == []


def test_what_is_not_evaluated_is_counted_and_forgotten() -> None:
    nodes, warnings = _sdc(
        "set p u_a\n"
        "foreach x [get_pins -quiet -filter {REF_PIN_NAME == D}] {\n"
        "    set p u_b\n"
        "    set_false_path -to $x\n"
        "}\n"
        "while {1} { set_false_path -to [get_pins w/d] }\n"
        "proc f {} { create_clock -name c [get_ports c] }\n"
        "set_false_path -to [get_pins $p/d]\n"
    )
    # `p` may have been set by the loop: its use is not guessed either way,
    # and the command is not read at all (#270).
    assert nodes == []
    assert warnings == [
        "c.sdc: 3 SDC constraint command(s) inside Tcl control flow not evaluated "
        "(line 4, 6, 7); they constrain nothing",
        "c.sdc: 1 SDC constraint command(s) with an argument not evaluated ({*}, "
        "[list ...] or an unknown variable; line 8); they constrain nothing",
    ]


def test_braces_comments_and_a_runaway_loop() -> None:
    # A multi-line command stays one command; a `;` in a comment starts none.
    nodes, warnings = _sdc(
        "# a comment; set_false_path -to [get_pins nope/d]\n"
        "set_clock_groups -asynchronous \\\n"
        "    -group {clk_a\n"
        "            clk_b} -group {clk_c}\n"
    )
    assert warnings == []
    assert [attrs.get("groups") for _n, attrs in nodes] == [[["clk_a", "clk_b"], ["clk_c"]]]
    # An unclosed brace: read line by line, as before.
    nodes, _w = _sdc("set_false_path -to [get_pins a/d]\nset x {\n")
    assert [attrs["to"] for _n, attrs in nodes] == [["a/d"]]
    # A loop past the evaluation cap stops and is warned about.
    big = " ".join(str(i) for i in range(MAX_SDC_EVAL_COMMANDS + 10))
    nodes, warnings = _sdc(f"foreach i {{{big}}} {{ set_false_path -to [get_pins u_$i/d] }}\n")
    assert 0 < len(nodes) <= MAX_SDC_EVAL_COMMANDS
    assert len(warnings) == 1


# -- 1. watch prints the build warnings ----------------------------------------


def test_watch_warnings_are_not_repeated() -> None:
    seen = WatchWarnings()
    assert seen.fresh(["a", "b"]) == ["a", "b"]
    assert seen.fresh(["a", "b"]) == []  # unchanged: not repeated
    assert seen.fresh(["b", "c"]) == ["c"]
    assert seen.fresh([]) == []
    assert seen.fresh(["a"]) == ["a"]  # gone, then back: printed again


def test_watch_prints_the_update_warnings(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``watch`` prints what ``update`` prints, each warning once while it
    stays: a typo, an unrelated edit (not repeated), the fix, the typo back."""
    root = _clock_tree(tmp_path, fixtures_dir)
    sdc = root / "clocks.sdc"
    typo = sdc.read_text()
    fixed = typo.replace("scan_clk_typo", "scan_clk_i")

    def touch() -> None:
        (root / "design.sv").write_text((root / "design.sv").read_text() + "\n")

    edits: list[Callable[[], None]] = [
        lambda: None,
        touch,
        lambda: sdc.write_text(fixed),
        lambda: sdc.write_text(typo),
    ]
    update_warnings: list[list[str]] = []

    def fake_run_watch(source: Path, *, on_report: Any, options: Any, **_kw: Any) -> None:
        for edit in edits:
            edit()
            report = run_update(source, options=options)
            assert report.build is not None
            update_warnings.append(report.build.warnings)
            on_report(report)

    monkeypatch.setattr("hdl_kgraph.watch.run_watch", fake_run_watch)
    result = CliRunner().invoke(main, ["watch", str(root)])
    assert result.exit_code == 0, result.output
    printed = [line for line in result.stderr.splitlines() if line.startswith("warning: ")]
    scan = "warning: SDC clock 'scan_clk' object 'scan_clk_typo' (clocks.sdc:4) matches no net"
    assert [f"warning: {w}" for w in update_warnings[0]] == printed[:3]  # as `update`
    assert scan in printed[:3]
    assert update_warnings[1] == update_warnings[0]  # unchanged: not printed again
    assert scan not in update_warnings[2]
    assert printed[3:] == [scan]  # back after the fix: printed again
