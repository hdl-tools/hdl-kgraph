"""A crossing that only the compile of a skipped `ifdef branch has (#760).

An override that differs per branch gave a parameter the value of the compile without
defines only, so the bits that the other compile reads were not looked at, and nothing said so.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.positional import covers_every_compile
from hdl_kgraph.parser.preprocessor import BranchTest
from hdl_kgraph.pipeline import BuildOptions, default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql, reset_summary_sql


def _payload(root: Path, text: str, *defines: str, sdc: str = "") -> dict[str, Any]:
    """The clock summary of *text*. Both builders agree with the stored one."""
    root.mkdir(exist_ok=True)
    (root / "top.sv").write_text(text)
    if sdc:
        (root / "top.sdc").write_text(sdc)
    report = run_build(root, options=BuildOptions(defines=dict.fromkeys(defines)))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    store = SqliteStore(default_db_path(root))
    graph = store.load()[0]
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
        assert reset_summary_sql(conn) == summary.reset_summary(graph)
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _crosses(root: Path, text: str, *defines: str, sdc: str = "") -> bool:
    rows = _payload(root, text, *defines, sdc=sdc)["cdc_suspects"]
    return any(row["driver_domain"].endswith("ca") for row in rows)


def _either(with_x: str, without: str = "") -> str:
    middle = f"`else\n{without}\n" if without else ""
    return f"\n`ifdef X\n{with_x}\n{middle}`endif\n"


def _source(fixtures_dir: Path, overrides: str, head: str = "", before: str = "") -> str:
    text = (fixtures_dir / "cdc_override_branches" / "top.sv").read_text()
    start, end = text.index("  w #("), text.index(") u (")
    text = f"{text[:start]}{before}\n  w #({overrides}{text[end:]}"
    return text.replace("parameter I = 1", head or "parameter I = 1")


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / "cdc_override_branches" / "top.sv").read_text()
    assert _crosses(tmp_path / "none", text)
    assert _crosses(tmp_path / "x", text, "X")


@pytest.mark.parametrize(
    "overrides",
    [
        _either(".I(0)", ".I(1)"),
        _either(".I(1)", ".I(0)"),
        _either(".I(0)"),
        _either("0", "1"),
        "\n`ifndef X\n.I(1)\n`else\n.I(0)\n`endif\n",
        "\n`ifdef Y\n.I(1)\n`elsif X\n.I(0)\n`else\n.I(1)\n`endif\n",
        "\n`ifdef X\n`ifdef Y\n.I(1)\n`else\n.I(0)\n`endif\n`else\n.I(1)\n`endif\n",
    ],
)
def test_a_branch_reads_the_bit_of_the_other_clock(
    tmp_path: Path, fixtures_dir: Path, overrides: str
) -> None:
    text = _source(fixtures_dir, overrides)
    assert _crosses(tmp_path / "none", text)
    assert _crosses(tmp_path / "x", text, "X") or _crosses(tmp_path / "none", text, "Y")


@pytest.mark.parametrize(
    ("overrides", "head"),
    [
        (_either(".I(1)", ".I(1)"), "parameter I = 0"),
        (".I(1)", ""),
        ("", ""),
        (_either(".I(1)"), ""),
        ("\n`ifdef Y\n.I(1)\n`elsif X\n.I(1)\n`else\n.I(1)\n`endif\n", "parameter I = 0"),
        (_either("  .Z(1)", "  .Z(2)"), "parameter I = 1, Z = 0"),
    ],
)
def test_every_compile_reads_the_bit_of_its_own_clock(
    tmp_path: Path, fixtures_dir: Path, overrides: str, head: str
) -> None:
    assert not _crosses(tmp_path, _source(fixtures_dir, overrides, head))


def test_a_compile_without_an_override_has_the_default(tmp_path: Path, fixtures_dir: Path) -> None:
    """Without ``X`` the default reads the other clock; with it the override does not."""
    text = _source(fixtures_dir, _either(".I(1)"), "parameter I = 0")
    assert _crosses(tmp_path / "none", text)
    assert not _crosses(tmp_path / "x", text, "X")


@pytest.mark.parametrize("package", [False, True])
def test_a_constant_that_differs_per_branch(
    tmp_path: Path, fixtures_dir: Path, package: bool
) -> None:
    each = _either("  localparam K = 0;", "  localparam K = 1;")
    if package:
        text = f"package pk;{each}endpackage\n" + _source(fixtures_dir, ".I(pk::K)")
    else:
        text = _source(fixtures_dir, ".I(K)", before=each)
    assert _crosses(tmp_path / "none", text)
    assert _crosses(tmp_path / "x", text, "X")


def test_two_levels(tmp_path: Path, fixtures_dir: Path) -> None:
    text = _source(fixtures_dir, _either(".I(0)", ".I(1)")).replace("module w ", "module low ")
    text += (
        "module w #(parameter I = 1)(input logic c, input logic [1:0] d, output logic q);\n"
        "  low #(.I(I)) u (.c(c), .d(d), .q(q));\nendmodule\n"
    )
    assert _crosses(tmp_path / "none", text)
    assert _crosses(tmp_path / "x", text, "X")


_FORMS = {
    "slice": "always_ff @(posedge cb) o[1:0] <= w[K+:2];",
    "condition": "if (K == 0) begin : a always_ff @(posedge cb) o[0] <= w[0]; end\n"
    "  else begin : b always_ff @(posedge cb) o[0] <= w[3]; end",
    "loop": "for (genvar g = K; g < 4; g++) begin : l always_ff @(posedge cb) o[g] <= w[g]; end",
    "connection": "one u(cb, w[K], o[0]);",
    "logic": "logic t; assign t = w[K] & x[0]; always_ff @(posedge cb) o[0] <= t;",
    "written": "logic [3:0] t; always_ff @(posedge ca) t[K] <= x[0];\n"
    "  always_ff @(posedge cb) t[2] <= x[1];\n"
    "  one v(cb, x[2], t[1]); one u(cb, t[0], o[0]);",
    "written_by_an_instance": "logic [3:0] t; one v(ca, x[0], t[K]); one y(cb, x[1], t[2]);\n"
    "  one z(cb, x[1], t[0]); always_ff @(posedge cb) o[0] <= t[0];",
    "array": "one u[3:K](cb, w[3:K], o[3:K]);",
    "name": "for (genvar g = 0; g < 4; g++) begin : l logic r;\n"
    "  if (g < 2) always_ff @(posedge ca) r <= x[g]; else always_ff @(posedge cb) r <= x[g];\n"
    "  end always_ff @(posedge cb) o[0] <= l[K].r;",
}


@pytest.mark.parametrize("form", _FORMS)
def test_forms_of_the_select(tmp_path: Path, form: str) -> None:
    """With ``X`` the parameter is 0, a bit of ``ca``, without it 2, one of ``cb``."""
    text = (
        "module one(input logic c, d, output logic q);\n"
        "  always_ff @(posedge c) q <= d;\nendmodule\n"
        "module rx #(parameter K = 2)(input logic ca, cb, input logic [3:0] w, x,\n"
        f"  output logic [3:0] o);\n  {_FORMS[form]}\nendmodule\n"
        "module top(input logic ca, cb, input logic [3:0] d, x, output logic [3:0] o);\n"
        "  logic [3:0] w;\n  always_ff @(posedge ca) w[1:0] <= d[1:0];\n"
        "  always_ff @(posedge cb) w[3:2] <= d[3:2];\n"
        f"  rx #({_either('.K(0)', '.K(2)')}) u (.ca, .cb, .w, .x, .o);\nendmodule\n"
    )
    assert _crosses(tmp_path / "x", text, "X")
    assert _crosses(tmp_path / "none", text)


@pytest.mark.parametrize("declared", ["override", "parameter", "localparam"])
@pytest.mark.parametrize("bits", [(1, 0), (0, 1)])
def test_an_element_of_an_instance_array_by_name(
    tmp_path: Path, declared: str, bits: tuple[int, int]
) -> None:
    """``s[K].r`` names the register of another clock in one of the compiles."""
    each = {
        "override": ("parameter K = 0", "", _either(f".K({bits[0]})", f".K({bits[1]})")),
        "parameter": (_either(f"parameter K = {bits[0]}", f"parameter K = {bits[1]}"), "", ""),
        "localparam": (
            "parameter Z = 0",
            _either(f"localparam K = {bits[0]};", f"localparam K = {bits[1]};"),
            "",
        ),
    }[declared]
    text = (
        "module src(input logic c, x); logic r; always_ff @(posedge c) r <= x; endmodule\n"
        f"module rd #({each[0]})(input logic ca, cb, input logic [1:0] x, output logic o);\n"
        f"  {each[1]}\n  logic [1:0] cc; assign cc = {{ca, cb}};\n"
        "  src s[1:0](cc, x); always_ff @(posedge cb) o <= s[K].r;\nendmodule\n"
        "module top(input logic ca, cb, input logic [1:0] x, output logic o);\n"
        f"  rd #({each[2]}) m(ca, cb, x, o);\nendmodule\n"
    )
    assert _crosses(tmp_path / "none", text)
    assert _crosses(tmp_path / "x", text, *(["X"] if bits[0] else []))


@pytest.mark.parametrize(
    ("body", "cell"),
    [
        ("one u[K:0](cb, w[K:0], o[K:0]);", "m/u[0]"),
        ("for (genvar g = 0; g <= K; g++) begin : l one u(cb, w[g], o[g]); end", "m/l[0].u"),
    ],
)
def test_a_false_path_to_an_element_that_is_all_in_one_compile_only(
    tmp_path: Path, body: str, cell: str
) -> None:
    text = (
        "module one(input logic c, d, output logic q); logic r;\n"
        "  always_ff @(posedge c) r <= d; assign q = r;\nendmodule\n"
        "module mid #(parameter K = 0)(input logic ca, cb, input logic [3:0] w,\n"
        f"  output logic [3:0] o);\n  {body}\nendmodule\n"
        "module top(input logic ca, cb, input logic [3:0] d, output logic [3:0] o);\n"
        "  logic [3:0] w; always_ff @(posedge ca) w <= d;\n"
        f"  mid #({_either('.K(1)', '.K(0)')}) m(ca, cb, w, o);\nendmodule\n"
    )
    sdc = f"set_false_path -to [get_cells {{{cell}}}]\n"
    assert _crosses(tmp_path / "none", text, sdc=sdc)
    assert _crosses(tmp_path / "x", text, "X", sdc=sdc)
    same = text.replace(".K(1)", ".K(0)")
    assert not _crosses(tmp_path / "same", same, sdc=sdc)


def test_the_kind_is_that_of_the_compile_without_defines(tmp_path: Path) -> None:
    """Each compile takes one bit through the synchronizer (#539)."""
    text = (
        "module sy #(parameter K = 2)(input logic c, input logic [3:0] d, output logic q);\n"
        "  logic s; always_ff @(posedge c) begin s <= d[K]; q <= s; end\nendmodule\n"
        "module top(input logic ca, cb, input logic [3:0] d, output logic q);\n"
        "  logic [3:0] w; always_ff @(posedge ca) w <= d;\n"
        f"  sy #({_either('.K(0)', '.K(3)')}) u (cb, w, q);\nendmodule\n"
    )
    (row,) = _payload(tmp_path, text)["cdc_suspects"]
    assert row["synchronizer"]["kind"] == "n_flop"


def test_covers_every_compile() -> None:
    x, not_x = BranchTest("X", True, False), BranchTest("X", False, False)
    y, not_y = BranchTest("Y", True, False), BranchTest("Y", False, False)
    assert covers_every_compile([()])
    assert covers_every_compile([(x,), (not_x,)])
    assert covers_every_compile([(x,), (not_x, y), (not_x, not_y)])
    assert not covers_every_compile([])
    assert not covers_every_compile([(x,)])
    assert not covers_every_compile([(x,), (y,)])
    assert not covers_every_compile([(x, y), (not_x,)])
    # A branch of code that is decided, which this compile reads or not.
    assert covers_every_compile([(BranchTest("", True, True),)])
    assert not covers_every_compile([(BranchTest("", True, False),)])
    many = [BranchTest(f"M{n}", True, False) for n in range(7)]
    assert not covers_every_compile([(test,) for test in many] + [(x,), (not_x,)])


@pytest.mark.parametrize(
    "body",
    [
        "one a(ca, x[0], t[K]); one b(cb, x[1], t[3-K]);",
        "always_ff @(posedge ca) t[K] <= x[0]; always_ff @(posedge cb) t[3-K] <= x[1];",
        "assign t[K] = w[0]; assign t[3-K] = v[0];",
    ],
    ids=["instance", "process", "assign"],
)
@pytest.mark.parametrize("instances", [False, True])
def test_a_bit_that_only_one_value_writes_keeps_its_row(
    tmp_path: Path, body: str, instances: bool
) -> None:
    """With ``K = 3`` nothing in the graph writes ``t[1]``, so its rows stay, as in a
    design with that value only. That ``K = 2`` writes it is no reason to drop them."""
    text = (
        "module one(input logic c, d, output logic q);\n"
        "  always_ff @(posedge c) q <= d;\nendmodule\n"
        "module rx #(parameter K = 2)(input logic ca, cb, input logic [3:0] x, output logic o);\n"
        "  logic [3:0] t, w, v; always_ff @(posedge ca) w <= x; always_ff @(posedge cb) v <= x;\n"
        f"  {body}\n  one e(cb, t[1], o);\nendmodule\n"
        "module top(input logic ca, cb, input logic [3:0] x, output logic [1:0] o);\n"
    )
    three, two = (f"  rx #(.K({k})) u{k}(ca, cb, x, o[{k - 2}]);\n" for k in (3, 2))
    assert _crosses(tmp_path / "three", f"{text}{three}endmodule\n")
    assert not _crosses(tmp_path / "two", f"{text}{two}endmodule\n")
    both = three + two if instances else _either(three, two)
    assert _crosses(tmp_path / "both", f"{text}{both}endmodule\n")
