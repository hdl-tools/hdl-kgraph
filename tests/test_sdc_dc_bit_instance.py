"""``s_reg_0_`` names the instance array element ``s_reg[0]``, not a flop (#475).

Where a register cell name is also an instance's, the instance wins (#316),
and so does the element ``{s_reg[0]}`` of an instance array ``s_reg`` over bit
0 of a flop ``s`` (#328). Design Compiler and flattening tools write that name
``s_reg_0_``, which skipped the check: it waived (or tied) the flop ``s``, with
no warning, and the element it names stayed listed. A register pin
(``s_reg_0_/D``) is none of the instance's, so it now matches no net, as
``{s_reg[0]/D}`` does.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_dc_bit_instance"


def _built(
    root: Path, fixtures_dir: Path, design: str, line: str
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and SDC warnings of *design* with the clocks ``a`` /
    ``b`` and *line* as line 3 of ``c.sdc``."""
    (root / design).write_text((fixtures_dir / _DIR / design).read_text())
    (root / "c.sdc").write_text((fixtures_dir / _DIR / "clocks.sdc").read_text() + line + "\n")
    report = run_build(root)
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = json.loads(SqliteStore(db).load_summary("clock_domains") or "{}")
    assert summary.clock_summary(graph) == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "SDC " in w]


def _names(entries: list[dict[str, Any]]) -> list[str]:
    """The instances of the crossings *entries*, else the launching net."""
    return sorted({n for e in entries for n in e.get("instances") or [str(e["signal_name"])]})


def _result(payload: dict[str, Any]) -> tuple[list[str], list[str]]:
    return _names(payload.get("cdc_suppressed", [])), _names(payload["cdc_suspects"])


def _both(obj: str) -> str:
    """A false path to *obj*, which names bit 0 of a register, and to bit 1 (#692)."""
    paths = [f"set_false_path -to {name}" for name in (obj, obj.replace("_0_", "_1_"))]
    return "; ".join(paths)


def _element(name: str, *others: str) -> tuple[list[str], list[str]]:
    """*name* waived, the flop ``s``'s ``a_q`` and *others* listed."""
    return [name], sorted(["a_q", *others])


_E0 = _element("top.s_reg[0]", "top.s_reg[1]")
_E1 = _element("top.s_reg[1]", "top.s_reg[0]")
_M0 = _element("mid.s_reg[0]", "mid.s_reg[1]")
_FLOP = (["a_q"], ["d"])


@pytest.mark.parametrize(
    ("design", "obj", "result"),
    [
        ("base.sv", "-to [get_cells s_reg_0_]", _E0),
        ("base.sv", "-to [get_cells s_reg_1_]", _E1),
        ("mid.sv", "-to [get_cells m/s_reg_0_]", _M0),
        ("mid.sv", "-to [get_cells -hierarchical s_reg_0_]", _M0),  # below the top (#521)
        ("dims.sv", "-to [get_cells s_reg_1__0_]", None),
        ("bounds.sv", "-to [get_cells s_reg_1_]", _E1),
        # One crossing of both elements: s_reg[1]'s path is still timed (#517).
        ("launch.sv", "-from [get_cells s_reg_0_]", ([], ["s", "top.s_reg[1]"])),
        ("units.sv", "-to [get_cells u2/s_reg_0_]", None),
        # As before #475.
        ("base.sv", "-to [get_cells {s_reg[0]}]", _E0),
        ("base.sv", "-to [get_cells {s_reg_0_/q_reg}]", _E0),
        ("base.sv", "-to [get_cells s_reg_0__q_reg]", _E0),
        ("other.sv", "-to [get_cells w_0_]", _element("top.w[0]", "top.w[1]")),
        ("mid.sv", "-to [get_cells m_s_reg_0_]", _M0),
        ("block.sv", "-to [get_cells g_s_reg_0_]", _element("top.g.s_reg[0]", "top.g.s_reg[1]")),
    ],
)
def test_the_element_is_named(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    obj: str,
    result: tuple[list[str], list[str]] | None,
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    if design == "dims.sv":
        result = _element("top.s_reg[1][0]", *(f"top.s_reg[{i}]" for i in ("0][0", "0][1", "1][1")))
    elif design == "units.sv":
        result = _element("witharr.s_reg[0]", "b_q", "witharr.s_reg[1]")
    assert _result(payload) == result
    assert warnings == []


@pytest.mark.parametrize(
    ("design", "obj"),
    [
        ("base.sv", "-to [get_pins s_reg_0_/D]"),
        ("mid.sv", "-to [get_pins m/s_reg_0_/D]"),
        ("dims.sv", "-to [get_pins s_reg_1__0_/D]"),
        ("launch.sv", "-from [get_pins s_reg_0_/Q]"),
        # The `:` form of a flattened element is not read: safe, and warned.
        ("mid.sv", "-to [get_cells {m:s_reg_0_}]"),
        # As before #475.
        ("base.sv", "-to [get_pins {s_reg[0]/D}]"),
        ("mid.sv", "-to [get_pins m_s_reg_0_/D]"),
    ],
)
def test_the_instance_has_no_register_pin(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    name = obj.split("[get_")[1].split(" ", 1)[1].removesuffix("]").strip("{}")
    assert _result(payload)[0] == []
    assert len(_result(payload)[1]) == 2  # the flop's, and the array's as one
    assert warnings == [
        f"SDC set_false_path object {name!r} (c.sdc:3) matches no net; it waives nothing"
    ]


@pytest.mark.parametrize(
    ("line", "warning"),
    [
        (
            "set_case_analysis 0 [get_pins s_reg_0_/Q]",
            "SDC set_case_analysis target 's_reg_0_/Q' (c.sdc:3) matches no net; it ties nothing",
        ),
        (
            "create_clock -name z -period 3 [get_pins s_reg_0_/Q]",
            "SDC clock 'z' object 's_reg_0_/Q' (c.sdc:3) matches no net",
        ),
    ],
)
def test_ties_and_clocks(tmp_path: Path, fixtures_dir: Path, line: str, warning: str) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "launch.sv", line)
    assert _result(payload) == ([], ["s", "w"])
    assert "static_nets" not in payload
    assert warnings == [warning]


@pytest.mark.parametrize(
    ("obj", "waived"),
    [
        ("[get_cells u1/s_reg_0_]", ["b_q"]),
        ("[get_cells u1_s_reg_0_]", ["b_q"]),
        ("[get_pins u1/s_reg_0_/D]", ["b_q"]),
        ("[get_cells {u1:s_reg_0_}]", ["b_q"]),
        # Not u2's flop: there the name is the element's.
        ("[get_cells {u*/s_reg_0_}]", ["b_q"]),
        ("[get_pins {u*/s_reg_0_/D}]", ["b_q"]),
    ],
)
def test_an_array_elsewhere_hides_no_register(
    tmp_path: Path, fixtures_dir: Path, obj: str, waived: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "units.sv", _both(obj))
    assert _result(payload)[0] == waived
    assert "a_q" in _result(payload)[1]
    assert warnings == []


@pytest.mark.parametrize(
    ("design", "obj", "result"),
    [
        ("none.sv", "[get_cells s_reg_0_]", (["a_q"], [])),
        ("none.sv", "[get_pins s_reg_0_/D]", (["a_q"], [])),
        ("other.sv", "[get_cells s_reg_0_]", _FLOP),
        ("other.sv", "[get_pins s_reg_0_/D]", _FLOP),
        # The array is named with its block's scope (#415), and one index of two
        # names no element (#328).
        ("block.sv", "[get_cells s_reg_0_]", _FLOP),
        ("block.sv", "[get_pins s_reg_0_/D]", _FLOP),
        ("dims.sv", "[get_cells s_reg_0_]", _FLOP),
    ],
)
def test_the_register_is_named(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    obj: str,
    result: tuple[list[str], list[str]],
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, _both(obj))
    assert _result(payload) == result
    assert warnings == []


@pytest.mark.parametrize(
    "obj", ["[get_cells s_reg_3_]", "[get_pins s_reg_3_/D]", "[get_cells {s_reg[3]}]"]
)
def test_an_index_past_the_array_is_a_bit(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    """It names no element (#328) but one of the four bits of the register (#692)."""
    payload, _w = _built(tmp_path, fixtures_dir, "bounds.sv", f"set_false_path -to {obj}")
    assert "a_q" in _result(payload)[1]
    assert [row["source"] for row in payload["unmatched_names"]] == ["sdc_partial_false_path"]
