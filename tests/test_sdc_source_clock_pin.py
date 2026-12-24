"""``-source [get_pins div_reg/CK]`` names the clock of the register (#533).

FPGA and ASIC tools write the ``-source`` of a divided clock as the clock pin of
the dividing register. The graph holds no input pin of a register, so the object
matched no net and the clock had no master. It is read now as the net that clocks
the register, in the copy the path names. A clock's own object on that pin is
still refused. A ``-source`` that matches no net is always said, not only where
some waiver asks for generated clocks. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import (
    CDC_READING,
    CDC_READING_META,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_source_clock_pin"
_CLOCKS = (
    "create_clock -name a -period 5 [get_ports ca]\ncreate_clock -name b -period 7 [get_ports cb]\n"
)
_FROM_A = "set_false_path -from [get_clocks -include_generated_clocks a] -to [get_clocks a]\n"
_KEPT = (
    "; '{}' is an input pin of the register, which the graph does not hold: name the net feeding "
    "'{}', or the register's output pin '{}' for a clock the flop drives"
)


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _built(root: Path, fixtures: Path, design: str, lines: str) -> tuple[dict[str, Any], list[str]]:
    shutil.copy(fixtures / _DIR / design, root)
    (root / "c.sdc").write_text(_CLOCKS + lines)
    report = run_build(root)
    return _payload(root), [w for w in report.warnings if "SDC" in w]


def _generated(source: str, own: str, ratio: int) -> str:
    more = _FROM_A if ratio == 2 else ""
    return f"create_generated_clock -name k -divide_by {ratio} -source {source} {own}\n{more}"


def _rows(payload: dict[str, Any], signal: str) -> list[bool]:
    return sorted(
        bool(e.get("declared_async")) for e in payload["cdc_suspects"] if e["signal_name"] == signal
    )


@pytest.mark.parametrize(
    ("design", "own", "signal", "source"),
    [
        ("flat.sv", "[get_pins div_reg/Q]", "r", "[get_pins div_reg/CK]"),
        ("flat.sv", "[get_pins div_reg/Q]", "r", "[get_pins div_reg/C]"),
        ("flat.sv", "[get_pins div_reg/Q]", "r", "[get_pins div_reg/CP]"),
        ("flat.sv", "[get_pins div_reg/q]", "r", "[get_pins div_reg/clk]"),
        ("flat.sv", "[get_pins div_reg/Q]", "r", "div_reg/CLK"),
        # Another register of the same clock says the same.
        ("flat.sv", "[get_pins div_reg/Q]", "r", "[get_pins q_reg/CK]"),
        # An element of a bus, in Vivado's and in Design Compiler's form.
        ("flat.sv", "[get_nets bus]", "br", "[get_pins {dv_reg[1]/C}]"),
        ("flat.sv", "[get_nets bus]", "br", "[get_pins dv_reg_1_/CK]"),
        # As before: the net itself.
        ("flat.sv", "[get_pins div_reg/Q]", "r", "[get_ports ca]"),
    ],
)
def test_the_clock_pin_names_the_master(
    tmp_path: Path, fixtures_dir: Path, design: str, own: str, signal: str, source: str
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, _generated(source, own, 1))
    assert (_rows(payload, signal), warnings) == ([], [])
    payload, warnings = _built(tmp_path, fixtures_dir, design, _generated(source, own, 2))
    assert (_rows(payload, signal), warnings) == ([True], [])
    # The ratio alone declares nothing.
    line = _generated(source, own, 2).replace(_FROM_A, "")
    payload, warnings = _built(tmp_path, fixtures_dir, design, line)
    assert (_rows(payload, signal), warnings) == ([False], [])


@pytest.mark.parametrize("design", ["copies.sv", "flat.vhd"])
@pytest.mark.parametrize(
    "source", ["[get_pins p/div_reg/CK]", "[get_pins {p:div_reg:C}]", "[get_pins p_div_reg/clk]"]
)
def test_in_the_copy_the_path_names(
    tmp_path: Path, fixtures_dir: Path, design: str, source: str
) -> None:
    """``p`` is clocked by ca and ``v`` by cb, so the pin of p names a."""
    own = "[get_pins p/div_reg/Q]"
    payload, warnings = _built(tmp_path, fixtures_dir, design, _generated(source, own, 1))
    assert (_rows(payload, "r"), warnings) == ([False], [])
    assert payload["same_clock_suppressed_count"] == 1
    payload, warnings = _built(tmp_path, fixtures_dir, design, _generated(source, own, 2))
    assert (_rows(payload, "r"), warnings) == ([False, True], [])


def test_the_other_copy_has_another_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    line = _generated("[get_pins v/div_reg/CK]", "[get_pins p/div_reg/Q]", 2)
    payload, warnings = _built(tmp_path, fixtures_dir, "copies.sv", line)
    assert (_rows(payload, "r"), warnings) == ([False], [])  # one row for both copies


@pytest.mark.parametrize(
    ("design", "own", "signal", "name", "pin"),
    [
        # The bits of mix have two clocks, and the copies of leaf, too.
        ("flat.sv", "[get_nets two]", "mr", "mix_reg[1]", "C"),
        ("copies.sv", "[get_pins p/div_reg/Q]", "r", "*/div_reg", "CK"),
        # No clock pin, and no such register.
        ("flat.sv", "[get_pins div_reg/Q]", "r", "div_reg", "D"),
        ("flat.sv", "[get_pins div_reg/Q]", "r", "div_reg", "CLR"),
        ("flat.sv", "[get_pins div_reg/Q]", "r", "nope_reg", "CK"),
    ],
)
def test_a_pin_that_names_no_single_clock(
    tmp_path: Path, fixtures_dir: Path, design: str, own: str, signal: str, name: str, pin: str
) -> None:
    kept = _KEPT.format(pin, pin, f"{name}/Q")
    source = f"[get_pins {{{name}/{pin}}}]"
    for ratio in (1, 2):
        payload, warnings = _built(tmp_path, fixtures_dir, design, _generated(source, own, ratio))
        assert set(_rows(payload, signal)) == {False}
        (warning,) = warnings
        assert warning.endswith(kept)


def test_each_top_has_its_own_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    """The register of another top-level unit, on another clock, is no second
    candidate: no elaboration has both."""
    other = (
        "module bench(input logic ca, cb, output logic div);\n"
        "  always_ff @(posedge cb) div <= ~div;\nendmodule\n"
    )
    (tmp_path / "bench.sv").write_text(other)
    line = _generated("[get_pins div_reg/CK]", "[get_pins div_reg/Q]", 2)
    payload, warnings = _built(tmp_path, fixtures_dir, "flat.sv", line)
    assert (_rows(payload, "r"), warnings) == ([True], [])


def test_a_clocks_own_object_is_refused_as_before(tmp_path: Path, fixtures_dir: Path) -> None:
    line = "create_clock -name k -period 3 [get_pins div_reg/CK]\n"
    payload, warnings = _built(tmp_path, fixtures_dir, "flat.sv", line)
    assert [u["source"] for u in payload["unmatched_names"]] == ["sdc_clock"]
    (warning,) = warnings
    assert "'CK' is an input pin of the register, and a clock defined there" in warning


@pytest.mark.parametrize(
    ("source", "name", "hint"),
    [
        ("[get_ports nope]", "nope", ""),
        ("{leaf/p/div_reg/Q}", "leaf/p/div_reg/Q", ""),
        ("[get_pins nope_reg/CK]", "nope_reg/CK", _KEPT.format("CK", "CK", "nope_reg/Q")),
        (
            "[get_nets div]",
            "div",
            "; without a path or -hierarchical it names the top level only, and that name is in "
            "1 module (leaf) further down: use -hierarchical, or a path (p/div, v/div), or set "
            "[build].top to the unit the file is for",
        ),
    ],
)
def test_a_source_that_matches_no_net_is_said(
    tmp_path: Path, fixtures_dir: Path, source: str, name: str, hint: str
) -> None:
    line = f"create_generated_clock -name k -divide_by 2 -source {source} [get_pins p/div_reg/Q]\n"
    payload, warnings = _built(tmp_path, fixtures_dir, "copies.sv", line)
    (row,) = payload["unmatched_names"]
    assert (row["source"], row["name"], row["clock"], row["line"]) == (
        "sdc_clock_source",
        name,
        "k",
        3,
    )
    assert warnings == [
        f"SDC generated clock 'k' -source object {name!r} (c.sdc:3) matches no net{hint}"
    ]
    shown = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert f"{name} (-source of SDC generated clock k, c.sdc:3" in shown.output


@pytest.mark.parametrize(
    "source", ["[get_ports ca]", "ca", "[get_nets v/div]", "[get_pins {*/div_reg/CK}]"]
)
def test_a_source_that_matches_a_net_is_not(
    tmp_path: Path, fixtures_dir: Path, source: str
) -> None:
    line = f"create_generated_clock -name k -divide_by 2 -source {source} [get_pins p/div_reg/Q]\n"
    payload, warnings = _built(tmp_path, fixtures_dir, "copies.sv", line)
    assert (payload.get("unmatched_names"), warnings) == (None, [])


# -- update --------------------------------------------------------------------


@pytest.mark.parametrize("ratio", [1, 2])
def test_update_binds_the_pin_once(tmp_path: Path, fixtures_dir: Path, ratio: int) -> None:
    """A database from before has no edge to the register."""
    line = _generated("[get_pins div_reg/CK]", "[get_pins div_reg/Q]", ratio)
    built, _w = _built(tmp_path, fixtures_dir, "flat.sv", line)
    with closing(sqlite3.connect(default_db_path(tmp_path))) as conn, conn:
        conn.execute("DELETE FROM edges WHERE json_extract(attrs, '$.role') = 'master_source'")
        conn.execute("UPDATE meta SET value = 'clock-objects' WHERE key = ?", (CDC_READING_META,))
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )
    report = run_update(tmp_path)
    assert report.full_rebuild_reason is None
    assert report.reparsed == {"c.sdc": "-source clock pins not bound"}
    assert _payload(tmp_path) == built
    assert SqliteStore(default_db_path(tmp_path)).load_meta()[CDC_READING_META] == CDC_READING
    assert run_update(tmp_path).up_to_date
