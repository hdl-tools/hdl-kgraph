"""A value that goes through a variable of a clocked SystemVerilog process (#801).

``v = a_q; s1 <= v;`` loads ``s1`` with ``a_q``, whether `v` is declared in the module or in
the process. The second read as logic.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_TOP = """module top(input logic ca, cb, d, e, input logic [1:0] b2, output logic y, z);
  logic a_q, s1, s2, s3;
  logic [1:0] s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) begin
    @@
  end
  assign z = s2 ^ s[1] ^ s3;
endmodule
"""
_V = "automatic logic v; "
_BITS = "automatic logic [1:0] v; "
_TWO = " s1 <= v; s2 <= s1;"
_LOGIC = "logic_in_chain"


def _verdicts(root: Path, body: str) -> dict[str, str]:
    (root / "top.sv").write_text(_TOP.replace("@@", body))
    assert not run_build(root).parse_error_count
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return {
        row["signal_name"]: f"{sync['kind']} {sync['stages']}"
        if (sync := row["synchronizer"])
        else row["why"]
        for row in payload["cdc_suspects"]
    }


@pytest.mark.parametrize(
    "body",
    [
        _V + "v = a_q;" + _TWO,
        "automatic logic v = a_q;" + _TWO,
        "logic v; v = a_q;" + _TWO,
        _V + "v = ~a_q;" + _TWO,
        _V + "v = a_q; if (e) begin s1 <= v; s2 <= s1; end",
        _V + "v = 0; if (e) v = a_q;" + _TWO,
        _V + "case (e) 1: v = a_q; default: v = 0; endcase" + _TWO,
        "automatic logic u, v; u = a_q; v = u;" + _TWO,
        _V + "s1 <= a_q; v = s1; s2 <= v;",
        "begin automatic logic v; v = a_q; s1 <= v; end s2 <= s1;",
    ],
)
def test_a_variable_is_no_logic(tmp_path: Path, body: str) -> None:
    assert _verdicts(tmp_path, body) == {"a_q": "n_flop 2"}


@pytest.mark.parametrize(
    "body",
    [
        _V + "v = a_q & e;" + _TWO,
        "automatic logic v = a_q & e;" + _TWO,
        _V + "v = a_q; v ^= e;" + _TWO,
        "automatic logic u, v; u = a_q; v = u & e;" + _TWO,
        _V + "s1 <= a_q; v = s1 & e; s2 <= v;",
        _V + "s1 <= a_q; v = s1; s2 <= v; s3 <= v & e;",
        # Not as a value.
        _V + "v = a_q; if (v) s1 <= e; s2 <= s1;",
        _V + "v = a_q; s1 <= v ? e : d; s2 <= s1;",
        _V + "v = a_q; s1 <= b2[v]; s2 <= s1;",
        _V + "v = 0; for (int i = 0; i < 2; i++) v = v ^ a_q;" + _TWO,
        # Its value may be one of an earlier edge, or none.
        "static logic v; s2 <= v; v = a_q;",
        "static logic v = a_q;" + _TWO,
        _V + "if (e) v = a_q;" + _TWO,
        # One flop that holds its value.
        _V + "v = s2; if (e) v = a_q; s2 <= v;",
        _BITS + "v = {s[1], a_q}; s <= v;",
        # Two variables of one name.
        "begin automatic logic v; v = a_q; s1 <= v; end begin automatic logic v; v = s1; s2 <= v;"
        " end",
        # It goes nowhere.
        _V + "v = a_q; s2 <= d;",
    ],
)
def test_what_is_not_followed_stays_logic(tmp_path: Path, body: str) -> None:
    assert _verdicts(tmp_path, body) == {"a_q": _LOGIC}


def test_one_flop(tmp_path: Path) -> None:
    assert _verdicts(tmp_path, _V + "v = a_q; y <= v;") == {"a_q": "no_synchronizer"}
