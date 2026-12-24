"""An SDC object names a net or register in a generate block by its full path (#476).

``[get_nets u/gg.a_q]`` is the ``a_q`` that ``begin : gg`` of the instance ``u``
declares, ``[get_nets gt.t_q]`` that of a block of the top level, in every
spelling a path to an instance has. ``[*]`` is every iteration of a loop, which
the graph holds as one net; one iteration, or the loop without an index, names
nothing and says so. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_CLOCKS = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
"""


def _payload(root: Path) -> dict[str, Any]:
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


def _build(root: Path, name: str, text: str, *lines: str) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)
    (root / "c.sdc").write_text(_CLOCKS + "".join(f"{line}\n" for line in lines))
    report = run_build(root)
    assert report.parse_error_count == 0
    return _payload(root), report.warnings


def _fixture(fixtures_dir: Path, name: str) -> str:
    return (fixtures_dir / "sdc_block_paths" / name).read_text()


def _waived(payload: dict[str, Any]) -> set[str]:
    """``net@line`` of what is waived, below an instance ``path:net@line``."""
    return {
        ":".join([*([copy.partition(".")[2]] if copy else []), f"{row['signal_name']}"])
        for row in payload.get("cdc_suppressed", ())
        for copy in row.get("instances") or [""]
    }


def _name(command: str, obj: str) -> str:
    option = "-through" if command == "nets" else "-from"
    return f"set_false_path {option} [get_{command} {{{obj}}}]"


#: The object, and what it waives in top.sv and top.vhd.
_NAMED = [
    # A net of a block of the top level, by every separator.
    ("nets", "gt.t_q", {"t_q"}),
    ("nets", "gt/t_q", {"t_q"}),
    ("nets", "gt:t_q", {"t_q"}),
    ("nets", "gt_t_q", {"t_q"}),
    ("cells", "gt.t_q_reg", {"t_q"}),
    ("cells", "gt/t_q_reg", {"t_q"}),
    ("cells", "gt_t_q_reg", {"t_q"}),
    ("pins", "gt.t_q_reg/Q", {"t_q"}),
    ("pins", "gt/t_q_reg/Q", {"t_q"}),
    ("pins", "gt_t_q_reg/Q", {"t_q"}),
    ("pins", "gt:t_q_reg:Q", {"t_q"}),
    # In a nested block, and a bit of it.
    ("nets", "gt.nn.n_q", {"n_q"}),
    ("nets", "gt/nn/n_q", {"n_q"}),
    ("nets", "gt.nn/n_q", {"n_q"}),
    ("nets", "gt_nn_n_q", {"n_q"}),
    ("nets", "gt/nn_n_q", {"n_q"}),
    # Below an instance.
    ("nets", "u/gg.a_q", {"u:a_q"}),
    ("nets", "u/gg/a_q", {"u:a_q"}),
    ("nets", "u.gg.a_q", {"u:a_q"}),
    ("nets", "u:gg:a_q", {"u:a_q"}),
    ("nets", "u_gg_a_q", {"u:a_q"}),
    ("nets", "u_gg/a_q", {"u:a_q"}),
    ("nets", "u/gg_a_q", {"u:a_q"}),
    ("cells", "u/gg.a_q_reg", {"u:a_q"}),
    ("cells", "u_gg_a_q_reg", {"u:a_q"}),
    ("pins", "u/gg/a_q_reg/Q", {"u:a_q"}),
    ("nets", "m/v/gg.a_q", {"v:a_q"}),
    ("nets", "m_v_gg_a_q", {"v:a_q"}),
    # Every iteration of a loop.
    ("nets", "lp[*].l_q", {"l_q"}),
    ("nets", "lp[*]/l_q", {"l_q"}),
    ("nets", "lp:*:l_q", {"l_q"}),
    ("cells", "lp[*].l_q_reg", {"l_q"}),
    ("pins", "lp[*].l_q_reg/Q", {"l_q"}),
    # A glob after the blocks, and one that stands for a block.
    ("nets", "gt.t_*", {"t_q"}),
    ("nets", "u/gg.*", {"u:a_q", "u:b_q"}),
    ("nets", "u/g*.b_q", {"u:b_q"}),
    ("nets", "u/*/b_q", {"u:b_q"}),
    ("cells", "u/*/b_q_reg", {"u:b_q"}),
]


@pytest.mark.parametrize("name", ["top.sv", "top.vhd"])
@pytest.mark.parametrize(("command", "obj", "nets"), _NAMED)
def test_the_full_name_waives_the_net(
    tmp_path: Path, fixtures_dir: Path, name: str, command: str, obj: str, nets: set[str]
) -> None:
    payload, warnings = _build(tmp_path, name, _fixture(fixtures_dir, name), _name(command, obj))
    assert _waived(payload) == nets
    assert "unmatched_names" not in payload
    assert not [w for w in warnings if "set_false_path" in w]


@pytest.mark.parametrize(
    ("command", "obj", "nets"),
    [
        ("nets", "GT.T_Q", {"t_q"}),
        ("nets", "gt/NN/n_Q", {"n_q"}),
        ("nets", "U/Gg.A_q", {"u:a_q"}),
        ("cells", "U/GG.A_Q_reg", {"u:a_q"}),
        ("nets", "LP(*).l_q", {"l_q"}),
    ],
)
def test_case_counts_in_sv_alone(
    tmp_path: Path, fixtures_dir: Path, command: str, obj: str, nets: set[str]
) -> None:
    line = _name(command, obj)
    payload, _w = _build(tmp_path / "v", "top.vhd", _fixture(fixtures_dir, "top.vhd"), line)
    assert _waived(payload) == nets
    payload, _w = _build(tmp_path / "s", "top.sv", _fixture(fixtures_dir, "top.sv"), line)
    assert not _waived(payload)
    assert payload["unmatched_names"][0]["source"] == "set_false_path"


def test_an_unnamed_block(tmp_path: Path, fixtures_dir: Path) -> None:
    """Its name is ``genblk<n>`` (IEEE 1800 §27.6), as an instance's (#401)."""
    text = _fixture(fixtures_dir, "top.sv")
    for i, obj in enumerate(("genblk3.x_q", "genblk3/x_q", "genblk3_x_q")):
        payload, _w = _build(tmp_path / f"a{i}", "top.sv", text, _name("nets", obj))
        assert _waived(payload) == {"x_q"}
    payload, _w = _build(tmp_path / "b", "top.sv", text, _name("nets", "genblk1.x_q"))
    assert not _waived(payload)


# -- what names nothing ------------------------------------------------------


@pytest.mark.parametrize("name", ["top.sv", "top.vhd"])
@pytest.mark.parametrize(
    ("command", "obj"),
    [
        ("nets", "lp[0].l_q"),
        ("nets", "lp(0).l_q"),
        ("nets", "lp[0]/l_q"),
        ("nets", "lp:0:l_q"),
        ("nets", "lp_0__l_q"),
        ("nets", "lp.l_q"),
        ("nets", "lp_l_q"),
        ("cells", "lp[1].l_q_reg"),
        ("pins", "lp[1].l_q_reg/Q"),
    ],
)
def test_one_iteration_waives_nothing_and_says_so(
    tmp_path: Path, fixtures_dir: Path, name: str, command: str, obj: str
) -> None:
    text = _fixture(fixtures_dir, name)
    payload, warnings = _build(tmp_path / "a", name, text, _name(command, obj))
    assert not _waived(payload)
    (row,) = payload["unmatched_names"]
    assert row["in_block"] == ["top.lp[*].l_q"]
    (full,) = row["in_block_names"]
    (warning,) = (w for w in warnings if "set_false_path" in w)
    assert "whose iterations are not told apart" in warning
    assert warning.endswith(f"write {{{full}}} for all of them")
    payload, _w = _build(tmp_path / "b", name, text, _name(command, full))
    assert _waived(payload) == {"l_q"}


@pytest.mark.parametrize(
    "obj",
    [
        "nn.n_q",  # not from the top
        "gt.n_q",  # a block left out
        "gt.nn.t_q",  # not in that block
        "gg.a_q",  # of an instance
        "m/gg.a_q",
        "gt[0].t_q",  # no loop
        "-hierarchical b_q",
        "b_*",
        "u/b_*",
        "*b_q",
    ],
)
def test_what_names_no_net_in_a_block(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    option, _, word = obj.rpartition(" ")
    line = f"set_false_path -through [get_nets {option} {{{word}}}]"
    payload, _w = _build(tmp_path, "top.sv", _fixture(fixtures_dir, "top.sv"), line)
    assert not _waived(payload)
    (row,) = payload["unmatched_names"]
    assert row["source"] == "set_false_path"


def test_hierarchical_finds_the_block_at_every_level(tmp_path: Path, fixtures_dir: Path) -> None:
    line = "set_false_path -through [get_nets -hierarchical gg.b_q]"
    payload, _w = _build(tmp_path, "top.sv", _fixture(fixtures_dir, "top.sv"), line)
    assert {row["signal_name"] for row in payload["cdc_suppressed"]} == {"b_q"}
    assert "b_q" not in {row["signal_name"] for row in payload["cdc_suspects"]}


def _crossing(net: str) -> str:
    """The register *net* from ca, read on cb."""
    sink = "s_" + re.sub(r"\W", "", net)
    return (
        f"logic {net}, {sink};\n"
        f"always_ff @(posedge ca) {net} <= d;\n"
        f"always_ff @(posedge cb) {sink} <= {net};\n"
    )


_HEAD = "module {name}(input logic ca, cb, d);\n"


def test_a_glob_for_a_block_starts_at_the_top_level(tmp_path: Path) -> None:
    """``*/c_q`` is of a block of the top level, not of one of an instance: the
    crossing in ``u`` stays."""
    text = (
        _HEAD.format(name="leaf")
        + f"if (1) begin : gg\n{_crossing('c_q')}end\nendmodule\n"
        + _HEAD.format(name="top")
        + f"if (1) begin : gt\n{_crossing('c_q')}end\nleaf u(.*);\nendmodule\n"
    )
    payload, _w = _build(tmp_path, "top.sv", text, _name("nets", "*/c_q"))
    assert [row["line"] for row in payload["cdc_suppressed"]] == [10]
    assert [row["line"] for row in payload["cdc_suspects"]] == [3]


def test_an_escaped_name(tmp_path: Path) -> None:
    """``\\gg.a_q`` is the escaped net. Without the backslash, as tools show it, it
    may be that net or the one in the block, and names neither."""
    text = (
        _HEAD.format(name="top")
        + _crossing("\\gg.a_q ")
        + f"if (1) begin : gg\n{_crossing('a_q')}end\nendmodule\n"
    )
    payload, _w = _build(tmp_path / "a", "top.sv", text, _name("nets", "\\gg.a_q "))
    assert [row["line"] for row in payload["cdc_suppressed"]] == [2]
    assert [row["line"] for row in payload["cdc_suspects"]] == [6]
    for i, line in enumerate(
        (_name("nets", "gg.a_q"), _name("cells", "gg.a_q_reg"), _name("pins", "gg.a_q_reg/Q"))
    ):
        payload, warnings = _build(tmp_path / str(i), "top.sv", text, line)
        assert not _waived(payload)
        assert payload["cdc_suspect_count"] == 2
        assert any("matches no net; it waives nothing" in w for w in warnings)
    payload, _w = _build(tmp_path / "b", "top.sv", text, _name("nets", "gg/a_q"))
    assert [row["line"] for row in payload["cdc_suppressed"]] == [6]


def test_a_net_called_as_the_flattened_name_wins(tmp_path: Path) -> None:
    text = (
        _HEAD.format(name="top")
        + _crossing("gg_a_q")
        + f"if (1) begin : gg\n{_crossing('a_q')}end\nendmodule\n"
    )
    payload, _w = _build(tmp_path, "top.sv", text, _name("nets", "gg_a_q"))
    assert [row["line"] for row in payload["cdc_suppressed"]] == [2]
    assert [row["line"] for row in payload["cdc_suspects"]] == [6]


def test_a_flattened_name_of_two_nets_names_neither(tmp_path: Path) -> None:
    text = (
        _HEAD.format(name="leaf")
        + _crossing("c_q")
        + "endmodule\n"
        + _HEAD.format(name="top")
        + f"if (1) begin : g\nif (1) begin : h\n{_crossing('c_q')}end\nend\n"
        + "leaf g_h(.*);\nendmodule\n"
    )
    payload, warnings = _build(tmp_path / "a", "top.sv", text, _name("nets", "g_h_c_q"))
    assert not _waived(payload)
    assert payload["cdc_suspect_count"] == 2
    assert payload["unmatched_names"][0]["flattened"] == ["g/h/c_q", "g_h/c_q"]
    assert any("g/h/c_q" in w for w in warnings)
    payload, _w = _build(tmp_path / "b", "top.sv", text, _name("nets", "g_h/c_q"))
    assert [row["line"] for row in payload["cdc_suppressed"]] == [2]


def test_an_instance_called_as_the_block(tmp_path: Path) -> None:
    """``gg/a_q`` is the net of the block ``gg`` here and of the instance ``gg``
    in another top-level unit; each keeps its own."""
    text = (
        _HEAD.format(name="leaf")
        + _crossing("a_q")
        + "endmodule\n"
        + _HEAD.format(name="mid")
        + "leaf gg(.*);\nendmodule\n"
        + _HEAD.format(name="top")
        + f"if (1) begin : gg\n{_crossing('a_q')}end\nmid u(.*);\nendmodule\n"
    )
    payload, _w = _build(tmp_path / "a", "top.sv", text, _name("nets", "gg/a_q"))
    assert [row["line"] for row in payload["cdc_suppressed"]] == [11]
    assert [row["line"] for row in payload["cdc_suspects"]] == [2]
    payload, _w = _build(tmp_path / "b", "top.sv", text, _name("nets", "u/gg/a_q"))
    assert [row["line"] for row in payload["cdc_suppressed"]] == [2]
    assert [row["line"] for row in payload["cdc_suspects"]] == [11]


def test_the_iteration_of_the_instance_above(tmp_path: Path) -> None:
    """Of an instance in a loop one iteration is told apart (#427)."""
    text = (
        _HEAD.format(name="leaf")
        + f"if (1) begin : gg\n{_crossing('a_q')}end\nendmodule\n"
        + _HEAD.format(name="top")
        + "for (genvar i = 0; i < 2; i++) begin : lp leaf u(.*); end\nendmodule\n"
    )
    payload, _w = _build(tmp_path, "top.sv", text, _name("nets", "lp[1].u/gg.a_q"))
    assert _waived(payload) == {"lp[1].u:a_q"}
    (row,) = payload["cdc_suspects"]
    assert row["instances"] == ["top.lp[0].u"]


# -- clocks and ties ---------------------------------------------------------


def test_a_clock_on_a_net_in_a_block(tmp_path: Path) -> None:
    text = """module top(input logic ca, cb, d);
if (1) begin : gc
  logic div, r, s;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) r <= d;
  always_ff @(posedge cb) s <= r;
end
endmodule
"""
    for i, obj in enumerate(("nets gc.div", "pins gc.div_reg/Q", "pins gc_div_reg/Q", "nets div")):
        payload, _w = _build(
            tmp_path / str(i),
            "top.sv",
            text,
            f"create_generated_clock -name g -divide_by 2 -source [get_ports ca] [get_{obj}]",
            "set_false_path -from [get_clocks g]",
        )
        found = obj != "nets div"
        assert ["declared_async" in row for row in payload["cdc_suspects"]] == [found]
        assert ("unmatched_names" in payload) != found


@pytest.mark.parametrize("source", ["pins gc.div_reg/CK", "nets gc.div"])
def test_the_source_of_a_generated_clock(tmp_path: Path, source: str) -> None:
    text = """module top(input logic ca, cb, d);
if (1) begin : gc
  logic div;
  always_ff @(posedge ca) div <= ~div;
end
logic r, s, out;
assign out = gc.div;
always_ff @(posedge ca) r <= d;
always_ff @(posedge cb) s <= r;
endmodule
"""
    payload, _w = _build(
        tmp_path,
        "top.sv",
        text,
        f"create_generated_clock -name g -divide_by 1 -source [get_{source}] [get_ports cb]",
    )
    assert not [
        row for row in payload.get("unmatched_names", ()) if row["source"] == "sdc_clock_source"
    ]


def test_a_tie_of_a_net_in_a_block(tmp_path: Path) -> None:
    """``set_case_analysis`` ties the net of the block alone."""
    text = """module top(input logic ca, cb, d, sel);
logic en;
assign en = sel;
if (1) begin : gg
  logic en, a, s;
  assign en = sel;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) s <= a & en;
end
logic a2, s2;
always_ff @(posedge ca) a2 <= d;
always_ff @(posedge cb) s2 <= a2 & en;
endmodule
"""
    before, _w = _build(tmp_path / "a", "top.sv", text)
    assert {row["signal_name"] for row in before["cdc_suspects"]} == {"a", "a2"}
    payload, _w = _build(tmp_path / "b", "top.sv", text, "set_case_analysis 0 [get_nets gg.en]")
    assert "unmatched_names" not in payload
    assert {row["signal_name"] for row in payload["cdc_suspects"]} == {"a2"}


# -- update ------------------------------------------------------------------


@pytest.mark.parametrize("name", ["top.sv", "top.vhd"])
@pytest.mark.parametrize("change", ["constraint", "block", "design"])
def test_update_equals_build(tmp_path: Path, fixtures_dir: Path, name: str, change: str) -> None:
    """The names are found again with the unchanged files not loaded."""
    text = _fixture(fixtures_dir, name)
    lines = [_name("nets", obj) for obj in ("u/gg.a_q", "gt/nn/n_q", "lp[*].l_q", "m_v_gg_b_q")]
    root = tmp_path / "u"
    before, _w = _build(root, name, text, *(lines if change != "constraint" else lines[:1]))
    if change == "block":
        text = text.replace("gg", "hh")
    if change == "design":
        text = text.replace("l_q", "k_q")
    (root / name).write_text(text)
    (root / "c.sdc").write_text(_CLOCKS + "".join(f"{line}\n" for line in lines))
    run_update(root)
    updated = _payload(root)
    built, _w = _build(tmp_path / "b", name, text, *lines)
    for key in ("cdc_suspects", "cdc_suppressed", "unmatched_names"):
        assert updated.get(key) == built.get(key)
    assert updated != before


# -- every name of a design --------------------------------------------------


def test_every_path_names_its_own_net(tmp_path: Path) -> None:
    """Two levels of units, each with the same names in and outside blocks. A path
    waives the one net it spells; the expectation is built with the text."""
    paths: dict[str, int] = {}
    lines: list[str] = []

    def unit(name: str, tops: list[str], below: str = "") -> None:
        lines.append(f"module {name}(input logic ca, cb, d);")

        def net(inside: str) -> None:
            lines.append(f"logic a_q, s{len(lines)};")
            for top in tops:
                paths[f"{top}{inside}a_q"] = len(lines)
            lines.append("always_ff @(posedge ca) a_q <= d;")
            lines.append(f"always_ff @(posedge cb) s{len(lines) - 2} <= a_q;")

        net("")
        for outer in ("g", "h"):
            lines.append(f"if (1) begin : {outer}")
            net(f"{outer}/")
            lines.append("if (1) begin : g")
            net(f"{outer}/g/")
            lines.extend(["end", "end"])
        if below:
            lines.append(f"{below} u(.*);")
        lines.append("endmodule")

    unit("leaf", ["u/"])
    unit("top", [""], "leaf")
    assert len(paths) == 10
    for i, (path, line) in enumerate(sorted(paths.items())):
        payload, _w = _build(
            tmp_path / str(i), "top.sv", "\n".join(lines) + "\n", _name("nets", path)
        )
        assert [row["line"] for row in payload["cdc_suppressed"]] == [line], path
        assert payload["cdc_suspect_count"] == 9
