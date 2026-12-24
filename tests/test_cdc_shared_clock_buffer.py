"""One module with an instance on a clock and another on data (#658).

If the instance on data has an expression or a part of a net on its ports, no
port binds two nets, and the module was one for both: its ports were clock nets,
and the crossing of the data ended there without a word.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_FIXTURE = "cdc_shared_clock_buffer"
_CLOCK = "bf u1(.i(cb), .o(k));"
_DATA = "bf u2(.i(a_q & e), .o(v[0]));"
_READ = "always_ff @(posedge k) q <= v[0];"
_MID = "module mid(input logic i, output logic o);\n  bf b(.i(i), .o(o));\nendmodule\n"
_MID_VHDL = """library ieee;
use ieee.std_logic_1164.all;
entity mid is
  port (i : in std_logic; o : out std_logic);
end entity;
architecture rtl of mid is
begin
  b : entity work.bf port map (i => i, o => o);
end architecture;
"""
_BEFORE = "logic_before_sync"
_DIRECT = "no_synchronizer"


def _build(root: Path, text: str, name: str = "top.sv") -> dict[str, Any]:
    """The payload, on which both builders and the database agree."""
    root.mkdir(exist_ok=True)
    (root / name).write_text(text)
    run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload: dict[str, Any] = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _rows(payload: dict[str, Any]) -> list[tuple[int, int, str, str | None]]:
    """launching and capturing line, verdict and define of each crossing."""

    def line(node: str) -> int:
        return int(re.split(r"[@:]", node.split("process:")[-1])[1])

    return sorted(
        (line(e["driver_id"]), line(e["reader_id"]), e["why"], e.get("only_with"))
        for e in payload["cdc_suspects"]
    )


def _text(fixtures_dir: Path, *edits: tuple[str, str], name: str = "top.sv") -> str:
    text = (fixtures_dir / _FIXTURE / name).read_text()
    for old, new in edits:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    if re.search(r"\bmid\b", text):
        text += _MID if name == "top.sv" else _MID_VHDL
    return text


def _own_module(text: str) -> str:
    """*text* with a module of its own for the instance on the clock."""
    end = "end architecture;\n" if "entity" in text else "endmodule\n"
    at = text.index("library" if "entity" in text else "module bf")
    own = re.sub(r"\bbf\b", "bf2", text[at : text.index(end) + len(end)])
    if " mid u1" in text:
        own += re.sub(r"\b(mid|bf)\b", r"\g<1>2", _MID)
    text = re.sub(r"\b(mid|bf)(?= u1)", r"\g<1>2", text)
    return re.sub(r"(?<=u1 : entity work\.)bf\b", "bf2", text) + own


_FORMS: dict[str, tuple[list[tuple[str, str]], str]] = {
    "as-filed": ([], _BEFORE),
    "through-an-assign": ([(_READ, "assign x = v[0]; always_ff @(posedge k) q <= x;")], _BEFORE),
    "part-select": ([(".o(v[0])", ".o(v[1:0])")], _BEFORE),
    "concatenation": (
        [(".o(v[0])", ".o({x})"), (_READ, "always_ff @(posedge k) q <= x;")],
        _BEFORE,
    ),
    "inverter": ([("assign o = i;", "assign o = ~i;")], _BEFORE),
    "inverted-input": ([("a_q & e", "~a_q")], _DIRECT),
    "gated-clock": ([(".i(cb)", ".i(cb & e)")], _BEFORE),
    "divided-clock": (
        [(_CLOCK, "logic h; always_ff @(posedge cb) h <= ~h; bf u1(.i(h), .o(k));")],
        _BEFORE,
    ),
    "clock-on-a-bit": (
        [
            (_CLOCK, "logic [1:0] n; bf u1(.i(cb), .o(n[1]));"),
            (_READ, "always_ff @(posedge n[1]) q <= v[0];"),
        ],
        _BEFORE,
    ),
    "one-level-down": ([(_DATA, _DATA.replace("bf", "mid"))], _BEFORE),
    "clock-one-level-down": ([(_CLOCK, _CLOCK.replace("bf", "mid"))], _BEFORE),
    "in-a-block": (
        [(_DATA, f"for (genvar j = 0; j < 1; j++) begin : g\n    {_DATA}\n  end")],
        _BEFORE,
    ),
}


@pytest.mark.parametrize("form", _FORMS)
def test_data_through_the_module_of_a_clock(tmp_path: Path, fixtures_dir: Path, form: str) -> None:
    edits, verdict = _FORMS[form]
    text = _text(fixtures_dir, *edits)
    payload = _build(tmp_path / "shared", text)
    ((_launch, _capture, why, only),) = _rows(payload)
    assert (why, only) == (verdict, None)
    assert payload["cdc_analysis"] == "complete" and not payload["alias_collapses"]
    own = _own_module(text)
    assert _rows(payload) == _rows(_build(tmp_path / "own", own))


@pytest.mark.parametrize(
    "edits",
    [
        [(_DATA, "bf u2(.i(a_q & e), .o(x)); assign v[0] = x;")],
        [(_DATA, "assign x = a_q & e; bf u2(.i(x), .o(v[0]));")],
        [(_CLOCK, "assign k = cb;")],
    ],
    ids=["net-out", "net-in", "no-buffer-on-the-clock"],
)
def test_as_before(tmp_path: Path, fixtures_dir: Path, edits: list[tuple[str, str]]) -> None:
    ((_launch, _capture, why, _only),) = _rows(_build(tmp_path, _text(fixtures_dir, *edits)))
    assert why == _BEFORE


@pytest.mark.parametrize(
    "edit",
    [
        ("i => cb", "i => cb"),
        ("u2 : entity work.bf", "u2 : entity work.mid"),
        ("o => v(0)", "o => v(1 downto 0)"),
        ("o <= i;", "o <= not i;"),
    ],
    ids=["as-filed", "one-level-down", "slice", "inverter"],
)
def test_in_vhdl(tmp_path: Path, fixtures_dir: Path, edit: tuple[str, str]) -> None:
    text = _text(fixtures_dir, edit, name="top.vhd")
    rows = _rows(_build(tmp_path / "shared", text, "top.vhd"))
    assert len(rows) == 1
    assert rows == _rows(_build(tmp_path / "own", _own_module(text), "top.vhd"))


def test_in_one_branch(tmp_path: Path, fixtures_dir: Path) -> None:
    """`v[0]` is on the port with M only, a net of its own without."""
    ports = "bf u2(.i(a_q & e),\n`ifdef M\n    .o(v[0])\n`else\n    .o(x)\n`endif\n  );"
    text = _text(fixtures_dir, (_DATA, ports))
    ((_launch, _capture, why, only),) = _rows(_build(tmp_path, text))
    assert (why, only) == (_BEFORE, "M")


def test_two_clocks_split_nothing_more(tmp_path: Path, fixtures_dir: Path) -> None:
    """Both instances are clocks, one of them on a bit: no port carries data."""
    clock = "logic [1:0] n; bf u2(.i(ca), .o(n[0]));"
    edits = ((_DATA, clock), (_READ, "always_ff @(posedge n[0]) q <= a_q;"))
    payload = _build(tmp_path, _text(fixtures_dir, *edits))
    assert payload["cdc_analysis"] == "complete" and _rows(payload) == []


def test_past_the_limit_the_report_says_so(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)
    payload = _build(tmp_path, _text(fixtures_dir))
    assert payload["cdc_analysis"] == "degraded" and _rows(payload) == []
    assert [(c["port"], c["nets"]) for c in payload["alias_collapses"]] == [
        ("bf.i", ["top.cb", "top.e", "top.a_q"]),
        ("bf.o", ["top.k", "top.v"]),
    ]


def test_a_reset_behind_the_module_of_a_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    """The crossing into the reset domain of `k` was hidden the same way."""
    reset = "always_ff @(posedge k or negedge v[0]) if (!v[0]) q <= 0; else q <= e;"
    text = _text(fixtures_dir, (_READ, reset), ("(posedge ca)", "(posedge ca or negedge e)"))
    text = text.replace("a_q <= d;", "if (!e) a_q <= 0; else a_q <= d;")
    for form, body in (("shared", text), ("own", _own_module(text))):
        assert _build(tmp_path / form, body).get("rdc_count") == 1, form
