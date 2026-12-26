"""A concurrent VHDL assignment that waits for a clock edge is a register (#519).

``q <= a_q when rising_edge(clk_b);`` used to be stored as combinational logic,
so every crossing from or into it was hidden. Beyond the crossing itself, most
cases here are about what must not read as a synchronizer.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser import vhdl
from hdl_kgraph.parser.vhdl import VhdlParser
from hdl_kgraph.pipeline import VHDL_REGISTERS_META, default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "vhdl_register"


def _payload(root: Path) -> dict[str, Any]:
    """The clock summary, on which both builders and the database agree."""
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _build(fixtures_dir: Path, name: str, root: Path) -> dict[str, Any]:
    shutil.copy(fixtures_dir / _DIR / name, root)
    run_build(root)
    return _payload(root)


def _verdict(entry: dict[str, Any]) -> str:
    sync = entry["synchronizer"]
    return f"{sync['kind']}/{sync['stages']}" if sync else str(entry["why"])


_FORMS = {
    # The same register, in each form that has a clock.
    "control": "no_synchronizer",
    "launch": "no_synchronizer",
    "capture": "no_synchronizer",
    "both": "no_synchronizer",
    "event": "no_synchronizer",
    "stable": "no_synchronizer",
    "selected_name": "no_synchronizer",
    "negated": "logic_in_chain",
    "async_reset": "no_synchronizer",
    "enabled": "no_synchronizer",
    "guarded_block": "no_synchronizer",
    # Synchronizers.
    "sync": "n_flop/2",
    "sync_reset": "n_flop/2",
    # What is none: one flop that holds its value, logic whatever its name says,
    # a first stage read elsewhere, an enable, and loads without the edge.
    "hold": "no_synchronizer",
    "sync_name": "logic_in_chain",
    "middle_used": "logic_in_chain",
    "as_enable": "logic_in_chain",
    "async_load": "logic_in_chain",
    "without_edge": "logic_in_chain",
    "other_value": "logic_in_chain",
    "shift": "n_flop/2",
}


def test_every_form_lists_its_crossing(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(fixtures_dir, "forms.vhd", tmp_path)
    found = {
        e["signal_id"].rpartition(":")[2].partition("_r.")[0]: _verdict(e)
        for e in payload["cdc_suspects"]
    }
    assert payload["cdc_suspect_count"] == len(_FORMS)
    assert {
        (e["signal_name"], e["driver_domain"], e["reader_domain"]) for e in payload["cdc_suspects"]
    } == {("a_q", "clk_a", "clk_b")}
    assert payload["cdc_analysis"] == "complete"
    assert found == _FORMS


def test_the_reset_form_is_a_reset_crossing(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _build(fixtures_dir, "reset.vhd", tmp_path)
    [crossing] = payload["cdc_suspects"]
    assert (crossing["signal_name"], crossing["reader_domain"]) == ("rst_a_n", "clk_b")
    assert payload["rdc_count"] == 1
    [entry] = payload["rdc_crossings"]
    assert (entry["launch_domains"], entry["reset_domains"], entry["resets"]) == (
        ["clk_a"],
        ["clk_b"],
        ["r.rst_a_n"],
    )


def test_an_assignment_without_an_edge_stays_combinational(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    payload = _build(fixtures_dir, "comb.vhd", tmp_path)
    assert [(d["clock"], d["process_count"]) for d in payload["domains"]] == [
        ("clk_a", 1),
        ("clk_b", 1),
    ]
    [crossing] = payload["cdc_suspects"]
    assert (crossing["signal_name"], _verdict(crossing)) == ("y", "logic_before_sync")


def test_a_synchronized_asynchronous_clear_is_no_capture_enable(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """`kill` is synchronized, but the data is loaded whatever its level."""
    payload = _build(fixtures_dir, "clear.vhd", tmp_path)
    assert {e["signal_name"]: _verdict(e) for e in payload["cdc_suspects"]} == {
        "req_q": "n_flop/2",
        "a_q": "no_synchronizer",
        "e_q": "handshake/None",
    }


def _statement(text: str) -> tuple[dict[EdgeKind, dict[str, dict[str, Any]]], tuple[Any, Any]]:
    """The refs of the assignment *text* by kind and name, and its facts
    (``assigns``, ``cond_reads``)."""
    ir = VhdlParser().parse(
        Path("t.vhd"), f"architecture r of e is\nbegin\n{text}\nend architecture;\n"
    )
    assert ir.parse_error_count == 0
    [proc] = [n for n in ir.nodes if n.kind is NodeKind.PROCESS]
    refs: dict[EdgeKind, dict[str, dict[str, Any]]] = {}
    for ref in ir.unresolved_refs:
        if ref.src_id == proc.id:
            attrs = {**ref.attrs, "confidence": ref.confidence}
            refs.setdefault(ref.edge_kind, {})[ref.target_name] = attrs
    return refs, (proc.attrs.get("assigns"), proc.attrs.get("cond_reads"))


@pytest.mark.parametrize(
    ("text", "clocks", "resets", "reads"),
    [
        ("q <= d when rising_edge(clk);", {"clk": "posedge"}, {}, {"d"}),
        ("q <= d when falling_edge(clk);", {"clk": "negedge"}, {}, {"d"}),
        ("q <= d when CLK'EVENT and Clk = '0';", {"clk": "negedge"}, {}, {"d"}),
        ("q <= d when clk'event and clk = ACTIVE;", {"clk": None}, {}, {"d", "active"}),
        ("q <= d when rising_edge(clks(i));", {"clks": "posedge"}, {}, {"d", "i"}),
        ("q <= d when rising_edge(c.clk) and c.en = '1';", {"c": "posedge"}, {}, {"d", "c"}),
        # The clock is read where it is data.
        ("q <= clk when rising_edge(clk);", {"clk": "posedge"}, {}, {"clk"}),
        (
            "q <= a when rising_edge(c1) else b when rising_edge(c2);",
            {"c1": "posedge", "c2": "posedge"},
            {},
            {"a", "b"},
        ),
        # A constant loaded by a reset-named level before the edge.
        (
            "q <= '0' when not rst_n else d when rising_edge(clk);",
            {"clk": "posedge"},
            {"rst_n": (True, 1.0)},
            {"d", "rst_n"},
        ),
        (
            "q <= (others => '0') when ('1' = rst) else d when rising_edge(clk);",
            {"clk": "posedge"},
            {"rst": (True, 1.0)},
            {"d", "rst"},
        ),
        (
            "q <= INIT when rst = '1' or por = '1' else d when rising_edge(clk);",
            {"clk": "posedge"},
            {"rst": (True, 0.4)},
            {"d", "rst", "por", "init"},
        ),
        # Any other net keeps its launch domains, which a reset hands on to nothing.
        (
            "q <= '0' when kill = '1' else d when rising_edge(clk);",
            {"clk": "posedge"},
            {},
            {"d", "kill"},
        ),
        # A synchronous reset, as in a process.
        (
            "q <= d and rst when rising_edge(clk);",
            {"clk": "posedge"},
            {"rst": (False, 0.4)},
            {"d", "rst"},
        ),
        # No clock edge.
        ("q <= d when sel = '1' else '0';", {}, {}, {"d", "sel"}),
        ("q <= d when sel'event else a;", {}, {}, {"d", "sel", "a"}),
        ("q <= d when clk'stable and clk = '1';", {}, {}, {"d", "clk"}),
        ("q <= d;", {}, {}, {"d"}),
        ("b : block (en = '1') begin q <= guarded d; end block;", {}, {}, {"d"}),
        # The guard counts for `guarded` assignments, the innermost first.
        ("b : block (rising_edge(clk)) begin q <= d; end block;", {}, {}, {"d"}),
        (
            "b : block (rising_edge(clk) and en = '1') begin\nc : block begin\n"
            "q <= guarded d;\nend block; end block;",
            {"clk": "posedge"},
            {},
            {"d", "en"},
        ),
    ],
)
def test_the_edges_of_one_statement(
    text: str,
    clocks: dict[str, str | None],
    resets: dict[str, tuple[bool, float]],
    reads: set[str],
) -> None:
    refs, facts = _statement(text)
    assert {n: a.get("edge") for n, a in refs.get(EdgeKind.CLOCKED_BY, {}).items()} == clocks
    assert {
        n: (a["is_async"], a["confidence"]) for n, a in refs.get(EdgeKind.RESETS, {}).items()
    } == resets
    assert refs[EdgeKind.READS].keys() == reads
    assert refs[EdgeKind.DRIVES].keys() == {"q"}
    if not clocks:  # what it is made of, as for any assignment (#796)
        assigns, conds = facts
        assert (assigns is None) == ("guarded" in text)
        assert {name for _q, _op, data, _i in assigns or [] for name in data} <= reads
        assert set(conds or []) <= reads


@pytest.mark.parametrize(
    ("text", "assigns", "cond_reads"),
    [
        ("q <= d(3) when rising_edge(clk);", [["q", "copy", ["d"], []]], []),
        (
            "q <= ('0' & d) & e after 1 ns when rising_edge(clk);",
            [["q", "copy", ["d", "e"], []]],
            [],
        ),
        ("q <= d(i) when rising_edge(clk);", [["q", "logic", ["d", "i"], []]], []),
        ("q <= d'delayed when rising_edge(clk);", [["q", "logic", ["d"], []]], []),
        ("q <= d, not d after 1 ns when rising_edge(clk);", [["q", "logic", ["d"], []]], []),
        (
            "q <= d when rising_edge(clk) and (a = '1' or rst = '0');",
            [["q", "copy", ["d"], []]],
            ["a"],
        ),
        (
            "q <= '0' when rst = '1' else d when rising_edge(clk) else q;",
            [["q", "copy", [], []], ["q", "copy", ["d"], []]],
            [],
        ),
        (
            "q <= a when rising_edge(c1) else b when rising_edge(c2);",
            [["q", "logic", ["a", "b"], []]],
            [],
        ),
        (
            "q <= '0' when kill = '1' else d when rising_edge(clk) and a = '1';",
            [["q", "copy", [], []], ["q", "copy", ["d"], []], ["q", "logic", ["kill"], []]],
            ["a"],
        ),
        ("q <= q & d when rising_edge(clk);", [["q", "logic", ["d", "q"], []]], []),
    ],
)
def test_the_facts_of_one_statement(
    text: str, assigns: list[Any] | None, cond_reads: list[str] | None
) -> None:
    assert _statement(text)[1] == (assigns, cond_reads)


# -- update of a database built before --------------------------------------------------


@pytest.mark.parametrize("edited", [False, True], ids=["no_change", "edit"])
def test_update_parses_an_older_database_again_once(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, edited: bool
) -> None:
    shutil.copy(fixtures_dir / _DIR / "forms.vhd", tmp_path)
    (tmp_path / "other.vhd").write_text("entity other is end entity;\n")
    (tmp_path / "s.sv").write_text("module s(input a, output y); assign y = a; endmodule\n")
    with monkeypatch.context() as patched:
        patched.setattr(vhdl, "read_register", lambda *_args: None)
        run_build(tmp_path)
    store = SqliteStore(default_db_path(tmp_path))
    store.delete_meta(VHDL_REGISTERS_META)
    assert _payload(tmp_path)["cdc_suspect_count"] == 1  # the control
    if edited:
        (tmp_path / "other.vhd").write_text("entity another is end entity;\n")
    report = run_update(tmp_path)
    why = {"forms.vhd": "clock of a concurrent assignment not recorded"}
    assert report.full_rebuild_reason is None
    assert report.reparsed == why | ({"other.vhd": "changed"} if edited else {})
    assert _payload(tmp_path)["cdc_suspect_count"] == len(_FORMS)
    assert run_update(tmp_path).up_to_date


def test_an_older_database_without_such_an_assignment_is_up_to_date(tmp_path: Path) -> None:
    (tmp_path / "e.vhd").write_text(
        "entity e is port (q : out bit); end entity;\n"
        "architecture r of e is\nbegin\n  q <= '0';\nend architecture;\n"
    )
    run_build(tmp_path)
    SqliteStore(default_db_path(tmp_path)).delete_meta(VHDL_REGISTERS_META)
    assert run_update(tmp_path).up_to_date
