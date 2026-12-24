"""An SDC object that names one iteration of a generate loop, or one element of
an instance array, where the crossing lies inside the module that holds it.

The analysis then runs that module per element. Where the module itself is
analysed per instance, too, as it is used on two clock pairs, the site of the
crossing was looked up with the step of the element as if it were a node, and the
build ended with a ``KeyError``.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph.summary import clock_summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_FF = """module ff(input logic c, d, en, output logic q);
  always_ff @(posedge c) if (en) q <= d;
endmodule
"""
_TOP = """module top(input logic ca, cb, cc, e, input logic [1:0] d, output logic [1:0] y, z);
  lanes a(.ca(ca), .cb(cb), .e(e), .d(d), .q(y));
  lanes b(.ca(cb), .cb(cc), .e(e), .d(d), .q(z));
endmodule
"""


def _lanes(body: str) -> str:
    return (
        "module lanes(input logic ca, cb, e, input logic [1:0] d, output logic [1:0] q);\n"
        f"  logic [1:0] s;\n{body}endmodule\n"
    )


#: ``u`` launches into ``s`` and ``v`` captures it, one pair per element.
_LOOP = _lanes(
    "  for (genvar i = 0; i < 2; i++) begin : g\n"
    "    ff u(.c(ca), .d(d[i]), .en(e), .q(s[i]));\n"
    "    ff v(.c(cb), .d(s[i]), .en(e), .q(q[i]));\n"
    "  end\n"
)
_ARRAY = _lanes(
    "  ff u[1:0](.c(ca), .d(d), .en(e), .q(s));\n  ff v[1:0](.c(cb), .d(s), .en(e), .q(q));\n"
)
_PAIR = """module pair(input logic ca, cb, e, input logic [1:0] d, output logic [1:0] q);
  logic [1:0] m;
  for (genvar j = 0; j < 2; j++) begin : h
    ff u(.c(ca), .d(d[j]), .en(e), .q(m[j]));
    ff v(.c(cb), .d(m[j]), .en(e), .q(q[j]));
  end
endmodule
"""
_NESTED = _PAIR + _lanes(
    "  logic [1:0] w[2];\n"
    "  for (genvar i = 0; i < 2; i++) begin : g\n"
    "    pair p(.ca(ca), .cb(cb), .e(e), .d(d), .q(w[i]));\n"
    "  end\n"
    "  assign q = w[0] | w[1];\n"
)
_DESIGNS = {"loop": _LOOP, "array": _ARRAY, "nested": _NESTED}


def _payload(tmp_path: Path, rtl: str, sdc: str) -> dict[str, Any]:
    (tmp_path / "top.sv").write_text(_FF + rtl + _TOP)
    (tmp_path / "top.sdc").write_text(sdc)
    run_build(tmp_path)
    db = default_db_path(tmp_path)
    payload = clock_summary(SqliteStore(db).load()[0])
    with sqlite3.connect(db) as conn:
        assert payload == clock_summary_sql(conn)
        (stored,) = conn.execute(
            "SELECT payload FROM summaries WHERE name = 'clock_domains'"
        ).fetchone()
    assert payload == json.loads(stored)
    assert "\x1d" not in json.dumps(payload, ensure_ascii=False)
    return payload


def _count(payload: dict[str, Any], key: str) -> dict[str, int]:
    """``instance -> occurrences`` of the crossings under *key*."""
    out: dict[str, int] = {}
    for row in payload[key]:
        name = " ".join(row["instances"])
        out[name] = out.get(name, 0) + int(row["occurrence_count"])
    return out


@pytest.mark.parametrize(
    ("design", "launch", "read"),
    [
        ("loop", "a/g[0].u", "top.a.g[0].u"),
        ("array", "a/u[0]", "top.a.u[0]"),
        ("nested", "a/g[0].p/h[1].u", "top.a.g[0].p.h[1].u"),
    ],
)
@pytest.mark.parametrize(
    "command",
    [
        "set_false_path -from [get_cells {%s/q_reg}]\n",
        "set_false_path -from [get_cells {%s}]\n",
        "set_false_path -through [get_pins {%s/q}]\n",
    ],
)
def test_the_launch_of_one_element(
    tmp_path: Path, design: str, launch: str, read: str, command: str
) -> None:
    """The other elements drive the same net, so the row stays, with a note."""
    payload = _payload(tmp_path, _DESIGNS[design], command % launch)
    assert payload["cdc_suppressed"] == []
    waived = [r["waived_launchers"] for r in payload["cdc_suspects"] if "waived_launchers" in r]
    assert waived == [[f"ff.always@2 ({read})"]]


@pytest.mark.parametrize(
    ("design", "capture", "read", "listed"),
    [
        ("loop", "a/g[0].v", "top.a.g[0].v", 3),
        ("array", "a/v[0]", "top.a.v[0]", 3),
        ("nested", "a/g[0].p/h[1].v", "top.a.g[0].p.h[1].v", 7),
    ],
)
@pytest.mark.parametrize(
    "command",
    [
        "set_false_path -to [get_cells {%s/q_reg}]\n",
        "set_false_path -to [get_pins {%s/d}]\n",
        "set_false_path -through [get_pins {%s/d}]\n",
    ],
)
def test_the_capture_of_one_element(
    tmp_path: Path, design: str, capture: str, read: str, listed: int, command: str
) -> None:
    """Only that element's crossing is waived, in that instance of the module."""
    payload = _payload(tmp_path, _DESIGNS[design], command % capture)
    assert _count(payload, "cdc_suppressed") == {read: 1}
    assert sum(_count(payload, "cdc_suspects").values()) == listed


@pytest.mark.parametrize(
    ("design", "launch", "nets", "listed"),
    [
        ("loop", "a/g[0].u", "top.a.g[0].u.d", 2),
        ("array", "a/u[0]", "top.a.u[0].d", 2),
        ("nested", "a/g[0].p/h[1].u", "top.a.g[0].p.h[1].u.d", 4),
    ],
)
def test_a_tie_on_a_pin_of_one_element(
    tmp_path: Path, design: str, launch: str, nets: str, listed: int
) -> None:
    sdc = f"set_case_analysis 0 [get_pins {{{launch}/d}}]\n"
    payload = _payload(tmp_path, _DESIGNS[design], sdc)
    assert payload["static_nets"] == [nets]
    assert sum(_count(payload, "cdc_suspects").values()) == listed
