"""A register name beside a same-named instance in a generate block (#415).

``top``'s flop ``s`` is named by its register cell ``s_reg`` (#316), unless
an instance has that name. The check took every instance of the name, also
one in a generate block (``g.s_reg``), which a plain name cannot name (#401):
``[get_cells s_reg]`` and ``[get_pins s_reg/D]`` then matched no net, and the
flop could not be named at all.

Now only an instance the written name can reach from its scope wins:

* a plain name: an instance of a unit's own scope;
* a path (``u/s_reg``): the instance it names (``v/s_reg`` of ``v``'s own
  scope, ``g/s_reg`` by its scope); one of an unrelated unit does not count;
* a glob path (``[uv]/s_reg``) is a set of names (#418): ``u``'s register and
  ``v``'s instance;
* the flattened name of an instance (``v_s_reg``, ``g_s_reg``) is that
  instance's, no longer the register's beside it or nothing.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_register_shadow"
_BLOCK = "if (1) begin : g"

#: ``(net or instance, query, via)`` of a CONSTRAINS edge.
_Edge = tuple[str, str, str]


def _built(
    root: Path, fixtures_dir: Path, design: str, line: str, *edits: tuple[str, str]
) -> tuple[dict[str, Any], list[str], list[_Edge]]:
    """The clock payload, the SDC warnings and the edges of *line*, line 3 of
    ``c.sdc`` after the clocks ``a`` / ``b``, on *design* with *edits*."""
    text = (fixtures_dir / _DIR / design).read_text()
    for old, new in edits:
        assert old in text
        text = text.replace(old, new)
    root.mkdir(exist_ok=True)
    (root / design).write_text(text)
    (root / "c.sdc").write_text((fixtures_dir / _DIR / "clocks.sdc").read_text() + line + "\n")
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    edges = sorted(
        (
            dst.split(":")[-1],
            str(data["attrs"].get("query")),
            "/".join(graph.nodes[v]["name"] for v in data["attrs"].get("via") or ()),
        )
        for _src, dst, data in graph.edges(data=True)
        if data["kind"] is EdgeKind.CONSTRAINS and data["attrs"]["line_span"][0] == 3
    )
    return payload, [w for w in report.warnings if "SDC " in w], edges


def _ends(entries: list[dict[str, Any]]) -> list[str]:
    """Each crossing's launching net, and the copies it stands for."""
    return sorted("@".join([str(e["signal_name"]), *e.get("instances", ())]) for e in entries)


def _waived(payload: dict[str, Any]) -> list[str]:
    return _ends(payload.get("cdc_suppressed", []))


def _listed(payload: dict[str, Any]) -> list[str]:
    return _ends(payload["cdc_suspects"])


def _no_net(name: str) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:3) matches no net; it waives nothing"


_BOTH_LANGUAGES = pytest.mark.parametrize(
    ("design", "unit"), [("flop.sv", "top"), ("flop.vhd", "rtl")]
)

# -- the issue's rows ------------------------------------------------------------------
# flop: the crossing on a is top's own (into s), the one on a_q is g.s_reg's.


@_BOTH_LANGUAGES
@pytest.mark.parametrize(
    "obj",
    [
        "-to [get_cells s_reg]",
        "-to [get_pins s_reg/D]",
        "-to [get_cells {s_reg[0]}]",
        "-to [get_pins {s_reg[0]/D}]",
        "-to [get_cells {s*_reg}]",
    ],
)
def test_the_register_is_named(
    tmp_path: Path, fixtures_dir: Path, design: str, unit: str, obj: str
) -> None:
    payload, warnings, edges = _built(tmp_path, fixtures_dir, design, f"set_false_path {obj}")
    assert (_waived(payload), _listed(payload)) == (["a"], ["a_q"])
    assert edges == [(f"{unit}.s", "registers", "")]
    assert warnings == []
    assert "unmatched_names" not in payload


@pytest.mark.parametrize("obj", ["[get_cells S_REG]", "[get_pins S_reg/D]"])
def test_vhdl_register_in_any_case(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir, "flop.vhd", f"set_false_path -to {obj}"
    )
    assert (_waived(payload), warnings) == (["a"], [])
    assert edges == [("rtl.s", "registers", "")]


@_BOTH_LANGUAGES
@pytest.mark.parametrize(
    ("obj", "query", "via"),
    [
        ("g.s_reg", "cells", ""),
        ("g/s_reg", "cells", ""),
        ("g:s_reg", "cells", ""),
        ("*/s_reg", "cells", ""),
        ("g/s_reg/q_reg", "registers", "s_reg"),
        # Flattened: matched nothing before (read as a register g_s only).
        ("g_s_reg", "cells", ""),
    ],
)
def test_the_scoped_name_is_the_instance(
    tmp_path: Path, fixtures_dir: Path, design: str, unit: str, obj: str, query: str, via: str
) -> None:
    """The register s is not named by a spelling that reaches g.s_reg."""
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir, design, f"set_false_path -to [get_cells {{{obj}}}]"
    )
    assert (_waived(payload), _listed(payload), warnings) == (["a_q"], ["a"], [])
    target = "leaf.q" if query == "registers" else f"{unit}.s_reg"
    assert [e for e in edges if e[1] == query] == edges == [(target, query, via)]


@pytest.mark.parametrize("obj", ["g/s_reg/D", "g.s_reg/D", "g_s_reg/D", "nosuch/s_reg/D"])
def test_a_scoped_pin_is_no_register(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir, "flop.sv", f"set_false_path -to [get_pins {obj}]"
    )
    assert (_waived(payload), edges, warnings) == ([], [], [_no_net(obj)])


@pytest.mark.parametrize(
    ("obj", "waived"),
    [
        ("[get_cells s_reg]", ["a_q"]),
        ("[get_pins s_reg/D]", []),
        # Every register and instance the glob matches (#328).
        ("[get_cells {s*_reg}]", ["a", "a_q"]),
    ],
)
def test_an_instance_of_the_scope_still_wins(
    tmp_path: Path, fixtures_dir: Path, obj: str, waived: list[str]
) -> None:
    payload, warnings, _edges = _built(
        tmp_path,
        fixtures_dir,
        "flop.sv",
        f"set_false_path -to {obj}",
        (_BLOCK, ""),
        ("  end\nendmodule", "endmodule"),
    )
    assert _waived(payload) == waived
    assert warnings == ([] if waived else [_no_net("s_reg/D")])


# -- other generate blocks -------------------------------------------------------------


@pytest.mark.parametrize(
    ("block", "scoped"),
    [
        ("if (1) begin", "genblk1.s_reg"),
        ("if (1)", "genblk1/s_reg"),
        ("if (P > 1) begin : g", "g.s_reg"),
        ("case (P) 2: begin : g", "g/s_reg"),
        ("for (genvar i = 0; i < 1; i++) begin : g", "g[0].s_reg"),
    ],
    ids=["unnamed", "no-begin", "non-literal", "case", "loop"],
)
def test_other_generate_blocks(tmp_path: Path, fixtures_dir: Path, block: str, scoped: str) -> None:
    edits = [("module top(", "module top #(parameter P = $clog2(4)) ("), (_BLOCK, block)]
    if "begin" not in block:
        edits.append(("  end\nendmodule", "endmodule"))
    elif "case" in block:
        edits.append(("  end\nendmodule", "  end endcase\nendmodule"))
    for name, waived, listed in (("s_reg", "a", "a_q"), (scoped, "a_q", "a")):
        payload, warnings, _e = _built(
            tmp_path / waived,
            fixtures_dir,
            "flop.sv",
            f"set_false_path -to [get_cells {{{name}}}]",
            *edits,
        )
        assert warnings == []
        assert [w.split("@")[0] for w in _waived(payload)] == [waived]
        assert [w.split("@")[0] for w in _listed(payload)] == [listed]


@pytest.mark.parametrize("design", ["array.sv", "loop.sv"])
@pytest.mark.parametrize(
    "obj", ["[get_cells s_reg]", "[get_cells {s_reg[0] s_reg[1]}]", "[get_pins {s_reg[*]/D}]"]
)
def test_a_vector_beside_an_array_or_loop(
    tmp_path: Path, fixtures_dir: Path, design: str, obj: str
) -> None:
    """``s_reg[0]`` is a bit of the register, not an element of ``g.s_reg``."""
    payload, warnings, edges = _built(tmp_path, fixtures_dir, design, f"set_false_path -to {obj}")
    assert (_waived(payload), _listed(payload), warnings) == (["a"], ["a_q"], [])
    assert set(edges) == {("top.s", "registers", "")}


@pytest.mark.parametrize(
    ("design", "name", "waived"),
    [
        ("array.sv", "g/s_reg[0]", ["a_q@top.g.s_reg[0]"]),
        ("loop.sv", "g[0]/s_reg", ["a_q@top.g[0].s_reg"]),
        # No index, or one out of range: neither the instance nor top's s.
        ("array.sv", "g/s_reg", []),
        ("loop.sv", "g/s_reg", []),
        ("loop.sv", "g[5]/s_reg", []),
    ],
)
def test_an_element_is_no_register(
    tmp_path: Path, fixtures_dir: Path, design: str, name: str, waived: list[str]
) -> None:
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir, design, f"set_false_path -to [get_cells {{{name}}}]"
    )
    assert _waived(payload) == waived
    assert "a" in _listed(payload)
    assert [e[0] for e in edges] == ["top.s_reg"] * len(waived)
    assert len(warnings) == (0 if waived else 1)


def test_an_array_of_the_scope_still_wins(tmp_path: Path, fixtures_dir: Path) -> None:
    for name, waived in (("s_reg[0]", ["a_q@top.s_reg[0]"]), ("s_reg", [])):
        payload, _w, _e = _built(
            tmp_path / str(len(name)),
            fixtures_dir,
            "array.sv",
            f"set_false_path -to [get_cells {{{name}}}]",
            (_BLOCK, ""),
            ("  end\nendmodule", "endmodule"),
        )
        assert _waived(payload) == waived


# -- paths, globs, flattened names -----------------------------------------------------
# scopes: mid (u, w_x/y) holds s and g.s_reg, oth (v) holds s and its own s_reg.

_U = "a@top.u"
_Y = "a@wrap.y"
_V = "a_q@oth.s_reg"


@pytest.mark.parametrize(
    ("obj", "waived"),
    [
        ("[get_cells u/s_reg]", [_U]),
        ("[get_pins u/s_reg/D]", [_U]),
        ("[get_cells {u/s_reg[0]}]", [_U]),
        ("[get_cells u_s_reg]", [_U]),
        ("[get_cells w_x/y/s_reg]", [_Y]),
        ("[get_cells w_x_y/s_reg]", [_Y]),
        ("[get_pins w_x_y/s_reg/D]", [_Y]),
        ("[get_cells w_x_y_s_reg]", [_Y]),
        ("[get_cells {w_x_*/s_reg}]", [_Y]),
        ("[get_cells {u*/s_reg}]", [_U]),
        # u's register and v's instance, which has no pin D.
        ("[get_cells {[uv]/s_reg}]", [_U, _V]),
        ("[get_pins {[uv]/s_reg/D}]", [_U]),
        # The instance's own names.
        ("[get_cells v/s_reg]", [_V]),
        ("[get_cells v:s_reg]", [_V]),
        ("[get_cells v_s_reg]", [_V]),
        ("[get_cells -hierarchical s_reg]", [_V]),  # below the top (#521)
        ("[get_cells u/g/s_reg]", ["a_q@top.u.g.s_reg"]),
        ("[get_cells u_g_s_reg]", ["a_q@top.u.g.s_reg"]),
        ("[get_cells w_x_y/g_s_reg]", ["a_q@wrap.y.g.s_reg"]),
    ],
)
def test_paths(tmp_path: Path, fixtures_dir: Path, obj: str, waived: list[str]) -> None:
    payload, warnings, _edges = _built(
        tmp_path, fixtures_dir, "scopes.sv", f"set_false_path -to {obj}"
    )
    assert (_waived(payload), warnings) == (waived, [])


@pytest.mark.parametrize("name", ["v/s_reg/D", "v_s_reg/D", "w_x/s_reg/D"])
def test_a_path_that_names_no_register(tmp_path: Path, fixtures_dir: Path, name: str) -> None:
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir, "scopes.sv", f"set_false_path -to [get_pins {name}]"
    )
    assert (_waived(payload), edges, warnings) == ([], [], [_no_net(name)])


def test_a_path_keeps_shadowed_registers_out(tmp_path: Path, fixtures_dir: Path) -> None:
    """``u/s_reg`` has no edge to the s of oth, where s_reg is an instance."""
    _p, _w, edges = _built(
        tmp_path, fixtures_dir, "scopes.sv", "set_false_path -to [get_cells u/s_reg]"
    )
    assert edges == [("mid.s", "registers", "")]


def test_an_unindexed_array_under_a_path(tmp_path: Path, fixtures_dir: Path) -> None:
    """``v/s_reg`` names no element of the array ``s_reg`` in v (#427), and
    not the register beside it either (#316)."""
    payload, warnings, edges = _built(
        tmp_path,
        fixtures_dir,
        "scopes.sv",
        "set_false_path -to [get_cells v/s_reg]",
        (
            "  leaf s_reg (.ca(ca), .cb(cb), .d(e), .q(q));\nendmodule",
            "  leaf s_reg [1:0] (.ca(ca), .cb(cb), .d(e), .q(q));\nendmodule",
        ),
    )
    assert (_waived(payload), edges) == ([], [])
    assert len(warnings) == 1 and "write {v/s_reg[*]}" in warnings[0]


def test_flattened_instance_or_register(tmp_path: Path, fixtures_dir: Path) -> None:
    """``u_x_s_reg`` is ``u_x/s_reg`` (an instance) or ``u/x_s_reg`` (a
    register, waived before): neither, and said."""
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir, "ambig.sv", "set_false_path -to [get_cells u_x_s_reg]"
    )
    assert (_waived(payload), edges) == ([], [])
    assert warnings == [
        "SDC get_cells name 'u_x_s_reg' (c.sdc:3) reads as 2 flattened paths "
        "(u/x_s_reg, u_x/s_reg); it names none of them, so name one by its path",
        _no_net("u_x_s_reg"),
    ]


def test_flattened_instance_beside_a_generate_one(tmp_path: Path, fixtures_dir: Path) -> None:
    """``x_s_reg`` is the flattened ``x/s_reg``, as before: not ``h.x_s_reg``."""
    payload, warnings, edges = _built(
        tmp_path, fixtures_dir, "ambig.sv", "set_false_path -to [get_cells x_s_reg]"
    )
    assert (_waived(payload), warnings) == (["a_q@top.x.s_reg"], [])
    assert edges == [("holds_inst.s_reg", "cells", "x")]


# -- set_case_analysis, clocks and -source ------------------------------------------------

_Z_FP = "\nset_false_path -from [get_clocks z] -to [get_clocks b]"
_ROLES = pytest.mark.parametrize(
    ("command", "net"),
    [
        ("set_case_analysis 0 {}", "sel"),
        ("create_clock -name z -period 3 {}" + _Z_FP, "div"),
        ("create_generated_clock -name z -divide_by 2 -source [get_ports ca] {}" + _Z_FP, "div"),
        ("create_generated_clock -name z -divide_by 1 -source {} [get_ports cb]", "div"),
    ],
    ids=["case", "clock", "generated", "source"],
)


@_ROLES
def test_other_commands_name_the_register(
    tmp_path: Path, fixtures_dir: Path, command: str, net: str
) -> None:
    """The register's output pin is its net there too (#403, #413)."""
    none, _w, _e = _built(tmp_path / "none", fixtures_dir, "roles.sv", "")
    want, _w, _e = _built(
        tmp_path / "net", fixtures_dir, "roles.sv", command.format(f"[get_nets {net}]")
    )
    assert want != none
    payload, warnings, edges = _built(
        tmp_path / "reg", fixtures_dir, "roles.sv", command.format(f"[get_pins {net}_reg/Q]")
    )
    # A same-clock group (#250) lists its objects as written.
    if "same_clock" in want:
        assert payload["same_clock"][0].pop("clocks") == ["cb", "div_reg/Q"]
        assert want["same_clock"][0].pop("clocks") == ["cb", "div"]
    assert payload == want
    assert warnings == []
    assert (f"top.{net}", "registers", "") in edges


@_ROLES
def test_other_commands_and_an_instance_of_the_scope(
    tmp_path: Path, fixtures_dir: Path, command: str, net: str
) -> None:
    _p, _w, edges = _built(
        tmp_path,
        fixtures_dir,
        "roles.sv",
        command.format(f"[get_pins {net}_reg/Q]"),
        (_BLOCK, ""),
        ("  end\nendmodule", "endmodule"),
    )
    assert [e for e in edges if e[1] != "ports"] == []


@_ROLES
def test_other_commands_and_the_scoped_pin(
    tmp_path: Path, fixtures_dir: Path, command: str, net: str
) -> None:
    _p, _w, edges = _built(
        tmp_path, fixtures_dir, "roles.sv", command.format(f"[get_pins g/{net}_reg/Q]")
    )
    assert [e for e in edges if e[1] != "ports"] == []
