"""A crossing is waived only when every register that launches it is (#517).

Registers of one clock that reach a capturing process through common logic
make one crossing, named after the nearest. A false path from that one waived
the whole crossing, though the others' paths are still timed; one from another
register did nothing, silently. Now the crossing stays listed under a register
that is timed, and its ``waived_launchers`` name those that are not.
NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.graph.summary import MAX_WAIVED_LAUNCHERS
from hdl_kgraph.pipeline import (
    CDC_READING,
    CDC_READING_META,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_waive_launchers"


def _write(root: Path, fixtures_dir: Path, design: str, *lines: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / design, root / design)
    sdc = (fixtures_dir / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(sdc + "".join(f"set_false_path {line}\n" for line in lines))


def _payload(root: Path) -> dict[str, Any]:
    """The clock payload of the build at *root*: NetworkX == stored == SQL."""
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn) == payload
    return payload


def _built(root: Path, fixtures_dir: Path, design: str, *lines: str) -> dict[str, Any]:
    _write(root, fixtures_dir, design, *lines)
    run_build(root)
    return _payload(root)


def _rows(payload: dict[str, Any], key: str = "cdc_suspects") -> list[tuple[str, str, list[str]]]:
    """``(crossing net, launching process, waived launchers)`` per entry."""
    return [
        (e["signal_name"], e["driver_id"].rsplit(":", 1)[-1], e.get("waived_launchers", []))
        for e in payload.get(key, [])
    ]


# -- the issue's table ----------------------------------------------------------

_A1, _A2 = "top.always@4", "top.always@5"


@pytest.mark.parametrize(
    ("line", "launcher", "waived"),
    [
        ("-from [get_cells a1_q_reg]", _A2, _A1),
        ("-from [get_pins a1_q_reg/Q]", _A2, _A1),
        ("-from [get_cells a1_q_reg] -to [get_cells q_reg]", _A2, _A1),
        ("-through [get_nets a1_q]", _A2, _A1),
        ("-from [get_nets a1_q] -to [get_clocks b]", _A2, _A1),
        ("-from [get_cells a2_q_reg]", _A1, _A2),
        ("-through [get_nets a2_q]", _A1, _A2),
        # A lone net is the crossing's net, which a1_q is not.
        ("-from [get_nets a1_q]", _A1, None),
        # Not the capturing register.
        ("-from [get_cells a1_q_reg] -to [get_clocks a]", _A1, None),
    ],
)
def test_one_of_two_registers(
    tmp_path: Path, fixtures_dir: Path, line: str, launcher: str, waived: str | None
) -> None:
    payload = _built(tmp_path, fixtures_dir, "base.sv", line)
    assert _rows(payload) == [("m", launcher, [waived] if waived else [])]
    assert payload.get("cdc_suppressed_count", 0) == 0
    assert payload.get("unmatched_names", []) == []


@pytest.mark.parametrize(
    "lines",
    [
        ["-from [get_cells {a1_q_reg a2_q_reg}]"],
        ["-from [get_cells a1_q_reg]", "-from [get_cells a2_q_reg]"],
        ["-from [get_cells a1_q_reg]", "-through [get_nets a2_q]"],
        ["-through [get_nets {a1_q a2_q}]"],
        ["-through [get_nets m]"],
        ["-to [get_cells q_reg]"],
    ],
)
def test_every_register(tmp_path: Path, fixtures_dir: Path, lines: list[str]) -> None:
    payload = _built(tmp_path, fixtures_dir, "base.sv", *lines)
    assert payload["cdc_suspects"] == []
    assert _rows(payload, "cdc_suppressed") == [("m", _A1, [])]


_U1, _U2 = "src.always@3 (top.u1)", "src.always@3 (top.u2)"


@pytest.mark.parametrize(
    ("line", "waived"),
    [
        ("-from [get_cells u1]", _U1),
        ("-from [get_pins u1/s_q]", _U1),
        ("-through [get_cells u1]", _U1),
        ("-from [get_cells u2]", _U2),
        # Said to be an instance "no crossing passes through" before.
        ("-through [get_cells u2]", _U2),
        ("-through [get_pins u2/s_q]", _U2),
    ],
)
def test_registers_in_two_instances(
    tmp_path: Path, fixtures_dir: Path, line: str, waived: str
) -> None:
    payload = _built(tmp_path, fixtures_dir, "instances.sv", line)
    assert _rows(payload) == [("m", "src.always@3", [waived])]
    assert payload["cdc_suspects"][0]["instances"] == (["top.u2"] if waived == _U1 else ["top.u1"])
    assert payload.get("unmatched_names", []) == []


def test_both_instances(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _built(tmp_path, fixtures_dir, "instances.sv", "-from [get_cells {u1 u2}]")
    assert (payload["cdc_suspects"], payload["cdc_suppressed_count"]) == ([], 1)


@pytest.mark.parametrize(
    ("line", "launchers"),
    [
        ("-from [get_cells r1_q_reg]", [_A2]),
        ("-from [get_cells r2_q_reg]", [_A1]),
        ("-from [get_cells {r1_q_reg r2_q_reg}]", []),
        ("-from [get_cells r1_q_reg] -to [get_clocks a]", [_A1, _A2]),
    ],
)
def test_a_reset_net_agrees_with_the_rdc_view(
    tmp_path: Path, fixtures_dir: Path, line: str, launchers: list[str]
) -> None:
    payload = _built(tmp_path, fixtures_dir, "reset.sv", line)
    assert [e["launchers"] for e in payload.get("rdc_crossings", [])] == (
        [launchers] if launchers else []
    )
    assert [launcher for _n, launcher, _w in _rows(payload)] == launchers[:1]


# -- which registers count ------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "want"),
    [
        # The nearest is waived: the one two processes away launches m.
        (
            "-from [get_cells near_q_reg]",
            [("m", "top.always@6", ["top.always@5"]), ("m", "top.always@8", [])],
        ),
        # The register of another clock is a crossing of its own.
        (
            "-from [get_cells {near_q_reg far_q_reg}]",
            [("m", "top.always@8", [])],
        ),
        # k reads near_q only, though its process reads other_q, too: other_q
        # keeps no crossing on k listed.
        (
            "-from [get_cells other_q_reg]",
            [
                ("k", "top.always@5", []),
                ("m", "top.always@5", []),
                ("m", "top.always@8", []),
            ],
        ),
    ],
)
def test_registers_that_reach_the_net(
    tmp_path: Path, fixtures_dir: Path, line: str, want: list[tuple[str, str, list[str]]]
) -> None:
    payload = _built(tmp_path, fixtures_dir, "depths.sv", line)
    assert sorted(_rows(payload)) == want


def test_undecided_for_another_register(tmp_path: Path, fixtures_dir: Path) -> None:
    """Only some of a1_q's paths pass p1: undecided, and said, though a2_q
    is the register the crossing is named after."""
    (tmp_path / "d.sv").write_text(
        "module top(input logic ca, cb, d, output logic q);\n"
        "  logic a1_q, a2_q, p1, p2, m;\n"
        "  always_ff @(posedge ca) a2_q <= d;\n"
        "  always_ff @(posedge ca) a1_q <= d;\n"
        "  assign p1 = ~a1_q;\n"
        "  assign p2 = a1_q;\n"
        "  assign m = p1 ^ p2 ^ a2_q;\n"
        "  always_ff @(posedge cb) q <= m;\n"
        "endmodule\n"
    )
    sdc = (fixtures_dir / _DIR / "clocks.sdc").read_text()
    (tmp_path / "c.sdc").write_text(sdc + "set_false_path -through [get_nets p1]\n")
    run_build(tmp_path)
    payload = _payload(tmp_path)
    assert _rows(payload) == [("m", "top.always@3", [])]
    assert [(r["source"], r["name"]) for r in payload["unmatched_names"]] == [
        ("sdc_undecided_false_path", "p1")
    ]


def test_bridged_launchers_agree_with_the_bridge(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Walked back from a net, the best register and its confidence are what
    the bridge found forwards."""
    analysis, seen = clocks.cdc_analysis, []

    def checked(*args: Any, **kw: Any) -> Any:
        crossings, index = analysis(*args, **kw)
        for net, driver, root, proc, _rr, conf in crossings:
            regs = clocks.bridged_launchers(index, net)[root]
            best = min((-c, depth, reg) for reg, (c, depth) in regs.items())
            read = max(c for r, c, _s in index.reads[proc] if r == net)
            assert (best[2], min(-best[0], read, index.proc_domain[proc][1])) == (driver, conf)
            seen.append(len(regs))
        return crossings, index

    monkeypatch.setattr(clocks, "cdc_analysis", checked)
    for i, design in enumerate(
        [
            *(fixtures_dir / _DIR).glob("*.sv"),
            *(fixtures_dir / "rdc").glob("*.sv"),
            *fixtures_dir.glob("cdc_*.sv"),
        ]
    ):
        root = tmp_path / str(i)
        root.mkdir()
        shutil.copy(design, root / design.name)
        run_build(root)
    assert max(seen) == 7


# -- the payload and the CLI --------------------------------------------------------


def test_the_list_is_capped(tmp_path: Path, fixtures_dir: Path) -> None:
    objects = " ".join(f"r{i}_q_reg" for i in range(6))
    payload = _built(tmp_path, fixtures_dir, "many.sv", f"-from [get_cells {{{objects}}}]")
    (entry,) = payload["cdc_suspects"]
    assert entry["driver_id"].endswith("always@10")
    assert entry["waived_launchers"] == [
        f"top.always@{line}" for line in range(4, 4 + MAX_WAIVED_LAUNCHERS)
    ]
    assert entry["waived_launcher_count"] == 6
    # Last, but for the #824 registers, which came later.
    assert [k for k in entry if "register" not in k][-2:] == [
        "waived_launchers",
        "waived_launcher_count",
    ]
    out = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert (
        "    SDC waives only the paths launched by top.always@4, top.always@5, top.always@6, "
        "top.always@7, top.always@8 (+1 more), not by top.always@10\n"
    ) in out.output


def test_no_new_key_without_one(tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _built(tmp_path, fixtures_dir, "base.sv")
    assert _rows(payload) == [("m", _A1, [])]
    assert "waived_launchers" not in payload["cdc_suspects"][0]


# -- update of a database built before ------------------------------------------------


def _older(root: Path, reading: str) -> None:
    with closing(sqlite3.connect(default_db_path(root))) as conn, conn:
        conn.execute("UPDATE meta SET value = ? WHERE key = ?", (reading, CDC_READING_META))
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )


def test_update_does_not_keep_an_older_verdict(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, fixtures_dir, "base.sv", "-from [get_cells a1_q_reg]")
    with monkeypatch.context() as patched:  # one register stands for all, as before
        patched.setattr(clocks, "bridged_launchers", lambda _index, _net: {})
        run_build(tmp_path)
    _older(tmp_path, "through-pins")
    store = SqliteStore(default_db_path(tmp_path))
    assert json.loads(store.load_summary("clock_domains") or "")["cdc_suspects"] == []
    messages: list[str] = []
    report = run_update(tmp_path, progress=messages.append)
    assert (report.full_rebuild_reason, report.up_to_date, report.reparsed) == (None, False, {})
    assert (
        "recomputing summaries (database predates false paths judged for every launching register)"
        in messages
    )
    assert _rows(_payload(tmp_path)) == [("m", _A2, [_A1])]
    assert store.load_meta()[CDC_READING_META] == CDC_READING
    assert run_update(tmp_path).up_to_date


def test_update_leaves_other_older_databases_alone(tmp_path: Path, fixtures_dir: Path) -> None:
    _write(tmp_path, fixtures_dir, "base.sv", "-from [get_clocks a] -to [get_clocks b]")
    run_build(tmp_path)
    _older(tmp_path, "through-pins")
    assert run_update(tmp_path).up_to_date
