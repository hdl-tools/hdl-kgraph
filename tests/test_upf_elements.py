"""Which ``-elements`` of a UPF power domain are said to be unresolved (#528).

The objects of an array or a loop (``u1[0]``, ``g[0].w``) were bound and still said to
be unresolved, since their text was compared with the names of the instances.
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
from hdl_kgraph.storage.summaries import power_summary_sql

_OPTIONS = BuildOptions(top=["top"])


def _domain(root: Path) -> dict[str, Any]:
    store = SqliteStore(default_db_path(root))
    payload = summary.power_summary(store.load()[0])
    assert json.loads(store.load_summary("power_domains") or "") == payload
    with store._connect() as conn:
        assert power_summary_sql(conn) == payload
    (domain,) = payload["domains"]
    return dict(domain)


def _project(root: Path, fixtures_dir: Path, elements: str) -> Path:
    shutil.copy(fixtures_dir / "upf_elements" / "top.sv", root / "top.sv")
    (root / "p.upf").write_text(f"create_power_domain PD -elements {{{elements}}}\n")
    return root


@pytest.mark.parametrize(
    ("elements", "found", "unresolved"),
    [
        ("u1[0]", ["top.u1"], []),
        ("u1[*]", ["top.u1"], []),
        ("u1[0] u1[1]", ["top.u1"], []),
        ("u1[1] u2", ["top.u1", "top.u2"], []),
        ("g[0].w", ["top.w"], []),
        ("g[0]/w", ["top.w"], []),
        ("u2", ["top.u2"], []),
        ("u*", ["top.u1", "top.u2"], []),
        ("u2 u1[7] nosuch", ["top.u2"], ["u1[7]", "nosuch"]),
        ("u1", [], ["u1"]),
        ("u1 u1[0]", ["top.u1"], ["u1"]),
        (". u2", ["top.u2"], ["."]),
        ("top/u2", [], ["top/u2"]),  # a name starts below the scope of the UPF
    ],
)
def test_elements(
    elements: str, found: list[str], unresolved: list[str], tmp_path: Path, fixtures_dir: Path
) -> None:
    run_build(_project(tmp_path, fixtures_dir, elements), options=_OPTIONS)
    domain = _domain(tmp_path)
    assert (domain["elements"], domain["unresolved_elements"]) == (found, unresolved)


@pytest.mark.parametrize(
    ("name", "element", "found"), [("ua", "u[ab]", True), ("u10", "u1[0]", False)]
)
def test_an_index_is_no_class(
    name: str, element: str, found: bool, tmp_path: Path, fixtures_dir: Path
) -> None:
    """``[0]`` at the end of a step is an index (#474), so ``u1[0]`` is not ``u10``."""
    path = _project(tmp_path, fixtures_dir, element) / "top.sv"
    text = path.read_text().replace("leaf u1 [1:0]", "leaf v [1:0]")
    path.write_text(text.replace("leaf u2 ", f"leaf {name} "))
    run_build(tmp_path, options=_OPTIONS)
    domain = _domain(tmp_path)
    assert domain["elements"] == ([f"top.{name}"] if found else [])
    assert domain["unresolved_elements"] == ([] if found else [element])


def test_update_equals_build(tmp_path: Path, fixtures_dir: Path) -> None:
    run_build(_project(tmp_path, fixtures_dir, "u1[0] g[1].w"), options=_OPTIONS)
    before = _domain(tmp_path)
    path = tmp_path / "top.sv"
    text = path.read_text()
    path.write_text(text.replace("leaf u1 [1:0]", "leaf v1 [1:0]"))
    run_update(tmp_path, options=_OPTIONS)
    updated = _domain(tmp_path)
    assert (updated["elements"], updated["unresolved_elements"]) == (["top.w"], ["u1[0]"])
    run_build(tmp_path, options=_OPTIONS)
    assert _domain(tmp_path) == updated
    path.write_text(text)
    run_update(tmp_path, options=_OPTIONS)
    assert _domain(tmp_path) == before
