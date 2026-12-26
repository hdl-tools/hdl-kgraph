"""A VHDL port map to a part of a net (``d => q(1)``) is a copy of it (#574).

#520 follows it like any expression and lists its crossing as ``unknown``. The
linker, which knows that ``q`` is a net and no function, now records what it
copies, so a synchronizer behind it is recognized. Several bits of one register
must not pass as one.
"""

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

_FILE = "port_expression/selects.vhd"
_INST = "u : entity work.sync port map (c => cb, d => q(1), q => r);"
_READ = "process (cb) begin if rising_edge(cb) then r <= v(1); end if; end process;"


def _payload(root: Path) -> dict[str, Any]:
    """The clock summary, on which both builders and the database agree."""
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _built(root: Path, fixtures_dir: Path, body: str) -> dict[str, Any]:
    text = (fixtures_dir / _FILE).read_text()
    assert text.count(_INST) == 1
    (root / "top.vhd").write_text(text.replace(_INST, body))
    run_build(root)
    return _payload(root)


def _rows(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """``(signal, verdict)`` per crossing."""

    def verdict(entry: dict[str, Any]) -> str:
        sync = entry["synchronizer"]
        return f"{sync['kind']}/{sync['stages']}" if sync else str(entry["why"])

    return sorted((e["signal_name"], verdict(e)) for e in payload["cdc_suspects"])


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # One bit through two flops.
        (_INST, [("d", "n_flop/2")]),
        ("u : entity work.sync port map (cb, Q (1), r);", [("d", "n_flop/2")]),
        (
            "u : entity work.sync port map (cb, q(1), r);\n"
            "  u2 : entity work.sync port map (cb, q(1), w);",
            [("d", "n_flop/2")],
        ),
        # Several bits, each through its own two flops or in one register.
        (
            "u : entity work.sync port map (cb, q(1), r);\n"
            "  u2 : entity work.sync port map (cb, q(2), w);",
            [("d", "multi_bit_n_flop/2")],
        ),
        (
            "g : for i in 0 to 3 generate\n"
            "    u : entity work.sync port map (c => cb, d => q(i), q => o(i));\n"
            "  end generate;",
            [("d", "multi_bit_n_flop/2")],
        ),
        (
            "u : entity work.sync2 port map (c => cb, d => q(2 downto 1), q => w2);",
            [("d", "multi_bit_n_flop/2")],
        ),
        (
            "u : entity work.sync port map (cb, q(1), w);\n"
            "  process (cb) begin if rising_edge(cb) then r <= q(2); end if; end process;",
            [("d", "multi_bit_n_flop/2"), ("q", "no_synchronizer")],
        ),
        ("u : entity work.sync port map (cb, m(1)(2), r);", [("d", "multi_bit_n_flop/2")]),
        # `m(1)` is one element of `m`, but a whole row.
        ("u : entity work.sync2 port map (cb, m(1), w2);", [("d", "multi_bit_n_flop/2")]),
        ("u : entity work.sync port map (cb, q(G), r);", [("d", "multi_bit_n_flop/2")]),
        # What an assignment in front of the instance would give (#803).
        ("u : entity work.sync port map (cb, q(K), r);", [("d", "n_flop/2")]),
        ("u : entity work.sync port map (cb, q(idx), r);", [("d", "logic_before_sync")]),
        ("u : entity work.sync port map (cb, to_x01(q(1)), r);", [("d", "n_flop/2")]),
        ("u : entity work.sync port map (cb, q(1) and d(0), r);", [("d", "logic_before_sync")]),
        ("u : entity work.sync port map (cb, q(q'high), r);", [("d", "n_flop/2")]),
        # One flop behind it.
        ("u : entity work.cap port map (c => cb, d => q(1), q => r);", [("d", "no_synchronizer")]),
        # Nothing crosses.
        ("u : entity work.sync port map (cb, d(1), r);", []),
        ("u : entity work.sync port map (cb, f(1), r);", []),
        # Outputs.
        ("u : entity work.cap port map (ca, d(0), v(1));\n  " + _READ, [("v", "no_synchronizer")]),
        (
            "g : for i in 0 to 3 generate\n"
            "    u : entity work.cap port map (ca, d(i), v(i));\n  end generate;\n  " + _READ,
            [("v", "no_synchronizer")],
        ),
        # `i` is a loop parameter, not a net that `v(i)` drives.
        (
            "g : for i in 0 to 3 generate\n"
            "    u : entity work.cap port map (ca, d(i), v(i));\n"
            "    x : entity work.sync port map (cb, d(i), o(i));\n  end generate;",
            [],
        ),
    ],
)
def test_the_verdict_of_a_select(
    tmp_path: Path, fixtures_dir: Path, body: str, expected: list[tuple[str, str]]
) -> None:
    assert _rows(_built(tmp_path, fixtures_dir, body)) == expected


def test_a_bit_of_a_reset_bus_is_a_reset_crossing(tmp_path: Path, fixtures_dir: Path) -> None:
    body = "u : entity work.rcap port map (c => cb, rst_n => rst(1), d => d(0), q => r);"
    payload = _built(tmp_path, fixtures_dir, body)
    assert _rows(payload) == [("rst_n", "no_synchronizer")]
    [entry] = payload["rdc_crossings"]
    assert (entry["launch_domains"], entry["why"]) == (["ca"], "no_synchronizer")


def test_bits_of_a_clock_bus_stay_two_domains(tmp_path: Path, fixtures_dir: Path) -> None:
    body = (
        "u : entity work.cap port map (c => clks(0), d => d(0), q => w);\n"
        "  u2 : entity work.cap2 port map (c => clks(1), d => w, q => r);"
    )
    payload = _built(tmp_path, fixtures_dir, body)
    assert _rows(payload) == [("q", "no_synchronizer")]  # from clks(0) to clks(1)
    [entry] = payload["cdc_suspects"]
    assert entry["driver_id"] != entry["reader_id"]


def _copy(net: str, select: str, element: str | None = None) -> dict[str, Any]:
    """The facts of a copy of the part *select* of *net* (#664)."""
    facts = {"op": "copy", "data": [net], "index": [], "text": net + select}
    facts["parts"] = {"r": {net: [select]}}
    return {**facts, "elements": {net: [element]}} if element else facts


def _logic(data: list[str]) -> dict[str, Any]:
    parts = {"parts": {"r": {"q": ["[1]"]}}, "elements": {"q": ["1"]}}
    return {"op": "logic", "data": data, "index": [], **parts}


@pytest.mark.parametrize(
    ("actual", "facts"),
    [
        ("Q(1)", _copy("q", "[1]", "1")),
        ("q (G + 1)", _copy("q", "[g+1]", "g + 1")),
        ("q(2 downto 1)", _copy("q", "[2:1]")),
        ("m(1)(2)", _copy("m", "[1][2]")),
        ("q", None),
        (
            "q(idx)",
            {
                "op": "copy",
                "data": ["q"],
                "index": ["idx"],
                "parts": {"r": {"q": ["[idx]"]}},
                "elements": {"q": ["idx"]},
            },
        ),
        ("q(1) and w", _logic(["q", "w"])),
        ("q(1)'delayed", _logic(["q"])),
        ("f(1)", None),
        ("unknown_name(1)", None),
        ("'1'", None),
    ],
)
def test_the_facts_the_linker_records(
    tmp_path: Path, fixtures_dir: Path, actual: str, facts: dict[str, Any] | None
) -> None:
    _built(tmp_path, fixtures_dir, f"u : entity work.sync port map (c => cb, d => {actual});")
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    [found] = [
        d["attrs"].get("expr_facts")
        for _u, _v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONNECTS and d["attrs"].get("port_name") == "d"
    ]
    assert found == facts
