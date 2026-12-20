"""#326: a unique prefix of a ``get_*`` query option reads as the option.

Vivado, DC/PrimeTime and OpenSTA take any unambiguous prefix of an option,
and constraint files use them: ``get_clocks -include ca`` is ``get_clocks
-include_generated_clocks ca``. Since #309 a flag not in ``_QUERY_FLAGS``
makes the query not known, so ``set_clock_groups -group [get_clocks
-include ca]`` was dropped whole and its asynchronous declaration lost.
A prefix is now judged against all of that query's options
(``parser.tcl._QUERY_OPTIONS``): one shared by two options (``get_nets -h``:
``-hierarchical`` or ``-hsc``), or naming an option not modelled
(``-reg`` for ``-regexp``), still makes the command not read, with the
warning naming the word as written.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.tcl import SdcParser, _canonical_flag, _query_args
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_query_abbrev"


def _sdc(text: str) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """The nodes by name and the warnings of one SDC file."""
    ir = SdcParser().parse(Path("c.sdc"), text)
    nodes = {n.name: n.attrs for n in ir.nodes if n.kind is not NodeKind.FILE}
    return nodes, ir.warnings


@pytest.mark.parametrize(
    ("query", "word", "option"),
    [
        ("get_clocks", "-include", "-include_generated_clocks"),
        ("get_clocks", "-i", "-include_generated_clocks"),
        ("get_clocks", "-include_gen", "-include_generated_clocks"),
        ("get_clocks", "-include_generated_clocks", "-include_generated_clocks"),
        ("get_ports", "-q", "-quiet"),
        ("get_pins", "-verb", "-verbose"),
        ("get_cells", "-hi", "-hierarchical"),
        ("get_nets", "-noc", "-nocase"),
        ("get_nets", "-reg", "-regexp"),
        # Ambiguous: -hierarchical or -hsc. get_clocks has one -n option.
        ("get_nets", "-h", "-h"),
        ("get_clocks", "-n", "-nocase"),
        # get_cells' -include is -include_replicated_objects, not generated clocks.
        ("get_cells", "-include", "-include_replicated_objects"),
        # A prefix of no option, and a word longer than every option.
        ("get_ports", "-incl", "-incl"),
        ("get_clocks", "-quieter", "-quieter"),
        ("get_clocks", "-", "-"),
        ("all_clocks", "-q", "-q"),
    ],
)
def test_canonical_flag(query: str, word: str, option: str) -> None:
    assert _canonical_flag(query, word) == option


def test_query_args_drop_a_unique_prefix_of_a_modelled_flag() -> None:
    assert _query_args("get_clocks", ["-include", "ca"]) == ["ca"]
    assert _query_args("get_clocks", ["-include_gen", "-q", "{ca cb}"]) == ["{ca cb}"]
    assert _query_args("get_pins", ["-hier", "u/q"]) == ["u/q"]
    assert _query_args("get_pins", ["-hi", "-nocase", "u/q"]) == ["u/q"]
    # Still exact for the words #309 accepts on any query.
    assert _query_args("get_ports", ["-hier", "-quiet", "d"]) == ["d"]


@pytest.mark.parametrize(
    ("query", "args"),
    [
        ("get_nets", ["-h", "a_q"]),  # -hierarchical or -hsc
        ("get_clocks", ["-reg", "c.*"]),  # -regexp: not modelled
        ("get_ports", ["-incl", "d"]),  # no option
        ("get_cells", ["-include", "u_x"]),  # -include_replicated_objects
    ],
)
def test_query_args_keep_other_prefixes_unknown(query: str, args: list[str]) -> None:
    assert _query_args(query, args) is None


def test_an_abbreviated_include_generated_clocks_keeps_the_groups() -> None:
    nodes, warnings = _sdc(_fixture("abbrev.sdc").read_text())
    assert warnings == []
    (groups,) = [attrs for name, attrs in nodes.items() if name.startswith("clock_groups@")]
    assert groups["groups"] == [["ca"], ["cb"]]
    assert groups["include_generated_clocks"] == [["ca"], []]
    full, _ = _sdc(_fixture("full.sdc").read_text())
    assert {k: v for k, v in nodes.items() if "@" not in k} == {
        k: v for k, v in full.items() if "@" not in k
    }


def test_abbreviated_quiet_reads_in_existence_guards() -> None:
    nodes, warnings = _sdc(
        "create_clock -name ca -period 10 [get_ports clk_a]\n"
        "if {[llength [get_ports -q clk_a]] > 0} { set_false_path -to [get_ports o] }\n"
        "foreach p [get_ports -qui d] { set_case_analysis 0 $p }\n"
        "if {[llength [get_clocks -q ca]] > 0} { set_false_path -to [get_ports o2] }\n"
    )
    assert warnings == []
    paths = sorted(
        str(attrs["to"]) for name, attrs in nodes.items() if name.startswith("false_path@")
    )
    assert paths == ["['o']", "['o2']"]
    (case,) = [attrs for name, attrs in nodes.items() if name.startswith("case_analysis@")]
    assert case["to"] == ["d"]


@pytest.mark.parametrize(
    ("query", "flag"),
    [
        ("[get_nets -h a_q]", "-h"),
        ("[get_clocks -reg {c.}]", "-reg"),
        ("[get_ports -incl d]", "-incl"),
        ("{x [get_cells -include u_x]}", "-include"),
    ],
)
def test_an_ambiguous_or_unknown_prefix_drops_the_command(query: str, flag: str) -> None:
    nodes, warnings = _sdc(f"set_false_path -through {query}\n")
    assert nodes == {}
    assert warnings == [
        "c.sdc: 1 SDC command(s) with an object query option not modelled "
        f"({flag}; line 1); they constrain nothing"
    ]


def _fixture(name: str) -> Path:
    return Path(__file__).parent / "fixtures" / _DIR / name


def _payload(root: Path, sdc: str) -> tuple[dict[str, Any], Any]:
    root.mkdir()
    (root / "top.sv").write_text(_fixture("top.sv").read_text())
    (root / "c.sdc").write_text(_fixture(sdc).read_text())
    report = run_build(root)
    db = default_db_path(root)
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    g, _f, _m = SqliteStore(db).load()
    assert summary.clock_summary(g) == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, report


def test_issue_repro_declares_both_crossings_async(tmp_path: Path) -> None:
    abbrev, report = _payload(tmp_path / "abbrev", "abbrev.sdc")
    full, _ = _payload(tmp_path / "full", "full.sdc")
    assert report.preproc_warnings == []
    assert abbrev == full
    assert abbrev["cdc_suspect_count"] == 2
    assert {s["signal_name"]: s.get("declared_async") for s in abbrev["cdc_suspects"]} == {
        "a_q": True,
        "g_q": True,
    }


def test_an_ambiguous_prefix_waives_nothing(tmp_path: Path) -> None:
    payload, report = _payload(tmp_path / "ambiguous", "ambiguous.sdc")
    assert payload["cdc_suspect_count"] == 2
    assert report.preproc_warnings == [
        "c.sdc: 1 SDC command(s) with an object query option not modelled "
        "(-h; line 4); they constrain nothing"
    ]
    # The nearest unique prefix, -hi, is -hierarchical: the path is read.
    root = tmp_path / "hi"
    root.mkdir()
    (root / "top.sv").write_text(_fixture("top.sv").read_text())
    (root / "c.sdc").write_text(_fixture("ambiguous.sdc").read_text().replace("-h ", "-hi "))
    hi_report = run_build(root)
    hi = json.loads(SqliteStore(default_db_path(root)).load_summary("clock_domains") or "{}")
    assert hi_report.preproc_warnings == []
    assert hi["cdc_suspect_count"] == 1
