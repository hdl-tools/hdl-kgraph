"""A ``-to`` input / ``-from`` output pin of a hierarchical instance with logic
between it and the flop behind it (#429).

``-to [get_pins u/d]`` was read as the crossings on ``u/d``'s own net (#391),
so with ``d -> assign t = ~d -> q_reg`` in ``u`` it waived nothing, silently,
though ``-through [get_pins u/d]`` waived the crossing on ``t``; so did
``-from [get_pins u/q]`` with an inverter between ``u/q`` and the capturing
flop. Now such a pin follows the path past it as ``-through`` does, alone and
with other options, keeping its role: a ``-to`` pin covers only a flop in its
instance, a ``-from`` pin only one launched there. It is judged by the pin,
not by every net bound to it, as ``-through`` is since #515.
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
from hdl_kgraph.graph.clocks import (
    MATCH,
    NO_MATCH,
    UNDECIDED,
    CrossingEnds,
    PinPath,
    _pin_state,
    cdc_suspects,
)
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_hier_pins"
_UNDECIDED = "sdc_undecided_false_path"


def _built(
    root: Path, fixtures_dir: Path, design: str, *lines: str
) -> tuple[list[str], list[str], dict[str, Any], list[str]]:
    """``(waived, listed, payload, SDC warnings)`` of *design* with a false
    path per line, checked NetworkX == stored == SQL. Each crossing is its
    signal, with ``@`` the instance of its capturing (else launching) flop."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    sdc = (fixtures_dir / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(sdc + "".join(f"set_false_path {line}\n" for line in lines))
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    ends: dict[bool, list[str]] = {True: [], False: []}
    for s in cdc_suspects(graph):
        inst = s.reader_instance or s.driver_instance
        ends[s.declared_safe].append(s.signal_name + (f"@{inst}" if inst else ""))
    warnings = [w for w in report.warnings if "c.sdc" in w]
    return sorted(ends[True]), sorted(ends[False]), payload, warnings


def _said(payload: dict[str, Any]) -> list[tuple[str, str]]:
    return [(r["source"], r["name"]) for r in payload.get("unmatched_names", [])]


# -- the issue's table ----------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "line", "net"),
    [
        # Unchanged: the crossing is on the pin's own net, or -through.
        ("input.sv", "-to [get_pins u/d]", "d"),
        ("input.sv", "-from [get_clocks a] -to [get_pins u/d]", "d"),
        ("buf.sv", "-through [get_pins u/d]", "t"),
        ("comb.sv", "-through [get_pins u/d]", "t"),
        ("outcomb.sv", "-through [get_pins u/q]", "t"),
        # The bold rows.
        ("buf.sv", "-to [get_pins u/d]", "t"),
        ("buf.sv", "-from [get_clocks a] -to [get_pins u/d]", "t"),
        ("comb.sv", "-to [get_pins u/d]", "t"),
        ("comb.sv", "-from [get_clocks a] -to [get_pins u/d]", "t"),
        ("outcomb.sv", "-from [get_pins u/q]", "t"),
        ("outcomb.sv", "-from [get_pins u/q] -to [get_clocks b]", "t"),
        # A VHDL port, of mode "in".
        ("comb.vhd", "-to [get_pins u/d]", "t"),
        ("comb.vhd", "-from [get_clocks a] -to [get_pins u/d]", "t"),
    ],
)
def test_pin_with_logic_before_the_flop(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str, net: str
) -> None:
    waived, listed, payload, warnings = _built(tmp_path, fixtures_dir, design, line)
    assert (waived, listed) == ([net], [])
    assert _said(payload) == []
    assert warnings == []


@pytest.mark.parametrize("pin", ["u/m/d", "u/d"])
@pytest.mark.parametrize("clock", ["", "-from [get_clocks a] "])
def test_two_levels(tmp_path: Path, fixtures_dir: Path, pin: str, clock: str) -> None:
    """The logic and the flop in ``m``, a level down; the other copy, ``v``,
    stays listed."""
    waived, listed, payload, _w = _built(
        tmp_path, fixtures_dir, "levels.sv", f"{clock}-to [get_pins {pin}]"
    )
    assert waived == ["t@top.u.m"]
    assert listed == ["t@top.v.m"]
    assert _said(payload) == []


@pytest.mark.parametrize("clock", ["", "-from [get_clocks a] "])
@pytest.mark.parametrize(
    ("pin", "waived"),
    [
        ("{u[1]/d}", "t@top.u[1]"),
        ("{g[0].w/d}", "t@top.g[0].w"),
        ("g1.w/d", "t@top.g1.w"),
    ],
)
def test_elements_keep_to_their_copy(
    tmp_path: Path, fixtures_dir: Path, pin: str, waived: str, clock: str
) -> None:
    """An element of an array, an iteration of a loop and a generate scope
    name their one copy; every other is still listed."""
    got, listed, payload, _w = _built(
        tmp_path, fixtures_dir, "elements.sv", f"{clock}-to [get_pins {pin}]"
    )
    assert got == [waived]
    assert listed and waived not in listed
    assert _said(payload) == []


@pytest.mark.parametrize("clock", ["", "-from [get_clocks a] "])
def test_bit_selects_past_the_pin(tmp_path: Path, fixtures_dir: Path, clock: str) -> None:
    """``.d(d[i])`` inside the instance is a step of the path like an assign
    (#224); the other copy's stays listed."""
    waived, listed, payload, _w = _built(
        tmp_path, fixtures_dir, "selects.sv", f"{clock}-to [get_pins u/d]"
    )
    assert waived == ["d@top.u.g[*].s"]
    assert listed == ["d@top.v.g[*].s"]
    assert _said(payload) == []


@pytest.mark.parametrize(
    "line", ["-from [get_pins u/q]", "-from [get_pins u/q] -to [get_clocks b]"]
)
def test_bit_select_past_an_output_pin(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    waived, listed, payload, _w = _built(tmp_path, fixtures_dir, "selects_out.sv", line)
    assert (len(waived), listed) == (1, [])
    assert _said(payload) == []


@pytest.mark.parametrize(("pins", "waives"), [("u/d", False), ("u/e", False), ("{u/d u/e}", True)])
def test_bit_selects_of_two_ports_on_one_net(
    tmp_path: Path, fixtures_dir: Path, pins: str, waives: bool
) -> None:
    """One of the paths goes by each port: naming one of them is undecided."""
    waived, listed, payload, _w = _built(
        tmp_path, fixtures_dir, "selects_twin.sv", f"-to [get_pins {pins}]"
    )
    assert (waived, listed) == ((["d"], []) if waives else ([], ["d"]))
    assert _said(payload) == ([] if waives else [(_UNDECIDED, pins)])


# -- never more than the pin ------------------------------------------------------


@pytest.mark.parametrize("clock", ["", "-from [get_clocks a] "])
def test_only_past_the_pin(tmp_path: Path, fixtures_dir: Path, clock: str) -> None:
    """x also feeds another copy (v), an inverter in the parent (w) and a
    feed-through (n): only the crossing captured in u, past u/d, is waived,
    by ``-through`` too, which waived all four until #515."""
    others = ["n", "t@top.v", "w"]
    waived, listed, payload, _w = _built(
        tmp_path / "to", fixtures_dir, "shares.sv", f"{clock}-to [get_pins u/d]"
    )
    assert waived == ["t@top.u"]
    assert listed == others
    assert _said(payload) == []
    waived, listed, payload, _w = _built(
        tmp_path / "through", fixtures_dir, "shares.sv", "-through [get_pins u/d]"
    )
    assert (waived, listed) == (["t@top.u"], others)
    assert _said(payload) == []


@pytest.mark.parametrize("clocks", [("", ""), ("-from [get_clocks a] ", " -to [get_clocks b]")])
def test_feed_through(tmp_path: Path, fixtures_dir: Path, clocks: tuple[str, str]) -> None:
    """The path x -> f/d -> f/q -> n is neither captured nor launched in f:
    ``-to`` its input pin and ``-from`` its output pin do not cover it (the
    narrower reading), ``-through`` either pin does."""
    before, after = clocks
    for i, line in enumerate([f"{before}-to [get_pins f/d]", f"-from [get_pins f/q]{after}"]):
        waived, listed, _p, _w = _built(tmp_path / str(i), fixtures_dir, "shares.sv", line)
        assert waived == []
        assert "n" in listed
    waived, _l, _p, _w = _built(
        tmp_path / "through", fixtures_dir, "shares.sv", "-through [get_pins f/q]"
    )
    assert waived == ["n"]


@pytest.mark.parametrize(
    "line",
    [
        "-to [get_pins u/d]",
        "-from [get_clocks a] -to [get_pins u/d]",
        "-from [get_pins u/q]",
        "-from [get_pins u/q] -to [get_clocks b]",
    ],
)
def test_flop_behind_the_pin(tmp_path: Path, fixtures_dir: Path, line: str) -> None:
    """The path past u/d ends at the first flop, a_q_reg: the crossing it
    launches inside u is not covered, nor is it by ``-from`` u/q, past the
    flop that captures it."""
    waived, listed, payload, warnings = _built(tmp_path, fixtures_dir, "behind.sv", line)
    assert (waived, listed) == ([], ["t2"])
    assert _said(payload) == []
    assert warnings == []


@pytest.mark.parametrize(
    ("line", "note"),
    [
        ("-to [get_pins u/q]", "u/q"),
        ("-from [get_clocks a] -to [get_pins u/q]", "u/q"),
        ("-from [get_pins u/d]", "u/d"),
        ("-from [get_pins u/d] -to [get_clocks b]", "u/d"),
    ],
)
def test_wrong_direction_still_waives_nothing(
    tmp_path: Path, fixtures_dir: Path, line: str, note: str
) -> None:
    """#391's rule: an output pin in ``-to``, or an input pin in ``-from``,
    waives nothing and is noted, past logic too."""
    waived, listed, payload, _w = _built(tmp_path, fixtures_dir, "comb.sv", line)
    assert (waived, listed) == ([], ["t"])
    assert _said(payload) == [("sdc_pin_direction", note)]


# -- several paths --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("design", "objects", "waives", "through"),
    [
        # As -through: every path from the register has to pass a named pin.
        ("converge_one.sv", "u/d", None, None),
        ("converge_one.sv", "{u/d u/e}", True, True),
        # Two registers launch the crossing: the one on the other pin is still
        # timed (#517; until then x's, the nearest, stood for both).
        ("converge_two.sv", "u/d", False, False),
        ("converge_two.sv", "u/e", False, False),
        ("converge_two.sv", "{u/d u/e}", True, True),
        # One net on both pins, or x on both ways in: only some of the paths
        # pass the pin u/d (-through read it as its net x until #515).
        ("converge_same.sv", "u/d", None, None),
        ("converge_same.sv", "{u/d u/e}", True, True),
        ("converge_back.sv", "u/d", None, None),
        ("converge_back.sv", "u/e", None, None),
        ("converge_back.sv", "{u/d u/e}", True, True),
        # A module shared by u and an instance beside it: analysed apart since
        # #516 as far as the pin's net is merged (undecided before).
        ("shared.sv", "u/d", True, True),
        ("shared_inner.sv", "u/d", True, True),
        ("shared_inner.sv", "u/s/d", True, True),
    ],
)
def test_every_path_must_pass(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    objects: str,
    waives: bool | None,
    through: bool | None,
) -> None:
    """*None*: undecided, so listed and said."""
    for role, joint, want in (
        ("to", "", waives),
        ("to", "-from [get_clocks a] ", waives),
        ("through", "", through),
    ):
        waived, listed, payload, _w = _built(
            tmp_path / f"{role}{len(joint)}",
            fixtures_dir,
            design,
            f"{joint}-{role} [get_pins {objects}]",
        )
        assert bool(waived) is bool(want)
        assert bool(listed) is not bool(want)
        assert [s for s, _n in _said(payload)] == ([_UNDECIDED] if want is None else [])


def test_launch_beside_the_instance(tmp_path: Path, fixtures_dir: Path) -> None:
    """``src`` launches u/q's net and z: analysed apart for ``-from [get_pins
    u/q]`` (#516), it waives t0 and leaves t1 listed (both, and said, before)."""
    waived, listed, payload, _w = _built(
        tmp_path, fixtures_dir, "shared_out.sv", "-from [get_pins u/q]"
    )
    assert (waived, listed) == (["t0@wrap.s"], ["t1@top.o"])
    assert _said(payload) == []


# -- the other options, and halves -------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "waives"),
    [
        ("-from [get_cells x_reg] -to [get_pins u/d]", True),
        ("-through [get_nets x] -to [get_pins u/d]", True),
        ("-through [get_nets u/t] -to [get_pins u/d]", True),
        ("-from [get_clocks b] -to [get_pins u/d]", False),
        ("-from [get_cells u/q_reg] -to [get_pins u/d]", False),
        ("-through [get_nets u/q] -to [get_pins u/d]", False),
        ("-through [get_nets d0] -to [get_pins u/d]", False),
        # A net, not a pin, keeps the net readings.
        ("-to [get_nets u/d]", False),
    ],
)
def test_other_options_judged_on_their_own(
    tmp_path: Path, fixtures_dir: Path, line: str, waives: bool
) -> None:
    waived, listed, _p, _w = _built(tmp_path, fixtures_dir, "comb.sv", line)
    assert (waived, listed) == ((["t"], []) if waives else ([], ["t"]))


@pytest.mark.parametrize(
    ("lines", "waives", "half"),
    [
        (["-setup -to [get_pins u/d]"], False, True),
        (["-setup -to [get_pins u/d]", "-hold -to [get_pins u/d]"], True, False),
        (["-rise_to [get_pins u/d]"], False, True),
        (["-rise_to [get_pins u/d]", "-fall_to [get_pins u/d]"], True, False),
        (["-setup -through [get_pins u/d]", "-hold -to [get_pins u/d]"], True, False),
        (["-setup -from [get_clocks a] -to [get_pins u/d]"], False, True),
    ],
)
def test_halves(
    tmp_path: Path, fixtures_dir: Path, lines: list[str], waives: bool, half: bool
) -> None:
    """One check or edge of the pin waives nothing alone, both do."""
    waived, listed, payload, _w = _built(tmp_path, fixtures_dir, "comb.sv", *lines)
    assert (waived, listed) == ((["t"], []) if waives else ([], ["t"]))
    assert [s for s, _n in _said(payload)] == (["sdc_half_false_path"] if half else [])


# -- resets -------------------------------------------------------------------------------


@pytest.mark.parametrize("clock", ["", "-from [get_clocks a] "])
def test_reset_past_a_pin_is_unchanged(tmp_path: Path, fixtures_dir: Path, clock: str) -> None:
    """A crossing into a reset past the pin stays listed, in both views, and is
    said since #522."""
    _w, before, plain, _x = _built(tmp_path / "none", fixtures_dir, "combreset.sv")
    waived, listed, payload, _y = _built(
        tmp_path / "to", fixtures_dir, "combreset.sv", f"{clock}-to [get_pins u/r]"
    )
    assert waived == []
    assert listed == before == ["rn"]
    assert payload.get("rdc_crossings") == plain.get("rdc_crossings")
    assert _said(payload) == [("sdc_pin_feed_through", "u/r")]


# -- _pin_state ------------------------------------------------------------------------------


def _f(*items: Any) -> frozenset[Any]:
    return frozenset(items)


_PIN = PinPath("x", _f("inv", "ff"), _f("shared"), _f(("u.q", "q")), True, "u.d")


def _ends(**kw: Any) -> CrossingEnds:
    """x -> inv -> t, captured by ff."""
    base: dict[str, Any] = {
        "through_nets": _f("x"),
        "through_known": True,
        "launcher": "src",
        "capturers": _f("ff"),
        "through_hops": _f(("x", "inv", "t")),
        "through_reads": _f(("inv", "x", "u.d")),
    }
    return CrossingEnds("t", "a", "b", _f("x"), _f("q"), **{**base, **kw})


@pytest.mark.parametrize(
    ("pin", "ends", "want"),
    [
        (_PIN, _ends(), MATCH),
        (_PIN, _ends(reset=True), NO_MATCH),
        (_PIN, _ends(capturers=_f("other")), NO_MATCH),
        # The walk was cut, or found no path from the launching register.
        (_PIN, _ends(through_cut=True, through_known=False, through_hops=_f()), UNDECIDED),
        (_PIN, _ends(through_known=False), UNDECIDED),
        # A step only maybe inside; the flop only maybe inside.
        (_PIN, _ends(through_hops=_f(("x", "shared", "t"))), UNDECIDED),
        (_PIN, _ends(capturers=_f("shared")), MATCH),
        (_PIN._replace(others=_f(("u.o", "t"))), _ends(capturers=_f("shared")), UNDECIDED),
        # An array analysed once: the path may go from element to element.
        (_PIN._replace(single=False), _ends(), MATCH),
        (_PIN._replace(single=False, others=_f(("u.o", "t"))), _ends(), UNDECIDED),
        # Another port on the pin's net: only a read of the pin itself.
        (_PIN._replace(others=_f(("u.e", "x"))), _ends(), MATCH),
        (
            _PIN._replace(others=_f(("u.e", "x"))),
            _ends(through_reads=_f(("inv", "x", "u.d"), ("inv", "x", "u.e"))),
            UNDECIDED,
        ),
        # The pin's net is driven from inside the instance, too.
        (_PIN, _ends(launcher="ff", through_reads=_f(("inv", "x", "u.w"))), UNDECIDED),
    ],
)
def test_pin_state(pin: PinPath, ends: CrossingEnds, want: int) -> None:
    assert _pin_state("to", [pin], ends) == want


def test_pin_state_nested_pins() -> None:
    """``-to {u/d u/m/d}``, u/d and u/e on one net and m reading it: a read of
    m's port does not say which of u's two ports the path came in by, and m
    does not hold the capturing flop."""
    outer = _PIN._replace(others=_f(("u.e", "x")))
    inner = PinPath("x", _f("inv"), _f(), _f(("m.q", "t")), True, "m.d")
    ends = _ends(through_reads=_f(("inv", "x", "m.d")))
    assert _pin_state("to", [outer, inner], ends) == UNDECIDED
    assert _pin_state("to", [inner], ends) == NO_MATCH


def test_pin_state_from() -> None:
    """The mirror: src (in u) launches x, the output pin's net; inv (outside)
    reads it. Undecided when something outside drives x too, or src is only
    maybe in u."""
    pin = PinPath("x", _f("src"), _f(), _f(("u.d", "d")), True, "u.q")
    assert _pin_state("from", [pin], _ends()) == MATCH
    assert _pin_state("from", [pin], _ends(launcher="other")) == NO_MATCH
    fed = _ends(through_nets=_f("x", "y"), through_hops=_f(("x", "inv", "t"), ("y", "inv", "x")))
    assert _pin_state("from", [pin], fed) == UNDECIDED
    maybe = pin._replace(under=_f(), maybe=_f("src"))
    assert _pin_state("from", [maybe], _ends()) == UNDECIDED
