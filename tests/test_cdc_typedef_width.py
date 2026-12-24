"""Signals declared by a type name alone, `byte_t q;` (#514).

The grammar reads such a declaration as one of a net, with the type's name in
front. The SIGNAL kept no type, so the multi-bit check took it for one bit, and
eight bits through a two-flop synchronizer passed as `n_flop`: synchronized,
with no warning.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.graph import summary
from hdl_kgraph.parser.systemverilog import SystemVerilogParser
from hdl_kgraph.pipeline import (
    PORT_DECLS_META,
    PORT_DECLS_READING,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_UNSAFE = "multi_bit_n_flop"
_SAFE = "n_flop"
_DIR = "typedef_width"


def _verdicts(root: Path) -> dict[str, str]:
    """``module -> kind`` of its one crossing. Both builders must agree."""
    store = SqliteStore(default_db_path(root))
    graph, _files, _meta = store.load()
    payload = summary.clock_summary(graph)
    with store._connect() as conn:
        assert clock_summary_sql(conn) == payload
    assert json.loads(store.load_summary("clock_domains") or "") == payload
    return _by_module(payload)


def _by_module(payload: dict[str, Any]) -> dict[str, str]:
    out = {
        entry["signal_id"].rpartition(":")[2].partition(".")[0]: entry["synchronizer"]["kind"]
        for entry in payload["cdc_suspects"]
    }
    assert len(out) == payload["cdc_suspect_count"]
    assert payload["unsynchronized_count"] == sum(kind != _SAFE for kind in out.values())
    return out


def _build(fixtures_dir: Path, root: Path, name: str) -> dict[str, str]:
    for file in ("types.sv", name):
        shutil.copy(fixtures_dir / _DIR / file, root)
    assert run_build(root).parse_error_count == 0
    return _verdicts(root)


def test_a_type_name_is_multi_bit(tmp_path: Path, fixtures_dir: Path) -> None:
    assert _build(fixtures_dir, tmp_path, "named.sv") == dict.fromkeys(
        ["imported", "local_type", "packed_struct", "enum_type", "initialized", "source_only"],
        _UNSAFE,
    )


def test_what_stays(tmp_path: Path, fixtures_dir: Path) -> None:
    unsafe = ["scoped", "var_keyword", "with_range", "inline_struct", "inline_enum"]
    unsafe += ["integer_type", "packed_range", "sync"]
    assert _build(fixtures_dir, tmp_path, "same.sv") == {
        **dict.fromkeys(unsafe, _UNSAFE),
        "scalar": _SAFE,
        "net": _SAFE,
    }


def test_a_one_bit_type_counts_as_wide(tmp_path: Path, fixtures_dir: Path) -> None:
    """A decision, not a finding: the typedef is not looked up, so both forms of
    a one-bit type are false alarms, on the safe side (#514)."""
    assert _build(fixtures_dir, tmp_path, "one_bit.sv") == {
        "one_bit": _UNSAFE,
        "one_bit_scoped": _UNSAFE,
    }


@pytest.mark.parametrize(
    ("declaration", "attrs"),
    [
        # The name is that of a variable's type or of a user's nettype.
        ("b_t q;", {"type_text": "b_t"}),
        ("b_t q [3:0];", {"type_text": "b_t", "unpacked_dims": "[3:0]"}),
        ("(* ASYNC_REG = 1 *) b_t q;", {"type_text": "b_t", "attributes": {"ASYNC_REG": "1"}}),
        ("\\b.t q;", {"type_text": "\\b.t"}),
        ("wire b_t q;", {"type_text": "b_t", "net_type": "wire", "is_net": True}),
        ("wire q;", {"net_type": "wire", "is_net": True}),
        ("wire [3:0] q;", {"type_text": "[3:0]", "net_type": "wire", "is_net": True}),
        ("logic q;", {"type_text": "logic", "is_net": False}),
        ("var b_t q;", {"type_text": "b_t", "is_net": False}),
    ],
)
def test_signal_attrs(declaration: str, attrs: dict[str, Any]) -> None:
    text = f"module m;\n  logic first;\n  assign first = 1;\n  {declaration}\nendmodule\n"
    ir = SystemVerilogParser().parse(Path("m.sv"), text)
    (signal,) = [n for n in ir.nodes if n.kind is NodeKind.SIGNAL and n.name == "q"]
    assert signal.attrs == attrs


# -- update of a database built before ------------------------------------------------

_REBUILT = "database predates signals declared by a type name"


def _build_before(root: Path, monkeypatch: pytest.MonkeyPatch, reading: str | None) -> None:
    """Build *root* as a version before #514 did."""
    parse = SystemVerilogParser.parse

    def old_parse(*args: Any, **kwargs: Any) -> Any:
        ir = parse(*args, **kwargs)
        for node in ir.nodes:
            if node.kind is NodeKind.SIGNAL and "is_net" not in node.attrs:
                del node.attrs["type_text"]
                node.attrs["is_net"] = True
        return ir

    with monkeypatch.context() as patched:
        patched.setattr(SystemVerilogParser, "parse", old_parse)
        run_build(root)
    store = SqliteStore(default_db_path(root))
    if reading is None:
        store.delete_meta(PORT_DECLS_META)
    else:
        store.set_meta(PORT_DECLS_META, reading)


@pytest.mark.parametrize("reading", ["per-branch", "inherited", "merged", None])
def test_update_of_an_older_database_rebuilds_once(
    tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch, reading: str | None
) -> None:
    for file in ("types.sv", "named.sv"):
        shutil.copy(fixtures_dir / _DIR / file, tmp_path)
    _build_before(tmp_path, monkeypatch, reading)
    db = default_db_path(tmp_path)
    before = _by_module(json.loads(SqliteStore(db).load_summary("clock_domains") or ""))
    assert set(before.values()) == {_SAFE}
    assert run_update(tmp_path).full_rebuild_reason == _REBUILT
    assert set(_verdicts(tmp_path).values()) == {_UNSAFE}
    assert SqliteStore(db).load_meta()[PORT_DECLS_META] == PORT_DECLS_READING
    assert run_update(tmp_path).up_to_date


def test_update_of_an_unaffected_database_stays_incremental(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """Every signal has a data type or a net type; ports are as #488 left them."""
    for file in ("types.sv", "same.sv"):
        shutil.copy(fixtures_dir / _DIR / file, tmp_path)
    db = run_build(tmp_path).db_path
    SqliteStore(db).set_meta(PORT_DECLS_META, "per-branch")
    assert run_update(tmp_path).up_to_date
    (tmp_path / "new.sv").write_text("module n(input logic a);\n  wire w;\nendmodule\n")
    assert run_update(tmp_path).full_rebuild_reason is None
    assert SqliteStore(db).load_meta()[PORT_DECLS_META] == PORT_DECLS_READING
