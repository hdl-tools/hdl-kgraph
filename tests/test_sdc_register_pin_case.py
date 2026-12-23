"""The pin of a register object matches in any case (#437).

``set_false_path -to [get_pins u/q_reg/d]`` matched no net: a register pin
was read only in upper case (``D``, ``CLK``, ``CLRN``, ``Q``), though Quartus
names them in lower case and #423 reads the rest of a VHDL path in any case.
A pin name is a library's, not an HDL identifier, so it is now read in any
case in SV and VHDL alike, wherever a register pin is read: false paths
(#316, #328), ``set_case_analysis`` and clocks (#403), ``-source`` (#413).
Each form gives what its upper-case twin gives, and the messages keep the
spelling written. Quartus's ``ena``, ``prn`` and ``aclr`` are read too.

A net, port or black-box pin really called ``d`` under an instance called
like a register cell keeps the object, also where a glob matches both.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.clocks import (
    REGISTER_DATA_PINS,
    REGISTER_PINS,
    REGISTER_RESET_PINS,
    register_net,
    register_object_hint,
    register_pin,
    register_pin_name,
)
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_register_pin_case"
_PINS = "sdc_register_output_pins"
_CLOCKS = (("a", "ca"), ("b", "cb"), ("c", "cc"), ("e", "cd"))

#: ``(net, query, via, confidence)`` of a CONSTRAINS edge.
_Edge = tuple[str, str, str, float]


def _built(root: Path, design: Path, line: str) -> tuple[dict[str, Any], list[str], list[_Edge]]:
    """The clock payload, the SDC warnings and the net edges of the constraint
    *line*, after a clock on each clock port of *design*."""
    text = design.read_text()
    root.mkdir(parents=True, exist_ok=True)
    (root / design.name).write_text(text)
    pre = [
        f"create_clock -name {name} -period {n + 3} [get_ports {port}]"
        for n, (name, port) in enumerate(_CLOCKS)
        if f"{port}," in text
    ]
    (root / "c.sdc").write_text("\n".join([*pre, line]) + "\n")
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    edges = sorted(
        (
            dst.split(":")[-1],
            str(data["attrs"].get("query")),
            "/".join(graph.nodes[v]["name"] for v in data["attrs"].get("via") or ()),
            data["confidence"],
        )
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CONSTRAINS
        and data["attrs"]["line_span"][0] > len(pre)
        and data["attrs"].get("query") != "clocks"
    )
    return payload, [w for w in report.warnings if "SDC " in w], edges


def _ends(entries: list[dict[str, Any]]) -> list[str]:
    """Each crossing's launching net, and the copies it stands for."""
    return sorted("@".join([str(e["signal_name"]), *e.get("instances", ())]) for e in entries)


def _verdict(payload: dict[str, Any]) -> tuple[list[str], list[str], list[Any]]:
    """What is waived, what is listed, and the listed reset-domain crossings."""
    rdc = [e["reset_domains"] for e in payload.get("rdc_crossings", [])]
    return _ends(payload.get("cdc_suppressed", [])), _ends(payload["cdc_suspects"]), rdc


# -- the issue's rows ---------------------------------------------------------------------


@pytest.mark.parametrize("pin", ["d", "[dD]", "ce", "Ce", "en", "ena", "ENA", "Ena"])
@pytest.mark.parametrize("options", ["", "-from [get_clocks a] "], ids=["alone", "joint"])
def test_sv_data_pin(tmp_path: Path, fixtures_dir: Path, options: str, pin: str) -> None:
    payload, warnings, edges = _built(
        tmp_path,
        fixtures_dir / _DIR / "inp.sv",
        f"set_false_path {options}-to [get_pins {{u/q_reg/{pin}}}]",
    )
    assert (_verdict(payload), warnings) == ((["d"], [], []), [])
    assert "unmatched_names" not in payload
    # No edge to a port ``d``; a glob's one match is 0.8, as any glob's.
    assert edges == [("leaf.q", "registers", "", 0.8 if "[" in pin else 1.0)]


@pytest.mark.parametrize("path", ["U_X/Y_Z/Q_REG/d", "u_x/y_z/q_reg/d", "u_x/y_z/Q_reg/[Dd]"])
@pytest.mark.parametrize("options", ["", "-from [get_clocks a] "], ids=["alone", "joint"])
def test_vhdl_data_pin(tmp_path: Path, fixtures_dir: Path, options: str, path: str) -> None:
    payload, warnings, edges = _built(
        tmp_path,
        fixtures_dir / "sdc_vhdl_case" / "up.vhd",
        f"set_false_path {options}-to [get_pins {{{path}}}]",
    )
    assert (_verdict(payload), warnings) == ((["n@rtl.u_x.y_z"], ["n@rtl.u_w.y_z"], []), [])
    assert {query for _net, query, _via, _conf in edges} == {"registers"}


@pytest.mark.parametrize("pin", ["clk", "Clk", "c", "ck", "cp", "q", "qn", "Qn"])
def test_from_pin(tmp_path: Path, fixtures_dir: Path, pin: str) -> None:
    payload, warnings, edges = _built(
        tmp_path / "sv",
        fixtures_dir / _DIR / "inp.sv",
        f"set_false_path -from [get_pins x_reg/{pin}]",
    )
    assert (_verdict(payload), warnings) == ((["d"], [], []), [])
    assert edges == [("top.x", "registers", "", 1.0)]
    payload, warnings, _edges = _built(
        tmp_path / "vhdl",
        fixtures_dir / "sdc_vhdl_case" / "up.vhd",
        f"set_false_path -from [get_pins U_X/y_z/N_reg/{pin}]",
    )
    assert (_verdict(payload), warnings) == ((["n@rtl.u_x.y_z"], ["n@rtl.u_w.y_z"], []), [])


@pytest.mark.parametrize("pin", ["q", "[qQ]", "qn"])
@pytest.mark.parametrize("options", ["", " -to [get_clocks b]"], ids=["alone", "joint"])
def test_through_pin(tmp_path: Path, fixtures_dir: Path, options: str, pin: str) -> None:
    payload, warnings, _edges = _built(
        tmp_path,
        fixtures_dir / _DIR / "inp.sv",
        f"set_false_path -through [get_pins {{x_reg/{pin}}}]{options}",
    )
    assert (_verdict(payload), warnings) == ((["d"], [], []), [])


@pytest.mark.parametrize(
    "pin", ["clr", "Clr", "clrn", "r", "rst", "pre", "sn", "[cC][lL][rR]", "prn", "PRN", "aclr"]
)
@pytest.mark.parametrize("options", ["", "-from [get_clocks a] "], ids=["alone", "joint"])
def test_reset_pin(tmp_path: Path, fixtures_dir: Path, options: str, pin: str) -> None:
    """A reset pin covers the crossing into the flop's reset only (#328)."""
    design = fixtures_dir / "sdc_register_names" / "rdc.sv"
    line = f"set_false_path {options}-to [get_pins {{qb_reg/{pin}}}]"
    payload, warnings, _edges = _built(tmp_path, design, line)
    assert (_verdict(payload), warnings) == ((["r"], ["r"], [["cc"]]), [])


@pytest.mark.parametrize(("pin", "waived"), [("d", ["b_q"]), ("clr", ["r"])])
def test_data_and_reset_pins_stay_apart(
    tmp_path: Path, fixtures_dir: Path, pin: str, waived: list[str]
) -> None:
    """``qr_reg/d`` waives b_q into qr's data, ``clr`` r into its reset."""
    line = f"set_false_path -to [get_pins qr_reg/{pin}]"
    design = fixtures_dir / "sdc_register_forms" / "forms.sv"
    payload, _warnings, _edges = _built(tmp_path / "low", design, line)
    upper, _warnings, _edges = _built(tmp_path / "up", design, line.replace(pin, pin.upper()))
    assert _verdict(payload) == _verdict(upper)
    assert _verdict(payload)[0] == waived


# -- every form reads as its upper-case twin ------------------------------------------------

_FP = "set_false_path"
_Z = (
    "create_clock -name z -period 3 {}\n"
    "set_false_path -from [get_clocks z] -to [get_clocks {{b e}}]"
)
_GEN = "create_generated_clock -name g -source {} -divide_by 1 {}"
_TIE = "set_case_analysis 0 {}"

#: ``(design, line with an upper-case pin P written @P)``.
_TWINS = [
    # #403: a case analysis and a clock on the output pin.
    (f"{_PINS}/case.sv", _TIE.format("[get_pins p1/sel_reg/@Q]")),
    (f"{_PINS}/case.sv", _TIE.format("p1/sel_reg/@Q")),
    (f"{_PINS}/case_flat.sv", _TIE.format("[get_pins sel_reg/@Q]")),
    (f"{_PINS}/clock.sv", _Z.format("[get_pins p1/div_reg/@Q]")),
    (f"{_PINS}/clock.sv", _Z.format("[get_pins p1/div_reg/@QN]")),
    (f"{_PINS}/clock.sv", _Z.format("[get_pins {p1:div_reg:@Q}]")),
    # #413: a -source object, and a generated clock's own.
    (
        "sdc_generated_source/gen.sv",
        _GEN.format("[get_pins p1/div_reg/@Q]", "[get_ports cg1]"),
    ),
    (
        "sdc_generated_source/gen.sv",
        _GEN.format("[get_ports cg1]", "[get_pins p1/div_reg/@Q]"),
    ),
    # Separators.
    (f"{_PINS}/case.sv", f"{_FP} -to [get_pins {{p1:q_reg:@D}}]"),
    (f"{_PINS}/case.sv", f"{_FP} -to [get_pins {{p1/q_reg:@D}}]"),
    (f"{_PINS}/case.sv", f"{_FP} -from [get_pins {{p1:a_q_reg/@CLK}}]"),
    (f"{_PINS}/case.sv", f"set_hierarchy_separator |\n{_FP} -to [get_pins {{p1|q_reg|@D}}]"),
    (f"{_PINS}/case.sv", f"set_hierarchy_separator .\n{_FP} -to [get_pins {{p1.q_reg.@D}}]"),
    (
        f"{_PINS}/case.sv",
        f"set_hierarchy_separator |\n{_FP} -from [get_clocks a] -to [get_pins {{p1|q_reg|@D}}]",
    ),
    # Bits, elements, generate scopes, globs and flattened names.
    (f"{_PINS}/case.sv", f"{_FP} -to [get_pins {{p1/q_reg[0]/@D}}]"),
    (f"{_PINS}/case.sv", f"{_FP} -to [get_pins {{p*/q_reg/@D}}]"),
    (f"{_PINS}/case.sv", f"{_FP} -to [get_pins {{p1/q*_reg/@D}}]"),
    (f"{_PINS}/case.sv", f"{_FP} -to [get_pins p1_q_reg/@D]"),
    (f"{_PINS}/case_gen.sv", f"{_FP} -to [get_pins g.u/q_reg/@D]"),
    (f"{_PINS}/case_arr.sv", f"{_FP} -to [get_pins {{u[1]/q_reg/@D}}]"),
    (f"{_PINS}/case_arr.sv", f"{_FP} -to [get_pins {{gl[1].v/q_reg/@D}}]"),
    (f"{_PINS}/case_arr.sv", f"{_FP} -from [get_pins gl_1__v_a_q_reg/@CLK]"),
    ("sdc_register_forms/forms.sv", f"{_FP} -through [get_pins a_q_reg/@Q] -to [get_clocks b]"),
]


def _pin_of(line: str) -> str:
    """The upper-case pin written ``@P`` in *line*."""
    tail = line.split("@")[1]
    return tail[: len(tail) - len(tail.lstrip("CDKLNQ"))]


def _spellings(line: str) -> list[str]:
    """How the pin of *line* can be written: a one-letter pin has no mixed
    case, and Tcl reads the ``[`` of an unbraced glob as a command."""
    mixed = ["mixed"] if len(_pin_of(line)) > 1 else []
    return ["lower", *mixed, *(["glob"] if "get_pins {" in line else [])]


@pytest.mark.parametrize(
    ("design", "line", "written"),
    [(design, line, written) for design, line in _TWINS for written in _spellings(line)],
)
def test_reads_as_its_upper_case_twin(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str, written: str
) -> None:
    head, tail = line.split("@")
    pin = _pin_of(line)
    rest = tail[len(pin) :]
    pin_as = {
        "lower": pin.lower(),
        "mixed": pin.capitalize(),
        "glob": "".join(f"[{c}{c.lower()}]" for c in pin),
    }[written]
    upper, upper_warnings, upper_edges = _built(
        tmp_path / "upper", fixtures_dir / design, head + pin + rest
    )
    assert upper_warnings == []
    assert any(query == "registers" for _net, query, _via, _conf in upper_edges)
    payload, warnings, edges = _built(
        tmp_path / "other", fixtures_dir / design, head + pin_as + rest
    )
    # The payload names a -source object as it is written.
    as_upper = json.loads(json.dumps(payload).replace(f"_reg/{pin_as}", f"_reg/{pin}"))
    assert (as_upper, warnings) == (upper, [])
    assert [e[:3] for e in edges] == [e[:3] for e in upper_edges]


# -- a real net, port or pin of that name ----------------------------------------------------

_ONE, _TWO, _BOX = "d", "x@two", "x@box"


def _copies(payload: dict[str, Any]) -> list[str]:
    """The waived crossings of real.sv / real.vhd: ``d`` is the one into the
    instance u1/s_reg, ``x`` in two (u2) the flop s, in box the black box's."""
    out = []
    for entry in payload.get("cdc_suppressed", []):
        unit = "two" if "p2" in entry["reader_id"] or "two" in entry["reader_id"] else "box"
        out.append(entry["signal_name"] + ("" if entry["signal_name"] == "d" else f"@{unit}"))
    return sorted(out)


@pytest.mark.parametrize("design", ["real.sv", "real.vhd"])
@pytest.mark.parametrize(
    ("obj", "waived"),
    [
        # The instance s_reg of u1, by name and through a glob, a Quartus
        # path and a flattened name: its port d.
        ("u1/s_reg/d", [_ONE]),
        ("u1/s_reg/[dD]", [_ONE]),
        ("u1/*_reg/d", [_ONE]),
        ("u1:*_reg:d", [_ONE]),
        ("u1_s_reg/d", [_ONE]),
        ("u1_*_reg/d", [_ONE]),
        # The flop s of u2.
        ("u2/s_reg/d", [_TWO]),
        ("u2/*_reg/d", [_TWO]),
        # Both match: what the glob named before, the port alone.
        ("u*/s_reg/d", [_ONE]),
        ("u*/*_reg/d", [_ONE]),
    ],
)
def test_a_real_port_wins(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str, waived: list[str]
) -> None:
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir / _DIR / design, f"set_false_path -to [get_pins {{{obj}}}]"
    )
    assert (_copies(payload), warnings) == (waived, [])
    assert {query for _net, query, _via, _conf in edges} == {
        "registers" if waived == [_TWO] else "pins"
    }


def test_a_black_box_pin_wins(tmp_path: Path, fixtures_dir: Path) -> None:
    design = fixtures_dir / _DIR / "real.sv"
    for n, obj in enumerate(("v3/s_reg/d", "v3/*_reg/d", "v*/s_reg/d", "v3_*_reg/d")):
        payload, warnings, edges = _built(
            tmp_path / str(n), design, f"set_false_path -to [get_pins {{{obj}}}]"
        )
        assert (_copies(payload), warnings) == ([_BOX], [])
        assert "registers" not in {query for _net, query, _via, _conf in edges}


def test_an_sv_port_is_case_sensitive(tmp_path: Path, fixtures_dir: Path) -> None:
    """``D`` names neither the port ``d`` of the SV instance s_reg nor a
    register beside it; a VHDL port matches in any case (#423)."""
    line = "set_false_path -to [get_pins u1/s_reg/D]"
    payload, warnings, edges = _built(tmp_path / "sv", fixtures_dir / _DIR / "real.sv", line)
    assert (_copies(payload), edges) == ([], [])
    assert warnings == [
        "SDC set_false_path object 'u1/s_reg/D' (c.sdc:3) matches no net; it waives nothing"
    ]
    payload, warnings, _edges = _built(tmp_path / "vhdl", fixtures_dir / _DIR / "real.vhd", line)
    assert (_copies(payload), warnings) == ([_ONE], [])


def test_upper_case_globs_as_before(tmp_path: Path, fixtures_dir: Path) -> None:
    """``*_reg/D`` names the registers a glob matches, not the port ``d``."""
    design = fixtures_dir / _DIR / "real.sv"
    line = "set_false_path -to [get_pins {u*/s_reg/D}]"
    payload, warnings, edges = _built(tmp_path, design, line)
    assert (_copies(payload), warnings) == ([_TWO], [])
    assert edges == [("two.s", "registers", "", 1.0)]


@pytest.mark.parametrize("name", ["d", "q", "clk", "ce"])
def test_a_bare_name_is_no_register_pin(tmp_path: Path, fixtures_dir: Path, name: str) -> None:
    for role in ("from", "to", "through"):
        assert register_net("pins", name, role) is None
    _payload, _warnings, edges = _built(
        tmp_path, fixtures_dir / _DIR / "inp.sv", f"set_false_path -to [get_pins {name}]"
    )
    assert "registers" not in {query for _net, query, _via, _conf in edges}


# -- what is not read, and the messages -------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "obj"),
    [
        ("to", "u/q_reg/q"),  # an output is no -to pin, as Q
        ("from", "x_reg/d"),
        ("through", "x_reg/clk"),
        ("to", "u/nosuch_reg/d"),
        ("to", "u/q_reg/sclr"),  # a synchronous clear is logic into D
        ("to", "u/q_reg/SCLR"),
        ("to", "u/q_reg/*"),  # several pins
        ("to", "u/q_reg/[dr]"),
        ("to", "u/q_reg/[!d]"),
        ("to", "U/q_reg/d"),  # an SV instance is case-sensitive
        ("to", "u/Q_reg/d"),
    ],
)
def test_matches_no_net_in_the_spelling_written(
    tmp_path: Path, fixtures_dir: Path, role: str, obj: str
) -> None:
    payload, warnings, _edges = _built(
        tmp_path, fixtures_dir / _DIR / "inp.sv", f"set_false_path -{role} [get_pins {{{obj}}}]"
    )
    assert _verdict(payload) == ([], ["d"], [])
    assert warnings == [
        f"SDC set_false_path object {obj!r} (c.sdc:3) matches no net; it waives nothing"
    ]
    assert [e["name"] for e in payload["unmatched_names"]] == [obj]


@pytest.mark.parametrize(
    ("source", "obj", "expected"),
    [
        (
            "set_case_analysis",
            "p1/sel_reg/d",
            "; 'd' is an input pin of the register, and a constant there is not carried"
            " through the flop: name its output pin 'p1/sel_reg/q' to tie the net it drives",
        ),
        (
            "set_case_analysis",
            "p1/sel_reg/qn",
            "; 'qn' is the register's inverted output, whose constant is not carried back to"
            " 'q': name 'p1/sel_reg/q' with the opposite value",
        ),
        (
            "set_case_analysis",
            "p1/sel_reg/QN",
            "; 'QN' is the register's inverted output, whose constant is not carried back to"
            " 'Q': name 'p1/sel_reg/Q' with the opposite value",
        ),
        (
            "sdc_clock",
            "p1/div_reg/Clk",
            "; 'Clk' is an input pin of the register, and a clock defined there reaches that"
            " flop alone, which the graph does not hold: name the register's output pin"
            " 'p1/div_reg/Q' for a clock the flop drives, or the net feeding 'Clk'",
        ),
        (
            "sdc_generated_clock",
            "p1/div_reg/clk",
            "; 'clk' is an input pin of the register, which the graph does not hold: name the"
            " net feeding 'clk', or the register's output pin 'p1/div_reg/q' for a clock the"
            " flop drives",
        ),
        ("set_case_analysis", "p1/sel_reg/q", ""),
        ("sdc_clock", "p1/div_reg/qn", ""),
        ("sdc_clock", "p1/div_reg/xyz", ""),
        ("sdc_clock", "p1/u/clk", ""),
    ],
)
def test_hint_keeps_the_spelling(source: str, obj: str, expected: str) -> None:
    assert register_object_hint(source, obj) == expected


def test_case_analysis_warning(tmp_path: Path, fixtures_dir: Path) -> None:
    design = fixtures_dir / _PINS / "case.sv"
    _payload, warnings, _edges = _built(
        tmp_path, design, "set_case_analysis 0 [get_pins p1/sel_reg/d]"
    )
    hint = register_object_hint("set_case_analysis", "p1/sel_reg/d")
    assert warnings == [
        "SDC set_case_analysis target 'p1/sel_reg/d' (c.sdc:5) matches no net; it ties"
        f" nothing{hint}"
    ]


# -- the pin names ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pin", "name"),
    [
        ("D", "D"),
        ("d", "D"),
        ("[dD]", "D"),
        ("[d]", "D"),
        ("c[eE]", "CE"),
        ("CLRn", "CLRN"),
        ("ena", "ENA"),
        ("", ""),
        ("x", ""),
        ("[]", ""),
        ("[dq]", ""),
        ("[a-d]", ""),
        ("?", ""),
        ("*", ""),
        ("d[0]", ""),
        ("sclr", ""),
        ("\N{LATIN SMALL LETTER LONG S}", ""),  # whose .upper() is S
    ],
)
def test_register_pin_name(pin: str, name: str) -> None:
    assert register_pin_name(pin) == name


def test_every_pin_in_either_case() -> None:
    for role, pins in REGISTER_PINS.items():
        for pin in pins:
            assert register_net("pins", f"u/q_reg/{pin.lower()}", role) == "u/q"
            assert register_net("pins", f"u/q_reg/{pin}", role) == "u/q"
            assert register_pin(f"u/q_reg/{pin.lower()}") == pin
            assert register_pin(f"u|q_reg|{pin.lower()}") == pin
    assert not REGISTER_DATA_PINS & REGISTER_RESET_PINS
