"""A ``set_case_analysis`` holds for the instances on the tied net only (#657).

A module has one node per port, so a net tied at one instance was one net with
what the other instances connect there, and their crossings were hidden, too. A
tie on an input pin also held for the net in front of the pin.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_FIXTURE = "cdc_tie_instances"
_CLOCKS = (
    "create_clock -name A -period 5 [get_ports ca]\ncreate_clock -name B -period 7 [get_ports cb]\n"
)
_U2 = "bf u2(.i(b_q), .o(w2));"
_X2 = "mx x2(.a(c_q), .b(e), .s(sel), .o(m2));"
_MID = "module mid(input logic i, output logic o);\n  bf b(.i(i), .o(o));\nendmodule\n"
_TWO = (
    "module two(input logic i, j, output logic o, p);\n"
    "  bf b(.i(i), .o(o));\n  bf c(.i(j), .o(p));\nendmodule\n"
)
#: The crossings without a tie (:func:`_listed`).
_ALL = {"0", "1", "2", "3", "v", "w"}


def _payload(root: Path, options: BuildOptions) -> dict[str, Any]:
    """The stored payload, on which both builders agree."""
    store = SqliteStore(default_db_path(root))
    payload: dict[str, Any] = summary.clock_summary(store.load()[0], (), options.static)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _build(
    root: Path, text: str, *ties: str, static: tuple[str, ...] = (), name: str = "top.sv"
) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(exist_ok=True)
    (root / name).write_text(text)
    (root / "c.sdc").write_text(_CLOCKS + "".join(f"set_case_analysis {t}\n" for t in ties))
    options = BuildOptions(static=list(static))
    report = run_build(root, options=options)
    assert report.parse_error_count == 0
    return _payload(root, options), report.warnings


def _text(fixtures_dir: Path, *edits: tuple[str, str], name: str = "top.sv") -> str:
    text = (fixtures_dir / _FIXTURE / name).read_text()
    for old, new in edits:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text


def _listed(root: Path, payload: dict[str, Any]) -> set[str]:
    """The bit of `q` each crossing ends in, or the instance of `ff`."""
    out: set[str] = set()
    for row in payload["cdc_suspects"]:
        line = int(re.split(r"[@:]", row["reader_id"].split("process:")[-1])[1])
        (file,) = root.glob("top.*v*")
        found = re.search(r"\bq\[?(\d)\]? <=", file.read_text().splitlines()[line - 1])
        if found:
            out.add(found[1])
        else:
            # A row that names no instance stands for all of them.
            paths = row.get("instances") or [row.get("reader_instance") or "top.v top.w"]
            out |= set(re.findall(r"top\.(\w)", " ".join(paths)))
    return out


@pytest.mark.parametrize(
    ("tie", "hidden"),
    [
        ("0 [get_nets a_q]", {"0"}),
        ("0 [get_pins u1/i]", {"0"}),
        ("0 [get_nets u1/i]", {"0"}),
        ("0 [get_ports scan]", {"2"}),
        ("1 [get_ports scan]", set()),
        ("0 [get_pins x1/s]", {"2"}),
        ("0 [get_pins v/en]", {"v"}),
        ("0 [get_pins w/en]", {"w"}),
        ("0 [get_nets e]", {"v", "w"}),
        # A flop that reads the tied net itself is still a crossing (#222).
        ("0 [get_nets w1]", set()),
        ("0 [get_pins u1/o]", set()),
    ],
)
def test_the_other_instances_keep_their_crossings(
    tmp_path: Path, fixtures_dir: Path, tie: str, hidden: set[str]
) -> None:
    payload, warnings = _build(tmp_path, _text(fixtures_dir), tie)
    assert _listed(tmp_path, payload) == _ALL - hidden and warnings == []
    assert ("static_suppressed_count" in payload) == bool(hidden)
    assert payload["static_net_count"] == 1


@pytest.mark.parametrize(
    ("name", "hidden"), [("a_q", {"0"}), ("u1/i", {"0"}), ("scan", {"2"}), ("v/en", {"v", "w"})]
)
def test_a_configured_tie(tmp_path: Path, fixtures_dir: Path, name: str, hidden: set[str]) -> None:
    """``[cdc] static`` is ``set_case_analysis 0 [get_nets ...]``: the whole net."""
    payload, _w = _build(tmp_path / "config", _text(fixtures_dir), static=(name,))
    assert _listed(tmp_path / "config", payload) == _ALL - hidden
    assert payload == _build(tmp_path / "sdc", _text(fixtures_dir), f"0 [get_nets {name}]")[0]


@pytest.mark.parametrize(
    ("edits", "more", "tie", "hidden"),
    [
        ([(_U2, "mid u2(.i(b_q), .o(w2));")], _MID, "0 [get_nets a_q]", {"0"}),
        ([(_U2, "mid u2(.i(b_q), .o(w2));")], _MID, "0 [get_nets b_q]", {"1"}),
        ([(_U2, "mid u2(.i(b_q), .o(w2));")], _MID, "0 [get_pins u2/b/i]", {"1"}),
        (
            [("bf u1(.i(a_q), .o(w1));", ""), (_U2, "two u(.i(a_q), .j(b_q), .o(w1), .p(w2));")],
            _TWO,
            "0 [get_nets a_q]",
            {"0"},
        ),
        (
            [("bf u1(.i(a_q), .o(w1));", ""), (_U2, "two u(.i(a_q), .j(b_q), .o(w1), .p(w2));")],
            _TWO,
            "0 [get_pins u/j]",
            {"1"},
        ),
        (
            [(_U2, f"for (genvar j = 0; j < 1; j++) begin : g\n    {_U2}\n  end")],
            "",
            "0 [get_nets a_q]",
            {"0"},
        ),
        ([(_U2, "bf u2(.i(b_q & e), .o(w2));")], "", "0 [get_nets a_q]", {"0"}),
        ([(_U2, "bf u2(.i(~b_q), .o(w2));")], "", "0 [get_nets a_q]", {"0"}),
        # What the select of the other multiplexer is on, or whether at all.
        ([(_X2, _X2.replace("(sel)", "(1'b1)"))], "", "0 [get_ports scan]", {"2"}),
        ([(_X2, _X2.replace("(sel)", "()"))], "", "0 [get_ports scan]", {"2"}),
        ([(_X2, _X2.replace("(sel)", "(~scan)"))], "", "0 [get_ports scan]", {"2"}),
        ([(_X2, _X2.replace("(sel)", "(scan)"))], "", "0 [get_ports scan]", {"2", "3"}),
        ([(_X2, _X2.replace("(sel)", "(scan)"))], "", "0 [get_pins x1/s]", {"2"}),
        # The enable in front of the pin, read by the unit itself.
        ([("q[1] <= w2", "if (e) q[1] <= w2")], "", "0 [get_pins v/en]", {"v"}),
    ],
)
def test_other_forms(
    tmp_path: Path,
    fixtures_dir: Path,
    edits: list[tuple[str, str]],
    more: str,
    tie: str,
    hidden: set[str],
) -> None:
    payload, warnings = _build(tmp_path, _text(fixtures_dir, *edits) + more, tie)
    assert _listed(tmp_path, payload) == _ALL - hidden and warnings == []


def test_two_levels_below_a_pin(tmp_path: Path, fixtures_dir: Path) -> None:
    """The tie follows the pin into the module, where it is the enable of `f`."""
    text = _text(fixtures_dir, ("ff v(.c(cb)", "wrap v(.c(cb)"), ("ff w(.c(cb)", "wrap w(.c(cb)"))
    text += (
        "module wrap(input logic c, d, en, output logic q);\n"
        "  ff f(.c(c), .d(d), .en(en), .q(q));\nendmodule\n"
    )
    payload, _w = _build(tmp_path, text, "0 [get_pins v/en]")
    assert _listed(tmp_path, payload) == _ALL - {"v"}
    assert payload["static_suppressed_count"] == 1


@pytest.mark.parametrize(
    ("tie", "hidden"),
    [
        ("0 [get_nets a_q]", {"1"}),
        ("0 [get_nets b_q]", {"2"}),
        ("0 [get_pins u1/i]", {"1"}),
    ],
)
@pytest.mark.parametrize("nested", [False, True])
def test_in_vhdl(
    tmp_path: Path, fixtures_dir: Path, tie: str, hidden: set[str], nested: bool
) -> None:
    edits = [("u2 : entity work.bf", "u2 : entity work.mid")] if nested else []
    text = _text(fixtures_dir, *edits, name="top.vhd")
    if nested:
        text += (
            "library ieee;\nuse ieee.std_logic_1164.all;\n"
            "entity mid is\n  port (i : in std_logic; o : out std_logic);\nend entity;\n"
            "architecture rtl of mid is\nbegin\n"
            "  b : entity work.bf port map (i => i, o => o);\nend architecture;\n"
        )
    payload, _w = _build(tmp_path, text, tie, name="top.vhd")
    assert _listed(tmp_path, payload) == {"1", "2"} - hidden


@pytest.mark.parametrize("name", ["top.sv", "top.vhd"])
def test_a_pin_on_a_net_with_another_buffer(tmp_path: Path, fixtures_dir: Path, name: str) -> None:
    """Both instances of `bf` are on `a_q`, one of them tied behind its pin."""
    edit = ("i => b_q", "i => a_q") if name == "top.vhd" else (".i(b_q)", ".i(a_q)")
    text = _text(fixtures_dir, edit, name=name)
    listed = {}
    for tie in ("get_pins u1/i", "get_nets a_q"):
        root = tmp_path / tie.split()[1].replace("/", "_")
        payload, _w = _build(root, text, f"0 [{tie}]", name=name)
        listed[tie] = _listed(root, payload) - {"3", "v", "w"}
    if name == "top.vhd":
        assert listed == {"get_pins u1/i": {"2"}, "get_nets a_q": set()}
    else:
        assert listed == {"get_pins u1/i": {"1", "2"}, "get_nets a_q": {"2"}}


def test_all_ties_of_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    ties = ("0 [get_nets a_q]", "0 [get_ports scan]", "0 [get_pins v/en]")
    payload, _w = _build(tmp_path, _text(fixtures_dir), *ties)
    assert _listed(tmp_path, payload) == {"1", "3", "w"}
    assert payload["static_nets"] == ["top.a_q", "top.scan", "top.v.en"]


@pytest.mark.parametrize("tie", ["get_nets a_q", "get_pins u1/i"])
def test_past_the_limit_the_tie_does_not_hold(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, tie: str
) -> None:
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)
    payload, warnings = _build(tmp_path, _text(fixtures_dir), f"0 [{tie}]")
    name = tie.split()[1]
    assert "static_nets" not in payload and "static_suppressed_count" not in payload
    assert warnings == [
        f"SDC set_case_analysis target '{name}' (c.sdc:3) is one net with those of other "
        "instances, which are not analysed apart; it ties nothing"
    ]
    ((row),) = payload["unmatched_names"]
    assert row["not_apart"] is True
    _p, warnings = _build(tmp_path, _text(fixtures_dir), static=(name.replace("u1/i", "a_q"),))
    assert "are not analysed apart; it ties nothing" in warnings[0]


@pytest.mark.parametrize(
    ("tie", "count"),
    [("1 [get_pins v/rn]", 1), ("1 [get_nets r_q]", None), ("1 [get_nets d]", 1)],
)
def test_a_reset_pin(tmp_path: Path, fixtures_dir: Path, tie: str, count: int | None) -> None:
    """The reset crossing into the instance whose pin is not tied stays."""
    text = (
        "module fr(input logic c, d, rn, output logic q);\n"
        "  always_ff @(posedge c or negedge rn) if (!rn) q <= 0; else q <= d;\nendmodule\n"
        "module top(input logic ca, cb, d, e, output logic x, y);\n  logic r_q;\n"
        "  always_ff @(posedge ca) r_q <= d;\n"
        "  fr v(.c(cb), .d(e), .rn(r_q), .q(x));\n  fr w(.c(cb), .d(e), .rn(r_q), .q(y));\n"
        "endmodule\n"
    )
    payload, _w = _build(tmp_path, text, tie)
    rows = payload.get("rdc_crossings", [])
    assert sum(row["flop_count"] for row in rows) == (count or 0)


@pytest.mark.parametrize(
    ("file", "old", "new", "before", "after"),
    [
        ("c.sdc", "[get_nets a_q]", "[get_nets b_q]", {"0"}, {"1"}),
        ("c.sdc", "[get_nets a_q]", "[get_pins v/en]", {"0"}, {"v"}),
        ("top.sv", ".i(b_q)", ".i(a_q)", {"0"}, {"0", "1"}),
        ("top.sv", "bf u2", "mid u2", {"0"}, {"0"}),
    ],
)
def test_update_is_build(
    tmp_path: Path,
    fixtures_dir: Path,
    file: str,
    old: str,
    new: str,
    before: set[str],
    after: set[str],
) -> None:
    options = BuildOptions()
    payload, _w = _build(tmp_path, _text(fixtures_dir) + _MID, "0 [get_nets a_q]")
    assert _listed(tmp_path, payload) == _ALL - before
    path = tmp_path / file
    path.write_text(path.read_text().replace(old, new))
    run_update(tmp_path)
    updated = _payload(tmp_path, options)
    assert _listed(tmp_path, updated) == _ALL - after
    run_build(tmp_path)
    assert _payload(tmp_path, options) == updated


# -- with the names and paths of #481 and #480 -------------------------------


@pytest.mark.parametrize(
    ("words", "hidden"),
    [
        ("{a_q}", {"0"}),
        ('"a_q"', {"0"}),
        ("[list a_q]", {"0"}),
        ("{u1/i}", {"0"}),
        ("{u1:i}", {"0"}),
        ("[list u1/i]", {"0"}),
        ("[list u1/i v/en]", {"0", "v"}),
        ("{a_q v/en}", {"0", "v"}),
        ("[list [get_nets a_q] x1/s]", {"0", "2"}),
        ("{u1/i u2/i}", {"0", "1"}),
    ],
)
def test_a_name_in_braces_quotes_or_a_list(
    tmp_path: Path, fixtures_dir: Path, words: str, hidden: set[str]
) -> None:
    payload, warnings = _build(tmp_path, _text(fixtures_dir), f"0 {words}")
    assert _listed(tmp_path, payload) == _ALL - hidden and warnings == []


@pytest.mark.parametrize(
    ("words", "hidden"),
    [
        ("v_q\\[0\\]", {"0"}),
        ("{v_q[0]}", {"0"}),
        ("{v_q\\[0\\]}", {"0"}),
        ('"v_q\\[0\\]"', {"0"}),
        ("[list v_q\\[0\\]]", {"0"}),
        ("[list {v_q\\[0\\]} v/en]", {"0", "v"}),
        ("[list v_q\\[0\\] u2/i]", {"0", "1"}),
        ("k\\[0\\].u1/i", {"0"}),
        ("[list k\\[0\\].u1/i]", {"0"}),
        ("{k\\[0\\]/u1/i}", {"0"}),
    ],
)
def test_a_name_with_escaped_brackets(
    tmp_path: Path, fixtures_dir: Path, words: str, hidden: set[str]
) -> None:
    """A bit of a vector that goes to one of the two buffers, and the pin of one
    in a generate loop."""
    text = _text(
        fixtures_dir,
        ("logic a_q, ", "logic [1:0] v_q; logic "),
        ("a_q <= d", "v_q[0] <= d"),
        (
            "bf u1(.i(a_q), .o(w1));",
            "for (genvar j = 0; j < 1; j++) begin : k\n    bf u1(.i(v_q[j]), .o(w1));\n  end",
        ),
    )
    payload, warnings = _build(tmp_path, text, f"0 {words}")
    assert _listed(tmp_path, payload) == _ALL - hidden and warnings == []


_COMPONENTS = "".join(
    f"  component {name} is port (i : in std_logic; o : out std_logic); end component;\n"
    for name in ("bf_c", "mid_c")
)
_VHDL_MID = (
    "library ieee;\nuse ieee.std_logic_1164.all;\n"
    "entity mid is\n  port (i : in std_logic; o : out std_logic);\nend entity;\n"
    f"architecture rtl of mid is\n{_COMPONENTS}begin\n"
    "  b : bf_c port map (i => i, o => o);\nend architecture;\n"
)


def _configuration(entity: str, *bindings: str) -> str:
    rules = "".join(f"    for {b}(rtl); end for;\n" for b in bindings)
    return f"configuration c_{entity} of {entity} is\n  for rtl\n{rules}  end for;\nend;\n"


@pytest.mark.parametrize(
    ("words", "hidden"),
    [
        ("[get_nets a_q]", {"1"}),
        ("[get_pins u1/i]", {"1"}),
        ("{u1:i}", {"1"}),
        ("[list u1/i]", {"1"}),
        ("[get_nets u1_i]", {"1"}),
        ("{b_q}", {"2"}),
        ("[get_pins u2/i]", {"2"}),
        ("{u2:i}", {"2"}),
        ("{u1/i u2/i}", {"1", "2"}),
        ("{u1/o}", set()),
    ],
)
@pytest.mark.parametrize("bound", ["both", "u1", "u2", "nested"])
def test_a_component_that_a_configuration_binds(
    tmp_path: Path, fixtures_dir: Path, words: str, hidden: set[str], bound: str
) -> None:
    """One of two instances of `bf`, bound to it by a configuration, and the other
    one, too, or not; with `nested` the other is one level down, twice bound."""
    edits = [("  signal a_q", f"{_COMPONENTS}  signal a_q")]
    if bound != "u2":
        edits.append(("u1 : entity work.bf", "u1 : bf_c"))
    if bound != "u1":
        edits.append(("u2 : entity work.bf", f"u2 : {'mid_c' if bound == 'nested' else 'bf_c'}"))
    text = _text(fixtures_dir, *edits, name="top.vhd")
    rules = ["all : bf_c use entity work.bf"]
    if bound == "nested":
        rules.append("u2 : mid_c use entity work.mid")
        text += _VHDL_MID + _configuration("mid", rules[0])
    text += _configuration("top", *rules)
    payload, warnings = _build(tmp_path, text, f"0 {words}", name="top.vhd")
    assert _listed(tmp_path, payload) == {"1", "2"} - hidden and warnings == []


@pytest.mark.parametrize("words", ["[get_pins u2/b/i]", "{u2:b:i}", "[get_nets u2_b_i]"])
def test_a_path_through_two_bound_components(
    tmp_path: Path, fixtures_dir: Path, words: str
) -> None:
    edits = [
        ("  signal a_q", f"{_COMPONENTS}  signal a_q"),
        ("u1 : entity work.bf", "u1 : mid_c"),
        ("u2 : entity work.bf", "u2 : mid_c"),
    ]
    text = _text(fixtures_dir, *edits, name="top.vhd") + _VHDL_MID
    text += _configuration("mid", "all : bf_c use entity work.bf")
    text += _configuration("top", "all : mid_c use entity work.mid")
    payload, warnings = _build(tmp_path, text, f"0 {words}", name="top.vhd")
    assert _listed(tmp_path, payload) == {"1"} and warnings == []


def test_update_is_build_when_a_configuration_binds_another_entity(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """`u1` is then no `bf` any more, and the tie on its pin is on the other entity."""
    text = _text(
        fixtures_dir,
        ("  signal a_q", f"{_COMPONENTS}  signal a_q"),
        ("u1 : entity work.bf", "u1 : bf_c"),
        name="top.vhd",
    )
    text += text[: text.index("library ieee;", 60)].replace("bf", "bg")
    text += _configuration("top", "u1 : bf_c use entity work.bf")
    payload, _w = _build(tmp_path, text, "0 {u1:i}", name="top.vhd")
    assert _listed(tmp_path, payload) == {"2"}
    path = tmp_path / "top.vhd"
    path.write_text(path.read_text().replace("use entity work.bf(", "use entity work.bg("))
    run_update(tmp_path)
    updated = _payload(tmp_path, BuildOptions())
    assert _listed(tmp_path, updated) == {"2"}
    run_build(tmp_path)
    assert _payload(tmp_path, BuildOptions()) == updated


_TWO_STEPS = """
module fe(input logic c, d, en, output logic q);
  always_ff @(posedge c) if (en) q <= d;
endmodule
module blk(input logic c, d, en, output logic q);
  fe v(.c(c), .d(d), .en(en), .q(q));
endmodule
module top(input logic ca, cb, d, e, e2, output logic [1:0] q);
  logic s_q;
  always_ff @(posedge ca) s_q <= d;
  blk m1(.c(cb), .d(s_q), .en(e), .q(q[0]));
  blk m2(.c(cb), .d(s_q), .en(EN2), .q(q[1]));
endmodule
"""


@pytest.mark.parametrize(
    ("name", "left"),
    [
        ("m1/v/en", {"m2"}),
        ("m1.v.en", {"m2"}),
        ("m1/*/en", {"m2"}),
        ("m2/v/en", {"m1"}),
        ("m*/v/en", set()),
        ("m3/v/en", {"m1", "m2"}),
    ],
)
@pytest.mark.parametrize("one_net", [False, True])
def test_a_configured_path_through_two_instances(
    tmp_path: Path, name: str, left: set[str], one_net: bool
) -> None:
    """``[cdc] static`` ties the copy its path names, not every one. It names a net
    as ``get_nets`` does: with one enable net for both, the tie is on both."""
    text = _TWO_STEPS.replace("EN2", "e" if one_net else "e2")
    payload, warnings = _build(tmp_path, text, static=(name,))
    listed: set[str] = set()
    for row in payload["cdc_suspects"]:
        # A row that names no instance stands for all of them.
        listed |= {p.split(".")[1] for p in row.get("instances") or ["top.m1", "top.m2"]}
    if name == "m3/v/en":
        (warning,) = warnings
        assert name in warning and "it ties nothing" in warning
        assert listed == left
    else:
        assert warnings == []
        assert listed == (set() if one_net else left)
