"""A VHDL process that waits for its clock with ``clk'event and clk = '1'`` or
``wait until clk = '1'`` is a register, as with ``rising_edge(clk)`` (#646)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LINE = "process (cb) begin if cb'event and cb = '1' then q <= a_q; end if; end process;"
_ROW = [("a_q", "ca", "cb")]


def _build(
    root: Path, fixtures_dir: Path, line: str
) -> tuple[list[tuple[str, str, str]], dict[str, str | None], list[str]]:
    """The crossings, on which both builders and the database agree, the clocks
    of the processes in *line* with their edges, and the build's warnings."""
    text = (fixtures_dir / "vhdl_classic_edge" / "top.vhd").read_text()
    assert text.count(f"  {_LINE}\n") == 1
    at = text[: text.index(_LINE)].count("\n") + 1
    (root / "top.vhd").write_text(text.replace(_LINE, line))
    warnings = run_build(root).warnings
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload: dict[str, Any] = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    rows = sorted(
        (e["signal_name"], e["driver_domain"], e["reader_domain"]) for e in payload["cdc_suspects"]
    )
    clocks = {
        graph.nodes[dst]["name"]: data["attrs"].get("edge")
        for src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CLOCKED_BY and graph.nodes[src]["line_span"][0] >= at
    }
    return rows, clocks, warnings


def _if(cond: str) -> str:
    return f"process (cb) begin if {cond} then q <= a_q; end if; end process;"


_CONDITIONS = {
    "cb'event and cb = '1'": "posedge",
    "(cb'event and cb = '1')": "posedge",
    "cb = '1' and cb'event": "posedge",
    "'1' = cb and CB'EVENT": "posedge",
    "cb'event and cb = '0'": "negedge",
    "not cb'stable and cb = '1'": "posedge",
    "not (cb'stable) and (cb = '0')": "negedge",
    "cb'event and cb = '1' and en = '1'": "posedge",
    "cb'event and cb /= '0'": None,
    "cb'event": None,
    "not cb'stable": None,
}


@pytest.mark.parametrize("cond", _CONDITIONS)
def test_the_edge_of_an_if(tmp_path: Path, fixtures_dir: Path, cond: str) -> None:
    edge = {"cb": _CONDITIONS[cond]}
    assert _build(tmp_path, fixtures_dir, _if(cond)) == (_ROW, edge, [])


@pytest.mark.parametrize("cond", _CONDITIONS)
def test_the_edge_behind_an_asynchronous_reset(
    tmp_path: Path, fixtures_dir: Path, cond: str
) -> None:
    line = (
        "process (cb, rst_n) begin if rst_n = '0' then q <= '0';"
        f" elsif {cond} then q <= a_q; end if; end process;"
    )
    assert _build(tmp_path, fixtures_dir, line) == (_ROW, {"cb": _CONDITIONS[cond]}, [])


@pytest.mark.parametrize(
    ("until", "edge"),
    [
        ("cb'event and cb = '1'", "posedge"),
        ("not cb'stable and cb = '0'", "negedge"),
        ("cb = '1'", "posedge"),
        ("(cb = '0')", "negedge"),
        ("cb /= '1'", "negedge"),
        ("cb", "posedge"),
        ("not cb", "negedge"),
        ("cb'event", None),
    ],
)
def test_the_edge_of_a_wait(
    tmp_path: Path, fixtures_dir: Path, until: str, edge: str | None
) -> None:
    line = f"process begin wait until {until}; q <= a_q; end process;"
    assert _build(tmp_path, fixtures_dir, line) == (_ROW, {"cb": edge}, [])


@pytest.mark.parametrize("cond", ["cb'event and cb = '1'", "cb'event", "not cb'stable"])
def test_the_launching_register(tmp_path: Path, fixtures_dir: Path, cond: str) -> None:
    line = (
        f"process (cb) begin if {cond} then m <= d; end if; end process;\n"
        "process (ca) begin if rising_edge(ca) then p <= m; end if; end process;"
    )
    rows, _clocks, warnings = _build(tmp_path, fixtures_dir, line)
    assert (rows, warnings) == ([("m", "cb", "ca")], [])


@pytest.mark.parametrize(
    "line",
    [
        "process (cb) begin if cb'event then if cb = '1' then q <= a_q; end if; end if;"
        " end process;",
        "process (cb) begin q <= a_q when cb'event and cb = '1'; end process;",
        "process begin wait until cb'event and cb = '1'; q <= a_q; wait for 5 ns; end process;",
        "q <= a_q when cb'event;",
        "q <= '0' when rst_n = '0' else a_q when not cb'stable;",
    ],
    ids=["nested", "conditional", "two-waits", "concurrent", "concurrent-reset"],
)
def test_other_places(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    rows, clocks, warnings = _build(tmp_path, fixtures_dir, line)
    assert (rows, set(clocks), warnings) == (_ROW, {"cb"}, [])


@pytest.mark.parametrize(
    "line",
    [
        # Behind the clock edge, an event is a test of data.
        "process (cb, en) begin if rising_edge(cb) then if en'event and en = '1' then"
        " q <= a_q; end if; end if; end process;",
        "process (cb, en) begin if cb'event and cb = '1' then if en'event then"
        " q <= a_q; end if; end if; end process;",
        "process (cb, en) begin if rising_edge(cb) and en'event and en = '1' then"
        " q <= a_q; end if; end process;",
        "process begin wait until rising_edge(cb); if en'event and en = '1' then"
        " q <= a_q; end if; end process;",
        'process (cb) begin assert d\'stable(5 ns) report "setup";'
        " if cb'event and cb = '1' then q <= a_q; end if; end process;",
    ],
    ids=["function", "attribute", "same-condition", "wait", "assert"],
)
def test_an_event_on_data(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    rows, clocks, warnings = _build(tmp_path, fixtures_dir, line)
    assert (rows, clocks, warnings) == (_ROW, {"cb": "posedge"}, [])


@pytest.mark.parametrize(
    ("line", "nets"),
    [
        ("process (cb) begin if cb'event then q <= a_q; else q <= d; end if; end process;", "cb"),
        ("process (cb) begin q <= d; if cb'event then q <= a_q; end if; end process;", "cb"),
        ("process (cb, en) begin if cb'event or en'event then q <= a_q; end if;"
         " end process;", "cb or en"),
        ("process begin wait until cb = '1' and en = '1'; q <= a_q; end process;", "cb or en"),
        ("process (cb) variable v : boolean; begin v := cb'event; if v then q <= a_q; end if;"
         " end process;", "cb"),
    ],
    ids=["else", "default", "or", "two-levels", "variable"],
)  # fmt: skip
def test_no_clear_clock_is_a_build_warning(
    tmp_path: Path, fixtures_dir: Path, line: str, nets: str
) -> None:
    rows, clocks, warnings = _build(tmp_path, fixtures_dir, line)
    assert (rows, clocks) == ([], {})
    (warning,) = warnings
    assert warning.startswith(f"1 process(es) have no clear clock: top.vhd:16 ({nets}). ")


def test_of_two_levels_the_clock_by_name(tmp_path: Path, fixtures_dir: Path) -> None:
    line = (
        "b : block signal clk_b : std_logic; begin clk_b <= cb;"
        " process begin wait until clk_b = '1' and en = '1'; q <= a_q; end process; end block;"
    )
    rows, clocks, warnings = _build(tmp_path, fixtures_dir, line)
    assert [row[0] for row in rows] == ["a_q"]
    assert (clocks, warnings) == ({"clk_b": "posedge"}, [])


@pytest.mark.parametrize(
    "line",
    [
        # A check drives nothing.
        'process (en) begin if en\'event then report "en"; end if; end process;',
        "process begin wait until en = '1'; report \"en\"; end process;",
        # A testbench goes on at several places.
        "process begin wait until en = '1'; p <= a_q; wait until en = '0'; p <= d; end process;",
        "process begin wait until en = '1' for 5 ns; p <= a_q; end process;",
        "process begin p <= '0'; wait for 5 ns; p <= '1'; wait for 5 ns; end process;",
    ],
    ids=["check", "check-wait", "two-waits", "timeout", "stimulus"],
)
def test_no_register(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    assert _build(tmp_path, fixtures_dir, line) == ([], {}, [])
