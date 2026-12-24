"""SDC names through an instance that a VHDL configuration binds to an entity
of another name (#480).

``u/a_q`` followed the binding, ``u:a_q``, ``u_a_q`` and every other form that
pass 2 binds through the instances did not, as they compared the component's name
with the entity's. NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildOptions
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


def _design(root: Path, fixtures_dir: Path, sdc: str, direct: bool = False) -> None:
    """The fixture with *sdc*; *direct* names the entities in place of the
    components and has no configuration."""
    shutil.copytree(fixtures_dir / "sdc_vhdl_configuration", root)
    (root / "paths.sdc").write_text(f"{_CLOCKS}{sdc}\n")
    if direct:
        (root / "cfg.vhd").write_text("")
        for name, component, entity in (
            ("mid.vhd", ": leaf_c port", ": entity work.leaf_e port"),
            ("top.vhd", ": mid_c generic", ": entity work.mid_e generic"),
        ):
            path = root / name
            assert component in path.read_text()
            path.write_text(path.read_text().replace(component, entity))


def _build(
    root: Path, fixtures_dir: Path, sdc: str, direct: bool = False
) -> tuple[dict[str, Any], list[str]]:
    _design(root, fixtures_dir, sdc, direct)
    report = run_build(root, options=BuildOptions(top=["ctop"]))
    return _payload(root), [w for w in report.warnings if "paths.sdc" in w]


def _waived(payload: dict[str, Any]) -> list[tuple[str, list[str]]]:
    return [(r["signal_name"], r["instances"]) for r in payload.get("cdc_suppressed", ())]


_THROUGH, _FROM = "set_false_path -through", "set_false_path -from"
_MU, _KV = "str.m.u", "str.k.v"


@pytest.mark.parametrize(
    ("command", "waived"),
    [
        (f"{_THROUGH} [get_nets m/u/a_q]", ("a_q", _MU)),
        (f"{_THROUGH} [get_nets {{m/u:a_q}}]", ("a_q", _MU)),
        (f"{_THROUGH} [get_nets {{m:u:a_q}}]", ("a_q", _MU)),
        (f"{_THROUGH} [get_nets m_u_a_q]", ("a_q", _MU)),
        (f"{_THROUGH} [get_nets m/u_a_q]", ("a_q", _MU)),
        (f"{_FROM} [get_cells m/u/a_q_reg]", ("a_q", _MU)),
        (f"{_FROM} [get_cells {{m/u:a_q_reg}}]", ("a_q", _MU)),
        (f"{_FROM} [get_cells m_u_a_q_reg]", ("a_q", _MU)),
        (f"{_FROM} [get_pins k_v_a_q_reg/C]", ("a_q", _KV)),
        (f"{_FROM} [get_cells {{k/v:a_q_reg}}]", ("a_q", _KV)),
        # The bounds of the loop take the generic of the bound instance.
        (f"{_THROUGH} [get_nets {{m/g(1)/w/a_q}}]", ("a_q", "str.m.g[1].w")),
        (f"{_FROM} [get_cells {{m/g[1].w/a_q_reg}}]", ("a_q", "str.m.g[1].w")),
        (f"{_FROM} [get_cells {{m_g_1__w_a_q_reg}}]", ("a_q", "str.m.g[1].w")),
        (f"{_THROUGH} [get_nets {{m/g*/w/a_q}}]", ("a_q", "str.m.g[*].w")),
        (f"{_THROUGH} [get_nets {{m/u/gb.g_q}}]", ("g_q", _MU)),
        (f"{_THROUGH} [get_nets {{m/u:gb.g_q}}]", ("g_q", _MU)),
        (f"{_THROUGH} [get_nets m_u_gb_g_q]", ("g_q", _MU)),
        (f"{_FROM} [get_cells m/u/gb/g_q_reg]", ("g_q", _MU)),
    ],
)
def test_a_false_path_waives_the_copy_it_names(
    tmp_path: Path, fixtures_dir: Path, command: str, waived: tuple[str, str]
) -> None:
    payload, warnings = _build(tmp_path / "c", fixtures_dir, command)
    assert not warnings
    assert _waived(payload) == [(waived[0], [waived[1]])]
    direct, _w = _build(tmp_path / "d", fixtures_dir, command, direct=True)
    assert _waived(direct) == _waived(payload)


@pytest.mark.parametrize(
    ("obj", "net"),
    [
        ("[get_nets {m/u:a_q}]", "str.m.u.a_q"),
        ("[get_nets m_u_a_q]", "str.m.u.a_q"),
        ("{m:u:a_q}", "str.m.u.a_q"),
        ("[get_pins {m/u:a_q_reg/Q}]", "str.m.u.a_q"),
        ("[get_nets {m/u/gb.g_q}]", "str.m.u.g_q"),
        ("[get_nets m_u_gb_g_q]", "str.m.u.g_q"),
    ],
)
def test_a_tie_and_a_clock_reach_the_copy(
    tmp_path: Path, fixtures_dir: Path, obj: str, net: str
) -> None:
    payload, warnings = _build(tmp_path / "t", fixtures_dir, f"set_case_analysis 0 {obj}")
    assert not warnings
    assert payload["static_nets"] == [net]
    if not obj.startswith("["):
        obj = f"[get_nets {obj}]"  # a bare clock object is a port
    clock = f"create_clock -name z -period 3 {obj}"
    payload, warnings = _build(tmp_path / "c", fixtures_dir, clock)
    assert not warnings
    assert "unmatched_names" not in payload


@pytest.mark.parametrize(
    "obj", ["{m/u:nosuch}", "m_u_nosuch", "{x/u:a_q}", "{m/x:a_q}", "{m/g(2)/w/a_q}", "{m/u:g_q}"]
)
def test_a_name_that_is_not_there_waives_nothing(
    tmp_path: Path, fixtures_dir: Path, obj: str
) -> None:
    payload, (warning,) = _build(tmp_path / "r", fixtures_dir, f"{_THROUGH} [get_nets {obj}]")
    assert "matches no net; it waives nothing" in warning
    assert not _waived(payload)


def _rebind(root: Path, entity: str) -> None:
    path = root / "cfg.vhd"
    assert "work.leaf_e(rtl)" in path.read_text()
    path.write_text(path.read_text().replace("work.leaf_e(rtl)", f"work.{entity}(rtl)"))


@pytest.mark.parametrize("entity", ["leaf_f", "not_parsed"])
def test_the_net_of_another_entity_is_not_named(
    tmp_path: Path, fixtures_dir: Path, entity: str
) -> None:
    """``leaf_e`` is then in no instance, and an entity without a file has no net."""
    root = tmp_path / "r"
    _design(root, fixtures_dir, f"{_THROUGH} [get_nets {{m/u:a_q}}]")
    _rebind(root, entity)
    report = run_build(root, options=BuildOptions(top=["ctop"]))
    assert [w for w in report.warnings if "'m/u:a_q'" in w and "matches no net" in w]
    assert not _waived(_payload(root))


def test_a_like_named_entity_is_not_the_bound_one(tmp_path: Path, fixtures_dir: Path) -> None:
    """An entity ``leaf_c`` is in no instance: the configuration comes first."""
    root = tmp_path / "r"
    _design(root, fixtures_dir, f"{_THROUGH} [get_nets {{m/u:a_q}}]")
    text = (root / "leaf.vhd").read_text().replace("leaf_e", "leaf_c").split("library")[1]
    (root / "other.vhd").write_text(f"library{text}")
    run_build(root, options=BuildOptions(top=["ctop"]))
    assert _waived(_payload(root)) == [("a_q", [_MU])]


def test_the_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    root = tmp_path / "r"
    shutil.copytree(fixtures_dir / "sdc_vhdl_configuration", root)
    run_build(root, options=BuildOptions(top=["ctop"]))
    payload = _payload(root)
    assert "unmatched_names" not in payload
    assert payload["static_nets"] == ["str.k.u.a_q"]
    waived = {(name, inst) for name, insts in _waived(payload) for inst in insts}
    assert waived == {("a_q", _MU), ("a_q", _KV), ("g_q", "str.m.g[1].w")}


@pytest.mark.parametrize("entity", ["leaf_f", "not_parsed"])
@pytest.mark.parametrize("back", [False, True])
def test_update_equals_build_when_the_configuration_changes(
    tmp_path: Path, fixtures_dir: Path, entity: str, back: bool
) -> None:
    sdc = f"{_THROUGH} [get_nets {{m/u:a_q}}]\n{_FROM} [get_cells k_v_a_q_reg]"
    options = BuildOptions(top=["ctop"])
    for at in ("r", "f"):
        _design(tmp_path / at, fixtures_dir, sdc)
    new = (tmp_path / "r" / "cfg.vhd").read_text()
    if back:
        _rebind(tmp_path / "r", entity)
    run_build(tmp_path / "r", options=options)
    if back:
        (tmp_path / "r" / "cfg.vhd").write_text(new)
    else:
        for at in ("r", "f"):
            _rebind(tmp_path / at, entity)
    run_update(tmp_path / "r", options=options)
    run_build(tmp_path / "f", options=options)
    assert _payload(tmp_path / "r") == _payload(tmp_path / "f")
    assert _waived(_payload(tmp_path / "r")) == ([("a_q", [_KV, _MU])] if back else [])
