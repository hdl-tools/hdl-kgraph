"""A ``set_false_path`` object naming one element of an instance array or
one iteration of a generate loop (#349).

#343 bound ``get_cells {u_arr[1]}`` and ``gen_blk[0].u_sync`` to the
instance with ``element: true``, and #350 / #351 / #352 did the same for
register names, flattened names and VHDL loops. But the analysis ran the
instantiated module once for all its elements, so it could not tell
element 1's flops from element 0's: the command was undecided
(``sdc_undecided_false_path``) and waived nothing. Now pass 2 records the
element each path names (the edge's ``selects``) and the analysis expands
the array or loop per element, as #279 expands a module per instance path:

* an array of constant size, or a loop with literal or parameter-resolved
  bounds (the INSTANCE ``loop_ranges`` / ``loop_exprs`` attrs, #370), gets
  one copy per element (``top.u_arr[0]``, ``top.u_arr[1]``), so the element
  named is waived and the others stay listed; an index past the loop's
  bounds names no instance, as one past the array's does;
* a loop whose bounds remain unknown, past the cap
  (:data:`~hdl_kgraph.graph.clocks.MAX_ELEMENT_STEPS` elements), or past the
  expansion budget stays undecided, never waiving a phantom copy;
* a register name under an element whose output port is sliced per array
  element (``.q(qa)`` with ``qa`` of width ``N * formal_width``, #369) is
  decided; an equal-width broadcast port that every element shares stays
  undecided.

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import EdgeKind, NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_element_expansion"

#: The crossings of elements.sv, by the capturing module, unsplit.
_ARR, _GEN, _P, _R, _BIG, _O = "sync", "gsync", "psync", "rsync", "bsync", "osync"
_ALL = sorted([_ARR, _GEN, _P, _R, _BIG, _O])
#: The per-element copies, once an object names one element.
_ARR0, _ARR1 = f"{_ARR}@top.u_arr[0]", f"{_ARR}@top.u_arr[1]"
_GEN0, _GEN1 = f"{_GEN}@top.gen_blk[0].u_sync", f"{_GEN}@top.gen_blk[1].u_sync"
_P0, _P1 = f"{_P}@top.gen_p[0].u_sync", f"{_P}@top.gen_p[1].u_sync"
_R0, _R1 = f"{_R}@top.u_r[0]", f"{_R}@top.u_r[1]"


def _built(
    root: Path, fixtures_dir: Path, sdc: str, sdc_name: str = "clocks.sdc"
) -> tuple[dict[str, Any], list[str], Any]:
    """The clock payload, SDC warnings and graph of elements.sv with
    ``clocks.sdc`` plus *sdc* (or the fixture *sdc_name* alone), checked
    NetworkX == stored == SQL."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "elements.sv", root / "elements.sv")
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    report = run_build(root, options=BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, [w for w in report.warnings if "set_false_path" in w], graph


def _end(entry: dict[str, Any]) -> str:
    module = str(entry["reader_id"]).split("::process:")[1].split(".")[0]
    return "@".join([module, *entry.get("instances", ())])


def _waived(payload: dict[str, Any]) -> list[str]:
    """The capturing ends of the crossings the SDC waived."""
    return sorted(_end(e) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    """The capturing ends of the crossings still listed."""
    return sorted(_end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _no_net(name: str, line: int = 3) -> str:
    return f"SDC set_false_path object {name!r} (c.sdc:{line}) matches no net; it waives nothing"


def _no_index(text: str, form: str) -> str:
    """*text*, a warning about an object that names an instance array with
    no index, which names no element (#427), with its hint."""
    return text + (
        "; it names an instance array or generate loop without an index, which names no element: "
        f"write {{{form}}} for every element"
    )


def _undecided(lines: str = "3", count: int = 1) -> str:
    return (
        f"c.sdc: {count} set_false_path command(s) the graph cannot match to a crossing "
        f"(line {lines}): "
        "a -from or -to net is one of several nets its register process drives, a -through "
        "net or instance is on only some of the combinational paths into the crossing net, or "
        "an instance object stands for flops it cannot tell from those of other instances, so "
        "the crossings they may waive stay listed"
    )


@pytest.mark.parametrize(
    ("lines", "waived", "listed", "said"),
    [
        ([], [], _ALL, []),
        # The issue's rows: these fail before (undecided, nothing waived).
        (["-to [get_cells {u_arr[1]}]"], [_ARR1], [_ARR0], []),
        (["-to [get_cells gen_blk[0].u_sync]"], [_GEN0], [_GEN1], []),
        # The other index forms of one element.
        (["-to [get_cells {gen_blk[1]/u_sync}]"], [_GEN1], [_GEN0], []),
        (["-to [get_cells gen_blk_1__u_sync]"], [_GEN1], [_GEN0], []),  # flattened
        (["-to [get_cells u_arr_0_]"], [_ARR0], [_ARR1], []),
        (["-from [get_clocks ca] -to [get_cells {u_arr[1]}]"], [_ARR1], [_ARR0], []),
        (["-through [get_cells {u_arr[0]}]"], [_ARR0], [_ARR1], []),
        # Every element, one command each: all waived, nothing left.
        (
            ["-to [get_cells {u_arr[0]}]", "-to [get_cells {u_arr[1]}]"],
            [f"{_ARR0}@top.u_arr[1]"],
            [],
            [],
        ),
        # A loop bounded by a parameter (N = 2): concrete iterations (#370).
        (["-to [get_cells {gen_p[1].u_sync}]"], [_P1], [_P0], []),
        # A register name under an element: its own net (m) is told apart;
        # a loop iteration's own output (.q(qg[i])) too.
        (["-to [get_cells {u_r[0]/m_reg}]"], [_R0], [_R1], []),
        (["-to [get_cells {gen_blk[0].u_sync/q_reg}]"], [_GEN0], [_GEN1], []),
        # Boundaries, unchanged: every element (no copy per element).
        (["-to [get_cells {u_arr[*]}]"], [_ARR], [], []),
        # No index names no element (#427; every element before).
        (["-to [get_cells u_arr]"], [], [], [_no_index(_no_net("u_arr"), "u_arr[*]")]),
        (["-to [get_cells {gen_blk[*].u_sync}]"], [_GEN], [], []),
        # A register whose output port slices per array element (.q(qa) on
        # u_arr[1:0] with [1:0] qa, #369): element 1 waived, element 0 listed.
        (["-to [get_cells {u_arr[1]/q_reg}]"], [_ARR1], [_ARR0], []),
        # Out of range: an array index, and (since #349) a loop index past
        # the loop's literal bounds, name no instance.
        (["-to [get_cells {u_arr[2]}]"], [], [], [_no_net("u_arr[2]")]),
        (["-to [get_cells gen_blk[2].u_sync]"], [], [], [_no_net("gen_blk[2].u_sync")]),
        # Past the element cap: undecided, as before.
        (["-to [get_cells {u_big[3]}]"], [], [], [_undecided()]),
        # Overlapping wildcard keys on nested loops whose bounds resolve
        # (N = 2 -> 0..1 x 0..1, #370): [0][0], [0][1], [1][1] waived; [1][0] listed.
        (
            ["-to [get_cells {gen_o[0].gen_i[*].u_s}]", "-to [get_cells {gen_o[*].gen_i[1].u_s}]"],
            [f"{_O}@top.gen_o[0].gen_i[0].u_s@top.gen_o[0].gen_i[1].u_s@top.gen_o[1].gen_i[1].u_s"],
            [f"{_O}@top.gen_o[1].gen_i[0].u_s"],
            [],
        ),
        # Partial wildcard key on resolved nested loops (N = 2): [0][*] waived, [1][*] listed.
        (
            ["-to [get_cells {gen_o[0].gen_i[*].u_s}]"],
            [f"{_O}@top.gen_o[0].gen_i[0].u_s@top.gen_o[0].gen_i[1].u_s"],
            [f"{_O}@top.gen_o[1].gen_i[0].u_s@top.gen_o[1].gen_i[1].u_s"],
            [],
        ),
    ],
    ids=[
        "none",
        "array-element",
        "loop-iteration",
        "loop-iteration-slash",
        "loop-iteration-flattened",
        "array-element-flattened",
        "array-element-joint",
        "through-element",
        "every-element-by-one",
        "parameter-loop",
        "register-own-net",
        "register-own-output",
        "array-every-element",
        "array-leaf",
        "loop-every-iteration",
        "register-shared-net",
        "array-out-of-range",
        "loop-out-of-range",
        "past-cap",
        "overlapping-keys",
        "partial-key",
    ],
)
def test_element_expansion(
    tmp_path: Path,
    fixtures_dir: Path,
    lines: list[str],
    waived: list[str],
    listed: list[str],
    said: list[str],
) -> None:
    sdc = "".join(f"set_false_path {line}\n" for line in lines)
    payload, warnings, _g = _built(tmp_path, fixtures_dir, sdc)
    assert _waived(payload) == sorted(waived)
    whole = {e.split("@")[0] for e in [*waived, *listed]}
    assert _listed(payload) == sorted([*(e for e in _ALL if e not in whole), *listed])
    assert warnings == said


def test_expansion_budget(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past the per-instance expansion budget (MAX_CONTEXTS), the module is
    not expanded, so the element is not split: undecided, as before."""
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", 1)
    payload, warnings, _g = _built(
        tmp_path, fixtures_dir, "set_false_path -to [get_cells {u_arr[1]}]\n"
    )
    assert _waived(payload) == []
    assert _ARR in _listed(payload)
    assert warnings == [_undecided()]


def test_unmatched_entries(tmp_path: Path, fixtures_dir: Path) -> None:
    """An element told apart is matched (no ``sdc_undecided_false_path``
    entry, as before #349); one past the cap stays undecided."""
    sdc = "set_false_path -to [get_cells {u_arr[1]}]\nset_false_path -to [get_cells {u_big[3]}]\n"
    payload, _w, _g = _built(tmp_path, fixtures_dir, sdc)
    assert payload["unmatched_names"] == [
        {"source": "sdc_undecided_false_path", "name": "u_big[3]", "file": "c.sdc", "line": 4},
    ]


def test_instance_contexts(tmp_path: Path, fixtures_dir: Path) -> None:
    """The per-element copies are listed with the other per-instance
    contexts, each read with its indexes."""
    sdc = (
        "set_false_path -to [get_cells gen_blk[0].u_sync]\n"
        "set_false_path -to [get_cells {gen_p[1].u_sync}]\n"
    )
    payload, _w, _g = _built(tmp_path, fixtures_dir, sdc)
    assert payload["instance_contexts"] == [
        {
            "module": "gsync",
            "instance_count": 2,
            "instances": ["top.gen_blk[0].u_sync", "top.gen_blk[1].u_sync"],
        },
        {
            "module": "psync",
            "instance_count": 2,
            "instances": ["top.gen_p[0].u_sync", "top.gen_p[1].u_sync"],
        },
    ]


def test_elements_fixture_sdc(tmp_path: Path, fixtures_dir: Path) -> None:
    """elements.sdc (a parity fixture)."""
    payload, warnings, _g = _built(tmp_path, fixtures_dir, "", "elements.sdc")
    assert _waived(payload) == sorted([_ARR1, _GEN0, _P1, _R0])
    assert _listed(payload) == sorted([_ARR0, _GEN1, _P0, _R1, _BIG, _O])
    assert warnings == [_no_net("u_nope[0]", 8), _undecided("7")]


def _edges(graph: Any) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for _src, dst, data in graph.edges(data=True):
        attrs = data["attrs"]
        if data["kind"] is EdgeKind.CONSTRAINS and attrs.get("role") == "to":
            extra = {k: attrs[k] for k in ("via", "element", "selects") if k in attrs}
            out.setdefault(str(attrs["pattern"]), []).append({"dst": dst.split(":")[-1], **extra})
    return out


def test_pass2_selects(tmp_path: Path, fixtures_dir: Path) -> None:
    """Pass 2 records the element a path names on the edge (``selects``,
    one per instance of its chain): the key, how it reads, and the index
    ranges when known; none for a path naming every element."""
    sdc = "".join(
        f"set_false_path -to [get_cells {{{p}}}]\n"
        for p in (
            "u_arr[1]",
            "gen_blk[0].u_sync",
            "gen_p[1].u_sync",
            "u_r[0]/m_reg",
            "gen_o[0].gen_i[*].u_s",
            "u_arr[*]",
        )
    )
    _p, _w, graph = _built(tmp_path, fixtures_dir, sdc)
    edges = _edges(graph)
    assert edges["u_arr[1]"] == [
        {"dst": "top.u_arr", "element": True, "selects": [["[1]", "u_arr[1]", [[0, 1]]]]}
    ]
    assert edges["gen_blk[0].u_sync"] == [
        {
            "dst": "top.u_sync",
            "element": True,
            "selects": [["[0]", "gen_blk[0].u_sync", [[0, 1]]]],
        }
    ]
    assert edges["gen_p[1].u_sync"] == [
        {
            "dst": "top.u_sync@48",
            "element": True,
            "selects": [["[1]", "gen_p[1].u_sync", [[0, 1]]]],
        }
    ]
    assert edges["u_r[0]/m_reg"] == [
        {
            "dst": "rsync.m",
            "via": ["elements.sv::instance:top.u_r"],
            "element": True,
            "selects": [["[0]", "u_r[0]", [[0, 1]]]],
        }
    ]
    assert edges["gen_o[0].gen_i[*].u_s"] == [
        {
            "dst": "top.u_s",
            "element": True,
            "selects": [["[0][*]", "gen_o[0].gen_i[*].u_s", [[0, 1], [0, 1]]]],
        }
    ]
    assert edges["u_arr[*]"] == [{"dst": "top.u_arr"}]


def test_loop_ranges_attr(tmp_path: Path) -> None:
    """Pass 1 records each generate loop's literal index range on the
    instances inside it (``loop_ranges``, outermost first, ``None`` for a
    loop whose bounds are not literals), SV and VHDL; none when no bound is
    known."""
    (tmp_path / "g.sv").write_text(
        "module s(input logic c); endmodule\n"
        "module g #(parameter int N = 2) (input logic c);\n"
        "  for (genvar i = 0; i < 2; i++) begin : a s u_a(.c(c)); end\n"
        "  for (genvar i = 3; i >= 1; i--) begin : b s u_b(.c(c)); end\n"
        "  for (genvar i = 0; i <= 3; i += 1) begin : c1\n"
        "    for (genvar j = 0; j < N; j = j + 1) begin : d1 s u_d(.c(c)); end\n"
        "  end\n"
        "  for (genvar i = 0; i < N; i++) begin : e1 s u_e(.c(c)); end\n"
        "  for (genvar i = 0; i < 4; i += 2) begin : f1 s u_f(.c(c)); end\n"
        "  for (genvar i = 2; i < 2; i++) begin : h1 s u_h(.c(c)); end\n"
        "  genvar k;\n"
        "  generate for (k = 0; k < 3; k++) begin : g1 s u_g(.c(c)); end endgenerate\n"
        "  if (1) begin : g_if s u_i(.c(c)); end\n"
        "  s u_o(.c(c));\n"
        "endmodule\n"
    )
    (tmp_path / "v.vhd").write_text(
        "library ieee; use ieee.std_logic_1164.all;\n"
        "entity vs is port (c : in std_logic); end entity;\n"
        "architecture rtl of vs is begin end architecture;\n"
        "library ieee; use ieee.std_logic_1164.all;\n"
        "entity v is generic (N : integer := 2); port (c : in std_logic); end entity;\n"
        "architecture rtl of v is begin\n"
        "  GA : for i in 0 to 1 generate va : entity work.vs port map (c => c); end generate;\n"
        "  GB : for i in 3 DOWNTO 1 generate vb : entity work.vs port map (c => c); end generate;\n"
        "  GC : for i in 0 to N - 1 generate vc : entity work.vs port map (c => c); end generate;\n"
        "end architecture;\n"
    )
    run_build(tmp_path, options=BuildOptions())
    graph, _f, _m = SqliteStore(default_db_path(tmp_path)).load()
    ranges = {
        data["name"]: data["attrs"].get("loop_ranges")
        for _n, data in graph.nodes(data=True)
        if data["kind"] is NodeKind.INSTANCE
    }
    assert ranges == {
        "u_a": [[0, 1]],
        "u_b": [[1, 3]],
        "u_d": [[0, 3], None],
        "u_e": None,
        "u_f": None,  # a step of 2
        "u_h": None,  # no iteration
        "u_g": [[0, 2]],
        "u_i": None,
        "u_o": None,
        "va": [[0, 1]],
        "vb": [[1, 3]],
        "vc": None,
    }


def test_element_splits_helpers() -> None:
    """The split of one instance (:func:`clocks.element_splits`): every
    element of known ranges; nothing when bounds are unknown, conflicting, or
    past the cap (#370)."""
    name = str

    def split(*elements: clocks.ElementSelect) -> dict[str, list[str]]:
        sdc = clocks.SdcPaths((), name, tuple(elements))
        return {
            inst: [clocks.step_name(step, name) for step in steps]
            for inst, steps in clocks.element_splits(sdc).items()
        }

    assert split() == {}
    assert split(("i", "[1]", "u[1]", ((0, 2),))) == {"i": ["u[0]", "u[1]", "u[2]"]}
    assert split(("i", "[1][*]", "g[1].u[*]", ((0, 1), (0, 1)))) == {
        "i": ["g[0].u[0]", "g[0].u[1]", "g[1].u[0]", "g[1].u[1]"]
    }
    # Unknown bounds (#370): no split, never waives a phantom copy.
    assert split(("i", "[1]", "g[1].u", ())) == {}
    assert split(("i", "[1]", "g[1].u", ()), ("i", "[0]", "g[0].u", ())) == {}
    # Conflicting ranges across different parent overrides: no split.
    assert split(("i", "[1]", "g[1].u", ((0, 1),)), ("i", "[2]", "g[2].u", ((0, 2),))) == {}
    assert split(("i", "[0][*]", "a", ()), ("i", "[*][1]", "b", ())) == {}
    assert split(("i", "[0]", "u[0]", ((0, clocks.MAX_ELEMENT_STEPS),))) == {}
    many = [("i", f"[{n}]", f"g[{n}].u", ()) for n in range(clocks.MAX_ELEMENT_STEPS)]
    assert split(*many) == {}


def test_step_matching() -> None:
    """An element step is its instance, and the keyed element whose key
    names it (``*`` any index); a whole step is no keyed element."""
    step = clocks.element_step("i", "[1][0]", "u[1][0]")
    assert clocks.step_is(step, "i")
    assert clocks.step_is(step, clocks.keyed_id("i", "[1][0]"))
    assert clocks.step_is(step, clocks.keyed_id("i", "[1][*]"))
    assert not clocks.step_is(step, clocks.keyed_id("i", "[0][*]"))
    assert not clocks.step_is(step, clocks.keyed_id("i", "[1]"))
    assert not clocks.step_is(step, "j")
    assert not clocks.step_is("i", clocks.keyed_id("i", "[1]"))
    other = clocks.element_step("i", clocks.OTHER_ELEMENTS, "u[others]")
    assert clocks.step_is(other, "i")
    assert not clocks.step_is(other, clocks.keyed_id("i", "[1]"))
    assert clocks.keyed_id("i", "") == "i"
    assert clocks.step_id(step) == "i"
    assert clocks.step_name("i", lambda n: f"<{n}>") == "<i>"
