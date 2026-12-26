"""The forms of a binary-to-gray conversion (#800).

``cnt ^ (cnt >> 1)`` was known; the same code written with a concatenation read as a bus
through two flops, ``multi_bit_n_flop``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_TOP = """module top #(parameter W = 4) (input logic ca, cb, output logic [3:0] z);
  @D
  logic [3:0] gc, g1, g2;
  always_ff @(posedge ca) cnt <= cnt + 1;
  @G
  always_ff @(posedge cb) begin g1 <= gc; g2 <= g1; end
  assign z = g2;
endmodule
"""
_FLOP = "always_ff @(posedge ca) gc <= {};"
_NUMBERS, _PARAMETER = "logic [3:0] cnt;", "logic [W - 1 : 0] cnt;"


def _verdicts(root: Path, declared: str, load: str) -> dict[str, str]:
    (root / "top.sv").write_text(_TOP.replace("@D", declared).replace("@G", load))
    assert not run_build(root).parse_error_count
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return {
        row["signal_name"]: (row["synchronizer"] or {}).get("kind") or row["why"]
        for row in payload["cdc_suspects"]
    }


@pytest.mark.parametrize(
    ("declared", "value"),
    [
        (_NUMBERS, "cnt ^ (cnt >> 1)"),
        (_NUMBERS, "cnt ^ {1'b0, cnt[3:1]}"),
        (_NUMBERS, "{1'b0, cnt[3:1]} ^ cnt"),
        (_NUMBERS, "(cnt ^ ({1'h0, cnt[3 : 1]}))"),
        (_NUMBERS, "{cnt[3], cnt[3:1] ^ cnt[2:0]}"),
        (_NUMBERS, "{cnt[3], cnt[2:0] ^ cnt[3:1]}"),
        (_PARAMETER, "cnt ^ {1'b0, cnt[W-1:1]}"),
        (_PARAMETER, "{cnt[W-1], cnt[W-1:1] ^ cnt[W-2:0]}"),
        # The lower bits of a counter are one.
        ("logic [7:0] cnt;", "{cnt[3], cnt[3:1] ^ cnt[2:0]}"),
    ],
)
def test_a_gray_code(tmp_path: Path, declared: str, value: str) -> None:
    assert _verdicts(tmp_path, declared, _FLOP.format(value)) == {"gc": "gray"}


@pytest.mark.parametrize(
    ("declared", "value"),
    [
        (_NUMBERS, "cnt ^ {1'b1, cnt[3:1]}"),
        (_NUMBERS, "cnt ^ {2'b0, cnt[3:2]}"),
        (_NUMBERS, "cnt ^ {1'b0, cnt[2:0]}"),
        (_NUMBERS, "cnt ^ {1'b0, gc[3:1]}"),
        (_NUMBERS, "cnt | {1'b0, cnt[3:1]}"),
        (_NUMBERS, "{cnt[2], cnt[3:1] ^ cnt[2:0]}"),
        (_NUMBERS, "{cnt[3], cnt[3:1] ^ cnt[3:1]}"),
        (_NUMBERS, "{cnt[3], cnt[3:1] & cnt[2:0]}"),
        # Not all of the counter is shifted.
        ("logic [4:0] cnt;", "cnt ^ {1'b0, cnt[3:1]}"),
        (_PARAMETER, "cnt ^ {1'b0, cnt[W-2:1]}"),
        # How wide it is is not known here.
        ("typedef logic [3:0] n_t; n_t cnt;", "cnt ^ {1'b0, cnt[3:1]}"),
        ("logic [0:3] cnt;", "cnt ^ {1'b0, cnt[3:1]}"),
    ],
)
def test_no_gray_code(tmp_path: Path, declared: str, value: str) -> None:
    assert _verdicts(tmp_path, declared, _FLOP.format(value)) == {"gc": "multi_bit_n_flop"}


@pytest.mark.parametrize(
    "load",
    [
        "logic [3:0] n; assign n = cnt ^ {1'b0, cnt[3:1]}; always_ff @(posedge ca) gc <= n;",
        "logic [3:0] n; always_comb n = {cnt[3], cnt[3:1] ^ cnt[2:0]};"
        " always_ff @(posedge ca) gc <= n;",
    ],
)
def test_through_a_net(tmp_path: Path, load: str) -> None:
    assert _verdicts(tmp_path, _NUMBERS, load) == {"gc": "gray"}
