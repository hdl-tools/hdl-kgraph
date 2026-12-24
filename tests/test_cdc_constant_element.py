"""One constant element of a wide register crosses: one bit (#548).

`assign w = q[1];` through two flops used to be judged by the width of `q`, a
false alarm. It is a synchronizer only if every read of `q` that reaches the
capture clock takes that one bit; whatever the graph cannot decide stays wide,
so most of the cases here are about what must *not* become synchronized.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.elements import bit_dimensions
from hdl_kgraph.parser import systemverilog
from hdl_kgraph.pipeline import (
    CDC_READING,
    CDC_READING_META,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "constant_element"
_ONE, _MANY = "n_flop", "multi_bit_n_flop"


def _kinds(root: Path, options: BuildOptions | None = None) -> dict[str, set[str]]:
    """``module -> synchronizer kinds`` (or the reason for none) of the crossings
    from its signals. Both builders must agree with the stored summary."""
    same_clock = options.same_clock if options is not None else []
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph, same_clock=same_clock)
    with store._connect() as conn:
        assert clock_summary_sql(conn, same_clock=same_clock) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    out: dict[str, set[str]] = {}
    for entry in payload["cdc_suspects"]:
        module = entry["signal_id"].rpartition(":")[2].partition(".")[0]
        sync = entry["synchronizer"]
        out.setdefault(module, set()).add(sync["kind"] if sync else entry["why"])
    return out


def _copy(fixtures_dir: Path, name: str, root: Path) -> None:
    source = fixtures_dir / _DIR / name
    for path in source.iterdir() if source.is_dir() else [source]:
        shutil.copy(path, root)


@pytest.mark.parametrize("defines", [{}, {"UNRELATED": ""}], ids=["no_defines", "defines"])
def test_one_bit_of_a_register_through_two_flops(
    tmp_path: Path, fixtures_dir: Path, defines: dict[str, str]
) -> None:
    _copy(fixtures_dir, "one_bit.sv", tmp_path)
    run_build(tmp_path, options=BuildOptions(defines=defines))
    kinds = _kinds(tmp_path)
    assert kinds == dict.fromkeys(kinds, {_ONE})
    assert set(kinds) == {
        "through_assign",
        "direct",
        "by_localparam",
        "by_parameter",
        "unpacked",
        "bit_of_an_element",
        "typed",
        "others_elsewhere",
        "same_element_twice",
    }


def test_more_than_one_bit_stays_wide(tmp_path: Path, fixtures_dir: Path) -> None:
    _copy(fixtures_dir, "wide.sv", tmp_path)
    run_build(tmp_path)
    kinds = _kinds(tmp_path)
    logic = {name: found - {_MANY} for name, found in kinds.items() if found != {_MANY}}
    assert logic == {
        # The second read is no synchronizer of its own.
        "second_through_logic": {"logic_before_sync"},
        "second_as_enable": {"logic_in_chain"},
        "second_by_variable": {"logic_in_chain"},
    }
    assert all(_MANY in found for found in kinds.values())
    assert len(kinds) == 13


def test_the_selected_branch_alone(tmp_path: Path, fixtures_dir: Path) -> None:
    """With a define, a skipped branch is not read, so its element is none."""
    _copy(fixtures_dir, "wide.sv", tmp_path)
    run_build(tmp_path, options=BuildOptions(defines={"UNRELATED": ""}))
    kinds = _kinds(tmp_path)
    assert kinds["second_of_a_skipped_branch"] == kinds["parameter_per_branch"] == {_ONE}
    run_build(tmp_path, options=BuildOptions(defines={"ELEMENT_DEBUG": ""}))
    kinds = _kinds(tmp_path)
    assert kinds["second_of_a_skipped_branch"] == {_MANY}
    assert kinds["parameter_per_branch"] == {_ONE}


def test_through_several_levels(tmp_path: Path, fixtures_dir: Path) -> None:
    _copy(fixtures_dir, "hier", tmp_path)
    run_build(tmp_path)
    assert set.union(*_kinds(tmp_path).values()) == {_ONE}


@pytest.mark.parametrize(
    "override",
    [
        "#(.K(2))",
        # By position it counts as unknown: a false alarm, as it is 1.
        "#(1)",
        "#(.K(d))",
    ],
)
def test_two_readers_that_pick_by_parameter(
    tmp_path: Path, fixtures_dir: Path, override: str
) -> None:
    _copy(fixtures_dir, "hier", tmp_path)
    mid = tmp_path / "mid.sv"
    mid.write_text(mid.read_text().replace("pick u_b", f"pick {override} u_b"))
    run_build(tmp_path)
    assert set.union(*_kinds(tmp_path).values()) == {_MANY}


def test_a_vhdl_register_read_in_systemverilog(tmp_path: Path, fixtures_dir: Path) -> None:
    _copy(fixtures_dir, "mixed", tmp_path)
    run_build(tmp_path)
    assert set.union(*_kinds(tmp_path).values()) == {_ONE}
    # A VHDL process does not say which element it reads.
    launch = tmp_path / "launch.vhd"
    text = launch.read_text().replace("\nbegin\n", "\n  signal t : std_logic;\nbegin\n", 1)
    second = (
        "  process (cb) begin\n    if rising_edge(cb) then t <= a_q(2); end if;\n  end process;\n"
    )
    launch.write_text(text.replace("  u_pick", second + "  u_pick"))
    run_build(tmp_path)
    kinds = set.union(*_kinds(tmp_path).values())
    assert _MANY in kinds
    assert _ONE not in kinds


def test_a_vhdl_process_reads_as_before(tmp_path: Path, fixtures_dir: Path) -> None:
    _copy(fixtures_dir, "vhdl.vhd", tmp_path)
    run_build(tmp_path)
    assert set.union(*_kinds(tmp_path).values()) == {"unknown"}


# -- what else reads the register -------------------------------------------------------

_REG = "logic [7:0] q; always_ff @(posedge ca) q <= d;"
_SYNC = "logic s, t; always_ff @(posedge cb) begin s <= w; t <= s; end"
_W = f"{_REG} wire w = q[1]; {_SYNC}"
#: Reads one bit of its port through two flops.
_KID = (
    "module kid #(parameter K = 1) (input clk, input [7:0] q, output logic o);"
    " logic s; always_ff @(posedge clk) begin s <= q[K]; o <= s; end endmodule\n"
)
_OTHER = _KID.replace("kid", "other").replace("q[K]", "q[2]")
_BYTE = "package p; typedef logic [7:0] b_t; endpackage\n"
_USE = "always_ff @(posedge ca) q <= d; wire w = q[1]; "


def _top(body: str, params: str = "") -> str:
    ports = "input ca, cb, cc, clk, input [7:0] d, input [2:0] i, output logic [7:0] o"
    return f"module top {params}({ports});\n{body}\nendmodule\n"


def _build(root: Path, text: str, options: BuildOptions | None = None) -> set[str]:
    (root / "t.sv").write_text(text)
    report = run_build(root, options=options or BuildOptions())
    assert report.parse_error_count == 0
    kinds = _kinds(root, options)
    return set.union(*kinds.values()) if kinds else set()


@pytest.mark.parametrize(
    "text",
    [
        _top(f"{_REG} logic w; always_comb w = q[1]; {_SYNC}"),
        _top(f"{_REG} wire v = q[1]; wire w; assign w = v; {_SYNC}"),
        _top(f"{_REG} wire w; buf b(w, q[1]); {_SYNC}"),
        _top(f"int q; {_USE}{_SYNC}"),
        _top(f"typedef logic b_t; b_t q [8]; always_ff @(posedge ca) q[i] <= d[0];"
             f" wire w = q[1]; {_SYNC}"),
        _BYTE + _top(f"p::b_t q; {_USE}{_SYNC}"),
        # A package's constant, by way of a localparam.
        "package p; localparam K = 1; endpackage\n"
        + _top(f"import p::*; localparam J = K; {_REG} wire w = q[J]; {_SYNC}"),
        _KID + _top(f"{_REG} kid #(.K(2)) a(.clk(cb), .q, .o(o[0]));"
                    " kid #(.K(2)) b(.clk(cb), .q(q), .o(o[1]));"),
        # Its other bits go to ports the graph follows, into other clocks.
        _KID + _top(f"{_W} kid a(.clk(cc), .q(~q), .o(o[0]));"),
        _OTHER + _top(f"{_W} other a(.clk(ca), .q(q), .o(o[0]));"),
        _top(f"{_W} always_ff @(posedge ca) o[0] <= q[i];"),
    ],
    ids=["always_comb", "two_assigns", "buf", "int", "typedef_array", "typedef_scoped",
         "package_constant", "same_override", "expression_elsewhere", "port_elsewhere",
         "own_clock"],
)  # fmt: skip
def test_one_bit(tmp_path: Path, text: str) -> None:
    kinds = _build(tmp_path, text)
    assert _ONE in kinds
    assert _MANY not in kinds


@pytest.mark.parametrize(
    "text",
    [
        _top(f"{_REG} wire [1:0] w = {{q[1], q[3]}}; logic [1:0] s, t;"
             " always_ff @(posedge cb) begin s <= w; t <= s; end"),
        _top(f"{_REG} wire [1:0] w = q[1 +: 2]; logic [1:0] s, t;"
             " always_ff @(posedge cb) begin s <= w; t <= s; end"),
        _top(f"{_W} always_ff @(posedge cb) case (q[2]) 1: o[0] <= d[0]; endcase"),
        _top(f"{_W} always_ff @(posedge cb) o[0] <= d[q[2]];"),
        _top(f"{_W} always_ff @(posedge cb) o[q[2]] <= 1;"),
        _top(f"{_REG} logic s, t; always_ff @(posedge cb)"
             " begin s <= q[1]; t <= s; o[0] <= q.or(); end"),
        _top(f"{_W} always_ff @(posedge cb or negedge q[2])"
             " if (!q[2]) o[0] <= 0; else o[0] <= d[0];"),
        _top(f"{_W} wire rn = q[2] & d[0];"
             " always_ff @(posedge cb or negedge rn) if (!rn) o[0] <= 0; else o[0] <= d[0];"),
        _top(f"{_W} wire g = cb & q[2]; always_ff @(posedge g) o[0] <= d[0];"),
        _top(f"{_W} logic l; always_latch if (d[1]) l = q[2];"
             " always_ff @(posedge cb) o[0] <= l;"),
        _top(f"{_W} always_ff @(posedge cb or posedge cc) o[0] <= q[2];"),
        _top(f"{_W} function f(input x); return q[2] ^ x; endfunction"
             " always_ff @(posedge cb) o[0] <= f(d[0]);"),
        _top(f"{_W} task k; o[0] <= q[2]; endtask always_ff @(posedge cb) k();"),
        _top(f"{_W} task k(input x); o[0] <= x; endtask always_ff @(posedge cb) k(q[2]);"),
    ],
    ids=["concatenation", "part_select", "case_selector", "index", "target_index", "method",
         "async_reset", "async_reset_logic", "clock_gate", "latch", "two_clocks", "function",
         "task", "task_argument"],
)  # fmt: skip
def test_a_second_read_in_the_module(tmp_path: Path, text: str) -> None:
    kinds = _build(tmp_path, text)
    assert _MANY in kinds
    assert _ONE not in kinds


@pytest.mark.parametrize(
    "text",
    [
        _OTHER + _top(f"{_W} other a(.clk(cb), .q(q), .o(o[0]));"),
        _OTHER + _top(f"{_W} other a(.clk(cb), .q(~q), .o(o[0]));"),
        _KID + _top(f"{_W} kid a(.clk(cb), .q({{q[2], q[3], 6'd0}}), .o(o[0]));"),
        _KID + _top(f"{_REG} for (genvar g = 0; g < 4; g++) begin : b"
                    " kid #(.K(g)) k(.clk(cb), .q(q), .o(o[g])); end"),
        # defparam is not evaluated, so no parameter is certain.
        _KID + _top(f"{_REG} defparam a.K = 2; kid a(.clk(cb), .q(q), .o(o[0]));"
                    " kid b(.clk(cb), .q(q), .o(o[1]));"),
        # The same index of another range is another bit.
        _KID + _KID.replace("kid", "rev").replace("[7:0] q", "[0:7] q")
        + _top(f"{_REG} kid a(.clk(cb), .q(q), .o(o[0])); rev b(.clk(cb), .q(q), .o(o[1]));"),
        # Two bits of the register are one element of the port.
        _KID.replace("[7:0] q", "[3:0][1:0] q")
        + _top(f"{_REG} kid a(.clk(cb), .q(q), .o(o[0]));"),
        # Each element of the array takes its own part.
        _KID.replace("[7:0] q", "[1:0] q")
        + _top(f"{_REG} kid a [3:0] (.clk(cb), .q(q), .o(o[3:0]));"),
        _KID.replace("[7:0] q", "[W-1:0] q").replace("K = 1", "K = 1, W = $bits(int)")
        + _top(f"{_REG} kid a [3:0] (.clk(cb), .q(q), .o(o[3:0]));"),
    ],
    ids=["whole", "expression", "concatenation", "loop", "defparam", "other_range",
         "other_shape", "array", "array_of_unknown_width"],
)  # fmt: skip
def test_a_second_read_through_a_port(tmp_path: Path, text: str) -> None:
    kinds = _build(tmp_path, text)
    assert _MANY in kinds
    assert _ONE not in kinds


@pytest.mark.parametrize(
    "text",
    [
        _top(f"{_W} box u(.clk(cb), .d(q[2]), .o(o[0]));"),
        _top(f"{_W} box u(cb, q[2], o[0]);"),
        _top(f"{_W} box u(.*);"),
        _KID + _top(f"{_W} kid u(.clk(cb), .no_such_port(q[2]), .o(o[0]));"),
        _OTHER + _top(_W) + "bind top other u(.clk(cb), .q(q), .o());\n",
        _OTHER + _top(_W) + "bind top other u(.*);\n",
        _OTHER + _top(_W) + "module tb; bind top other u(.clk(cb), .q(q), .o()); endmodule\n",
        _OTHER + _top(_W) + "module tb; bind top other u(.*); endmodule\n",
        _top(_W) + "bind top box u(.*);\n",
    ],
    ids=["black_box", "by_position", "wildcard", "no_such_port", "bind", "bind_wildcard",
         "bind_in_a_module", "bind_wildcard_in_a_module", "bind_black_box"],
)  # fmt: skip
def test_a_reader_the_graph_does_not_follow(tmp_path: Path, text: str) -> None:
    assert _build(tmp_path, text) == {_MANY}


@pytest.mark.parametrize(
    "text",
    [
        _top(f"typedef logic [3:0][1:0] b_t; b_t q; {_USE}{_SYNC}"),
        _top(f"typedef logic [7:0] b_t; b_t q [4]; {_USE}{_SYNC}"),
        _top(f"typedef struct packed {{logic [7:0] a;}} b_t; b_t q; {_USE}{_SYNC}"),
        _top(f"import p::*; b_t q; {_USE}{_SYNC}"),
        # A typedef of that name, but not known to be the one.
        "package z; typedef logic [7:0] b_t; endpackage\n"
        + _top(f"import p::*; b_t q; {_USE}{_SYNC}"),
        _BYTE + "package z; typedef logic [3:0][1:0] b_t; endpackage\n"
        + _top(f"import z::*; b_t q; {_USE}{_SYNC}"),
        _BYTE + _top(f"b_t q; {_USE}{_SYNC}", "#(parameter type b_t = logic [3:0][1:0]) "),
        _BYTE + _top(f"b_t q; {_USE}{_SYNC}", "#(type b_t = logic [3:0][1:0]) "),
        _BYTE + _top(f"parameter type b_t = logic [3:0][1:0]; b_t q; {_USE}{_SYNC}"),
        _top(f"logic [7:0] q [$]; {_USE}{_SYNC}"),
        # Not even recorded before: a queue of single bits read as one bit.
        _top("logic q [$]; always_ff @(posedge ca) q[i] <= d[0]; wire [1:0] w = q[0:1];"
             " logic [1:0] s, t; always_ff @(posedge cb) begin s <= w; t <= s; end"),
        _top(f"\n`ifdef X\n logic [3:0][1:0] q;\n`else\n logic [7:0] q;\n`endif\n{_USE}{_SYNC}"),
        "module kid(input clk,\n`ifdef X\n input [3:0][1:0] q,\n`else\n input [7:0] q,\n`endif\n"
        " output logic o); logic s; always_ff @(posedge clk) begin s <= q[1]; o <= s; end"
        " endmodule\n" + _top(f"{_REG} kid a(.clk(cb), .q(q), .o(o[0]));"),
        "module kid(clk, q, o); input clk; output reg o;\n`ifdef X\n input [3:0][1:0] q;\n"
        "`else\n input [7:0] q;\n`endif\n reg s; always @(posedge clk) begin s <= q[1]; o <= s;"
        " end endmodule\n" + _top(f"{_REG} kid a(.clk(cb), .q(q), .o(o[0]));"),
        "module kid(clk, q, o); input clk; output reg o;\n`ifdef X\n input [3:0][1:0] q;\n"
        "`elsif Y\n input [7:0] q;\n`endif\n reg s; always @(posedge clk) begin s <= q[1]; o <= s;"
        " end endmodule\n" + _top(f"{_REG} kid a(.clk(cb), .q(q), .o(o[0]));"),
    ],
    ids=["two_dimensions", "array_of_vectors", "struct", "missing_package", "other_package",
         "two_packages", "type_parameter", "short_type_parameter", "body_type_parameter", "queue",
         "queue_of_bits",
         "declared_per_branch", "port_declared_per_branch", "non_ansi_port_per_branch",
         "port_of_skipped_branches"],
)  # fmt: skip
def test_an_element_not_known_to_be_one_bit(tmp_path: Path, text: str) -> None:
    kinds = _build(tmp_path, text)
    assert _MANY in kinds
    assert _ONE not in kinds


def test_two_clocks_declared_one(tmp_path: Path) -> None:
    """`[cdc] same_clock`: what goes to either of the two crosses together."""
    text = _top(f"{_W} logic a, b; always_ff @(posedge cc) begin a <= q[2]; b <= a; end")
    assert _build(tmp_path, text) == {_ONE}
    options = BuildOptions(same_clock=[["cb", "cc"]])
    assert _build(tmp_path, text, options) == {_MANY}


# -- what pass 1 records ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "elements"),
    [
        ("assign w = q[1];", {"q": ["1"]}),
        ("assign w = q[1][2] ^ r[3];", {"q": ["1", "2"], "r": ["3"]}),
        ("assign w = q[1] & q[1];", {"q": ["1"]}),
        ("assign w = q[1] & q[2];", None),
        ("assign w = q[1:0];", None),
        ("assign w = q[1 +: 2];", None),
        ("assign w = q[1][1:0];", None),
        ("assign w = q[1] & |q;", None),
        ("assign w = q;", None),
        ("always @(posedge c) for (int k = 0; k < 2; k++) w[k] <= q[k];", None),
    ],
)
def test_the_recorded_element(
    tmp_path: Path, body: str, elements: dict[str, list[str]] | None
) -> None:
    (tmp_path / "t.sv").write_text(f"module m;\n{body}\nendmodule\n")
    run_build(tmp_path)
    graph, _files, _meta = SqliteStore(default_db_path(tmp_path)).load()
    found = [
        data.get("attrs", {}).get("elements")
        for _id, data in graph.nodes(data=True)
        if data["kind"] == NodeKind.PROCESS
    ]
    assert found == [elements]


@pytest.mark.parametrize(
    ("type_text", "unpacked", "dims"),
    [
        ("", "", ([], "")),
        ("logic", "[4]", (["4"], "")),
        ("logic signed [7:0]", "", (["7:0"], "")),
        ("reg [A[1]-1:0]", "[0:3][2]", (["A[1]-1:0", "0:3", "2"], "")),
        ("int", "[2]", (["31:0", "2"], "")),
        ("p::b_t [1:0]", "", (["1:0"], "p::b_t")),
        ("struct packed { logic [7:0] a; }", "", None),
        ("enum logic [1:0] {A, B}", "", None),
    ],
)
def test_bit_dimensions(type_text: str, unpacked: str, dims: tuple[list[str], str] | None) -> None:
    assert bit_dimensions(type_text, unpacked) == dims


# -- update of a database built before --------------------------------------------------


def _build_before(root: Path, reading: str | None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Build *root* as a version before #548 did: no unit says which element
    a process reads."""
    with monkeypatch.context() as patched:
        patched.setattr(systemverilog._Walker, "_record_elements", lambda *_args: None)
        run_build(root)
    with closing(sqlite3.connect(default_db_path(root))) as conn, conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (CDC_READING_META,))
        if reading is not None:
            conn.execute("INSERT INTO meta VALUES (?, ?)", (CDC_READING_META, reading))


@pytest.mark.parametrize("reading", [None, "unpacked-dims", "through-pins"])
@pytest.mark.parametrize("edited", [False, True], ids=["no_change", "edit"])
def test_update_does_not_keep_an_older_verdict(
    tmp_path: Path,
    fixtures_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    reading: str | None,
    edited: bool,
) -> None:
    _copy(fixtures_dir, "hier", tmp_path)
    _build_before(tmp_path, reading, monkeypatch)
    assert set.union(*_kinds(tmp_path).values()) == {_MANY}
    if edited:
        with (tmp_path / "top.sv").open("a") as f:
            f.write("// edited\n")
    report = run_update(tmp_path)
    assert report.full_rebuild_reason == "database predates the elements a process reads"
    assert set.union(*_kinds(tmp_path).values()) == {_ONE}
    assert SqliteStore(default_db_path(tmp_path)).load_meta()[CDC_READING_META] == CDC_READING
    assert run_update(tmp_path).up_to_date


def test_a_database_without_a_wide_read_stays_up_to_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "t.sv").write_text(
        "module t(input c, input d, input [7:0] unread, output logic q [0:0]);\n"
        "always_ff @(posedge c) q[0] <= d;\nendmodule\n"
    )
    _build_before(tmp_path, None, monkeypatch)
    assert run_update(tmp_path).up_to_date
