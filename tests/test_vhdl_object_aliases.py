"""A VHDL object alias is a second name of its object (#691).

``alias x : std_logic is q;`` was not read: ``x`` was a net of its own, so a register
written as ``q`` and read as ``x`` had no reader, and the crossing was missing without a
word. Each design is compared with the one that has the plain name in place of the alias.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.vhdl import VhdlParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_H = "library ieee; use ieee.std_logic_1164.all;\n"
_SDC = """create_clock -name a -period 5 [get_ports ca]
create_clock -name b -period 7 [get_ports cb]
create_clock -name c0 -period 9 [get_ports {cks[0]}]
create_clock -name c1 -period 11 [get_ports {cks[1]}]
"""
_FIXTURE = Path(__file__).parent / "fixtures" / "vhdl_object_aliases"
_ENTITY = (
    "entity top is port (ca, cb, d, rst : in std_logic; o : out std_logic;\n"
    "  cks : in std_logic_vector(1 downto 0); dv : in std_logic_vector(7 downto 0));{}\nend;\n"
)
_SINK = (
    f"{_H}entity sink is port (ck, d : in std_logic; q : out std_logic); end;\n"
    "architecture rtl of sink is begin\n"
    "  process (ck) begin if rising_edge(ck) then q <= d; end if; end process;\nend;\n"
)


def _reg(clock: str, target: str, value: str, head: str = "") -> str:
    return (
        f"  process ({clock}) {head} begin if rising_edge({clock}) then {target} <= {value};"
        " end if; end process;\n"
    )


def _arch(body: str, decl: str = "") -> str:
    return (
        "architecture rtl of top is\n  signal q, r, t : std_logic;\n"
        "  signal v : std_logic_vector(7 downto 0); signal w : std_logic_vector(1 to 8);\n"
        f"  {decl}\nbegin\n{body}end;\n"
    )


def _build(tmp_path: Path, files: dict[str, str], sdc: str = _SDC) -> tuple[Any, list[str]]:
    """The clock summary, the same by all three ways, and the warnings of the build."""
    root = tmp_path / str(len(list(tmp_path.iterdir())))
    root.mkdir()
    for name, text in {"sink.vhd": _SINK, "c.sdc": sdc, **files}.items():
        (root / name).write_text(text)
    report = run_build(root)
    warnings = [*report.warnings, *report.preproc_warnings]
    db = default_db_path(root)
    payload = summary.clock_summary(SqliteStore(db).load()[0])
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload, warnings


def _rows(payload: Any) -> list[tuple[str, str, str]]:
    keys = ("signal_name", "driver_domain", "reader_domain")
    return sorted(tuple(row[k] for k in keys) for row in payload["cdc_suspects"])


def _one_file(body: str, decl: str = "", entity: str = "") -> dict[str, str]:
    return {"top.vhd": _H + _ENTITY.format(entity) + _arch(body, decl)}


#: Declarations, the design with the alias, with the plain name, and its crossings.
_CASES = {
    "read": ("alias x : std_logic is q;", ("q", "x"), ("q", "q")),
    "written": ("alias x : std_logic is q;", ("x", "q"), ("q", "q")),
    "both": ("alias x : std_logic is q;", ("x", "x"), ("q", "q")),
    "no subtype": ("alias x is q;", ("q", "x"), ("q", "q")),
    "no alias": ("", ("q", "q"), ("q", "q")),
    "case and extended": ("alias \\X\\ is Q;", ("q", "\\X\\"), ("q", "q")),
    "a bit": ("alias x : std_logic is v(1);", ("v(1)", "x"), ("v(1)", "v(1)")),
    "of a port": ("alias x is o;", ("o", "x"), ("o", "o")),
    "of an alias": ("alias y is q; alias x is y;", ("q", "x"), ("q", "q")),
    "slice": (
        "alias x : std_logic_vector(1 to 4) is v(6 downto 3);",
        ("v(5)", "x(2)"),
        ("v(5)", "v(5)"),
    ),
}


@pytest.mark.parametrize("case", _CASES)
def test_registers(tmp_path: Path, case: str) -> None:
    decl, (written, read), plain = _CASES[case]
    found, warnings = _build(
        tmp_path, _one_file(_reg("ca", written, "d") + _reg("cb", "r", read), decl)
    )
    other, _ = _build(tmp_path, _one_file(_reg("ca", plain[0], "d") + _reg("cb", "r", plain[1])))
    assert found == other
    assert _rows(found) == [(plain[0].split("(")[0], "ca", "cb")]
    assert warnings == []


def test_a_name_with_an_alias_of_another_kind_is_left_alone(tmp_path: Path) -> None:
    """An alias of a type or a subprogram is no net; one of an external name is a name of
    that (#571)."""
    decl = (
        "subtype bit_t is std_logic; alias sl is bit_t; alias low is '0';\n"
        "  function f (a : std_logic) return std_logic is begin return a; end;\n"
        "  alias g is f [std_logic return std_logic];\n"
        "  alias e : std_logic is <<signal .top.u.q : std_logic>>; signal k : sl;"
    )
    text = _H + _ENTITY.format("") + _arch(_reg("cb", "r", "g(q)") + _reg("cb", "t", "e"), decl)
    refs = [r.target_name for r in VhdlParser().parse(Path("t.vhd"), text).unresolved_refs]
    assert "g" in refs and "e" not in refs and "f" not in refs
    assert "\\<<.top.u.q>>\\" in refs
    kinds = {n.name: n.attrs.get("type_text") for n in VhdlParser().parse(Path("t"), text).nodes}
    assert kinds["k"] == "sl"


def _use(text: str, decl: str) -> str:
    """*text* as the parser reads it as the actual of a port, with *decl*."""
    body = f"  u : entity work.sink port map (ck => cb, d => {text}, q => open);\n"
    ir = VhdlParser().parse(Path("t.vhd"), _H + _ENTITY.format("") + _arch(body, decl))
    return next(r.attrs["expr_text"] for r in ir.unresolved_refs if r.attrs.get("port_name") == "d")


@pytest.mark.parametrize(
    ("alias", "text", "read"),
    [
        ("x is v", "x(3)", "v(3)"),
        ("x is v(6 downto 3)", "x(5)", "v(5)"),
        ("x is v(6 downto 3)", "x", "v(6 downto 3)"),
        ("x : std_logic_vector(3 downto 0) is v(6 downto 3)", "x(0)", "v(3)"),
        ("x : std_logic_vector(3 downto 0) is v(6 downto 3)", "x(2 downto 1)", "v(5 downto 4)"),
        ("x : std_logic_vector(3 downto 0) is v(6 downto 3)", "x(2 downto 1)(1)", "v(4)"),
        ("x : std_logic_vector(3 downto 0) is v(6 downto 3)", "x(k)", "v(k+3)"),
        ("x : std_logic_vector(0 to 3) is v(6 downto 3)", "x(k)", "v(6-k)"),
        ("x : std_logic_vector(0 to 3) is v(6 downto 3)", "x(1 to 2)", "v(5 downto 4)"),
        ("x : std_logic_vector(7 downto 0) is w", "x(0)", "w(8)"),
        ("x : std_logic_vector(7 downto 0) is w", "x(x'high)", "w(1)"),
        ("x : std_logic_vector(7 downto 0) is v", "x(0)", "v(0)"),
        ("x : std_logic_vector(n - 1 downto 0) is w(1 to n)", "x(0)", "w(1+((n - 1)-0))"),
        ("x : byte_t is v", "x(0)", "v"),
        ("x is work.pk.v", "x(1)", "work.pk.v(1)"),
        ("x is q", "not x and X", "not q and q"),
        ("x is v(1)", "f(x => x)", "f(x => v(1))"),
        ("x is q", "r.x", "r.x"),
        ("x is q", "f(\"x\", 'x', x'event)", "f(\"x\", 'x', q'event)"),
    ],
)
def test_elements(alias: str, text: str, read: str) -> None:
    assert _use(text, f"alias {alias};") == read


def test_an_alias_of_an_alias_numbers_the_elements_of_the_object() -> None:
    decl = (
        "alias x : std_logic_vector(1 to 4) is v(6 downto 3); alias y is x(2 to 3);\n"
        "  alias z : std_logic_vector(0 to 1) is y; alias s is x;"
    )
    for text, read in {
        "x(1)": "v(6)", "y(2)": "v(5)", "y(3)": "v(4)", "z(0)": "v(5)", "z(1)": "v(4)",
        "s(4)": "v(3)", "y": "v(5 downto 4)", "z": "v(5 downto 4)",
    }.items():  # fmt: skip
        assert _use(text, decl) == read


def test_lines_stay(tmp_path: Path) -> None:
    text = _one_file(
        "  process (cb) begin if rising_edge(cb) then r <= x -- why\n    (\n 2); end if;"
        " end process;\n  t <= d;\n",
        "alias x : std_logic_vector(1 to 4) is v(6 downto 3);",
    )["top.vhd"]
    ir = VhdlParser().parse(Path("t.vhd"), text)
    lines = {n.name: n.line_span for n in ir.nodes if n.kind is NodeKind.PROCESS}
    last = text.count("\n", 0, text.index("  t <= d;")) + 1
    assert lines[f"assign@{last}"] == (last, last)
    assert ir.parse_error_count == 0


@pytest.mark.parametrize(
    ("body", "listed"),
    [
        # In a process, for that process alone.
        (_reg("ca", "q", "d") + _reg("cb", "r", "x", "is alias x is q;"), True),
        (_reg("ca", "q", "d", "is alias x is r;") + _reg("cb", "t", "x"), False),
        # In a generate statement and a block.
        (
            _reg("ca", "q", "d")
            + f"  g : if true generate alias x is q; begin\n{_reg('cb', 'r', 'x')}  end;"
            + " end generate;\n",
            True,
        ),
        (
            _reg("ca", "q", "d")
            + f"  b : block is alias x is q; begin\n{_reg('cb', 'r', 'x')}  end block;\n",
            True,
        ),
        # A declaration further in hides the alias.
        (
            _reg("ca", "z", "d")
            + "  b : block is signal z : std_logic; begin\n"
            + f"{_reg('cb', 'r', 'z')}  end block;\n",
            False,
        ),
        # As a clock and as a reset; the graph knows no variable, only the net's name.
        (_reg("ca", "q", "d") + _reg("ckb", "r", "q"), True),
        (
            _reg("ca", "q", "d") + "  process (cb, clr) begin if clr = '1' then r <= '0';"
            " elsif rising_edge(cb) then r <= q; end if; end process;\n",
            True,
        ),
        (_reg("ca", "q", "d") + _reg("cb", "r", "z", "is variable q : bit;"), True),
    ],
)
def test_scopes(tmp_path: Path, body: str, listed: bool) -> None:
    decl = "alias z is q; alias ckb is cb; alias clr is rst;"
    payload, warnings = _build(tmp_path, _one_file(body, decl))
    assert (("q", "ca", "cb") in _rows(payload)) is listed
    assert warnings == []


def test_a_reset_is_that_of_the_object(tmp_path: Path) -> None:
    body = (
        "  process (cb, {0}) begin if {0} = '1' then r <= '0'; elsif rising_edge(cb) then"
        " r <= d; end if; end process;\n"
    )
    found, _ = _build(tmp_path, _one_file(body.format("clr"), "alias clr is rst;"))
    assert found == _build(tmp_path, _one_file(body.format("rst")))[0]


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize(
    ("alias", "clock"),
    [
        ("alias ck : std_logic_vector(0 to 1) is cks;", ("ck(1)", "ck(0)")),
        ("alias ck is cks;", ("ck(0)", "ck(1)")),
        ("alias ck is cks(0); alias kc : std_logic is cks(1);", ("ck", "kc")),
    ],
)
def test_bits_of_a_clock(tmp_path: Path, alias: str, clock: tuple[str, str], split: bool) -> None:
    """``cks(0)`` and ``cks(1)`` are two clocks, also where the entity is in a file of
    its own; one gated, one through a port."""

    def files(names: tuple[str, str], entity: str) -> dict[str, str]:
        first, second = names
        body = (
            _reg(first, "q", "d")
            + _reg(second, "r", "q")
            + f"  t <= {second} and d;\n"
            + _reg("t", "v(0)", "q")
            + f"  u : entity work.sink port map (ck => {second}, d => q, q => v(1));\n"
            + f"  v(2) <= q when rising_edge({second});\n"
        )
        texts = [_H + _ENTITY.format(entity), _H + _arch(body)]
        return {"e.vhd": texts[0], "z.vhd": texts[1]} if split else {"t.vhd": "".join(texts)}

    found, warnings = _build(tmp_path, files(clock, alias))
    plain, _ = _build(tmp_path, files(("cks(0)", "cks(1)"), ""))
    assert _rows(found) == _rows(plain)
    assert len(_rows(found)) == 4
    assert warnings == []


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("read", ["x", "y", "z(2)"])
def test_an_alias_of_a_package(tmp_path: Path, split: bool, read: str) -> None:
    pkg = (
        f"{_H}package pk is\n  signal ps : std_logic; signal pv : std_logic_vector(3 downto 0);\n"
        "  alias x : std_logic is ps;\n  alias z : std_logic_vector(1 to 4) is pv;\nend;\n"
    )
    plain = {"x": "ps", "y": "ps", "z(2)": "pv(2)"}[read]

    def files(name: str) -> dict[str, str]:
        body = _reg("ca", plain, "d") + _reg("cb", "r", name)
        body += f"  u : entity work.sink port map (ck => cb, d => {name}, q => t);\n"
        top = f"{_H}use work.pk.all;\n{_ENTITY.format(' alias y is x;')}{_arch(body)}"
        return {"pk.vhd": pkg, "top.vhd": top} if split else {"top.vhd": pkg + top}

    found, warnings = _build(tmp_path, files(read))
    assert found == _build(tmp_path, files(plain))[0]
    assert len(_rows(found)) == 2
    assert warnings == []


def test_a_range_of_another_file_that_differs_is_said(tmp_path: Path) -> None:
    """Pass 1 reads one file: it takes the elements for those of the object."""

    def files(decl: str) -> dict[str, str]:
        body = _reg("ck(0)", "q", "d") + _reg("ck(1)", "r", "q")
        return {"e.vhd": _H + _ENTITY.format(""), "z.vhd": _H + _arch(body, decl)}

    same, warnings = _build(tmp_path, files("alias ck : std_logic_vector(1 downto 0) is cks;"))
    assert _rows(same) == [("q", "cks[0]", "cks[1]")] and warnings == []
    _, warnings = _build(tmp_path, files("alias ck : std_logic_vector(0 to 1) is cks;"))
    assert [w for w in warnings if "alias" in w] == [
        "z.vhd: an alias of `cks` is `(0 to 1)`, but the object has 1 downto 0: its elements "
        "may be others"
    ]
    _, warnings = _build(tmp_path, files("alias ck : pair_t is cks;"))
    assert len([w for w in warnings if "numbering of the alias is not known" in w]) == 2


def test_an_object_that_is_hidden_where_the_alias_is_used_is_said(tmp_path: Path) -> None:
    body = _reg("ca", "q", "d") + "  b : block is signal q : std_logic; begin\n"
    body += _reg("cb", "r", "x") + "  end block;\n"
    _, warnings = _build(tmp_path, _one_file(body, "alias x is q;"))
    assert [re.sub(r":\d+:", ":", w) for w in warnings] == [
        "top.vhd: `x` is an alias of `q`, but that is another net here: a crossing through it "
        "may not be listed"
    ]


def test_sdc_names_of_the_object_waive(tmp_path: Path) -> None:
    files = _one_file(_reg("ca", "q", "d") + _reg("cb", "r", "x"), "alias x is q;")
    for name in ("q", "q_reg"):
        kind = "get_cells" if name == "q_reg" else "get_nets"
        flag = "-from" if name == "q_reg" else "-through"
        waived, _ = _build(tmp_path, files, f"{_SDC}set_false_path {flag} [{kind} {name}]\n")
        assert [r for r in waived["cdc_suspects"] if not r.get("waived_by")] == []


def test_fixture(tmp_path: Path) -> None:
    files = {"sink.vhd": ""} | {p.name: p.read_text() for p in _FIXTURE.iterdir()}
    payload, warnings = _build(tmp_path, files, files["clocks.sdc"])
    first, second = "cks[0]", "cks[1]"
    # ``v(5)`` has the name of the port ``d`` of the instance it is connected to.
    assert _rows(payload) == [
        ("d", first, second),
        ("ps", first, second),
        ("q", first, second),
        ("r", second, first),
    ]
    assert warnings == []
    root = tmp_path / "copy"
    shutil.copytree(_FIXTURE, root)
    run_build(root)
    names = {d["name"] for _, d in SqliteStore(default_db_path(root)).load()[0].nodes(data=True)}
    assert names.isdisjoint({"x", "y", "z", "px", "part", "bit2", "ck_a", "ck_b", "eks", "clear"})


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("use", ["all", "x"])
def test_the_object_of_a_package_may_be_hidden(tmp_path: Path, split: bool, use: str) -> None:
    """``x`` is not the ``q`` that the architecture declares."""
    pkg = f"{_H}package pk is signal q : std_logic; alias x is q; end;\n"
    body = _reg("ca", "q", "d") + _reg("cb", "r", "x")
    top = f"{_H}use work.pk.{use};\n{_ENTITY.format('')}{_arch(body)}"
    files = {"pk.vhd": pkg, "top.vhd": top} if split else {"top.vhd": pkg + top}
    assert _rows(_build(tmp_path, files)[0]) == []


def test_aliases_of_each_other_end(tmp_path: Path) -> None:
    pkg = f"{_H}package pk is alias x is y; end;\n"
    top = f"{_H}use work.pk.all;\n{_ENTITY.format(' alias y is x;')}"
    files = {"a.vhd": pkg, "e.vhd": top, "z.vhd": _H + _arch(_reg("ca", "x", "y"))}
    assert _build(tmp_path, files)[0]["cdc_suspects"] == []
