"""Why the graph cannot match a false path to a crossing (#590).

Past the limit for the analysis per instance, or for a bit that is not known, the
warning and the note listed three reasons, and the right one was not among them.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.clocks import UNDECIDED_REASONS
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CLOCKS = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""


def _built(root: Path, *lines: str) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """The undecided entries, the warnings on them and the notes on them."""
    (root / "c.sdc").write_text(_CLOCKS + "".join(f"set_false_path {line}\n" for line in lines))
    report = run_build(root)
    db = default_db_path(root)
    store = SqliteStore(db)
    payload = summary.clock_summary(store.load()[0])
    assert json.loads(store.load_summary("clock_domains") or "{}") == payload
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(db)])
    assert result.exit_code == 0, result.output
    head = "note: set_false_path the graph cannot match"
    rows = [r for r in payload["unmatched_names"] if r["source"] == "sdc_undecided_false_path"]
    assert payload["cdc_suspect_count"] > 0
    return (
        rows,
        [w for w in report.warnings if "the graph cannot match" in w],
        [line for line in result.output.splitlines() if line.startswith(head)],
    )


def test_past_the_limit(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)
    shutil.copy(fixtures_dir / "sdc_merged_instances" / "base.sv", tmp_path / "base.sv")
    rows, warnings, notes = _built(tmp_path, "-through [get_nets x]")
    entry = {"source": "sdc_undecided_false_path", "name": "x", "file": "c.sdc", "line": 3}
    assert rows == [{**entry, "reason": "instances"}]
    why = UNDECIDED_REASONS["instances"]
    assert "too many instances to be analysed one by one" in why
    assert warnings == [
        "c.sdc: 1 set_false_path command(s) the graph cannot match to a crossing (line 3): "
        f"{why}, so the crossings they may waive stay listed"
    ]
    assert notes == [
        f"note: set_false_path the graph cannot match to a crossing ({why}), so the crossings "
        "it may waive stay listed: x (c.sdc:3)."
    ]


_BITS = """module top(input logic ca, cb, input logic [3:0] i, output logic x, y, z);
  typedef struct packed { logic [1:0] p; logic [1:0] r; } t;
  t w;
  logic a_q, b_q, m;
  always_ff @(posedge ca) w <= i;
  always_ff @(posedge cb) x <= w[0];
  always_ff @(posedge ca) a_q <= i[0];
  always_ff @(posedge ca) b_q <= i[1];
  assign m = i[2] ? a_q : (a_q ^ b_q);
  always_ff @(posedge cb) z <= m;
endmodule
"""


def test_a_bit_that_is_not_known(tmp_path: Path) -> None:
    """Beside a command with one of the other reasons, whose texts stay."""
    (tmp_path / "top.sv").write_text(_BITS)
    lines = ("-through [get_nets {w[0]}]", "-through [get_nets b_q] -through [get_nets m]")
    rows, warnings, notes = _built(tmp_path, *lines)
    assert {r["name"]: r.get("reason") for r in rows} == {"w[0]": "bits", "b_q m": None}
    assert len(warnings) == len(notes) == 2
    assert any(f"(line 3): {UNDECIDED_REASONS['bits']}, so" in w for w in warnings)
    assert any("(line 4): a -from or -to net is one of several nets" in w for w in warnings)
    assert any(f"({UNDECIDED_REASONS['bits']})" in n and "w[0] (c.sdc:3)" in n for n in notes)
    assert any("(several -from/-through/-to options" in n and "b_q m" in n for n in notes)
