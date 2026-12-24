"""A pin of a hierarchical instance names the paths that pass it (#515).

``-through [get_pins u/d]`` was read as the net on the pin, so it also waived
the crossing into another copy ``v`` on that net and the one through logic in
the parent, with no word; ``-to`` / ``-from`` such a pin did the same for the
crossings on the pin's own net. Now only a crossing whose path goes on into
``u`` (an input pin) or comes out of it (an output pin) is waived; one some of
whose paths pass the pin stays listed and is said. ``get_nets`` keeps the net
reading. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.clocks import (
    MATCH,
    NO_MATCH,
    UNDECIDED,
    CrossingEnds,
    PinPath,
    _through_pins_state,
    cdc_suspects,
)
from hdl_kgraph.pipeline import (
    CDC_READING,
    CDC_READING_META,
    CDC_READINGS,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_pin_through"
_UNDECIDED = "sdc_undecided_false_path"
_DIRECTION = "sdc_pin_direction"


def _write(root: Path, fixtures_dir: Path, design: str, *lines: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    sdc = (fixtures_dir / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(sdc + "".join(f"set_false_path {line}\n" for line in lines))


def _built(
    root: Path, fixtures_dir: Path, design: str, *lines: str
) -> tuple[list[str], list[str], dict[str, Any]]:
    """``(waived, listed, payload)`` of *design* with a false path per line,
    checked NetworkX == stored == SQL. A crossing is the net its flop drives,
    with ``@`` the flop's instance."""
    _write(root, fixtures_dir, design, *lines)
    run_build(root)
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    ends: dict[bool, list[str]] = {True: [], False: []}
    for s in cdc_suspects(graph):
        driven = min(
            str(graph.nodes[dst]["name"])
            for _p, dst, attrs in graph.out_edges(s.reader_id, data=True)
            if attrs["kind"] is EdgeKind.DRIVES
        )
        unit = s.reader_id.rsplit(":", 1)[-1].split(".")[0]
        where = s.reader_instance or ("" if unit == "top" else unit)
        ends[s.declared_safe].append(driven + (f"@{where}" if where else ""))
    return sorted(ends[True]), sorted(ends[False]), payload


def _said(payload: dict[str, Any]) -> list[tuple[str, str]]:
    return [(r["source"], r["name"]) for r in payload.get("unmatched_names", [])]


# -- the issue's table ----------------------------------------------------------

_U, _V, _P = "q@top.u", "q@top.v", "q3"


@pytest.mark.parametrize(
    ("design", "line", "waived", "said"),
    [
        # The bold rows: only the crossing into u passes u/d.
        ("base.sv", "-through [get_pins u/d]", [_U], []),
        (
            "base.sv",
            "-from [get_clocks a] -through [get_pins u/d] -to [get_clocks b]",
            [_U],
            [],
        ),
        ("direct.sv", "-to [get_pins u/d]", [_U], []),
        ("direct.sv", "-through [get_pins u/d]", [_U], []),
        ("direct.sv", "-from [get_clocks a] -to [get_pins u/d]", [_U], []),
        # The wrong direction: the same point on the path, still noted (#391).
        ("direct.sv", "-from [get_pins u/d]", [_U], [(_DIRECTION, "u/d")]),
        ("direct.sv", "-from [get_pins u/d] -to [get_clocks b]", [_U], [(_DIRECTION, "u/d")]),
        # Same as before.
        ("base.sv", "-to [get_pins u/d]", [_U], []),
        ("base.sv", "-through [get_cells u]", [_U], []),
        ("base.sv", "-to [get_cells u]", [_U], []),
        # A net, by either name, is every load of it.
        ("direct.sv", "-through [get_nets a_q]", [_U, _V, _P], []),
        ("direct.sv", "-through [get_nets u/d]", [_U, _V, _P], []),
        ("direct.sv", "-to [get_nets u/d]", [_U, _V, _P], []),
    ],
)
def test_input_pin(
    tmp_path: Path,
    fixtures_dir: Path,
    design: str,
    line: str,
    waived: list[str],
    said: list[tuple[str, str]],
) -> None:
    got, listed, payload = _built(tmp_path, fixtures_dir, design, line)
    if waived == [_U, _V, _P]:  # one row for the copies, unless a path names one
        assert (len(got), listed) == (3 if "u/d" in line else 2, [])
    else:
        assert got == waived
        assert listed == sorted({_V, _P} - set(waived))
    assert _said(payload) == said


@pytest.mark.parametrize("net", ["a_q", "u/d"])
def test_a_net_past_logic_is_every_load(tmp_path: Path, fixtures_dir: Path, net: str) -> None:
    waived, listed, payload = _built(
        tmp_path, fixtures_dir, "base.sv", f"-through [get_nets {net}]"
    )
    assert waived and not listed
    assert _said(payload) == []


@pytest.mark.parametrize(
    ("line", "said"),
    [
        ("-through [get_pins u/q]", []),
        ("-from [get_pins u/q]", []),
        ("-from [get_pins u/q] -to [get_clocks b]", []),
        ("-from [get_clocks a] -through [get_pins u/q]", []),
        ("-to [get_pins u/q]", [(_DIRECTION, "u/q")]),
    ],
)
def test_output_pin(
    tmp_path: Path, fixtures_dir: Path, line: str, said: list[tuple[str, str]]
) -> None:
    """The capture inside src does not leave through u/q."""
    waived, listed, payload = _built(tmp_path, fixtures_dir, "output.sv", line)
    assert (waived, listed) == (["y"], ["r@src"])
    assert _said(payload) == said


@pytest.mark.parametrize("pin", ["u/d", "u/q"])
def test_straight_through(tmp_path: Path, fixtures_dir: Path, pin: str) -> None:
    """A path through u passes both its pins; z's stays outside."""
    waived, listed, payload = _built(
        tmp_path, fixtures_dir, "wire.sv", f"-through [get_pins {pin}]"
    )
    assert (waived, listed) == (["y"], ["z"])
    assert _said(payload) == []


@pytest.mark.parametrize("role", ["through", "to"])
@pytest.mark.parametrize(
    ("pins", "waived"),
    [
        ("u/d", ["r1@leaf"]),
        ("u/e", ["r2@leaf"]),
        ("{u/d u/e}", ["r1@leaf", "r2@leaf", "r3@leaf"]),
    ],
)
def test_two_pins_on_one_net(
    tmp_path: Path, fixtures_dir: Path, pins: str, waived: list[str], role: str
) -> None:
    """Each flop's own pin; r3 reads both, so one of them is undecided."""
    got, listed, payload = _built(tmp_path, fixtures_dir, "twins.sv", f"-{role} [get_pins {pins}]")
    assert got == waived
    assert listed == sorted({"r1@leaf", "r2@leaf", "r3@leaf"} - set(waived))
    assert _said(payload) == ([(_UNDECIDED, pins)] if listed else [])


@pytest.mark.parametrize(
    ("line", "waived"),
    [
        ("-through [get_pins u/r]", ["q@rleaf"]),
        ("-to [get_pins u/r]", ["q@rleaf"]),
        ("-through [get_nets r]", ["q2", "q@rleaf"]),
    ],
)
def test_reset(tmp_path: Path, fixtures_dir: Path, line: str, waived: list[str]) -> None:
    """The RDC view agrees: r resets the flop in u past u/r, q2 beside it."""
    got, listed, payload = _built(tmp_path, fixtures_dir, "reset.sv", line)
    assert got == waived
    assert listed == sorted({"q2", "q@rleaf"} - set(waived))
    assert payload.get("rdc_flop_count", 0) == len(listed)
    rows = payload.get("rdc_crossings", [])
    assert [r["reset_domains"] for r in rows] == ([["cc"]] if listed else [])


@pytest.mark.parametrize(
    ("lines", "waived", "half"),
    [
        (["-setup -through [get_pins u/d]"], [], ["u/d"]),
        (["-setup -through [get_pins u/d]", "-hold -to [get_pins u/d]"], [_U], []),
        # The other check of the whole net completes it.
        (["-setup -through [get_pins u/d]", "-hold -through [get_nets a_q]"], [_U], ["a_q"]),
        (["-rise_through [get_pins u/d]", "-fall_through [get_pins u/d]"], [_U], []),
    ],
)
def test_halves(
    tmp_path: Path, fixtures_dir: Path, lines: list[str], waived: list[str], half: list[str]
) -> None:
    got, _listed, payload = _built(tmp_path, fixtures_dir, "direct.sv", *lines)
    assert got == waived
    assert _said(payload) == [("sdc_half_false_path", name) for name in half]


# -- _through_pins_state ----------------------------------------------------------


def _f(*items: Any) -> frozenset[Any]:
    return frozenset(items)


_IN = PinPath("x", _f("ff"), _f("shared"), _f(("u.q", "q")), True, "u.d")
_OUT = _IN._replace(port="u.q", under=_f("src"), others=_f(("u.d", "d")), direction="output")
_IO = _IN._replace(direction="inout")


def _ends(**kw: Any) -> CrossingEnds:
    """src launches x, which ff reads as u.d."""
    base: dict[str, Any] = {
        "launcher": "src",
        "capturers": _f("ff"),
        "through_known": True,
        "through_drives": _f(("src", "x", "x")),
        "capture_reads": _f(("ff", "u.d")),
    }
    return CrossingEnds("x", "a", "b", _f("x"), _f("q"), **{**base, **kw})


_OTHER_PORT = _f(("u.e", "x"))


@pytest.mark.parametrize(
    ("pin", "ends", "want"),
    [
        (_IN, _ends(), MATCH),
        (_IN, _ends(capturers=_f("other"), capture_reads=_f(("other", "x"))), NO_MATCH),
        (_IN._replace(root="y"), _ends(), NO_MATCH),
        # Analysed once for an instance in u and one outside.
        (_IN._replace(under=_f(), maybe=_f("ff")), _ends(), UNDECIDED),
        # Several flops, one of them in u.
        (
            _IN,
            _ends(capturers=_f("ff", "o"), capture_reads=_f(("ff", "u.d"), ("o", "x"))),
            UNDECIDED,
        ),
        # Another port of u on the net: the one the flop reads counts.
        (_IN._replace(others=_OTHER_PORT), _ends(), MATCH),
        (_IN._replace(others=_OTHER_PORT), _ends(capture_reads=_f(("ff", "u.e"))), NO_MATCH),
        (
            _IN._replace(others=_OTHER_PORT),
            _ends(capture_reads=_f(("ff", "u.d"), ("ff", "u.e"))),
            UNDECIDED,
        ),
        # Launched and captured inside, by an inner name of the net.
        (
            _IN._replace(under=_f("ff", "src")),
            _ends(capture_reads=_f(("ff", "u.w"))),
            UNDECIDED,
        ),
        (_OUT, _ends(), MATCH),
        (_OUT._replace(under=_f("src", "ff")), _ends(), NO_MATCH),
        (_OUT._replace(under=_f()), _ends(), NO_MATCH),
        (_OUT._replace(under=_f(), maybe=_f("src")), _ends(), UNDECIDED),
        # An inout pin is passed either way.
        (_IO, _ends(), MATCH),
        (_IO._replace(under=_f("src")), _ends(), MATCH),
        (_IO._replace(under=_f("src", "ff")), _ends(), NO_MATCH),
        (_IO._replace(under=_f()), _ends(), NO_MATCH),
    ],
)
def test_through_pins_state(pin: PinPath, ends: CrossingEnds, want: int) -> None:
    assert _through_pins_state([pin], ends) == want


def _past(**kw: Any) -> CrossingEnds:
    """x -> inv -> t, captured by ff outside u."""
    base: dict[str, Any] = {
        "through_nets": _f("x"),
        "through_known": True,
        "launcher": "src",
        "capturers": _f("o"),
        "through_hops": _f(("x", "ff", "t")),
        "through_reads": _f(("ff", "x", "u.d")),
        "through_drives": _f(("src", "x", "x"), ("ff", "t", "u.q")),
        "capture_reads": _f(("o", "t")),
    }
    return CrossingEnds("t", "a", "b", _f("x"), _f("q"), **{**base, **kw})


def test_through_pins_state_past_logic() -> None:
    assert _through_pins_state([_IN], _past()) == MATCH
    # The walk was cut, or found no path from the launching register.
    cut = _past(through_cut=True, through_known=False, through_hops=_f(), through_reads=_f())
    assert _through_pins_state([_IN], cut) == UNDECIDED
    assert _through_pins_state([_IN], _past(through_known=False)) == UNDECIDED
    # A second way, beside u, from the same register.
    beside = _past(
        through_hops=_f(("x", "ff", "t"), ("x", "inv", "t")),
        through_reads=_f(("ff", "x", "u.d"), ("inv", "x", "x")),
    )
    assert _through_pins_state([_IN], beside) == UNDECIDED
    # ... that another object of the option is on.
    assert _through_pins_state([_IN], beside, _f("t")) == MATCH


# -- update of a database built before ------------------------------------------------


def _older(root: Path, reading: str | None) -> None:
    """Make the database at *root* one that a version with *reading* wrote."""
    with closing(sqlite3.connect(default_db_path(root))) as conn, conn:
        if reading is None:
            conn.execute("DELETE FROM meta WHERE key = ?", (CDC_READING_META,))
        else:
            conn.execute("UPDATE meta SET value = ? WHERE key = ?", (reading, CDC_READING_META))
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )


@pytest.mark.parametrize("reading", [None, "unpacked-dims"])
def test_update_does_not_keep_an_older_verdict(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, reading: str | None
) -> None:
    """No file changed and the graph is right: the summaries are computed
    again, once."""
    _write(tmp_path, fixtures_dir, "direct.sv", "-through [get_pins u/d]")
    with monkeypatch.context() as patched:  # the pin read as its net, as before
        patched.setattr(clocks, "hier_pin", lambda *_a: "")
        run_build(tmp_path)
    _older(tmp_path, reading)
    store = SqliteStore(default_db_path(tmp_path))
    before = json.loads(store.load_summary("clock_domains") or "")
    assert before["cdc_suspects"] == []
    messages: list[str] = []
    report = run_update(tmp_path, progress=messages.append)
    assert (report.full_rebuild_reason, report.up_to_date, report.reparsed) == (None, False, {})
    assert (
        "recomputing summaries (database predates false paths that keep to the pin they name)"
        in messages
    )
    after = json.loads(store.load_summary("clock_domains") or "")
    assert len(after["cdc_suspects"]) == 2
    assert store.load_meta()[CDC_READING_META] == CDC_READING == CDC_READINGS[-1]
    assert run_update(tmp_path).up_to_date


@pytest.mark.parametrize("line", ["-from [get_clocks a] -to [get_clocks b]", "-to [get_clocks b]"])
def test_update_leaves_other_older_databases_alone(
    tmp_path: Path, fixtures_dir: Path, line: str
) -> None:
    _write(tmp_path, fixtures_dir, "direct.sv", line)
    run_build(tmp_path)
    _older(tmp_path, "unpacked-dims")
    assert run_update(tmp_path).up_to_date
