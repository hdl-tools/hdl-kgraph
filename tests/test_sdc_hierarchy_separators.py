"""Non-``_`` hierarchy separators: Quartus ``:`` form, ``set_hierarchy_separator``
(file-scoped), and ``[sdc] hierarchy_separator`` config key (#373, part 3).

NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hdl_kgraph.config import BuildConfig, BuildOptions, ConfigError, resolve_build_options
from hdl_kgraph.graph import summary
from hdl_kgraph.pipeline import default_db_path, run_build
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_hierarchy_separators"

_TOP = "msync"
_GEN = "gsync"
_ARR = "sync"
_IF = "isync"
_H = "hsync"
_ALL = sorted([_TOP, _GEN, _ARR, _IF, _H])

_GEN0, _GEN1 = f"{_GEN}@top.gen_blk[0].u_sync", f"{_GEN}@top.gen_blk[1].u_sync"
_ARR0, _ARR1 = f"{_ARR}@top.u_arr[0]", f"{_ARR}@top.u_arr[1]"


def _built(
    root: Path,
    fixtures_dir: Path,
    sdc: str,
    *,
    sdc_name: str = "clocks.sdc",
    options: BuildOptions | None = None,
    extra_sdc: dict[str, str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(fixtures_dir / _DIR / "sep.sv", root / "sep.sv")
    text = (fixtures_dir / _DIR / sdc_name).read_text()
    (root / "c.sdc").write_text(text + sdc)
    for fname, body in (extra_sdc or {}).items():
        (root / fname).write_text(body)
    report = run_build(root, options=options or BuildOptions())
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:
        assert clock_summary_sql(conn) == payload
    said = [w for w in report.warnings if "set_false_path" in w or "hierarchy_separator" in w]
    return payload, said


def _end(entry: dict[str, Any]) -> str:
    module = str(entry["reader_id"]).split("::process:")[1].split(".")[0]
    return "@".join([module, *entry.get("instances", ())])


def _waived(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload.get("cdc_suppressed", ()))


def _listed(payload: dict[str, Any]) -> list[str]:
    return sorted(_end(e) for e in payload["cdc_suspects"] if not e.get("declared_safe"))


def _no_net(name: str, line: int = 3, file: str = "c.sdc") -> str:
    return f"SDC set_false_path object {name!r} ({file}:{line}) matches no net; it waives nothing"


def _no_index(text: str, form: str) -> str:
    """*text*, a warning about an object that names an instance array with
    no index, which names no element (#427), with its hint."""
    return text + (
        "; it names an instance array or generate loop without an index, which names no element: "
        f"write {{{form}}} for every element"
    )


_SPLIT_LISTED = {
    "set_false_path -to [get_cells gen_blk:0:u_sync]\n": [_GEN1],
    "set_false_path -to [get_cells gen_blk:0:u_sync/q_reg]\n": [_GEN1],
    "set_false_path -to [get_cells gen_blk:0:u_sync:q_reg]\n": [_GEN1],
    "set_false_path -to [get_cells u_arr:1]\n": [_ARR0],
    "set_hierarchy_separator |\nset_false_path -to [get_cells {gen_blk[0]|u_sync}]\n": [_GEN1],
}


@pytest.mark.parametrize(
    ("sdc", "waived", "said"),
    [
        # Quartus `:` hierarchy and loop forms (issue #373.3 repro rows):
        ("set_false_path -to [get_cells gen_blk:0:u_sync]\n", [_GEN0], []),
        ("set_false_path -to [get_cells gen_blk:*:u_sync]\n", [_GEN], []),
        ("set_false_path -to [get_cells u_top:u_sync]\n", [_TOP], []),
        ("set_false_path -to [get_cells u_arr:1]\n", [_ARR1], []),
        ("set_false_path -to [get_cells gen_blk:0:u_sync/q_reg]\n", [_GEN0], []),
        ("set_false_path -to [get_cells gen_blk:0:u_sync:q_reg]\n", [_GEN0], []),
        ("set_false_path -to [get_cells u_top:u_sync:q_reg]\n", [_TOP], []),
        ("set_false_path -to [get_pins u_top:u_sync:q_reg:D]\n", [_TOP], []),
        (
            "set_false_path -to [get_cells gen_blk:2:u_sync]\n",
            [],
            [_no_net("gen_blk:2:u_sync")],
        ),
        # set_hierarchy_separator | (plain, braced, quoted, cells, registers, pins):
        (
            "set_hierarchy_separator |\nset_false_path -to [get_cells u_top|u_sync]\n",
            [_TOP],
            [],
        ),
        (
            "set_hierarchy_separator {|}\nset_false_path -to [get_cells u_g|g_on|u_h]\n",
            [_H],
            [],
        ),
        (
            'set_hierarchy_separator "|"\nset_false_path -to [get_cells u_top|u_sync|q_reg]\n',
            [_TOP],
            [],
        ),
        (
            "set_hierarchy_separator |\nset_false_path -to [get_pins u_top|u_sync|q_reg|D]\n",
            [_TOP],
            [],
        ),
        # An array step with no index names no element (#427; every element
        # before), hinted in the path's own style.
        (
            "set_hierarchy_separator |\nset_false_path -to [get_pins u_arr|q_reg|D]\n",
            [],
            [_no_index(_no_net("u_arr|q_reg|D", line=4), "u_arr[*]|q_reg|D")],
        ),
        (
            "set_hierarchy_separator |\nset_false_path -to [get_pins u_missing|u_sync|q_reg|D]\n",
            [],
            [_no_net("u_missing|u_sync|q_reg|D", line=4)],
        ),
        (
            "set_hierarchy_separator |\nset_false_path -to [get_pins u_top|u_sync|d]\n",
            [_TOP],
            [],
        ),
        (
            "set_hierarchy_separator |\nset_false_path -to [get_cells {gen_blk[0]|u_sync}]\n",
            [_GEN0],
            [],
        ),
        # Boundaries: `.` stays unchanged; unknown separators match no net:
        ("set_false_path -to [get_cells u_top.u_sync]\n", [_TOP], []),
        ("set_false_path -to [get_cells u_top|u_sync]\n", [], [_no_net("u_top|u_sync")]),
        ("set_false_path -to [get_cells u_top@u_sync]\n", [], [_no_net("u_top@u_sync")]),
    ],
    ids=[
        "quartus-loop",
        "quartus-loop-star",
        "quartus-inst",
        "quartus-array",
        "quartus-loop-reg-slash",
        "quartus-loop-reg-colon",
        "quartus-inst-reg-colon",
        "quartus-inst-pin-colon",
        "quartus-loop-oob",
        "set-sep-pipe",
        "set-sep-braced",
        "set-sep-quoted-reg",
        "set-sep-pipe-reg-pin",
        "set-sep-single-step-reg-pin",
        "set-sep-missing-reg-pin",
        "set-sep-pipe-pin",
        "set-sep-pipe-loop",
        "boundary-dot",
        "boundary-unknown-pipe",
        "boundary-unknown-at",
    ],
)
def test_hierarchy_separators(
    tmp_path: Path, fixtures_dir: Path, sdc: str, waived: list[str], said: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, sdc)
    assert _waived(payload) == waived
    split = _SPLIT_LISTED.get(sdc, [])
    whole = {e.split("@")[0] for e in [*waived, *split]}
    assert _listed(payload) == sorted([*(e for e in _ALL if e not in whole), *split])
    assert warnings == said


def test_set_hierarchy_separator_scoped_to_file_and_sequential(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    """``set_hierarchy_separator`` applies only to later commands in the same
    SDC file and does not leak to another SDC file (#373)."""
    payload, warnings = _built(
        tmp_path,
        fixtures_dir,
        (
            "set_hierarchy_separator |\n"
            "set_false_path -to [get_cells u_top|u_sync]\n"
            "set_hierarchy_separator /\n"
            "set_false_path -to [get_cells gen_if|u_gi]\n"
        ),
        extra_sdc={"other.sdc": "set_false_path -to [get_cells u_g|g_on|u_h]\n"},
    )
    assert _waived(payload) == [_TOP]
    assert warnings == [
        _no_net("gen_if|u_gi", line=6, file="c.sdc"),
        _no_net("u_g|g_on|u_h", line=1, file="other.sdc"),
    ]


def test_config_hierarchy_separator_and_file_override(tmp_path: Path, fixtures_dir: Path) -> None:
    """``[sdc] hierarchy_separator`` configures the default separator across
    SDC files, and an explicit ``set_hierarchy_separator /`` in a file
    overrides it (#373)."""
    toml = tmp_path / "hdl-kgraph.toml"
    toml.write_text('[sdc]\nhierarchy_separator = "|"\n')
    cfg = BuildConfig.load(toml)
    opts = resolve_build_options(cfg)
    assert opts.hierarchy_separator == "|"

    payload, warnings = _built(
        tmp_path,
        fixtures_dir,
        (
            "set_false_path -to [get_cells u_top|u_sync]\n"
            "set_false_path -to [get_pins u_g|g_on|u_h|d]\n"
            "set_hierarchy_separator /\n"
            "set_false_path -to [get_cells gen_if|u_gi]\n"
        ),
        options=opts,
    )
    assert _waived(payload) == sorted([_TOP, _H])
    assert warnings == [_no_net("gen_if|u_gi", line=6)]


def test_config_hierarchy_separator_validation(tmp_path: Path) -> None:
    """Invalid ``[sdc] hierarchy_separator`` raises ConfigError; unknown key warns."""
    for bad in ('""', '"||"', '" "', "123"):
        p = tmp_path / "bad.toml"
        p.write_text(f"[sdc]\nhierarchy_separator = {bad}\n")
        with pytest.raises(ConfigError, match=r"\[sdc\]\.hierarchy_separator"):
            BuildConfig.load(p)
    p2 = tmp_path / "warn.toml"
    p2.write_text('[sdc]\nhierarchy_separator = "|"\nextra_key = 1\n')
    cfg = BuildConfig.load(p2)
    assert cfg.sdc_hierarchy_separator == "|"
    assert cfg.warnings == ["unknown key [sdc].extra_key ignored"]


def test_sep_parity_fixture(tmp_path: Path, fixtures_dir: Path) -> None:
    """Parity fixture sep.sdc covers Quartus `:`, `set_hierarchy_separator |`,
    and resetting back to `/`."""
    payload, warnings = _built(tmp_path, fixtures_dir, "", sdc_name="sep.sdc")
    assert _waived(payload) == sorted([_GEN0, _H, _TOP])
    assert _listed(payload) == sorted([_ARR, _GEN1, _IF])
    assert warnings == [_no_net("gen_if|u_gi", line=9)]
