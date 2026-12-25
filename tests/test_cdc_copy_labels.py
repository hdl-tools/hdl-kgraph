"""The names of nets and domains tell the copies of a module apart (#420).

``static_nets``, the domains of a crossing and those of ``same_clock`` left out the
generate blocks around an instance, so the copies ``g2.u`` and ``g3.u`` had one name and
were counted once; three instances on one source line could share an instance label.
NetworkX == stored == SQL.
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
from hdl_kgraph.pipeline import default_db_path, run_build, run_update
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "cdc_copy_labels"
_TIE = "set_case_analysis 0 [get_nets {%s/sel}]\n"


def _options(same_clock: tuple[tuple[str, ...], ...] = ()) -> BuildOptions:
    return BuildOptions(top=["top"], same_clock=[list(group) for group in same_clock])


def _payload(root: Path, options: BuildOptions) -> dict[str, Any]:
    store = SqliteStore(default_db_path(root))
    groups = options.same_clock
    payload = summary.clock_summary(store.load()[0], ("top",), same_clock=groups)
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    with store._connect() as conn:
        assert clock_summary_sql(conn, ("top",), same_clock=groups) == payload
    return payload


def _built(
    root: Path,
    fixtures_dir: Path,
    name: str,
    sdc: str,
    options: BuildOptions | None = None,
    edit: tuple[str, str] = ("", ""),
) -> dict[str, Any]:
    src = fixtures_dir / _DIR
    (root / f"{name}.sv").write_text((src / f"{name}.sv").read_text().replace(*edit))
    clocks = "domains" if name == "domains" else "ties"
    created = [
        line for line in (src / f"{clocks}.sdc").read_text().splitlines() if "create_" in line
    ]
    (root / "c.sdc").write_text("\n".join([*created, sdc]))
    options = options or _options()
    run_build(root, options=options)
    return _payload(root, options)


@pytest.mark.parametrize(
    ("paths", "nets"),
    [
        (["g2.u", "g3.u"], ["top.g2.u.sel", "top.g3.u.sel"]),
        (["g2.u"], ["top.g2.u.sel"]),
        (["g1[0].u"], ["top.g1[0].u.sel"]),
        (["g1[0].u", "g1[1].u"], ["top.g1[0].u.sel", "top.g1[1].u.sel"]),
        (["v"], ["top.v.sel"]),
        (["v", "g3.u"], ["top.g3.u.sel", "top.v.sel"]),
    ],
)
def test_tied_nets(paths: list[str], nets: list[str], tmp_path: Path, fixtures_dir: Path) -> None:
    payload = _built(tmp_path, fixtures_dir, "ties", "".join(_TIE % path for path in paths))
    assert (payload["static_nets"], payload["static_net_count"]) == (nets, len(nets))


def test_the_domains_of_a_crossing(tmp_path: Path, fixtures_dir: Path) -> None:
    """Each copy drives an output that the top level captures."""
    copy = "always_ff @(posedge cb) q <= a_q;", "assign q = a_q;"
    payload = _built(tmp_path, fixtures_dir, "domains", "", edit=copy)
    assert payload["cdc_suspects"] == []
    path = tmp_path / "domains.sv"
    top = "logic [2:0] r;\n  always_ff @(posedge cb) begin q[0] <= r[0]; q[1] <= r[1]; end\n"
    text = path.read_text().replace(".q(q[", ".q(r[")
    path.write_text(text.replace("output logic [2:0] q);\n", f"output logic [2:0] q);\n  {top}"))
    run_build(tmp_path, options=_options())
    rows = _payload(tmp_path, _options())["cdc_suspects"]
    assert {row["driver_domain"] for row in rows} == {"g1.u.div", "g2.u.div"}


def test_the_domains_of_a_reset(tmp_path: Path, fixtures_dir: Path) -> None:
    flop = "always_ff @(posedge cb) q <= a_q;"
    reset = "always_ff @(posedge cb or posedge a_q) if (a_q) q <= 1'b0; else q <= d;"
    payload = _built(tmp_path, fixtures_dir, "domains", "", edit=(flop, reset))
    (row,) = payload["rdc_crossings"]
    assert row["launch_domains"] == ["g1.u.div", "g2.u.div", "u.div"]


def test_the_domains_of_one_clock(tmp_path: Path, fixtures_dir: Path) -> None:
    options = _options((("g1.u/div", "g2.u/div", "u/div"),))
    payload = _built(tmp_path, fixtures_dir, "domains", "", options)
    (row,) = payload["same_clock"]
    assert (row["domains"], row["domain_count"]) == (["g1.u.div", "g2.u.div", "u.div"], 3)


def test_three_instances_on_one_line(tmp_path: Path, fixtures_dir: Path) -> None:
    sdc = "set_false_path -to [get_pins v/q_reg/D]\n"
    payload = _built(tmp_path, fixtures_dir, "sameline", sdc)
    names = [name for row in payload["cdc_suspects"] for name in row["instances"]]
    assert sorted(names) == ["top.u", "top.u@9", "top.u@9:94"]


def test_the_note_names_both(tmp_path: Path, fixtures_dir: Path) -> None:
    _built(tmp_path, fixtures_dir, "ties", _TIE % "g2.u" + _TIE % "g3.u")
    db = str(default_db_path(tmp_path))
    result = CliRunner().invoke(main, ["query", "cdc", "--db", db], catch_exceptions=False)
    assert "top.g2.u.sel, top.g3.u.sel" in " ".join(result.output.split())


def test_update_equals_build(tmp_path: Path, fixtures_dir: Path) -> None:
    before = _built(tmp_path, fixtures_dir, "ties", _TIE % "g2.u")
    path = tmp_path / "ties.sv"
    text = path.read_text()
    path.write_text(text.replace("begin : g2", "begin : h2"))
    (tmp_path / "c.sdc").write_text((tmp_path / "c.sdc").read_text().replace("g2.u", "h2.u"))
    run_update(tmp_path, options=_options())
    updated = _payload(tmp_path, _options())
    assert updated["static_nets"] == ["top.h2.u.sel"]
    run_build(tmp_path, options=_options())
    assert _payload(tmp_path, _options()) == updated != before
