"""When ``update`` may keep the stored design-wide summaries (#454).

The summaries, the derived TEST_COVERS edges and the SDC clock evidence are
recomputed after an incremental write, which on a real SoC is most of the
update. An edit that changes no ``nodes`` / ``edges`` row and no setting keeps
them. A stale summary can hide a clock-domain crossing, so these tests pin both
sides: what is skipped, and everything that must not be. The update == build
side of the same edits is in ``test_incremental_equivalence.py``.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

import hdl_kgraph.pipeline as pipeline
from hdl_kgraph.config import BuildOptions
from hdl_kgraph.graph import clocks
from hdl_kgraph.pipeline import UpdateReport, default_db_path, run_build, run_update
from hdl_kgraph.storage import subsystems_sql, summaries
from hdl_kgraph.storage.sqlite_store import (
    _MIGRATIONS,
    SCHEMA_VERSION,
    SUMMARY_INPUTS_META,
    SchemaVersionError,
    SqliteStore,
    _same_but_derived,
)

_REFRESH = (
    "_refresh_test_covers_from_db",
    "_refresh_sdc_clock_evidence_from_db",
    "_refresh_summaries_and_counts_from_db",
)
_NONE = dict.fromkeys(_REFRESH, 0)
_ALL = dict.fromkeys(_REFRESH, 1)


@pytest.fixture
def project(tmp_path: Path, fixtures_dir: Path) -> Path:
    for f in sorted((fixtures_dir / "update_refresh").iterdir()):
        (tmp_path / f.name).write_text(f.read_text())
    run_build(tmp_path)
    return tmp_path


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """How often ``update`` ran each step of the refresh."""
    counts: Counter[str] = Counter()

    def spy(name: str) -> None:
        real = getattr(pipeline, name)

        def counted(*args: Any) -> None:
            counts[name] += 1
            real(*args)

        monkeypatch.setattr(pipeline, name, counted)

    for name in _REFRESH:
        spy(name)
    return counts


def _update(root: Path, calls: Counter[str], **options: Any) -> tuple[UpdateReport, dict[str, int]]:
    calls.clear()
    report = run_update(root, options=BuildOptions(**options))
    return report, {name: calls[name] for name in _REFRESH}


def _edit(root: Path, name: str, old: str, new: str) -> None:
    text = (root / name).read_text()
    assert old in text
    (root / name).write_text(text.replace(old, new, 1))


def _summary_key(root: Path) -> str:
    return SqliteStore(default_db_path(root)).load_meta()[SUMMARY_INPUTS_META]


def _rows(root: Path) -> list[list[tuple]]:
    """Every node, edge and summary row with its rowid."""
    with closing(sqlite3.connect(default_db_path(root))) as conn:
        return [
            conn.execute(f"SELECT rowid, * FROM {table} ORDER BY rowid").fetchall()
            for table in ("nodes", "edges", "summaries")
        ]


# -- what is skipped, and what is not ------------------------------------------


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("top.sv", "// the capture side", "// the capturing side"),
        ("top.sv", "q <= launch_q;", "q  <=  launch_q;"),
        ("tb.sv", "endmodule\n", "endmodule\n// the end\n"),
        ("clk_def.svh", "// the capture clock", "// the clock that captures"),
        ("c.sdc", "# the launch clock", "# the clock that launches"),
    ],
    ids=["comment", "spaces", "last-line", "header-comment", "sdc-comment"],
)
def test_an_edit_that_changes_no_row_keeps_the_summaries(
    project: Path, calls: Counter[str], name: str, old: str, new: str
) -> None:
    before = _rows(project)
    # The rows a bounded link re-resolves on every update are among them.
    assert any("sdc_create_clock" in str(row) for row in before[1])
    assert any("test_covers" in row for row in before[1])
    _edit(project, name, old, new)
    report, ran = _update(project, calls)
    assert ran == _NONE
    assert report.build is not None and report.build.summaries_kept
    assert _rows(project) == before  # rowids too: nothing was rewritten
    # The counts still come from the database.
    build = report.build
    assert (build.node_count, build.edge_count) == (len(before[0]), len(before[1]))
    # The edit itself is recorded: the next update has nothing to do.
    assert run_update(project).up_to_date


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("top.sv", "// the capture side", "// the capture side\n"),
        ("top.sv", "`CAP_CLK", "clk_a"),
        ("clk_def.svh", "clk_b", "clk_a"),
        ("c.sdc", "[get_ports clk_a]", "[get_ports clk_b]"),
        ("c.sdc", "-period 10", "-period 8"),  # an attribute of one node, no edge
        ("tb.sv", "cdc_dut u_dut", "cdc_dut u_dut2"),
    ],
    ids=["moved-lines", "clock", "header", "sdc", "sdc-period", "instance"],
)
def test_an_edit_that_changes_a_row_refreshes(
    project: Path, calls: Counter[str], name: str, old: str, new: str
) -> None:
    _edit(project, name, old, new)
    report, ran = _update(project, calls)
    assert ran == _ALL
    assert report.build is not None and not report.build.summaries_kept


def test_added_and_removed_files_and_a_revert_refresh(project: Path, calls: Counter[str]) -> None:
    extra = project / "zz.sv"
    extra.write_text("module zz(input logic a);\nendmodule\n")
    assert _update(project, calls)[1] == _ALL
    extra.unlink()
    assert _update(project, calls)[1] == _ALL
    original = (project / "top.sv").read_text()
    _edit(project, "top.sv", "`CAP_CLK", "clk_a")
    assert _update(project, calls)[1] == _ALL
    (project / "top.sv").write_text(original)
    assert _update(project, calls)[1] == _ALL
    # The refresh of the revert is current again.
    _edit(project, "top.sv", "// the capture side", "// c")
    assert _update(project, calls)[1] == _NONE


@pytest.mark.parametrize(
    "option",
    [{"static": ["clk_b"]}, {"same_clock": [["clk_a", "clk_b"]]}, {"async_groups": "all"}],
    ids=["static", "same_clock", "async_groups"],
)
def test_a_cdc_setting_refreshes_with_and_without_an_edit(
    project: Path, calls: Counter[str], option: dict[str, Any]
) -> None:
    _edit(project, "top.sv", "// the capture side", "// c")
    assert _update(project, calls, **option)[1] == _ALL
    _edit(project, "top.sv", "// c", "// d")
    assert _update(project, calls, **option)[1] == _NONE
    # Back to the defaults, no file edited: only the summaries read them.
    assert _update(project, calls)[1] == {**_NONE, "_refresh_summaries_and_counts_from_db": 1}
    _edit(project, "top.sv", "// d", "// e")
    assert _update(project, calls)[1] == _NONE


def test_the_in_memory_link_skips_the_test_covers_refresh(
    project: Path, calls: Counter[str]
) -> None:
    """``bounded_link=False`` computes the summaries from the graph it loaded;
    the step it shares with the bounded path is skipped alike."""
    _edit(project, "top.sv", "// the capture side", "// c")
    report, ran = _update(project, calls, bounded_link=False)
    assert ran == _NONE
    assert report.build is not None and report.build.summaries_kept
    _edit(project, "top.sv", "`CAP_CLK", "clk_a")
    ran = _update(project, calls, bounded_link=False)[1]
    assert ran == {**_NONE, "_refresh_test_covers_from_db": 1}
    # It leaves the database current for the bounded path.
    _edit(project, "top.sv", "// c", "// d")
    assert _update(project, calls)[1] == _NONE


# -- never after a version change, a migration or an interrupted refresh --------


def test_another_tool_rebuilds(
    project: Path, calls: Counter[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not only the summaries: another tool may parse and link otherwise (#526)."""
    _edit(project, "top.sv", "// the capture side", "// c")
    monkeypatch.setattr(pipeline, "_tool_fingerprint", lambda: "another version")
    report, ran = _update(project, calls)
    assert report.full_rebuild_reason is not None and ran == _NONE
    assert "another version" in _summary_key(project)
    _edit(project, "top.sv", "// c", "// d")
    assert _update(project, calls)[0].full_rebuild_reason is None


def test_the_tool_fingerprint_covers_the_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """A checkout keeps its version while the summary code changes."""
    fingerprint = pipeline._tool_fingerprint.__wrapped__
    before = fingerprint()
    assert fingerprint() == before
    monkeypatch.setattr(pipeline, "__version__", "0.0.0")
    assert fingerprint() != before
    monkeypatch.undo()
    real = Path.read_bytes
    monkeypatch.setattr(
        Path, "read_bytes", lambda p: real(p) + (b"#" if p.name == "rdc.py" else b"")
    )
    assert fingerprint() != before


@pytest.mark.parametrize(
    ("table", "column", "value"),
    [("meta", "key", SUMMARY_INPUTS_META), ("summaries", "name", "protocols")],
    ids=["built-before-454", "missing-summary"],
)
def test_a_database_without_current_summaries_refreshes_once(
    project: Path, calls: Counter[str], table: str, column: str, value: str
) -> None:
    with closing(sqlite3.connect(default_db_path(project))) as conn, conn:
        conn.execute(f"DELETE FROM {table} WHERE {column} = ?", (value,))
    _edit(project, "top.sv", "// the capture side", "// c")
    assert _update(project, calls)[1] == _ALL
    _edit(project, "top.sv", "// c", "// d")
    assert _update(project, calls)[1] == _NONE


def test_a_migrated_database_refreshes(
    project: Path, calls: Counter[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(_MIGRATIONS, "0", (SCHEMA_VERSION, lambda conn: None))
    with closing(sqlite3.connect(default_db_path(project))) as conn, conn:
        conn.execute("UPDATE meta SET value = '0' WHERE key = 'schema_version'")
    _edit(project, "top.sv", "// the capture side", "// c")
    report, ran = _update(project, calls)
    assert report.full_rebuild_reason is None
    assert ran == _ALL


#: Where the cut-off update left another setting's summaries behind.
_STALE_AFTER = {("before-the-summaries", "new-setting"), ("after-the-summaries", "old-setting")}


@pytest.mark.parametrize("cut_at", ["before-the-summaries", "after-the-summaries"])
@pytest.mark.parametrize("rerun_with", ["old-setting", "new-setting"])
def test_an_interrupted_settings_refresh_leaves_no_stale_summary(
    project: Path, monkeypatch: pytest.MonkeyPatch, cut_at: str, rerun_with: str
) -> None:
    """A `[cdc]` change alone writes no row and sets no ``update_pending``. Cut
    off, and run again with either setting, it must not leave the summaries of
    the other one in a database ``update`` calls up to date."""
    changed = BuildOptions(same_clock=[["clk_a", "clk_b"]])
    options = changed if rerun_with == "new-setting" else BuildOptions()
    store = SqliteStore(default_db_path(project))
    run_build(project, options=options)
    expected = store.load_summary("clock_domains")
    run_build(project)
    real = SqliteStore.save_summaries

    def cut(self: SqliteStore, *args: Any) -> None:
        if cut_at == "after-the-summaries":
            real(self, *args)
        raise KeyboardInterrupt

    monkeypatch.setattr(SqliteStore, "save_summaries", cut)
    with pytest.raises(KeyboardInterrupt):
        run_update(project, options=changed)
    monkeypatch.undo()
    stale = store.load_summary("clock_domains") != expected
    assert stale is ((cut_at, rerun_with) in _STALE_AFTER)
    report = run_update(project, options=options)
    assert not (stale and report.up_to_date)
    # Cut off before the summaries: marked, like any unfinished update.
    unfinished = report.full_rebuild_reason == "the previous update did not finish"
    assert unfinished is (cut_at == "before-the-summaries")
    assert store.load_summary("clock_domains") == expected
    assert run_update(project, options=options).up_to_date


def test_a_refresh_another_writer_overtook_stays_out_of_date(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two updates at once (``watch`` and a hook): the slower one stores
    summaries of rows the other has replaced since, so nothing may call them
    current."""
    db = default_db_path(project)
    real = SqliteStore.save_summaries

    def overtaken(self: SqliteStore, *args: Any) -> None:
        SqliteStore(db).begin_summary_refresh()
        real(self, *args)

    monkeypatch.setattr(SqliteStore, "save_summaries", overtaken)
    _edit(project, "top.sv", "`CAP_CLK", "clk_a")
    run_update(project)
    monkeypatch.undo()
    assert run_update(project).full_rebuild_reason == "the previous update did not finish"
    assert run_update(project).up_to_date


@pytest.mark.parametrize("failing", _REFRESH)
def test_a_crash_after_the_write_leaves_the_summaries_marked(
    project: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """The transaction that changes a row also withdraws the mark that the
    summaries are current, so no crash after it can leave a stale summary that
    an update would keep, whatever becomes of ``update_pending``."""

    def boom(*_args: Any) -> None:
        raise RuntimeError(failing)

    before = _summary_key(project)
    monkeypatch.setattr(pipeline, failing, boom)
    _edit(project, "top.sv", "`CAP_CLK", "clk_a")
    with pytest.raises(RuntimeError, match=failing):
        run_update(project)
    monkeypatch.undo()
    assert _summary_key(project).startswith("refreshing:")
    assert run_update(project).full_rebuild_reason == "the previous update did not finish"
    assert _summary_key(project) == before


def test_a_write_that_falls_back_to_a_full_save_ends_its_refresh(
    project: Path, calls: Counter[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``save_incremental`` rewrites the whole database when it cannot write in
    place; the in-memory link hands it the whole graph."""

    def foreign(self: SqliteStore, conn: sqlite3.Connection) -> dict[str, str]:
        raise SchemaVersionError("not at write time")

    real = SqliteStore.save_incremental

    def fall_back(self: SqliteStore, *args: Any, **kwargs: Any) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(SqliteStore, "_check_version", foreign)
            real(self, *args, **kwargs)

    monkeypatch.setattr(SqliteStore, "save_incremental", fall_back)
    before = _summary_key(project)
    _edit(project, "top.sv", "// the capture side", "// c")
    report, ran = _update(project, calls, bounded_link=False)
    assert ran == {**_NONE, "_refresh_test_covers_from_db": 1}
    assert report.build is not None and not report.build.summaries_kept
    assert _summary_key(project) == before
    assert run_update(project).up_to_date


# -- the comparison -------------------------------------------------------------

_EVIDENCE = '{"evidence": "sdc_create_clock"}'
_GUESSED = '{"evidence": "sensitivity"}'


@pytest.mark.parametrize(
    ("stored", "new", "same"),
    [
        ([("clocked_by", 1.0, _EVIDENCE)], [("clocked_by", 0.6, _GUESSED)], True),
        # Not what the upgrade makes of the new edge.
        ([("clocked_by", 1.0, _EVIDENCE)], [("clocked_by", 0.6, '{"edge": "negedge"}')], False),
        ([("clocked_by", 1.0, _EVIDENCE)], [("clocked_by", 1.0, _GUESSED)], False),
        ([("clocked_by", 0.9, _EVIDENCE)], [("clocked_by", 0.6, _GUESSED)], False),
        ([("reads", 1.0, _EVIDENCE)], [("reads", 0.6, _GUESSED)], False),
        # An edge gone, added, or there twice.
        ([("clocked_by", 1.0, _EVIDENCE)], [], False),
        ([], [("clocked_by", 0.6, _GUESSED)], False),
        ([("clocked_by", 1.0, _EVIDENCE)], [("clocked_by", 0.6, _GUESSED)] * 2, False),
        # The derived TEST_COVERS edges only; cocotb's and SLN's are linked.
        ([("test_covers", 0.8, "{}")], [], True),
        ([("test_covers", 0.8, '{"cocotb": true}')], [], False),
        ([("test_covers", 0.8, '{"sln": true}')], [], False),
    ],
)
def test_same_but_derived(stored: list[tuple], new: list[tuple], same: bool) -> None:
    def rows(edges: list[tuple]) -> Counter[tuple]:
        return Counter(("s", "d", *edge, "u.sv") for edge in edges)

    assert _same_but_derived(rows(stored), rows(new)) is same


def test_the_refresh_reads_nothing_but_the_rows(project: Path) -> None:
    """Every table and meta key the refresh reads must be compared before it
    may be skipped. If this fails, add what it reads now to
    ``pipeline.summary_inputs`` or to the comparison in ``_apply_delta_scoped``."""
    tables: set[str] = set()

    def note(action: int, table: str | None, *_rest: Any) -> int:
        if action == sqlite3.SQLITE_READ and table:
            tables.add(table)
        return sqlite3.SQLITE_OK

    with SqliteStore(default_db_path(project))._connect() as conn:
        conn.set_authorizer(note)
        views = summaries.SharedViews(conn)
        summaries.test_covers_sql(conn)
        summaries.sdc_clock_evidence_sql(conn, ["cdc_dut"])
        summaries.clock_summary_sql(
            conn,
            ["cdc_dut"],
            ["clk_b"],
            [["clk_a", "clk_b"]],
            "all",
            views,
            reset_reads="rdc",
            quasi_static=[],
            clock_cells=[],  # #819: given, so the meta key is not read
            implies=[],  # #823, likewise
        )
        summaries.power_summary_sql(conn)
        summaries.protocol_summary_sql(conn)
        subsystems_sql.subsystem_summary_sql(conn, views)
        summaries.uvm_summary_sql(conn)
    assert tables == {"nodes", "edges"}


# -- the shared views -----------------------------------------------------------

_SCANS = ("_alias_bindings", "_assign_copies", "_assign_gates", "_select_bindings")


def _count_views(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    counts: Counter[str] = Counter()

    def spy(module: Any, name: str) -> None:
        real: Callable[..., Any] = getattr(module, name)

        def counted(*args: Any, **kwargs: Any) -> Any:
            counts[name] += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(module, name, counted)

    spy(clocks, "alias_view")
    for name in (*_SCANS, "_sql_sdc_paths"):
        spy(summaries, name)
    return counts


def _refresh_summaries(root: Path, options: BuildOptions) -> None:
    store = SqliteStore(default_db_path(root))
    report = pipeline.BuildReport(root=root, db_path=store.db_path)
    pipeline._refresh_summaries_and_counts_from_db(store, report, options)


def test_one_refresh_builds_each_view_once(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    counts = _count_views(monkeypatch)
    _refresh_summaries(project, BuildOptions())
    # The clock view, the reset view, and the RDC view over both.
    assert counts == {"alias_view": 3, "_sql_sdc_paths": 1, **dict.fromkeys(_SCANS, 1)}


def test_views_are_not_shared_where_the_tops_decide_a_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clock summary decides the SDC guards with the configured tops, the
    subsystem summary without (#295): here ``scan_i`` is a port of the
    configured top, which ``soc`` instantiates, so they read another SDC."""
    (tmp_path / "t.sv").write_text(
        "module leaf(input logic clk, input logic d, output logic q);\n"
        "  always_ff @(posedge clk) q <= d;\n"
        "endmodule\n"
        "module sub(input logic clk, input logic ck2, input logic scan_i, output logic q);\n"
        "  logic a;\n"
        "  leaf u0(.clk(clk), .d(scan_i), .q(a));\n"
        "  leaf u1(.clk(ck2), .d(a), .q(q));\n"
        "endmodule\n"
        "module soc(input logic c1, input logic c2, input logic s, output logic q);\n"
        "  sub u_sub(.clk(c1), .ck2(c2), .scan_i(s), .q(q));\n"
        "endmodule\n"
    )
    (tmp_path / "c.sdc").write_text(
        "if {[llength [get_ports -quiet scan_i]] > 0} {\n"
        "  create_clock -name k -period 5 [get_pins u0/clk]\n"
        "}\n"
    )
    options = BuildOptions(top=["sub"])
    run_build(tmp_path, options=options)
    store = SqliteStore(default_db_path(tmp_path))
    with store._connect() as conn:
        with_tops = summaries._sql_sdc_inactive(conn, ["sub"]).nodes
        assert with_tops != summaries._sql_sdc_inactive(conn).nodes
    names = ("clock_domains", "subsystems")
    built = [store.load_summary(name) for name in names]
    counts = _count_views(monkeypatch)
    _refresh_summaries(tmp_path, options)
    assert [store.load_summary(name) for name in names] == built
    assert counts["alias_view"] == 4 and counts["_sql_sdc_paths"] == 2
    assert counts["_alias_bindings"] == 1
