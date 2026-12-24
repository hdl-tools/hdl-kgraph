"""#639: `` `ifdef `` branches that connect another clock or reset to an instance.

In both-branches mode such a module was analysed on the clock of the compile without
defines only. What it crosses on the other one is now listed too, at 0.6 at most and
with the defines it needs in ``only_with``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import summary
from hdl_kgraph.graph.branch_compiles import MAX_COMPILES, branch_compiles
from hdl_kgraph.graph.port_expressions import PortExpression
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_HEAD = "  always_ff @(posedge cb) rb <= d;\n"


def _payload(root: Path, text: str, *defines: str) -> dict[str, Any]:
    """The clock summary of *text*; both builders agree on it."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "top.sv").write_text(text)
    report = run_build(root, options=BuildOptions(defines=dict.fromkeys(defines)))
    assert (report.parse_error_count, report.preproc_warnings) == (0, [])
    store = SqliteStore(default_db_path(root))
    payload = summary.clock_summary(store.load()[0])
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    return payload


@pytest.fixture
def text(fixtures_dir: Path) -> str:
    return (fixtures_dir / "branch_clocks" / "top.sv").read_text()


def _with(text: str, body: str) -> str:
    """The fixture with *body* in place of the instances of ``top``."""
    return text[: text.index(_HEAD) + len(_HEAD)] + body + "\nendmodule\n"


def _clock(payload: dict[str, Any], name: str) -> str:
    """The clock input of ``top`` behind a domain name."""
    nets = [d.get("aliases") or [] for d in payload["domains"] if d["clock"] == name]
    (clock,) = {name}.union(*nets) & {"ca", "cb", "cc"}
    return clock


def _rows(payload: dict[str, Any]) -> set[tuple[str, str, float, str | None]]:
    """``(launch clock, reader clock, confidence, only_with)`` of the crossings."""
    return {
        (
            _clock(payload, s["driver_domain"]),
            _clock(payload, s["reader_domain"]),
            s["confidence"],
            s.get("only_with"),
        )
        for s in payload["cdc_suspects"]
    }


def _pairs(payload: dict[str, Any]) -> set[tuple[str, str]]:
    return {(s["driver_id"], s["reader_id"]) for s in payload["cdc_suspects"]}


def _resets(payload: dict[str, Any]) -> list[tuple[list[str], str | None]]:
    rows = payload.get("rdc_crossings", [])
    return sorted((r["launch_domains"], r.get("only_with")) for r in rows)


@pytest.mark.parametrize(
    "body",
    [
        "cap u (\n`ifdef X\n .c(ca),\n`else\n .c(cb),\n`endif\n .d(b_q), .q(q[0]));",
        "cap u (\n`ifndef X\n .c(cb),\n`else\n .c(ca),\n`endif\n .d(b_q), .q(q[0]));",
        "cap u (\n`ifdef X\n .c(ca)\n`else\n .c(cb)\n`endif\n , .d(b_q), .q(q[0]));",
        "cap u (.d(b_q), .q(q[0]),\n`ifdef X\n .c(ca)\n`else\n .c(cb)\n`endif\n );",
        "cap u (\n`ifdef X\n (* k *) .c(ca),\n`else\n .c(cb),\n`endif\n .d(b_q), .q(q[0]));",
        "cap u (\n`ifdef X\n ca,\n`else\n cb,\n`endif\n b_q, q[0]);",
        "cap u (\n`ifdef X\n ca\n`else\n cb\n`endif\n , b_q, q[0]);",
        # The data is in the branches as well, the same net in both.
        "cap u (\n`ifdef X\n ca, b_q,\n`else\n cb, b_q,\n`endif\n q[0]);",
        "cap u (\n`ifdef X\n .c(ca), .d(b_q),\n`else\n .c(cb), .d(b_q),\n`endif\n .q(q[0]));",
        # In an instance, on either side of its port.
        "mid u (\n`ifdef X\n .c(ca),\n`else\n .c(cb),\n`endif\n .d(b_q), .q(q[0]));",
        # The whole instance is in a skipped branch.
        "`ifdef Z\ncap u (\n`ifdef X\n ca,\n`else\n cb,\n`endif\n b_q, q[0]);\n`endif",
        # Through a clock buffer, whose output is one net in both.
        "ckbuf b (\n`ifdef X\n ca,\n`else\n cb,\n`endif\n k); cap u (k, b_q, q[0]);",
        "for (genvar i = 0; i < 2; i++) begin : g\n"
        "cap u (\n`ifdef X\n ca,\n`else\n cb,\n`endif\n b_q, q[i]);\nend",
    ],
)
def test_the_crossing_on_the_other_clock_is_listed(tmp_path: Path, text: str, body: str) -> None:
    payload = _payload(tmp_path / "both", _with(text, body))
    assert _rows(payload) == {("cb", "ca", 0.6, "X")}
    assert payload["ifdef_compiles"] == ["X"]
    assert "ifdef_compiles_left_out" not in payload
    # The same crossing as the build with the define, and none without it.
    assert _pairs(_payload(tmp_path / "x", _with(text, body), "X", "Z")) == _pairs(payload)
    assert not _pairs(_payload(tmp_path / "z", _with(text, body), "Z"))


def test_a_chain_has_a_compile_per_clock(tmp_path: Path, text: str) -> None:
    body = "cap u (\n`ifdef X\n ca,\n`elsif Y\n cc,\n`else\n cb,\n`endif\n b_q, q[0]);"
    payload = _payload(tmp_path, _with(text, body))
    assert payload["ifdef_compiles"] == ["X", "Y"]
    # ``mid`` is not instantiated: its clock is one net with the clock of both.
    assert _rows(payload) == {("cb", "ca", 0.6, "X"), ("cb", "cc", 0.6, "Y")}


def test_two_skipped_clocks_are_two_clocks(tmp_path: Path, text: str) -> None:
    """Without `` `else `` both have 0.6: they were one net, with no crossing."""
    body = (
        "cap u (\n`ifdef X\n .c(ca),\n`endif\n`ifdef Y\n .c(cb),\n`endif\n .d(b_q), .q(q[0]));\n"
        "cap v (.c(ca), .d(b_q), .q(q[1]));"
    )
    payload = _payload(tmp_path, _with(text, body))
    assert {("cb", "ca", 1.0, None), ("cb", "ca", 0.6, "X")} & _rows(payload)


def test_crossings_of_the_compile_without_defines_stay(tmp_path: Path, text: str) -> None:
    """``v`` crosses in every compile: once, at 1.0. ``u`` with X only."""
    body = "cap u (\n`ifdef X\n ca,\n`else\n cb,\n`endif\n b_q, q[0]);\ncap v (cc, b_q, q[1]);"
    payload = _payload(tmp_path, _with(text, body))
    assert [(s["instances"], s["confidence"]) for s in payload["cdc_suspects"]] == [
        (["top.u"], 0.6),
        (["top.v"], 1.0),
    ]
    assert payload["cdc_suspect_count"] == payload["unsynchronized_count"] == 2


def test_the_clocks_are_named_as_without_defines(tmp_path: Path, text: str) -> None:
    """The input of the buffer is one net with ``cb``, and with X with ``ca``: both
    rows call ``cb`` and ``ca`` the same."""
    body = (
        "ckbuf b (\n`ifdef X\n .i(ca),\n`else\n .i(cb),\n`endif\n .o(k));\n"
        "always_ff @(posedge k) q[0] <= b_q;\nalways_ff @(posedge ca) q[1] <= b_q;"
    )
    rows = _payload(tmp_path, _with(text, body))["cdc_suspects"]
    assert [r.get("only_with") for r in rows] == ["X", None]
    assert len({(r["driver_domain"], r["reader_domain"]) for r in rows}) == 1


@pytest.mark.parametrize(
    "body",
    [
        "rcap u (cc,\n`ifdef X\n ra,\n`else\n rb,\n`endif\n d, q[0]);",
        "rcap u (.c(cc),\n`ifdef X\n .r(ra),\n`else\n .r(rb),\n`endif\n .d(d), .q(q[0]));",
    ],
)
def test_both_resets_are_listed(tmp_path: Path, text: str, body: str) -> None:
    payload = _payload(tmp_path, _with(text, body))
    assert _resets(payload) == [(["ca"], "X"), (["cb"], None)]
    assert payload["rdc_count"] == 2


def test_the_clock_of_the_reset_flops(tmp_path: Path, text: str) -> None:
    body = "rcap u (\n`ifdef X\n ca,\n`else\n cb,\n`endif\n rb, d, q[0]);"
    assert [w for _launch, w in _resets(_payload(tmp_path, _with(text, body)))] == ["X"]


def test_the_fixture(tmp_path: Path, text: str) -> None:
    payload = _payload(tmp_path / "both", text)
    assert payload["ifdef_compiles"] == ["X", "Y"]
    have = _pairs(payload)
    for defines in (("X",), ("Y",), ("X", "Y"), ("OTHER",)):
        real = _payload(tmp_path / ("d" + "".join(defines)), text, *defines)
        assert _pairs(real) <= have
        assert "ifdef_compiles" not in real


def test_a_data_port_keeps_its_own_register(tmp_path: Path, text: str) -> None:
    body = "cap u (cb,\n`ifdef X\n ra,\n`else\n b_q,\n`endif\n q[0]);"
    payload = _payload(tmp_path, _with(text, body))
    assert payload["ifdef_compiles"] == ["X"]  # #640
    assert _rows(payload) == {("ca", "cb", 0.6, "X")}


def test_the_compiles_past_the_limit_are_named(tmp_path: Path, text: str) -> None:
    clocks = [f"k{n}" for n in range(MAX_COMPILES + 3)]
    chain = "".join(
        f"`{'elsif' if n else 'ifdef'} M{n}\n .c({clock}),\n" for n, clock in enumerate(clocks)
    )
    body = (
        f"logic {', '.join(clocks)};\ncap u (\n{chain}`else\n .c(cb),\n`endif\n .d(b_q), .q(q[0]));"
    )
    payload = _payload(tmp_path, _with(text, body))
    assert len(payload["ifdef_compiles"]) == len(payload["cdc_suspects"]) == MAX_COMPILES
    left = payload["ifdef_compiles_left_out"]
    assert (left["count"], left["instances"]) == (4, ["top.u"])
    output = CliRunner().invoke(main, ["build", str(tmp_path)]).output
    assert "change the clock or reset of top.u: the crossings with M" in output
    assert "are not analysed; build with -D to list them" in output


def test_the_text_reports(tmp_path: Path, text: str) -> None:
    root = tmp_path / "few"
    _payload(root, text)
    run = CliRunner()
    db = ["--db", str(default_db_path(root))]
    assert "[ifdef: with X]" in run.invoke(main, ["query", "cdc", *db]).output
    assert "[ifdef: with X]" in run.invoke(main, ["query", "rdc", *db]).output
    assert json.loads(run.invoke(main, ["query", "cdc", *db, "--json"]).output)
    assert "are not analysed" not in run.invoke(main, ["build", str(root)]).output


def test_branch_compiles_combines_conditions() -> None:
    def row(inst: str, net: str, name: str, holds: bool) -> tuple[str, str, str, Any]:
        return inst, "c", net, [[[name, holds, False]]]

    rows = [row("u", "a", "X", True), row("u", "b", "X", False)]
    rows += [row("v", "a", "Y", True), row("v", "b", "Y", False)]
    found = branch_compiles(rows, lambda formals: formals)
    assert [c.label for c in found.others] == ["X", "Y", "X, Y"]
    assert found.default.without == {("u", "c", "a"), ("v", "c", "a")}
    assert not branch_compiles(rows[:1], lambda formals: formals).others


def test_each_compile_has_a_name_of_its_own() -> None:
    """The source defines X between the two instances: its default is both."""

    def row(inst: str, net: str, holds: bool, default: bool) -> tuple[str, str, str, Any]:
        return inst, "c", net, [[["X", holds, default]]]

    rows = [row("u", "a", True, False), row("u", "b", False, False)]
    rows += [row("v", "a", True, True), row("v", "b", False, True)]
    found = branch_compiles(rows, lambda formals: formals)
    assert found.default.without == {("u", "c", "a"), ("v", "c", "b")}
    assert [c.label for c in found.others] == ["!X", "X"]


def test_a_compile_has_the_expressions_of_its_branch_only() -> None:
    """Both gates have the enable: it does not keep the one of the other branch."""

    def gate(clock: str) -> PortExpression:
        nets = ((clock, 1.0), ("en", 1.0))
        return PortExpression("u", "c", f"{clock} & en", False, nets, (), None)

    rows = [
        ("u", "c", clock, [[["X", holds, False]]]) for clock, holds in (("a", True), ("b", False))
    ]
    rows += [("u", "c", "en", [[["X", True, False]], [["X", False, False]]])]
    found = branch_compiles(rows, lambda formals: formals)
    both = [gate("a"), gate("b")]
    assert found.default.expressions(both) == [gate("b")]
    assert [c.expressions(both) for c in found.others] == [[gate("a")]]
