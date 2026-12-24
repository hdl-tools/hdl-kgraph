"""A register that loads its own value back is one flop (#621).

``if (en) q <= a_q; else q <= q;`` was a two-stage synchronizer; it has to
read like ``if (en) q <= a_q;``. A register one bit of which loads another
(``s <= {s[0], a_q};``) is two flops, as before.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.holds import declared_range
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_LINE = "always_ff @(posedge cb) if (en) q <= a_q; else q <= q;"
_NONE, _CHAIN = "no_synchronizer", "logic_in_chain"


def _payload(root: Path) -> dict[str, Any]:
    """The clock summary, on which both builders and the database agree."""
    run_build(root)
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return payload


def _verdicts(root: Path) -> list[tuple[str, str, int | None]]:
    """``(net, verdict, stages)`` of each crossing."""
    return sorted(
        (e["signal_name"], s["kind"], s["stages"])
        if (s := e["synchronizer"])
        else (e["signal_name"], e["why"], None)
        for e in _payload(root)["cdc_suspects"]
    )


def _crossings(root: Path, fixtures_dir: Path, body: str) -> list[tuple[str, str, int | None]]:
    root.mkdir(exist_ok=True)
    text = (fixtures_dir / "cdc_hold" / "top.sv").read_text()
    assert text.count(f"  {_LINE}\n") == 1
    (root / "top.sv").write_text(text.replace(f"  {_LINE}\n", f"  {body}\n"))
    return _verdicts(root)


def _ff(body: str) -> str:
    return f"always_ff @(posedge cb) begin {body} end"


@pytest.mark.parametrize(
    "body",
    [
        _LINE,
        _ff("if (!en) q <= q; else q <= a_q;"),
        _ff("q <= q; if (en) q <= a_q;"),
        _ff("case (en) 1: q <= a_q; default: q <= q; endcase"),
        "always_ff @(posedge cb or negedge rst_n)\n"
        "    if (!rst_n) q <= 0; else if (en) q <= a_q; else q <= q;",
        _ff("if (en) q <= a_q; else q <= (q);"),
        _ff("if (en) q <= a_q; else q <= {q};"),
        # Through nets that only copy it.
        _ff("if (en) q <= a_q; else q <= n;") + " assign n = q;",
        _ff("if (en) q <= a_q; else q <= n;") + " assign m = q; assign n = m;",
        _ff("if (en) q <= a_q; else q <= n;") + " always_comb n = q;",
        _ff("if (en) q <= a_q; else q <= n;") + " always_comb begin n = q; if (e) n = d; end",
        _ff("if (en) q <= a_q; else q <= w;") + " wire w = q;",
        _ff("if (en) q <= a_q; else q <= n;") + " buf b (n, q);",
        # The next value first.
        _ff("n = q; if (en) n = a_q; q <= n;"),
        "task automatic load(input logic i); if (en) q <= i; else q <= q; endtask\n"
        "  always_ff @(posedge cb) load(a_q);",
        # A bit of a bus.
        _ff("if (en) s[0] <= a_q; else s <= s;"),
        _ff("if (en) s[0] <= a_q; else s[0] <= s[0];"),
        _ff("if (en) s[0] <= a_q; else s <= s[1:0];"),
        _ff("if (en) s[0] <= a_q; else s <= {s[1], s[0]};"),
        _ff("s <= {s[1], a_q};"),
        _ff("if (en) s[0] <= a_q; else s <= t;") + " assign t = s;",
        _ff("t = s; if (en) t[0] = a_q; s <= t;"),
        _ff("if (en) u.a <= a_q; else u <= u;"),
        _ff("if (en) u.a <= a_q; else u.a <= u.a;"),
    ],
)
def test_a_written_hold_is_no_stage(tmp_path: Path, fixtures_dir: Path, body: str) -> None:
    assert _crossings(tmp_path, fixtures_dir, body) == [("a_q", _NONE, None)]


def test_a_hold_in_a_cell_and_of_a_bus(tmp_path: Path, fixtures_dir: Path) -> None:
    body = "cell_en c (.ck(cb), .en(en), .d(a_q), .q(q));"
    assert _crossings(tmp_path / "a", fixtures_dir, body) == [("d", _NONE, None)]
    body = _ff("if (en) qv <= r_q; else qv <= qv;")
    assert _crossings(tmp_path / "b", fixtures_dir, body) == [("r_q", _NONE, None)]


@pytest.mark.parametrize(
    ("held", "plain", "verdict"),
    [
        ("if (en) m <= a_q; else m <= m; q <= m;", "if (en) m <= a_q; q <= m;", "n_flop"),
        ("m <= a_q; if (en) q <= m; else q <= q;", "m <= a_q; if (en) q <= m;", "n_flop"),
        ("m <= m; q <= q; if (en) begin m <= a_q; q <= m; end",
         "if (en) begin m <= a_q; q <= m; end", "n_flop"),
        ("if (en) m <= a_q; else m <= m; q <= m & d;", "if (en) m <= a_q; q <= m & d;", _CHAIN),
        ("if (en) q <= ~a_q; else q <= q;", "if (en) q <= ~a_q;", _NONE),
        ("if (en) m <= ~a_q; else m <= m; q <= m;", "if (en) m <= ~a_q; q <= m;", "n_flop"),
        # A handshake: `n` is the synchronized request.
        ("m <= a_q; n <= m; if (n) qv <= r_q; else qv <= qv;",
         "m <= a_q; n <= m; if (n) qv <= r_q;", "handshake"),
    ],
)  # fmt: skip
def test_a_hold_reads_as_if_not_written(
    tmp_path: Path, fixtures_dir: Path, held: str, plain: str, verdict: str
) -> None:
    found = _crossings(tmp_path / "a", fixtures_dir, _ff(held))
    assert found == _crossings(tmp_path / "b", fixtures_dir, _ff(plain))
    assert verdict in {row[1] for row in found}


def test_a_hold_in_the_first_flop_of_two_processes(tmp_path: Path, fixtures_dir: Path) -> None:
    """A reader in logic is seen again: the hold had covered it."""
    body = _ff("if (en) m <= a_q; else m <= m;") + " " + _ff("q <= m;")
    assert _crossings(tmp_path / "a", fixtures_dir, body) == [("a_q", "n_flop", 2)]
    body += " assign p = m & d;"
    assert _crossings(tmp_path / "b", fixtures_dir, body) == [("a_q", _CHAIN, None)]


@pytest.mark.parametrize(
    "body",
    [
        _ff("s <= {s[0], a_q};"),
        _ff("s <= {a_q, s[1]};"),
        _ff("v <= {v[1:0], a_q};"),
        _ff("s[0] <= a_q; s[1] <= s[0];"),
        _ff("v[0] <= a_q; v[2:1] <= v[1:0];"),
        _ff("v[0] <= a_q; for (int i = 1; i < 3; i++) v[i] <= v[i-1];"),
        _ff("{s[1], s[0]} <= {s[0], a_q};"),
        _ff("u.a <= a_q; u.b <= u.a;"),
        _ff("if (en) s <= {s[0], a_q}; else s <= s;"),
        _ff("if (en) begin s[0] <= a_q; s[1] <= s[0]; end else s <= s;"),
        _ff("if (en) s <= {s[0], a_q}; else s <= t;") + " assign t = s;",
        _ff("s[0] <= a_q; s[1] <= n;") + " assign n = s[0];",
        "localparam N = 2; logic [N-1:0] w; " + _ff("w <= {w[N-2:0], a_q};"),
        "logic w [2]; " + _ff("if (en) begin w[0] <= a_q; w[1] <= w[0]; end else w <= w;"),
        "task automatic move(input logic i); s <= {s[0], i}; endtask\n"
        "  always_ff @(posedge cb) move(a_q);",
        "cell_en c (cb, en, a_q, s[0]), k (cb, en, s[0], s[1]);",
    ],
)
def test_a_shift_register_is_still_two_flops(tmp_path: Path, fixtures_dir: Path, body: str) -> None:
    found = _crossings(tmp_path, fixtures_dir, body)
    assert [row[1] for row in found] == ["n_flop"]


def test_a_toggle_is_no_hold(tmp_path: Path, fixtures_dir: Path) -> None:
    task = "task automatic flip(input logic i, output logic o); o = ~i; endtask\n  "
    for k, body in enumerate(
        (
            _ff("if (en) q <= a_q; else q <= n;") + " assign n = ~q;",
            _ff("if (en) q <= a_q; else q <= ~q;"),
            task + _ff("n = q; if (en) q <= a_q; else begin flip(q, n); q <= n; end"),
        )
    ):
        found = _crossings(tmp_path / str(k), fixtures_dir, body)
        assert found == [("a_q", _CHAIN, None)]


@pytest.mark.parametrize("load", ["en ? a_q : q", "q | a_q"])
def test_a_value_in_logic_stays_logic(tmp_path: Path, fixtures_dir: Path, load: str) -> None:
    assert _crossings(tmp_path, fixtures_dir, _ff(f"q <= {load};")) == [("a_q", _CHAIN, None)]


@pytest.mark.parametrize("fixture", ["async_fifo/sync_async_fifo.sv", "sync_handshake.sv"])
def test_holds_in_pointers_and_requests_change_nothing(
    tmp_path: Path, fixtures_dir: Path, fixture: str
) -> None:
    """Each register of a gray-pointer FIFO and of a handshake writes its
    hold out: nothing depends on it."""
    text = (fixtures_dir / fixture).read_text()
    lines = []
    for line in text.splitlines():
        lines.append(line)
        head, found, _rest = line.partition("else begin")
        if found and not _rest.strip():
            lines.append("      @HOLD@")
    held = "\n".join(lines)
    parts = held.split("@HOLD@")
    for k in range(1, len(parts)):
        block = parts[k].split("\n  end")[0]
        targets = {
            row.split("<=")[0].strip() for row in block.splitlines() if row.strip()[:1].isalpha()
            and "<=" in row and "if" not in row and "[" not in row.split("<=")[0]
        }  # fmt: skip
        parts[k] = " ".join(f"{name} <= {name};" for name in sorted(targets)) + parts[k]
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "top.sv").write_text(text)
    (tmp_path / "b" / "top.sv").write_text("".join(parts))
    assert _verdicts(tmp_path / "a") == _verdicts(tmp_path / "b")


def test_vhdl_registers(tmp_path: Path) -> None:
    """A concurrent register already left its hold out (#519)."""
    head = (
        "library ieee; use ieee.std_logic_1164.all;\n"
        "entity top is port (ca, cb, d, en : in std_logic; q : out std_logic); end;\n"
        "architecture a of top is signal a_q, m, n : std_logic; begin\n"
        "  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;\n"
    )
    for name, body, two in (
        ("own", "m <= a_q when rising_edge(cb) else m; q <= m;", False),
        ("net", "n <= m; m <= a_q when rising_edge(cb) else n; q <= m;", False),
        ("two", "m <= a_q when rising_edge(cb) else m; q <= m when rising_edge(cb);", True),
    ):
        (tmp_path / name).mkdir()
        (tmp_path / name / "top.vhd").write_text(f"{head}  {body}\nend;\n")
        assert [row[1] == "n_flop" for row in _verdicts(tmp_path / name)] == [two]


def _holds(body: str) -> list[list[list[str]]]:
    text = (
        "module m(input logic ck, a, b, input logic [1:0] w);\n logic q, n, p;"
        f" logic [3:0] s, t; ty x, y;\n {body}\nendmodule\n"
    )
    ir = SystemVerilogParser().parse(Path("m.sv"), text)
    assert ir.parse_error_count == 0
    return [n.attrs["holds"] for n in ir.nodes if n.kind.value == "process" and "holds" in n.attrs]


@pytest.mark.parametrize(
    ("body", "holds"),
    [
        ("q <= a;", []),
        ("q <= q;", [["q", "q"]]),
        ("q <= n; p <= q;", []),
        ("{q, p} <= {q, a};", [["q", "q"]]),
        ("{q, p} <= {p, q};", []),
        ("{q, x} <= {q, x};", [["q", "q"], ["x", "x"]]),
        ("s <= {s[3:1], a};", [["s", "s"]]),
        ("s <= {s[3:2], w};", [["s", "s"]]),
        ("s <= {s[2:0], a};", []),
        ("s <= {s[3:1], 1'b0};", [["s", "s"]]),
        ("s <= {s[3:1], K};", []),
        ("s <= s[2:1];", []),
        ("s[3:2] <= s[1:0];", []),
        ("x <= y; y <= x;", []),
        ("x <= {x};", [["x", "x"]]),
        ("x[1:0] <= x;", []),
        ("q <= q; s <= {s[0], s[3:1]};", [["q", "q"]]),
        # A local variable is no net of its name.
        ("logic n; n = q; n = a; q <= n;", [["q", "q"]]),
    ],
)
def test_the_holds_of_a_process(body: str, holds: list[list[str]]) -> None:
    assert _holds(f"always_ff @(posedge ck) begin {body} end") == ([holds] if holds else [])


@pytest.mark.parametrize(
    ("body", "holds"),
    [
        ("assign t = s;", [["s", "t"], ["s", "s"]]),
        ("assign t = {s[3:1], a};", [["s", "t"], ["s", "s"]]),
        ("assign t = {s[2:0], a};", []),
        ("assign t[0] = s[0]; assign t[1] = s[0];", []),
        ("assign t = {4{a}}; assign n = s[0];", []),
        ("assign n = s[0]; assign t[1] = n;", []),
        ("assign t = ~s;", []),
    ],
)
def test_the_holds_through_a_net(body: str, holds: list[list[str]]) -> None:
    found = _holds(f"{body} always_ff @(posedge ck) if (b) s <= w; else s <= t;")
    assert found == ([sorted(holds)] if holds else [])


@pytest.mark.parametrize(
    ("type_text", "unpacked", "bits"),
    [
        ("logic", "", (0, 1)),
        ("", "", (0, 1)),
        ("logic [3:0]", "", (0, 4)),
        ("reg signed [4:2]", "", (2, 3)),
        ("input logic", "", (0, 1)),
        ("logic [0:3]", "", None),
        ("logic [W-1:0]", "", None),
        ("logic [1:0][3:0]", "", None),
        ("logic", "[2]", None),
        ("byte", "", None),
        ("state_t", "", None),
    ],
)
def test_the_bits_of_a_declaration(
    type_text: str, unpacked: str, bits: tuple[int, int] | None
) -> None:
    assert declared_range(type_text, unpacked) == bits
