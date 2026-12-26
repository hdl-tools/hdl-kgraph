"""An index of a VHDL net that is a constant, a variable or a loop parameter (#664).

``v(0)`` is written on ``ca``, ``v(1)`` on ``cb``, and ``x`` is a flop on ``ca``: it
crosses if it reads ``v(1)``. Each of the forms counted as a read of all of ``v``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.graph.const_expr import eval_const_int
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LIB = "library ieee; use ieee.std_logic_1164.all;\n"
_DECLS = """
  signal v, w : std_logic_vector(1 downto 0); signal u : std_logic_vector(0 to 1);
  signal x, y, s, a, b : std_logic; signal n : integer range 0 to 1;
"""


def _reg(clock: str, body: str, decls: str = "") -> str:
    return (
        f"  process ({clock}) {decls} begin if rising_edge({clock}) then {body} end if;"
        " end process;\n"
    )


_V = _reg("ca", "v(0) <= i0;") + _reg("cb", "v(1) <= i0;")


def _crosses(root: Path) -> bool:
    """Whether the graph has a crossing; both builders and the database agree on it."""
    store = SqliteStore(default_db_path(root))
    payload: dict[str, Any] = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    assert {row["driver_domain"] for row in payload["cdc_suspects"]} <= {"cb"}
    return bool(payload["cdc_suspects"])


def _write(
    root: Path, body: str, decls: str = "", entity: str = "", package: str = "", more: str = ""
) -> None:
    root.mkdir(exist_ok=True)
    (root / "pk.vhd").write_text(f"{_LIB}package pk is {package} end package;\n")
    (root / "top.vhd").write_text(
        f"{_LIB}use work.pk.all;\nentity top is {entity}\n"
        "  port (ca, cb, i0 : in std_logic; o : out std_logic); end;\n"
    )
    # In a file of its own, which has to find the constants of the entity.
    (root / "rtl.vhd").write_text(
        f"architecture r of top is {_DECLS} {decls}\nbegin\n{body}\nend;\n{more}"
    )


def _built(root: Path, body: str, **parts: str) -> bool:
    _write(root, body, **parts)
    report = run_build(root)
    assert not report.parse_error_count
    return _crosses(root)


def _both(tmp_path: Path, text: str, **parts: str) -> tuple[bool, bool]:
    """Whether *text* crosses with ``{0}`` as 0 and as 1; ``{1}`` is the other bit."""
    out = []
    for bit in (0, 1):
        held = {
            key: value.replace("{0}", str(bit)).replace("{1}", str(1 - bit))
            for key, value in {"body": text, **parts}.items()
        }
        out.append(_built(tmp_path / str(bit), _V + held.pop("body"), **held))
    return out[0], out[1]


_ONLY_THE_BIT = False, True


@pytest.mark.parametrize(
    "parts",
    [
        {"decls": "constant K : natural := {0};"},
        {"decls": "constant K : natural := 16#{0}#;"},
        {"decls": "constant J : natural := 4; constant K : natural := (J + {0}) mod 4;"},
        {"entity": "generic (K : natural := {0});"},
        {"entity": "generic (K : natural := 2#1{0}# - 2);"},
        {"package": "constant K : natural := {0};"},
        {"package": "constant J : natural := {0}; constant K : natural := J;"},
        # The innermost declaration of the name counts.
        {"package": "constant K : natural := {1};", "decls": "constant K : natural := {0};"},
        {
            "package": "constant K : natural := {1};",
            "entity": "generic (K : natural := {0});",
        },
        {
            "entity": "generic (K : natural := {1});",
            "decls": "constant K : natural := {0};",
        },
    ],
)
def test_a_constant_as_index(tmp_path: Path, parts: dict[str, str]) -> None:
    assert _both(tmp_path, _reg("ca", "x <= v(K);"), **parts) == _ONLY_THE_BIT


@pytest.mark.parametrize("name", ["pk.K", "work.pk.K"])
def test_a_constant_with_its_package(tmp_path: Path, name: str) -> None:
    body = _reg("ca", f"x <= v({name});")
    package = "constant K : natural := {0};"
    assert _both(tmp_path, body, package=package) == _ONLY_THE_BIT


@pytest.mark.parametrize(
    "index",
    ["16#{0}#", "2#{0}#", "1_0 - 10 + {0}", "v'low + {0}", "v'length - 2 + {0}", "v'right + {0}"],
)
def test_a_literal_or_an_attribute_as_index(tmp_path: Path, index: str) -> None:
    assert _both(tmp_path, _reg("ca", f"x <= v({index});")) == _ONLY_THE_BIT


def test_the_ends_of_a_net(tmp_path: Path) -> None:
    for name, crosses in (("low", False), ("right", False), ("high", True), ("left", True)):
        assert _built(tmp_path / name, _V + _reg("ca", f"x <= v(v'{name});")) is crosses, name


@pytest.mark.parametrize(
    ("decls", "body"),
    [
        ("variable k : integer;", "k := {0}; x <= v(k);"),
        ("variable k : integer;", "k := {1}; k := 1 - k; x <= v(k);"),
        ("variable k : integer := {0};", "x <= v(k);"),
        ("constant k : integer := {0};", "x <= v(k);"),
        ("variable k : integer;", "if i0 = '1' then k := {0}; else k := {0}; end if; x <= v(k);"),
        ("", "for k in {0} to {0} loop x <= v(k); end loop;"),
        ("", "for k in {0} downto {0} loop x <= v(k); end loop;"),
        ("", "for k in 2 to 3 loop if k = 2 then x <= v({0}); end if; end loop;"),
        ("", "for k in {1} to {1} loop x <= v(1 - k); end loop;"),
        # It hides the constant of the architecture, which is another bit.
        ("constant C : integer := {0};", "x <= v(C);"),
        ("", "for C in {0} to {0} loop x <= v(C); end loop;"),
    ],
)
def test_a_variable_or_loop_parameter_as_index(tmp_path: Path, decls: str, body: str) -> None:
    hidden = "constant C : integer := {1};"
    text = _reg("ca", body, decls)
    assert _both(tmp_path, text, decls=hidden) == _ONLY_THE_BIT


@pytest.mark.parametrize(
    ("decls", "body"),
    [
        # The bit of ``cb`` is read on some way, or may be.
        ("variable k : integer := 0;", "x <= v(k); k := 1 - k;"),
        ("variable k : integer := 0;", "k := 0; if i0 = '1' then k := 1; end if; x <= v(k);"),
        (
            "variable k : integer := 0;",
            "k := 0; for j in 0 to 1 loop x <= v(k); k := 1; end loop;",
        ),
        ("variable k : integer := 0;", "k := 0; k := n; x <= v(k);"),
        ("variable k : integer := 0;", "k := 0; set(k); x <= v(k);"),
        (
            "variable k : integer := 0; procedure p is begin k := 1; end;",
            "k := 0; p; x <= v(k);",
        ),
        ("", "for k in v'range loop w(k) <= v(k); end loop;"),
        ("", "for k in 0 to 1 loop w(k) <= v(k); end loop;"),
        ("", "for k in 0 to n loop x <= v(k); end loop;"),
    ],
)
def test_a_value_that_is_not_certain(tmp_path: Path, decls: str, body: str) -> None:
    assert _built(tmp_path, _V + _reg("ca", body, decls)) is True


@pytest.mark.parametrize(
    "parts",
    [
        {"package": "constant K : natural;"},  # its value is in the body
        {"decls": "function K return natural is begin return 1; end;"},
        {"package": "constant K : natural := 0;", "decls": "signal K : natural;"},
        {"decls": "constant K : natural := K;"},
    ],
)
def test_a_name_without_a_known_value(tmp_path: Path, parts: dict[str, str]) -> None:
    assert _built(tmp_path, _V + _reg("ca", "x <= v(K);"), **parts) is True


def test_a_name_of_two_packages(tmp_path: Path) -> None:
    """Neither is visible (IEEE 1076 12.4), so nothing is assumed."""
    more = "package q is constant K : natural := 0; end;\n"
    _write(tmp_path, _V + _reg("ca", "x <= v(K);"), package="constant K : natural := 0;", more=more)
    top = tmp_path / "top.vhd"
    top.write_text(top.read_text().replace("use work.pk.all;", "use work.pk.all; use work.q.all;"))
    run_build(tmp_path)
    assert _crosses(tmp_path) is True


def test_the_generic_of_an_instance(tmp_path: Path) -> None:
    """The index is of every value that an instance gives the generic."""
    pick = (
        f"{_LIB}entity pick is generic (K : natural := 0);\n"
        "  port (c : in std_logic; d : in std_logic_vector(1 downto 0); q : out std_logic); end;\n"
        "architecture r of pick is constant J : natural := K; begin\n"
        "  process (c) begin if rising_edge(c) then q <= d(J); end if; end process;\nend;\n"
    )
    body = "u1 : entity work.pick generic map (K => 16#{0}#) port map (ca, v, x);"
    assert _both(tmp_path, body, more=pick) == _ONLY_THE_BIT


def test_architectures_of_one_name_in_one_file(tmp_path: Path) -> None:
    """Each has constants of its own."""
    other = (
        f"{_LIB}entity other is port (c : in std_logic; q : out std_logic); end;\n"
        "architecture r of other is constant K : natural := {1};\n"
        "  signal v : std_logic_vector(1 downto 0); begin q <= v(K); end;\n"
    )
    decls = "constant K : natural := {0};"
    body = _reg("ca", "x <= v(K);")
    assert _both(tmp_path, body, decls=decls, more=other) == _ONLY_THE_BIT


def test_a_port_is_declared_in_the_entity(tmp_path: Path) -> None:
    """``K`` of the range is the generic, in the index it is that of the architecture."""
    sub = (
        f"{_LIB}entity sub is generic (K : natural := 1);\n"
        "  port (c : in std_logic; d : in std_logic_vector(K downto 0); q : out std_logic); end;\n"
        "architecture r of sub is constant K : natural := {0}; begin\n"
        "  process (c) begin if rising_edge(c) then q <= d(K); end if; end process;\nend;\n"
    )
    body = "u1 : entity work.sub port map (ca, v, x);"
    assert _both(tmp_path, body, more=sub) == _ONLY_THE_BIT


# -- copies ---------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "body",
    [
        "w <= (1 => v(1), 0 => v(0));" + _reg("ca", "x <= w({0});"),
        "w <= (0 => v(0), 1 => v(1));" + _reg("ca", "x <= w({0});"),
        "u <= (0 => v(1), 1 => v(0));" + _reg("ca", "x <= u({1});"),
        "w <= (0 => v(0), others => v(1));" + _reg("ca", "x <= w({0});"),
        "w <= (v(1), others => v(0));" + _reg("ca", "x <= w({0});"),
        "u <= (v(1), others => v(0));" + _reg("ca", "x <= u({1});"),
        "(b, a) <= v; w <= b & a;" + _reg("ca", "x <= w({0});"),
        "(w(0), a) <= v; w(1) <= a;" + _reg("ca", "x <= w({1});"),
    ],
)
def test_an_aggregate(tmp_path: Path, body: str) -> None:
    assert _both(tmp_path, body) == _ONLY_THE_BIT


@pytest.mark.parametrize(
    "body",
    [
        "w <= (n => v(1), others => v(0));",
        "w <= (0 => v(1) and i0 -- the bit\n, 1 => '0');",
        "w <= (0 => v(1), 1 => v(0)) when i0 = '1' else (0 => v(0), 1 => v(1));",
        "w <= (0 to 1 => v(1));",
        "(0 => a, 1 => b) <= v; w <= b & b;",
    ],
)
def test_an_aggregate_that_is_not_read(tmp_path: Path, body: str) -> None:
    assert _built(tmp_path, _V + body + _reg("ca", "x <= w(0);")) is True


_REC = (
    "type rec is record a : std_logic; b : std_logic; d : std_logic_vector(1 downto 0); end record;"
)
_FIELDS = _reg("ca", "f.a <= i0;") + _reg("cb", "f.b <= i0;")
_THRU = (
    f"{_LIB}use work.pk.all;\nentity thru is port (d : in rec; q : out rec); end;\n"
    "architecture r of thru is signal m : rec; begin m <= d; q <= m; end;\n"
)


@pytest.mark.parametrize(
    ("body", "fields"),
    [
        ("g <= f;", ("a", "b")),
        ("g <= e; e <= f;", ("a", "b")),
        ('g <= (a => f.a, b => f.b, d => "00");', ("a", "b")),
        ("g <= (b => f.a, d => (others => '0'), a => f.b);", ("b", "a")),
        ("g <= (a => f.a and i0, b => f.b, d => v);", ("a", "b")),
        ("u1 : entity work.thru port map (f, g);", ("a", "b")),
        ("g.d(0) <= f.a; g.d(1) <= f.b; e <= g;", ("d(0)", "d(1)")),
    ],
)
def test_a_record_is_copied(tmp_path: Path, body: str, fields: tuple[str, str]) -> None:
    """Field by field, also through ports of the type."""
    of = "e" if "e <= g" in body else "g"
    found = [
        _built(
            tmp_path / str(n),
            _FIELDS + body + _reg("ca", f"x <= {of}.{field};"),
            decls="signal e, f, g : rec;",
            package=_REC,
            more=_THRU,
        )
        for n, field in enumerate(fields)
    ]
    assert found == [False, True]


@pytest.mark.parametrize("value", ["pass(f.b)", "f.a xor f.b", "f.a and pass(f.b)"])
def test_a_field_of_more_than_a_copy(tmp_path: Path, value: str) -> None:
    """What a function or an operator reads is not lost."""
    function = "function pass(s : std_logic) return std_logic is begin return s; end;"
    body = _FIELDS + f"g <= (a => {value}, b => f.a, d => v);" + _reg("ca", "x <= g.a;")
    decls = f"signal f, g : rec; {function}"
    assert _built(tmp_path, body, decls=decls, package=_REC) is True


def test_an_array_type_with_a_range(tmp_path: Path) -> None:
    body = _reg("ca", "p(0) <= i0;") + _reg("cb", "p(1) <= i0;") + "q <= p;"
    decls = "type two is array (0 to 1) of std_logic; signal p, q : two;"
    found = [
        _built(tmp_path / str(bit), body + _reg("ca", f"x <= q({bit});"), decls=decls)
        for bit in (0, 1)
    ]
    assert found == [False, True]


def test_an_attribute_reads_no_value(tmp_path: Path) -> None:
    """``v'length`` is of the type; ``v'last_value`` is a value of each bit."""
    body = _V + _reg("ca", "n <= v'length - 2;")
    assert _built(tmp_path / "length", body) is False
    assert _built(tmp_path / "value", _V + _reg("ca", "w <= v'last_value;")) is True


def test_update_follows_a_package(tmp_path: Path) -> None:
    """Only the file of the constant changes."""
    body = _V + _reg("ca", "x <= v(K);")
    assert _built(tmp_path, body, package="constant K : natural := 0;") is False
    package = tmp_path / "pk.vhd"
    package.write_text(package.read_text().replace(":= 0", ":= 1"))
    run_update(tmp_path)
    assert _crosses(tmp_path) is True


@pytest.mark.parametrize(
    ("text", "value"),
    [("16#1F#", 31), ("2#1010_1010#", 170), ("16#F#E1", 240), ("2#12#", None), ("7 mod 4", 3)],
)
def test_vhdl_literals(text: str, value: int | None) -> None:
    assert eval_const_int(text, ci=True) == value
