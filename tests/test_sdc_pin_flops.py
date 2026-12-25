"""The ``sdc_pin_direction`` note names what to write for a clock pin, for a flop behind
a copy, and for each of several flops (#430). NetworkX == stored == SQL.

What a note names waives the crossings of that flop, or clock: each row is built again
with it.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.pin_flops import PinNote, flop_options, pin_hint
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


def _build(root: Path, fixtures_dir: Path, options: str) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(exist_ok=True)
    shutil.copy(fixtures_dir / "sdc_pin_flops" / "top.sv", root / "top.sv")
    (root / "c.sdc").write_text(f"{_CLOCKS}set_false_path {options}\n")
    report = run_build(root, options=_OPTIONS)
    assert report.parse_error_count == 0
    return _payload(root), [w for w in report.warnings if "c.sdc" in w]


def _waived(payload: dict[str, Any]) -> list[str]:
    return sorted(e["signal_name"] for e in payload.get("cdc_suppressed", ()))


@pytest.mark.parametrize(
    ("options", "said", "hint", "waived"),
    [
        # A clock pin, in each role, alone and joint.
        (
            "-from [get_pins u_clk/ca]",
            {"direction": "input", "flop": "u_clk/a_q_reg", "clocks": ["a"]},
            "-from [get_clocks a] for every flop on the clock, or -from [get_cells u_clk/a_q_reg]",
            ["a_q"],
        ),
        (
            "-to [get_pins u_clk/cb]",
            {"direction": "input", "flop": "u_clk/q_reg/D", "clocks": ["b"]},
            "-to [get_clocks b] for every flop on the clock, or -to [get_pins u_clk/q_reg/D]",
            ["a_q"],
        ),
        # Behind one copy, two, and an inversion.
        (
            "-to [get_pins u_asg/q]",
            {"direction": "output", "flop": "u_asg/q_int_reg/D"},
            "-to [get_pins u_asg/q_int_reg/D]",
            ["d"],
        ),
        (
            "-to [get_pins u_asg/qn]",
            {"direction": "output", "flop": "u_asg/q_int_reg/D"},
            "-to [get_pins u_asg/q_int_reg/D]",
            ["d"],
        ),
        (
            "-from [get_pins u_in/d]",
            {"direction": "input", "flop": "u_in/q_reg"},
            "-from [get_cells u_in/q_reg]",
            ["q"],
        ),
        # Several flops, one in a generate block; c_q does not read the pin.
        (
            "-from [get_pins u_two/d]",
            {
                "direction": "input",
                "flop": "u_two/a_q_reg",
                "flops": ["u_two/a_q_reg", "u_two/gg.g_q_reg"],
            },
            "-from [get_cells {u_two/a_q_reg u_two/gg.g_q_reg}]",
            ["a_q", "g_q"],
        ),
        (
            "-from [get_pins u_two/e]",
            {"direction": "input", "flop": "u_two/c_q_reg"},
            "-from [get_cells u_two/c_q_reg]",
            ["c_q"],
        ),
    ],
)
def test_the_note_names_what_waives(
    options: str,
    said: dict[str, Any],
    hint: str,
    waived: list[str],
    tmp_path: Path,
    fixtures_dir: Path,
) -> None:
    role, other = ("to", "-from [get_clocks a] ") if "-to" in options else ("from", "")
    name = options.split()[-1].rstrip("]")
    joint = other + options + (" -to [get_clocks b]" if role == "from" else "")
    for at, line in enumerate((options, joint)):
        payload, warnings = _build(tmp_path / str(at), fixtures_dir, line)
        assert _waived(payload) == []
        entry = {"source": "sdc_pin_direction", "name": name, "file": "c.sdc", "line": 3}
        assert payload["unmatched_names"] == [{**entry, "role": role, **said}]
        assert len(warnings) == 1 and hint in warnings[0]
        assert pin_hint(payload["unmatched_names"][0]) == hint
    payload, warnings = _build(tmp_path / "w", fixtures_dir, hint.split(", or ")[-1])
    assert (_waived(payload), warnings) == (waived, [])


def test_the_words(tmp_path: Path, fixtures_dir: Path) -> None:
    _payload_, warnings = _build(tmp_path, fixtures_dir, "-to [get_pins u_clk/cb]")
    assert warnings == [
        "SDC set_false_path -to object 'u_clk/cb' (c.sdc:3) matches an input pin of a "
        "hierarchical instance, which is no path endpoint: it is read as a point on the path, "
        "waiving only the crossings on its net that pass it, not those into the flops it "
        "clocks; name -to [get_clocks b] for every flop on the clock, or "
        "-to [get_pins u_clk/q_reg/D]"
    ]
    _payload_, warnings = _build(tmp_path, fixtures_dir, "-from [get_pins u_two/d]")
    assert warnings[0].endswith(
        "that pass it, not those out of the flops behind it; name those flops "
        "(-from [get_cells {u_two/a_q_reg u_two/gg.g_q_reg}])"
    )
    for query in ("cdc", "rdc"):
        args = ["query", query, "--db", str(default_db_path(tmp_path))]
        result = CliRunner().invoke(main, args)
        assert result.exit_code == 0, result.output
        assert (
            "u_two/d (-from input pin, c.sdc:3; name -from [get_cells "
            "{u_two/a_q_reg u_two/gg.g_q_reg}])." in result.output
        )


@pytest.mark.parametrize(
    "options",
    [
        "-to [get_pins u_asg/d]",  # data goes into the flop past it
        "-to [get_pins u_clk/ca] -from [get_nets nosuch]",
        "-to [get_pins {u_asg/[cd]*}]",  # the clock pin and a pin that data passes
        "-from [get_pins u_in/q]",
    ],
)
def test_no_note(options: str, tmp_path: Path, fixtures_dir: Path) -> None:
    payload, _warnings = _build(tmp_path, fixtures_dir, options)
    rows = payload.get("unmatched_names", [])
    said = [r["name"] for r in rows if r["source"] == "sdc_pin_direction"]
    assert said == (["u_clk/ca"] if "ca]" in options else [])


def test_a_pin_of_an_instance_without_a_crossing(tmp_path: Path) -> None:
    """The flop of another instance of the module is not named: it would waive
    nothing for this one."""
    (tmp_path / "top.sv").write_text(
        """module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module top(input logic ca, cb, d, output logic [1:0] q);
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q[0]));
  leaf v (.ca(ca), .cb(ca), .d(d), .q(q[1]));
endmodule
"""
    )
    (tmp_path / "c.sdc").write_text(
        f"{_CLOCKS}set_false_path -to [get_pins v/q]\nset_false_path -to [get_pins u/q]\n"
    )
    run_build(tmp_path, options=_OPTIONS)
    rows = _payload(tmp_path)["unmatched_names"]
    assert [(r["name"], r.get("flop")) for r in rows] == [("u/q", "u/q_reg/D"), ("v/q", None)]


def test_many_names() -> None:
    flops = tuple(f"u/{n}_reg/D" for n in "abcd")
    row = PinNote("u/q", "c.sdc", 3, "to", "output", flops, (), ("k", "l")).entry()
    assert row == {
        "role": "to",
        "direction": "output",
        "flop": "u/a_reg/D",
        "flops": ["u/a_reg/D", "u/b_reg/D", "u/c_reg/D"],
        "flop_count": 4,
        "clocks": ["k", "l"],
    }
    assert pin_hint(row) == (
        "-to [get_clocks {k l}] for every flop on the clock, or "
        "-to [get_pins {u/a_reg/D u/b_reg/D u/c_reg/D}], +1 more"
    )
    assert flop_options("to", ["u[1]/r_reg", "u[1]/q_reg/D"]) == (
        "-to [get_pins {u[1]/q_reg/D}] and -to [get_cells {u[1]/r_reg}]"
    )


def test_the_fixture_and_an_update(tmp_path: Path, fixtures_dir: Path) -> None:
    root = tmp_path / "r"
    shutil.copytree(fixtures_dir / "sdc_pin_flops", root)
    run_build(root, options=_OPTIONS)
    before = _payload(root)
    said = {r["name"]: r.get("flops", [r.get("flop")]) for r in before["unmatched_names"]}
    assert said["u_two/d"] == ["u_two/a_q_reg", "u_two/gg.g_q_reg"]
    assert said["u_asg/q"] == ["u_asg/q_int_reg/D"]
    assert len(said) == 5
    path = root / "top.sv"
    text = path.read_text()
    changed = text.replace("  assign q = q_mid;\n", "  always_ff @(posedge cb) q <= d;\n")
    path.write_text(changed.replace("c_q <= e", "c_q <= e & d"))
    run_update(root, options=_OPTIONS)
    updated = _payload(root)
    said = {r["name"]: r.get("flops", [r.get("flop")]) for r in updated["unmatched_names"]}
    assert said["u_two/d"] == ["u_two/a_q_reg", "u_two/c_q_reg", "u_two/gg.g_q_reg"]
    assert said["u_asg/q"] == ["u_asg/q_reg/D"]
    run_build(root, options=_OPTIONS)
    assert _payload(root) == updated
    path.write_text(text)
    run_update(root, options=_OPTIONS)
    assert _payload(root) == before
