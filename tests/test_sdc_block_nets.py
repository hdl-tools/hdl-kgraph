"""An SDC name without a generate block names no net or register declared in one (#476).

``[get_nets u/a_q]`` stood for ``gg.a_q`` of ``u`` as well as for its own ``a_q``, so a
false path waived the crossings of both. Each net, and each process, now says in which
blocks it is, and a name that leaves the block out names what is outside any.
NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.clocks import _brace
from hdl_kgraph.merge import run_merge
from hdl_kgraph.pipeline import NET_SCOPES_META, default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CLOCKS = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""
#: The line of leaf's own ``a_q`` and of the one in its block ``gg``.
_OWN = {"top.sv": 3, "top.vhd": 10}
_BLOCK = {"top.sv": 7, "top.vhd": 15}


@pytest.fixture(params=["top.sv", "top.vhd"])
def design(request: pytest.FixtureRequest, fixtures_dir: Path) -> tuple[str, str]:
    return request.param, (fixtures_dir / "sdc_block_nets" / request.param).read_text()


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _build(root: Path, name: str, text: str, *lines: str) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)
    (root / "c.sdc").write_text(_CLOCKS + "".join(f"{line}\n" for line in lines))
    report = run_build(root)
    assert report.parse_error_count == 0
    return _payload(root), report.warnings


def _nets(rows: list[dict[str, Any]], copy: str = "") -> set[tuple[str, int]]:
    """The ``(name, line)`` of the nets of *rows*, of the copy ``u`` / ``v`` alone if given."""
    return {
        (row["signal_name"], row["line"])
        for row in rows
        if not copy or any(i.endswith(f".{copy}") for i in row.get("instances", ()))
    }


def _waived(payload: dict[str, Any], copy: str = "") -> set[tuple[str, int]]:
    return _nets(payload.get("cdc_suppressed", []), copy)


def _attrs(root: Path, kind: str) -> dict[str, dict[str, Any]]:
    graph = SqliteStore(default_db_path(root)).load()[0]
    return {
        str(n): data["attrs"] for n, data in graph.nodes(data=True) if data["kind"].value == kind
    }


# -- what is recorded --------------------------------------------------------


def test_a_net_says_in_which_blocks_it_is(tmp_path: Path, design: tuple[str, str]) -> None:
    name, text = design
    _build(tmp_path, name, text)
    found = {
        node.split(".")[-1]: (attrs.get("generate"), attrs.get("blocks"))
        for node, attrs in _attrs(tmp_path, "signal").items()
    }
    assert found["a_q"] == (None, None)
    assert found[f"a_q@{_BLOCK[name]}"] == (["gg"], [1])
    # Both arms of the `if` have one label, and a number each.
    assert found["if_q"] == (["arm"], [1])
    assert found["else_q"] == (["arm"], [2])
    assert found["loop_q"] == (["lp[]"], [3])
    assert found["nest_q"] == (["cs", "inner"], [4, 5])


def test_a_process_says_in_which_blocks_it_is(tmp_path: Path, design: tuple[str, str]) -> None:
    name, text = design
    _build(tmp_path, name, text)
    nets, processes = _attrs(tmp_path, "signal"), _attrs(tmp_path, "process")
    # One process drives each net, and one reads it, in the block of the net.
    for scope in {json.dumps([a.get("generate"), a.get("blocks")]) for a in nets.values()}:
        here = [
            n
            for n, a in processes.items()
            if json.dumps([a.get("generate"), a.get("blocks")]) == scope
        ]
        assert len(here) >= 2, scope


def test_an_unnamed_block_has_its_implicit_name(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / "sdc_block_nets" / "top.sv").read_text()
    _build(tmp_path, "top.sv", text)
    (attrs,) = (a for n, a in _attrs(tmp_path, "signal").items() if n.endswith("bare_q"))
    assert (attrs["generate"], attrs["implicit_blocks"]) == ([""], ["genblk4"])


def test_blocks_of_one_macro_line_are_told_apart(tmp_path: Path) -> None:
    text = (
        "`define TWO(n) if (1) begin : g``n logic x``n; end "
        "if (1) begin : h``n logic y``n; assign y``n = 0; end\n"
        "module top;\n  `TWO(1)\n  `TWO(2)\nendmodule\n"
    )
    _build(tmp_path, "top.sv", text)
    blocks = [tuple(a["blocks"]) for a in _attrs(tmp_path, "signal").values()]
    assert len(blocks) == len(set(blocks)) == 4


def test_ids_do_not_say_the_block(tmp_path: Path, design: tuple[str, str]) -> None:
    """`--db` users and saved queries name the nodes as before."""
    name, text = design
    _build(tmp_path, name, text)
    unit = "leaf" if name == "top.sv" else "rtl"
    ids = set(_attrs(tmp_path, "signal"))
    assert {
        f"{name}::signal:{unit}.a_q",
        f"{name}::signal:{unit}.a_q@{_BLOCK[name]}",
        f"{name}::signal:{unit}.b_q",
    } <= ids


# -- the net of that name outside the block ----------------------------------

_BARE = [
    "-through [get_nets u/{n}]",
    "-to [get_nets u/{n}]",
    "-through [get_pins u/{n}]",
    "-from [get_cells u/{n}_reg]",
    "-from [get_pins u/{n}_reg/Q]",
    "-from [get_pins u/{n}_reg/C]",
    "-through [get_nets {{u:{n}}}]",
    "-through [get_nets u_{n}]",
    "-from [get_cells u_{n}_reg]",
    "-through [get_nets u*/{n}]",
]


@pytest.mark.parametrize("line", _BARE)
def test_a_name_without_the_block_is_the_units_own(
    tmp_path: Path, design: tuple[str, str], line: str
) -> None:
    name, text = design
    payload, warnings = _build(tmp_path, name, text, "set_false_path " + line.format(n="a_q"))
    assert _waived(payload) == {("a_q", _OWN[name])}
    assert not _waived(payload, "v")
    assert ("a_q", _BLOCK[name]) in _nets(payload["cdc_suspects"], "u")
    assert not [w for w in warnings if "false_path" in w]


@pytest.mark.parametrize("line", _BARE)
def test_a_name_that_only_a_block_has_names_nothing(
    tmp_path: Path, design: tuple[str, str], line: str
) -> None:
    name, text = design
    payload, warnings = _build(tmp_path, name, text, "set_false_path " + line.format(n="b_q"))
    assert not _waived(payload)
    (row,) = payload["unmatched_names"]
    assert list(row)[-2:] == ["in_block", "in_block_names"]
    assert row["in_block"] == ["leaf.gg.b_q"]
    (full,) = row["in_block_names"]
    assert full.replace(":", "/").startswith("u/gg.b_q")
    (warning,) = (w for w in warnings if "false_path" in w)
    assert warning.endswith(
        "matches no net; it waives nothing; leaf.gg.b_q is declared in a generate block, "
        f"which a name without the block does not reach: write {_brace(full)}"
    )
    # The name it says is the one.
    option, query = line.split(" [")[0], line.split("[")[1].split(" ")[0]
    again = f"set_false_path {option} [{query} {{{full}}}]"
    payload, _warnings = _build(tmp_path / "again", name, text, again)
    assert {net for net, _line in _waived(payload, "u")} == {"b_q"}
    assert not _waived(payload, "v")
    assert "unmatched_names" not in payload


@pytest.mark.parametrize(
    "line", ["-through [get_nets u/*]", "-from [get_cells u/*_reg]", "-through [get_nets u/?_q]"]
)
def test_a_glob_does_not_reach_into_a_block(
    tmp_path: Path, design: tuple[str, str], line: str
) -> None:
    name, text = design
    payload, _warnings = _build(tmp_path, name, text, f"set_false_path {line}")
    assert _waived(payload) == {("a_q", _OWN[name])}


@pytest.mark.parametrize(
    "line", ["-through [get_nets -hierarchical {q}]", "-from [get_cells -hierarchical {q}_reg]"]
)
def test_hierarchical_does_not_reach_into_a_block(
    tmp_path: Path, design: tuple[str, str], line: str
) -> None:
    name, text = design
    payload, _w = _build(tmp_path / "a", name, text, "set_false_path " + line.format(q="a_q"))
    assert _waived(payload) == {("a_q", _OWN[name])}
    payload, _w = _build(tmp_path / "b", name, text, "set_false_path " + line.format(q="b_q"))
    assert not _waived(payload)
    assert payload["unmatched_names"][0]["in_block"] == ["leaf.gg.b_q"]


@pytest.mark.parametrize(
    ("net", "where"),
    [
        ("if_q", "kinds.arm.if_q"),
        ("else_q", "kinds.arm.else_q"),
        ("loop_q", "kinds.lp[*].loop_q"),
        ("nest_q", "kinds.cs.inner.nest_q"),
    ],
)
def test_each_kind_of_block(tmp_path: Path, design: tuple[str, str], net: str, where: str) -> None:
    name, text = design
    payload, _warnings = _build(tmp_path, name, text, f"set_false_path -through [get_nets k/{net}]")
    assert not _waived(payload)
    assert net in {row["signal_name"] for row in payload["cdc_suspects"]}
    assert payload["unmatched_names"][0]["in_block"] == [where]


def test_an_unnamed_block(tmp_path: Path, fixtures_dir: Path) -> None:
    text = (fixtures_dir / "sdc_block_nets" / "top.sv").read_text()
    payload, _warnings = _build(
        tmp_path, "top.sv", text, "set_false_path -from [get_cells k/bare_q_reg]"
    )
    assert not _waived(payload)
    assert payload["unmatched_names"][0]["in_block"] == ["kinds.genblk4.bare_q"]


def test_a_block_of_the_top_level(tmp_path: Path) -> None:
    text = """module top(input logic ca, cb, d, output logic q);
  if (1) begin : gg
    logic a;
    always_ff @(posedge ca) a <= d;
    always_ff @(posedge cb) q <= a;
  end
endmodule
"""
    for i, obj in enumerate(("[get_nets a]", "[get_cells a_reg]", "a")):
        payload, _w = _build(tmp_path / str(i), "top.sv", text, f"set_false_path -from {obj}")
        assert not _waived(payload)
        assert payload["cdc_suspect_count"] == 1
        assert payload["unmatched_names"][0]["in_block"] == ["top.gg.a"]


# -- clocks and ties ---------------------------------------------------------


def test_a_tie_without_the_block_ties_the_units_own(
    tmp_path: Path, design: tuple[str, str]
) -> None:
    name, text = design
    payload, _w = _build(tmp_path / "a", name, text, "set_case_analysis 0 [get_nets u/b_q]")
    (row,) = payload["unmatched_names"]
    assert (row["source"], row["in_block"]) == ("set_case_analysis", ["leaf.gg.b_q"])
    payload, _w = _build(tmp_path / "b", name, text, "set_case_analysis 0 [get_nets u/a_q]")
    assert "unmatched_names" not in payload


@pytest.mark.parametrize(
    ("line", "source"),
    [
        ("create_clock -name x -period 3 [get_nets u/b_q]", "sdc_clock"),
        ("create_clock -name x -period 3 [get_ports b_q]", "sdc_clock"),
        ("create_clock -name x -period 3 [get_pins u/b_q_reg/Q]", "sdc_clock"),
        (
            "create_generated_clock -name x -divide_by 2 -source [get_ports ca] [get_nets u/b_q]",
            "sdc_clock",
        ),
        (
            "create_generated_clock -name x -divide_by 2 -source [get_nets u/b_q] [get_ports cb]",
            "sdc_clock_source",
        ),
    ],
)
def test_a_clock_without_the_block_is_on_no_net(
    tmp_path: Path, design: tuple[str, str], line: str, source: str
) -> None:
    name, text = design
    payload, warnings = _build(tmp_path, name, text, line)
    row = next(r for r in payload["unmatched_names"] if r["source"] == source)
    assert row["in_block"] == ["leaf.gg.b_q"]
    # Not "write [get_nets ...]", which would not reach it either.
    assert "reason" not in row
    assert not [w for w in warnings if "[get_nets " in w.partition("write")[2]]


def test_the_source_of_a_clock_a_waiver_asks_for(tmp_path: Path, design: tuple[str, str]) -> None:
    """The entry of the generated clock names the ``-source`` object."""
    name, text = design
    payload, warnings = _build(
        tmp_path,
        name,
        text,
        "create_generated_clock -name x -divide_by 2 -source [get_nets u/b_q] [get_ports {d[7]}]",
        "set_false_path -from [get_clocks -include_generated_clocks a]",
    )
    row = next(r for r in payload["unmatched_names"] if r["source"] == "sdc_generated_clock")
    assert (row["object"], row["in_block"]) == ("u/b_q", ["leaf.gg.b_q"])
    assert any("-source object 'u/b_q' matches no net; leaf.gg.b_q is" in w for w in warnings)


# -- the hint ----------------------------------------------------------------


def test_the_hint_is_of_the_unit_the_path_reaches(tmp_path: Path, design: tuple[str, str]) -> None:
    name, text = design
    payload, _warnings = _build(
        tmp_path,
        name,
        text,
        "set_false_path -through [get_nets k/b_q]",  # leaf has it, kinds does not
        "set_false_path -through [get_nets u/nosuch]",
    )
    assert [r.get("in_block") for r in payload["unmatched_names"]] == [None, None]


def test_the_hint_lists_five(tmp_path: Path) -> None:
    blocks = "\n".join(f"  if (1) begin : g{i} logic x; end" for i in range(7))
    payload, warnings = _build(
        tmp_path,
        "top.sv",
        f"module top(input logic ca, cb);\n{blocks}\nendmodule\n",
        "set_false_path -through [get_nets x]",
    )
    (row,) = payload["unmatched_names"]
    assert row["in_block"] == [f"top.g{i}.x" for i in range(5)]
    assert row["in_block_count"] == row["in_block_name_count"] == 7
    assert row["in_block_names"] == ["g0.x", "g1.x", "g2.x"]
    assert any("top.g4.x, +2 more are declared in generate blocks" in w for w in warnings)


def test_query_cdc_says_the_block(tmp_path: Path, design: tuple[str, str]) -> None:
    name, text = design
    _build(tmp_path, name, text, "set_false_path -through [get_nets u/b_q]")
    result = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert result.exit_code == 0
    assert "u/b_q (set_false_path, c.sdc:3; leaf.gg.b_q is declared in a generate block" in (
        result.output
    )


# -- databases ---------------------------------------------------------------


def test_update_is_a_build_when_a_net_moves_into_a_block(
    tmp_path: Path, design: tuple[str, str]
) -> None:
    name, text = design
    inside = {
        "top.sv": ("  if (1) begin : gg\n    logic a_q;", "  if (1) begin : gg\n    logic c_q;"),
        "top.vhd": ("    signal a_q, b_q :", "    signal c_q, b_q :"),
    }[name]
    assert inside[0] in text
    line = "set_false_path -through [get_nets u/a_q]"
    before, _w = _build(tmp_path / "a", name, text.replace(*inside), line)
    (tmp_path / "a" / name).write_text(text)
    assert not run_update(tmp_path / "a").up_to_date
    after = _payload(tmp_path / "a")
    assert after != before
    assert after == _build(tmp_path / "b", name, text, line)[0]


def _as_before(db: Path) -> None:
    """Make *db* one that a tool from before #476 wrote."""
    with closing(sqlite3.connect(db)) as conn, conn:
        for path, ir in conn.execute("SELECT path, ir FROM file_irs").fetchall():
            data = json.loads(ir)
            for node in data["nodes"]:
                if node["kind"] in ("signal", "process"):
                    for key in ("generate", "implicit_blocks", "blocks"):
                        node["attrs"].pop(key, None)
            conn.execute("UPDATE file_irs SET ir = ? WHERE path = ?", (json.dumps(data), path))
        conn.execute("DELETE FROM meta WHERE key = ?", (NET_SCOPES_META,))


def test_merge_of_an_older_database_says_so(tmp_path: Path, design: tuple[str, str]) -> None:
    name, text = design
    root = tmp_path / "a"
    _build(root, name, text, "set_false_path -through [get_nets u/b_q]")
    db, out = default_db_path(root), tmp_path / "merged.db"

    def merged() -> tuple[int, list[str]]:
        report = run_merge([db], out)
        payload = json.loads(SqliteStore(out).load_summary("clock_domains") or "{}")
        notes = [w for w in report.warnings if "in which generate block" in w]
        return payload.get("cdc_suppressed_count", 0), notes

    assert merged() == (0, [])
    _as_before(db)
    count, notes = merged()
    assert count == 1  # its nets read as they did
    assert len(notes) == 1 and str(db) in notes[0]
