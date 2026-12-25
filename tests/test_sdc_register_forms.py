"""The synthesized register names #316 left unmatched (#328).

#316 reads ``get_cells a_q_reg[3]`` and ``get_pins a_q_reg/{C,Q,D}`` as the
flop ``a_q``. Five more forms are common in vendor constraints:

* Design Compiler's bits after ``change_names -rules verilog``
  (``a_q_reg_3_``): they name a vector only;
* a flop's enable and reset pins: ``-to q_reg/CE`` covers what ``D`` does,
  ``-to q_reg/CLR`` (``R``, ``PRE``, ``S``, ``RN``, ``CDN``, ...) only the
  crossings into the flop's reset (``CrossingEnds.reset``), the reverse of
  the data pins;
* glob stems (``a_*_reg``, ``*_reg``): every flop whose name matches;
* a register's output pin in ``-through`` (``a_q_reg/Q``): read as the
  launch, as ``-from`` its ``Q`` is;
* ``w_reg[0]`` beside an instance ``w_reg`` that is not an array: no element
  of it, so the register ``w``.

What is still not modelled is warned about exactly as before. NetworkX ==
stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import builder, clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_register_forms"

#: The crossings of forms.sv, as ``(net, launch, capture)``.
_AQ = ("a_q", "ca", "cb")  # into q, data
_R = ("r", "ca", "cb")  # into qr, through its reset
_BQ = ("b_q", "ca", "cb")  # into qr, data
_ALL = [_AQ, _BQ, _R]

#: The crossings of inst.sv.
_W = ("w", "ca", "cb")
_V = ("v", "ca", "cb")


def _built(
    root: Path, fixtures_dir: Path, sv: str, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and false-path warnings of *sv* with ``clocks.sdc``
    plus *sdc* (or the fixture *sdc_name* alone when *sdc* is empty),
    checked NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / sv, root / sv)
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "set_false_path" in w]


def _listed(payload: dict[str, Any]) -> list[tuple[str, str, str]]:
    return sorted(
        (e["signal_name"], e["driver_domain"], e["reader_domain"])
        for e in payload["cdc_suspects"]
        if not e.get("declared_safe")
    )


def _rdc(payload: dict[str, Any]) -> list[tuple[str, ...]]:
    return [tuple(e["reset_domains"]) for e in payload.get("rdc_crossings", [])]


def _bits(name: str) -> str:
    """*name* with each index of a vector of four bits: what waives it all (#692)."""
    return "{" + " ".join(name % bit for bit in range(4)) + "}"


def _said(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object '{name}' (c.sdc:{line}) matches no net; it waives nothing"


@pytest.mark.parametrize(
    ("options", "listed", "rdc"),
    [
        ("", _ALL, [("cb",)]),
        # a: Design Compiler bits name those of the vector a_q, as bus bits do.
        (f"-from [get_cells {_bits('a_q_reg_%d_')}]", [_BQ, _R], [("cb",)]),
        (f"-from [get_pins {_bits('a_q_reg_%d_/CK')}]", [_BQ, _R], [("cb",)]),
        (f"-to [get_cells {_bits('q_reg_%d_')}]", [_BQ, _R], [("cb",)]),
        # b: CE is a data side: the data crossing into qr, not its reset.
        ("-to [get_pins q_reg/CE]", [_BQ, _R], [("cb",)]),
        ("-to [get_pins qr_reg/CE]", [_AQ, _R], [("cb",)]),
        ("-to [get_pins qr_reg/EN]", [_AQ, _R], [("cb",)]),
        # b: a reset pin covers the crossing into qr's reset (CDC and RDC),
        # not its data.
        ("-to [get_pins qr_reg/CLR]", [_AQ, _BQ], []),
        ("-to [get_pins qr_reg/PRE]", [_AQ, _BQ], []),
        ("-to [get_pins qr_reg/R]", [_AQ, _BQ], []),
        ("-to [get_pins qr_reg/S]", [_AQ, _BQ], []),
        ("-to [get_pins qr_reg/RN]", [_AQ, _BQ], []),
        ("-to [get_pins qr_reg/CDN]", [_AQ, _BQ], []),
        ("-from [get_cells r_reg] -to [get_pins qr_reg/CLR]", [_AQ, _BQ], []),
        ("-from [get_clocks a] -to [get_pins qr_reg/CLR]", [_AQ, _BQ], []),
        # Boundary: CLR does not cover a data crossing; D not a reset one.
        ("-to [get_pins {q_reg[0]/CLR}]", _ALL, [("cb",)]),
        ("-from [get_cells b_q_reg] -to [get_pins qr_reg/CLR]", _ALL, [("cb",)]),
        ("-to [get_pins qr_reg/D]", [_AQ, _R], [("cb",)]),
        # c: a glob stem names every flop it matches.
        ("-from [get_cells a_*_reg]", [_BQ, _R], [("cb",)]),
        ("-from [get_cells *_reg]", [], []),
        ("-from [get_cells ?_q_reg]", [_R], [("cb",)]),
        ("-from [get_cells {[ab]_q_reg}]", [_R], [("cb",)]),
        ("-to [get_pins q*_reg/D]", [_R], [("cb",)]),
        (f"-from [get_cells {_bits('a_*_reg_%d_')}]", [_BQ, _R], [("cb",)]),
        # d: a register's output in -through is the launch.
        (
            "-from [get_clocks a] -through [get_pins a_q_reg/Q] -to [get_clocks b]",
            [_BQ, _R],
            [("cb",)],
        ),
        ("-through [get_pins a_q_reg/Q]", [_BQ, _R], [("cb",)]),
        ("-through [get_pins r_reg/QN]", [_AQ, _BQ], []),
        ("-through [get_pins a_q_reg/Q] -to [get_cells qr_reg]", _ALL, [("cb",)]),
        ("-through [get_pins b_q_reg/Q] -to [get_cells qr_reg]", [_AQ, _R], [("cb",)]),
        ("-through [list [get_pins a_q_reg/Q] [get_nets b_q]]", [_R], [("cb",)]),
        # A flop that launches no crossing: named, but nothing to waive.
        ("-through [get_pins q_reg/Q]", _ALL, [("cb",)]),
    ],
    ids=[
        "none",
        "dc-cell",
        "dc-pin",
        "dc-to",
        "ce-q",
        "ce-qr",
        "en",
        "clr",
        "pre",
        "r",
        "s",
        "rn",
        "cdn",
        "from-cell-to-clr",
        "from-clock-to-clr",
        "clr-no-data",
        "clr-wrong-launch",
        "d-no-reset",
        "glob",
        "glob-all",
        "glob-one-char",
        "glob-class",
        "glob-pin",
        "glob-dc",
        "through-clocks",
        "through-alone",
        "through-qn",
        "through-to-mismatch",
        "through-to",
        "through-with-a-net",
        "through-no-crossing",
    ],
)
def test_register_forms(
    tmp_path: Path,
    fixtures_dir: Path,
    options: str,
    listed: list[tuple[str, str, str]],
    rdc: list[tuple[str, ...]],
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "forms.sv", sdc)
    assert _listed(payload) == sorted(listed)
    assert _rdc(payload) == rdc
    assert warnings == []
    assert "unmatched_names" not in payload


@pytest.mark.parametrize(
    ("options", "name"),
    [
        # A DC bit names a vector only: b_q is one bit.
        ("-from [get_cells b_q_reg_0_]", "b_q_reg_0_"),
        # A glob stem that matches no flop (no signal; signals, no flop).
        ("-from [get_cells zz_*_reg]", "zz_*_reg"),
        ("-from [get_cells d*_reg]", "d*_reg"),
        # Still not register names.
        ("-from [get_cells a_q_reg*x]", "a_q_reg*x"),
        ("-from [get_cells a_q_reg_3]", "a_q_reg_3"),
        # A path passes a register's output, not its cell or its input.
        ("-through [get_cells a_q_reg]", "a_q_reg"),
        ("-through [get_pins a_q_reg/D]", "a_q_reg/D"),
        ("-through [get_pins a_q_reg/CK]", "a_q_reg/CK"),
        # A reset or enable pin is not a launch.
        ("-from [get_pins r_reg/CLR]", "r_reg/CLR"),
        ("-from [get_pins a_q_reg/CE]", "a_q_reg/CE"),
        # A pin no library names.
        ("-to [get_pins qr_reg/XYZ]", "qr_reg/XYZ"),
    ],
    ids=[
        "dc-scalar",
        "glob-no-signal",
        "glob-no-flop",
        "glob-after-reg",
        "dc-unclosed",
        "through-cell",
        "through-d",
        "through-ck",
        "from-clr",
        "from-ce",
        "unknown-pin",
    ],
)
def test_unmatched_forms_still_warn(
    tmp_path: Path, fixtures_dir: Path, options: str, name: str
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "forms.sv", f"set_false_path {options}\n")
    assert _listed(payload) == sorted(_ALL)
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": name, "file": "c.sdc", "line": 3}
    ]
    assert warnings == [_said(name)]


def test_forms_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    """forms.sdc (a parity fixture): a_q and r waived (r in RDC too); the
    scalar DC bit and the glob of no flop are said."""
    payload, warnings = _built(tmp_path, fixtures_dir, "forms.sv", "", "forms.sdc")
    assert _listed(payload) == [_BQ]
    assert _rdc(payload) == []
    assert [r["name"] for r in payload["unmatched_names"]] == ["b_q_reg_0_", "zz_*_reg"]
    assert warnings == [_said("b_q_reg_0_", 5), _said("zz_*_reg", 6)]


def test_through_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    """through.sdc (a parity fixture): a_q by -through, b_q by CE; r's
    reset stays."""
    payload, warnings = _built(tmp_path, fixtures_dir, "forms.sv", "", "through.sdc")
    assert _listed(payload) == [_R]
    assert _rdc(payload) == [("cb",)]
    assert warnings == []


@pytest.mark.parametrize(
    ("obj", "listed", "said"),
    [
        ("", [_V, _W], []),
        # w_reg is no array: w_reg[0] is of the register w.
        (_bits("w_reg[%d]"), [_V], []),
        ("{w_reg[*]}", [_V], []),
        # The instance itself wins, as before (#316); it holds no flop, so
        # it is said (#329).
        ("w_reg", [_V, _W], ["w_reg"]),
        # v_reg[1:0] is an array: its elements are cells, not the flop v.
        # Since #343 pass 2 binds an element to the array's INSTANCE, which
        # holds no flop, so it is said as such (#329).
        ("{v_reg[0]}", [_V, _W], ["v_reg[0]"]),
        ("{v_reg[1]}", [_V, _W], ["v_reg[1]"]),
        # Out of its range: the register v, which has no such bit (#692).
        ("{v_reg[2]}", [_V, _W], ["v_reg[2]"]),
        # A glob matches the register and the instance alike.
        ("{w*_reg}", [_V], []),
    ],
    ids=[
        "none",
        "non-array",
        "non-array-every-bit",
        "instance",
        "array-0",
        "array-1",
        "out-of-range",
        "glob",
    ],
)
def test_bit_select_beside_an_instance(
    tmp_path: Path,
    fixtures_dir: Path,
    obj: str,
    listed: list[tuple[str, str, str]],
    said: list[str],
) -> None:
    sdc = f"set_false_path -from [get_cells {obj}]\n" if obj else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "inst.sv", sdc)
    assert _listed(payload) == sorted(listed)
    no_flop = "names an instance with no flop; it waives nothing"
    assert warnings == [
        _said(n).replace("matches no net; it waives nothing", no_flop)
        if n == obj.strip("{}") and n != "v_reg[2]"
        else _said(n)
        for n in said
    ]


def test_bit_select_pin_beside_an_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(
        tmp_path,
        fixtures_dir,
        "inst.sv",
        f"set_false_path -from [get_pins {_bits('w_reg[%d]/Q')}]\n",
    )
    assert _listed(payload) == [_V]
    assert warnings == []


def test_too_many_indices_beside_an_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    """They name no element, and it is not known which bits of the register v (#692)."""
    sdc = "set_false_path -from [get_cells {v_reg[0][0]}]\n"
    payload, _warned = _built(tmp_path, fixtures_dir, "inst.sv", sdc)
    assert _listed(payload) == [_V, _W]
    assert [r["source"] for r in payload["unmatched_names"]] == ["sdc_undecided_false_path"]


def test_inst_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "inst.sv", "", "inst.sdc")
    assert _listed(payload) == [_V]
    # The element is bound to the array's INSTANCE (#343), which holds no flop.
    assert warnings == [
        _said("v_reg[1]", 4).replace(
            "matches no net; it waives nothing", "names an instance with no flop; it waives nothing"
        )
    ]


def test_instance_array_attr(tmp_path: Path, fixtures_dir: Path) -> None:
    """Pass 1 records an instance array's dimensions (``array``); a lone
    instance has none."""
    _built(tmp_path, fixtures_dir, "inst.sv", "")
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    arrays = {
        d["name"]: d["attrs"].get("array")
        for _n, d in graph.nodes(data=True)
        if d["kind"] is NodeKind.INSTANCE
    }
    assert arrays == {"w_reg": None, "v_reg": "[1:0]"}


def test_register_form_edges(tmp_path: Path, fixtures_dir: Path) -> None:
    """A glob stem's register edges go to every signal it matches (the
    analyses keep the flops); a DC bit's to vectors only."""
    _built(
        tmp_path,
        fixtures_dir,
        "forms.sv",
        "set_false_path -from [get_cells *_q_reg]\n"
        "set_false_path -from [get_cells a_q_reg_1_]\n"
        "set_false_path -through [get_pins r_reg/Q]\n",
    )
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    edges = sorted(
        (str(d["attrs"]["role"]), str(d["attrs"]["pattern"]), graph.nodes[v]["name"])
        for u, v, d in graph.edges(data=True)
        if d["kind"] is EdgeKind.CONSTRAINS and d["attrs"].get("query") == clocks.REGISTER_QUERY
    )
    assert edges == [
        ("from", "*_q_reg", "a_q"),
        ("from", "*_q_reg", "b_q"),
        ("from", "a_q_reg_1_", "a_q"),
        ("through", "r_reg/Q", "r"),
    ]


@pytest.mark.parametrize(
    ("query", "pattern", "role", "net"),
    [
        ("cells", "a_q_reg_3_", "from", "a_q"),
        ("cells", "u0/mem_reg_1__2_", "to", "u0/mem"),
        # The two bit forms never read one name the same way.
        ("cells", "x_reg_3__reg", "from", "x_reg_3_"),
        ("cells", "x_reg_reg_3_", "from", "x_reg"),
        ("cells", "a_q_reg_3", "from", None),
        ("cells", "a_q_reg_", "from", None),
        ("cells", "a_q_reg_3_[0]", "from", None),
        # Glob stems stay globs.
        ("cells", "a_*_reg", "from", "a_*"),
        ("cells", "*_reg", "to", "*"),
        ("cells", "u*/?_q_reg[1]", "to", "u*/?_q"),
        ("cells", "[ab]_q_reg", "from", "[ab]_q"),
        ("cells", "a_q_reg*", "from", None),
        # Enable and reset pins: -to only.
        ("pins", "q_reg/CE", "to", "q"),
        ("pins", "q_reg[0]/CLR", "to", "q"),
        ("pins", "q_reg/PRE", "to", "q"),
        ("pins", "q_reg/SDN", "to", "q"),
        ("pins", "q_reg/CLR", "from", None),
        # -through: the output pin only.
        ("pins", "a_q_reg/Q", "through", "a_q"),
        ("pins", "a_q_reg/QN", "through", "a_q"),
        ("pins", "a_q_reg/D", "through", None),
        ("cells", "a_q_reg", "through", None),
    ],
)
def test_register_net_forms(query: str, pattern: str, role: str, net: str | None) -> None:
    assert clocks.register_net(query, pattern, role) == net


@pytest.mark.parametrize(
    ("pattern", "pin"),
    [("a_q_reg", ""), ("u0/a_q_reg", ""), ("a_q_reg/CLR", "CLR"), ("u0/a_q_reg[1]/D", "D")],
)
def test_register_pin(pattern: str, pin: str) -> None:
    assert clocks.register_pin(pattern) == pin


@pytest.mark.parametrize(
    ("dims", "selects", "named"),
    [
        (None, "[0]", False),
        ("[3:0]", "", False),
        ("[3:0]", "[0]", True),
        ("[3:0]", "[3]", True),
        ("[3:0]", "[4]", False),
        ("[0:3]", "[2]", True),
        ("[2:5]", "[1]", False),
        ("[4]", "[3]", True),
        ("[4]", "[4]", False),
        ("[3:0]", "[*]", True),
        ("[1:0][3:0]", "[1][2]", True),
        ("[1:0][3:0]", "[1]", False),
        ("[3:0]", "[0][0]", False),
        ("[N-1:0]", "[7]", True),
        ("[3:0]", "[1:0]", False),
    ],
)
def test_indexes_array(dims: str | None, selects: str, named: bool) -> None:
    assert builder._indexes_array(dims, selects) is named


@pytest.mark.parametrize(
    ("type_text", "vector"),
    [
        ("logic [3:0]", True),
        ("output logic [3:0]", True),
        ("logic", False),
        ("input logic", False),
        ("int", True),
        ("integer", True),
        ("std_logic_vector(3 downto 0)", True),
        ("std_logic", False),
        ("natural range 0 to 7", True),
        (None, False),
    ],
)
def test_is_vector(type_text: str | None, vector: bool) -> None:
    assert builder._is_vector({"type_text": type_text}) is vector
