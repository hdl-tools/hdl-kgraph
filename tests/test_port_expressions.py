"""A port connection that is an expression is followed (#520).

``cap u (.d(~a_q))`` used to end the path from ``a_q``, so the crossing into
``u`` was hidden. The reference for every form is the same expression in an
``assign`` in front of the instance: the same crossings, with the same verdict.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.systemverilog import SystemVerilogParser, _Walker
from hdl_kgraph.pipeline import PORT_EXPRESSIONS_META, default_db_path, run_build, run_update
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "port_expression"
_SV = "cap u (.cb(cb), .d(a_q), .q(q));"
_VHDL = "u : entity work.cap port map (cb => cb, d => a_q, q => q);"


def _payload(root: Path) -> dict[str, Any]:
    """The clock summary, on which both builders and the database agree."""
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _built(fixtures_dir: Path, root: Path, body: str, sdc: str = "") -> dict[str, Any]:
    """The clock summary of the SystemVerilog top with *body* for its instance."""
    root.mkdir()
    shutil.copy(fixtures_dir / _DIR / "cells.sv", root)
    text = (fixtures_dir / _DIR / "top.sv").read_text()
    assert text.count(_SV) == 1
    (root / "top.sv").write_text(text.replace(_SV, body))
    if sdc:
        (root / "top.sdc").write_text(sdc)
    run_build(root)
    return _payload(root)


def _built_vhdl(fixtures_dir: Path, root: Path, body: str) -> dict[str, Any]:
    root.mkdir()
    text = (fixtures_dir / _DIR / "top.vhd").read_text()
    assert text.count(_VHDL) == 1
    (root / "top.vhd").write_text(text.replace(_VHDL, body))
    run_build(root)
    return _payload(root)


def _rows(payload: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    """``(launcher, launch domain, capture domain, verdict)`` per crossing."""

    def verdict(entry: dict[str, Any]) -> str:
        sync = entry["synchronizer"]
        return f"{sync['kind']}/{sync['stages']}" if sync else str(entry["why"])

    return sorted(
        (
            e["driver_id"].rpartition(":")[2].partition("@")[0],
            e["driver_domain"],
            e["reader_domain"],
            verdict(e),
        )
        for e in payload["cdc_suspects"]
    )


def _resets(payload: dict[str, Any]) -> list[tuple[list[str], list[str], str]]:
    return [
        (e["launch_domains"], e["reset_domains"], e["why"])
        for e in payload.get("rdc_crossings", [])
    ]


def _one(verdict: str, launcher: str = "top.always") -> list[tuple[str, str, str, str]]:
    return [(launcher, "ca", "cb", verdict)]


@pytest.mark.parametrize(
    ("expr", "into_flop", "into_sync"),
    [
        # Nothing but the net: like `.d(a_q)`.
        ("a_q", "no_synchronizer", "n_flop/2"),
        ("(a_q)", "no_synchronizer", "n_flop/2"),
        ("{a_q}", "no_synchronizer", "n_flop/2"),
        ("a_q /* data */", "no_synchronizer", "n_flop/2"),
        ("1'(a_q)", "logic_before_sync", "logic_before_sync"),
        ("$signed(a_q)", "logic_before_sync", "logic_before_sync"),
        # An inverter is no glitch logic (#606).
        ("~a_q", "no_synchronizer", "n_flop/2"),
        ("!a_q", "no_synchronizer", "n_flop/2"),
        # Logic in front of the synchronizer.
        ("~a_q & en", "logic_before_sync", "logic_before_sync"),
        ("a_q & en", "logic_before_sync", "logic_before_sync"),
        ("en ? a_q : 1'b0", "logic_before_sync", "logic_before_sync"),
        ("a_q ? en : d", "logic_before_sync", "logic_before_sync"),
        ("through(en)", "logic_before_sync", "logic_before_sync"),
        ("\\a.q ", "no_synchronizer", "n_flop/2"),
        ("~\\a.q ", "no_synchronizer", "n_flop/2"),
        # Bits of a register (#548: one constant element is one bit).
        ("v[1]", "no_synchronizer", "n_flop/2"),
        ("{v[1]}", "no_synchronizer", "n_flop/2"),
        ("v[K]", "no_synchronizer", "n_flop/2"),
        ("~v[1]", "no_synchronizer", "n_flop/2"),
        ("v[i]", "logic_before_sync", "logic_before_sync"),
        ("^v", "logic_before_sync", "logic_before_sync"),
        # A constant of a package: wiring, of one bit (#587).
        ("v[sel_pkg::BIT]", "no_synchronizer", "n_flop/2"),
        ("v[ sel_pkg::BIT ]", "no_synchronizer", "n_flop/2"),
        ("v[sel_pkg::BIT+0]", "no_synchronizer", "n_flop/2"),
        ("v[(sel_pkg::BIT)]", "no_synchronizer", "n_flop/2"),
        ("{v[sel_pkg::BIT]}", "no_synchronizer", "n_flop/2"),
        ("~v[sel_pkg::BIT]", "no_synchronizer", "n_flop/2"),
        ("sel_pkg::BIT ? a_q : en", "logic_before_sync", "logic_before_sync"),
        # Members of a packed struct register.
        ("s.a", "no_synchronizer", "multi_bit_n_flop/2"),
        ("s.b[1]", "no_synchronizer", "multi_bit_n_flop/2"),
        ("{s.a}", "no_synchronizer", "multi_bit_n_flop/2"),
        ("~s.a", "no_synchronizer", "multi_bit_n_flop/2"),
    ],
)
def test_an_input_expression_is_the_assign_in_front(
    tmp_path: Path, fixtures_dir: Path, expr: str, into_flop: str, into_sync: str
) -> None:
    for cell, verdict in (("cap", into_flop), ("sync", into_sync)):
        found = _built(fixtures_dir, tmp_path / cell, f"{cell} u (.cb(cb), .d({expr}), .q(q));")
        control = _built(
            fixtures_dir,
            tmp_path / f"{cell}_assign",
            f"assign t = {expr}; {cell} u (.cb(cb), .d(t), .q(q));",
        )
        assert _rows(control) == _one(verdict)
        assert _rows(found) == _one(verdict)
        assert found["cdc_analysis"] == "complete"
        assert [d["clock"] for d in found["domains"]] == [d["clock"] for d in control["domains"]]


def test_a_member_in_parentheses_is_a_read(tmp_path: Path, fixtures_dir: Path) -> None:
    """The grammar reads ``(s.a)`` as the call of a method ``a`` (#620)."""
    many = "multi_bit_n_flop/2"
    forms = {"(s.a)": many, "en ^ s.a": "logic_before_sync", "~(s.a)": many}
    for k, (expr, verdict) in enumerate(forms.items()):
        payload = _built(fixtures_dir, tmp_path / str(k), f"sync u (cb, {expr}, q);")
        assert _rows(payload) == _one(verdict)


@pytest.mark.parametrize(
    ("expr", "verdict"),
    [
        # Two elements, or one while another is captured beside it, are two bits.
        ("{v[1], v[2]}", "multi_bit_n_flop/2"),
        ("{v[3], en}", "n_flop/2"),
        ("{en, v[3]}", "n_flop/2"),
        ("v[2:1]", "multi_bit_n_flop/2"),
        ("{2{v[1]}}", "n_flop/2"),
        ("{v[1], ~v[2]}", "multi_bit_n_flop/2"),
        ("~v[2:1]", "multi_bit_n_flop/2"),
        ("v[sel_pkg::BIT+:2]", "multi_bit_n_flop/2"),
        # A constant in front of the bit, as in ``{K, a_q}`` (#573).
        ("{sel_pkg::BIT, a_q}", "n_flop/2"),
        ("v[i+:2]", "logic_before_sync"),
    ],
)
def test_the_width_of_what_crosses(
    tmp_path: Path, fixtures_dir: Path, expr: str, verdict: str
) -> None:
    pre = "logic [1:0] o; assign q = o[0]; "
    found = _built(fixtures_dir, tmp_path / "a", f"{pre}sync2 u (.cb(cb), .d({expr}), .q(o));")
    control = _built(
        fixtures_dir,
        tmp_path / "b",
        f"{pre}logic [1:0] p; assign p = {expr}; sync2 u (.cb(cb), .d(p), .q(o));",
    )
    assert _rows(control) == _one(verdict)
    assert _rows(found) == _one(verdict)


def test_one_element_beside_another_is_not_one_bit(tmp_path: Path, fixtures_dir: Path) -> None:
    """#548: `v[1]` crosses alone only if no other element enters the domain."""
    body = "sync u (.cb(cb), .d({v[1]}), .q(q)); sync w (.cb(cb), .d({v[%s]}), .q(q2));"
    for k, (other, verdict) in enumerate({"1": "n_flop/2", "2": "multi_bit_n_flop/2"}.items()):
        assert _rows(_built(fixtures_dir, tmp_path / str(k), body % other)) == _one(verdict)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("src u (.ca(ca), .d(d), .q({x, y}));", "no_synchronizer"),
        ("src u (ca, d, {x, y});", "no_synchronizer"),
        ("src u (.ca(ca), .d(d), .q({w.a, x}));", "no_synchronizer"),
        (
            "logic o; src u (.ca(ca), .d(d), .q({o, y})); inv n (.d(~o), .q(x));",
            "no_synchronizer",
        ),
    ],
)
def test_an_output_expression_drives_what_it_names(
    tmp_path: Path, fixtures_dir: Path, body: str, expected: str
) -> None:
    read = "w.a" if "w.a" in body else "x"
    payload = _built(fixtures_dir, tmp_path / "p", f"{body} always_ff @(posedge cb) q <= {read};")
    assert _rows(payload) == _one(expected, "src.always")


@pytest.mark.parametrize("index", ["1:1", "sel_pkg::BIT:sel_pkg::BIT"])
def test_a_range_of_one_bit_on_a_port(tmp_path: Path, fixtures_dir: Path, index: str) -> None:
    """One bit, with an `assign` in front of it, too (#752)."""
    body = "sync u (.cb(cb), .d(v[{0}]), .q(q));|assign t = v[{0}]; sync u (.cb(cb), .d(t), .q(q));"
    port, control = (
        _built(fixtures_dir, tmp_path / name, text.format(index))
        for name, text in zip("ab", body.split("|"), strict=True)
    )
    assert _rows(port) == _rows(control) == _one("n_flop/2")


@pytest.mark.parametrize("bit", ["1", "sel_pkg::BIT"])
@pytest.mark.parametrize(
    ("cell", "verdict", "in_front"),
    [
        ("cap", "no_synchronizer", "no_synchronizer"),
        ("sync", "n_flop/2", "n_flop/2"),
    ],
)
def test_an_output_selected_by_a_package_constant(
    tmp_path: Path, fixtures_dir: Path, cell: str, verdict: str, in_front: str, bit: str
) -> None:
    pre = "logic [3:0] w2; logic [1:0] t2; "
    read = f" {cell} u (.cb(cb), .d(w2[{bit}]), .q(q));"
    one = "src s2 (.ca(ca), .d(d), .q(%s));"
    found = _built(fixtures_dir, tmp_path / "a", f"{pre}{one % f'w2[{bit}+:2]'}{read}")
    control = _built(
        fixtures_dir,
        tmp_path / "b",
        f"{pre}{one % 't2'} assign w2[{bit}+:2] = t2;{read}",
    )
    assert _rows(control) == _one(in_front, "src.always")
    assert _rows(found) == _one(verdict, "src.always")


def test_a_run_time_index_of_an_output_crosses(tmp_path: Path, fixtures_dir: Path) -> None:
    """The index decides which bit is driven, as in `always_comb`."""
    read = " always_ff @(posedge cb) q <= w2[0];"
    net = "logic [3:0] w2; logic t; "
    found = _built(fixtures_dir, tmp_path / "a", f"{net}inv n (.d(en), .q(w2[a_q]));{read}")
    control = _built(
        fixtures_dir,
        tmp_path / "b",
        f"{net}inv n (.d(en), .q(t)); always_comb begin w2 = '0; w2[a_q] = t; end{read}",
    )
    assert _rows(control) == _one("logic_before_sync")
    assert _rows(found) == _one("logic_before_sync")


def test_an_index_of_an_output_is_not_driven(tmp_path: Path, fixtures_dir: Path) -> None:
    """`.q(w2[i])` reads `i`; a register of `cb` that reads `i` is no crossing."""
    body = (
        "logic [3:0] w2; logic z; src u (.ca(ca), .d(d), .q({w2[i], z}));"
        " always_ff @(posedge cb) q <= i[0];"
    )
    assert _rows(_built(fixtures_dir, tmp_path / "p", body)) == []


@pytest.mark.parametrize("expr", ["!r_q", "~r_q", "r_q & rst_n", "{r_q}", "(r_q)"])
def test_an_expression_on_a_reset_is_a_reset_crossing(
    tmp_path: Path, fixtures_dir: Path, expr: str
) -> None:
    found = _built(fixtures_dir, tmp_path / "a", f"rcap u (.cb(cb), .rn({expr}), .d(1'b1), .q(q));")
    control = _built(
        fixtures_dir,
        tmp_path / "b",
        f"assign t = {expr}; rcap u (.cb(cb), .rn(t), .d(1'b1), .q(q));",
    )
    assert _rows(found) == _rows(control)
    assert [row[1:3] for row in _rows(found)] == [("ca", "cb")]
    assert _resets(found) == _resets(control) == [(["ca"], ["cb"], "no_synchronizer")]


def test_resets_of_two_instances_stay_apart(tmp_path: Path, fixtures_dir: Path) -> None:
    """`a_q` reaches the data port of one instance and the reset of the other,
    `x_q` of another clock only the data port: it resets nothing."""
    body = (
        "logic x_q; always_ff @(posedge cb) x_q <= d; "
        "rcap u0 (.cb(ca), .rn({a_q}), .d(a_q), .q(q)); "
        "rcap u1 (.cb(ca), .rn({r_q}), .d(~x_q), .q(q2));"
    )
    payload = _built(fixtures_dir, tmp_path / "a", body)
    assert payload.get("rdc_count", 0) == 0
    assert len(_rows(payload)) == 1  # x_q; the clocks are named after the port


@pytest.mark.parametrize("clock", ["cb & en", "~cb", "en ? cb : ca", "cb & a_q"])
def test_an_expression_on_a_clock_joins_no_domains(
    tmp_path: Path, fixtures_dir: Path, clock: str
) -> None:
    body = "cap u (.cb(%s), .d(a_q ^ d), .q(q)); cap w (.cb(cb), .d(en), .q(q2));"
    payload = _built(fixtures_dir, tmp_path / "p", body % clock)
    control = _built(fixtures_dir, tmp_path / "c", body.replace("a_q ^ d", "a_q") % clock)
    assert payload["domains"] == control["domains"]
    assert {d["clock"] for d in payload["domains"]} == {"ca", "cb"}
    assert _rows(payload) == _one("logic_before_sync")


def test_a_first_stage_read_in_an_expression_is_no_synchronizer(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    body = (
        "always_ff @(posedge cb) begin x <= a_q; y <= x; end assign q = y;"
        " logic z; always_ff @(posedge cb) q2 <= z;"
    )
    for k, (extra, verdict) in enumerate(
        {"": "n_flop/2", " inv n (.d(x & en), .q(z));": "logic_in_chain"}.items()
    ):
        assert _rows(_built(fixtures_dir, tmp_path / str(k), body + extra)) == _one(verdict)


@pytest.mark.parametrize(("value", "listed"), [("0", False), ("1", True)])
def test_a_tied_select_picks_its_branch(
    tmp_path: Path, fixtures_dir: Path, value: str, listed: bool
) -> None:
    payload = _built(
        fixtures_dir,
        tmp_path / "p",
        "cap u (.cb(cb), .d(en ? a_q : d), .q(q));",
        f"set_case_analysis {value} [get_ports en]\n",
    )
    assert _rows(payload) == (_one("logic_before_sync") if listed else [])


@pytest.mark.parametrize("index", ["BIT", "sel_pkg::BIT", "g"])
def test_a_select_with_any_index_is_followed(
    tmp_path: Path, fixtures_dir: Path, index: str
) -> None:
    body = f"for (genvar g = 0; g < 1; g++) begin : l cap u (.cb(cb), .d(v[{index}]), .q(q)); end"
    payload = _built(fixtures_dir, tmp_path / "p", body)
    assert [row[:3] for row in _rows(payload)] == [("top.always", "ca", "cb")]


# -- VHDL -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expr", "assigned"),
    [
        ("not a_q", "n_flop/2"),
        ("(a_q)", "n_flop/2"),
        ("a_q and en", "logic_before_sync"),
        ("to_x01(a_q)", "n_flop/2"),
        ("s.a", "multi_bit_n_flop/2"),
        ("not s.a", "multi_bit_n_flop/2"),
        ("s.b(1)", "multi_bit_n_flop/2"),
        ("to_x01(s.a)", "multi_bit_n_flop/2"),
        ("not v(1)", "n_flop/2"),
        ("v(work.sel_pkg.BIT)", "n_flop/2"),
        # Nothing makes the package visible without its library.
        ("v(sel_pkg.BIT)", "logic_before_sync"),
    ],
)
def test_a_vhdl_expression_is_followed_and_never_a_synchronizer(
    tmp_path: Path, fixtures_dir: Path, expr: str, assigned: str
) -> None:
    """What it does is known for an assignment in front only (#796)."""
    for cell in ("cap", "sync"):
        inst = f"u : entity work.{cell} port map (cb => cb, d => %s, q => q);"
        found = _built_vhdl(fixtures_dir, tmp_path / cell, inst % expr)
        control = _built_vhdl(
            fixtures_dir, tmp_path / f"{cell}_assign", f"t <= {expr};\n  {inst % 't'}"
        )
        assert _rows(found) == _one("unknown", "r.process")
        one_flop = cell == "cap" and assigned != "logic_before_sync"
        verdict = "no_synchronizer" if one_flop else assigned
        assert _rows(control) == _one(verdict, "r.process")


def test_a_vhdl_reset_expression_is_a_reset_crossing(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _built_vhdl(
        fixtures_dir,
        tmp_path / "p",
        "u : entity work.rcap port map (cb => cb, rst_n => not a_q, d => en, q => q);",
    )
    assert _rows(payload) == _one("unknown", "r.process")
    assert _resets(payload) == [(["ca"], ["cb"], "no_synchronizer")]


@pytest.mark.parametrize("target", ["w.a", "to_x01(x)", "w.b(1)"])
def test_a_vhdl_output_drives_its_target(tmp_path: Path, fixtures_dir: Path, target: str) -> None:
    read = "x" if "x01" in target else target
    payload = _built_vhdl(
        fixtures_dir,
        tmp_path / "p",
        f"u : entity work.cap port map (cb => ca, d => d, q => {target});\n"
        f"  process (cb) begin if rising_edge(cb) then q <= {read}; end if; end process;",
    )
    [(launcher, _launch, capture, verdict)] = _rows(payload)
    assert (launcher, capture, verdict) == ("r.process", "cb", "unknown")


def test_a_vhdl_member_is_not_the_net_of_its_name(tmp_path: Path, fixtures_dir: Path) -> None:
    """The member `a` of `w` is not the signal `a`, nor `to_x01` a net two outputs share."""
    payload = _built_vhdl(
        fixtures_dir,
        tmp_path / "p",
        "u : entity work.cap port map (cb => ca, d => d, q => w.a);\n"
        "  i : entity work.cap port map (cb => ca, d => d, q => to_x01(x));\n"
        "  j : entity work.cap port map (cb => cb, d => d, q => to_x01(y));\n"
        "  process (cb) begin if rising_edge(cb) then q <= a and y; end if; end process;",
    )
    assert _rows(payload) == []


# -- the parser's facts -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("expr", "facts"),
    [
        ("a", None),
        ("", None),
        ("1'b0", None),
        ("~a", {"op": "invert", "data": ["a"], "index": []}),
        ("!a", {"op": "not", "data": ["a"], "index": []}),
        ("~a ^ b", {"op": "logic", "data": ["a", "b"], "index": []}),
        ("{a, b}", {"op": "copy", "data": ["a", "b"], "index": []}),
        (
            "a[b]",
            {
                "op": "copy",
                "data": ["a"],
                "index": ["b"],
                "elements": {"a": ["b"]},
                "parts": {"r": {"a": ["[b]"]}},
            },
        ),
        ("a ^ (a >> 1)", {"op": "gray", "data": ["a"], "index": []}),
        (
            "~a[3]",
            {
                "op": "invert",
                "data": ["a"],
                "index": [],
                "elements": {"a": ["3"]},
                "parts": {"r": {"a": ["[3]"]}},
            },
        ),
        ("a.f", {"op": "copy", "data": ["a"], "index": [], "parts": {"r": {"a": [".f"]}}}),
        ("(a.f)", {"op": "copy", "data": ["a"], "index": [], "parts": {"r": {"a": [".f"]}}}),
        ("(a.f())", {"op": "logic", "data": ["a"], "index": []}),
        (
            "{a.f, b}",
            {"op": "copy", "data": ["a", "b"], "index": [], "parts": {"r": {"a": [".f"]}}},
        ),
        ("{4{b}}", {"op": "copy", "data": ["b"], "index": []}),
        ("{pk::N{b}}", {"op": "copy", "data": ["b"], "index": []}),
    ],
)
def test_the_facts_of_a_connection(expr: str, facts: dict[str, Any] | None) -> None:
    text = f"module m(input a, b); c u (.d({expr})); endmodule\n"
    ir = SystemVerilogParser().parse(Path("m.sv"), text)
    [ref] = [r for r in ir.unresolved_refs if r.edge_kind is EdgeKind.CONNECTS]
    assert ref.attrs.get("expr_facts") == facts


# -- update of a database built before --------------------------------------------------


@pytest.mark.parametrize("edited", [False, True], ids=["no_change", "edit"])
def test_update_parses_an_older_database_again_once(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, edited: bool
) -> None:
    for name in ("cells.sv", "forms.sv", "top.vhd"):
        shutil.copy(fixtures_dir / _DIR / name, tmp_path)
    with monkeypatch.context() as patched:
        patched.setattr(_Walker, "_connection_facts", lambda *_args: {})
        run_build(tmp_path)
    store = SqliteStore(default_db_path(tmp_path))
    store.delete_meta(PORT_EXPRESSIONS_META)
    if edited:
        (tmp_path / "other.sv").write_text("module other; endmodule\n")
    report = run_update(tmp_path)
    assert report.full_rebuild_reason is None
    why = {"forms.sv": "expression on a port not recorded"}
    assert report.reparsed == why | ({"other.sv": "added"} if edited else {})
    assert {row[3] for row in _rows(_payload(tmp_path))} == {
        "logic_before_sync",
        "n_flop/2",  # sync behind an inverter, apart from the gated one (#656)
        "no_synchronizer",
    }
    assert run_update(tmp_path).up_to_date


def test_an_older_database_without_expressions_is_up_to_date(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    for name in ("cells.sv", "top.vhd"):
        shutil.copy(fixtures_dir / _DIR / name, tmp_path)
    run_build(tmp_path)
    SqliteStore(default_db_path(tmp_path)).delete_meta(PORT_EXPRESSIONS_META)
    assert run_update(tmp_path).up_to_date
