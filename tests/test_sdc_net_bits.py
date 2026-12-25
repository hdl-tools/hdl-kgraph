"""Design Compiler's bits of arrays and of named types, and of nets (#589).

``a_q_reg_3_`` named the register ``a_q`` only when its own type has a packed
range. It now names one with unpacked dimensions or of a named type, too, and
``get_nets a_q_3_`` names what ``get_nets {a_q[3]}`` does.
NetworkX == stored == SQL.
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
_OPTIONS = BuildOptions(top=["btop"])
_WIDE = ["array_q", "mem_q", "packed_q", "pkg_q", "type_q"]


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _built(root: Path, fixtures_dir: Path, sdc: str) -> tuple[dict[str, Any], list[str]]:
    shutil.copytree(fixtures_dir / "sdc_net_bits", root)
    (root / "bits.sdc").write_text(f"{_CLOCKS}{sdc}\n")
    report = run_build(root, options=_OPTIONS)
    return _payload(root), [w for w in report.warnings if "bits.sdc" in w]


def _waived(payload: dict[str, Any], key: str = "cdc_suppressed") -> list[tuple[str, list[str]]]:
    return sorted((e["signal_name"], e["instances"]) for e in payload.get(key, []))


@pytest.mark.parametrize("net", _WIDE)
@pytest.mark.parametrize(
    ("form", "bracket"),
    [
        ("-from [get_cells u0/%s_reg_3_]", "-from [get_cells {u0/%s_reg[3]}]"),
        ("-from [get_pins u0/%s_reg_3_/Q]", "-from [get_pins {u0/%s_reg[3]/Q}]"),
        ("-from [get_nets u0/%s_3_]", "-from [get_nets {u0/%s[3]}]"),
        ("-through [get_nets u0/%s_1__2_]", "-through [get_nets {u0/%s[1][2]}]"),
        ("-from [get_nets u0_%s_3_] -to [get_clocks b]", "-from [get_nets {u0_%s[3]}]"),
        ("-from [get_nets u0:%s_3_] -to [get_clocks b]", "-from [get_nets {u0:%s[3]}]"),
    ],
)
def test_a_bit_names_what_the_bracket_form_does(
    form: str, bracket: str, net: str, tmp_path: Path, fixtures_dir: Path
) -> None:
    bits, warned = _built(tmp_path / "bits", fixtures_dir, f"set_false_path {form % net}")
    same, _w = _built(tmp_path / "same", fixtures_dir, f"set_false_path {bracket % net}")
    # Only `mem_q` has two dimensions, and it has no element 3 (#692).
    there = (net == "mem_q") == ("_1__2_" in form)
    assert _waived(bits) == _waived(same) == ([(net, ["btop.u0"])] if there else [])
    assert _waived(bits, "cdc_suspects") == _waived(same, "cdc_suspects")
    assert (warned == []) == there


@pytest.mark.parametrize(
    "name", ["get_cells u0/gg.gen_q_reg_3_", "get_nets u0/gg.gen_q_3_", "get_nets u0/gg/gen_q_3_"]
)
def test_a_bit_of_an_array_in_a_generate_block(
    name: str, tmp_path: Path, fixtures_dir: Path
) -> None:
    payload, warned = _built(tmp_path / "r", fixtures_dir, f"set_false_path -from [{name}]")
    assert _waived(payload) == [("gen_q", ["btop.u0"])]
    assert warned == []


@pytest.mark.parametrize(
    "name", ["get_cells u0/one_q_reg_3_", "get_pins u0/one_q_reg_3_/Q", "get_nets u0/one_q_3_"]
)
def test_a_net_of_one_bit_has_no_bits(name: str, tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warned = _built(tmp_path / "r", fixtures_dir, f"set_false_path -from [{name}]")
    assert _waived(payload) == []
    assert "matches no net; it waives nothing" in warned[0]


def test_the_net_of_that_name_wins(tmp_path: Path, fixtures_dir: Path) -> None:
    """``ul/array_q_3_`` is a net of its own; in ``u0``, which has none, a bit."""
    sdc = "set_false_path -from [get_nets {ul/array_q_3_ ul/array_q_3_}]"
    payload, _w = _built(tmp_path / "ul", fixtures_dir, sdc)
    assert _waived(payload) == []
    payload, _w = _built(
        tmp_path / "cell", fixtures_dir, "set_false_path -from [get_cells ul/array_q_reg_3_]"
    )
    assert _waived(payload) == [("array_q", [])]


@pytest.mark.parametrize("name", ["get_pins u0/type_q_reg_3_/Q", "get_nets u0/packed_q_3_"])
def test_a_tie_is_not_read_so(name: str, tmp_path: Path, fixtures_dir: Path) -> None:
    """One bit tied would tie the whole net where it selects (``if (type_q)``)."""
    payload, warned = _built(tmp_path / "r", fixtures_dir, f"set_case_analysis 0 [{name}]")
    assert "static_nets" not in payload
    assert "it ties nothing" in warned[0]


@pytest.mark.parametrize(
    ("name", "found"), [("get_pins div_reg_3_/Q", True), ("get_nets div_3_", False)]
)
def test_a_clock_on_a_bit(name: str, found: bool, tmp_path: Path) -> None:
    """A register's bit names its clock; a net's bit is said to match no net."""
    (tmp_path / "t.sv").write_text(
        """module btop(input logic ca, cb, d, output logic q);
  logic div [4];
  logic a_q;
  always_ff @(posedge ca) div[3] <= ~div[3];
  always_ff @(posedge div[3]) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
"""
    )
    sdc = f"create_generated_clock -name g -divide_by 2 -source [get_ports ca] [{name}]"
    (tmp_path / "bits.sdc").write_text(f"{_CLOCKS}{sdc}\n")
    warnings = [w for w in run_build(tmp_path, options=_OPTIONS).warnings if "bits.sdc" in w]
    assert warnings == (
        [] if found else ["SDC clock 'g' object 'div_3_' (bits.sdc:3) matches no net"]
    )
    assert [e["signal_name"] for e in _payload(tmp_path)["cdc_suspects"]] == ["a_q"]


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    shutil.copytree(fixtures_dir / "sdc_net_bits", tmp_path / "r")
    report = run_build(tmp_path / "r", options=_OPTIONS)
    assert not [w for w in report.warnings if "bits.sdc" in w]
    assert _waived(_payload(tmp_path / "r")) == [
        ("array_q", ["btop.u0"]),
        ("mem_q", ["btop.u0"]),
        ("type_q", ["btop.u1"]),
    ]


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("get_cells u0/array_q_reg_3_", "logic array_q [4];\n  logic [3:0] mem_q", None),
        ("get_nets u0/array_q_3_", "logic array_q [4];\n  logic [3:0] mem_q", None),
        ("get_nets u0/type_q_3_", "  nib_t type_q;", "  nib_t type_q;\n  logic type_q_3_;"),
    ],
)
def test_update_equals_build(
    name: str, old: str, new: str | None, tmp_path: Path, fixtures_dir: Path
) -> None:
    """The declaration of the net loses its width, or a net of that name comes."""
    root = tmp_path / "r"
    before, _w = _built(root, fixtures_dir, f"set_false_path -from [{name}]")
    assert len(_waived(before)) == 1
    path = root / "top.sv"
    text = path.read_text()
    assert text.count(old) == 1
    path.write_text(text.replace(old, new or old.replace(" [4]", "")))
    run_update(root, options=_OPTIONS)
    updated = _payload(root)
    assert _waived(updated) == []
    path.write_text(text)
    run_update(root, options=_OPTIONS)
    assert _payload(root) == before
    path.write_text(text.replace(old, new or old.replace(" [4]", "")))
    run_build(root, options=_OPTIONS)
    assert _payload(root) == updated


@pytest.mark.parametrize("name", ["get_cells r_reg_3_", "get_nets r_3_"])
def test_a_reset_domain_crossing(name: str, tmp_path: Path) -> None:
    (tmp_path / "t.sv").write_text(
        """module btop(input logic ca, cb, d, output logic q);
  logic r [4];
  always_ff @(posedge ca) r[3] <= d;
  always_ff @(posedge cb or negedge r[3]) if (!r[3]) q <= 1'b0; else q <= d;
endmodule
"""
    )
    counts = []
    for sdc in ("", f"set_false_path -from [{name}]", "set_false_path -from [get_nets {r[3]}]"):
        (tmp_path / "bits.sdc").write_text(f"{_CLOCKS}{sdc}\n")
        run_build(tmp_path, options=_OPTIONS)
        counts.append(_payload(tmp_path).get("rdc_count", 0))
    assert counts == [1, 0, 0]
