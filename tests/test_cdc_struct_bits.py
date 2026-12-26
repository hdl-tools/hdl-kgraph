"""The bits of a ``typedef struct`` in a copy or a concatenation (#765).

``assign w = {s, y.a, y.b};`` with a synchronized request ``s``: an enable ``w[1]`` is
``y.a``, no request, so what it guards has no synchronizer. It was a ``handshake``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.graph.layout import Layout
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_COPY = "  assign w = {s, y.a, y.b};\n"
_ENABLE = "if (w[1])"


def _payload(root: Path) -> dict[str, Any]:
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert json.dumps(clock_summary_sql(conn)) == json.dumps(payload)
    return payload


def _design(fixtures_dir: Path, copy: str, enable: str = "w[1]", declared: str = "") -> str:
    text = (fixtures_dir / "cdc_struct_bits" / "top.sv").read_text()
    assert _COPY in text and _ENABLE in text
    return text.replace(_COPY, f"  {declared}\n  {copy}\n").replace(_ENABLE, f"if ({enable})")


def _verdict(root: Path, text: str) -> str | None:
    """The synchronizer of the crossing on ``x``."""
    root.mkdir(exist_ok=True)
    (root / "top.sv").write_text(text)
    run_build(root)
    (row,) = [r for r in _payload(root)["cdc_suspects"] if r["signal_name"] == "x"]
    return (row["synchronizer"] or {}).get("kind")


@pytest.mark.parametrize(
    ("copy", "enables"),
    [
        ("assign w = {s, y.a, y.b};", {"w[2]": True, "w[1]": False, "w[0]": False}),
        ("assign w = {s, y};", {"w[2]": True, "w[1]": False, "w[0]": False}),
        ("assign w = {s, ~y};", {"w[2]": True, "w[1]": False}),
        ("assign w = {y, s};", {"w[2]": False, "w[1]": False, "w[0]": True}),
        ("always_comb w = {s, y.a, y.b};", {"w[2]": True, "w[1]": False}),
        ("copy u (.d({s, y}), .q(w));", {"w[2]": True, "w[1]": False}),
        ("assign w[2] = s; assign w[1] = y.a; assign w[0] = y.b;", {"w[2]": True, "w[1]": False}),
        # A synchronized request with a qualifier, as before.
        ("assign w = '0;", {"s & y.a": True, "y.a": False}),
        ("assign w[1] = s & y.a;", {"w[1]": True}),
    ],
)
def test_an_enable_is_the_part_that_it_reads(
    tmp_path: Path, fixtures_dir: Path, copy: str, enables: dict[str, bool]
) -> None:
    found = {
        enable: _verdict(tmp_path / str(n), _design(fixtures_dir, copy, enable))
        for n, enable in enumerate(enables)
    }
    assert found == {enable: "handshake" if safe else None for enable, safe in enables.items()}


@pytest.mark.parametrize(
    ("declared", "copy", "enables"),
    [
        ("pair_t z;", "assign z = {s, y.a};", {"z.a": True, "z.b": False}),
        ("pair_t z, t;", "assign z = {s, y.a}; assign t = z;", {"t.a": True, "t.b": False}),
        (
            "typedef struct packed {pair_t p; logic [1:0] v;} deep_t; deep_t z;",
            "assign z = {y.a, s, y.b, s};",
            {"z.p.a": False, "z.p.b": True, "z.v[1]": False, "z.v[0]": True},
        ),
        (
            "typedef struct packed {logic [0:1] v; pair_t [1:0] p;} deep_t; deep_t z;",
            "assign z = {s, y.a, y, y.a, s};",
            {"z.v[0]": True, "z.v[1]": False, "z.p[1].a": False, "z.p[0].b": True},
        ),
    ],
)
def test_the_members_have_the_places_of_the_type(
    tmp_path: Path, fixtures_dir: Path, declared: str, copy: str, enables: dict[str, bool]
) -> None:
    test_an_enable_is_the_part_that_it_reads(tmp_path, fixtures_dir, f"{declared} {copy}", enables)


@pytest.mark.parametrize(
    ("declared", "copy"),
    [
        ("union packed {logic [1:0] v; pair_t p;} z; assign z.v = y;", "assign w = {s, z.p};"),
        ("other_pkg::pair_t z; assign z = y;", "assign w = {s, z};"),
    ],
)
def test_a_width_that_is_not_known_makes_every_part_count(
    tmp_path: Path, fixtures_dir: Path, declared: str, copy: str
) -> None:
    """``w[1]`` may be any part of the concatenation, so ``s`` alone does not do."""
    assert _verdict(tmp_path / "p", _design(fixtures_dir, copy, "w[1]", declared)) is None
    whole = _design(fixtures_dir, copy.replace("{s, z", "{s, s"), "w[1]", declared)
    assert _verdict(tmp_path / "s", whole.replace("s.p", "s")) == "handshake"


@pytest.mark.parametrize(
    ("copy", "enables"),
    [
        ("assign w = {s, 1'b1, y.b};", {"w[2]": True, "w[1]": False}),
        ("assign w = {s, 2'b10};", {"w[2]": True, "w[1]": False, "w[0]": False}),
        ("assign w = {1'b1, ~s, 1'b0};", {"w[2]": False, "w[1]": True, "w[0]": False}),
        ("always_comb w = {s, 1'b1, y.b};", {"w[2]": True, "w[1]": False}),
        ("copy u (.d({s, 1'b1, y.b}), .q(w));", {"w[2]": True, "w[1]": False}),
        (
            "logic [2:0] v; assign v = {1'b1, s, 1'b1}; assign w = {v[1:0], v[2]};",
            {"w[2]": True, "w[1]": False, "w[0]": False},
        ),
        ("assign w[2] = s; assign w[1] = 1'b1;", {"w[2]": True, "w[1]": False}),
        # A constant beside a request that the enable reads, too.
        ("assign w = {s, 1'b1, y.b};", {"w[2] & w[1]": True, "s & 1'b1": True, "1'b1": False}),
    ],
)
def test_a_constant_is_no_request(
    tmp_path: Path, fixtures_dir: Path, copy: str, enables: dict[str, bool]
) -> None:
    """A bit that is tied to a constant lets everything through (#786)."""
    test_an_enable_is_the_part_that_it_reads(tmp_path, fixtures_dir, copy, enables)


def test_update_sees_a_constant(tmp_path: Path, fixtures_dir: Path) -> None:
    for text, kind in (("{s, y.a, s}", "handshake"), ("{s, y.a, 1'b1}", None)):
        design = _design(fixtures_dir, f"assign w = {text};", "w[0]")
        if kind is None:
            (tmp_path / "top.sv").write_text(design)
            run_update(tmp_path)
            updated = json.dumps(_payload(tmp_path))
        assert _verdict(tmp_path, design) == kind
    assert json.dumps(_payload(tmp_path)) == updated


def test_update_sees_another_type(tmp_path: Path, fixtures_dir: Path) -> None:
    """The order of the members decides which bit is which."""
    text = _design(fixtures_dir, "pair_t z; assign z = {s, y.a};", "z.a")
    package, _end, rest = text.partition("endpackage\n")
    (tmp_path / "kinds.sv").write_text(package + _end)
    assert _verdict(tmp_path, rest) == "handshake"
    (tmp_path / "kinds.sv").write_text(package.replace("logic a, b", "logic b, a") + _end)
    run_update(tmp_path)
    updated = _payload(tmp_path)
    run_build(tmp_path)
    assert json.dumps(_payload(tmp_path)) == json.dumps(updated)
    assert _verdict(tmp_path, rest) is None


def test_the_bits_of_a_layout() -> None:
    pair = Layout((), (("b", Layout(())), ("a", Layout(((0, 2),)))))
    both = Layout(((1, 0),), pair.fields)
    assert (pair.width, both.width) == (4, 8)
    assert both.span([("", 1, 1), ("a", 0, 0), ("", 0, 0)]) == (7, 7)
    assert both.span([("", 0, 0), ("b", 0, 0)]) == (0, 0)
    assert both.span([("", 0, 1), ("b", 0, 0)]) is None  # not side by side
    assert both.span([("", 0, 0), ("c", 0, 0)]) is None
    for low in range(8):
        for high in range(low, 8):
            spans = [both.span(steps) for steps in both.parts(low, high)]
            bits = [n for span in spans if span for n in range(span[0], span[1] + 1)]
            assert sorted(bits) == list(range(low, high + 1))


_IN_PLACE = """module top(input logic ca, cb, i0, output logic o);
  {decls}
  always_ff @(posedge ca) s.x <= i0;
  always_ff @(posedge cb) s.y <= i0;
  {body}
endmodule
"""


@pytest.mark.parametrize(
    ("decls", "body", "same", "other"),
    [
        ("struct packed {logic y, x;} s, t;", "assign t = s;", "t.x", "t.y"),
        ("struct packed {logic y, x;} s; logic [1:0] w;", "assign w = s;", "w[0]", "w[1]"),
        ("struct packed {logic y; logic [2:0] x;} s, t;", "assign t = s;", "t.x[1]", "t.y"),
        (
            "struct packed {logic y, x;} s; struct packed {struct packed {logic b, a;} in;"
            " logic c;} t;",
            "assign t = {s, i0};",
            "t.in.a",
            "t.in.b",
        ),
    ],
)
def test_a_struct_without_a_typedef(
    tmp_path: Path, decls: str, body: str, same: str, other: str
) -> None:
    """Its members are told apart in a copy, as those of a ``typedef`` (#664)."""
    for n, (read, expected) in enumerate(((same, set()), (other, {"cb"}))):
        root = tmp_path / str(n)
        root.mkdir()
        text = _IN_PLACE.replace("{decls}", decls).replace("{body}", body)
        flop = f"always_ff @(posedge ca) o <= {read};\nendmodule"
        (root / "top.sv").write_text(text.replace("endmodule", flop))
        run_build(root)
        assert {row["driver_domain"] for row in _payload(root)["cdc_suspects"]} == expected, read


def test_a_union_without_a_typedef_stays_whole(tmp_path: Path) -> None:
    decls = "union packed {logic [1:0] x; logic [1:0] y;} s, t;"
    text = _IN_PLACE.replace("{decls}", decls).replace("{body}", "assign t = s;")
    flop = "always_ff @(posedge ca) o <= t.x[0];\nendmodule"
    (tmp_path / "top.sv").write_text(text.replace("endmodule", flop))
    run_build(tmp_path)
    assert {row["driver_domain"] for row in _payload(tmp_path)["cdc_suspects"]} == {"cb"}
