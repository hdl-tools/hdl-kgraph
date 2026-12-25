"""An unnamed ``begin`` / ``end`` that holds only a named block (#690).

``if (1) begin if (1) begin : gg ... end end`` was read as a chained ``else if``,
which has no scope of its own (IEEE 1800 §27.5): ``u/gg.a_q_reg`` named the
register and ``u/genblk1.gg.a_q_reg`` nothing. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CLOCKS = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""
_OPTIONS = BuildOptions(top=["top"])


def _payload(root: Path) -> dict[str, Any]:
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0], ("top",))
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    with store._connect() as conn:
        assert clock_summary_sql(conn, ("top",)) == payload
    return payload


def _build(root: Path, text: str, line: str = "") -> tuple[dict[str, Any], list[str]]:
    root.mkdir(exist_ok=True)
    (root / "top.sv").write_text(text)
    (root / "c.sdc").write_text(f"{_CLOCKS}{line}\n")
    report = run_build(root, options=_OPTIONS)
    assert report.parse_error_count == 0
    return _payload(root), [w for w in report.warnings if "c.sdc" in w]


_NET = """logic a_q;
      always_ff @(posedge ca) a_q <= d;
      always_ff @(posedge cb) q <= a_q;"""


def _design(*lines: str) -> str:
    """A module with *lines*, ``NET`` for a crossing on a net ``a_q``, below ``top``."""
    body = "\n  ".join(lines).replace("NET", _NET)
    return f"""module leaf #(parameter P = 1)(input logic ca, cb, d, output logic q);
  {body}
endmodule
module top(input logic ca, cb, d, output logic q);
  leaf u (.*);
endmodule
"""


@pytest.mark.parametrize(
    ("lines", "right", "wrong"),
    [
        (["if (1) begin", "if (1) begin : gg NET end", "end"], "genblk1.gg", ["gg"]),
        (["if (P) begin end", "else begin", "if (1) begin : gg NET end", "end"], None, []),
        (
            ["if (1) begin", "for (genvar i = 0; i < 1; i++) begin : gg NET end", "end"],
            "genblk1.gg[*]",
            ["gg[*]"],
        ),
        (
            ["for (genvar i = 0; i < 1; i++) begin", "if (1) begin : gg NET end", "end"],
            "genblk1[*].gg",
            ["gg"],
        ),
        (
            ["case (P)", "1: begin if (1) begin : gg NET end end", "endcase"],
            "genblk1.gg",
            ["gg"],
        ),
        (
            ["if (1) begin", "case (P) 1: begin : gg NET end endcase", "end"],
            "genblk1.gg",
            ["gg"],
        ),
        # Two unnamed levels.
        (
            ["if (1) begin if (1) begin", "if (1) begin : gg NET end", "end end"],
            "genblk1.genblk1.gg",
            ["gg", "genblk1.gg"],
        ),
        # The name is taken, and the construct is the second one.
        (
            ["logic genblk1;", "if (1) begin", "if (1) begin : gg NET end", "end"],
            "genblk01.gg",
            ["gg", "genblk1.gg"],
        ),
        (
            ["if (1) begin end", "if (1) begin", "if (1) begin : gg NET end", "end"],
            "genblk2.gg",
            ["gg", "genblk1.gg"],
        ),
        # No `begin` / `end` around it: no scope of its own.
        (["if (0) begin end", "else if (1) begin : gg NET end"], "gg", ["genblk1.gg"]),
        (["if (1)", "if (1) begin : gg NET end"], "gg", ["genblk1.gg"]),
        (["case (P) 1:", "if (1) begin : gg NET end", "endcase"], "gg", ["genblk1.gg"]),
        (["if (1) // one", "/* two */ if (1) begin : gg NET end"], "gg", ["genblk1.gg"]),
        (["case (P) 1:", "if (1) begin NET end", "endcase"], "genblk1", ["genblk1.genblk1"]),
        # Every block has a name.
        (["if (1) begin : oo", "if (1) begin : gg NET end", "end"], "oo.gg", ["gg", "genblk1.gg"]),
    ],
)
def test_a_net_in_a_block(
    lines: list[str], right: str | None, wrong: list[str], tmp_path: Path
) -> None:
    text = _design(*lines)
    right = right or "genblk1.gg"
    payload, warned = _build(
        tmp_path, text, f"set_false_path -from [get_cells {{u/{right}.a_q_reg}}]"
    )
    assert (payload["cdc_suspects"], payload["cdc_suppressed_count"], warned) == ([], 1, [])
    for at, name in enumerate(wrong):
        line = f"set_false_path -from [get_cells {{u/{name}.a_q_reg}}]"
        payload, warned = _build(tmp_path / str(at), text, line)
        assert len(payload["cdc_suspects"]) == 1
        assert len(warned) == 1 and "matches no net; it waives nothing" in warned[0]


def _fixture(fixtures_dir: Path) -> str:
    return (fixtures_dir / "sdc_nested_unnamed_blocks" / "blocks.sv").read_text()


def _instances(payload: dict[str, Any]) -> list[str]:
    return sorted(i for row in payload["cdc_suspects"] for i in row.get("instances", ()))


def test_an_instance_in_a_block(tmp_path: Path, fixtures_dir: Path) -> None:
    text = _fixture(fixtures_dir)
    line = "set_false_path -to [get_cells {name}/q_reg]"
    payload, warned = _build(tmp_path / "r", text, line.replace("{name}", "genblk1.hh.v"))
    assert (len(payload["cdc_suspects"]), warned) == (2, [])
    payload, warned = _build(tmp_path / "w", text, line.replace("{name}", "hh.v"))
    assert len(warned) == 1 and "matches no net" in warned[0]


@pytest.mark.parametrize(("name", "found"), [("genblk1.gg.s", True), ("gg.s", False)])
def test_a_tie_and_a_clock(name: str, found: bool, tmp_path: Path) -> None:
    text = _design(
        "if (1) begin",
        """if (1) begin : gg
      logic s, a_q;
      always_ff @(posedge ca) a_q <= d;
      always_ff @(posedge cb) q <= s ? a_q : 1'b0;
      always_ff @(posedge s) begin end
    end""",
        "end",
    )
    tied, warned = _build(tmp_path / "t", text, f"set_case_analysis 0 [get_nets u/{name}]")
    assert (len(tied["cdc_suspects"]) == 0, not warned) == (found, found)
    line = f"create_clock -name c -period 3 [get_nets u/{name}]"
    _payload, warned = _build(tmp_path / "c", text, line)
    assert (not warned) == found


def test_the_fixture_and_an_update(tmp_path: Path, fixtures_dir: Path) -> None:
    root = tmp_path / "r"
    shutil.copytree(fixtures_dir / "sdc_nested_unnamed_blocks", root)
    report = run_build(root, options=_OPTIONS)
    before = _payload(root)
    assert before["cdc_suspects"] == []
    assert [row["name"] for row in before["unmatched_names"]] == ["u/gg.a_q_reg"]
    assert len([w for w in report.warnings if "paths.sdc" in w]) == 1
    path = root / "blocks.sv"
    text = path.read_text()
    old = "  if (1) begin\n    if (1) begin : gg"
    assert text.count(old) == 1
    path.write_text(text.replace(old, "  if (1) begin : oo\n    if (1) begin : gg"))
    run_update(root, options=_OPTIONS)
    updated = _payload(root)
    assert len(updated["cdc_suspects"]) == 1
    run_build(root, options=_OPTIONS)
    assert _payload(root) == updated
    path.write_text(text)
    run_update(root, options=_OPTIONS)
    assert _payload(root) == before
