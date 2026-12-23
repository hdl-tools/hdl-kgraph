"""A ``set_false_path`` with several endpoint options waives only the
crossings that match all of them together (#314).

``-from A -through N -to B`` covers the paths that launch at A, pass N and
are captured at B. A crossing is waived when its launch (clock or net)
matches ``-from``, its net matches every ``-through`` option (the objects of
one option are alternatives) and its capture (clock or net) matches
``-to``; an absent option matches anything. A command naming a net in one
option only (``-to x``, ``-through {x y}``) still waives every crossing on
it, and a clock-to-clock one is still a clock-level declaration (#276).
When the graph cannot tell whether a crossing matches (its capturing
register process drives several nets, only some named), the crossing stays
listed and the command is named in ``unmatched_names``. CDC and RDC alike,
NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.cli.query import _cdc_unmatched_note
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.parser.tcl import SdcParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_joint_false_path"

#: The three crossings of joint.sv, as ``(net, launch, capture)``.
_AB = ("a_q", "ca", "cb")
_AC = ("a_q", "ca", "cc")
_ZC = ("z_q", "ca", "cc")


def _built(
    root: Path, fixtures_dir: Path, sv: str, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str]]:
    """The clock payload and SDC warnings of *sv* with ``clocks.sdc`` plus
    *sdc* (or the fixture *sdc_name* alone when *sdc* is empty), checked
    NetworkX == stored == SQL."""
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


def _listed(payload: dict[str, Any]) -> dict[tuple[str, str, str], bool]:
    """``(net, launch, capture)`` -> ``declared_async`` of the listed suspects."""
    return {
        (e["signal_name"], e["driver_domain"], e["reader_domain"]): e.get("declared_async", False)
        for e in payload["cdc_suspects"]
        if not e.get("declared_safe")
    }


def _rdc(payload: dict[str, Any]) -> list[tuple[str, ...]]:
    """The capture domains of the listed reset-domain crossings, per entry."""
    return [tuple(e["reset_domains"]) for e in payload.get("rdc_crossings", [])]


# The issue's table: (false path, crossings still listed).
_TABLE = [
    ("", [_AB, _AC, _ZC]),
    ("-through [get_nets a_q]", [_ZC]),
    ("-from [get_clocks a] -through [get_nets a_q]", [_ZC]),
    ("-from [get_clocks b] -through [get_nets a_q]", [_AB, _AC, _ZC]),
    ("-through [get_nets a_q] -to [get_clocks b]", [_AC, _ZC]),
    ("-from [get_nets a_q] -to [get_clocks b]", [_AC, _ZC]),
    ("-through [get_nets a_q] -to [get_clocks a]", [_AB, _AC, _ZC]),
    ("-from [get_nets a_q] -to [get_nets qb]", [_AC, _ZC]),
    ("-from [get_ports d] -to [get_nets a_q]", [_AB, _AC, _ZC]),
    ("-through [get_nets a_q] -through [get_nets z_q]", [_AB, _AC, _ZC]),
    ("-from [get_clocks a] -to [get_nets qb]", [_AC, _ZC]),
]


@pytest.mark.parametrize(
    ("options", "listed"),
    _TABLE,
    ids=[
        "none",
        "through",
        "from-launch-clock-through",
        "from-other-clock-through",
        "through-to-clock",
        "from-net-to-clock",
        "through-to-launch-clock",
        "from-net-to-net",
        "from-input-to-net",
        "two-throughs",
        "from-clock-to-net",
    ],
)
def test_issue_table_cdc(
    tmp_path: Path, fixtures_dir: Path, options: str, listed: list[tuple[str, str, str]]
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, warnings = _built(tmp_path, fixtures_dir, "joint.sv", sdc)
    assert _listed(payload) == dict.fromkeys(listed, False)
    assert warnings == []
    assert "unmatched_names" not in payload


@pytest.mark.parametrize(
    ("options", "listed"),
    [
        ("", [("cb", "cc")]),
        ("-through [get_nets r]", []),
        ("-from [get_clocks b] -through [get_nets r]", [("cb", "cc")]),
        ("-through [get_nets r] -to [get_clocks b]", [("cc",)]),
        ("-from [get_clocks a] -through [get_nets r] -to [get_clocks c]", [("cb",)]),
        ("-from [get_nets r] -to [get_nets qc]", [("cb",)]),
    ],
    ids=["none", "through", "from-other-clock", "to-clock", "from-to-clocks", "to-net"],
)
def test_issue_rows_rdc(
    tmp_path: Path, fixtures_dir: Path, options: str, listed: list[tuple[str, ...]]
) -> None:
    sdc = f"set_false_path {options}\n" if options else ""
    payload, _w = _built(tmp_path, fixtures_dir, "rdc.sv", sdc)
    assert _rdc(payload) == listed


@pytest.mark.parametrize(
    ("sdc", "listed"),
    [
        # One option: every crossing on the named net, as before.
        ("set_false_path -to [get_nets a_q]\n", [_ZC]),
        ("set_false_path -from [get_nets z_q]\n", [_AB, _AC]),
        ("set_false_path -through [get_nets {a_q z_q}]\n", []),
        # The objects of one -through are alternatives.
        ("set_false_path -through [get_nets {a_q z_q}] -to [get_clocks c]\n", [_AB]),
        # A -through repeated in one option list is still one option.
        ("set_false_path -through [list [get_nets a_q] [get_nets z_q]]\n", []),
    ],
    ids=["to-net", "from-net", "through-two-nets", "through-alternatives", "through-list"],
)
def test_single_option_false_paths_unchanged(
    tmp_path: Path, fixtures_dir: Path, sdc: str, listed: list[tuple[str, str, str]]
) -> None:
    payload, _w = _built(tmp_path, fixtures_dir, "joint.sv", sdc)
    assert _listed(payload) == dict.fromkeys(listed, False)


def test_clock_to_clock_false_path_unchanged(tmp_path: Path, fixtures_dir: Path) -> None:
    """A clock-to-clock false path is a clock-level declaration (#276): the
    unsynchronized crossing it covers stays listed, ``declared_async``."""
    payload, _w = _built(
        tmp_path,
        fixtures_dir,
        "joint.sv",
        "set_false_path -from [get_clocks a] -to [get_clocks b]\n",
    )
    assert _listed(payload) == {_AB: True, _AC: False, _ZC: False}


def test_clocks_with_a_net_are_not_a_clock_level_declaration(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``-from a -through z_q -to c`` waives only the z_q crossing: the a -> c
    pair is not declared asynchronous for a_q (it was before #314)."""
    payload, _w = _built(
        tmp_path,
        fixtures_dir,
        "joint.sv",
        "set_false_path -from [get_clocks a] -through [get_nets z_q] -to [get_clocks c]\n",
    )
    assert _listed(payload) == {_AB: False, _AC: False}


@pytest.mark.parametrize(
    ("sdc", "listed"),
    [
        # Half a false path per endpoint set waives nothing alone (#280, #305) ...
        ("set_false_path -setup -from [get_nets a_q] -to [get_clocks b]\n", [_AB, _AC, _ZC]),
        # ... both halves on the same endpoints do (#305) ...
        (
            "set_false_path -setup -from [get_nets a_q] -to [get_clocks b]\n"
            "set_false_path -hold -from [get_nets a_q] -to [get_clocks b]\n",
            [_AC, _ZC],
        ),
        # ... as do halves naming the same crossing differently, a
        # single-option one included ...
        (
            "set_false_path -setup -through [get_nets a_q]\n"
            "set_false_path -hold -from [get_clocks a] -to [get_nets qb]\n",
            [_AC, _ZC],
        ),
        # ... but not halves on different crossings.
        (
            "set_false_path -setup -through [get_nets a_q] -to [get_clocks b]\n"
            "set_false_path -hold -through [get_nets a_q] -to [get_clocks c]\n",
            [_AB, _AC, _ZC],
        ),
        # One-edge objects (#297) likewise.
        (
            "set_false_path -rise_from [get_nets a_q] -to [get_clocks b]\n"
            "set_false_path -fall_from [get_nets a_q] -to [get_clocks b]\n",
            [_AC, _ZC],
        ),
        ("set_false_path -rise_from [get_nets a_q] -to [get_clocks b]\n", [_AB, _AC, _ZC]),
    ],
    ids=["setup", "setup-hold", "mixed-names", "different-crossings", "rise-fall", "rise"],
)
def test_halves_combine_per_crossing(
    tmp_path: Path, fixtures_dir: Path, sdc: str, listed: list[tuple[str, str, str]]
) -> None:
    payload, _w = _built(tmp_path, fixtures_dir, "joint.sv", sdc)
    assert _listed(payload) == dict.fromkeys(listed, False)


def test_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    """joint.sdc (the parity fixture): a_q -> cb by one command, z_q -> cc
    by a ``-setup`` and a ``-hold`` naming it differently; a_q -> cc stays."""
    payload, warnings = _built(tmp_path, fixtures_dir, "joint.sv", "", "joint.sdc")
    assert _listed(payload) == {_AC: False}
    assert warnings == []


def test_per_instance_endpoints(tmp_path: Path, fixtures_dir: Path) -> None:
    """With pleaf analysed per instance (#262), ``-to [get_pins
    u_b/q_reg/D]`` is u_b's capture only: the xa crossing into u_c stays.
    (The fixture named ``u_b/q``, u_b's output pin, until #391: that pin is
    no path endpoint and now waives nothing in a joint form either.)"""
    payload, _w = _built(tmp_path, fixtures_dir, "perinst.sv", "", "perinst.sdc")
    assert _listed(payload) == {("xa", "ca", "cc"): False}
    payload, _w = _built(tmp_path / "plain", fixtures_dir, "perinst.sv", "")
    assert _listed(payload) == {("xa", "ca", "cb"): False, ("xa", "ca", "cc"): False}


@pytest.mark.parametrize(
    ("clock", "listed"),
    [("cb", []), ("ca", [("a_q", "clk_a", "clk_b")])],
)
def test_black_box_pin_in_a_joint_false_path(
    tmp_path: Path, fixtures_dir: Path, clock: str, listed: list[tuple[str, str, str]]
) -> None:
    """A black-box pin object (#282) is matched with the command's others."""
    shutil.copy(fixtures_dir / "sdc_black_box_objects" / "through.sv", tmp_path / "design.sv")
    (tmp_path / "c.sdc").write_text(
        "create_clock -name ca -period 10 [get_ports clk_a]\n"
        "create_clock -name cb -period 10 [get_ports clk_b]\n"
        f"set_false_path -through [get_pins u_bb/A] -to [get_clocks {clock}]\n"
    )
    run_build(tmp_path, options=BuildOptions())
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert list(_listed(payload)) == listed


_UNDECIDED_LINE = (
    "c.sdc: 1 set_false_path command(s) the graph cannot match to a crossing (line 3): a "
    "-from or -to net is one of several nets its register process drives, a -through net "
    "or instance is on only some of the combinational paths into the crossing net, or an "
    "instance object stands for flops it cannot tell from those of other instances, so the "
    "crossings they may waive stay listed"
)


def test_undecided_capture_stays_listed_and_is_said(tmp_path: Path, fixtures_dir: Path) -> None:
    """The cb process drives qb and qb2: ``-to [get_nets qb]`` may or may not
    be where a_q is captured, so the crossing stays listed and the command
    is named, with a warning."""
    payload, warnings = _built(tmp_path, fixtures_dir, "undecided.sv", "", "undecided.sdc")
    assert _listed(payload) == {("a_q", "ca", "cb"): False}
    assert payload["unmatched_names"] == [
        {
            "source": "sdc_undecided_false_path",
            "name": "a qb",
            "file": "c.sdc",
            "line": 3,
        }
    ]
    assert payload["unmatched_name_count"] == 1
    assert warnings == [_UNDECIDED_LINE]
    assert clocks.unmatched_lines(payload) == [_UNDECIDED_LINE]
    assert _cdc_unmatched_note(payload) == (
        "note: set_false_path the graph cannot match to a crossing (several "
        "-from/-through/-to options, a -through net on only some of its paths, or an instance "
        "object), so the crossings it may waive stay listed: a qb (c.sdc:3)."
    )


@pytest.mark.parametrize(
    "sdc",
    [
        # Every net the process drives: decided.
        "set_false_path -from [get_clocks a] -to [get_nets {qb qb2}]\n",
        # Undecided, but another false path waives the crossing anyway.
        "set_false_path -from [get_clocks a] -to [get_nets qb]\n"
        "set_false_path -to [get_nets a_q]\n",
    ],
    ids=["all-nets", "waived-otherwise"],
)
def test_decided_or_waived_is_not_said(tmp_path: Path, fixtures_dir: Path, sdc: str) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "undecided.sv", sdc, "uclocks.sdc")
    assert _listed(payload) == {}
    assert "unmatched_names" not in payload
    assert warnings == []


def test_undecided_half_is_not_said(tmp_path: Path, fixtures_dir: Path) -> None:
    """A ``-setup`` command would not waive the crossing even if it matched:
    nothing is undecided."""
    payload, _w = _built(
        tmp_path,
        fixtures_dir,
        "undecided.sv",
        "set_false_path -setup -from [get_clocks a] -to [get_nets qb]\n",
        "uclocks.sdc",
    )
    assert _listed(payload) == {("a_q", "ca", "cb"): False}
    assert not any(
        r["source"] == "sdc_undecided_false_path" for r in payload.get("unmatched_names", [])
    )


def test_undecided_rdc_is_said(tmp_path: Path, fixtures_dir: Path) -> None:
    """The RDC view notes the commands it cannot match too."""
    sv = (
        "module rtop(input logic ca, cb, d, output logic qb, qb2);\n"
        "  logic r;\n"
        "  always_ff @(posedge ca) r <= d;\n"
        "  always_ff @(posedge cb or posedge r)\n"
        "    if (r) begin qb <= 1'b0; qb2 <= 1'b0; end else begin qb <= d; qb2 <= d; end\n"
        "endmodule\n"
    )
    (tmp_path / "r.sv").write_text(sv)
    (tmp_path / "c.sdc").write_text(
        "create_clock -name a -period 10 [get_ports ca]\n"
        "create_clock -name b -period 7 [get_ports cb]\n"
        "set_false_path -through [get_nets r] -to [get_nets qb]\n"
    )
    run_build(tmp_path, options=BuildOptions())
    db = default_db_path(tmp_path)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert _rdc(payload) == [("cb",)]
    assert payload["unmatched_names"] == [
        {"source": "sdc_undecided_false_path", "name": "r qb", "file": "c.sdc", "line": 3}
    ]


def _attrs(text: str) -> dict[str, Any]:
    ir = SdcParser().parse(Path("c.sdc"), text)
    (node,) = (n for n in ir.nodes if n.attrs.get("set_type") == "false_path")
    return dict(node.attrs)


def test_pass1_keeps_repeated_throughs_apart() -> None:
    """Several -through options are kept apart in ``through_groups``; with one,
    the IR is unchanged (no key)."""
    attrs = _attrs(
        "set_false_path -through [get_nets {a b}] -rise_through [get_nets c] -to [get_clocks x]\n"
    )
    assert attrs["through"] == ["a", "b", "c"]
    assert attrs["through_groups"] == [["a", "b"], ["c"]]
    assert "through_groups" not in _attrs("set_false_path -through [get_nets {a b}]\n")
    assert "through_groups" not in _attrs("set_false_path -from [get_nets a] -to [get_nets b]\n")


def test_false_path_options() -> None:
    attrs = {"from": ["x"], "through": ["a", "b", "c"], "through_groups": [["a", "b"], ["c"]]}
    assert clocks.false_path_options(attrs) == [
        ("from", frozenset({"x"})),
        ("through", frozenset({"a", "b"})),
        ("through", frozenset({"c"})),
    ]
    assert clocks.false_path_options({"through": ["a", "b"], "to": ["y"]}) == [
        ("through", frozenset({"a", "b"})),
        ("to", frozenset({"y"})),
    ]


def test_within() -> None:
    roots = frozenset({"q1", "q2"})
    assert clocks._within(frozenset({"q1"}), roots) == clocks.MATCH
    assert clocks._within(frozenset({"q1", "q2"}), roots) == clocks.MATCH
    assert clocks._within(frozenset({"q1", "q3"}), roots) == clocks.UNDECIDED
    assert clocks._within(frozenset({"q3"}), roots) == clocks.NO_MATCH
    assert clocks._within(frozenset(), roots) == clocks.NO_MATCH


def _two_files(root: Path, fixtures_dir: Path, a: str, b: str) -> tuple[dict[str, Any], list[str]]:
    """joint.sv with ``clocks.sdc`` plus *a* in ``a.sdc`` and *b* in
    ``b.sdc``: the clock payload (NetworkX == stored == SQL) and the build
    warnings about false paths."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "joint.sv", root / "joint.sv")
    shutil.copy(fixtures_dir / _DIR / "clocks.sdc", root / "clocks.sdc")
    (root / "a.sdc").write_text(a)
    (root / "b.sdc").write_text(b)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "set_false_path" in w]


def _halves(payload: dict[str, Any]) -> list[tuple[str, str, int]]:
    return [
        (r["name"], r["file"], r["line"])
        for r in payload.get("unmatched_names", [])
        if r["source"] == "sdc_half_false_path"
    ]


_SETUP_AB = "set_false_path -setup -from [get_nets a_q] -to [get_clocks b]\n"


@pytest.mark.parametrize(
    ("b", "listed", "halves"),
    [
        # Completed in another file by a joint half on the same crossing ...
        ("set_false_path -hold -from [get_clocks a] -to [get_nets qb]\n", [_AC, _ZC], []),
        # ... or by a single-option one on its net, which also covers hold
        # on a_q -> cc, where setup is still timed: that one is said.
        ("set_false_path -hold -through [get_nets a_q]\n", [_AC, _ZC], [("a_q", "b.sdc", 1)]),
        # With setup covered on a_q -> cc too, every crossing on a_q is
        # waived: neither is said, though no single-option false path
        # completes the -hold on its own (#314).
        (
            "set_false_path -hold -through [get_nets a_q]\n"
            "set_false_path -setup -through [get_nets a_q] -to [get_clocks c]\n",
            [_ZC],
            [],
        ),
        # The other half on another crossing: a_q -> cb stays timed for hold,
        # and both halves are said.
        (
            "set_false_path -hold -from [get_nets a_q] -to [get_clocks c]\n",
            [_AB, _AC, _ZC],
            [("a_q b", "a.sdc", 1), ("a_q c", "b.sdc", 1)],
        ),
        # Alone: said, as a single-option half is.
        ("", [_AB, _AC, _ZC], [("a_q b", "a.sdc", 1)]),
    ],
    ids=[
        "joint-other-file",
        "single-option-other-file",
        "single-option-settled",
        "other-crossing",
        "alone",
    ],
)
def test_joint_half_and_the_split_warning(
    tmp_path: Path,
    fixtures_dir: Path,
    b: str,
    listed: list[tuple[str, str, str]],
    halves: list[tuple[str, str, int]],
) -> None:
    """A joint half false path (#314) is judged by the crossings it matches
    for the #307 warning: completed in another SDC file, it is not said."""
    payload, warnings = _two_files(tmp_path, fixtures_dir, _SETUP_AB, b)
    assert _listed(payload) == dict.fromkeys(listed, False)
    assert _halves(payload) == halves
    assert bool(halves) == any("only one of -setup/-hold" in w for w in warnings)


def test_joint_half_matching_no_crossing_is_not_said(tmp_path: Path, fixtures_dir: Path) -> None:
    """A joint half that matches no crossing (a_q is launched on a, not b)
    is not said: a plain false path there would waive nothing either."""
    payload, _w = _two_files(
        tmp_path,
        fixtures_dir,
        "set_false_path -setup -from [get_clocks b] -through [get_nets a_q]\n",
        "",
    )
    assert _halves(payload) == []
