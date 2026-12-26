"""The verdict on a synchronizer whose output is one bit of a vector (#685).

The walk behind the first flop followed the whole vector: with a second cell on
another bit the net had several readers, which is inconclusive, and the attribute
of the flop alone then made it ``n_flop``, whatever its own reader did. Every form
is compared with the same design on separate nets.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_FIXTURE = "cdc_synchronizer_bits"
_Z = "always_ff @(posedge cb) z <= ov[0] & pe;"
_Y = "always_ff @(posedge cb) y <= ov[1];"
_X = "always_ff @(posedge cb) if (en[1]) x <= dd;"
_U = "at u(.ck(cb), .d(a), .q(ov[0]));"
_U2 = "at2 u2(.ck(cb), .d(b), .q(ov[1]));"
_VECTORS = "logic [1:0] ov, en;"
_ATTRIBUTE = '(* ASYNC_REG = "TRUE" *) '
_RIGHT, _LOGIC = "n_flop", "logic_in_chain"


def _build(root: Path, fixtures_dir: Path, text: str, name: str = "top.sv") -> dict[str, Any]:
    root.mkdir(exist_ok=True)
    (root / name).write_text(text)
    (root / "c.sdc").write_text((fixtures_dir / _FIXTURE / "clocks.sdc").read_text())
    assert run_build(root).parse_error_count == 0
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _text(fixtures_dir: Path, *edits: tuple[str, str], attribute: bool = True) -> str:
    text = (fixtures_dir / _FIXTURE / "top.sv").read_text()
    for old, new in edits:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text if attribute else text.replace(_ATTRIBUTE, "")


def _verdicts(payload: dict[str, Any], text: str) -> dict[str, str]:
    """The register or net each crossing comes from -> its verdict."""
    lines = text.splitlines()
    out: dict[str, str] = {}
    for row in payload["cdc_suspects"]:
        launch = lines[int(row["driver_id"].rsplit("@", 1)[1]) - 1]
        found = row["synchronizer"]["kind"] if row.get("synchronizer") else row["why"]
        name = launch.split("<=")[0].split()[-1]
        assert name not in out, name
        out[name] = found
    return out


def _nets(text: str) -> str:
    """The same design with a net for each bit."""
    for name in ("ov", "en"):
        text = text.replace(f"{name}[0]", f"{name}0").replace(f"{name}[1]", f"{name}1")
    return text.replace(_VECTORS, "logic ov0, ov1, en0, en1;")


@pytest.mark.parametrize("attribute", [True, False])
@pytest.mark.parametrize(
    ("edits", "u", "u2"),
    [
        ([], _LOGIC, _RIGHT),
        ([(_Z, _Z.replace(" & pe", ""))], _RIGHT, _RIGHT),
        ([(_VECTORS, "logic [0:1] ov; logic [1:0] en;")], _LOGIC, _RIGHT),
        ([(_VECTORS, "logic ov [2]; logic [1:0] en;")], _LOGIC, _RIGHT),
        (
            [(_Y, "logic w;\n  assign w = ov[1];\n  always_ff @(posedge cb) y <= w;")],
            _LOGIC,
            _RIGHT,
        ),
        (
            [(_Z, "logic w;\n  assign w = ov[0];\n  always_ff @(posedge cb) z <= w & pe;")],
            _LOGIC,
            _RIGHT,
        ),
        (
            [(_Z, "logic w;\n  assign w = ov[0] & pe;\n  always_ff @(posedge cb) z <= w;")],
            _LOGIC,
            _RIGHT,
        ),
        ([(_Z, "always_ff @(posedge cb) if (ov[0]) z <= pe;")], _LOGIC, _RIGHT),
        # Two instances of one module.
        ([("at2 u2(", "at u2(")], _LOGIC, _RIGHT),
        # Flops of the module itself in place of the cells.
        (
            [
                (_U, "always_ff @(posedge cb) ov[0] <= a;"),
                (_U2, "always_ff @(posedge cb) ov[1] <= b;"),
            ],
            _LOGIC,
            None,
        ),
    ],
)
def test_each_bit_has_the_verdict_of_a_net(
    tmp_path: Path,
    fixtures_dir: Path,
    attribute: bool,
    edits: list[tuple[str, str]],
    u: str,
    u2: str,
) -> None:
    text = _text(fixtures_dir, *edits, attribute=attribute)
    found = _verdicts(_build(tmp_path / "bits", fixtures_dir, text), text)
    assert (found["a"], found["b"]) == (u, u2 or _RIGHT)
    if "ov [2]" not in text and "[0:1]" not in text:
        nets = _nets(text)
        same = _verdicts(_build(tmp_path / "nets", fixtures_dir, nets), nets)
        assert {name: same[name] for name in found} == found


@pytest.mark.parametrize("attribute", [True, False])
@pytest.mark.parametrize(
    "edits",
    [
        # Which bit is read is not known: both cells may have logic behind them.
        [(_Z, "always_ff @(posedge cb) z <= ov[pd] & pe;")],
        [(_Z, "always_ff @(posedge cb) z <= ^ov;")],
        # One process reads both bits.
        [(_Z, ""), (_Y, "always_ff @(posedge cb) begin z <= ov[0] & pe; y <= ov[1]; end")],
    ],
)
def test_a_bit_that_is_not_known_gives_the_stricter_verdict(
    tmp_path: Path, fixtures_dir: Path, edits: list[tuple[str, str]], attribute: bool
) -> None:
    text = _text(fixtures_dir, *edits, attribute=attribute)
    found = _verdicts(_build(tmp_path, fixtures_dir, text), text)
    assert (found["a"], found["b"]) == (_LOGIC, _LOGIC)


@pytest.mark.parametrize(
    ("second", "verdict"),
    [
        # Several flops are no logic, so the attribute decides.
        ("y <= ov0;", _RIGHT),
        # Logic is: no attribute overrides it, also behind a buffer.
        ("y <= ov0 & pe;", _LOGIC),
        ("y <= w & pe;", _LOGIC),
        ("y <= v;", _LOGIC),
    ],
)
def test_a_net_with_two_readers(
    tmp_path: Path, fixtures_dir: Path, second: str, verdict: str
) -> None:
    buffers = "logic w, v;\n  assign w = ov0;\n  assign v = w | pd;\n  "
    text = _nets(_text(fixtures_dir, (_Z, _Z.replace(" & pe", "")), (_U2, "")))
    text = text.replace("always_ff @(posedge cb) y <= ov1;", f"always_ff @(posedge cb) {second}")
    if second in ("y <= w & pe;", "y <= v;"):
        text = text.replace(
            "  always_ff @(posedge cb) z <=", f"  {buffers}always_ff @(posedge cb) z <="
        )
    found = _verdicts(_build(tmp_path, fixtures_dir, text), text)
    assert found["a"] == verdict


@pytest.mark.parametrize(
    ("body", "verdict"),
    [
        # A bus whose bits are all used right, read as one.
        (
            "for (genvar i = 0; i < 2; i++) begin : g\n    at u(.ck(cb), .d(a), .q(ov[i]));\n  end",
            _RIGHT,
        ),
        ("at u [1:0] (.ck(cb), .d(a), .q(ov));", _RIGHT),
        # Logic behind one bit of it.
        (
            "for (genvar i = 0; i < 2; i++) begin : g\n    at u(.ck(cb), .d(a), .q(ov[i]));\n"
            "  end\n  always_ff @(posedge cb) x <= ov[1] & pe;",
            _LOGIC,
        ),
    ],
)
def test_cells_in_a_loop_or_an_array(
    tmp_path: Path, fixtures_dir: Path, body: str, verdict: str
) -> None:
    text = _text(
        fixtures_dir,
        (_U, body),
        (_U2, ""),
        (_Y, ""),
        (_X, ""),
        (" x);", " x, output logic [1:0] v);"),
    )
    text = text.replace(_Z, "always_ff @(posedge cb) v <= ov;")
    found = _verdicts(_build(tmp_path, fixtures_dir, text), text)
    assert found["a"] == verdict


@pytest.mark.parametrize("attribute", [True, False])
def test_a_part_select(tmp_path: Path, fixtures_dir: Path, attribute: bool) -> None:
    text = _text(
        fixtures_dir,
        (_VECTORS, "logic [3:0] ov; logic [1:0] en;"),
        (_U2, _U2.replace("ov[1]", "ov[3]")),
        (_Z, "always_ff @(posedge cb) z <= &ov[1:0];"),
        (_Y, "always_ff @(posedge cb) y <= ov[3:3];"),
        attribute=attribute,
    )
    found = _verdicts(_build(tmp_path, fixtures_dir, text), text)
    assert (found["a"], found["b"]) == (_LOGIC, _RIGHT)


@pytest.mark.parametrize(
    ("enable", "verdict"),
    [
        ("en[1]", "no_synchronizer"),
        ("en[0]", "handshake"),
        ("en[pd]", "no_synchronizer"),
        ("w", "no_synchronizer"),
    ],
)
def test_the_synchronized_bit_qualifies_data_not_another_one(
    tmp_path: Path, fixtures_dir: Path, enable: str, verdict: str
) -> None:
    """``en[0]`` is synchronized, ``en[1]`` has one flop: data loaded under
    ``en[1]`` read ``handshake`` all the same."""
    text = _text(
        fixtures_dir, (_X, f"logic w;\n  assign w = en[1];\n  {_X.replace('en[1]', enable)}")
    )
    assert _verdicts(_build(tmp_path, fixtures_dir, text), text)["dd"] == verdict


@pytest.mark.parametrize(
    "enable",
    [
        "logic s = 0;\n  always_ff @(posedge cb) s <= en[1];",  # a value at start is no driver
        "logic s, t;\n  assign s = t;\n  always_ff @(posedge cb) t <= en[1];",
    ],
)
def test_a_request_stays_one(tmp_path: Path, fixtures_dir: Path, enable: str) -> None:
    text = _text(fixtures_dir, (_X, f"{enable}\n  always_ff @(posedge cb) if (s) x <= dd;"))
    assert _verdicts(_build(tmp_path, fixtures_dir, text), text)["dd"] == "handshake"


@pytest.mark.parametrize("nets", [False, True])
@pytest.mark.parametrize(("bit", "verdict"), [("ov[0]", _RIGHT), ("ov[1]", _LOGIC)])
def test_two_instances_of_a_reader_on_one_bit_are_two_readers(
    tmp_path: Path, fixtures_dir: Path, bit: str, verdict: str, nets: bool
) -> None:
    """Two instances of one module are one process in the graph: two flops behind
    ``ov[1]`` fan out as two modules would, one flop on each bit does not."""
    text = _text(
        fixtures_dir,
        (_Z, "rd r0(.ck(cb), .d(ov[1]), .q(z));"),
        (_Y, f"rd r1(.ck(cb), .d({bit}), .q(y));"),
        attribute=False,
    )
    text += "module rd(input logic ck, d, output logic q);\n"
    text += "  always_ff @(posedge ck) q <= d;\nendmodule\n"
    text = _nets(text) if nets else text
    found = _verdicts(_build(tmp_path, fixtures_dir, text), text)
    assert found["b"] == verdict


def test_the_bits_of_a_vhdl_vector(tmp_path: Path, fixtures_dir: Path) -> None:
    """Logic behind ``ov(0)`` is none behind ``ov(1)`` (#796)."""
    head = "library ieee;\nuse ieee.std_logic_1164.all;\n"
    cell = (
        f"{head}entity at is port (ck, d : in std_logic; q : out std_logic); end entity;\n"
        "architecture rtl of at is\n  signal m : std_logic;\nbegin\n"
        "  process (ck) begin if rising_edge(ck) then m <= d; end if; end process;\n"
        "  q <= m;\nend architecture;\n"
    )
    clocked = "  process ({}) begin if rising_edge({}) then {}; end if; end process;\n"
    text = (
        f"{cell}{head}"
        "entity top is port (ca, cb, pd, pe : in std_logic; z, y : out std_logic); end entity;\n"
        "architecture rtl of top is\n  signal a, b : std_logic;\n"
        "  signal ov : std_logic_vector(1 downto 0);\nbegin\n"
        + clocked.format("ca", "ca", "a <= pd")
        + clocked.format("ca", "ca", "b <= pd")
        + "  u : entity work.at port map (ck => cb, d => a, q => ov(0));\n"
        "  u2 : entity work.at port map (ck => cb, d => b, q => ov(1));\n"
        + clocked.format("cb", "cb", "z <= ov(0) and pe")
        + clocked.format("cb", "cb", "y <= ov(1)")
        + "end architecture;\n"
    )
    payload = _build(tmp_path, fixtures_dir, text, "top.vhd")
    assert sorted(
        (row.get("why") or "", (row["synchronizer"] or {}).get("stages") or 0)
        for row in payload["cdc_suspects"]
    ) == [("", 2), ("logic_in_chain", 0)]
