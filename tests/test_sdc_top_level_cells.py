"""``[get_cells p]`` names the instances ``p`` of the top level only (#521).

A timing tool looks a name without a path up in its current design; it needs
``-hierarchical`` to search every level. Pass 2 binds the name to every instance
that has it, and since #329 each was waived. Which unit is the top level is
known when the summaries are computed, so the instances below it are left out
there. ``base.sv`` has ``leaf p`` in ``top`` and ``other p`` in ``top.w``.
NetworkX == stored == SQL.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from hdl_kgraph.cli.main import main
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks, summary
from hdl_kgraph.pipeline import (
    CDC_READING,
    CDC_READING_META,
    default_db_path,
    run_build,
    run_update,
)
from hdl_kgraph.storage.sqlite_store import SqliteStore
from hdl_kgraph.storage.summaries import clock_summary_sql

_DIR = "sdc_top_level_cells"
#: base, no_top (no p in top), same_module (one module), tops (two tops).
_SHARED = "sdc_ambiguous_modules"
_BOTH = ["leaf", "other"]


def _write(root: Path, fixtures: Path, design: str, line: str) -> None:
    source = fixtures / _DIR / design
    shutil.copy(source if source.exists() else fixtures / _SHARED / design, root / design)
    clock_lines = (fixtures / _DIR / "clocks.sdc").read_text()
    (root / "c.sdc").write_text(clock_lines + f"set_false_path {line}\n")


def _payload(root: Path, tops: tuple[str, ...] = ()) -> dict[str, Any]:
    db = default_db_path(root)
    graph, _f, _m = SqliteStore(db).load()
    payload = summary.clock_summary(graph, tops)
    assert json.loads(SqliteStore(db).load_summary("clock_domains") or "{}") == payload
    with SqliteStore(db)._connect() as conn:  # closes it
        assert clock_summary_sql(conn, tops) == payload
    return payload


def _built(
    root: Path, fixtures: Path, design: str, line: str, tops: tuple[str, ...] = ()
) -> tuple[dict[str, Any], list[str]]:
    _write(root, fixtures, design, line)
    report = run_build(root, options=BuildOptions(top=list(tops)))
    return _payload(root, tops), [w for w in report.warnings if "set_false_path" in w]


def _modules(payload: dict[str, Any], key: str) -> list[str]:
    return sorted({e["driver_id"].rsplit(":", 1)[-1].split(".")[0] for e in payload.get(key, [])})


def _below(name: str, *paths: str, more: int = 0) -> str:
    shown = ", ".join(f"{{{p}}}" if set(p) & set("[*") else p for p in paths)
    return (
        f"SDC set_false_path object {name!r} (c.sdc:3) matches no net; it waives nothing; "
        "without a path or -hierarchical it names top-level instances only, and those of that "
        f"name are further down: use get_cells -hierarchical, or a path ({shown}"
        + (f", +{more} more" if more else "")
        + "), or set [build].top to the unit the file is for"
    )


@pytest.mark.parametrize("design", ["base.sv", "same_clocks.sv", "base.vhd"])
@pytest.mark.parametrize(
    ("line", "waived"),
    [
        ("-to [get_cells p]", ["leaf"]),
        ("-from [get_cells p]", ["leaf"]),
        ("-to [get_cells {p*}]", ["leaf"]),
        ("-from [get_cells -quiet p] -to [get_clocks b]", ["leaf"]),
        # Every level, in each spelling of the option.
        ("-to [get_cells -hierarchical p]", _BOTH),
        ("-from [get_cells -hier {p*}]", _BOTH),
        ("-to [get_cells p -hierarchical]", _BOTH),
        ("-to {[get_cells -hierarchical p]}", _BOTH),
        # One command that says both, in one option.
        ("-to [list [get_cells p] [get_cells -hierarchical p]]", _BOTH),
        # A path says which one, as before.
        ("-to [get_cells w/p]", ["other"]),
        ("-to [get_cells {p w/p}]", _BOTH),
        ("-to [get_cells -hierarchical w/p]", ["other"]),
    ],
)
def test_the_top_level_only(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str, waived: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, line)
    assert _modules(payload, "cdc_suppressed") == waived
    assert _modules(payload, "cdc_suspects") == [m for m in _BOTH if m not in waived]
    assert warnings == []


def test_one_module_at_two_levels(tmp_path: Path, fixtures_dir: Path) -> None:
    """The module is analysed per instance: the crossing of w.p stays listed."""
    payload, warnings = _built(tmp_path, fixtures_dir, "same_module.sv", "-to [get_cells p]")
    assert [e["instances"] for e in payload["cdc_suppressed"]] == [["top.p"]]
    assert [e["instances"] for e in payload["cdc_suspects"]] == [["wrap.p"]]
    assert warnings == []


@pytest.mark.parametrize(
    ("design", "line", "name", "paths"),
    [
        ("no_top.sv", "-to [get_cells p]", "p", ["w/p"]),
        ("no_top.sv", "-through [get_cells p]", "p", ["w/p"]),
        ("no_top.sv", "-from [get_cells {p*}]", "p*", ["w/p*"]),
        ("deep.sv", "-to [get_cells p]", "p", ["g[*].w/p", "v[*]/p"]),
    ],
)
def test_a_name_from_below_is_said(
    tmp_path: Path, fixtures_dir: Path, design: str, line: str, name: str, paths: list[str]
) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, design, line)
    assert payload.get("cdc_suppressed", []) == []
    assert warnings == [_below(name, *paths)]
    assert payload["unmatched_names"] == [
        {"source": "set_false_path", "name": name, "file": "c.sdc", "line": 3, "below": paths}
    ]
    shown = CliRunner().invoke(main, ["query", "cdc", "--db", str(default_db_path(tmp_path))])
    assert f"or a path ({', '.join(re.findall(r'[(]([^()]*)[)], or set', warnings[0]))})" in (
        shown.output
    )


@pytest.mark.parametrize("obj", ["-hierarchical p", "{g[*].w/p v[*]/p}"])
def test_what_the_warning_says_works(tmp_path: Path, fixtures_dir: Path, obj: str) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "deep.sv", f"-to [get_cells {obj}]")
    assert _modules(payload, "cdc_suppressed") == _BOTH
    assert (payload["cdc_suspects"], warnings) == ([], [])


def test_the_paths_are_capped(tmp_path: Path) -> None:
    leaf = (
        "module leaf(input logic ca, cb, d, output logic q);\n  logic a_q;\n"
        "  always_ff @(posedge ca) a_q <= d;\n  always_ff @(posedge cb) q <= a_q;\nendmodule\n"
        "module wrap(input logic ca, cb, d, output logic q);\n"
        "  leaf p (.ca(ca), .cb(cb), .d(d), .q(q));\nendmodule\n"
    )
    body = "".join(f"  wrap w{i} (.ca(ca), .cb(cb), .d(d), .q(q[{i}]));\n" for i in range(5))
    (tmp_path / "d.sv").write_text(
        f"{leaf}module top(input logic ca, cb, d, output logic [4:0] q);\n{body}endmodule\n"
    )
    (tmp_path / "c.sdc").write_text(
        "create_clock -name a -period 5 [get_ports ca]\n"
        "create_clock -name b -period 7 [get_ports cb]\nset_false_path -to [get_cells p]\n"
    )
    warnings = [w for w in run_build(tmp_path).warnings if "set_false_path" in w]
    assert warnings == [_below("p", "w0/p", "w1/p", "w2/p", more=2)]
    (entry,) = _payload(tmp_path)["unmatched_names"]
    assert list(entry)[-2:] == ["below", "below_count"]
    assert entry["below_count"] == 5


# -- what the top level is -----------------------------------------------------


def test_each_of_two_tops_has_its_own(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(tmp_path, fixtures_dir, "tops.sv", "-to [get_cells p]")
    assert (_modules(payload, "cdc_suppressed"), warnings) == (_BOTH, [])


@pytest.mark.parametrize("design", ["base.sv", "no_top.sv", "same_module.sv"])
def test_a_configured_top_below_another(tmp_path: Path, fixtures_dir: Path, design: str) -> None:
    """``[build].top = wrap``, which ``top`` instantiates: the way out for a
    block's SDC file. The ``p`` of ``wrap`` goes before that of ``top``."""
    payload, warnings = _built(tmp_path, fixtures_dir, design, "-to [get_cells p]", ("wrap",))
    if design == "same_module.sv":
        assert [e["instances"] for e in payload["cdc_suppressed"]] == [["wrap.p"]]
    else:
        assert _modules(payload, "cdc_suppressed") == ["other"]
    assert warnings == []


def test_a_name_only_in_the_unit_around_the_configured_top(tmp_path: Path) -> None:
    """The file may belong to the unit around the configured top (#269)."""
    ports = "(input logic ca, cb, d, output logic q);\n"
    (tmp_path / "d.sv").write_text(
        f"module leaf{ports}  logic a_q;\n  always_ff @(posedge ca) a_q <= d;\n"
        f"  always_ff @(posedge cb) q <= a_q;\nendmodule\nmodule soc{ports}"
        "  assign q = d;\nendmodule\n"
        f"module board{ports}  logic m;\n  leaf p (.ca(ca), .cb(cb), .d(d), .q(m));\n"
        "  soc u (.ca(ca), .cb(cb), .d(m), .q(q));\nendmodule\n"
    )
    (tmp_path / "c.sdc").write_text(
        "create_clock -name a -period 5 [get_ports ca]\n"
        "create_clock -name b -period 7 [get_ports cb]\nset_false_path -to [get_cells p]\n"
    )
    assert run_build(tmp_path, options=BuildOptions(top=["soc"])).warnings == []
    assert _modules(_payload(tmp_path, ("soc",)), "cdc_suppressed") == ["leaf"]


def test_two_configured_tops_one_in_the_other(tmp_path: Path, fixtures_dir: Path) -> None:
    payload, warnings = _built(
        tmp_path, fixtures_dir, "base.sv", "-to [get_cells p]", ("top", "wrap")
    )
    assert _modules(payload, "cdc_suppressed") == []
    assert warnings == [
        "SDC set_false_path object 'p' (c.sdc:3) matches no net; it waives nothing; [build].top "
        "names top and wrap, one inside the other, and each has an instance of that name: set it "
        "to the unit the file is for"
    ]
    assert payload["unmatched_names"][0]["top_units"] == ["top", "wrap"]


def test_a_block_on_its_own(tmp_path: Path, fixtures_dir: Path) -> None:
    """Without the unit that instantiates it, ``wrap`` is the top level."""
    _write(tmp_path, fixtures_dir, "no_top.sv", "-to [get_cells p]")
    text = (tmp_path / "no_top.sv").read_text()
    (tmp_path / "no_top.sv").write_text(text[: text.index("module top")])
    assert run_build(tmp_path).warnings == []
    assert _modules(_payload(tmp_path), "cdc_suppressed") == ["other"]


# -- update --------------------------------------------------------------------


def _older(root: Path, *, flag: bool) -> None:
    """Make the database at *root* one from before #521: without *flag*, no
    edge and no stored parse result says -hierarchical."""
    with closing(sqlite3.connect(default_db_path(root))) as conn, conn:
        conn.execute("UPDATE meta SET value = 'half-notes' WHERE key = ?", (CDC_READING_META,))
        conn.execute(
            "UPDATE meta SET value = json_set(value, '$.tool', 'older') WHERE key = ?",
            ("summary_inputs",),
        )
        if not flag:
            conn.execute("UPDATE edges SET attrs = json_remove(attrs, '$.hierarchical')")


@pytest.mark.parametrize(
    ("line", "reparsed", "waived"),
    [
        ("-to [get_cells p]", {}, ["leaf"]),
        (
            "-to [get_cells -hierarchical p]",
            {"c.sdc": "-hierarchical not recorded"},
            _BOTH,
        ),
        ("-hold -to [get_cells p]", {}, []),
    ],
)
def test_update_does_not_keep_an_older_verdict(
    tmp_path: Path,
    fixtures_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    line: str,
    reparsed: dict[str, str],
    waived: list[str],
) -> None:
    _write(tmp_path, fixtures_dir, "base.sv", line)
    with monkeypatch.context() as patched:
        patched.setattr(clocks, "low_objects", lambda *_a: clocks.LowObjects())
        run_build(tmp_path)
    _older(tmp_path, flag=False)
    messages: list[str] = []
    report = run_update(tmp_path, progress=messages.append)
    assert (report.full_rebuild_reason, report.up_to_date, report.reparsed) == (
        None,
        False,
        reparsed,
    )
    said = "recomputing summaries (database predates get_cells names without a path naming the top"
    assert any(said in m for m in messages) == (not reparsed)
    assert _modules(_payload(tmp_path), "cdc_suppressed") == waived
    assert SqliteStore(default_db_path(tmp_path)).load_meta()[CDC_READING_META] == CDC_READING
    assert run_update(tmp_path).up_to_date


def test_update_leaves_other_older_databases_alone(tmp_path: Path, fixtures_dir: Path) -> None:
    _write(tmp_path, fixtures_dir, "base.sv", "-from [get_clocks a] -to [get_clocks b]")
    run_build(tmp_path)
    _older(tmp_path, flag=True)
    assert run_update(tmp_path).up_to_date


@pytest.mark.parametrize("limit", [4096, 1])
def test_a_module_that_another_top_uses_under_another_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    """``p`` is a leaf in the unused ``spare``, a deeper one in ``top.w`` and no
    name of ``top.v``. The crossing in ``spare`` is waived, the others are not
    (#584). Past the limit all are one analysis of leaf, so none is waived for
    ``spare``'s sake, and that is said."""
    monkeypatch.setattr(clocks, "MAX_CONTEXTS", limit)
    ports = "(input logic ca, cb, d, output logic q);\n"
    bind = "(.ca(ca), .cb(cb), .d(d), .q(q));\n"
    (tmp_path / "d.sv").write_text(
        f"module leaf{ports}  logic a_q;\n  always_ff @(posedge ca) a_q <= d;\n"
        "  always_ff @(posedge cb) q <= a_q;\nendmodule\n"
        f"module wrap{ports}  leaf p {bind}endmodule\nmodule spare{ports}  leaf p {bind}endmodule\n"
        "module top(input logic ca, cb, d, output logic q, r);\n"
        "  wrap w (.ca(ca), .cb(cb), .d(d), .q(r));\n"
        f"  leaf v {bind}endmodule\n"
    )
    (tmp_path / "c.sdc").write_text(
        "create_clock -name a -period 5 [get_ports ca]\n"
        "create_clock -name b -period 7 [get_ports cb]\nset_false_path -to [get_cells p]\n"
    )
    warnings = [w for w in run_build(tmp_path).warnings if "set_false_path" in w]
    payload = _payload(tmp_path)
    if limit > 1:
        assert [e["instances"] for e in payload["cdc_suppressed"]] == [["spare.p"]]
        assert [e["instances"] for e in payload["cdc_suspects"]] == [["top.v", "wrap.p"]]
        assert ("unmatched_names" in payload, warnings) == (False, [])
        return
    assert (len(payload["cdc_suspects"]), payload.get("cdc_suppressed", [])) == (1, [])
    assert [u["source"] for u in payload["unmatched_names"]] == ["sdc_undecided_false_path"]
    assert len(warnings) == 1
